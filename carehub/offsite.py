"""Encrypted off-site copies of the nightly backup (v1.6).

Backups hold residents' health data, so they are encrypted on this machine before leaving it:
  passphrase (CAREHUB_BACKUP_PASSPHRASE) --scrypt--> 256-bit key --AES-256-GCM, 1 MiB chunks--> .tar.gz.enc
The storage provider only ever sees ciphertext. Without the passphrase the copies are useless – keep it on paper in
the office safe, not only on this server.

Targets (facility.json → server.offsite):
  {"webdav_url": "https://cloud.example.org/remote.php/dav/files/carehub/backups/",   # Nextcloud/ownCloud/NAS
   "user_env": "CAREHUB_OFFSITE_USER", "password_env": "CAREHUB_OFFSITE_PASSWORD",
   "dir": "/mnt/usb-backup/carehub",                                                    # and/or a mounted disk/share
   "keep": 30}

File format (all integers big-endian):
  b"CHBK1" | salt(16) | log2(N)(1) r(1) p(1) | base nonce(8) | chunks: len(4) + ciphertext+tag
  nonce = base(8) + counter(4); AAD = b"CHBK1" + counter(4) + final flag(1) -> no reordering/truncation possible.
"""
from __future__ import annotations

import base64
import os
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from .config import config_env, secret_env

MAGIC = b"CHBK1"
CHUNK = 1 << 20
ENC_NAME = re.compile(r"^carehub-\d{8}-\d{6}\.tar\.gz\.enc$")

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    AVAILABLE = True
except ImportError:              # pragma: no cover
    AVAILABLE = False


def _key(passphrase: str, salt: bytes, n_log2: int = 15, r: int = 8, p: int = 1) -> bytes:
    if not (14 <= n_log2 <= 20 and 1 <= r <= 16 and 1 <= p <= 4):      # file header is untrusted: bound the cost
        raise ValueError("not an encrypted CareHub backup (bad key parameters)")
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt       # hashlib.scrypt is missing on macOS' Python
    return Scrypt(salt=salt, length=32, n=1 << n_log2, r=r, p=p).derive(passphrase.encode())


def encrypt_file(src: str, dst: str, passphrase: str) -> None:
    if len(passphrase) < 12:
        raise ValueError("backup passphrase must be at least 12 characters")
    salt, base = os.urandom(16), os.urandom(8)
    aes = AESGCM(_key(passphrase, salt))
    part = dst + ".part"
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(src, "rb") as fi, os.fdopen(fd, "wb") as fo:
        fo.write(MAGIC + salt + bytes([15, 8, 1]) + base)
        i, buf = 0, fi.read(CHUNK)
        while True:
            nxt = fi.read(CHUNK)
            final = not nxt
            ct = aes.encrypt(base + struct.pack(">I", i), buf, MAGIC + struct.pack(">IB", i, final))
            fo.write(struct.pack(">I", len(ct)) + ct)
            if final:
                break
            buf, i = nxt, i + 1
    os.replace(part, dst)


def decrypt_file(src: str, dst: str, passphrase: str) -> None:
    with open(src, "rb") as fi:
        head = fi.read(len(MAGIC) + 16 + 3 + 8)
        if head[:len(MAGIC)] != MAGIC:
            raise ValueError("not an encrypted CareHub backup")
        salt = head[5:21]
        n_log2, r, p = head[21], head[22], head[23]
        base = head[24:32]
        aes = AESGCM(_key(passphrase, salt, n_log2, r, p))
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fo:
            i = 0
            while True:
                ln = fi.read(4)
                if len(ln) != 4:
                    raise ValueError("backup is truncated (no final chunk)")
                ct = fi.read(struct.unpack(">I", ln)[0])
                for final in (False, True):
                    try:
                        pt = aes.decrypt(base + struct.pack(">I", i), ct, MAGIC + struct.pack(">IB", i, final))
                        break
                    except Exception:
                        pt = None
                if pt is None:
                    raise ValueError("wrong passphrase or damaged backup")
                fo.write(pt)
                if final:
                    if fi.read(1):
                        raise ValueError("unexpected data after the final chunk")
                    return
                i += 1


