"""Load and validate the facility configuration (config/facility.json)."""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import time
from typing import Any


def _parse_hhmm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))



_warned: set = set()


# Secrets the server itself runs on. Names in facility.json (integration headers "env:NAME", off-site user/password
# env, RuView token env) may not point at these – otherwise an admin could send them to a URL of their choice.
CORE_SECRETS = {"CAREHUB_TOKEN", "CAREHUB_ADMIN_TOKEN", "CAREHUB_INGEST_TOKEN", "CAREHUB_NODE_KEY",
                "CAREHUB_BACKUP_PASSPHRASE", "CAREHUB_VAPID_SUBJECT", "SMTP_PASSWORD", "TWILIO_AUTH_TOKEN",
                "TELEGRAM_BOT_TOKEN", "MQTT_PASSWORD"}


def config_env(name: str, allowed: tuple = ()) -> str:
    """secret_env for a variable NAME taken from facility.json (admin-editable): core secrets are refused."""
    name = str(name or "").strip()
    if not name or (name in CORE_SECRETS and name not in allowed) or not re.match(r"^[A-Z][A-Z0-9_]{0,63}$", name):
        if name:
            logging.getLogger("carehub").error("facility.json refers to environment variable %r – not allowed", name)
        return ""
    return secret_env(name)


def secret_env(name: str) -> str:
    """Read a token/key from the environment, refusing values that are obviously not secrets.
    A comment left on the same line in .env (``CAREHUB_TOKEN=   # kiosk``) becomes the value under Docker Compose –
    that would be a publicly known password, so it is ignored. Short values are accepted but warned about."""
    v = os.environ.get(name, "").strip()
    if v.startswith("#"):
        if name not in _warned:
            _warned.add(name)
            logging.getLogger("carehub").error("%s looks like a comment from .env, not a secret – ignored. "
                                               "Put comments on their own line.", name)
        return ""
    if v and len(v) < 12 and name not in _warned:
        _warned.add(name)
        logging.getLogger("carehub").warning("%s is only %d characters – use 16+ random characters", name, len(v))
    return v

@dataclass
class Room:
    id: str
    floor: str
    resident: dict
    source: str                      # "ruview" | "esp32" | "mqtt" | "push" | "simulate"
    thresholds: dict
    ruview_url: str = ""
    ruview_token: str = ""
    mqtt: dict = field(default_factory=dict)
    layout: dict | None = None                     # room plan for the live view (None = default layout)
    ruview_pose: bool = False                      # also fetch RuView /api/v1/pose/current (first-cut model)
    esp32: dict = field(default_factory=dict)      # {"nodes": ["room101-a", ...]} (default: nodes announcing this room)

    @property
    def resident_name(self) -> str:
        return self.resident.get("name", f"Room {self.id}")

    def public(self) -> dict:
        return {"id": self.id, "floor": self.floor, "resident": self.resident,
                "source": self.source}


@dataclass
class Config:
    raw: dict
    facility_name: str
    night_start: time
    night_end: time
    sleep_report_time: time
    host: str
    port: int
    poll_interval: float
    history_interval: float
    retention_days: int
    database: str
    dashboard_token: str
    rooms: list[Room]
    contacts: dict
    escalation: dict
    floors: dict
    mqtt_broker: dict
    esp32_udp_port: int = 5600
    esp32_auto_rooms: bool = True

    def room(self, room_id: str) -> Room | None:
        for r in self.rooms:
            if r.id == room_id:
                return r
        return None

    def is_night(self, t: time) -> bool:
        if self.night_start <= self.night_end:
            return self.night_start <= t < self.night_end
        return t >= self.night_start or t < self.night_end


def load_config(path: str, force_simulate: bool = False) -> Config:
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    fac = raw.get("facility", {})
    srv = raw.get("server", {})
    defaults = raw.get("defaults", {})
    base_thr = defaults.get("thresholds", {})
    default_source = defaults.get("source", "simulate")
    token_env = defaults.get("ruview_token_env", "RUVIEW_API_TOKEN")

    rooms: list[Room] = []
    seen: set[str] = set()
    for r in raw.get("rooms", []):
        rid = str(r["id"])
        if not re.match(r"^[A-Za-z0-9_\-]{1,20}$", rid):
            raise ValueError(f"Room id {rid!r}: use 1-20 letters, digits, - or _")
        if rid in seen:
            raise ValueError(f"Duplicate room id {rid} in config")
        seen.add(rid)
        thr = {"reposition_minutes": 0, "bed_exit_alert": 0, **base_thr}
        thr.update(r.get("thresholds", {}))
        src = r.get("source", default_source)
        if force_simulate and src in ("ruview", "mqtt"):
            src = "simulate"          # demo mode: fake the hardware you don't have; esp32/push stay live
        tok_env = r.get("ruview_token_env", token_env)
        rooms.append(Room(
            id=rid,
            floor=str(r.get("floor", "1")),
            resident=r.get("resident", {}),
            source=src,
            thresholds=thr,
            ruview_url=r.get("ruview_url", "").rstrip("/"),
            ruview_token=config_env(tok_env),
            mqtt=r.get("mqtt", {}),
            esp32=r.get("esp32", {}),
            layout=r.get("layout"),
            ruview_pose=bool(r.get("ruview_pose", False)),
        ))
        if src not in ("ruview", "mqtt", "simulate", "esp32", "push"):
            raise ValueError(f"Room {rid}: unknown source '{src}' (ruview|esp32|mqtt|push|simulate)")

    if raw.get("integrations") is not None:
        from .integrations import validate
        validate(raw["integrations"])
    return Config(
        raw=raw,
        facility_name=fac.get("name", "Care Home"),
        night_start=_parse_hhmm(fac.get("night_start", "21:30")),
        night_end=_parse_hhmm(fac.get("night_end", "06:30")),
        sleep_report_time=_parse_hhmm(fac.get("sleep_report_time", "07:00")),
        host=srv.get("host", "0.0.0.0"),
        port=int(srv.get("port", 8800)),
        poll_interval=float(srv.get("poll_interval_secs", 5)),
        history_interval=float(srv.get("history_interval_secs", 15)),
        retention_days=int(srv.get("retention_days", 30)),
        database=srv.get("database", "data/carehub.db"),
        dashboard_token=secret_env(srv.get("dashboard_token_env", "CAREHUB_TOKEN")),
        rooms=rooms,
        contacts=raw.get("contacts", {}),
        escalation=raw.get("escalation", {}),
        floors=raw.get("floors", {}),
        mqtt_broker=raw.get("mqtt", {}),
        esp32_udp_port=int(srv.get("esp32_udp_port", 5600)),
        esp32_auto_rooms=bool(srv.get("esp32_auto_rooms", True)),
    )


def get(d: dict, *keys: str, default: Any = None) -> Any:
    """Return the first key present (and not None) in d, searching nested dicts one level deep."""
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    for v in d.values():
        if isinstance(v, dict):
            for k in keys:
                if k in v and v[k] is not None:
                    return v[k]
    return default
