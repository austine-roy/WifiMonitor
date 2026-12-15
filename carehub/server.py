"""HTTP API + static dashboard (stdlib only). Live updates via Server-Sent Events at /api/events."""
from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import os
import queue
import re
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from .app import CareHub
from .auth import ROLES, Principal, hash_pin, valid_pin
from .report import build_report, build_resident_report, digest_text
from .notify import send_email, send_sms, send_telegram, send_voice
from .rules import ALERT_KINDS
from .sources import SCENARIOS
from .config import secret_env

log = logging.getLogger("carehub.http")
WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript", ".css": "text/css",
        ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json",
        ".webmanifest": "application/manifest+json"}
ROOM_ID = re.compile(r"^[A-Za-z0-9_\-]{1,20}$")


class ApiError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


def make_handler(hub: CareHub):
    auth = hub.auth

    def setup_checklist(https: bool) -> list[dict]:
        """Getting-started steps for a new care home, checked against the live system (plain language for managers)."""
        from .backup import backup_dir, last_backup_age_hours
        from . import offsite
        cfg, st = hub.cfg, hub.store
        users = [u for u in st.users() if u["active"]]
        sources = [r.source for r in cfg.rooms]
        named = [r for r in cfg.rooms if (r.resident or {}).get("vacant")
                 or not str((r.resident or {}).get("name", "")).startswith("Room ")]
        live_rooms = [r for r in cfg.rooms if r.source != "simulate" and hub.engine.state.get(r.id)
                      and hub.engine.state[r.id].status not in ("offline", "unknown")]
        esc = json.dumps(cfg.escalation)
        reachable = [c for c in cfg.contacts.values() if c.get("phone") or c.get("telegram_chat_id") or c.get("email")]
        try:
            bk = last_backup_age_hours(backup_dir(cfg))
        except OSError:
            bk = None
        return [
            {"id": "rooms", "done": bool(cfg.rooms) and len(named) == len(cfg.rooms), "link": "/admin#rooms",
             "title": "Add your rooms and residents",
             "why": "Every room needs the resident's name (and conditions) so alerts say who needs help."},
            {"id": "real", "done": "simulate" not in sources, "link": "/admin#rooms",
             "title": "Replace the demo rooms with real sensors",
             "why": f"{sources.count('simulate')} room(s) still show simulated residents. Set each room's data source."},
            {"id": "sensors", "done": bool(live_rooms), "link": "/admin#devices",
             "title": "Connect at least one room sensor",
             "why": "Plug in a CareHub Room Node (ESP32) – it appears under Sensors and creates its room by itself."},
            {"id": "nodekey", "done": bool(secret_env("CAREHUB_NODE_KEY")), "link": "/help#security",
             "title": "Protect the sensors with a node key",
             "why": "Set CAREHUB_NODE_KEY in .env so other devices on the WiFi can't send fake data or calls."},
            {"id": "staff", "done": any(u["role"] != "admin" for u in users), "link": "/admin#staff",
             "title": "Create accounts for your staff",
             "why": "Everyone signs in with their own name and PIN, so the log shows who responded."},
            {"id": "alerting", "done": bool(reachable) or "@duty" in esc, "link": "/admin#escalation",
             "title": "Decide who gets alerted when nobody answers",
             "why": "Add a phone number, Telegram or e-mail for the nurse station or on-call senior, or use @duty."},
            {"id": "phones", "done": bool(st.push_subscriptions()), "link": "/help#phone",
             "title": "Turn on alerts on staff phones",
             "why": "On each phone: open CareHub, tap “📱 Get alerts on this device” (needs HTTPS)."},
            {"id": "https", "done": https, "link": "/help#https",
             "title": "Use the secure address (HTTPS)",
             "why": "Needed for phone alerts and so PINs aren't sent in the clear over WiFi."},
            {"id": "backup", "done": bk is not None and bk < 36 and offsite.configured(cfg), "link": "/admin#health",
             "title": "Keep a backup copy away from this computer",
             "why": "Backups run nightly; add an encrypted off-site copy (USB disk or NAS) in case this computer fails."},
        ]

    class H(BaseHTTPRequestHandler):
        server_version = "CareHub"
        timeout = 75                  # drop idle/slow connections (SSE writes a ping every 15 s, so it stays open)
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        # ---------------- helpers ----------------
        def _token(self, q, allow_query: bool = False) -> str:
            h = self.headers.get("Authorization", "")
            if h.startswith("Bearer "):
                return h[7:]
            # ?token= only for simple devices (ingest / call / radar): tokens in URLs end up in logs and history
            return (q.get("token") or [""])[0] if allow_query else ""

        def _ip(self) -> str:
            """Real client IP. Behind the HTTPS proxy every request comes from the proxy, so trust its
            X-Forwarded-For only when CAREHUB_TRUST_PROXY=1 (set in docker-compose for the https profile)."""
            if os.environ.get("CAREHUB_TRUST_PROXY") == "1":
                xff = self.headers.get("X-Forwarded-For", "")
                if xff:
                    return xff.split(",")[0].strip()
            return self.client_address[0]

        def _cookie(self) -> str:
            c = SimpleCookie()
            try:
                c.load(self.headers.get("Cookie", ""))
            except Exception:
                return ""
            return c["carehub_session"].value if "carehub_session" in c else ""

        def _setup_cookie(self) -> str:
            c = SimpleCookie()
            try:
                c.load(self.headers.get("Cookie", ""))
            except Exception:
                return ""
            return c["carehub_setup"].value if "carehub_setup" in c else ""

        def _identify(self, q):
            # peer = the TCP peer (not X-Forwarded-For): only a browser on this machine skips the setup code
            return auth.identify(self._token(q), self._cookie(), self._setup_cookie(), self.client_address[0])

        def _principal(self, q, need: str = "nurse") -> Principal:
            p = self._identify(q)
            if p is None:
                raise ApiError(401, "login required")
            if not p.can(need):
                raise ApiError(403, f"needs {need} role")
            if need == "admin" and p.weak_password:
                raise ApiError(403, "change_password: admin accounts need a password of at least 8 characters – "
                                    "change yours (👤 menu → Change PIN) before using Admin")
            return p

        def _who(self, p: Principal, b: dict) -> str:
            """Name recorded for an alert action. Shared kiosk logins must identify with username + PIN."""
            if p.kind == "user":
                return p.name
            if b.get("username"):
                u, err = auth.verify(b.get("username", ""), str(b.get("pin", "")), self._ip())
                if not u:
                    raise ApiError(403, err)
                return u["name"]
            if p.kind == "setup" or hub.store.user_count() == 0:
                return str(b.get("by") or p.name)[:60]
            raise ApiError(428, "identify yourself: username and PIN required on a shared screen")

        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")                  # no clickjacking of the alert buttons
            self.send_header("Referrer-Policy", "same-origin")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data, code=200):
            self._send(code, json.dumps(data, default=str).encode(), "application/json")

        def _body(self) -> dict:
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if n < 0:                     # read(-1) would read until the client closes: unbounded memory
                self.close_connection = True
                raise ApiError(400, "bad Content-Length")
            if n > 2_000_000:
                raise ApiError(413, "body too large")
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                raise ApiError(400, "invalid JSON")

        def _hours(self, q, default=24.0) -> float:
            try:
                return max(0.1, min(24 * 90, float((q.get("hours") or [default])[0])))
            except ValueError:
                return default

        # ---------------- dispatch ----------------
        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def _dispatch(self, method: str):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            path = u.path.rstrip("/") or "/"
            try:
                if not path.startswith("/api/"):
                    if path == "/health":
                        return self._health()
                    return self._static(path)
                if path in ("/api/login", "/api/logout", "/api/auth", "/api/setup", "/api/kiosk"):
                    return self._login(method, path)
                if path == "/api/events":
                    self._principal(q)
                    return self._sse()
                if path.startswith("/api/family/"):
                    return self._family(method, path)          # family cookie only – never staff auth
                if path == "/api/call" and method == "POST":
                    return self._call(q)
                if path.startswith("/api/ingest/") and method == "POST":
                    return self._ingest(path, q)
                if method == "POST" and path.startswith("/api/rooms/") and path.endswith("/radar"):
                    return self._radar(path, q)
                if path.startswith("/api/admin/"):
                    p = self._principal(q, "admin")
                    return self._admin(method, path, q, p.name, p)
                return self._api(method, path, q, self._principal(q))
            except ApiError as e:
                self._json({"error": e.msg}, e.code)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                log.exception("request failed")
                self._json({"error": "internal error – see the server log"}, 500)

        def _family(self, m, path):
            from . import family as fam
            c = SimpleCookie()
            try:
                c.load(self.headers.get("Cookie", ""))
            except Exception:
                pass
            tok = c["carehub_family"].value if "carehub_family" in c else ""
            ip = self._ip()
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            if path == "/api/family/claim" and m == "POST":
                if auth._blocked("family:" + ip, 10):
                    raise ApiError(429, "too many attempts – wait 5 minutes")
                mem, stok = fam.claim(hub.store, str(self._body().get("code", "")))
                if not mem:
                    auth._fail("family:" + ip)
                    hub.store.audit("family", "family_invite_failed", {"ip": ip})
                    raise ApiError(403, "this invitation link is not valid any more – ask the care home for a new one")
                hub.store.audit(f"family:{mem['name']}", "family_invite_used", {"room": mem["room_id"], "ip": ip})
                return self._send(200, b'{"ok":true}', "application/json", {"Set-Cookie":
                                  f"carehub_family={stok}; Path=/; HttpOnly; SameSite=Strict; Max-Age={fam.SESSION_SECS}{secure}"})
            if path == "/api/family/logout" and m == "POST":
                return self._send(200, b'{"ok":true}', "application/json",
                                  {"Set-Cookie": "carehub_family=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"})
            mem = fam.member_for_session(hub.store, tok)
            if not mem:
                raise ApiError(401, "please open the invitation link from the care home again")
            room = hub.cfg.room(mem["room_id"])
            if not room:
                raise ApiError(404, "this resident is no longer listed")
            if path == "/api/family/summary" and m == "GET":
                return self._json({**fam.summary(hub, room), "me": {"name": mem["name"], "relationship": mem["relationship"]}})
            if path == "/api/family/messages":
                if m == "GET":
                    return self._json([{k: x[k] for k in ("id", "ts", "sender", "author", "text")}
                                       for x in fam.messages(hub.store, room.id)])
                if m == "POST":
                    text = str(self._body().get("text", "")).strip()
                    if not text:
                        raise ApiError(400, "message is empty")
                    if fam.family_posts_today(hub.store, mem["id"]) >= fam.MAX_FAMILY_MSGS_PER_DAY:
                        raise ApiError(429, "message limit for today reached – please phone the care home")
                    mid = fam.post(hub.store, room.id, "family", mem["name"], text, mem["id"])
                    hub.bus.publish("family", {"room_id": room.id, "id": mid, "from": mem["name"]})
                    return self._json({"ok": True})
            raise ApiError(404, "unknown endpoint")

        def _call(self, q):
            """Inbound nurse call: {"room": "101", "message": "...", "source": "..."} or {"room": "101", "cancel": true}."""
            ingest_token = secret_env("CAREHUB_INGEST_TOKEN")
            tok = self._token(q, allow_query=True)
            if not (ingest_token and hmac.compare_digest(tok, ingest_token)):
                self._principal(q)
            b = self._body()
            room = hub.cfg.room(str(b.get("room", "")))
            if not room:
                raise ApiError(404, "room not found")
            a = hub.nurse_call(room, bool(b.get("cancel")), str(b.get("message", "")),
                               str(b.get("source") or "nurse-call system")[:40])
            return self._json({"ok": True, "alert": a})

        def _ingest(self, path, q):
            ingest_token = secret_env("CAREHUB_INGEST_TOKEN")
            tok = self._token(q, allow_query=True)
            if not (ingest_token and hmac.compare_digest(tok, ingest_token)):
                self._principal(q)            # otherwise any valid login/token (or setup mode)
            rid = path.split("/")[3] if len(path.split("/")) > 3 else ""
            room = hub.cfg.room(rid)
            if not room:
                raise ApiError(404, "room not found")
            if room.source != "push":
                raise ApiError(409, f"room {rid} uses source '{room.source}', set it to 'push' in Admin")
            return self._json({"ok": True, "reading": hub.ingest(rid, self._body())})

        def _login(self, m, path):
            if path == "/api/auth" and m == "GET":
                p = self._identify({})
                return self._json({"me": p.public() if p else None, "setup_mode": auth.setup_mode(),
                                   "facility": hub.cfg.facility_name,
                                   "staff": [{"username": u["username"], "name": u["name"]}
                                             for u in hub.store.users() if u["active"]]
                                   if hub.cfg.raw.get("server", {}).get("show_staff_on_login", True) else []})
            if path == "/api/login" and m == "POST":
                b = self._body()
                tok, u, err = auth.login(b.get("username", ""), str(b.get("pin", "")), self._ip())
                if not tok:
                    hub.store.audit(str(b.get("username", ""))[:40], "login_failed", {"ip": self._ip()})
                    raise ApiError(401, err)
                hub.store.audit(u["name"], "login", {"ip": self._ip()})
                secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
                ck = (f"carehub_session={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age={12 * 3600}{secure}")
                body = json.dumps({"ok": True, "token": tok, "name": u["name"], "role": u["role"],
                                   "change_password": bool(u.get("pin_weak"))}).encode()
                return self._send(200, body, "application/json", {"Set-Cookie": ck})
            if path == "/api/kiosk" and m == "POST":
                tok = str(self._body().get("token", ""))
                ip = self._ip()
                if auth._blocked("kiosk:" + ip, 10):
                    raise ApiError(429, "too many attempts – wait 5 minutes")
                p = auth.identify(tok, "", "", "")
                if not p or p.kind != "token":
                    auth._fail("kiosk:" + ip)
                    hub.store.audit("kiosk", "kiosk_token_failed", {"ip": ip})
                    raise ApiError(401, "token not accepted")
                hub.store.audit(p.name, "kiosk_screen", {"ip": ip})
                secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
                return self._send(200, json.dumps({"ok": True, "me": p.public()}).encode(), "application/json",
                                  {"Set-Cookie": f"carehub_session={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age={30 * 86400}{secure}"})
            if path == "/api/setup" and m == "POST":
                if not auth.setup_mode():
                    raise ApiError(409, "setup is finished – sign in with your account")
                code = str(self._body().get("code", "")).strip().upper()
                if not auth.check_setup_code(code, self._ip()):
                    hub.store.audit("setup", "setup_code_failed", {"ip": self._ip()})
                    raise ApiError(403, "wrong setup code (or too many attempts – wait 5 minutes)")
                hub.store.audit("setup", "setup_code_ok", {"ip": self._ip()})
                secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
                return self._send(200, b'{"ok":true}', "application/json",
                                  {"Set-Cookie": f"carehub_setup={code}; Path=/; HttpOnly; SameSite=Strict; Max-Age=7200{secure}"})
            if path == "/api/logout" and m == "POST":
                tok = self._cookie() or self._token({})
                if tok:
                    hub.store.delete_session(tok)
                return self._send(200, b'{"ok":true}', "application/json",
                                  {"Set-Cookie": "carehub_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"})
            raise ApiError(405, "method not allowed")

        def _health(self):
            """Unauthenticated liveness probe for Docker / uptime monitors (no resident data)."""
            h = hub.health()
            self._json(h, 200 if h["ok"] else 503)

        def _radar(self, path, q):
            ingest_token = secret_env("CAREHUB_INGEST_TOKEN")
            tok = self._token(q, allow_query=True)
            if not (ingest_token and hmac.compare_digest(tok, ingest_token)):
                self._principal(q)
            room = hub.cfg.room(path.split("/")[3])
            if not room:
                raise ApiError(404, "room not found")
            lay = room.layout
            if not lay or not any(o["type"] == "radar" for o in lay.get("objects", [])):
                raise ApiError(409, f"place an 'mmWave radar' object in room {room.id}'s layout first (Live 3D → Edit layout)")
            persons = hub.ingest_radar(room, self._body().get("targets", []))
            return self._json({"ok": True, "persons": persons})

        def _static(self, path: str):
            if path == "/":
                path = "/index.html"
            if path in ("/admin", "/analytics", "/room", "/login", "/report", "/live", "/resident", "/family", "/help", "/check", "/labels", "/incident"):
                path += ".html"
            full = os.path.normpath(os.path.join(WEB, path.lstrip("/")))
            if not full.startswith(WEB + os.sep) or not os.path.isfile(full):
                raise ApiError(404, "not found")
            with open(full, "rb") as f:
                self._send(200, f.read(), MIME.get(os.path.splitext(full)[1], "application/octet-stream"))

        def _sse(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            sub = hub.bus.subscribe()
            try:
                self.wfile.write(b"retry: 3000\n\n")
                self.wfile.flush()
                while True:
                    try:
                        ev, data = sub.get(timeout=15)
                        self.wfile.write(f"event: {ev}\ndata: {data}\n\n".encode())
                    except queue.Empty:
                        # real event (not a comment) so clients can detect a dead connection
                        self.wfile.write(b"event: ping\ndata: {}\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                hub.bus.unsubscribe(sub)
                self.close_connection = True

        # ---------------- staff API ----------------
        def _api(self, m, path, q, p: Principal):
            parts = path.split("/")[2:]          # after /api/
            cfg = hub.cfg
            actor = p.name
            if m == "GET" and parts == ["summary"]:
                rooms = hub.rooms_view()
                active = hub.store.active_alerts()
                return self._json({
                    "facility": cfg.facility_name, "server_time": time.time(),
                    "uptime_secs": time.time() - hub.started,
                    "demo": any(r.source == "simulate" for r in cfg.rooms),
                    "night": {"start": cfg.night_start.strftime("%H:%M"), "end": cfg.night_end.strftime("%H:%M")},
                    "me": p.public(), "floors": sorted({r.floor for r in cfg.rooms}),
                    "counts": {
                        "rooms": len(rooms),
                        "asleep": sum(r["status"] == "asleep" for r in rooms),
                        "awake": sum(r["status"] == "awake" for r in rooms),
                        "out_of_room": sum(r["status"] == "out_of_room" for r in rooms),
                        "offline": sum(r["status"] == "offline" for r in rooms),
                        "critical": sum(a["severity"] == "critical" for a in active),
                        "warning": sum(a["severity"] == "warning" for a in active),
                    }})
            if m == "GET" and parts == ["rooms"]:
                from .family import unread_counts
                unread = unread_counts(hub.store)
                return self._json([{**r, "family_unread": unread.get(r["id"], 0)} for r in hub.rooms_view()])
            if m == "GET" and parts == ["live"]:
                from .scene import OBJECT_TYPES
                return self._json({"rooms": [{"id": r["id"], "floor": r["floor"], "resident": r["resident"],
                                              "status": r["status"], "level": r["level"], "reading": r["reading"],
                                              "alerts": r["alerts"], "scene": r["scene"]} for r in hub.rooms_view()],
                                   "object_types": {k: {"h": v[0], "z": v[1], "label": v[2]} for k, v in OBJECT_TYPES.items()},
                                   "demo": any(r.source == "simulate" for r in hub.cfg.rooms)})
            if m == "GET" and parts == ["kinds"]:
                return self._json({k: {"label": v[0], "category": v[1]} for k, v in ALERT_KINDS.items()})
            if len(parts) >= 2 and parts[0] == "rooms":
                room = cfg.room(parts[1])
                if not room:
                    raise ApiError(404, "room not found")
                if m == "GET" and len(parts) == 2:
                    return self._json({**hub.room_view(room), "thresholds": room.thresholds})
                if m == "GET" and parts[2:] == ["history"]:
                    return self._json(hub.store.history(room.id, hub.since(self._hours(q, 6))))
                if m == "GET" and parts[2:] == ["activity"]:
                    return self._json(hub.activity(room, self._hours(q, 24)))
                if m == "GET" and parts[2:] == ["sleep"]:
                    return self._json(hub.store.sleep_reports(room.id, 30))
                if m == "GET" and parts[2:] == ["fhir"]:
                    if not p.can("senior"):
                        raise ApiError(403, "exporting health records needs the senior or admin role")
                    from .fhir import build_bundle
                    try:
                        days = max(1, min(90, int((q.get("days") or [7])[0])))
                    except ValueError:
                        days = 7
                    btype = "transaction" if (q.get("type") or [""])[0] == "transaction" else "collection"
                    bundle, counts = build_bundle(hub, room, days, btype, (q.get("experimental") or ["0"])[0] == "1")
                    hub.store.audit(actor, "fhir_export", {"room": room.id, "days": days, "type": btype, **counts,
                                                           "ip": self._ip()})
                    fname = f"carehub-{room.id}-{time.strftime('%Y%m%d')}-{days}d.fhir.json"
                    return self._send(200, json.dumps(bundle, ensure_ascii=False, indent=1).encode(), "application/fhir+json",
                                      {"Content-Disposition": f'attachment; filename="{fname}"'})
                if m == "GET" and parts[2:] == ["trends"]:
                    from . import trends
                    try:
                        weeks = max(4, min(56, int((q.get("weeks") or [26])[0])))
                    except ValueError:
                        weeks = 26
                    w = trends.weekly(hub.store, room.id, weeks)
                    return self._json({"weeks": w, "changes": trends.slow_changes(w)})
                if parts[2:] == ["photo"]:
                    from . import photos
                    if m == "GET":
                        img = photos.get(hub, room.id)
                        if not img:
                            raise ApiError(404, "no photo")
                        return self._send(200, img, "image/jpeg")
                    if not p.can("senior"):
                        raise ApiError(403, "adding or removing photos needs the senior or admin role")
                    if m == "PUT":
                        try:
                            n = photos.save(hub, room.id, str(self._body().get("jpeg", "")))
                        except ValueError as e:
                            raise ApiError(400, str(e))
                        hub.store.audit(p.name, "photo_upload", {"room": room.id, "bytes": n})
                        from .app import _PHOTO_CACHE
                        _PHOTO_CACHE.clear()
                        hub.bus.publish("room", hub.room_view(room))
                        return self._json({"ok": True, "version": photos.version(hub, room.id)})
                    if m == "DELETE":
                        photos.delete(hub, room.id)
                        from .app import _PHOTO_CACHE
                        _PHOTO_CACHE.clear()
                        hub.store.audit(p.name, "photo_delete", {"room": room.id})
                        hub.bus.publish("room", hub.room_view(room))
                        return self._json({"ok": True})
                if parts[2:] == ["checks"]:
                    from . import rounds
                    if m == "GET":
                        return self._json(hub.store.checks(room.id, hub.since(self._hours(q, 24))))
                    if m == "POST":
                        b = self._body()
                        outcome = str(b.get("outcome", ""))
                        if outcome not in rounds.OUTCOMES:
                            raise ApiError(400, "outcome must be ok, attention or absent")
                        by = self._who(p, b) if p.kind != "user" else p.name
                        note = str(b.get("note", "")).strip()[:500]
                        cid = hub.store.add_check(room.id, by, outcome, note)
                        hub.store.audit(by, "room_check", {"room": room.id, "outcome": outcome})
                        if outcome == "repositioned":
                            hub.mark_repositioned(room.id, by)
                        if outcome == "attention" and note:
                            hub.store.add_note(room.id, by, f"Room check – needs attention: {note}")
                        last = hub.store.last_checks().get(room.id)
                        hub.bus.publish("check", {"room_id": room.id, **rounds.status(cfg, last)})
                        return self._json({"ok": True, "id": cid, "by": by})
                if parts[2:3] == ["family"]:
                    from . import family as fam
                    if m == "GET" and len(parts) == 3:
                        fam.mark_read(hub.store, room.id)
                        return self._json({"members": fam.members(hub.store, room.id),
                                           "messages": fam.messages(hub.store, room.id),
                                           "can_manage": p.can("senior")})
                    if m == "POST" and parts[3:] == ["messages"]:
                        b = self._body()
                        text = str(b.get("text", "")).strip()[:2000]
                        if not text:
                            raise ApiError(400, "message is empty")
                        author = self._who(p, b) if p.kind != "user" else p.name
                        fam.post(hub.store, room.id, "staff", author, text)
                        hub.store.audit(author, "family_message", {"room": room.id})
                        return self._json({"ok": True})
                    if not p.can("senior"):
                        raise ApiError(403, "inviting or removing family needs the senior or admin role")
                    if m == "POST" and parts[3:] == ["invite"]:
                        b = self._body()
                        name = str(b.get("name", "")).strip()
                        if not name:
                            raise ApiError(400, "name of the family member is required")
                        if b.get("consent") is not True:
                            raise ApiError(400, "confirm that the resident (or their representative) agrees to share")
                        mid, code = fam.invite(hub.store, room.id, name, str(b.get("relationship", "")).strip(), p.name)
                        hub.store.audit(p.name, "family_invite", {"room": room.id, "member": name, "id": mid,
                                                                  "consent_confirmed": True})
                        # the link is built by the browser from its own address (no Host-header tricks)
                        return self._json({"ok": True, "id": mid, "code": code, "expires_days": fam.INVITE_SECS // 86400})
                    if m == "DELETE" and len(parts) == 4:
                        try:
                            mid = int(parts[3])
                        except ValueError:
                            raise ApiError(400, "bad id")
                        if not fam.revoke(hub.store, room.id, mid, p.name):
                            raise ApiError(404, "no such family member")
                        hub.store.audit(p.name, "family_revoke", {"room": room.id, "id": mid})
                        return self._json({"ok": True})
                if m == "GET" and parts[2:] == ["summary"]:
                    try:
                        days = max(1, min(90, int((q.get("days") or [7])[0])))
                    except ValueError:
                        days = 7
                    return self._json(build_resident_report(hub, room, days))
                if parts[2:] == ["notes"]:
                    if m == "POST":
                        b = self._body()
                        text = str(b.get("text", "")).strip()[:2000]
                        if not text:
                            raise ApiError(400, "note is empty")
                        author = self._who(p, b) if p.kind != "user" else p.name
                        nid = hub.store.add_note(room.id, author, text)
                        hub.bus.publish("note", {"room_id": room.id, "id": nid, "author": author, "text": text, "ts": time.time()})
                        return self._json({"ok": True, "id": nid})
                    return self._json(hub.store.notes(room.id, hub.since(self._hours(q, 72))))
                if m == "GET" and parts[2:] == ["alerts"]:
                    return self._json([hub.alert_view(a) for a in hub.store.alerts(hub.since(self._hours(q, 168)), room.id)])
            if m == "GET" and parts == ["alerts"]:
                status = (q.get("status") or ["active"])[0]
                if status == "active":
                    return self._json([hub.alert_view(a) for a in hub.store.active_alerts()])
                return self._json([hub.alert_view(a) for a in
                                   hub.store.alerts(hub.since(self._hours(q, 24)), (q.get("room") or [None])[0])])
            if len(parts) >= 2 and parts[0] == "alerts":
                try:
                    aid = int(parts[1])
                except ValueError:
                    raise ApiError(400, "bad alert id")
                a = hub.store.get_alert(aid)
                if not a:
                    raise ApiError(404, "alert not found")
                if m == "GET" and len(parts) == 2:
                    return self._json({**hub.alert_view(a), "notifications": hub.store.notifications(aid)})
                if m == "POST" and parts[2:] in (["ack"], ["resolve"]):
                    b = self._body()
                    by = self._who(p, b)
                    if parts[2] == "ack":
                        hub.store.ack_alert(aid, by)
                    else:
                        hub.store.resolve_alert(aid, by, str(b.get("note", ""))[:500])
                        if a["kind"] == "reposition_due" and hub.engine.state.get(a["room_id"]):
                            hub.engine.state[a["room_id"]].last_reposition_ts = time.time()   # turned (or tried): restart the clock
                    hub.store.audit(by, "alert_" + parts[2], {"alert": aid, "note": b.get("note", "")})
                    a = hub.alert_view(hub.store.get_alert(aid))
                    hub.bus.publish("alert", a)
                    hub.alert_changed(a)
                    return self._json(a)
            if parts == ["scenarios"]:
                return self._json(SCENARIOS)
            if m == "GET" and parts == ["report"]:
                floor = (q.get("floor") or [None])[0] or None
                return self._json(build_report(hub, floor, self._hours(q, 12)))
            if parts[:1] == ["push"]:
                return self._push(m, parts[1:], p)
            if parts[:1] == ["incidents"]:
                return self._incidents(m, parts[1:], q, p)
            if m == "GET" and parts == ["trends"]:
                from . import trends
                return self._json(trends.overview(hub))
            if m == "GET" and parts == ["rounds"]:
                from . import rounds
                last = hub.store.last_checks()
                return self._json({"settings": rounds.settings(cfg),
                                   "rooms": {r.id: rounds.status(cfg, last.get(r.id)) for r in cfg.rooms}})
            if parts[:1] == ["duty"]:
                if m == "GET" and parts == ["duty"]:
                    return self._json({"on_duty": [{k: d[k] for k in ("username", "name", "role", "floor", "start_ts")}
                                                   for d in hub.store.on_duty()],
                                       "me": p.username, "floors": sorted({r.floor for r in cfg.rooms})})
                if p.kind != "user":
                    raise ApiError(400, "shifts are for personal accounts – sign in with your own name and PIN")
                if m == "POST" and parts == ["duty", "start"]:
                    fl = str(self._body().get("floor") or "").strip() or None
                    if fl and fl not in {r.floor for r in cfg.rooms}:
                        raise ApiError(400, "unknown floor")
                    hub.store.duty_start(p.username, fl)
                    hub.store.audit(p.name, "shift_start", {"floor": fl or "all"})
                    hub.bus.publish("duty", {"username": p.username})
                    return self._json({"ok": True})
                if m == "POST" and parts == ["duty", "end"]:
                    ended = hub.store.duty_end(p.username)
                    hub.store.audit(p.name, "shift_end", {"was_on_duty": ended})
                    hub.bus.publish("duty", {"username": p.username})
                    return self._json({"ok": True, "ended": ended})
            if m == "GET" and parts == ["staff"]:
                # names for the "who is responding?" picker on shared screens – signed-in screens only
                return self._json([{"username": u["username"], "name": u["name"]} for u in hub.store.users() if u["active"]])
            if m == "GET" and parts == ["me"]:
                return self._json(p.public())
            if m == "POST" and parts == ["me", "pin"]:
                if p.kind != "user":
                    raise ApiError(400, "only personal accounts have a PIN")
                b = self._body()
                u, err = auth.verify(p.username, str(b.get("old", "")), self._ip())
                if not u:
                    raise ApiError(403, err)
                new_pin = str(b.get("new", ""))
                if valid_pin(new_pin, u["role"]):
                    raise ApiError(400, valid_pin(new_pin, u["role"]))
                hub.store.save_user(u["username"], u["name"], u["role"], u["floor"], u["phone"], True, hash_pin(new_pin))
                hub.store.audit(p.name, "change_pin", {})
                return self._json({"ok": True})
            if m == "POST" and parts == ["simulate"]:
                if not p.can("senior"):
                    raise ApiError(403, "needs senior role")
                b = self._body()
                room = cfg.room(str(b.get("room", "")))
                if not room or room.source != "simulate":
                    raise ApiError(400, "room is not in simulation mode")
                if b.get("scenario") not in SCENARIOS:
                    raise ApiError(400, "unknown scenario")
                hub.simulate(room.id, b["scenario"], float(b.get("duration", 300)))
                return self._json({"ok": True})
            if m == "POST" and parts == ["sleep", "run"]:
                if not p.can("senior"):
                    raise ApiError(403, "needs senior role")
                return self._json(hub.run_sleep_reports(actor=actor))
            if m == "GET" and parts == ["sleep"]:
                return self._json(hub.store.sleep_reports(None, int((q.get("limit") or [200])[0])))
            if m == "GET" and parts == ["analytics"]:
                h = self._hours(q, 168)
                since = hub.since(h)
                names = {r.id: r.resident_name for r in cfg.rooms}
                vit = [{**v, "resident": names.get(v["room_id"], "")} for v in hub.store.vitals_summary(since)]
                return self._json({"hours": h, "vitals": vit, "alerts": hub.store.alert_stats(since),
                                   "sleep": hub.store.sleep_reports(None, 7 * max(1, len(cfg.rooms)))})
            if m == "GET" and len(parts) == 3 and parts[:2] == ["analytics", "room"]:
                return self._json(hub.store.hourly(parts[2], hub.since(self._hours(q, 168))))
            if m == "GET" and parts[:1] == ["export"]:
                return self._export(parts[1:], q)
            raise ApiError(404, "unknown endpoint")

        def _incidents(self, m, parts, q, p: Principal):
            from . import incidents as inc
            who = lambda b: self._who(p, b) if p.kind != "user" else p.name
            if m == "GET" and parts == []:
                room = (q.get("room") or [None])[0]
                days = max(1, min(3650, int((q.get("days") or [90])[0]) if str((q.get("days") or [90])[0]).isdigit() else 90))
                return self._json(inc.listing(hub.store, room, time.time() - days * 86400))
            if m == "GET" and parts == ["meta"]:
                return self._json({"kinds": inc.KINDS, "causes": inc.CAUSES, "follow_up": inc.FOLLOW_UP})
            if m == "GET" and parts == ["falls"]:
                return self._json(inc.falls_summary(hub, max(7, min(730, int((q.get("days") or [90])[0])))))
            if m == "POST" and parts == []:
                b = self._body()
                alert = hub.store.get_alert(int(b["alert_id"])) if str(b.get("alert_id", "")).isdigit() else None
                room = hub.cfg.room(alert["room_id"] if alert else str(b.get("room", "")))
                if not room:
                    raise ApiError(404, "room not found")
                by = who(b)
                iid = inc.create(hub, room, alert, by)
                hub.store.audit(by, "incident_create", {"id": iid, "room": room.id, "alert": (alert or {}).get("id")})
                return self._json({"id": iid})
            if not parts or not parts[0].isdigit():
                raise ApiError(404, "unknown endpoint")
            it = inc.get(hub.store, int(parts[0]))
            if not it or it["when_ts"] < hub.store.room_since.get(it["room_id"], 0):
                raise ApiError(404, "incident not found")
            room = hub.cfg.room(it["room_id"])
            if m == "GET" and len(parts) == 1:
                from .app import _photo_version
                return self._json({**it, "resident": room.resident if room else {}, "photo": _photo_version(hub, it["room_id"]),
                                   "missing": inc.missing(it["data"]),
                                   "can_review": p.can("senior")})
            b = self._body()
            try:
                if m == "PUT" and len(parts) == 1:
                    data = inc.update(hub.store, it, b.get("data") or {})
                    return self._json({"ok": True, "missing": inc.missing(data)})
                if m == "POST" and parts[1:] == ["submit"]:
                    if b.get("data"):
                        it["data"] = inc.update(hub.store, it, b["data"])
                    by = who(b)
                    inc.submit(hub.store, it, by)
                    hub.store.audit(by, "incident_submit", {"id": it["id"], "room": it["room_id"]})
                    return self._json({"ok": True})
                if m == "POST" and parts[1:] == ["review"]:
                    if not p.can("senior"):
                        raise ApiError(403, "reviewing incident reports needs the senior or admin role")
                    inc.review(hub.store, it, p.name, str(b.get("comment", "")))
                    hub.store.audit(p.name, "incident_review", {"id": it["id"], "room": it["room_id"]})
                    return self._json({"ok": True})
            except ValueError as e:
                raise ApiError(400, str(e))
            raise ApiError(404, "unknown endpoint")

        def _push(self, m, parts, p: Principal):
            push = hub.push
            who = p.username or p.name
            if m == "GET" and parts == []:
                return self._json({"available": bool(push), "public_key": push.public_key if push else None,
                                   "devices": len(hub.store.push_subscriptions(who)) if push else 0})
            if not push:
                raise ApiError(501, "Web Push needs the 'cryptography' package (included in the Docker image)")
            b = self._body()
            ep = str(b.get("endpoint", ""))
            if m == "POST" and parts == ["subscribe"]:
                from .webpush import endpoint_ok
                keys = b.get("keys") or {}
                if not endpoint_ok(ep) or not keys.get("p256dh") or not keys.get("auth"):
                    raise ApiError(400, "not a browser push subscription")
                hub.store.push_subscribe(ep, str(keys["p256dh"])[:200], str(keys["auth"])[:100], who,
                                         self.headers.get("User-Agent", ""))
                hub.store.audit(who, "push_subscribe", {"device": self.headers.get("User-Agent", "")[:80]})
                return self._json({"ok": True})
            if m == "POST" and parts == ["unsubscribe"]:
                hub.store.push_remove(ep)
                return self._json({"ok": True})
            if m == "POST" and parts == ["test"]:
                subs = [s for s in hub.store.push_subscriptions(who) if not ep or s["endpoint"] == ep]
                if not subs:
                    raise ApiError(404, "this device is not subscribed")
                res = [push.send(s, {"title": "CareHub test", "body": "Alerts will reach this device even when "
                                     "the app is closed.", "tag": "test", "url": "/"}, ttl=300) for s in subs]
                return self._json({"results": [{"ok": ok, "detail": d} for ok, d in res]})
            raise ApiError(404, "unknown endpoint")

        def _export(self, parts, q):
            h = self._hours(q, 24)
            buf = io.StringIO()

            class SafeWriter:
                """Neutralise spreadsheet formula injection (cells starting with = + - @ from free-text notes)."""
                def __init__(self, f):
                    self.w = csv.writer(f)

                def writerow(self, row):
                    self.w.writerow(["'" + c if isinstance(c, str) and c[:1] in ("=", "+", "-", "@") else c for c in row])
            w = SafeWriter(buf)
            if parts == ["readings.csv"]:
                rooms = [(q.get("room") or [None])[0]] if q.get("room") else [r.id for r in hub.cfg.rooms]
                w.writerow(["room_id", "time", "present", "heart_bpm", "breathing_bpm", "motion", "sleeping", "online"])
                for rid in rooms:
                    for r in hub.store.history(rid, hub.since(h)):
                        w.writerow([rid, time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])), r["present"],
                                    r["heart_bpm"], r["breathing_bpm"], r["motion"], r["sleeping"], r["online"]])
            elif parts == ["alerts.csv"]:
                w.writerow(["id", "room_id", "resident", "kind", "severity", "message", "status", "opened",
                            "acked", "acked_by", "response_secs", "resolved", "resolved_by", "note"])
                fmt = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else ""
                for a in hub.store.alerts(hub.since(h), limit=100000):
                    w.writerow([a["id"], a["room_id"], a["resident"], a["kind"], a["severity"], a["message"],
                                a["status"], fmt(a["opened_ts"]), fmt(a["acked_ts"]), a["acked_by"] or "",
                                round(a["acked_ts"] - a["opened_ts"]) if a["acked_ts"] else "",
                                fmt(a["resolved_ts"]), a["resolved_by"] or "", a["note"] or ""])
            elif parts == ["sleep.csv"]:
                keys = ["asleep_hours", "in_bed_hours", "efficiency", "wake_episodes", "out_of_room_episodes",
                        "apnea_per_hour", "sleep_hr_avg", "sleep_br_avg", "score", "poor"]
                w.writerow(["room_id", "night"] + keys + ["reasons"])
                for s in hub.store.sleep_reports(None, 100000):
                    d = s["data"]
                    w.writerow([s["room_id"], s["night"]] + [d.get(k, "") for k in keys] + ["; ".join(d.get("reasons", []))])
            else:
                raise ApiError(404, "unknown export")
            self._send(200, buf.getvalue().encode(), "text/csv; charset=utf-8",
                       {"Content-Disposition": f'attachment; filename="{parts[0]}"'})

        # ---------------- admin API ----------------
        def _admin(self, m, path, q, actor, p: Principal):
            parts = path.split("/")[3:]          # after /api/admin/
            if len(parts) == 3 and parts[0] == "rooms" and parts[2] in ("move-out", "move-in") and m == "POST":
                from . import residents
                room = hub.cfg.room(parts[1])
                if not room:
                    raise ApiError(404, "room not found")
                b = self._body()
                try:
                    if parts[2] == "move-out":
                        if (room.resident or {}).get("vacant"):
                            raise ApiError(409, "the room is already empty")
                        reason = str(b.get("reason", "moved"))
                        if reason not in residents.REASONS:
                            raise ApiError(400, "reason must be moved, hospital, deceased or other")
                        return self._json(residents.move_out(hub, room, reason, actor))
                    return self._json(residents.move_in(hub, room, b.get("resident") or {}, actor))
                except ValueError as e:
                    raise ApiError(400, str(e))
            if parts[:1] == ["archives"]:
                from . import residents
                d = residents.archive_dir(hub.cfg)
                if m == "GET" and len(parts) == 1:
                    rows = hub.store._q("SELECT room_id, resident, start_ts, end_ts, reason, ended_by, archive FROM residencies "
                                        "WHERE archive IS NOT NULL AND archive<>'' ORDER BY end_ts DESC")
                    return self._json(rows)
                if m == "GET" and len(parts) == 2 and re.match(r"^resident-[A-Za-z0-9_\-]{1,20}-\d{8}-\d{6}\.tar\.gz$", parts[1]):
                    full = os.path.join(d, parts[1])
                    if not os.path.isfile(full):
                        raise ApiError(404, "no such archive")
                    hub.store.audit(actor, "resident_archive_download", {"name": parts[1], "ip": self._ip()})
                    with open(full, "rb") as f:
                        return self._send(200, f.read(), "application/gzip", {"Content-Disposition": f'attachment; filename="{parts[1]}"'})
                raise ApiError(404, "unknown archive request")
            if m == "GET" and parts == ["checklist"]:
                return self._json(setup_checklist(self.headers.get("X-Forwarded-Proto") == "https"))
            if m == "POST" and parts == ["integrations", "test"]:
                from .integrations import validate
                b = self._body()
                it = b.get("integration") or {}
                try:
                    validate([it])
                except ValueError as e:
                    raise ApiError(400, str(e))
                ev = b.get("event", "open")
                room = hub.cfg.rooms[0] if hub.cfg.rooms else None
                sample = {"id": 0, "room_id": room.id if room else "101", "resident": room.resident_name if room else "Test",
                          "kind": "call_button", "label": "Call button", "severity": "critical", "status": "open",
                          "message": "TEST – please ignore", "escalation_level": 0, "opened_ts": time.time()}
                url = it["url_off"] if ev == "off" else it["url"]
                ok, d = hub.integrations.send(it, sample, ev, url, it.get("body_off") if ev == "off" else it.get("body"), retries=1)
                hub.store.audit(actor, "integration_test", {"name": it.get("name"), "event": ev, "ok": ok})
                return self._json({"ok": ok, "detail": d,
                                   "request": hub.integrations.render(it, sample, ev, url, it.get("body"))[0]})
            if parts[:1] == ["backups"]:
                from .backup import NAME, backup_dir, create_backup, list_backups
                d = backup_dir(hub.cfg)
                from . import offsite
                if m == "POST" and parts[1:] == ["offsite"]:
                    if not offsite.configured(hub.cfg):
                        raise ApiError(400, "no off-site target configured (server.offsite in facility.json)")
                    latest = list_backups(d)
                    if not latest:
                        raise ApiError(404, "no backup yet – press Back up now first")
                    return self._json({"results": offsite.copy_offsite(hub, os.path.join(d, latest[0]["name"]))})
                if m == "GET" and len(parts) == 1:
                    o = hub.cfg.raw.get("server", {}).get("offsite") or {}
                    return self._json({"dir": d, "keep": int(hub.cfg.raw.get("server", {}).get("backup_keep", 14)),
                                       "offsite": {"configured": offsite.configured(hub.cfg),
                                                   "targets": [n for n, _ in offsite.targets(hub.cfg)],
                                                   "where": o.get("webdav_url") or o.get("dir") or "",
                                                   "passphrase_set": len(secret_env("CAREHUB_BACKUP_PASSPHRASE")) >= 12,
                                                   "last_ok_hours": offsite.last_success_hours(hub),
                                                   "status": getattr(hub, "offsite_status", {})},
                                       "time": hub.cfg.raw.get("server", {}).get("backup_time", "03:30"),
                                       "backups": list_backups(d)})
                if m == "POST" and len(parts) == 1:
                    return self._json(create_backup(hub, f"manual ({actor})"))
                if m == "GET" and len(parts) == 2 and NAME.match(parts[1]):
                    full = os.path.join(d, parts[1])
                    if not os.path.isfile(full):
                        raise ApiError(404, "no such backup")
                    hub.store.audit(actor, "backup_download", {"name": parts[1], "ip": self._ip()})
                    with open(full, "rb") as f:
                        return self._send(200, f.read(), "application/gzip",
                                          {"Content-Disposition": f'attachment; filename="{parts[1]}"'})
                raise ApiError(404, "unknown backup request")
            if m == "POST" and parts == ["rooms", "generate"]:
                b = self._body()
                try:
                    start, end = int(b.get("start")), int(b.get("end", b.get("start")))
                except (TypeError, ValueError):
                    raise ApiError(400, "start and end must be room numbers")
                if end < start or end - start >= 300:
                    raise ApiError(400, "end must be ≥ start, at most 300 rooms at once")
                src = b.get("source", "esp32")
                if src not in ("esp32", "simulate", "push", "ruview", "mqtt"):
                    raise ApiError(400, "unknown source")
                prefix, floor = str(b.get("prefix", "")).strip(), (str(b.get("floor", "")).strip() or None)
                ids = [f"{prefix}{n}" for n in range(start, end + 1)]
                try:
                    return self._json(hub.generate_rooms(ids, floor, src, actor))
                except ValueError as e:
                    raise ApiError(400, f"invalid configuration: {e}")
            if m == "GET" and parts == ["users"]:
                return self._json({"users": hub.store.users(), "roles": list(ROLES)})
            if parts[:1] == ["users"] and len(parts) == 2:
                uname = parts[1].strip().lower()
                if not ROOM_ID.match(uname):
                    raise ApiError(400, "username: 1-20 letters/digits/-/_")
                if m == "PUT":
                    b = self._body()
                    role = b.get("role", "nurse")
                    if role not in ROLES:
                        raise ApiError(400, "role must be " + "|".join(ROLES))
                    if not str(b.get("name", "")).strip():
                        raise ApiError(400, "name is required")
                    pin = str(b.get("pin") or "")
                    if pin and valid_pin(pin, role):
                        raise ApiError(400, valid_pin(pin, role))
                    existing = hub.store.get_user(uname)
                    if role == "admin" and not pin and (not existing or existing["role"] != "admin"):
                        raise ApiError(400, "set a password of at least 8 characters when making someone an admin")
                    active = bool(b.get("active", True))
                    if existing and existing["role"] == "admin" and (role != "admin" or not active):
                        others = [u for u in hub.store.users() if u["role"] == "admin" and u["active"] and u["username"] != uname]
                        if not others:
                            raise ApiError(400, "keep at least one active admin")
                    try:
                        hub.store.save_user(uname, str(b["name"]).strip()[:60], role, b.get("floor") or None,
                                            b.get("phone") or None, active, hash_pin(pin) if pin else None)
                    except ValueError as e:
                        raise ApiError(400, str(e))
                    hub.store.audit(actor, "save_user", {"user": uname, "role": role, "active": active, "pin_changed": bool(pin)})
                    auth.publish_setup_code()            # first account made -> setup ends, code file removed
                    return self._json({"ok": True})
                if m == "DELETE":
                    u = hub.store.get_user(uname)
                    if not u:
                        raise ApiError(404, "user not found")
                    if u["role"] == "admin" and len([x for x in hub.store.users() if x["role"] == "admin" and x["active"]]) <= 1:
                        raise ApiError(400, "keep at least one active admin")
                    if p.username == uname:
                        raise ApiError(400, "you cannot delete your own account")
                    hub.store.delete_user(uname)
                    hub.store.audit(actor, "delete_user", {"user": uname})
                    return self._json({"ok": True})
            if m == "GET" and parts == ["config"]:
                with open(hub.config_path, encoding="utf-8") as f:
                    return self._json(json.load(f))
            if m == "PUT" and parts == ["config"]:
                self._save(self._body(), actor, "replace_config")
                return self._json({"ok": True})
            if m == "GET" and parts == ["audit"]:
                return self._json(hub.store.audit_log(int((q.get("limit") or [300])[0])))
            if m == "GET" and parts == ["health"]:
                now = time.time()
                return self._json([{
                    "room_id": r.id, "source": r.source, "url": r.ruview_url,
                    "status": hub.engine.state[r.id].status if r.id in hub.engine.state else "unknown",
                    "last_online_secs_ago": round(now - hub.engine.state[r.id].last_online_ts)
                    if r.id in hub.engine.state and hub.engine.state[r.id].last_online_ts else None,
                    "token_set": bool(r.ruview_token)} for r in hub.cfg.rooms])
            if m == "POST" and parts == ["digest"]:
                res = hub.send_digest(actor)
                return self._json(res)
            if m == "GET" and parts == ["channels"]:
                env = lambda *k: all(os.environ.get(x) for x in k)
                return self._json({"telegram": env("TELEGRAM_BOT_TOKEN"),
                                   "sms": env("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM"),
                                   "voice": env("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM"),
                                   "email": env("SMTP_HOST"), "webhook": env("ALERT_WEBHOOK_URL"),
                                   "dashboard": True})
            if m == "POST" and parts == ["test-notify"]:
                b = self._body()
                c = hub.cfg.contacts.get(b.get("contact", ""))
                if not c:
                    raise ApiError(404, "contact not found")
                text = f"CareHub test message from {hub.cfg.facility_name}. Sent by {actor}."
                fn = {"telegram": lambda: send_telegram(c, text), "sms": lambda: send_sms(c, text),
                      "voice": lambda: send_voice(c, text), "email": lambda: send_email(c, "[CareHub] Test", text)}
                ch = b.get("channel")
                if ch not in fn:
                    raise ApiError(400, "channel must be telegram|sms|voice|email")
                ok, detail = fn[ch]()
                hub.store.audit(actor, "test_notify", {"contact": b.get("contact"), "channel": ch, "ok": ok})
                return self._json({"ok": ok, "detail": detail})

            if m == "GET" and parts == ["devices"]:
                devs = hub.esp32.devices() if hub.esp32 else []
                assigned = {}
                for r in hub.cfg.rooms:
                    if r.source == "esp32":
                        for nid in r.esp32.get("nodes", []):
                            assigned[nid] = r.id
                for d in devs:
                    d["assigned_room"] = assigned.get(d["node"]) or next(
                        (r.id for r in hub.cfg.rooms if r.source == "esp32" and not r.esp32.get("nodes")
                         and r.id == d["room"]), None)
                return self._json({"udp_port": hub.cfg.esp32_udp_port, "devices": devs,
                                   "calibrating": list(hub.esp32.calibrating) if hub.esp32 else []})
            if parts == ["layout", "apply-all"] and m == "POST":
                from .scene import validate_layout
                try:
                    lay = validate_layout(self._body().get("layout"))
                except (ValueError, TypeError) as e:
                    raise ApiError(400, str(e))
                raw = self._load_raw()
                for r in raw.get("rooms", []):
                    r["layout"] = lay
                self._save(raw, actor, "layout_apply_all", {"rooms": len(raw.get("rooms", []))})
                return self._json({"ok": True})
            if m in ("PUT", "DELETE") and len(parts) == 3 and parts[0] == "rooms" and parts[2] == "layout":
                from .scene import validate_layout
                raw = self._load_raw()
                target = next((r for r in raw.get("rooms", []) if str(r["id"]) == parts[1]), None)
                if not target:
                    raise ApiError(404, "room not found")
                if m == "DELETE":
                    target.pop("layout", None)
                else:
                    try:
                        target["layout"] = validate_layout(self._body())
                    except (ValueError, TypeError) as e:
                        raise ApiError(400, str(e))
                self._save(raw, actor, "save_layout", {"room": parts[1]})
                return self._json({"ok": True})
            if m == "POST" and len(parts) == 3 and parts[0] == "rooms" and parts[2] == "calibrate":
                room = hub.cfg.room(parts[1])
                if not room or room.source != "esp32":
                    raise ApiError(400, "calibration applies to rooms with source 'esp32'")
                secs = float(self._body().get("secs", 60))
                hub.esp32.start_calibration(room.id, max(20, min(300, secs)))
                hub.store.audit(actor, "calibrate", {"room": room.id, "secs": secs})
                return self._json({"ok": True, "secs": secs})

            cfg_raw = self._load_raw()
            if m == "POST" and len(parts) == 3 and parts[0] == "devices" and parts[2] == "cmd":
                cmd = self._body().get("cmd")
                if cmd not in ("identify", "reboot"):
                    raise ApiError(400, "cmd must be identify or reboot")
                ok = bool(hub.esp32) and hub.esp32.send_cmd(parts[1], cmd)
                hub.store.audit(actor, "node_cmd", {"node": parts[1], "cmd": cmd, "ok": ok})
                if not ok:
                    raise ApiError(404, "node not found or not reachable")
                return self._json({"ok": True})
            if m == "POST" and parts == ["devices", "assign"]:
                b = self._body()
                node, rid = str(b.get("node", "")), str(b.get("room", ""))
                if not node:
                    raise ApiError(400, "node is required")
                for r in cfg_raw.get("rooms", []):       # a node belongs to one room only
                    nodes = (r.get("esp32") or {}).get("nodes", [])
                    if node in nodes:
                        nodes.remove(node)
                if rid:
                    target = next((r for r in cfg_raw.get("rooms", []) if str(r["id"]) == rid), None)
                    if not target:
                        raise ApiError(404, "room not found")
                    target["source"] = "esp32"
                    target.setdefault("esp32", {}).setdefault("nodes", []).append(node)
                self._save(cfg_raw, actor, "assign_device", {"node": node, "room": rid})
                return self._json({"ok": True})
            if parts[:1] == ["rooms"]:
                if m == "POST" and len(parts) == 1:          # add or update
                    b = self._body()
                    rid = str(b.get("id", "")).strip()
                    if not ROOM_ID.match(rid):
                        raise ApiError(400, "room id must be 1-20 letters/digits/-/_")
                    if not str((b.get("resident") or {}).get("name", "")).strip():
                        raise ApiError(400, "resident name is required")
                    rooms = [r for r in cfg_raw.get("rooms", []) if str(r["id"]) != rid]
                    original = b.pop("original_id", None)
                    if original and original != rid:
                        rooms = [r for r in rooms if str(r["id"]) != str(original)]
                    rooms.append(b)
                    rooms.sort(key=lambda r: (str(r.get("floor", "")), str(r["id"])))
                    cfg_raw["rooms"] = rooms
                    self._save(cfg_raw, actor, "save_room", {"room": rid})
                    return self._json({"ok": True})
                if m == "DELETE" and len(parts) == 2:
                    before = len(cfg_raw.get("rooms", []))
                    cfg_raw["rooms"] = [r for r in cfg_raw.get("rooms", []) if str(r["id"]) != parts[1]]
                    if len(cfg_raw["rooms"]) == before:
                        raise ApiError(404, "room not found")
                    self._save(cfg_raw, actor, "delete_room", {"room": parts[1]})
                    return self._json({"ok": True})
            if parts[:1] == ["contacts"] and len(parts) == 2:
                key = parts[1]
                if not ROOM_ID.match(key):
                    raise ApiError(400, "contact key must be letters/digits/-/_")
                if m == "PUT":
                    cfg_raw.setdefault("contacts", {})[key] = self._body()
                    self._save(cfg_raw, actor, "save_contact", {"contact": key})
                    return self._json({"ok": True})
                if m == "DELETE":
                    cfg_raw.get("contacts", {}).pop(key, None)
                    self._save(cfg_raw, actor, "delete_contact", {"contact": key})
                    return self._json({"ok": True})
            if m == "PUT" and len(parts) == 2 and parts[0] == "section":
                if parts[1] not in ("facility", "defaults", "escalation", "floors", "server", "mqtt", "integrations"):
                    raise ApiError(400, "unknown section")
                cfg_raw[parts[1]] = self._body()
                self._save(cfg_raw, actor, "save_section", {"section": parts[1]})
                return self._json({"ok": True})
            raise ApiError(404, "unknown admin endpoint")

        def _load_raw(self) -> dict:
            with open(hub.config_path, encoding="utf-8") as f:
                return json.load(f)

        def _save(self, raw: dict, actor: str, action: str, detail: dict | None = None):
            """Validate -> back up -> atomic replace -> hot reload (see CareHub.save_config)."""
            try:
                hub.save_config(raw, actor, action, detail)
            except ValueError as e:
                raise ApiError(400, f"invalid configuration: {e}")

    return H


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, TimeoutError, OSError)):
            return                         # client went away / idle timeout: not an error worth a traceback
        super().handle_error(request, client_address)


def serve(hub: CareHub) -> None:
    httpd = _Server((hub.cfg.host, hub.cfg.port), make_handler(hub))
    httpd.daemon_threads = True
    log.info("CareHub dashboard on http://%s:%s", "localhost" if hub.cfg.host == "0.0.0.0" else hub.cfg.host,
             hub.cfg.port)
    if not secret_env("CAREHUB_NODE_KEY"):
        log.warning("CAREHUB_NODE_KEY is not set: any device on the WiFi can send sensor data or fake a call button")
    code = hub.auth.publish_setup_code(os.path.join(os.path.dirname(os.path.abspath(hub.cfg.database)), "setup-code.txt"))
    if code:
        log.warning("=" * 72)
        log.warning("FIRST-TIME SETUP: no staff accounts yet. Open http://<this server>:%s/login and enter", hub.cfg.port)
        log.warning("the setup code  %s  to create the first admin. Also in data/setup-code.txt", code)
        log.warning("(Docker: docker compose exec carehub cat /app/data/setup-code.txt). Not needed without Docker")
        log.warning("in a browser on the server itself. The code stops working once the first account exists.")
        log.warning("=" * 72)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        hub.stop()
        httpd.server_close()
