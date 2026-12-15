"""FHIR R4 export of one resident's CareHub data – for GPs, hospitals and EHR imports.

GET /api/rooms/{id}/fhir?days=7[&type=transaction][&experimental=1]   (senior/admin, audited)

Bundle "collection" (default, a document to hand over) or "transaction" (POST it to a FHIR server's base URL):
  Patient       – the resident (name, CareHub identifier); age is not exported as a birth date is unknown
  Device        – the contact-free sensor; states it is NOT a medical device
  Condition     – conditions listed in CareHub (text only, as entered by staff)
  Observation   – hourly mean heart rate (LOINC 8867-4) and respiratory rate (9279-1), vital-signs category,
                  nightly sleep duration (93832-4)
Heart rate from a plain ESP32 is experimental and left out unless experimental=1.
"""
from __future__ import annotations

import time
import uuid

from .report import sensing_info

LOINC = "http://loinc.org"
UCUM = "http://unitsofmeasure.org"
CAT = {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                   "code": "vital-signs", "display": "Vital Signs"}]}
NS = uuid.UUID("6f1c3b7e-2a51-4c0e-9d1a-0c4e5ab2f001")          # stable ids: same data -> same resource ids


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)) + _tz(ts)


def _tz(ts: float) -> str:
    off = time.localtime(ts).tm_gmtoff
    sign = "+" if off >= 0 else "-"
    off = abs(off)
    return f"{sign}{off // 3600:02d}:{off % 3600 // 60:02d}"


def _id(*parts) -> str:
    return str(uuid.uuid5(NS, "|".join(str(p) for p in parts)))


def hourly_stats(store, room_id: str, since: float, until: float) -> list[dict]:
    """Per LOCAL clock hour (doctors expect 14:00-15:00, not UTC hours that are :30 off in India)."""
    rows = store._q("""
        SELECT strftime('%Y-%m-%d %H', ts, 'unixepoch', 'localtime') AS lh,
               AVG(heart_bpm) AS hr, COUNT(heart_bpm) AS hr_n, MIN(heart_bpm) AS hr_min, MAX(heart_bpm) AS hr_max,
               AVG(breathing_bpm) AS br, COUNT(breathing_bpm) AS br_n, MIN(breathing_bpm) AS br_min,
               MAX(breathing_bpm) AS br_max
        FROM readings WHERE room_id=? AND ts>=? AND ts<? AND online=1 GROUP BY lh ORDER BY lh""",
                    (room_id, store._since(room_id, since), until))
    for r in rows:
        r["hour"] = time.mktime(time.strptime(r.pop("lh"), "%Y-%m-%d %H"))
    return rows


