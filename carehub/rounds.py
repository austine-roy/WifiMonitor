"""Room checks ("rounds"): staff scan the QR code on the door and record what they found.

facility.rounds = {"night_minutes": 120, "day_minutes": 0}   (0 = no rounds expected in that period)
A room is *overdue* when more than the interval has passed since its last check – counted from the start of the
current night at the latest, so nothing is overdue the moment night begins.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

OUTCOMES = {"ok": "Resident OK", "attention": "Needs attention", "absent": "Not in room", "repositioned": "Repositioned"}


def settings(cfg) -> dict:
    r = cfg.raw.get("facility", {}).get("rounds") or {}
    return {"night_minutes": int(r.get("night_minutes", 120)), "day_minutes": int(r.get("day_minutes", 0))}


def period_start(cfg, now: float | None = None) -> tuple[bool, float]:
    """(is_night, start of the current night or day period) for 'now'."""
    dt = datetime.fromtimestamp(now or time.time())
    night = cfg.is_night(dt.time())
    edge = cfg.night_start if night else cfg.night_end
    start = dt.replace(hour=edge.hour, minute=edge.minute, second=0, microsecond=0)
    if start > dt:
        start -= timedelta(days=1)
    return night, start.timestamp()


def status(cfg, last: dict | None, now: float | None = None) -> dict:
    now = now or time.time()
    s = settings(cfg)
    night, start = period_start(cfg, now)
    interval = s["night_minutes"] if night else s["day_minutes"]
    since = max(last["ts"] if last else 0, start)
    overdue = interval > 0 and now - since > interval * 60
    return {"interval_minutes": interval, "night": night, "last": last,
            "due_ts": since + interval * 60 if interval > 0 else None, "overdue": overdue}