# ------------------------------------------------------------------ targets
class WebDav:
    def __init__(self, url: str, user: str, password: str, timeout: float = 120):
        self.url = url if url.endswith("/") else url + "/"
        self.auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode() if user else None
        self.timeout = timeout

    def _req(self, method: str, url: str, data=None, headers=None):
        h = dict(headers or {})
        if self.auth:
            h["Authorization"] = self.auth
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        return urllib.request.urlopen(req, timeout=self.timeout)

    def ensure_dir(self) -> None:
        try:
            self._req("MKCOL", self.url).close()
        except urllib.error.HTTPError as e:
            if e.code not in (405, 301, 302):            # 405 = already exists
                raise

    def put(self, path: str, name: str) -> None:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            self._req("PUT", self.url + urllib.parse.quote(name), data=f,
                      headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)}).close()

    def list(self) -> list[str]:
        body = b'<?xml version="1.0"?><d:propfind xmlns:d="DAV:"><d:prop><d:resourcetype/></d:prop></d:propfind>'
        with self._req("PROPFIND", self.url, data=body, headers={"Depth": "1", "Content-Type": "application/xml"}) as r:
            tree = ET.fromstring(r.read())
        names = []
        for href in tree.iter("{DAV:}href"):
            n = urllib.parse.unquote((href.text or "").rstrip("/").rsplit("/", 1)[-1])
            if ENC_NAME.match(n):
                names.append(n)
        return sorted(set(names))

    def delete(self, name: str) -> None:
        self._req("DELETE", self.url + urllib.parse.quote(name)).close()


class Folder:
    def __init__(self, path: str):
        self.path = path

    def ensure_dir(self) -> None:
        if not os.path.isdir(self.path):
            raise OSError(f"folder {self.path} not found – is the disk/share mounted?")

    def put(self, path: str, name: str) -> None:
        tmp = os.path.join(self.path, "." + name + ".part")
        with open(path, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                b = fi.read(CHUNK)
                if not b:
                    break
                fo.write(b)
            fo.flush()
            os.fsync(fo.fileno())
        os.replace(tmp, os.path.join(self.path, name))

    def list(self) -> list[str]:
        return sorted(n for n in os.listdir(self.path) if ENC_NAME.match(n))

    def delete(self, name: str) -> None:
        os.unlink(os.path.join(self.path, name))


def targets(cfg) -> list[tuple[str, object]]:
    o = cfg.raw.get("server", {}).get("offsite") or {}
    out = []
    if o.get("webdav_url"):
        out.append(("webdav", WebDav(o["webdav_url"], config_env(o.get("user_env", "CAREHUB_OFFSITE_USER")),
                                     config_env(o.get("password_env", "CAREHUB_OFFSITE_PASSWORD")))))
    if o.get("dir"):
        out.append(("folder", Folder(o["dir"])))
    return out


def configured(cfg) -> bool:
    return bool(targets(cfg))


def copy_offsite(hub, backup_path: str) -> list[dict]:
    """Encrypt one backup and send it to every target; prune old copies there. Returns one result per target."""
    cfg = hub.cfg
    tg = targets(cfg)
    if not tg:
        return []
    passphrase = secret_env("CAREHUB_BACKUP_PASSPHRASE")
    if not AVAILABLE or len(passphrase) < 12:
        res = [{"target": n, "ok": False, "detail": "set CAREHUB_BACKUP_PASSPHRASE (12+ characters) to send backups off-site"
                if AVAILABLE else "needs the 'cryptography' package"} for n, _ in tg]
        _record(hub, res)
        return res
    keep = int((cfg.raw.get("server", {}).get("offsite") or {}).get("keep", 30))
    name = os.path.basename(backup_path) + ".enc"
    enc = backup_path + ".enc"
    results = []
    try:
        encrypt_file(backup_path, enc, passphrase)
        size = os.path.getsize(enc)
        for tname, t in tg:
            t0 = time.time()
            try:
                t.ensure_dir()
                t.put(enc, name)
                if name not in t.list():
                    raise OSError("uploaded file not found in the listing")
                old = t.list()[:-keep] if keep > 0 else []
                for n in old:
                    t.delete(n)
                results.append({"target": tname, "ok": True, "name": name, "size": size,
                                "secs": round(time.time() - t0, 1), "pruned": len(old)})
            except (urllib.error.URLError, OSError, ET.ParseError, ValueError) as e:
                d = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else str(getattr(e, "reason", e))
                results.append({"target": tname, "ok": False, "detail": d[:200]})
    finally:
        if os.path.exists(enc):
            os.unlink(enc)
    _record(hub, results)
    return results


def _record(hub, results: list[dict]) -> None:
    now = time.time()
    for r in results:
        r["ts"] = now
        hub.store.audit("backup", "offsite_ok" if r["ok"] else "offsite_failed", r)
    hub.offsite_status = {r["target"]: r for r in results} | {
        k: v for k, v in (getattr(hub, "offsite_status", {}) or {}).items() if k not in {r["target"] for r in results}}


def last_success_hours(hub) -> float | None:
    rows = hub.store._q("SELECT ts FROM audit WHERE action='offsite_ok' ORDER BY ts DESC LIMIT 1")
    return round((time.time() - rows[0]["ts"]) / 3600, 1) if rows else None
