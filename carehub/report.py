"""Shift handover report + daily digest text."""
from __future__ import annotations

import time

SEV = {"critical": 0, "warning": 1, "info": 2}


def build_report(hub, floor: str | None = None, hours: float = 12.0) -> dict:
    now = time.time()
    since = now - hours * 3600
    rooms = [r for r in hub.cfg.rooms if not floor or r.floor == floor]
    vit = {v["room_id"]: v for v in hub.store.vitals_summary(since)}
    alerts = hub.store.alerts(since, limit=100000)
    active = hub.store.active_alerts()
    notes = hub.store.notes(None, since, 2000)
    sleep = {}
    for s in hub.store.sleep_reports(None, 3 * max(1, len(hub.cfg.rooms))):
        sleep.setdefault(s["room_id"], s)
    checks_all = hub.store.checks(None, since)
    from .incidents import listing as _incidents
    incs = _incidents(hub.store, None, time.time() - 14 * 86400)
    by_room: dict = {}
    for kind, rows in (("alerts", alerts), ("active", active), ("notes", notes), ("checks", checks_all)):
        for x in rows:
            by_room.setdefault((kind, x["room_id"]), []).append(x)
    out = []
    for room in rooms:
        st = hub.engine.state.get(room.id)
        ra = [hub.alert_view(a) for a in by_room.get(("alerts", room.id), [])]
        ra_active = [hub.alert_view(a) for a in by_room.get(("active", room.id), []) if a["opened_ts"] < since]
        v = vit.get(room.id, {})
        sl = sleep.get(room.id)
        flags = []
        for a in ra:
            if a["severity"] == "critical":
                flags.append(f"{a['label']} at {time.strftime('%H:%M', time.localtime(a['opened_ts']))}")
        if any(a["status"] != "resolved" for a in ra + ra_active):
            flags.append("Unresolved alert – follow up")
        if sl and sl["data"].get("poor"):
            flags.append("Poor sleep: " + ", ".join(sl["data"].get("reasons", [])))
        if v and v.get("uptime_ratio") is not None and v["uptime_ratio"] < 0.9:
            flags.append(f"Sensor offline {round((1 - v['uptime_ratio']) * 100)}% of the shift")
        act = hub.activity(room, hours)
        z = act["zones"]
        tracked = sum(v for k, v in z.items() if k not in ("offline", "unknown"))
        if tracked > hours * 3600 * 0.5 and z.get("bed", 0) / tracked > 0.9 and hours >= 12:
            flags.append(f"In bed {round(100 * z['bed'] / tracked)}% of the shift – check mobility / mood")
        worst = min((SEV[a["severity"]] for a in ra + ra_active), default=9)
        rc = by_room.get(("checks", room.id), [])
        drafts = [i for i in incs if i["room_id"] == room.id and i["status"] == "draft"]
        if drafts:
            flags.append(f"Incident report not finished ({len(drafts)}) – complete and submit")
        if any(c["outcome"] == "attention" for c in rc):
            flags.append("Room check found something – see notes")
        out.append({
            "checks": sorted(rc, key=lambda c: c["ts"]),
            "room": room.public(), "status": st.status if st else "unknown",
            "reading": dict(st.latest) if st and st.latest else {},
            "alerts": sorted(ra, key=lambda a: a["opened_ts"]), "carried_over": ra_active,
            "vitals": v, "sleep": sl, "flags": flags,
            "notes": by_room.get(("notes", room.id), []),
            "zones": z,
            "priority": worst,
        })
    out.sort(key=lambda x: (x["priority"], -len(x["flags"]), x["room"]["id"]))
    acked = [a for a in alerts if a["acked_ts"]]
    return {
        "facility": hub.cfg.facility_name, "floor": floor, "hours": hours,
        "from_ts": since, "to_ts": now, "generated_ts": now,
        "totals": {
            "residents": len(rooms),
            "alerts": sum(len(x["alerts"]) for x in out),
            "critical": sum(1 for x in out for a in x["alerts"] if a["severity"] == "critical"),
            "unresolved": sum(1 for x in out for a in x["alerts"] + x["carried_over"] if a["status"] != "resolved"),
            "needs_attention": sum(1 for x in out if x["flags"]),
            "avg_ack_secs": round(sum(a["acked_ts"] - a["opened_ts"] for a in acked) / len(acked)) if acked else None,
        },
        "residents": out,
        "shifts": [s for s in hub.store.duty_history(since)
                   if not floor or not s.get("floor") or str(s["floor"]) == str(floor)],
    }


