"""Backups: one owner-only .tar.gz with a consistent database snapshot + config + calibration + push key.

  create_backup(hub)      nightly (server.backup_time, default 03:30) and on demand (Admin → Health → Back up now)
  list_backups(dir)       newest first
  restore(file, ...)      offline: `python3 run.py --restore <file>` (CareHub must be stopped)

Backups hold health data: files are 0600, downloads are admin-only and audited. Keep a copy off the server.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time

NAME = re.compile(r"^carehub-\d{8}-\d{6}\.tar\.gz$")
MEMBERS = {"carehub.db", "facility.json", "calibration.json", "vapid.pem", "manifest.json"}


def backup_dir(cfg) -> str:
    d = (os.environ.get("CAREHUB_BACKUP_DIR") or cfg.raw.get("server", {}).get("backup_dir")
         or os.path.join(os.path.dirname(os.path.abspath(cfg.database)), "backups"))
    os.makedirs(d, exist_ok=True)
    return d


def create_backup(hub, reason: str = "manual", keep: int | None = None) -> dict:
    cfg = hub.cfg
    out_dir = backup_dir(cfg)
    data_dir = os.path.dirname(os.path.abspath(cfg.database))
    name = time.strftime("carehub-%Y%m%d-%H%M%S.tar.gz")
    final = os.path.join(out_dir, name)
    # work next to the target (not /tmp: tmpfs in the container is small)
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".tmp-") as tmp:
        snap = os.path.join(tmp, "carehub.db")
        dst = sqlite3.connect(snap)
        with hub.store._lock:                       # online backup API: consistent even while CareHub writes
            hub.store._db.backup(dst)
        dst.close()
        from . import __version__
        manifest = {"version": __version__, "created_ts": time.time(), "reason": reason,
                    "facility": cfg.facility_name, "rooms": len(cfg.rooms), "users": hub.store.user_count()}
        part = final + ".part"
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f, tarfile.open(fileobj=f, mode="w:gz") as tar:
            tar.add(snap, "carehub.db")
            tar.add(hub.config_path, "facility.json")
            for extra in ("calibration.json", "vapid.pem"):
                p = os.path.join(data_dir, extra)
                if os.path.exists(p):
                    tar.add(p, extra)
            raw = json.dumps(manifest, indent=1).encode()
            ti = tarfile.TarInfo("manifest.json")
            ti.size, ti.mtime, ti.mode = len(raw), int(time.time()), 0o600
            tar.addfile(ti, io.BytesIO(raw))
        os.replace(part, final)
    keep = keep if keep is not None else int(cfg.raw.get("server", {}).get("backup_keep", 14))
    pruned = prune(out_dir, keep)
    info = {"name": name, "size": os.path.getsize(final), "dir": out_dir, "pruned": pruned, **manifest}
    hub.store.audit("backup", "backup_created", {"name": name, "reason": reason, "size": info["size"]})
    return info


def list_backups(d: str) -> list[dict]:
    if not os.path.isdir(d):
        return []
    out = []
    for n in os.listdir(d):
        if NAME.match(n):
            p = os.path.join(d, n)
            out.append({"name": n, "size": os.path.getsize(p), "ts": os.path.getmtime(p)})
    return sorted(out, key=lambda x: x["name"], reverse=True)


def prune(d: str, keep: int) -> list[str]:
    old = list_backups(d)[max(1, keep):]
    for b in old:
        os.unlink(os.path.join(d, b["name"]))
    return [b["name"] for b in old]


def last_backup_age_hours(d: str) -> float | None:
    b = list_backups(d)
    return round((time.time() - b[0]["ts"]) / 3600, 1) if b else None


def restore(path: str, config_path: str, database: str, passphrase: str = "") -> dict:
    """Put a backup back (plain .tar.gz or encrypted off-site .tar.gz.enc). Current files are kept as
    *.before-restore-<time>. Run with CareHub stopped."""
    data_dir = os.path.dirname(os.path.abspath(database))
    if path.endswith(".enc"):
        from .offsite import decrypt_file
        with tempfile.TemporaryDirectory(dir=data_dir, prefix=".dec-") as tmp:
            plain = os.path.join(tmp, "backup.tar.gz")
            decrypt_file(path, plain, passphrase)
            return restore(plain, config_path, database)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with tarfile.open(path, "r:gz") as tar:
        members = {m.name: m for m in tar.getmembers()}
        bad = [n for n, m in members.items() if n not in MEMBERS or not m.isfile()]
        if bad or "carehub.db" not in members or "facility.json" not in members:
            raise ValueError(f"not a CareHub backup (unexpected entries: {bad or 'missing carehub.db/facility.json'})")
        manifest = json.loads(tar.extractfile(members["manifest.json"]).read()) if "manifest.json" in members else {}
        with tempfile.TemporaryDirectory(dir=data_dir, prefix=".restore-") as tmp:
            for n, m in members.items():                    # names are checked above: no path traversal
                with tar.extractfile(m) as src, open(os.path.join(tmp, n), "wb") as dst:
                    shutil.copyfileobj(src, dst)
            con = sqlite3.connect(os.path.join(tmp, "carehub.db"))
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("database in the backup is damaged")
            con.close()
            targets = {"carehub.db": database, "facility.json": config_path,
                       "calibration.json": os.path.join(data_dir, "calibration.json"),
                       "vapid.pem": os.path.join(data_dir, "vapid.pem")}
            for n, target in targets.items():
                if n not in members:
                    continue
                if os.path.exists(target):
                    shutil.copy2(target, f"{target}.before-restore-{stamp}")
                if n == "carehub.db":
                    for side in ("-wal", "-shm"):           # stale WAL from the old database must not be replayed
                        if os.path.exists(target + side):
                            os.replace(target + side, f"{target}{side}.before-restore-{stamp}")
                shutil.copyfile(os.path.join(tmp, n), target)
                if n in ("carehub.db", "vapid.pem"):
                    os.chmod(target, 0o600)
    return {"restored": sorted(n for n in members if n != "manifest.json"), "manifest": manifest,
            "previous_files_suffix": f".before-restore-{stamp}"}
