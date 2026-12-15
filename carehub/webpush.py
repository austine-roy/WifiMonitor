"""Web Push (RFC 8030/8291/8292) so phones get critical alerts while the CareHub app is closed.

Self-contained: VAPID ES256 signing + aes128gcm payload encryption with the `cryptography` package (optional
dependency, like paho-mqtt – installed in the Docker image). Without it, Web Push is simply unavailable.

The payload is end-to-end encrypted for the device; the browser vendor's push service (Google FCM, Apple, Mozilla,
Microsoft) only sees the device endpoint, size and timing. CareHub only sends to those services (no SSRF).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

log = logging.getLogger("carehub.push")

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    AVAILABLE = True
except ImportError:              # pragma: no cover - depends on the install
    AVAILABLE = False

# push services of the browsers people actually use; anything else is refused
ALLOWED_HOST_SUFFIXES = ("fcm.googleapis.com", "android.googleapis.com", "push.apple.com",
                         "push.services.mozilla.com", "notify.windows.com")


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def b64u_dec(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def endpoint_ok(url: str) -> bool:
    try:
        u = urlparse(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return (u.scheme == "https" and len(url) <= 1024 and u.port in (None, 443)
            and any(host == s or host.endswith("." + s) for s in ALLOWED_HOST_SUFFIXES))


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]   # length <= 32: one block


def encrypt(payload: bytes, p256dh: str, auth: str, salt: bytes | None = None, as_key=None) -> bytes:
    """RFC 8291 aes128gcm body (single record) for one subscription."""
    ua_pub = b64u_dec(p256dh)
    auth_secret = b64u_dec(auth)
    if len(ua_pub) != 65 or len(auth_secret) < 16:
        raise ValueError("bad subscription keys")
    as_key = as_key or ec.generate_private_key(ec.SECP256R1())
    as_pub = as_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = as_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_pub))
    ikm = _hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    salt = salt or os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    ct = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)            # \x02 = last (only) record
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_pub)]) + as_pub + ct


class WebPush:
    def __init__(self, store, key_path: str):
        self.store = store
        self.key_path = key_path
        self.subject = os.environ.get("CAREHUB_VAPID_SUBJECT", "mailto:admin@example.org")
        self._key = self._load_or_create()
        self.public_key = b64u(self._key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))

    def _load_or_create(self):
        if os.path.exists(self.key_path):
            with open(self.key_path, "rb") as f:
                return serialization.load_pem_private_key(f.read(), None)
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        os.makedirs(os.path.dirname(self.key_path) or ".", exist_ok=True)
        fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        log.info("Created Web Push (VAPID) key %s", self.key_path)
        return key

    def _vapid(self, endpoint: str) -> str:
        u = urlparse(endpoint)
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
        body = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600,
                                "sub": self.subject}, separators=(",", ":")).encode())
        r, s = decode_dss_signature(self._key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
        sig = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return f"vapid t={head}.{body}.{sig}, k={self.public_key}"

    def send(self, sub: dict, data: dict, ttl: int = 3600, urgency: str = "high") -> tuple[bool, str]:
        """Send one notification. Removes subscriptions the push service says are gone (404/410)."""
        if not endpoint_ok(sub["endpoint"]):
            return False, "endpoint not allowed"
        try:
            body = encrypt(json.dumps(data, ensure_ascii=False).encode()[:3000], sub["p256dh"], sub["auth"])
        except (ValueError, TypeError) as e:
            return False, f"bad keys: {e}"
        req = urllib.request.Request(sub["endpoint"], data=body, method="POST", headers={
            "Authorization": self._vapid(sub["endpoint"]), "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream", "TTL": str(ttl), "Urgency": urgency,
            "Topic": str(data.get("tag", "carehub"))[:32].replace(" ", "-")})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                self.store.push_ok(sub["endpoint"])
                return True, f"HTTP {r.status}"
        except urllib.error.HTTPError as e:
            if e.code in (404, 410):
                self.store.push_remove(sub["endpoint"])
                return False, f"HTTP {e.code} – subscription expired, removed"
            return False, f"HTTP {e.code} {e.read()[:200].decode(errors='replace')}"
        except (urllib.error.URLError, OSError) as e:
            return False, f"network: {e}"

    def targets(self, floor: str | None, level: int = 0, offduty_level: int = 2) -> list[dict]:
        """Devices to notify for an alert on `floor` at escalation `level`.
        With staff on duty: level 0 -> on-duty staff of that floor (or of all floors; if none, everyone on duty),
        level 1 -> everyone on duty, level >= offduty_level -> every subscribed device (wake people up).
        Nobody on duty (or none of them has push on): the account's home floor decides, as before v1.6."""
        subs = self.store.push_subscriptions()
        duty = {d["username"]: d.get("floor") for d in self.store.on_duty()}
        if duty and level < offduty_level:
            if level == 0 and floor:
                local = [u for u, f in duty.items() if not f or str(f) == str(floor)]
                users = set(local or duty)
            else:
                users = set(duty)
            picked = [s for s in subs if s.get("username") in users]
            if picked:
                return picked
        if level > 0 or not floor:
            return subs
        floors = {u["username"]: u.get("floor") for u in self.store.users()}
        return [s for s in subs if not floors.get(s.get("username")) or str(floors.get(s["username"])) == str(floor)]
