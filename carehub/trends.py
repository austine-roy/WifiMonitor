"""Long-term trends: weekly averages from the hourly roll-up (kept ~1 year) and slow changes against the resident's
own baseline. Day-to-day alerts miss gradual decline – moving a little less every week, sleeping less than in spring,
a resting heart rate that creeps up – which are early signs of frailty, low mood, infection or medication effects.

Slow change = mean of the last RECENT weeks vs the mean of the BASELINE weeks before them (needs data in enough
weeks). Thresholds are deliberately conservative; findings are prompts for a care review, not diagnoses.
"""
from __future__ import annotations

import time
from datetime import date, timedelta

RECENT, BASELINE, MIN_WEEKS = 4, 8, 8
# "resting" heart rate / breathing = the deep-night hours 00–05 local time (see the SQL below)


def _monday(day: str) -> str:
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()


def weekly(store, room_id: str, weeks: int = 26) -> list[dict]:
    """One row per local week (Monday): activity, time in room, resting HR/breathing (00–05 h), sleep hours."""
    since = store._since(room_id, time.time() - weeks * 7 * 86400)
    rows = store._q("""
        SELECT date(hour, 'unixepoch', 'localtime', 'weekday 0', '-6 days') AS week,
               SUM(mo_sum) / NULLIF(SUM(mo_n), 0) AS activity,
               SUM(present_n) * 1.0 / NULLIF(SUM(n), 0) AS in_room,
               SUM(CASE WHEN strftime('%H', hour, 'unixepoch', 'localtime') IN ('00','01','02','03','04') THEN hr_sum END) /
                   NULLIF(SUM(CASE WHEN strftime('%H', hour, 'unixepoch', 'localtime') IN ('00','01','02','03','04') THEN hr_n END), 0) AS night_hr,
               SUM(CASE WHEN strftime('%H', hour, 'unixepoch', 'localtime') IN ('00','01','02','03','04') THEN br_sum END) /
                   NULLIF(SUM(CASE WHEN strftime('%H', hour, 'unixepoch', 'localtime') IN ('00','01','02','03','04') THEN br_n END), 0) AS night_br,
               SUM(online_n) * 1.0 / NULLIF(SUM(n), 0) AS uptime,
               COUNT(*) AS hours
        FROM readings_hourly WHERE room_id=? AND hour>=? GROUP BY week ORDER BY week""", (room_id, since))
    sleep: dict = {}
    for s in store.sleep_reports(room_id, weeks * 7 + 7):
        d = s["data"]
        if d.get("status") == "ok" and d.get("asleep_hours") is not None:
            sleep.setdefault(_monday(s["night"]), []).append(d["asleep_hours"])
    out = []
    for r in rows:
        if (r["hours"] or 0) < 24:                 # less than a day of data that week: not representative
            continue
        sl = sleep.get(r["week"])
        out.append({**r, "sleep_hours": round(sum(sl) / len(sl), 2) if sl else None, "nights": len(sl or [])})
    return out


def _mean(vals):
    v = [x for x in vals if x is not None]
    return sum(v) / len(v) if v else None


def slow_changes(weeks: list[dict]) -> list[dict]:
    """[{metric, level: watch|concern, text, recent, baseline}] – empty if there isn't enough history."""
    if len(weeks) < MIN_WEEKS:
        return []
    recent, base = weeks[-RECENT:], weeks[-(RECENT + BASELINE):-RECENT]
    if len(base) < MIN_WEEKS - RECENT:
        return []
    out = []

    def cmp(key):
        return _mean([w.get(key) for w in recent]), _mean([w.get(key) for w in base])

    r, b = cmp("activity")
    if r is not None and b and b >= 2:
        change = (r - b) / b
        if change <= -0.2:
            out.append({"metric": "activity", "level": "concern" if change <= -0.35 else "watch", "recent": r, "baseline": b,
                        "text": f"Activity has slowly dropped {abs(change):.0%} over the last {RECENT} weeks compared with before."})
    r, b = cmp("in_room")
    if r is not None and b is not None and r - b >= 0.15:
        out.append({"metric": "in_room", "level": "watch", "recent": r, "baseline": b,
                    "text": f"Spending more time in the room: {r:.0%} of the time, was {b:.0%} – possible withdrawal or reduced mobility."})
    r, b = cmp("sleep_hours")
    if r is not None and b is not None and b - r >= 1.0:
        out.append({"metric": "sleep", "level": "concern" if b - r >= 1.5 else "watch", "recent": r, "baseline": b,
                    "text": f"Sleeping about {b - r:.1f} h less per night than before ({r:.1f} h, was {b:.1f} h)."})
    r, b = cmp("night_hr")
    if r is not None and b is not None and r - b >= 6:
        out.append({"metric": "night_hr", "level": "concern" if r - b >= 10 else "watch", "recent": r, "baseline": b,
                    "text": f"Resting heart rate at night has crept up {r - b:.0f} bpm ({r:.0f}, was {b:.0f})."})
    r, b = cmp("night_br")
    if r is not None and b is not None and r - b >= 2:
        out.append({"metric": "night_br", "level": "watch", "recent": r, "baseline": b,
                    "text": f"Breathing at rest is faster than before ({r:.0f}/min, was {b:.0f}/min)."})
    return out


def overview(hub) -> list[dict]:
    """All current residents with a slow change (for Analytics)."""
    res = []
    for room in hub.cfg.rooms:
        if (room.resident or {}).get("vacant"):
            continue
        ch = slow_changes(weekly(hub.store, room.id, RECENT + BASELINE + 1))
        if ch:
            res.append({"room_id": room.id, "resident": room.resident_name, "floor": room.floor, "changes": ch,
                        "worst": "concern" if any(c["level"] == "concern" for c in ch) else "watch"})
    return sorted(res, key=lambda x: (x["worst"] != "concern", x["room_id"]))
