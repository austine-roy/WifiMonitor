"""Data sources. Each produces a normalised reading dict per room:

    {room_id, ts, online, present, person_count, heart_bpm, breathing_bpm,
     heart_conf, breathing_conf, motion (0-100), fall, distress, sleeping_hint}

Any field may be None when the sensor has no value (RuView only reports
heart/breathing rate with a single occupant and a passing quality gate).
"""
from __future__ import annotations

import json
import logging
import math
import random
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

from .config import Config, Room, get

log = logging.getLogger("carehub.sources")


def empty_reading(room_id: str, online: bool) -> dict:
    return {"room_id": room_id, "ts": time.time(), "online": online, "present": None,
            "person_count": None, "heart_bpm": None, "breathing_bpm": None,
            "heart_conf": None, "breathing_conf": None, "motion": None,
            "fall": False, "distress": False, "sleeping_hint": None}


# ---------------------------------------------------------------------------
# RuView sensing-server REST (one sensing server per room)
# ---------------------------------------------------------------------------
class RuViewRestSource:
    """Polls a RuView sensing server.

    Endpoints used (docs/user-guide.md in the RuView repo):
      GET /api/v1/vital-signs  -> breathing_bpm, heart_bpm, *_confidence, motion_level
      GET /api/v1/status       -> source_state, last_frame_age_ms
      GET /api/v1/edge-vitals  -> fall_detected, presence (best effort)
    Field lookup is tolerant because RuView versions name fields differently.
    """

    def __init__(self, room: Room, timeout: float = 3.0):
        self.room = room
        self.timeout = timeout
        self._last_fall = False

    def _get(self, path: str) -> dict | None:
        req = urllib.request.Request(self.room.ruview_url + path)
        if self.room.ruview_token:
            req.add_header("Authorization", f"Bearer {self.room.ruview_token}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                log.debug("room %s %s -> HTTP %s", self.room.id, path, e.code)
            return None
        except Exception as e:  # network down, timeout, bad JSON
            log.debug("room %s %s -> %s", self.room.id, path, e)
            return None

    def read(self) -> dict:
        status = self._get("/api/v1/status")
        vs = self._get("/api/v1/vital-signs")
        if status is None and vs is None:
            return empty_reading(self.room.id, online=False)
        r = empty_reading(self.room.id, online=True)
        if status:
            age = get(status, "last_frame_age_ms")
            state = str(get(status, "source_state", default="")).lower()
            if (age is not None and float(age) > 15000) or state in ("disconnected", "stale", "error"):
                r["online"] = False
        ev = self._get("/api/v1/edge-vitals") or {}
        vs = vs or {}

        r["heart_bpm"] = _num(get(vs, "heart_bpm", "heart_rate_bpm", "heartrate_bpm", "heart_rate"))
        r["breathing_bpm"] = _num(get(vs, "breathing_bpm", "breathing_rate_bpm", "breathing_rate"))
        r["heart_conf"] = _num(get(vs, "heart_confidence"))
        r["breathing_conf"] = _num(get(vs, "breathing_confidence"))
        motion = _num(get(vs, "motion_level", default=get(ev, "motion_level", "motion")))
        if motion is not None and motion <= 1.0:
            motion *= 100.0
        r["motion"] = motion

        present = get(ev, "present", "presence")
        count = get(ev, "n_persons", "person_count", "persons")
        if isinstance(count, list):
            count = len(count)
        if present is None and count is not None:
            present = int(count) > 0
        if present is None and (r["breathing_bpm"] or r["heart_bpm"]):
            present = True
        r["present"] = None if present is None else bool(present)
        r["person_count"] = None if count is None else int(count)

        fall = bool(get(ev, "fall_detected", "fall", default=False))
        r["fall"] = fall and not self._last_fall           # rising edge only
        self._last_fall = fall
        r["distress"] = bool(get(ev, "possible_distress", default=False))
        sl = get(ev, "someone_sleeping", "sleeping")
        r["sleeping_hint"] = None if sl is None else bool(sl)
        if self.room.ruview_pose and r["present"]:
            r["persons_raw"] = parse_pose(self._get("/api/v1/pose/current"))
        return r


# ---------------------------------------------------------------------------
# MQTT (RuView --mqtt Home Assistant publisher) – optional, needs paho-mqtt
# ---------------------------------------------------------------------------
class MqttHub:
    """Subscribes to RuView's MQTT entities for many rooms over one broker connection.

    The RuView docs give entity slugs (heart_rate, breathing_rate, presence, fall,
    possible_distress, someone_sleeping, motion_level, person_count) but not the exact
    state-topic strings, so topics are built from `mqtt.topic_template` in
    facility.json (default "ruview/{device}/{slug}") or set per room in room.mqtt.topics.
    Verify with `mosquitto_sub -v -t '#'` against your broker and adjust.
    """
    SLUGS = ["heart_rate", "breathing_rate", "presence", "fall", "possible_distress",
             "someone_sleeping", "motion_level", "person_count"]

    def __init__(self, cfg: Config):
        import paho.mqtt.client as mqtt  # noqa: imported lazily so it stays optional
        self.cfg = cfg
        b = cfg.mqtt_broker
        self.template = b.get("topic_template", "ruview/{device}/{slug}")
        self.state: dict[str, dict] = {}
        self.last_seen: dict[str, float] = {}
        self.topic_map: dict[str, tuple[str, str]] = {}
        for room in cfg.rooms:
            if room.source != "mqtt":
                continue
            dev = room.mqtt.get("device", f"room{room.id}")
            topics = room.mqtt.get("topics", {})
            for slug in self.SLUGS:
                t = topics.get(slug) or self.template.format(device=dev, slug=slug, room=room.id)
                self.topic_map[t] = (room.id, slug)
            self.state[room.id] = {}
        self.client = mqtt.Client()
        if b.get("username"):
            import os
            self.client.username_pw_set(b["username"], os.environ.get(b.get("password_env", "MQTT_PASSWORD"), ""))
        if b.get("tls"):
            self.client.tls_set()
        self.client.on_connect = lambda c, u, f, rc, *a: [c.subscribe(t, qos=1) for t in self.topic_map]
        self.client.on_message = self._on_message
        self.client.connect_async(b.get("host", "localhost"), int(b.get("port", 1883)))
        self.client.loop_start()
        self._lock = threading.Lock()

    def _on_message(self, client, userdata, msg):
        key = self.topic_map.get(msg.topic)
        if not key:
            return
        room_id, slug = key
        payload = msg.payload.decode("utf-8", "ignore").strip()
        try:
            val = json.loads(payload)
        except Exception:
            val = payload
        if isinstance(val, dict):
            val = get(val, "value", "state", "event_type", default=val)
        with self._lock:
            st = self.state.setdefault(room_id, {})
            if slug == "fall":
                st["fall_pending"] = True
            else:
                st[slug] = val
            self.last_seen[room_id] = time.time()

    def read(self, room: Room) -> dict:
        with self._lock:
            st = dict(self.state.get(room.id, {}))
            seen = self.last_seen.get(room.id, 0)
            self.state.get(room.id, {}).pop("fall_pending", None)
        r = empty_reading(room.id, online=time.time() - seen < 180)
        r["heart_bpm"] = _num(st.get("heart_rate"))
        r["breathing_bpm"] = _num(st.get("breathing_rate"))
        r["motion"] = _num(st.get("motion_level"))
        r["person_count"] = _int(st.get("person_count"))
        r["present"] = _onoff(st.get("presence"))
        r["fall"] = bool(st.get("fall_pending"))
        r["distress"] = bool(_onoff(st.get("possible_distress")))
        r["sleeping_hint"] = _onoff(st.get("someone_sleeping"))
        return r


# ---------------------------------------------------------------------------
# Simulator – realistic day/night vitals with injectable emergencies
# ---------------------------------------------------------------------------
SCENARIOS = {
    "tachycardia": "Heart rate climbs to ~140 bpm",
    "bradycardia": "Heart rate drops to ~36 bpm",
    "apnea": "Breathing stops (resident still in bed)",
    "tachypnea": "Rapid breathing ~34 bpm",
    "fall": "Fall detected",
    "distress": "Possible distress pattern",
    "wander": "Resident leaves room at night",
    "offline": "Sensor stops reporting",
    "restless_night": "Restless night: many awakenings",
    "sleep": "Resident lies down and falls asleep",
    "walk": "Resident walks around the room",
    "normal": "Clear all scenarios",
}


class Simulator:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.rng = random.Random(42)
        self.base = {}
        self.active: dict[str, tuple[str, float]] = {}   # room -> (scenario, until_ts)
        self.walk: dict[str, dict] = {}
        for room in cfg.rooms:
            self.base[room.id] = {"hr": self.rng.uniform(62, 78), "br": self.rng.uniform(13, 17),
                                  "phase": self.rng.uniform(0, 6.28)}
            self.walk[room.id] = {"away_until": 0.0, "awake_until": 0.0}

    def inject(self, room_id: str, scenario: str, duration: float = 300) -> None:
        if scenario == "normal":
            self.active.pop(room_id, None)
        else:
            self.active[room_id] = (scenario, time.time() + duration)

    def read(self, room: Room) -> dict:
        now = time.time()
        b, w = self.base[room.id], self.walk[room.id]
        sc = self.active.get(room.id)
        if sc and sc[1] < now:
            self.active.pop(room.id, None)
            sc = None
        scenario = sc[0] if sc else None
        if scenario == "offline":
            return empty_reading(room.id, online=False)

        night = self.cfg.is_night(datetime.now().time())
        r = empty_reading(room.id, online=True)

        # presence: during the day residents leave the room sometimes
        if not night and now > w["away_until"] and self.rng.random() < 0.002:
            w["away_until"] = now + self.rng.uniform(600, 3600)
        present = now >= w["away_until"]
        if scenario == "wander":
            present = False
        if scenario in ("fall", "distress", "apnea", "tachycardia", "bradycardia", "tachypnea", "restless_night", "sleep", "walk"):
            present = True
            w["away_until"] = 0

        r["present"] = present
        r["person_count"] = 1 if present else 0
        if not present:
            r["motion"] = 0.0
            return r

        # occasional awakenings at night
        if night and now > w["awake_until"] and self.rng.random() < (0.03 if scenario == "restless_night" else 0.0015):
            w["awake_until"] = now + self.rng.uniform(60, 600)
        awake = ((not night) or now < w["awake_until"]) and scenario not in ("sleep", "apnea")
        if scenario in ("walk", "fall", "distress", "tachycardia", "tachypnea"):
            awake = True
        if scenario == "walk":
            w["activity"], w["act_until"] = "moving", sc[1]
        t = now / 60.0 + b["phase"]
        hr = b["hr"] + (8 if awake else -6) + 3 * math.sin(t / 7) + self.rng.gauss(0, 1.2)
        br = b["br"] + (2 if awake else -1.5) + 0.8 * math.sin(t / 11) + self.rng.gauss(0, 0.4)
        # daytime activity changes every few minutes: resting in the chair or moving around the room
        if awake and now > w.get("act_until", 0):
            w["activity"] = self.rng.choice(["resting", "resting", "moving"])
            w["act_until"] = now + self.rng.uniform(120, 480)
        if not awake:
            motion = self.rng.uniform(0, 3)
        elif w.get("activity") == "moving":
            motion = self.rng.uniform(30, 70)
        else:
            motion = self.rng.uniform(2, 7)
        if self.rng.random() < 0.01:
            motion = self.rng.uniform(5, 25)   # turning over

        if scenario == "tachycardia":
            hr = 138 + self.rng.gauss(0, 3)
        elif scenario == "bradycardia":
            hr = 36 + self.rng.gauss(0, 1.5)
        elif scenario == "tachypnea":
            br = 34 + self.rng.gauss(0, 1.5); hr += 15
        elif scenario == "apnea":
            br = 0.0 + abs(self.rng.gauss(0, 0.5)); motion = 0.5
        elif scenario == "fall":
            r["fall"] = (sc[1] - now) > 290          # one rising edge right after injection
            motion = 1.0
        elif scenario == "distress":
            r["distress"] = True; hr += 25; br += 8; motion = self.rng.uniform(40, 90)

        if not awake and scenario != "apnea":
            r["sleeping_hint"] = True          # like RuView's someone_sleeping entity
        r["heart_bpm"] = round(hr, 1)
        r["breathing_bpm"] = round(max(br, 0.0), 1)
        r["heart_conf"] = 0.85
        r["breathing_conf"] = 0.9
        r["motion"] = round(motion, 1)
        return r


# ---------------------------------------------------------------------------
def parse_pose(data) -> list[dict]:
    """Tolerantly read RuView's pose output: a list of persons, each with 17 COCO keypoints
    ([x, y] / [x, y, score] / {"x","y","score"}) and optionally a room position in metres."""
    if not data:
        return []
    persons = data if isinstance(data, list) else (data.get("persons") or data.get("poses") or data.get("people") or [])
    out = []
    for p in persons[:6]:
        if not isinstance(p, dict):
            continue
        kps = p.get("keypoints") or p.get("keypoints_2d") or []
        norm = []
        for k in kps[:17]:
            if isinstance(k, dict):
                norm.append([_num(k.get("x")), _num(k.get("y")), _num(k.get("score", k.get("confidence", 1)))])
            elif isinstance(k, (list, tuple)) and len(k) >= 2:
                norm.append([_num(k[0]), _num(k[1]), _num(k[2]) if len(k) > 2 else 1.0])
        item = {"keypoints": norm if len(norm) == 17 else None,
                "confidence": _num(p.get("confidence") or p.get("score"))}
        pos = p.get("position") or p.get("centroid") or p.get("location")
        if isinstance(pos, dict) and _num(pos.get("x")) is not None and _num(pos.get("y")) is not None:
            item["x"], item["y"] = _num(pos["x"]), _num(pos["y"])
        out.append(item)
    return out


def _num(v):
    try:
        if v is None or v == "" or v == "unavailable":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _int(v):
    n = _num(v)
    return None if n is None else int(n)


def _onoff(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return v
    s = str(v).strip().lower()
    if s in ("on", "true", "1", "yes", "detected"):
        return True
    if s in ("off", "false", "0", "no", "clear"):
        return False
    return None
