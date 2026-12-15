"""SQLite persistence: vitals history, alerts, sleep reports, audit log."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    room_id TEXT NOT NULL, ts REAL NOT NULL,
    present INTEGER, person_count INTEGER, heart_bpm REAL, breathing_bpm REAL,
    motion REAL, sleeping INTEGER, online INTEGER
);
CREATE INDEX IF NOT EXISTS ix_readings_room_ts ON readings(room_id, ts);
CREATE INDEX IF NOT EXISTS ix_readings_ts ON readings(ts);

-- hourly roll-up, kept current on every reading: analytics read 1 row per room-hour instead of ~240 raw rows,
-- and it can be kept much longer than raw readings (server.rollup_days, default 400)
CREATE TABLE IF NOT EXISTS readings_hourly (
    room_id TEXT NOT NULL, hour REAL NOT NULL, n INTEGER NOT NULL,
    hr_sum REAL, hr_n INTEGER, hr_min REAL, hr_max REAL,
    br_sum REAL, br_n INTEGER, br_min REAL, br_max REAL,
    mo_sum REAL, mo_n INTEGER, present_n INTEGER, online_n INTEGER,
    PRIMARY KEY (room_id, hour)
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL, resident TEXT, kind TEXT NOT NULL, severity TEXT NOT NULL,
    message TEXT, value REAL,
    status TEXT NOT NULL DEFAULT 'open',          -- open | acknowledged | resolved
    opened_ts REAL NOT NULL, acked_ts REAL, acked_by TEXT,
    resolved_ts REAL, resolved_by TEXT, note TEXT,
    escalation_level INTEGER NOT NULL DEFAULT -1, condition_cleared INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_alerts_status ON alerts(status);
CREATE INDEX IF NOT EXISTS ix_alerts_room ON alerts(room_id, opened_ts);

CREATE TABLE IF NOT EXISTS sleep_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL, night TEXT NOT NULL, created_ts REAL NOT NULL,
    data TEXT NOT NULL,
    UNIQUE(room_id, night)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id INTEGER, ts REAL, level INTEGER, channel TEXT, recipient TEXT, ok INTEGER, detail TEXT
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE, name TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'nurse',
    floor TEXT, phone TEXT, pin_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    created_ts REAL, last_login_ts REAL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_ts REAL, expires_ts REAL, last_seen_ts REAL
);

CREATE TABLE IF NOT EXISTS positions (
    room_id TEXT NOT NULL, ts REAL NOT NULL, x REAL, y REAL, posture TEXT, zone TEXT, source TEXT
);
CREATE INDEX IF NOT EXISTS ix_positions_room_ts ON positions(room_id, ts);

CREATE TABLE IF NOT EXISTS care_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, ts REAL NOT NULL, author TEXT, text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_notes_room ON care_notes(room_id, ts);

CREATE TABLE IF NOT EXISTS family_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, name TEXT NOT NULL, relationship TEXT,
    invite_hash TEXT, invite_expires REAL, session_hash TEXT UNIQUE, created_ts REAL, created_by TEXT,
    claimed_ts REAL, last_seen_ts REAL, revoked_ts REAL, revoked_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_family_room ON family_members(room_id);
CREATE TABLE IF NOT EXISTS family_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, ts REAL NOT NULL, sender TEXT NOT NULL,
    author TEXT, member_id INTEGER, text TEXT NOT NULL, staff_read_ts REAL
);
CREATE INDEX IF NOT EXISTS ix_family_msg_room ON family_messages(room_id, ts);

CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, alert_id INTEGER, kind TEXT NOT NULL,
    when_ts REAL NOT NULL, created_ts REAL, created_by TEXT, status TEXT NOT NULL DEFAULT 'draft',
    submitted_by TEXT, submitted_ts REAL, reviewed_by TEXT, reviewed_ts REAL, data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_incidents_room ON incidents(room_id, when_ts);

CREATE TABLE IF NOT EXISTS residencies (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, resident TEXT, start_ts REAL NOT NULL, end_ts REAL,
    reason TEXT, ended_by TEXT, archive TEXT
);
CREATE INDEX IF NOT EXISTS ix_residencies_room ON residencies(room_id, end_ts);

CREATE TABLE IF NOT EXISTS room_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, ts REAL NOT NULL, by_name TEXT,
    outcome TEXT NOT NULL, note TEXT
);
CREATE INDEX IF NOT EXISTS ix_checks_room ON room_checks(room_id, ts);

CREATE TABLE IF NOT EXISTS duty (
    id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL, floor TEXT, start_ts REAL NOT NULL, end_ts REAL,
    ended_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_duty_open ON duty(end_ts);

CREATE TABLE IF NOT EXISTS push_subs (
    endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL, username TEXT, device TEXT,
    created_ts REAL, last_ok_ts REAL
);

CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, actor TEXT, action TEXT, detail TEXT
);
"""


