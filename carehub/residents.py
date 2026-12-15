"""Change of resident: archive the leaving resident's records, close their stay, start fresh for the next person.

Data is stored per room. Without this, a new resident in room 101 would inherit the previous person's history,
reports, FHIR export and even their family's portal access. A residency marks who lived in a room from when to when;
every per-room query in the store starts at the current residency (store._since).
"""
from __future__ import annotations

import io
import json
import math
import os
import tarfile
import time

from .backup import backup_dir

REASONS = {"moved": "Moved out", "hospital": "Long hospital stay", "deceased": "Passed away", "other": "Other"}


def archive_dir(cfg) -> str:
    d = os.path.join(backup_dir(cfg), "residents")
    os.makedirs(d, exist_ok=True)
    return d


def build_archive(hub, room, reason: str, by: str) -> str:
    """Everything CareHub holds about the leaving resident, as one owner-only .tar.gz (FHIR + JSON)."""
    from .fhir import build_bundle
    from . import family as fam, incidents as _inc
    st = hub.store
    start = st.room_since.get(room.id, 0) or 0
    first = st._q("SELECT MIN(ts) t FROM readings WHERE room_id=? AND ts>=?", (room.id, start))[0]["t"] or time.time()
    days = max(1, min(3650, math.ceil((time.time() - max(start, first)) / 86400)))
    bundle, counts = build_bundle(hub, room, days, "collection", experimental=False)
    parts = {
        "manifest.json": {"room": room.id, "resident": room.resident, "reason": REASONS.get(reason, reason),
                          "stay_from": start or None, "stay_until": time.time(), "archived_by": by,
                          "facility": hub.cfg.facility_name, "fhir_counts": counts,
                          "note": "Records CareHub held for this resident. Contact-free sensing – not a medical device."},
        "fhir.json": bundle,
        "alerts.json": st.alerts(0, room.id, 1_000_000),
        "notes.json": st.notes(room.id, 0, 1_000_000),
        "room_checks.json": st.checks(room.id, 0),
        "sleep_reports.json": st.sleep_reports(room.id, 100_000),
        "family_messages.json": fam.messages(st, room.id, 1_000_000),
        "family_access.json": fam.members(st, room.id),
        "incidents.json": [_inc.get(st, r["id"]) for r in _inc.listing(st, room.id)],
    }
    name = time.strftime(f"resident-{room.id}-%Y%m%d-%H%M%S.tar.gz")     # no names in file names
    path = os.path.join(archive_dir(hub.cfg), name)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f, tarfile.open(fileobj=f, mode="w:gz") as tar:
        for fn, data in parts.items():
            raw = json.dumps(data, indent=1, ensure_ascii=False, default=str).encode()
            ti = tarfile.TarInfo(fn)
            ti.size, ti.mtime, ti.mode = len(raw), int(time.time()), 0o600
            tar.addfile(ti, io.BytesIO(raw))
        from . import photos
        img = photos.get(hub, room.id)
        if img:
            ti = tarfile.TarInfo("photo.jpg")
            ti.size, ti.mtime, ti.mode = len(img), int(time.time()), 0o600
            tar.addfile(ti, io.BytesIO(img))
    return name


def move_out(hub, room, reason: str, by: str) -> dict:
    from . import family as fam
    st = hub.store
    name = (room.resident or {}).get("name", "")
    archive = build_archive(hub, room, reason, by)            # before anything changes
    from . import photos
    photos.delete(hub, room.id)                                # the photo is in the archive now
    closed = 0
    for a in st.active_alerts():
        if a["room_id"] == room.id:
            st.resolve_alert(a["id"], by, f"Resident left the room ({REASONS.get(reason, reason)})")
            hub.bus.publish("alert", hub.alert_view(st.get_alert(a["id"])))
            closed += 1
    revoked = 0
    for m in fam.members(st, room.id):
        revoked += fam.revoke(st, room.id, m["id"], by)
    st.residency_end(room.id, reason, by, archive)
    st.residency_start(room.id, "")                           # vacant from now on: old data out of every view
    _set_resident(hub, room.id, {"name": "", "vacant": True}, by, "resident_move_out",
                  {"room": room.id, "resident": name, "reason": reason, "archive": archive})
    return {"archive": archive, "alerts_closed": closed, "family_access_removed": revoked}


def move_in(hub, room, resident: dict, by: str) -> dict:
    st = hub.store
    clean = {k: v for k, v in resident.items() if k in ("name", "age", "conditions", "notes", "family_contact") and v not in (None, "", [])}
    if not str(clean.get("name", "")).strip():
        raise ValueError("the new resident's name is required")
    st.residency_start(room.id, clean["name"])               # ends the vacant period, starts this stay
    _set_resident(hub, room.id, clean, by, "resident_move_in", {"room": room.id, "resident": clean["name"]})
    return {"ok": True}


def _set_resident(hub, room_id: str, resident: dict, by: str, action: str, detail: dict) -> None:
    raw = json.loads(json.dumps(hub.cfg.raw))
    for r in raw.get("rooms", []):
        if str(r["id"]) == room_id:
            r["resident"] = resident
            if resident.get("vacant"):
                r.pop("thresholds", None)                     # personal alert limits belonged to the old resident
    hub.save_config(raw, by, action, detail)
    # fresh live state: no timers, sleep state or motion history carried over to the next person
    hub.engine.state.pop(room_id, None)
    hub.engine.ensure_room(room_id)
    hub.scene.pop(room_id, None)
