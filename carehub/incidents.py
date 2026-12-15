"""Incident reports (falls and other serious events): structured, pre-filled from what CareHub already knows,
draft -> submitted -> reviewed by a senior. Stored per room; scoped to the current resident like everything else.

The report data is a JSON document with these sections (all optional except kind/when):
  event:      kind, when_ts, alert_id, found_by, witnessed (yes/no/unknown), location (bed/chair/room/bathroom/out/…),
              position_found (floor/bed/chair/…), description
  injuries:   none | list of {area, type}; pain, head_injury (bool), conscious (bool)
  actions:    first_aid, observations_after (text), doctor_informed_ts, family_informed_ts, hospital (bool), other
  causes:     list from CAUSES + other
  follow_up:  list of planned changes + other
  auto:       what CareHub recorded (read-only): alert times, response, vitals before/after, position, staff on shift
"""
from __future__ import annotations

import json
import time

KINDS = {"fall": "Fall", "near_miss": "Near miss / found on floor uninjured", "call": "Call for help",
         "breathing": "Breathing problem", "other": "Other incident"}
ALERT_TO_KIND = {"fall": "fall", "suspected_fall": "fall", "fall_no_movement": "fall", "apnea": "breathing",
                 "br_low": "breathing", "call_button": "call"}
CAUSES = ["Getting up at night / toileting", "Footwear or clothing", "Wet or slippery floor", "Poor lighting",
          "Bed or chair height", "Walking aid not used", "Dizziness / low blood pressure", "New or changed medication",
          "Confusion / dementia", "Infection or unwell", "Rushing / impulsive", "Unknown"]
FOLLOW_UP = ["Review falls risk assessment", "Medication review with doctor", "Night light / sensor light",
             "Bed lowered / chair alarm / floor mat", "Toileting schedule at night", "Physiotherapy / walking aid check",
             "Footwear changed", "Room check more often", "Family informed of plan"]
STATUSES = ("draft", "submitted", "reviewed")


def _since(store, room_id: str) -> float:
    return store.room_since.get(room_id, 0)


def prefill(hub, room, alert: dict | None) -> dict:
    """What CareHub knows about the event – staff confirm/complete the rest."""
    st = hub.store
    when = alert["opened_ts"] if alert else time.time()

    def vit(a: float, b: float) -> dict:
        rows = [r for r in st.history(room.id, a, b) if r.get("online")]
        avg = lambda k: (round(sum(x[k] for x in rows if x.get(k) is not None) /
                               max(1, sum(1 for x in rows if x.get(k) is not None)), 1)
                         if any(x.get(k) is not None for x in rows) else None)
        return {"heart_bpm": avg("heart_bpm"), "breathing_bpm": avg("breathing_bpm"), "samples": len(rows)}
    pos = [p for p in st.positions(room.id, when - 120) if p["ts"] <= when + 60]
    zone = next((p["zone"] for p in reversed(pos) if p.get("zone") not in (None, "unknown", "offline")), None)
    posture = next((p["posture"] for p in reversed(pos) if p.get("posture")), None)
    on_duty = [{"name": d["name"], "floor": d.get("floor")} for d in st.on_duty()]
    auto = {"when_ts": when, "room": room.id, "resident": room.resident_name,
            "vitals_30min_before": vit(when - 1800, when), "vitals_30min_after": vit(when, when + 1800),
            "sensor_zone": zone, "sensor_posture": posture, "staff_on_shift": on_duty}
    if alert:
        auto.update({"alert_id": alert["id"], "alert": alert.get("message"), "alert_kind": alert.get("kind"),
                     "acknowledged_by": alert.get("acked_by"),
                     "response_secs": round(alert["acked_ts"] - alert["opened_ts"]) if alert.get("acked_ts") else None,
                     "closed_note": alert.get("note")})
    loc = {"bed": "bed", "chair": "chair", "bathroom": "bathroom", "out": "out of room", "floor": "room"}.get(zone or "", "")
    return {"event": {"kind": ALERT_TO_KIND.get((alert or {}).get("kind"), "other"), "when_ts": when,
                      "alert_id": (alert or {}).get("id"), "witnessed": "unknown", "location": loc,
                      "position_found": "floor" if posture == "fallen" else "", "description": ""},
            "injuries": {"none": None, "list": [], "pain": "", "head_injury": None, "conscious": None},
            "actions": {"first_aid": "", "observations_after": "", "doctor_informed_ts": None,
                        "family_informed_ts": None, "hospital": None, "other": ""},
            "causes": {"list": [], "other": ""}, "follow_up": {"list": [], "other": ""}, "auto": auto}


def create(hub, room, alert: dict | None, by: str) -> int:
    existing = hub.store._q("SELECT id FROM incidents WHERE alert_id=? AND room_id=?", (alert["id"], room.id)) if alert else []
    if existing:
        return existing[0]["id"]                     # one report per alert
    data = prefill(hub, room, alert)
    return hub.store._x("INSERT INTO incidents(room_id,alert_id,kind,when_ts,created_ts,created_by,status,data) "
                        "VALUES (?,?,?,?,?,?,?,?)", (room.id, (alert or {}).get("id"), data["event"]["kind"],
                                                     data["event"]["when_ts"], time.time(), by, "draft", json.dumps(data)))


