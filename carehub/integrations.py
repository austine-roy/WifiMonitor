"""Outgoing integrations: nurse-call / pager gateways, PA & text-to-speech, corridor lights & buzzers, Home Assistant.

Configured in facility.json → "integrations" (Admin → Integrations). Each entry:
  {"name": "corridor-light-1", "enabled": true,
   "mode": "events" | "light",
   "severities": ["critical"], "kinds": [], "floors": ["1"],          # filters; empty = all
   "events": ["open", "escalate", "reminder", "ack", "resolve"],      # mode "events" only
   "method": "POST", "url": "http://…/{room}", "body": "…{message}…", "content_type": "application/json",
   "headers": {"Authorization": "env:HA_TOKEN"},                       # "env:NAME" = read from the environment
   "sign_env": "CAREHUB_HOOK_SECRET",                                  # optional HMAC-SHA256 signature header
   "url_off": "http://…", "off_when": "ack" | "resolve"}              # mode "light" only

mode "events": one request per alert event (pager message, PA announcement, Home Assistant webhook, chat …).
mode "light":  level-triggered – `url` when the first matching alert needs attention, `url_off` when none is left
               (a corridor dome light / buzzer on a Shelly/Tasmota relay). Re-synced at start-up.
Templates: {event} {room} {floor} {resident} {kind} {label} {severity} {message} {alert_id} {level} {status} {by}
{time}. In URLs the values are URL-encoded; in JSON bodies they are JSON-escaped.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import quote, urlparse

from .config import config_env, secret_env

log = logging.getLogger("carehub.integrations")
EVENTS = ("open", "escalate", "reminder", "ack", "resolve")
MODES = ("events", "light")


def validate(items) -> None:
    """Raise ValueError for a bad "integrations" section (used by load_config)."""
    if not isinstance(items, list):
        raise ValueError("integrations must be a list")
    names = set()
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"integration #{i + 1} must be an object")
        n = str(it.get("name", "")).strip()
        if not n or n in names:
            raise ValueError(f"integration #{i + 1}: needs a unique name")
        names.add(n)
        if it.get("mode", "events") not in MODES:
            raise ValueError(f"integration {n}: mode must be events or light")
        for k in ("url", "url_off"):
            if k == "url" or it.get(k):
                u = urlparse(str(it.get(k, "")))
                if u.scheme not in ("http", "https") or not u.netloc:
                    raise ValueError(f"integration {n}: {k} must be an http(s) URL")
        if it.get("mode") == "light" and not it.get("url_off"):
            raise ValueError(f"integration {n}: light mode needs url_off (to switch the light off)")
        bad = [e for e in it.get("events", []) if e not in EVENTS]
        if bad:
            raise ValueError(f"integration {n}: unknown events {bad}")
        if str(it.get("method", "POST")).upper() not in ("GET", "POST", "PUT"):
            raise ValueError(f"integration {n}: method must be GET, POST or PUT")
        if it.get("off_when", "ack") not in ("ack", "resolve"):
            raise ValueError(f"integration {n}: off_when must be ack or resolve")


class _Vals(dict):
    def __missing__(self, k):
        return "{" + k + "}"


class Integrations:
    def __init__(self, app):
        self.app = app
        self._seen: dict[int, tuple] = {}          # alert id -> (status, level, reminders, severity)
        self._light_on: dict[str, bool] = {}
        self._queues: dict[str, queue.Queue] = {}
        self._lock = threading.Lock()
        for a in app.store.active_alerts():          # don't re-announce what was open before a restart
            self._seen[a["id"]] = self._sig(a)

    @property
    def items(self) -> list[dict]:
        return [i for i in self.app.cfg.raw.get("integrations", []) or [] if i.get("enabled", True)]

    @staticmethod
    def _sig(a: dict) -> tuple:
        return (a.get("status"), a.get("escalation_level", -1), a.get("reminders") or 0, a.get("severity"))

    # ------------------------------------------------------------------ events
    def observe(self, a: dict) -> None:
        """Called with every published alert view; turns state changes into events."""
        if not a or "id" not in a:
            return
        with self._lock:
            old = self._seen.get(a["id"])
            new = self._sig(a)
            if old == new:
                return
            self._seen[a["id"]] = new
            if a.get("status") == "resolved":
                self._seen.pop(a["id"], None)
        ev = None
        if old is None:
            ev = "resolve" if a["status"] == "resolved" else "open"
        elif a["status"] == "resolved" and old[0] != "resolved":
            ev = "resolve"
        elif a["status"] == "acknowledged" and old[0] == "open":
            ev = "ack"
        elif new[3] != old[3] or (new[1] > old[1] and new[1] > 0):
            ev = "escalate"
        elif new[2] > old[2]:
            ev = "reminder"
        if ev:
            self.fire(a, ev)

    def fire(self, a: dict, ev: str) -> None:
        for it in self.items:
            if not self._match(it, a):
                continue
            if it.get("mode", "events") == "events":
                if ev in (it.get("events") or ["open", "escalate", "reminder"]):
                    self._enqueue(it, a, ev, it["url"], it.get("body"))
        self.sync_lights(a)

    def _match(self, it: dict, a: dict) -> bool:
        room = self.app.cfg.room(a.get("room_id", ""))
        floor = room.floor if room else a.get("floor")
        return ((not it.get("severities") or a.get("severity") in it["severities"])
                and (not it.get("kinds") or a.get("kind") in it["kinds"])
                and (not it.get("floors") or str(floor) in [str(f) for f in it["floors"]]))

    def sync_lights(self, trigger: dict | None = None, force: bool = False) -> None:
        """Light mode: on while any matching alert needs attention, off when none is left."""
        active = None
        for it in self.items:
            if it.get("mode") != "light":
                continue
            if active is None:
                active = [self.app.alert_view(x) for x in self.app.store.active_alerts()]
            need = [x for x in active if self._match(it, x)
                    and (x["status"] == "open" or (it.get("off_when", "ack") == "resolve"))]
            on = bool(need)
            if force or self._light_on.get(it["name"]) != on:
                self._light_on[it["name"]] = on
                ref = need[0] if need else (trigger or {})
                self._enqueue(it, ref, "on" if on else "off", it["url"] if on else it["url_off"],
                              it.get("body") if on else it.get("body_off"))

    # ------------------------------------------------------------------ sending
    def values(self, a: dict, ev: str) -> dict:
        room = self.app.cfg.room(a.get("room_id", ""))
        return {"event": ev, "room": a.get("room_id", ""), "floor": room.floor if room else a.get("floor", ""),
                "resident": a.get("resident", ""), "kind": a.get("kind", ""), "label": a.get("label", ""),
                "severity": a.get("severity", ""), "message": a.get("message", ""), "alert_id": a.get("id", ""),
                "level": max(0, a.get("escalation_level", 0) or 0), "status": a.get("status", ""),
                "by": a.get("acked_by") or a.get("resolved_by") or "",
                "time": time.strftime("%H:%M", time.localtime(a.get("opened_ts") or time.time()))}

    def render(self, it: dict, a: dict, ev: str, url: str, body: str | None) -> tuple[str, bytes | None, str]:
        v = self.values(a, ev)
        u = url.format_map(_Vals({k: quote(str(x), safe="") for k, x in v.items()}))
        ctype = it.get("content_type") or "application/json"
        method = str(it.get("method", "POST")).upper()
        if method == "GET":
            return u, None, ctype
        if body:
            esc = (lambda x: json.dumps(str(x))[1:-1]) if "json" in ctype else str
            data = body.format_map(_Vals({k: esc(x) for k, x in v.items()}))
        else:
            data = json.dumps({"source": "carehub", **v,
                               "text": f"{v['severity'].upper()} room {v['room']} ({v['resident']}): {v['message']}"},
                              ensure_ascii=False)
        return u, data.encode(), ctype

    def _enqueue(self, it, a, ev, url, body) -> None:
        q = self._queues.get(it["name"])
        if q is None:                                  # one ordered worker per integration (on before off)
            q = self._queues[it["name"]] = queue.Queue()
            threading.Thread(target=self._worker, args=(q,), daemon=True).start()
        q.put((dict(it), dict(a), ev, url, body))

    def _worker(self, q: queue.Queue) -> None:
        while True:
            it, a, ev, url, body = q.get()
            try:
                ok, d = self.send(it, a, ev, url, body)
            except Exception as e:                     # never let one bad template kill the worker
                ok, d = False, f"error: {e}"
            if a.get("id"):
                self.app.store.log_notification(a["id"], max(0, a.get("escalation_level", 0) or 0),
                                                f"integration:{it['name']}", ev, ok, d)
            (log.info if ok else log.warning)("integration %s %s -> %s %s", it["name"], ev, ok, d)

    def send(self, it, a, ev, url, body, retries: int = 3) -> tuple[bool, str]:
        u, data, ctype = self.render(it, a, ev, url, body)
        method = str(it.get("method", "POST")).upper()
        headers = {"User-Agent": "CareHub", **({"Content-Type": ctype} if data is not None else {})}
        for k, v in (it.get("headers") or {}).items():
            v = str(v)
            headers[str(k)] = config_env(v[4:]) if v.startswith("env:") else v
        if it.get("sign_env"):
            secret = config_env(it["sign_env"])
            if secret:
                ts = str(int(time.time()))
                mac = hmac.new(secret.encode(), ts.encode() + b"." + (data or u.encode()), hashlib.sha256).hexdigest()
                headers.update({"X-CareHub-Timestamp": ts, "X-CareHub-Signature": "sha256=" + mac})
        last = ""
        for attempt in range(retries):
            try:
                req = urllib.request.Request(u, data=data, method=method, headers=headers)
                with urllib.request.urlopen(req, timeout=float(it.get("timeout", 5))) as r:
                    return True, f"HTTP {r.status}"
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
                if 400 <= e.code < 500 and e.code != 429:
                    break                                # our request is wrong – retrying won't help
            except (urllib.error.URLError, OSError) as e:
                last = f"network: {getattr(e, 'reason', e)}"
            if attempt + 1 < retries:
                time.sleep((1, 3, 6)[attempt])
        return False, last