def digest_text(rep: dict) -> str:
    t = rep["totals"]
    lines = [f"CareHub daily summary – {rep['facility']}",
             f"Last {int(rep['hours'])} h: {t['alerts']} alerts ({t['critical']} critical), "
             f"{t['unresolved']} unresolved, {t['needs_attention']}/{t['residents']} residents need attention."]
    if t["avg_ack_secs"] is not None:
        lines.append(f"Average time to acknowledge: {round(t['avg_ack_secs'] / 60, 1)} min.")
    for r in rep["residents"]:
        if not r["flags"]:
            continue
        lines.append(f"• Room {r['room']['id']} {r['room']['resident'].get('name', '')}: " + "; ".join(r["flags"][:4]))
    if t["needs_attention"] == 0:
        lines.append("Nothing unusual. ✅")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Weekly (or N-day) report for one resident – for families, GPs and care reviews
# ---------------------------------------------------------------------------
def _mean(vals):
    v = [x for x in vals if x is not None]
    return round(sum(v) / len(v), 1) if v else None


def _sleep_period(nights: list[dict]) -> dict:
    ok = [n["data"] for n in nights if n["data"].get("status") == "ok"]
    return {
        "nights": len(nights), "nights_ok": len(ok),
        "nights_no_presence": sum(1 for n in nights if n["data"].get("status") == "no_presence_data"),
        "movement_nights": sum(1 for d in ok if d.get("sleep_method") == "movement"),
        "score": _mean([d.get("score") for d in ok]),
        "asleep_hours": _mean([d.get("asleep_hours") for d in ok]),
        "efficiency": _mean([d.get("efficiency") for d in ok]),
        "wake_episodes": _mean([d.get("wake_episodes") for d in ok]),
        "apnea_per_hour": _mean([d.get("apnea_per_hour") for d in ok]),
        "movements_per_hour": _mean([d.get("movements_per_hour") for d in ok]),
        "latency_min": _mean([d.get("latency_min") for d in ok]),
        "sleep_hr_avg": _mean([d.get("sleep_hr_avg") for d in ok]),
        "sleep_br_avg": _mean([d.get("sleep_br_avg") for d in ok]),
        "poor_nights": sum(1 for d in ok if d.get("poor")),
    }


def _vitals_period(days: list[dict]) -> dict:
    n = sum(d["samples"] for d in days) or 0

    def w(key):       # sample-weighted mean of daily averages
        num = sum(d[key] * d["samples"] for d in days if d.get(key) is not None)
        den = sum(d["samples"] for d in days if d.get(key) is not None)
        return round(num / den, 1) if den else None
    return {
        "samples": n,
        "hr_avg": w("hr_avg"), "br_avg": w("br_avg"), "motion_avg": w("motion_avg"),
        "presence_ratio": w("presence_ratio"), "uptime_ratio": w("uptime_ratio"),
        "hr_min": min((d["hr_min"] for d in days if d.get("hr_min") is not None), default=None),
        "hr_max": max((d["hr_max"] for d in days if d.get("hr_max") is not None), default=None),
        "br_min": min((d["br_min"] for d in days if d.get("br_min") is not None), default=None),
        "br_max": max((d["br_max"] for d in days if d.get("br_max") is not None), default=None),
    }


def sensing_info(hub, room) -> dict:
    """What the room's sensor can measure, so the report only draws conclusions it can support."""
    info = {"source": room.source, "label": {"ruview": "RuView sensing server", "mqtt": "RuView (MQTT)",
                                             "push": "HTTP push device", "simulate": "Simulator",
                                             "esp32": "CareHub Room Node (plain ESP32)"}.get(room.source, room.source),
            "breathing": True, "hr_reliable": True, "notes": []}
    if room.source != "esp32":
        return info
    nodes = hub.esp32.nodes_for(room) if hub.esp32 else []
    devs = {d["node"]: d for d in hub.esp32.devices()} if hub.esp32 else {}
    mine = [devs[n.id] for n in nodes if n.id in devs]
    info["nodes"] = [{"node": d["node"], "mode": d["mode"], "online": d["online"], "calibrated": d["calibrated"]} for d in mine]
    info["hr_reliable"] = False
    if not mine:
        info["notes"].append("No ESP32 node has connected for this room since CareHub started – the report uses stored data only.")
        return info
    if all(d["mode"] == "rssi" for d in mine):
        info["breathing"] = False
        info["notes"].append("ESP32 in signal-strength mode (no CSI): presence and movement only. Sleep is estimated from "
                             "stillness at night; breathing and heart rate are not measured.")
    else:
        info["notes"].append("ESP32 with WiFi CSI: presence, movement and breathing are measured. Heart rate from a plain "
                             "ESP32 is experimental and is not used for the summary.")
    if not any(d["calibrated"] for d in mine):
        info["notes"].append("Not calibrated – an empty room can't be told apart from someone lying still. "
                             "Calibrate once with the room empty (Admin → ESP32 devices → Calibrate).")
    return info


