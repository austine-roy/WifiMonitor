"""Alert rules and sleep analysis.

The engine is fed one normalised reading per room per poll. Each rule keeps a
small timer so alerts only open when a condition is *sustained* (no alarms from
single noisy samples) and close only after it has been clear for `clear_secs`.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .config import Config, Room

# kind -> (label, category) used by the dashboard / analytics
ALERT_KINDS = {
    "fall":               ("Fall detected", "fall"),
    "suspected_fall":     ("Suspected fall (sudden movement, then stillness)", "fall"),
    "fall_no_movement":   ("No movement after fall", "fall"),
    "hr_high":            ("Elevated heart rate", "cardiac"),
    "hr_low":             ("Low heart rate", "cardiac"),
    "br_high":            ("Rapid breathing", "respiratory"),
    "br_low":             ("Slow breathing", "respiratory"),
    "apnea":              ("No breathing detected (possible apnea)", "respiratory"),
    "distress":           ("Possible distress", "general"),
    "call_button":        ("Call button pressed", "call"),
    "inactivity":         ("Prolonged inactivity (daytime)", "general"),
    "out_of_room_night":  ("Out of room at night (possible wandering)", "general"),
    "poor_sleep":         ("Poor sleep last night", "sleep"),
    "offline":            ("Sensor offline", "technical"),
    "multiple_people":    ("More than one person in room (vitals paused)", "info"),
    "reposition_due":     ("Repositioning due (pressure-sore prevention)", "care"),
    "getting_up":         ("Getting up at night – may need help", "fall"),
}


@dataclass
class Timer:
    """Tracks how long a condition has been continuously true / false."""
    true_since: float | None = None
    false_since: float | None = None

    def update(self, cond: bool, now: float) -> None:
        if cond:
            self.false_since = None
            if self.true_since is None:
                self.true_since = now
        else:
            self.true_since = None
            if self.false_since is None:
                self.false_since = now

    def true_for(self, now: float) -> float:
        return 0.0 if self.true_since is None else now - self.true_since

    def false_for(self, now: float) -> float:
        return 0.0 if self.false_since is None else now - self.false_since


REPOSITION_MOTION = 25      # a movement burst this large = the resident changed position (turned, sat up, got up)
BED_EXIT_SLEPT_SECS = 600   # asleep at least 10 min before ...
BED_EXIT_MOTION = 30        # ... then a big movement = probably getting out of bed
BED_EXIT_WINDOW_SECS = 180  # the "getting up" alert stays up this long unless they settle or leave


@dataclass
class RoomState:
    latest: dict = field(default_factory=dict)
    last_online_ts: float = 0.0
    sleeping: bool = False
    timers: dict = field(default_factory=dict)
    motion_hist: deque = field(default_factory=lambda: deque(maxlen=240))   # (ts, motion)
    status: str = "unknown"          # asleep | awake | out_of_room | offline | unknown
    last_fall_ts: float | None = None
    last_reposition_ts: float | None = None   # last position change: own movement, leaving the room, or staff turning
    getting_up_until: float = 0.0             # "getting up at night" alert window

    def t(self, name: str) -> Timer:
        if name not in self.timers:
            self.timers[name] = Timer()
        return self.timers[name]


@dataclass
class Finding:
    kind: str
    severity: str        # critical | warning | info
    active: bool
    message: str = ""
    value: float | None = None
    auto_clear: bool = True


class RuleEngine:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state: dict[str, RoomState] = {r.id: RoomState() for r in cfg.rooms}

    def ensure_room(self, room_id: str) -> RoomState:
        return self.state.setdefault(room_id, RoomState())

    # ------------------------------------------------------------------
    def evaluate(self, room: Room, r: dict, now: float | None = None) -> list[Finding]:
        now = now or r.get("ts") or time.time()
        th = room.thresholds
        st = self.ensure_room(room.id)
        st.latest = r
        out: list[Finding] = []
        night = self.cfg.is_night(datetime.fromtimestamp(now).time())

        # ---- sensor offline ------------------------------------------------
        if r.get("online"):
            st.last_online_ts = now
        if st.last_online_ts == 0.0:
            st.last_online_ts = now
        offline_for = now - st.last_online_ts
        out.append(Finding("offline", "warning", offline_for >= th["offline_secs"],
                           f"No data from room sensor for {int(offline_for // 60)} min", offline_for))
        if not r.get("online"):
            st.status = "offline"
            return out

        present = r.get("present")
        motion = r.get("motion")
        min_conf = th["min_confidence"]
        hr = r.get("heart_bpm") if _conf_ok(r.get("heart_conf"), min_conf) else None
        br = r.get("breathing_bpm") if _conf_ok(r.get("breathing_conf"), min_conf) else None
        if (r.get("person_count") or 0) > 1:
            hr = br = None                     # room-level vitals are not attributable

        # ---- sleep state (same rule RuView uses for someone_sleeping) ------
        slept_for = st.t("slept").true_for(now) if st.sleeping else 0.0     # as of the previous reading
        still = motion is not None and motion < 5
        sleepish = bool(present) and still and br is not None and 8 <= br <= 20
        st.t("sleepish").update(sleepish, now)
        quiet_t = st.t("quiet_night")
        quiet_t.update(night and bool(present) and motion is not None and motion < 3 and br is None, now)
        if r.get("sleeping_hint") is not None:
            st.sleeping = bool(r["sleeping_hint"])
        elif st.t("sleepish").true_for(now) >= 300:
            st.sleeping = True
        elif quiet_t.true_for(now) >= 900:
            # no usable breathing (ESP32 without CSI, weak signal): fall back to actigraphy –
            # in the room, at night, almost no movement for 15 min = asleep
            st.sleeping = True
        elif not sleepish and (motion or 0) > 10:
            st.sleeping = False
        if present is False or r.get("fall") or r.get("distress"):
            st.sleeping = False
        st.status = "out_of_room" if present is False else ("asleep" if st.sleeping else "awake")

        # ---- falls ---------------------------------------------------------
        if motion is not None:
            st.motion_hist.append((now, motion))
        if r.get("fall"):
            out.append(Finding("fall", "critical", True, "Fall detected by room sensor", None, auto_clear=False))
        sf = self._suspected_fall(st, now, th) and not st.sleeping and bool(present)
        st.t("suspected_fall").update(sf, now)
        if sf:
            out.append(Finding("suspected_fall", "critical", True,
                               "Sudden movement followed by stillness for 30 s", motion, auto_clear=False))
        # resident not moving for 2 min after any fall signal
        if r.get("fall") or sf:
            st.last_fall_ts = now
        recent_fall = st.last_fall_ts
        nm = recent_fall is not None and now - recent_fall < 900 and still
        st.t("fall_nm").update(nm, now)
        out.append(Finding("fall_no_movement", "critical", st.t("fall_nm").true_for(now) >= 120,
                           "Resident has not moved for 2+ min after a fall", motion, auto_clear=False))

        # ---- distress -------------------------------------------------------
        out.append(Finding("distress", "critical", bool(r.get("distress")), "Possible distress pattern detected"))

        # ---- heart rate ----------------------------------------------------
        out += self._band(st, now, "hr_high", hr, lambda v: v > th["hr_high_crit"], lambda v: v > th["hr_high_warn"],
                          th, "Heart rate {v:.0f} bpm")
        out += self._band(st, now, "hr_low", hr, lambda v: v < th["hr_low_crit"], lambda v: v < th["hr_low_warn"],
                          th, "Heart rate {v:.0f} bpm")
        # ---- breathing -----------------------------------------------------
        out += self._band(st, now, "br_high", br, lambda v: v > th["br_high_crit"], lambda v: v > th["br_high_warn"],
                          th, "Breathing {v:.0f} breaths/min")
        out += self._band(st, now, "br_low", br,
                          lambda v: th["apnea_bpm"] <= v < th["br_low_crit"],
                          lambda v: th["apnea_bpm"] <= v < th["br_low_warn"], th, "Breathing {v:.0f} breaths/min")
        ap = bool(present) and still and br is not None and br < th["apnea_bpm"]
        st.t("apnea").update(ap, now)
        out.append(Finding("apnea", "critical", st.t("apnea").true_for(now) >= th["apnea_sustain_secs"],
                           "Breathing not detected while resident is still", br))

        # ---- behaviour -----------------------------------------------------
        # ---- getting up at night (falls prevention), per resident: thresholds.bed_exit_alert = 1 -----------------
        st.t("slept").update(st.sleeping, now)
        if th.get("bed_exit_alert"):
            if night and slept_for >= BED_EXIT_SLEPT_SECS and not st.sleeping and (motion or 0) >= BED_EXIT_MOTION:
                st.getting_up_until = now + BED_EXIT_WINDOW_SECS      # woke and is moving a lot: likely getting up
            if present is False or st.sleeping:
                st.getting_up_until = 0.0                             # left the room (own alert) or settled back
            out.append(Finding("getting_up", "warning", now < st.getting_up_until,
                               "Getting up after sleeping – may need help (high falls risk)"))
        # ---- repositioning (pressure-sore prevention), per resident: thresholds.reposition_minutes, 0 = off ----
        rep_min = th.get("reposition_minutes") or 0
        if rep_min > 0:
            if st.last_reposition_ts is None or present is False or (motion is not None and motion >= REPOSITION_MOTION):
                st.last_reposition_ts = now           # got up / left the room / turned by themselves
            still_for = now - st.last_reposition_ts
            out.append(Finding("reposition_due", "warning", bool(present) and still_for >= rep_min * 60,
                               f"Not repositioned for {int(still_for // 3600)} h {int(still_for % 3600 // 60)} min "
                               f"(turn every {rep_min / 60:g} h)", round(still_for / 60)))
        inact = (not night) and bool(present) and motion is not None and motion < 3 and not st.sleeping
        st.t("inact").update(inact, now)
        out.append(Finding("inactivity", "warning",
                           st.t("inact").true_for(now) >= th["inactivity_day_minutes"] * 60,
                           f"No movement for {int(st.t('inact').true_for(now) // 60)} min during the day"))
        away = night and present is False
        st.t("away").update(away, now)
        out.append(Finding("out_of_room_night", "warning",
                           st.t("away").true_for(now) >= th["out_of_room_night_minutes"] * 60,
                           f"Resident out of room for {int(st.t('away').true_for(now) // 60)} min at night"))
        out.append(Finding("multiple_people", "info", (r.get("person_count") or 0) > 1 and night,
                           f"{r.get('person_count')} people detected at night"))
        return out

    # ------------------------------------------------------------------
    def _band(self, st, now, kind, v, crit, warn, th, fmt) -> list[Finding]:
        """Two-level threshold with sustain timers (critical faster than warning)."""
        tc, tw = st.t(kind + "_c"), st.t(kind + "_w")
        if v is None:
            # no measurement this sample: emit nothing, so an open alert neither
            # clears nor escalates on a dropped sample
            return []
        tc.update(crit(v), now)
        tw.update(warn(v), now)
        if tc.true_for(now) >= th["crit_sustain_secs"]:
            return [Finding(kind, "critical", True, fmt.format(v=v), v)]
        if tw.true_for(now) >= th["warn_sustain_secs"]:
            return [Finding(kind, "warning", True, fmt.format(v=v), v)]
        return [Finding(kind, "warning", False, fmt.format(v=v), v)]

    @staticmethod
    def _suspected_fall(st: RoomState, now: float, th: dict) -> bool:
        """Spike (>=60 % motion) within the last 2 min, then <=3 % motion for the last 30 s."""
        h = [(t, m) for t, m in st.motion_hist if now - t <= 120]
        if len(h) < 4:
            return False
        recent = [m for t, m in h if now - t <= 30]
        earlier = [(t, m) for t, m in h if now - t > 30]
        if not recent or not earlier or now - h[0][0] < 40:
            return False
        if max(recent) > 3:
            return False
        spike_ts = [t for t, m in earlier if m >= 60]
        if not spike_ts:
            return False
        # the stillness must begin within 10 s of the spike
        after = [m for t, m in h if t > spike_ts[-1]]
        return bool(after) and all(m <= 3 for m in after[1:]) and (after[0] <= 10)


def _conf_ok(conf, min_conf) -> bool:
    return conf is None or conf >= min_conf


# ---------------------------------------------------------------------------
# Sleep analysis
# ---------------------------------------------------------------------------
def night_window(cfg: Config, for_date: datetime) -> tuple[datetime, datetime, str]:
    """Return (start, end, label) of the night that ended on the morning of `for_date`."""
    end = for_date.replace(hour=cfg.night_end.hour, minute=cfg.night_end.minute, second=0, microsecond=0)
    start = (for_date - timedelta(days=1)).replace(hour=cfg.night_start.hour, minute=cfg.night_start.minute,
                                                    second=0, microsecond=0)
    if cfg.night_start <= cfg.night_end:      # e.g. 00:00-06:00 same-day night
        start = for_date.replace(hour=cfg.night_start.hour, minute=cfg.night_start.minute, second=0, microsecond=0)
    return start, end, start.strftime("%Y-%m-%d")


def analyze_sleep(samples: list[dict], th: dict, interval: float) -> dict:
    """Summarise one night of readings for one room."""
    n = len(samples)
    if n == 0:
        return {"samples": 0, "status": "no_data"}
    online = [s for s in samples if s.get("online")]
    present = [s for s in online if s.get("present")]
    asleep = [s for s in present if s.get("sleeping")]
    unknown = [s for s in online if s.get("present") is None]
    gap = interval * 3

    def segments(pred):
        segs, cur = [], None
        for s in samples:
            if pred(s):
                if cur and s["ts"] - cur[1] <= gap:
                    cur[1] = s["ts"]
                else:
                    cur = [s["ts"], s["ts"]]
                    segs.append(cur)
        return segs

    wake = [w for w in segments(lambda s: s.get("present") and s.get("online") and not s.get("sleeping"))
            if w[1] - w[0] >= 120]
    away = [a for a in segments(lambda s: s.get("online") and s.get("present") is False) if a[1] - a[0] >= 120]
    apnea = segments(lambda s: s.get("sleeping") is not None and s.get("present")
                     and s.get("breathing_bpm") is not None and s["breathing_bpm"] < th["apnea_bpm"])
    in_bed_h = len(present) * interval / 3600
    asleep_h = len(asleep) * interval / 3600
    eff = asleep_h / in_bed_h if in_bed_h else 0.0
    apnea_ph = len(apnea) / asleep_h if asleep_h else 0.0

    def avg(key, rows):
        v = [r[key] for r in rows if r.get(key) is not None]
        return round(sum(v) / len(v), 1) if v else None

    def mn(key, rows):
        v = [r[key] for r in rows if r.get(key) is not None]
        return round(min(v), 1) if v else None

    reasons = []
    if asleep_h < th["poor_sleep_min_hours"]:
        reasons.append(f"only {asleep_h:.1f} h asleep")
    if in_bed_h and eff < th["poor_sleep_min_efficiency"]:
        reasons.append(f"sleep efficiency {eff:.0%}")
    if len(wake) > th["poor_sleep_max_wake_episodes"]:
        reasons.append(f"{len(wake)} awakenings")
    if apnea_ph > th["poor_sleep_max_apnea_per_hour"]:
        reasons.append(f"{apnea_ph:.0f} breathing pauses/hour")

    # timing + continuity: when sleep began/ended, how long it took to fall asleep, the longest unbroken stretch
    sleep_segs = segments(lambda s: s.get("present") and s.get("online") and s.get("sleeping"))
    onset = sleep_segs[0][0] if sleep_segs else None
    final_wake = sleep_segs[-1][1] if sleep_segs else None
    first_in = next((s["ts"] for s in samples if s.get("online") and s.get("present")), None)
    latency_min = round((onset - first_in) / 60) if onset is not None and first_in is not None else None
    longest_min = round(max((b - a for a, b in sleep_segs), default=0) / 60 + interval / 60) if sleep_segs else 0
    # restlessness index: separate movement bursts (motion >= 25 %) while asleep, per hour asleep
    bursts = segments(lambda s: s.get("sleeping") and s.get("present") and (s.get("motion") or 0) >= 25)
    moves_ph = len(bursts) / asleep_h if asleep_h else 0.0

    score = 100.0
    score -= max(0.0, (7 - asleep_h)) * 8
    score -= max(0.0, 0.85 - eff) * 100
    score -= len(wake) * 3 + len(away) * 4 + min(apnea_ph, 30) * 1.0
    coverage = len(online) / n
    # how sleep was measured: breathing rhythm (CSI / RuView) or only stillness (ESP32 signal-strength mode)
    breath = sum(1 for s in asleep if s.get("breathing_bpm") is not None)
    method = "breathing" if not asleep or breath >= len(asleep) / 2 else "movement"
    presence_known = not online or len(unknown) <= len(online) / 2
    status = "ok" if coverage >= 0.5 and presence_known else ("no_presence_data" if coverage >= 0.5 else "insufficient_data")
    if method == "movement":          # no breathing data: can't count pauses, don't call it poor because of them
        apnea, apnea_ph = [], 0.0
        reasons = [x for x in reasons if "breathing pauses" not in x]
    return {
        "samples": n, "coverage": round(coverage, 2),
        "in_bed_hours": round(in_bed_h, 2), "asleep_hours": round(asleep_h, 2),
        "efficiency": round(eff, 2), "wake_episodes": len(wake), "out_of_room_episodes": len(away),
        "apnea_events": len(apnea) if method == "breathing" else None,
        "apnea_per_hour": round(apnea_ph, 1) if method == "breathing" else None,
        "sleep_method": method,
        "sleep_hr_avg": avg("heart_bpm", asleep), "sleep_hr_min": mn("heart_bpm", asleep),
        "sleep_br_avg": avg("breathing_bpm", asleep), "sleep_br_min": mn("breathing_bpm", asleep),
        "restlessness": avg("motion", asleep),
        "movements_per_hour": round(moves_ph, 1),
        "sleep_onset_ts": onset, "final_wake_ts": final_wake,
        "latency_min": latency_min, "longest_sleep_min": longest_min,
        "score": int(max(0, min(100, round(score)))),
        "poor": bool(reasons) and status == "ok",
        "reasons": reasons,
        "status": status,
    }
