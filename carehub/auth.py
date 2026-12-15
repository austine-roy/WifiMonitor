"""Staff accounts, PIN login, sessions and roles.

Roles (low -> high): nurse < senior < admin
  nurse  : live monitor, acknowledge/resolve alerts, reports, analytics
  senior : + run sleep analysis, simulate (demo), export
  admin  : + admin panel (rooms, staff, thresholds, escalation, devices)

Ways to authenticate (first match wins):
  1. Session cookie `carehub_session` or `Authorization: Bearer <session token>` (after /api/login)
  2. Shared tokens from env: CAREHUB_ADMIN_TOKEN (admin), CAREHUB_TOKEN (nurse-station kiosk)
  3. Setup mode: no staff accounts AND no env tokens -> everyone is admin (first-run only).
     Create the first admin in Admin -> Staff or with `python3 run.py --create-admin <username>`.

On a shared kiosk (token login) nurses identify themselves with username + PIN when they
acknowledge/resolve, so the audit trail names a real person.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from .config import secret_env
from dataclasses import dataclass

ROLES = {"nurse": 1, "senior": 2, "admin": 3}
SESSION_HOURS = 12
PBKDF2_ROUNDS = 200_000


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_pin(pin: str, stored: str) -> bool:
    try:
        _, rounds, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(calc.hex(), dk)
    except (ValueError, AttributeError):
        return False


def valid_pin(pin: str, role: str | None = None) -> str | None:
    """Return an error message, or None if acceptable. Admin accounts control everything: 8+ characters."""
    if not pin or len(pin) < 4 or len(pin) > 64:
        return "PIN/password must be 4-64 characters"
    if role == "admin" and len(pin) < 8:
        return "admin accounts need a password of at least 8 characters"
    if pin.isdigit() and len(set(pin)) == 1:
        return "PIN cannot be all the same digit"
    if pin in ("1234", "12345", "123456", "0123", "4321"):
        return "PIN is too easy to guess"
    return None


@dataclass
class Principal:
    name: str
    role: str
    kind: str                 # user | token | setup
    user_id: int | None = None
    username: str | None = None
    session: str | None = None
    weak_password: bool = False      # admin who must change a too-short password before using Admin

    def can(self, role: str) -> bool:
        return ROLES.get(self.role, 0) >= ROLES[role]

    def public(self) -> dict:
        return {"name": self.name, "role": self.role, "kind": self.kind, "username": self.username,
                "weak_password": self.weak_password}


class Auth:
    def __init__(self, store):
        self.store = store
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        # first-time setup: until the first account exists, only this machine or someone holding the one-time
        # code from the server log may act as admin (v1.6 – before, anyone on the network could)
        self.setup_code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
        self.setup_code_file: str | None = None

    # ---------------- throttling ----------------
    def _blocked(self, key: str, limit: int, window: float = 300) -> bool:
        now = time.time()
        with self._lock:
            lst = [t for t in self._fails.get(key, []) if now - t < window]
            self._fails[key] = lst
            return len(lst) >= limit

    def _fail(self, *keys: str) -> None:
        with self._lock:
            for k in keys:
                self._fails.setdefault(k, []).append(time.time())

    def _clear(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)

    # ---------------- users ----------------
    def verify(self, username: str, pin: str, ip: str = "") -> tuple[dict | None, str]:
        username = (username or "").strip().lower()
        if self._blocked("u:" + username, 5) or (ip and self._blocked("ip:" + ip, 20)):
            return None, "Too many attempts – wait 5 minutes"
        u = self.store.get_user(username)
        if not u or not u["active"] or not verify_pin(pin or "", u["pin_hash"]):
            self._fail("u:" + username, "ip:" + ip)
            return None, "Wrong username or PIN"
        self._clear("u:" + username)
        return u, ""

    def login(self, username: str, pin: str, ip: str = "") -> tuple[str | None, dict | None, str]:
        u, err = self.verify(username, pin, ip)
        if not u:
            return None, None, err
        tok = secrets.token_urlsafe(32)
        # we only see the plain password here: flag admins whose password is below the admin rule
        weak = u["role"] == "admin" and valid_pin(pin or "", "admin") is not None
        self.store.set_pin_weak(u["id"], weak)
        u = dict(u, pin_weak=1 if weak else 0)
        self.store.create_session(tok, u["id"], time.time() + SESSION_HOURS * 3600)
        self.store.touch_user(u["id"])
        return tok, u, ""

    def setup_mode(self) -> bool:
        return (self.store.user_count() == 0 and not secret_env("CAREHUB_TOKEN")
                and not secret_env("CAREHUB_ADMIN_TOKEN"))

    def publish_setup_code(self, path: str | None = None) -> str | None:
        """Write the code to a file (0600) while in setup mode, remove it afterwards. Returns the code or None."""
        self.setup_code_file = path or self.setup_code_file
        f = self.setup_code_file
        if not self.setup_mode():
            if f and os.path.exists(f):
                try:
                    os.unlink(f)
                except OSError:
                    pass
            return None
        if f:
            try:
                fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(self.setup_code + "\n")
            except OSError:
                pass
        return self.setup_code

    def check_setup_code(self, code: str, ip: str = "") -> bool:
        if self._blocked("setup:" + ip, 10):
            return False
        ok = hmac.compare_digest((code or "").strip().upper(), self.setup_code)
        if not ok:
            self._fail("setup:" + ip)
        return ok

    def setup_allowed(self, setup_cookie: str = "", peer: str = "") -> bool:
        """Setup-mode admin only from this machine itself or with the one-time code."""
        if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return True
        return bool(setup_cookie) and hmac.compare_digest(setup_cookie, self.setup_code)

    def identify(self, token: str, cookie_token: str, setup_cookie: str = "", peer: str = "127.0.0.1") -> Principal | None:
        for tok in (token, cookie_token):
            if not tok:
                continue
            s = self.store.get_session(tok)
            if s:
                return Principal(s["name"], s["role"], "user", s["user_id"], s["username"], tok,
                                 bool(s.get("pin_weak")) and s["role"] == "admin")
            admin_tok = secret_env("CAREHUB_ADMIN_TOKEN")
            staff_tok = secret_env("CAREHUB_TOKEN")
            if admin_tok and hmac.compare_digest(tok, admin_tok):
                return Principal("admin-token", "admin", "token")
            if staff_tok and hmac.compare_digest(tok, staff_tok):
                return Principal("nurse-station", "nurse", "token")
        if self.setup_mode() and self.setup_allowed(setup_cookie, peer):
            return Principal("setup", "admin", "setup")
        return None