ROLLUP_UPSERT = """
INSERT INTO readings_hourly(room_id,hour,n,hr_sum,hr_n,hr_min,hr_max,br_sum,br_n,br_min,br_max,mo_sum,mo_n,present_n,online_n)
VALUES (?,?,1,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(room_id,hour) DO UPDATE SET n=n+1,
  hr_sum=COALESCE(hr_sum,0)+COALESCE(excluded.hr_sum,0), hr_n=hr_n+excluded.hr_n,
  hr_min=MIN(COALESCE(hr_min,excluded.hr_min),COALESCE(excluded.hr_min,hr_min)),
  hr_max=MAX(COALESCE(hr_max,excluded.hr_max),COALESCE(excluded.hr_max,hr_max)),
  br_sum=COALESCE(br_sum,0)+COALESCE(excluded.br_sum,0), br_n=br_n+excluded.br_n,
  br_min=MIN(COALESCE(br_min,excluded.br_min),COALESCE(excluded.br_min,br_min)),
  br_max=MAX(COALESCE(br_max,excluded.br_max),COALESCE(excluded.br_max,br_max)),
  mo_sum=COALESCE(mo_sum,0)+COALESCE(excluded.mo_sum,0), mo_n=mo_n+excluded.mo_n,
  present_n=present_n+excluded.present_n, online_n=online_n+excluded.online_n"""

ROLLUP_BACKFILL = """
INSERT OR REPLACE INTO readings_hourly
SELECT room_id, CAST(ts/3600 AS INTEGER)*3600, COUNT(*),
       SUM(heart_bpm), COUNT(heart_bpm), MIN(heart_bpm), MAX(heart_bpm),
       SUM(breathing_bpm), COUNT(breathing_bpm), MIN(breathing_bpm), MAX(breathing_bpm),
       SUM(motion), COUNT(motion), SUM(CASE WHEN present=1 THEN 1 ELSE 0 END), SUM(CASE WHEN online=1 THEN 1 ELSE 0 END)
FROM readings GROUP BY room_id, CAST(ts/3600 AS INTEGER)*3600"""

# raw-reading aggregate with the same columns as the roll-up (used for the partial hour at the start of a period)
RAW_AGG = """
SELECT room_id, COUNT(*) n, SUM(heart_bpm) hr_sum, COUNT(heart_bpm) hr_n, MIN(heart_bpm) hr_min, MAX(heart_bpm) hr_max,
       SUM(breathing_bpm) br_sum, COUNT(breathing_bpm) br_n, MIN(breathing_bpm) br_min, MAX(breathing_bpm) br_max,
       SUM(motion) mo_sum, COUNT(motion) mo_n, SUM(CASE WHEN present=1 THEN 1 ELSE 0 END) present_n,
       SUM(CASE WHEN online=1 THEN 1 ELSE 0 END) online_n FROM readings"""
ROLL_AGG = """
SELECT room_id, SUM(n) n, SUM(hr_sum) hr_sum, SUM(hr_n) hr_n, MIN(hr_min) hr_min, MAX(hr_max) hr_max,
       SUM(br_sum) br_sum, SUM(br_n) br_n, MIN(br_min) br_min, MAX(br_max) br_max, SUM(mo_sum) mo_sum, SUM(mo_n) mo_n,
       SUM(present_n) present_n, SUM(online_n) online_n FROM readings_hourly"""


