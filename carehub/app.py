"""CareHub core: polls every room, runs rules, manages alert lifecycle, schedules sleep reports."""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from .auth import Auth
from .config import Config, load_config
from .notify import Escalator, Notifier
from .rules import ALERT_KINDS, RuleEngine, _conf_ok, analyze_sleep, night_window
from .scene import SceneTracker
from .sources import RuViewRestSource, Simulator, empty_reading
from .store import Store

log = logging.getLogger("carehub")
SEV_RANK = {"info": 0, "warning": 1, "critical": 2}


class Bus:
    """Tiny pub/sub used to push live updates to dashboards (Server-Sent Events)."""

    def __init__(self):
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()
        self.on_alert = None            # observer for every alert change (integrations)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=1000)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def publish(self, event: str, data: dict) -> None:
        if event == "alert" and self.on_alert:
            try:
                self.on_alert(data)
            except Exception:
                log.exception("alert observer failed")
        msg = (event, json.dumps(data, default=str))
        with self._lock:
            for q in list(self._subs):
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    pass


class CareHub:
    def __init__(self, config_path: str, simulate: bool = False):
        self.config_path = config_path
        self.force_simulate = simulate
        self.cfg: Config = load_config(config_path, force_simulate=simulate)
        self.store = Store(self.cfg.database)
        self.store.rollup_days = int(self.cfg.raw.get("server", {}).get("rollup_days", 400))
        self.bus = Bus()
        self.auth = Auth(self.store)
        self.scenes = SceneTracker()
        self.scene: dict[str, dict] = {}
        self.engine = RuleEngine(self.cfg)
        self.notifier = Notifier(self)
        from .integrations import Integrations
        self.integrations = Integrations(self)
        self.bus.on_alert = self.integrations.observe
        self.push = None
        try:
            from .webpush import AVAILABLE, WebPush
            if AVAILABLE:
                self.push = WebPush(self.store, os.path.join(os.path.dirname(os.path.abspath(self.cfg.database)),
                                                             "vapid.pem"))
        except Exception:
            log.exception("Web Push unavailable")
        self.escalator = Escalator(self)
        self.sim = Simulator(self.cfg)
        self.esp32 = None
        self._save_lock = threading.RLock()
        self._auto_done: set = set()
        self.pushed: dict[str, dict] = {}            # room -> last reading posted to /api/ingest
        self.radar: dict[str, dict] = {}             # room -> {"ts", "persons"} from an mmWave radar
        self._build_sources()
        self._last_hist: dict[str, float] = {}
        self._clear: dict[tuple[str, str], float] = {}
        self._stop = threading.Event()
        self._last_sleep_day = None
        self._last_digest_day = None
        # first start after backup_time: back up now only if there's no backup from the last 20 h (see loop)
        self._last_backup_day = None
        self._last_purge = 0.0
        self.started = time.time()
        self.last_poll_ts = 0.0
        self._last_hb = 0.0
        self._room_sig: dict[str, tuple] = {}
        self.lock = threading.RLock()

    # ------------------------------------------------------------------
    def _build_sources(self) -> None:
        self.rest = {r.id: RuViewRestSource(r) for r in self.cfg.rooms if r.source == "ruview"}
        self.mqtt = None
        if any(r.source == "mqtt" for r in self.cfg.rooms):
            try:
                from .sources import MqttHub
                self.mqtt = MqttHub(self.cfg)
            except ImportError:
                log.error("Rooms use source=mqtt but paho-mqtt is not installed: pip install paho-mqtt")
        if self.esp32 is None:
            # always listen so new boards show up in Admin -> Devices before they are assigned
            from .esp32 import Esp32Hub
            self.esp32 = Esp32Hub(self.cfg.esp32_udp_port,
                                  os.path.join(os.path.dirname(self.cfg.database) or ".", "calibration.json"),
                                  on_radar=self._node_radar, on_button=self._node_button,
                                  on_node=self._node_seen)
            try:
                self.esp32.start()
            except OSError as e:
                log.error("Cannot listen on UDP %s for ESP32 nodes: %s", self.cfg.esp32_udp_port, e)
        for r in self.cfg.rooms:
            if r.id not in self.sim.base:
                self.sim.base[r.id] = {"hr": 70, "br": 15, "phase": 0}
                self.sim.walk[r.id] = {"away_until": 0.0, "awake_until": 0.0}
        old_pool = getattr(self, "pool", None)
        if old_pool:
            old_pool.shutdown(wait=False)
        self.pool = ThreadPoolExecutor(max_workers=min(32, max(4, len(self.cfg.rooms))))

    def reload(self, actor: str = "admin") -> None:
        """Re-read facility.json after an admin edit; keeps live state for unchanged rooms."""
        with self.lock:
            port = self.cfg.port                          # keep a --port override from the command line
            self.cfg = load_config(self.config_path, force_simulate=self.force_simulate)
            self.cfg.port = port
            self.engine.cfg = self.cfg
            for r in self.cfg.rooms:
                self.engine.ensure_room(r.id)
            self.sim.cfg = self.cfg
            self._build_sources()
        self.store.audit(actor, "config_reload", {"rooms": len(self.cfg.rooms)})
        self.bus.publish("config", {"rooms": len(self.cfg.rooms)})

    def read_room(self, room) -> dict:
        r = self._read_source(room)
        rad = self.radar.get(room.id)
        if rad and time.time() - rad["ts"] < 6 and r.get("online"):
            # radar adds positions to whatever measures vitals; LD2450 can lose a person lying very still,
            # so an empty radar frame never overrides presence from the vitals source
            if rad["persons"]:
                r["persons_raw"] = rad["persons"]
                if r.get("present") is None:
                    r["present"] = True
                if r.get("person_count") is None:
                    r["person_count"] = len(rad["persons"])
        return r

    # ---- configuration writes (admin panel, automatic rooms) -----------------------
    def save_config(self, raw: dict, actor: str, action: str, detail: dict | None = None) -> None:
        """Validate -> back up -> atomic replace -> hot reload. Raises ValueError if the config is invalid."""
        with self._save_lock:
            d = os.path.dirname(os.path.abspath(self.config_path))
            fd, tmp = tempfile.mkstemp(dir=d, suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(raw, f, indent=2, ensure_ascii=False)
            try:
                load_config(tmp)
            except Exception as e:
                os.unlink(tmp)
                raise ValueError(str(e))
            bdir = os.path.join(d, "backups")
            os.makedirs(bdir, exist_ok=True)
            shutil.copy2(self.config_path, os.path.join(bdir, time.strftime("facility-%Y%m%d-%H%M%S.json")))
            os.replace(tmp, self.config_path)
            self.store.audit(actor, action, detail or {})
            self.reload(actor)

    def generate_rooms(self, ids: list[str], floor: str | None, source: str, actor: str) -> dict:
        """Add rooms that don't exist yet (bulk setup / auto-creation). Returns {"created": [...], "skipped": [...]}."""
        with self._save_lock:
            raw = json.loads(json.dumps(self.cfg.raw))
            rooms = raw.setdefault("rooms", [])
            have = {str(r["id"]) for r in rooms}
            created, skipped = [], []
            for rid in ids:
                rid = str(rid).strip()
                if not ROOM_ID.match(rid) or rid in have:
                    skipped.append(rid)
                    continue
                rooms.append({"id": rid, "floor": floor or guess_floor(rid), "source": source,
                              "resident": {"name": f"Room {rid}"}})
                have.add(rid)
                created.append(rid)
            if created:
                self.save_config(raw, actor, "rooms_generated", {"rooms": created, "source": source})
            return {"created": created, "skipped": skipped}

    def _node_seen(self, node) -> None:
        """A Room Node appeared / announced a room: create that room, or switch a demo room to the real sensor."""
        rid = (node.room or "").strip()
        if not self.cfg.esp32_auto_rooms or not ROOM_ID.match(rid) or (node.id, rid) in self._auto_done:
            return
        self._auto_done.add((node.id, rid))
        if any(node.id in (r.esp32 or {}).get("nodes", []) for r in self.cfg.rooms):
            return                                       # explicitly assigned elsewhere by an admin
        room = self.cfg.room(rid)
        if room:
            # only a demo room is taken over (check the file, not the loaded value: --simulate turns ruview rooms
            # into simulated ones in memory)
            rr = next((r for r in self.cfg.raw.get("rooms", []) if str(r["id"]) == rid), {})
            if rr.get("source", self.cfg.raw.get("defaults", {}).get("source", "simulate")) != "simulate":
                return

        def work():
            try:
                if room is None:
                    self.generate_rooms([rid], None, "esp32", f"auto ({node.id})")
                    msg = f"New room {rid} created for ESP32 sensor {node.id} – add the resident in Admin → Rooms"
                else:                                    # demo (simulated) room -> the real sensor takes over
                    raw = json.loads(json.dumps(self.cfg.raw))
                    for r in raw.get("rooms", []):
                        if str(r["id"]) == rid:
                            r["source"] = "esp32"
                    self.save_config(raw, f"auto ({node.id})", "room_source_esp32", {"room": rid, "node": node.id})
                    msg = f"Room {rid} now uses ESP32 sensor {node.id} (was simulated)"
                log.info(msg)
                self.bus.publish("notice", {"text": msg})
            except Exception:
                log.exception("automatic room setup for node %s failed", node.id)
        threading.Thread(target=work, daemon=True).start()

    # ---- Room Node 2.0 events --------------------------------------------------
    def rooms_for_node(self, node) -> list:
        """A node belongs to rooms that list it in esp32.nodes, else to the room it announces."""
        rooms = [r for r in self.cfg.rooms if node.id in (r.esp32 or {}).get("nodes", [])]
        if not rooms:
            rooms = [r for r in self.cfg.rooms if r.id == node.room]
        return rooms

    def _node_radar(self, node, targets: list) -> None:
        for room in self.rooms_for_node(node):
            if room.layout and any(o["type"] == "radar" for o in room.layout.get("objects", [])):
                self.ingest_radar(room, targets)

    def _node_button(self, node) -> None:
        for room in self.rooms_for_node(node):
            if self.store.find_active(room.id, "call_button"):
                continue
            aid = self.store.open_alert(room.id, room.resident_name, "call_button", "critical",
                                        f"Resident pressed the call button ({node.id})", None)
            a = self.store.get_alert(aid)
            log.warning("CALL BUTTON room %s (%s)", room.id, node.id)
            self.bus.publish("alert", self.alert_view(a))
            self.escalator.tick()

    def alert_changed(self, alert: dict) -> None:
        """Feedback to the room: tell the node a call was acknowledged (steady LED + beep) or cleared."""
        if alert.get("kind") != "call_button" or not self.esp32:
            return
        cmd = "clear" if alert["status"] == "resolved" else "ack" if alert["status"] == "acknowledged" else None
        if not cmd:
            return
        room = self.cfg.room(alert["room_id"])
        for n in list(self.esp32.nodes.values()):
            if room and room in self.rooms_for_node(n):
                self.esp32.send_cmd(n.id, cmd)

    def ingest_radar(self, room, targets: list) -> list:
        from .scene import default_layout, radar_to_room
        persons = radar_to_room(room.layout or default_layout(), targets if isinstance(targets, list) else [])
        self.radar[room.id] = {"ts": time.time(), "persons": persons}
        return persons

    def _read_source(self, room) -> dict:
        try:
            if room.source == "ruview":
                return self.rest[room.id].read()
            if room.source == "mqtt" and self.mqtt:
                return self.mqtt.read(room)
            if room.source == "simulate":
                return self.sim.read(room)
            if room.source == "esp32" and self.esp32:
                return self.esp32.read(room)
            if room.source == "push":
                p = self.pushed.get(room.id)
                if p and time.time() - p["ts"] < 60:
                    r = dict(p, ts=time.time())
                    p["fall"] = False                  # fall is an event: report once
                    return r
        except Exception as e:
            log.exception("read failed for room %s: %s", room.id, e)
        return empty_reading(room.id, online=False)

    # ------------------------------------------------------------------
    def poll_once(self) -> None:
        with self.lock:
            rooms = list(self.cfg.rooms)
        readings = list(self.pool.map(self.read_room, rooms))
        now = time.time()
        # 1) rules for every room (may open / clear alerts)
        for room, r in zip(rooms, readings):
            findings = self.engine.evaluate(room, r, now)
            for f in findings:
                self._handle(room, f, now)
        # 2) one alert query per poll (not per room) for scenes and dashboard views
        by_room: dict[str, list] = {}
        for a in self.store.active_alerts():
            by_room.setdefault(a["room_id"], []).append(a)
        for room, r in zip(rooms, readings):
            st = self.engine.state[room.id]
            act = by_room.get(room.id, [])
            try:
                self.scene[room.id] = self.scenes.update(room, st, r, act)
            except Exception:
                log.exception("scene update failed for room %s", room.id)
            sc = self.scene.get(room.id) or {}
            ps = sc.get("persons") or []
            # radar fusion: a measured person standing/walking outside the bed is not asleep
            if ps and ps[0].get("estimated") == "sensor" and ps[0]["posture"] in ("walking", "standing") \
                    and ps[0].get("zone") != "bed" and st.sleeping:
                st.sleeping = False
                st.status = "awake"
            r["sleeping"] = st.sleeping
            r["status"] = st.status
            if now - self._last_hist.get(room.id, 0) >= self.cfg.history_interval:
                self._last_hist[room.id] = now
                self.store.add_reading(_trusted(r, room.thresholds["min_confidence"]))
                if ps:
                    p0 = ps[0]
                    self.store.add_position(room.id, now, round(p0["x"], 2), round(p0["y"], 2), p0["posture"],
                                            "floor" if p0["posture"] == "fallen" else
                                            ("room" if p0["posture"] == "walking" else p0.get("zone", "room")),
                                            p0.get("estimated"))
                else:
                    self.store.add_position(room.id, now, None, None, None,
                                            "offline" if sc.get("offline") else
                                            "out" if sc.get("presence") is False else "unknown", None)
            # push to dashboards only when something visible changed (or every 15 s as a keep-alive)
            sig = (tuple((p["posture"], round(p["x"], 1), round(p["y"], 1)) for p in ps),
                   st.status, st.sleeping, r.get("present"), r.get("online"), _rnd(r.get("heart_bpm")),
                   _rnd(r.get("breathing_bpm")), int((r.get("motion") or 0) // 5), len(act))
            prev = self._room_sig.get(room.id)
            if prev is None or prev[0] != sig or now - prev[1] >= 15:
                self._room_sig[room.id] = (sig, now)
                self.bus.publish("room", self.room_view(room, act))
        self.escalator.tick(now)
        self.last_poll_ts = time.time()

    def _handle(self, room, f, now: float) -> None:
        if (room.resident or {}).get("vacant") and f.kind != "offline":
            return                         # empty room: being out of bed at night etc. is not an alert
        existing = self.store.find_active(room.id, f.kind)
        key = (room.id, f.kind)
        if f.active:
            self._clear.pop(key, None)
            if existing is None:
                aid = self.store.open_alert(room.id, room.resident_name, f.kind, f.severity,
                                            f.message or ALERT_KINDS[f.kind][0], f.value)
                a = self.store.get_alert(aid)
                log.warning("ALERT #%s %s room %s: %s", aid, f.severity, room.id, a["message"])
                self.bus.publish("alert", self.alert_view(a))
            else:
                if existing["condition_cleared"]:
                    self.store.mark_cleared(existing["id"], False)
                if SEV_RANK[f.severity] > SEV_RANK[existing["severity"]]:
                    self.store.upgrade_alert(existing["id"], f.severity, f.message, f.value)
                    self.bus.publish("alert", self.alert_view(self.store.get_alert(existing["id"])))
            return
        if existing is None or not f.auto_clear:
            return
        since = self._clear.setdefault(key, now)
        if now - since < room.thresholds.get("clear_secs", 60):
            return
        self._clear.pop(key, None)
        if existing["severity"] == "critical" or existing["status"] == "acknowledged":
            # criticals and anything staff are handling stay until a person resolves them
            if not existing["condition_cleared"]:
                self.store.mark_cleared(existing["id"], True)
                self.bus.publish("alert", self.alert_view(self.store.get_alert(existing["id"])))
        else:
            self.store.resolve_alert(existing["id"], "system", "condition cleared automatically")
            self.bus.publish("alert", self.alert_view(self.store.get_alert(existing["id"])))

    # ------------------------------------------------------------------
    def run_sleep_reports(self, morning: datetime | None = None, actor: str = "scheduler") -> list[dict]:
        morning = morning or datetime.now()
        start, end, label = night_window(self.cfg, morning)
        out = []
        for room in self.cfg.rooms:
            samples = self.store.history(room.id, start.timestamp(), end.timestamp())
            rep = analyze_sleep(samples, room.thresholds, self.cfg.history_interval)
            rep.update({"night": label, "window": [start.isoformat(), end.isoformat()]})
            self.store.save_sleep_report(room.id, label, rep)
            if rep.get("poor") and not self.store.find_active(room.id, "poor_sleep"):
                aid = self.store.open_alert(room.id, room.resident_name, "poor_sleep", "warning",
                                            "Poor sleep: " + ", ".join(rep["reasons"]), rep["score"])
                self.bus.publish("alert", self.alert_view(self.store.get_alert(aid)))
            out.append({"room_id": room.id, **rep})
        self.store.audit(actor, "sleep_reports", {"night": label, "rooms": len(out)})
        return out

    def _maintenance(self) -> None:
        now = datetime.now()
        t = self.cfg.sleep_report_time
        if now.time() >= t and self._last_sleep_day != now.date():
            self._last_sleep_day = now.date()
            try:
                self.run_sleep_reports(now)
            except Exception:
                log.exception("sleep report failed")
        dt = self.cfg.raw.get("facility", {}).get("digest_time")
        if dt and self.cfg.raw.get("facility", {}).get("digest_recipients"):
            hh, mm = (int(x) for x in dt.split(":"))
            if (now.hour, now.minute) >= (hh, mm) and self._last_digest_day != now.date():
                self._last_digest_day = now.date()
                try:
                    self.send_digest("scheduler")
                except Exception:
                    log.exception("daily digest failed")
        bt = str(self.cfg.raw.get("server", {}).get("backup_time", "03:30") or "")
        if bt and ":" in bt:
            hh, mm = (int(x) for x in bt.split(":")[:2])
            if (now.hour, now.minute) >= (hh, mm) and self._last_backup_day != now.date():
                self._last_backup_day = now.date()
                threading.Thread(target=self._backup_job, daemon=True).start()
        if time.time() - self._last_purge > 6 * 3600:
            self._last_purge = time.time()
            self.store.purge(time.time() - self.cfg.retention_days * 86400)

    def _backup_job(self) -> None:
        from .backup import create_backup
        try:
            b = create_backup(self, "nightly")
            log.info("Backup %s (%d kB) in %s", b["name"], b["size"] // 1024, b["dir"])
            from . import offsite
            for r in offsite.copy_offsite(self, os.path.join(b["dir"], b["name"])):
                (log.info if r["ok"] else log.error)("Off-site copy to %s: %s", r["target"], "ok" if r["ok"] else r["detail"])
        except Exception:
            log.exception("nightly backup FAILED")
            self.store.audit("backup", "backup_failed", {})

    def loop(self) -> None:
        try:
            from .backup import backup_dir, last_backup_age_hours
            age = last_backup_age_hours(backup_dir(self.cfg))
            if age is not None and age < 20:
                self._last_backup_day = datetime.now().date()
        except OSError:
            pass
        # don't produce a sleep report for "last night" at first start-up if the window has passed
        if datetime.now().time() >= self.cfg.sleep_report_time:
            self._last_sleep_day = datetime.now().date()
        dt = self.cfg.raw.get("facility", {}).get("digest_time")
        if dt and datetime.now().strftime("%H:%M") >= dt:
            self._last_digest_day = datetime.now().date()       # don't send on every restart
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self.poll_once()
                self._maintenance()
                self._heartbeat()
            except Exception:
                log.exception("poll cycle failed")
            self._stop.wait(max(0.2, self.cfg.poll_interval - (time.time() - t0)))

    def start(self) -> None:
        threading.Thread(target=self.loop, daemon=True, name="carehub-poll").start()
        # put corridor lights in the right state after a restart (a light may have been left on)
        threading.Thread(target=lambda: self.integrations.sync_lights(force=True), daemon=True).start()

    def mark_repositioned(self, room_id: str, by: str) -> None:
        """Staff turned the resident: restart the repositioning clock and close a 'repositioning due' alert."""
        st = self.engine.state.get(room_id)
        if st:
            st.last_reposition_ts = time.time()
        a = self.store.find_active(room_id, "reposition_due")
        if a:
            self.store.resolve_alert(a["id"], by, "Repositioned")
            self.bus.publish("alert", self.alert_view(self.store.get_alert(a["id"])))

    def nurse_call(self, room, cancel: bool = False, message: str = "", source: str = "nurse-call system") -> dict:
        """Inbound call from another system (nurse-call panel, Home Assistant button, pull-cord gateway)."""
        existing = self.store.find_active(room.id, "call_button")
        if cancel:
            if existing:
                self.store.resolve_alert(existing["id"], source, "call reset at the bedside")
                a = self.alert_view(self.store.get_alert(existing["id"]))
                self.bus.publish("alert", a)
                self.alert_changed(a)
                return a
            return {}
        if existing:
            return self.alert_view(existing)
        aid = self.store.open_alert(room.id, room.resident_name, "call_button", "critical",
                                    (message or f"Call from {source}")[:200], None)
        a = self.alert_view(self.store.get_alert(aid))
        log.warning("CALL room %s via %s", room.id, source)
        self.bus.publish("alert", a)
        self.escalator.tick()
        return a

    def stop(self) -> None:
        self._stop.set()

    def send_digest(self, actor: str = "admin") -> dict:
        from .notify import send_digest
        from .report import build_report, digest_text
        fac = self.cfg.raw.get("facility", {})
        rep = build_report(self, None, 24)
        text = digest_text(rep)
        contacts = [(k, self.cfg.contacts[k]) for k in fac.get("digest_recipients", []) if k in self.cfg.contacts]
        res = send_digest(contacts, fac.get("digest_channels", ["email", "telegram"]), text,
                          f"[CareHub] Daily summary – {self.cfg.facility_name}")
        self.store.audit(actor, "digest", {"sent": sum(r["ok"] for r in res), "attempts": len(res)})
        return {"text": text, "results": res}

    def _heartbeat(self) -> None:
        """Dead-man's switch: ping HEARTBEAT_URL (healthchecks.io, Uptime Kuma push, …) every 60 s.
        If CareHub crashes, the server loses power or the network fails, the pings stop and that
        external service alerts staff – the one failure CareHub can't report itself."""
        url = os.environ.get("HEARTBEAT_URL")
        if not url or time.time() - self._last_hb < 60:
            return
        self._last_hb = time.time()
        h = self.health()
        if not h["ok"]:
            return

        def ping():
            import urllib.request
            try:
                urllib.request.urlopen(url, timeout=10).read(64)
            except Exception as e:
                log.warning("heartbeat ping failed: %s", e)
        threading.Thread(target=ping, daemon=True).start()

    def activity(self, room, hours: float = 24.0) -> dict:
        """Where the resident spent the last N hours: time per zone and posture, plus a floor heatmap."""
        from .scene import default_layout
        lay = room.layout or default_layout()
        rows = self.store.positions(room.id, time.time() - hours * 3600)
        step = self.cfg.history_interval
        zones: dict[str, float] = {}
        postures: dict[str, float] = {}
        cell = 0.25
        nx, ny = max(1, int(lay["width"] / cell + 0.999)), max(1, int(lay["depth"] / cell + 0.999))
        heat = [0] * (nx * ny)
        sensor = 0
        for i, r in enumerate(rows):
            # each sample stands for the time until the next one (capped, so gaps don't count)
            dur = min(step * 3, (rows[i + 1]["ts"] - r["ts"]) if i + 1 < len(rows) else step)
            zones[r["zone"]] = zones.get(r["zone"], 0) + dur
            if r["posture"]:
                postures[r["posture"]] = postures.get(r["posture"], 0) + dur
            if r["x"] is not None:
                ix, iy = min(nx - 1, max(0, int(r["x"] / cell))), min(ny - 1, max(0, int(r["y"] / cell)))
                heat[iy * nx + ix] += 1
                sensor += r["source"] == "sensor"
        located = sum(1 for r in rows if r["x"] is not None)
        return {"hours": hours, "samples": len(rows), "zones": {k: round(v) for k, v in zones.items()},
                "postures": {k: round(v) for k, v in postures.items()},
                "heat": {"cell": cell, "nx": nx, "ny": ny, "counts": heat},
                "measured_ratio": round(sensor / located, 2) if located else 0.0}

    def health(self) -> dict:
        now = time.time()
        age = now - self.last_poll_ts if self.last_poll_ts else None
        stalled = age is None and now - self.started > 60 or (age is not None and age > max(60, 6 * self.cfg.poll_interval))
        offline = sum(1 for st in self.engine.state.values() if st.status == "offline")
        from . import __version__
        from .backup import backup_dir, last_backup_age_hours
        try:
            bk = last_backup_age_hours(backup_dir(self.cfg))
        except OSError:
            bk = None
        from . import offsite
        off = offsite.last_success_hours(self) if offsite.configured(self.cfg) else None
        return {"ok": not stalled, "last_backup_hours": bk, "last_offsite_hours": off, "version": __version__, "uptime_secs": round(now - self.started),
                "last_poll_secs_ago": None if age is None else round(age, 1), "rooms": len(self.cfg.rooms),
                "rooms_offline": offline,
                "open_critical": sum(1 for a in self.store.active_alerts()
                                     if a["severity"] == "critical" and a["status"] == "open")}

    # ------------------------------------------------------------------ views
    def alert_view(self, a: dict | None) -> dict:
        if not a:
            return {}
        room = self.cfg.room(a["room_id"])
        label, cat = ALERT_KINDS.get(a["kind"], (a["kind"], "general"))
        return {**a, "label": label, "category": cat, "floor": room.floor if room else None}

    def room_view(self, room, active: list | None = None) -> dict:
        st = self.engine.state.get(room.id)
        r = dict(st.latest) if st and st.latest else {}
        if active is None:
            active = [a for a in self.store.active_alerts() if a["room_id"] == room.id]
        worst = max((SEV_RANK[a["severity"]] for a in active), default=-1)
        return {
            **room.public(),
            "status": st.status if st else "unknown",
            "sleeping": st.sleeping if st else False,
            "reading": r,
            "alerts": [self.alert_view(a) for a in active],
            "level": {2: "critical", 1: "warning", 0: "info"}.get(worst, "ok"),
            "scene": self._scene_public(room),
            "photo": _photo_version(self, room.id),
            "reposition": ({"minutes": room.thresholds["reposition_minutes"],
                            "due_ts": st.last_reposition_ts + room.thresholds["reposition_minutes"] * 60}
                           if st and st.last_reposition_ts and room.thresholds.get("reposition_minutes") else None),
        }

    def rooms_view(self) -> list[dict]:
        active = self.store.active_alerts()
        by_room: dict[str, list] = {}
        for a in active:
            by_room.setdefault(a["room_id"], []).append(self.alert_view(a))
        out = []
        for room in self.cfg.rooms:
            st = self.engine.state.get(room.id)
            al = by_room.get(room.id, [])
            worst = max((SEV_RANK[a["severity"]] for a in al), default=-1)
            out.append({**room.public(), "status": st.status if st else "unknown",
                        "sleeping": st.sleeping if st else False,
                        "reading": dict(st.latest) if st and st.latest else {},
                        "alerts": al, "level": {2: "critical", 1: "warning", 0: "info"}.get(worst, "ok"),
                        "scene": self._scene_public(room)})
        return out

    def ingest(self, room_id: str, body: dict) -> dict:
        """Accept a reading pushed over HTTP by any device/integration (source = "push")."""
        from .sources import _num, _onoff
        r = empty_reading(room_id, online=True)
        for k in ("heart_bpm", "breathing_bpm", "heart_conf", "breathing_conf", "motion"):
            r[k] = _num(body.get(k))
        for k in ("present", "sleeping_hint"):
            r[k] = _onoff(body.get(k))
        r["person_count"] = None if body.get("person_count") is None else int(body["person_count"])
        prev = self.pushed.get(room_id, {})
        r["fall"] = bool(body.get("fall")) or prev.get("fall", False)
        r["distress"] = bool(body.get("distress"))
        if isinstance(body.get("persons"), list):          # e.g. mmWave radar (LD2450 etc.) positions in metres
            r["persons_raw"] = [{"x": _num(p.get("x")), "y": _num(p.get("y")), "heading": _num(p.get("heading")) or 0.0,
                                 "posture": p.get("posture")} for p in body["persons"][:6] if isinstance(p, dict)]
            if r["present"] is None:
                r["present"] = bool(r["persons_raw"])
        self.pushed[room_id] = r
        return r

    def _scene_public(self, room) -> dict:
        from .scene import default_layout
        sc = self.scene.get(room.id)
        if not sc:
            return {"layout": room.layout or default_layout(), "persons": [], "presence": None}
        out = {k: sc[k] for k in ("persons", "presence") if k in sc}
        out["layout"] = room.layout or default_layout()          # always the current saved layout
        out["offline"] = sc.get("offline", False)
        out["anchors"] = {k: v for k, v in (sc.get("anchors") or {}).items() if k != "bed"}   # places people walk between
        return out

    def simulate(self, room_id: str, scenario: str, duration: float = 300) -> None:
        self.sim.inject(room_id, scenario, duration)
        self.store.audit("demo", "simulate", {"room": room_id, "scenario": scenario})

    def since(self, hours: float) -> float:
        return (datetime.now() - timedelta(hours=hours)).timestamp()


ROOM_ID = re.compile(r"^[A-Za-z0-9_\-]{1,20}$")


def guess_floor(room_id: str) -> str:
    """101 -> 1, 215 -> 2, 1203 -> 12; anything else -> 1."""
    return str(int(room_id) // 100) if room_id.isdigit() and len(room_id) >= 3 and int(room_id) >= 100 else "1"


_PHOTO_CACHE: dict = {}


def _photo_version(hub, room_id: str):
    """mtime of the resident's photo (cache-busting for <img>), looked up at most every 30 s per room."""
    from . import photos
    key = (room_id, hub.store.room_since.get(room_id, 0))
    hit = _PHOTO_CACHE.get(key)
    if hit and time.time() - hit[1] < 30:
        return hit[0]
    v = photos.version(hub, room_id)
    _PHOTO_CACHE[key] = (v, time.time())
    return v


def _trusted(r: dict, min_conf: float) -> dict:
    """Copy of a reading for history: drop heart/breathing values below the confidence the rules use
    (plain-ESP32 heart rate is often low confidence), so reports and charts don't average noise."""
    out = dict(r)
    for k, c in (("heart_bpm", "heart_conf"), ("breathing_bpm", "breathing_conf")):
        if not _conf_ok(out.get(c), min_conf):
            out[k] = None
    return out


def _rnd(v):
    return None if v is None else int(round(v))