def build_bundle(hub, room, days: int = 7, bundle_type: str = "collection",
                 experimental: bool = False) -> tuple[dict, dict]:
    now = time.time()
    since = now - days * 86400
    facility = hub.cfg.facility_name
    res = room.resident or {}
    sens = sensing_info(hub, room)
    want_hr = sens["hr_reliable"] or experimental
    pid, did = _id(facility, room.id, "patient", res.get("name", "")), _id(facility, room.id, "device")
    patient_ref, device_ref = f"urn:uuid:{pid}", f"urn:uuid:{did}"
    entries: list[dict] = []

    def add(resource: dict, rid: str) -> None:
        resource["id"] = rid
        e = {"fullUrl": f"urn:uuid:{rid}", "resource": resource}
        if bundle_type == "transaction":
            e["request"] = {"method": "POST", "url": resource["resourceType"]}
        entries.append(e)

    name = str(res.get("name") or f"Room {room.id} resident")
    pname = {"use": "usual", "text": name}
    parts = name.split()
    if len(parts) >= 2:
        pname.update({"family": parts[-1], "given": parts[:-1]})
    add({"resourceType": "Patient",
         "identifier": [{"system": "urn:carehub:resident", "value": f"{room.id}"}],
         "name": [pname],
         "active": True}, pid)

    add({"resourceType": "Device",
         "status": "active",
         "manufacturer": "CareHub",
         "deviceName": [{"name": sens["label"], "type": "user-friendly-name"}],
         "type": {"text": "Contact-free WiFi / radar vital-sign sensing"},
         "note": [{"text": "Not a medical device. Values are contact-free estimates (WiFi CSI / mmWave radar) "
                           "and indicative only; confirm clinically before acting."
                           + ("" if sens["hr_reliable"] else " Heart rate from a plain ESP32 is experimental.")}]},
        did)

    for c in res.get("conditions") or []:
        add({"resourceType": "Condition",
             "clinicalStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                                            "code": "active"}]},
             "code": {"text": str(c)},
             "subject": {"reference": patient_ref},
             "note": [{"text": f"As recorded by {facility} staff in CareHub."}]}, _id(facility, room.id, "cond", c))

    def obs(code, display, unit, value, start, end, n, lo, hi, key):
        o = {"resourceType": "Observation", "status": "final", "category": [CAT],
             "code": {"coding": [{"system": LOINC, "code": code, "display": display}], "text": display},
             "subject": {"reference": patient_ref}, "device": {"reference": device_ref},
             "effectivePeriod": {"start": _iso(start), "end": _iso(end)},
             "valueQuantity": {"value": round(value, 1), "unit": unit, "system": UCUM, "code": unit},
             "method": {"text": "Contact-free sensing (CareHub), mean of the period"},
             "note": [{"text": f"Mean of {n} readings in the period"
                               + (f", range {lo:.0f}-{hi:.0f} {unit}" if lo is not None and hi is not None else "")
                               + "."}]}
        add(o, _id(facility, room.id, key, start))

    n_hr = n_br = n_sleep = 0
    for h in hourly_stats(hub.store, room.id, since, now):
        start, end = h["hour"], h["hour"] + 3600
        if want_hr and h["hr"] is not None and h["hr_n"] >= 4:
            obs("8867-4", "Heart rate", "/min", h["hr"], start, end, h["hr_n"], h["hr_min"], h["hr_max"], "hr")
            n_hr += 1
        if sens["breathing"] and h["br"] is not None and h["br_n"] >= 4:
            obs("9279-1", "Respiratory rate", "/min", h["br"], start, end, h["br_n"], h["br_min"], h["br_max"], "br")
            n_br += 1

    start_day = time.strftime("%Y-%m-%d", time.localtime(since))
    for n in hub.store.sleep_reports(room.id, days + 5):
        d = n["data"]
        if n["night"] < start_day or d.get("status") != "ok" or d.get("asleep_hours") is None:
            continue
        s, e = d.get("sleep_onset_ts"), d.get("final_wake_ts")
        if not (s and e):
            continue
        how = "estimated from stillness" if d.get("sleep_method") == "movement" else "from breathing and stillness"
        add({"resourceType": "Observation", "status": "final",
             "code": {"coding": [{"system": LOINC, "code": "93832-4", "display": "Sleep duration"}],
                      "text": "Sleep duration"},
             "subject": {"reference": patient_ref}, "device": {"reference": device_ref},
             "effectivePeriod": {"start": _iso(s), "end": _iso(e)},
             "valueQuantity": {"value": d["asleep_hours"], "unit": "h", "system": UCUM, "code": "h"},
             "method": {"text": f"Contact-free sensing (CareHub), {how}"},
             "note": [{"text": f"Night of {n['night']}: score {d.get('score')}/100, "
                               f"{d.get('wake_episodes')} awakenings"
                               + (f", {d['apnea_per_hour']} breathing pauses/hour" if d.get("apnea_per_hour") is not None else "")
                               + "."}]}, _id(facility, room.id, "sleep", n["night"]))
        n_sleep += 1

    bundle = {"resourceType": "Bundle", "id": _id(facility, room.id, "bundle", int(now)), "type": bundle_type,
              "timestamp": _iso(now),
              "meta": {"tag": [{"system": "urn:carehub", "code": "contact-free-sensing",
                                "display": "Generated by CareHub - not a medical device"}]},
              "entry": entries}
    return bundle, {"heart_rate": n_hr, "respiratory_rate": n_br, "sleep": n_sleep, "hr_included": want_hr}