def _merge(a: dict | None, b: dict) -> dict:
    if not a:
        return dict(b)
    out = dict(a)
    for k in ("n", "hr_sum", "hr_n", "br_sum", "br_n", "mo_sum", "mo_n", "present_n", "online_n"):
        out[k] = (a.get(k) or 0) + (b.get(k) or 0)
    for k, f in (("hr_min", min), ("br_min", min), ("hr_max", max), ("br_max", max)):
        vals = [v for v in (a.get(k), b.get(k)) if v is not None]
        out[k] = f(vals) if vals else None
    return out


def _summary_row(room_id: str, a: dict) -> dict:
    n = a.get("n") or 0
    div = lambda s, c: (s / c) if c else None
    return {"room_id": room_id, "hr_avg": div(a.get("hr_sum") or 0, a.get("hr_n")), "hr_min": a.get("hr_min"),
            "hr_max": a.get("hr_max"), "br_avg": div(a.get("br_sum") or 0, a.get("br_n")), "br_min": a.get("br_min"),
            "br_max": a.get("br_max"), "motion_avg": div(a.get("mo_sum") or 0, a.get("mo_n")),
            "presence_ratio": div(a.get("present_n") or 0, n), "uptime_ratio": div(a.get("online_n") or 0, n),
            "samples": n}