def get(store, iid: int) -> dict | None:
    rows = store._q("SELECT * FROM incidents WHERE id=?", (iid,))
    if not rows:
        return None
    r = rows[0]
    r["data"] = json.loads(r["data"])
    return r


def listing(store, room_id: str | None = None, since_ts: float = 0) -> list[dict]:
    if room_id:
        rows = store._q("SELECT id, room_id, alert_id, kind, when_ts, created_by, status, submitted_by, reviewed_by "
                        "FROM incidents WHERE room_id=? AND when_ts>=? ORDER BY when_ts DESC",
                        (room_id, max(since_ts, _since(store, room_id))))
    else:
        rows = store._current(store._q("SELECT id, room_id, alert_id, kind, when_ts, created_by, status, submitted_by, "
                                       "reviewed_by FROM incidents WHERE when_ts>=? ORDER BY when_ts DESC", (since_ts,)),
                              "when_ts")
    return rows


def _clean(old: dict, new: dict) -> dict:
    """Only the editable sections; `auto` stays what CareHub recorded."""
    out = dict(old)
    for sec in ("event", "injuries", "actions", "causes", "follow_up"):
        if isinstance(new.get(sec), dict):
            merged = dict(old.get(sec) or {})
            for k, v in new[sec].items():
                if isinstance(v, str):
                    v = v[:4000]
                elif isinstance(v, list):
                    v = [x if not isinstance(x, str) else x[:200] for x in v[:40]]
                merged[k] = v
            out[sec] = merged
    if out["event"].get("kind") not in KINDS:
        out["event"]["kind"] = old["event"]["kind"]
    return out


def update(store, inc: dict, data: dict) -> dict:
    if inc["status"] == "reviewed":
        raise ValueError("a reviewed report can't be changed")
    new = _clean(inc["data"], data)
    store._x("UPDATE incidents SET data=?, kind=? WHERE id=?", (json.dumps(new), new["event"]["kind"], inc["id"]))
    return new


def missing(data: dict) -> list[str]:
    """Plain-language list of what must be filled in before submitting."""
    m = []
    e, inj, act = data["event"], data["injuries"], data["actions"]
    if not str(e.get("description", "")).strip():
        m.append("What happened (description)")
    if e.get("kind") == "fall":
        if inj.get("none") is None:
            m.append("Injuries: tick “no injury” or list them")
        if inj.get("head_injury") is None:
            m.append("Was the head hit?")
        if inj.get("conscious") is None:
            m.append("Was the resident conscious?")
        if not data["causes"].get("list") and not str(data["causes"].get("other", "")).strip():
            m.append("Possible causes (tick at least one, or “Unknown”)")
    if act.get("hospital") is None:
        m.append("Transferred to hospital? yes / no")
    return m


def submit(store, inc: dict, by: str) -> None:
    gaps = missing(inc["data"])
    if gaps:
        raise ValueError("please complete: " + "; ".join(gaps))
    store._x("UPDATE incidents SET status='submitted', submitted_by=?, submitted_ts=? WHERE id=?", (by, time.time(), inc["id"]))


def review(store, inc: dict, by: str, comment: str) -> None:
    if inc["status"] != "submitted":
        raise ValueError("only a submitted report can be reviewed")
    data = dict(inc["data"], review={"comment": comment[:2000], "by": by, "ts": time.time()})
    store._x("UPDATE incidents SET status='reviewed', reviewed_by=?, reviewed_ts=?, data=? WHERE id=?",
             (by, time.time(), json.dumps(data), inc["id"]))


def falls_summary(hub, days: int = 90) -> dict:
    """Who, when, where – patterns for the care team (current residents only)."""
    since = time.time() - days * 86400
    rows = [r for r in listing(hub.store, None, since) if r["kind"] in ("fall", "near_miss")]
    by_res: dict = {}
    hours = [0] * 24
    places: dict = {}
    for r in rows:
        room = hub.cfg.room(r["room_id"])
        key = r["room_id"]
        by_res.setdefault(key, {"room_id": key, "resident": room.resident_name if room else key, "n": 0})["n"] += 1
        hours[time.localtime(r["when_ts"]).tm_hour] += 1
        inc = get(hub.store, r["id"])
        loc = (inc["data"]["event"].get("location") or inc["data"]["auto"].get("sensor_zone") or "unknown") if inc else "unknown"
        places[loc] = places.get(loc, 0) + 1
    return {"days": days, "total": len(rows), "by_resident": sorted(by_res.values(), key=lambda x: -x["n"]),
            "by_hour": hours, "by_place": places,
            "repeat_fallers": [x for x in by_res.values() if x["n"] >= 2]}