def _observations(cur: dict, prev: dict, sl: dict, psl: dict, alerts: list, prev_alerts: list, th: dict,
                  sensing: dict | None = None) -> list[dict]:
    """Plain-language findings, each {level: concern|watch|good, text}. Only meaningful changes are reported."""
    out = []

    def add(level, text):
        out.append({"level": level, "text": text})

    falls = [a for a in alerts if a["kind"] in ("fall", "suspected_fall", "no_movement_after_fall")]
    if falls:
        add("concern", f"{len(falls)} fall-related alert{'s' if len(falls) > 1 else ''} this period – review falls risk.")
    calls = [a for a in alerts if a["kind"] == "call_button"]
    if len(calls) >= 3:
        add("watch", f"Used the call button {len(calls)} times.")
    crit = [a for a in alerts if a["severity"] == "critical" and a not in falls and a not in calls]
    if crit:
        add("concern", f"{len(crit)} other critical alert{'s' if len(crit) > 1 else ''} (e.g. {crit[0]['message']}).")

    sensing = sensing or {"breathing": True, "hr_reliable": True}
    est = " (estimated from stillness)" if sl["nights_ok"] and sl["movement_nights"] >= sl["nights_ok"] / 2 else ""
    if sl["nights_ok"]:
        if sl["asleep_hours"] is not None and sl["asleep_hours"] < th.get("poor_sleep_min_hours", 4.5):
            add("concern", f"Short sleep{est}: {sl['asleep_hours']} h a night on average.")
        if psl["nights_ok"] and sl["asleep_hours"] is not None and psl["asleep_hours"] is not None:
            d = sl["asleep_hours"] - psl["asleep_hours"]
            if d <= -1:
                add("watch", f"Sleeping {abs(d):.1f} h less per night than the previous period.")
            elif d >= 1:
                add("good", f"Sleeping {d:.1f} h more per night than the previous period.")
        if sl["poor_nights"] >= max(2, sl["nights_ok"] // 2):
            add("watch", f"Poor sleep on {sl['poor_nights']} of {sl['nights_ok']} nights.")
        if sl["apnea_per_hour"] is not None and sl["apnea_per_hour"] >= 5:
            add("concern" if sl["apnea_per_hour"] >= 15 else "watch",
                f"About {sl['apnea_per_hour']:.0f} breathing pauses per hour asleep – consider a sleep-apnoea assessment.")
        if psl["nights_ok"] and sl["movements_per_hour"] is not None and psl["movements_per_hour"] is not None \
                and sl["movements_per_hour"] - psl["movements_per_hour"] >= 3:
            add("watch", f"More restless at night ({sl['movements_per_hour']:.0f} movements/h, was {psl['movements_per_hour']:.0f}).")
        if sl["latency_min"] is not None and sl["latency_min"] >= 45:
            add("watch", f"Takes about {sl['latency_min']:.0f} min to fall asleep.")
    elif sl["nights_no_presence"]:
        add("watch", "Sleep could not be measured: the sensor couldn't tell whether the resident was in the room "
                     "(calibrate the room sensor while the room is empty).")
    else:
        add("watch", "No complete sleep report this period (sensor offline or reports not generated).")

    if not sensing["hr_reliable"]:
        cur, prev = dict(cur, hr_avg=None), dict(prev, hr_avg=None)
        sl, psl = dict(sl, sleep_hr_avg=None), dict(psl, sleep_hr_avg=None)
    if not sensing["breathing"]:
        cur, prev = dict(cur, br_avg=None), dict(prev, br_avg=None)
    if cur["hr_avg"] is not None and prev["hr_avg"] is not None and abs(cur["hr_avg"] - prev["hr_avg"]) >= 8:
        add("watch", f"Average heart rate {'up' if cur['hr_avg'] > prev['hr_avg'] else 'down'} "
                     f"{abs(cur['hr_avg'] - prev['hr_avg']):.0f} bpm (now {cur['hr_avg']:.0f}).")
    if sl["sleep_hr_avg"] is not None and psl["sleep_hr_avg"] is not None and sl["sleep_hr_avg"] - psl["sleep_hr_avg"] >= 6:
        add("watch", f"Resting heart rate while asleep is up {sl['sleep_hr_avg'] - psl['sleep_hr_avg']:.0f} bpm – possible infection, pain or medication effect.")
    if cur["br_avg"] is not None and prev["br_avg"] is not None and cur["br_avg"] - prev["br_avg"] >= 3:
        add("watch", f"Breathing faster on average ({cur['br_avg']:.0f}/min, was {prev['br_avg']:.0f}).")
    if cur["motion_avg"] is not None and prev["motion_avg"] is not None and prev["motion_avg"] >= 3 \
            and cur["motion_avg"] < prev["motion_avg"] * 0.7:
        add("watch", f"Less active in the room than the previous period ({cur['motion_avg']:.0f}% vs {prev['motion_avg']:.0f}%).")
    if cur["uptime_ratio"] is not None and cur["uptime_ratio"] < 0.9:
        add("watch", f"Sensor was offline {round((1 - cur['uptime_ratio']) * 100)}% of the time – data is incomplete.")
    if len(alerts) < len(prev_alerts) and not falls and not crit:
        add("good", f"Fewer alerts than the previous period ({len(alerts)} vs {len(prev_alerts)}).")
    if not any(o["level"] != "good" for o in out):
        add("good", "No concerns detected this period.")
    order = {"concern": 0, "watch": 1, "good": 2}
    return sorted(out, key=lambda o: order[o["level"]])


def _slow(hub, room, sensing) -> list[dict]:
    from . import trends
    ch = trends.slow_changes(trends.weekly(hub.store, room.id, trends.RECENT + trends.BASELINE + 1))
    if not sensing.get("hr_reliable", True):
        ch = [c for c in ch if c["metric"] != "night_hr"]
    if not sensing.get("breathing", True):
        ch = [c for c in ch if c["metric"] != "night_br"]
    return [{"level": c["level"], "text": "📉 " + c["text"]} for c in ch]


def build_resident_report(hub, room, days: int = 7) -> dict:
    now = time.time()
    start, prev_start = now - days * 86400, now - 2 * days * 86400
    # a night is labelled with the evening it began: N days cover the N nights that began on those days
    start_day = time.strftime("%Y-%m-%d", time.localtime(start))
    prev_day = time.strftime("%Y-%m-%d", time.localtime(prev_start))
    daily = hub.store.daily(room.id, start)
    prev_daily = hub.store.daily(room.id, prev_start, start)
    nights_all = hub.store.sleep_reports(room.id, 4 * days + 4)
    nights = sorted((n for n in nights_all if n["night"] >= start_day), key=lambda n: n["night"])
    prev_nights = [n for n in nights_all if prev_day <= n["night"] < start_day]
    all_alerts = hub.store.alerts(prev_start, room.id, 5000)
    alerts = [hub.alert_view(a) for a in all_alerts if a["opened_ts"] >= start]
    prev_alerts = [a for a in all_alerts if a["opened_ts"] < start]
    cur, prev = _vitals_period(daily), _vitals_period(prev_daily)
    sl, psl = _sleep_period(nights), _sleep_period(prev_nights)
    sensing = sensing_info(hub, room)
    by_kind: dict[str, int] = {}
    for a in alerts:
        by_kind[a["label"]] = by_kind.get(a["label"], 0) + 1
    acked = [a for a in alerts if a.get("acked_ts")]
    act = hub.activity(room, days * 24)
    return {
        "facility": hub.cfg.facility_name, "room": room.public(), "days": days,
        "from_ts": start, "to_ts": now, "generated_ts": now,
        "vitals": cur, "prev_vitals": prev, "sleep": sl, "prev_sleep": psl,
        "daily": daily, "nights": [{"night": n["night"], **n["data"]} for n in nights],
        "alerts": sorted(alerts, key=lambda a: a["opened_ts"]), "alerts_by_kind": by_kind,
        "prev_alert_count": len(prev_alerts),
        "avg_ack_secs": round(sum(a["acked_ts"] - a["opened_ts"] for a in acked) / len(acked)) if acked else None,
        "zones": act["zones"],
        "notes": hub.store.notes(room.id, start, 500),
        "sensing": sensing,
        "observations": _observations(cur, prev, sl, psl, alerts, prev_alerts, room.thresholds, sensing) + _slow(hub, room, sensing),
    }