class Store:
    rollup_days = 400

    def __init__(self, path: str):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            self._migrate()
        self._load_residencies()

    def _migrate(self) -> None:
        """Add columns introduced after v1.0 to existing databases (idempotent)."""
        if not self._db.execute("SELECT 1 FROM readings_hourly LIMIT 1").fetchone() and \
                self._db.execute("SELECT 1 FROM readings LIMIT 1").fetchone():
            # v1.6: build the hourly roll-up once from the readings already stored
            self._db.execute(ROLLUP_BACKFILL)
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(alerts)").fetchall()}
        if "last_notify_ts" not in cols:
            self._db.execute("ALTER TABLE alerts ADD COLUMN last_notify_ts REAL")
        if "reminders" not in cols:
            self._db.execute("ALTER TABLE alerts ADD COLUMN reminders INTEGER NOT NULL DEFAULT 0")
        ucols = {r[1] for r in self._db.execute("PRAGMA table_info(users)").fetchall()}
        if "pin_weak" not in ucols:           # v1.6: admin signed in with a password shorter than the admin rule
            self._db.execute("ALTER TABLE users ADD COLUMN pin_weak INTEGER NOT NULL DEFAULT 0")

    # -- helpers ---------------------------------------------------------------
    def _q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _x(self, sql: str, args: tuple = ()) -> int:
        with self._lock:
            cur = self._db.execute(sql, args)
            return cur.lastrowid

    # -- readings --------------------------------------------------------------
    def add_reading(self, r: dict) -> None:
        hr, br, mo = r.get("heart_bpm"), r.get("breathing_bpm"), r.get("motion")
        with self._lock:
            self._db.execute("INSERT INTO readings VALUES (?,?,?,?,?,?,?,?,?)", (
                r["room_id"], r["ts"], _b(r.get("present")), r.get("person_count"), hr, br, mo,
                _b(r.get("sleeping")), _b(r.get("online"))))
            self._db.execute(ROLLUP_UPSERT, (r["room_id"], int(r["ts"] // 3600) * 3600,
                                             hr, 1 if hr is not None else 0, hr, hr, br, 1 if br is not None else 0, br, br,
                                             mo, 1 if mo is not None else 0, 1 if r.get("present") else 0,
                                             1 if r.get("online") else 0))

    # -- residents come and go: every per-room view starts at the current resident's move-in ----------------------
    def _load_residencies(self) -> None:
        self.room_since = {r["room_id"]: r["s"] for r in self._q(
            "SELECT room_id, MAX(start_ts) s FROM residencies WHERE end_ts IS NULL GROUP BY room_id")}

    def _since(self, room_id: str, since_ts: float) -> float:
        return max(since_ts or 0, self.room_since.get(room_id, 0))

    def _current(self, rows: list[dict], key: str) -> list[dict]:
        """For all-rooms queries: drop rows that belong to a room's previous resident."""
        rs = self.room_since
        return [r for r in rows if (r.get(key) or 0) >= rs.get(r["room_id"], 0)] if rs else rows

    def residency_start(self, room_id: str, resident: str) -> int:
        now = time.time()
        self._x("UPDATE residencies SET end_ts=? WHERE room_id=? AND end_ts IS NULL", (now, room_id))
        rid = self._x("INSERT INTO residencies(room_id,resident,start_ts) VALUES (?,?,?)", (room_id, resident, now))
        self._load_residencies()
        return rid

    def residency_end(self, room_id: str, reason: str, by: str, archive: str = "") -> dict:
        """End the current resident's stay (a legacy room without a record gets one from the beginning)."""
        now = time.time()
        cur = self._q("SELECT * FROM residencies WHERE room_id=? AND end_ts IS NULL", (room_id,))
        if not cur:
            self._x("INSERT INTO residencies(room_id,resident,start_ts) VALUES (?,?,0)", (room_id, ""))
            cur = self._q("SELECT * FROM residencies WHERE room_id=? AND end_ts IS NULL", (room_id,))
        self._x("UPDATE residencies SET end_ts=?, reason=?, ended_by=?, archive=? WHERE id=?",
                (now, reason, by, archive, cur[0]["id"]))
        return dict(cur[0], end_ts=now)

    def residencies(self, room_id: str) -> list[dict]:
        return self._q("SELECT * FROM residencies WHERE room_id=? ORDER BY start_ts DESC", (room_id,))

    def history(self, room_id: str, since_ts: float, until_ts: float | None = None) -> list[dict]:
        until_ts = until_ts or time.time()
        return self._q("SELECT * FROM readings WHERE room_id=? AND ts>=? AND ts<=? ORDER BY ts",
                       (room_id, self._since(room_id, since_ts), until_ts))

    def add_position(self, room_id, ts, x, y, posture, zone, source) -> None:
        self._x("INSERT INTO positions VALUES (?,?,?,?,?,?,?)", (room_id, ts, x, y, posture, zone, source))

    def positions(self, room_id: str, since_ts: float) -> list[dict]:
        return self._q("SELECT * FROM positions WHERE room_id=? AND ts>=? ORDER BY ts", (room_id, self._since(room_id, since_ts)))

    def purge(self, older_than_ts: float) -> None:
        self._x("DELETE FROM readings WHERE ts<?", (older_than_ts,))
        self._x("DELETE FROM readings_hourly WHERE hour<?", (time.time() - self.rollup_days * 86400,))
        self._x("DELETE FROM positions WHERE ts<?", (older_than_ts,))
        self._x("DELETE FROM notifications WHERE ts<?", (older_than_ts,))

    # -- alerts ----------------------------------------------------------------
    def open_alert(self, room_id, resident, kind, severity, message, value) -> int:
        return self._x(
            "INSERT INTO alerts(room_id,resident,kind,severity,message,value,opened_ts) VALUES (?,?,?,?,?,?,?)",
            (room_id, resident, kind, severity, message, value, time.time()))

    def get_alert(self, alert_id: int) -> dict | None:
        rows = self._q("SELECT * FROM alerts WHERE id=?", (alert_id,))
        return rows[0] if rows else None

    def active_alerts(self) -> list[dict]:
        return self._q("SELECT * FROM alerts WHERE status!='resolved' ORDER BY "
                       "CASE severity WHEN 'critical' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, opened_ts DESC")

    def find_active(self, room_id: str, kind: str) -> dict | None:
        rows = self._q("SELECT * FROM alerts WHERE room_id=? AND kind=? AND status!='resolved' "
                       "ORDER BY id DESC LIMIT 1", (room_id, kind))
        return rows[0] if rows else None

    def alerts(self, since_ts: float, room_id: str | None = None, limit: int = 500) -> list[dict]:
        if room_id:
            return self._q("SELECT * FROM alerts WHERE opened_ts>=? AND room_id=? ORDER BY opened_ts DESC LIMIT ?",
                           (self._since(room_id, since_ts), room_id, limit))
        return self._current(self._q("SELECT * FROM alerts WHERE opened_ts>=? ORDER BY opened_ts DESC LIMIT ?",
                                     (since_ts, limit)), "opened_ts")

    def ack_alert(self, alert_id: int, by: str) -> None:
        self._x("UPDATE alerts SET status='acknowledged', acked_ts=?, acked_by=? WHERE id=? AND status='open'",
                (time.time(), by, alert_id))

    def resolve_alert(self, alert_id: int, by: str, note: str = "") -> None:
        now = time.time()
        self._x("UPDATE alerts SET status='resolved', resolved_ts=?, resolved_by=?, note=?, "
                "acked_ts=COALESCE(acked_ts, ?), acked_by=COALESCE(acked_by, ?) WHERE id=? AND status!='resolved'",
                (now, by, note, now, by, alert_id))

    def mark_cleared(self, alert_id: int, cleared: bool) -> None:
        self._x("UPDATE alerts SET condition_cleared=? WHERE id=?", (1 if cleared else 0, alert_id))

    def upgrade_alert(self, alert_id: int, severity: str, message: str, value) -> None:
        """Raise severity (e.g. warning -> critical) and restart that severity's escalation ladder."""
        self._x("UPDATE alerts SET severity=?, message=?, value=?, status='open', escalation_level=-1, "
                "acked_ts=NULL, acked_by=NULL WHERE id=?", (severity, message, value, alert_id))

    def set_escalation(self, alert_id: int, level: int, ts: float | None = None) -> None:
        self._x("UPDATE alerts SET escalation_level=?, last_notify_ts=? WHERE id=?", (level, ts or time.time(), alert_id))

    def mark_reminder(self, alert_id: int, ts: float) -> None:
        self._x("UPDATE alerts SET last_notify_ts=?, reminders=reminders+1 WHERE id=?", (ts, alert_id))

    # -- notifications / audit -------------------------------------------------
    def log_notification(self, alert_id, level, channel, recipient, ok, detail) -> None:
        self._x("INSERT INTO notifications(alert_id,ts,level,channel,recipient,ok,detail) VALUES (?,?,?,?,?,?,?)",
                (alert_id, time.time(), level, channel, recipient, 1 if ok else 0, str(detail)[:500]))

    def notifications(self, alert_id: int) -> list[dict]:
        return self._q("SELECT * FROM notifications WHERE alert_id=? ORDER BY ts", (alert_id,))

    def audit(self, actor: str, action: str, detail: dict | str) -> None:
        if not isinstance(detail, str):
            detail = json.dumps(detail)
        self._x("INSERT INTO audit(ts,actor,action,detail) VALUES (?,?,?,?)", (time.time(), actor, action, detail))

    def audit_log(self, limit: int = 200) -> list[dict]:
        return self._q("SELECT * FROM audit ORDER BY ts DESC LIMIT ?", (limit,))

    # -- users / sessions ------------------------------------------------------
    def user_count(self) -> int:
        return self._q("SELECT COUNT(*) AS n FROM users WHERE active=1")[0]["n"]

    def get_user(self, username: str) -> dict | None:
        r = self._q("SELECT * FROM users WHERE username=?", (username.strip().lower(),))
        return r[0] if r else None

    def users(self) -> list[dict]:
        return self._q("SELECT id,username,name,role,floor,phone,active,created_ts,last_login_ts "
                       "FROM users ORDER BY active DESC, role DESC, name")

    def save_user(self, username: str, name: str, role: str, floor: str | None, phone: str | None,
                  active: bool, pin_hash: str | None) -> None:
        username = username.strip().lower()
        if self.get_user(username):
            self._x("UPDATE users SET name=?, role=?, floor=?, phone=?, active=? WHERE username=?",
                    (name, role, floor, phone, 1 if active else 0, username))
            if pin_hash:
                self._x("UPDATE users SET pin_hash=?, pin_weak=0 WHERE username=?", (pin_hash, username))
            if not active or pin_hash:
                self._x("DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE username=?)", (username,))
        else:
            if not pin_hash:
                raise ValueError("a PIN is required for a new staff member")
            self._x("INSERT INTO users(username,name,role,floor,phone,pin_hash,active,created_ts) VALUES (?,?,?,?,?,?,?,?)",
                    (username, name, role, floor, phone, pin_hash, 1 if active else 0, time.time()))

    def set_pin_weak(self, user_id: int, weak: bool) -> None:
        self._x("UPDATE users SET pin_weak=? WHERE id=?", (1 if weak else 0, user_id))

    def delete_user(self, username: str) -> None:
        self._x("DELETE FROM sessions WHERE user_id=(SELECT id FROM users WHERE username=?)", (username,))
        self._x("DELETE FROM users WHERE username=?", (username,))

    def touch_user(self, user_id: int) -> None:
        self._x("UPDATE users SET last_login_ts=? WHERE id=?", (time.time(), user_id))

    def create_session(self, token: str, user_id: int, expires_ts: float) -> None:
        now = time.time()
        self._x("DELETE FROM sessions WHERE expires_ts<?", (now,))
        self._x("INSERT INTO sessions VALUES (?,?,?,?,?)", (token, user_id, now, expires_ts, now))

    def get_session(self, token: str) -> dict | None:
        r = self._q("SELECT s.token, s.user_id, s.expires_ts, u.username, u.name, u.role, u.pin_weak FROM sessions s "
                    "JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires_ts>? AND u.active=1",
                    (token, time.time()))
        return r[0] if r else None

    def delete_session(self, token: str) -> None:
        self._x("DELETE FROM sessions WHERE token=?", (token,))

    # -- shift / care notes ------------------------------------------------------
    def add_note(self, room_id: str, author: str, text: str) -> int:
        return self._x("INSERT INTO care_notes(room_id,ts,author,text) VALUES (?,?,?,?)",
                       (room_id, time.time(), author, text))

    def notes(self, room_id: str | None, since_ts: float, limit: int = 200) -> list[dict]:
        if room_id:
            return self._q("SELECT * FROM care_notes WHERE room_id=? AND ts>=? ORDER BY ts DESC LIMIT ?",
                           (room_id, self._since(room_id, since_ts), limit))
        return self._current(self._q("SELECT * FROM care_notes WHERE ts>=? ORDER BY ts DESC LIMIT ?", (since_ts, limit)), "ts")

    # -- room checks (rounds) ----------------------------------------------------
    def add_check(self, room_id: str, by: str, outcome: str, note: str = "") -> int:
        return self._x("INSERT INTO room_checks(room_id,ts,by_name,outcome,note) VALUES (?,?,?,?,?)",
                       (room_id, time.time(), by[:60], outcome, note[:500]))

    def last_checks(self) -> dict:
        rows = self._q("SELECT c.room_id, c.ts, c.by_name, c.outcome, c.note FROM room_checks c JOIN "
                       "(SELECT room_id, MAX(ts) m FROM room_checks GROUP BY room_id) x ON x.room_id=c.room_id AND x.m=c.ts")
        return {r["room_id"]: r for r in self._current(rows, "ts")}

    def checks(self, room_id: str | None, since_ts: float) -> list[dict]:
        if room_id:
            return self._q("SELECT * FROM room_checks WHERE room_id=? AND ts>=? ORDER BY ts DESC",
                           (room_id, self._since(room_id, since_ts)))
        return self._current(self._q("SELECT * FROM room_checks WHERE ts>=? ORDER BY ts DESC", (since_ts,)), "ts")

    # -- on duty -----------------------------------------------------------------
    MAX_SHIFT_SECS = 14 * 3600

    def duty_start(self, username: str, floor: str | None) -> None:
        now = time.time()
        self._x("UPDATE duty SET end_ts=?, ended_by='new shift' WHERE username=? AND end_ts IS NULL", (now, username))
        self._x("INSERT INTO duty(username,floor,start_ts) VALUES (?,?,?)", (username, floor or None, now))

    def duty_end(self, username: str, by: str = "self") -> bool:
        if not self._q("SELECT id FROM duty WHERE username=? AND end_ts IS NULL", (username,)):
            return False
        self._x("UPDATE duty SET end_ts=?, ended_by=? WHERE username=? AND end_ts IS NULL", (time.time(), by, username))
        return True

    def on_duty(self) -> list[dict]:
        """Open shifts (forgotten ones end themselves after 14 h), with the staff member's name/role/phone."""
        now = time.time()
        self._x("UPDATE duty SET end_ts=start_ts+?, ended_by='auto (14 h)' WHERE end_ts IS NULL AND start_ts<?",
                (self.MAX_SHIFT_SECS, now - self.MAX_SHIFT_SECS))
        return self._q("SELECT d.username, d.floor, d.start_ts, u.name, u.role, u.phone FROM duty d "
                       "JOIN users u ON u.username=d.username AND u.active=1 WHERE d.end_ts IS NULL ORDER BY d.start_ts")

    def duty_history(self, since_ts: float) -> list[dict]:
        return self._q("SELECT d.username, d.floor, d.start_ts, d.end_ts, d.ended_by, u.name, u.role FROM duty d "
                       "LEFT JOIN users u ON u.username=d.username WHERE COALESCE(d.end_ts, ?)>=? ORDER BY d.start_ts",
                       (time.time(), since_ts))

    # -- web push ----------------------------------------------------------------
    def push_subscribe(self, endpoint: str, p256dh: str, auth: str, username: str, device: str) -> None:
        self._x("INSERT OR REPLACE INTO push_subs(endpoint,p256dh,auth,username,device,created_ts,last_ok_ts) "
                "VALUES (?,?,?,?,?,?,NULL)", (endpoint, p256dh, auth, username, device[:120], time.time()))

    def push_remove(self, endpoint: str) -> None:
        self._x("DELETE FROM push_subs WHERE endpoint=?", (endpoint,))

    def push_ok(self, endpoint: str) -> None:
        self._x("UPDATE push_subs SET last_ok_ts=? WHERE endpoint=?", (time.time(), endpoint))

    def push_subscriptions(self, username: str | None = None) -> list[dict]:
        if username:
            return self._q("SELECT * FROM push_subs WHERE username=? ORDER BY created_ts", (username,))
        return self._q("SELECT * FROM push_subs ORDER BY created_ts")

    # -- sleep -----------------------------------------------------------------
    def save_sleep_report(self, room_id: str, night: str, data: dict) -> None:
        self._x("INSERT OR REPLACE INTO sleep_reports(room_id,night,created_ts,data) VALUES (?,?,?,?)",
                (room_id, night, time.time(), json.dumps(data)))

    def sleep_reports(self, room_id: str | None = None, limit: int = 30) -> list[dict]:
        if room_id:
            rows = self._q("SELECT * FROM sleep_reports WHERE room_id=? AND created_ts>=? ORDER BY night DESC LIMIT ?",
                           (room_id, self.room_since.get(room_id, 0), limit))
        else:
            rows = self._current(self._q("SELECT * FROM sleep_reports ORDER BY night DESC, room_id LIMIT ?", (limit,)),
                                 "created_ts")
        for r in rows:
            r["data"] = json.loads(r["data"])
        return rows

    # -- analytics -------------------------------------------------------------
    def vitals_summary(self, since_ts: float) -> list[dict]:
        """Per room since `since_ts` (or the resident's move-in, if later): exact first partial hour from raw
        readings, whole hours from the hourly roll-up – fast for a week of 300 rooms."""
        def window(start: float, room: str | None = None) -> dict:
            h0 = (int(start // 3600) + (0 if start % 3600 == 0 else 1)) * 3600
            where_room = " AND room_id=?" if room else ""
            args_room = (room,) if room else ()
            acc: dict = {}
            for r in self._q(RAW_AGG + f" WHERE ts>=? AND ts<?{where_room} GROUP BY room_id", (start, h0) + args_room):
                acc[r["room_id"]] = _merge(acc.get(r["room_id"]), r)
            for r in self._q(ROLL_AGG + f" WHERE hour>=?{where_room} GROUP BY room_id", (h0,) + args_room):
                acc[r["room_id"]] = _merge(acc.get(r["room_id"]), r)
            return acc
        acc = window(since_ts)
        for room, start in self.room_since.items():           # rooms whose resident moved in during the period
            if start > since_ts:
                acc.pop(room, None)
                acc.update(window(start, room))
        return [_summary_row(k, v) for k, v in sorted(acc.items()) if v.get("n")]

    def daily(self, room_id: str, since_ts: float, until_ts: float | None = None) -> list[dict]:
        """Per local calendar day: vitals range, activity, presence and sensor uptime for one room."""
        return self._q("""
            SELECT date(ts,'unixepoch','localtime') AS day,
                   AVG(heart_bpm) AS hr_avg, MIN(heart_bpm) AS hr_min, MAX(heart_bpm) AS hr_max,
                   AVG(breathing_bpm) AS br_avg, MIN(breathing_bpm) AS br_min, MAX(breathing_bpm) AS br_max,
                   AVG(motion) AS motion_avg,
                   SUM(CASE WHEN present=1 THEN 1 ELSE 0 END)*1.0/COUNT(*) AS presence_ratio,
                   SUM(CASE WHEN online=1 THEN 1 ELSE 0 END)*1.0/COUNT(*) AS uptime_ratio,
                   COUNT(*) AS samples
            FROM readings WHERE room_id=? AND ts>=? AND ts<? GROUP BY day ORDER BY day""",
                       (room_id, self._since(room_id, since_ts), until_ts if until_ts is not None else time.time() + 1))

    def hourly(self, room_id: str, since_ts: float) -> list[dict]:
        return self._q("""
            SELECT CAST(ts/3600 AS INTEGER)*3600 AS hour,
                   AVG(heart_bpm) AS hr, AVG(breathing_bpm) AS br, AVG(motion) AS motion
            FROM readings WHERE room_id=? AND ts>=? GROUP BY hour ORDER BY hour""", (room_id, self._since(room_id, since_ts)))

    def alert_stats(self, since_ts: float) -> dict:
        by_kind = self._q("SELECT kind, severity, COUNT(*) AS n FROM alerts WHERE opened_ts>=? "
                          "GROUP BY kind, severity ORDER BY n DESC", (since_ts,))
        by_room = self._q("SELECT room_id, resident, COUNT(*) AS n, "
                          "SUM(CASE WHEN severity='critical' THEN 1 ELSE 0 END) AS critical "
                          "FROM alerts WHERE opened_ts>=? GROUP BY room_id ORDER BY n DESC", (since_ts,))
        resp = self._q("SELECT severity, AVG(acked_ts-opened_ts) AS avg_ack_secs, "
                       "MAX(acked_ts-opened_ts) AS max_ack_secs, COUNT(*) AS n "
                       "FROM alerts WHERE opened_ts>=? AND acked_ts IS NOT NULL GROUP BY severity", (since_ts,))
        daily = self._q("SELECT date(opened_ts,'unixepoch','localtime') AS day, severity, COUNT(*) AS n "
                        "FROM alerts WHERE opened_ts>=? GROUP BY day, severity ORDER BY day", (since_ts,))
        return {"by_kind": by_kind, "by_room": by_room, "response": resp, "daily": daily}


def _b(v):
    return None if v is None else (1 if v else 0)
