"""Family portal: relatives see a calm daily summary of THEIR resident and talk with the care team.

Security model (kept deliberately separate from staff access):
  * A senior/admin creates an invite for one room, confirming the resident (or representative) consents.
    Invite = 32 random bytes, shown once as a link, stored only as SHA-256, single use, valid 7 days.
  * Opening the link exchanges it for a family session: its own cookie (carehub_family), stored as SHA-256,
    90 days, revocable. Staff endpoints never look at this cookie, so a family session can't reach them.
  * Every family request is bound to the member's room; the summary is coarse (sleep, activity compared with the
    resident's own usual, monitoring OK) – no live location, no alerts, no vital-sign numbers.
"""
from __future__ import annotations

import hashlib
import secrets
import time

INVITE_SECS = 7 * 86400
SESSION_SECS = 90 * 86400
MAX_FAMILY_MSGS_PER_DAY = 30


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# ------------------------------------------------------------------ members
def invite(store, room_id: str, name: str, relationship: str, by: str) -> tuple[int, str]:
    code = secrets.token_urlsafe(32)
    now = time.time()
    mid = store._x("INSERT INTO family_members(room_id,name,relationship,invite_hash,invite_expires,created_ts,created_by) "
                   "VALUES (?,?,?,?,?,?,?)", (room_id, name[:60], relationship[:40], _h(code), now + INVITE_SECS, now, by))
    return mid, code


def claim(store, code: str) -> tuple[dict | None, str | None]:
    """Single-use invite -> (member, session token)."""
    if not code or len(code) > 100:
        return None, None
    rows = store._q("SELECT * FROM family_members WHERE invite_hash=? AND revoked_ts IS NULL", (_h(code),))
    if not rows or rows[0]["invite_expires"] < time.time():
        return None, None
    m = rows[0]
    tok = secrets.token_urlsafe(32)
    store._x("UPDATE family_members SET invite_hash=NULL, invite_expires=NULL, session_hash=?, claimed_ts=?, "
             "last_seen_ts=? WHERE id=?", (_h(tok), time.time(), time.time(), m["id"]))
    return m, tok


def member_for_session(store, tok: str) -> dict | None:
    if not tok:
        return None
    rows = store._q("SELECT * FROM family_members WHERE session_hash=? AND revoked_ts IS NULL", (_h(tok),))
    if not rows or (rows[0]["claimed_ts"] or 0) + SESSION_SECS < time.time():
        return None
    m = rows[0]
    if time.time() - (m["last_seen_ts"] or 0) > 300:
        store._x("UPDATE family_members SET last_seen_ts=? WHERE id=?", (time.time(), m["id"]))
    return m


def members(store, room_id: str) -> list[dict]:
    now = time.time()
    out = []
    for m in store._q("SELECT id, name, relationship, created_ts, created_by, claimed_ts, last_seen_ts, invite_expires, "
                      "revoked_ts FROM family_members WHERE room_id=? AND revoked_ts IS NULL ORDER BY created_ts", (room_id,)):
        m["state"] = ("active" if m["claimed_ts"] else "invite expired" if (m["invite_expires"] or 0) < now else "invited")
        out.append(m)
    return out


def revoke(store, room_id: str, member_id: int, by: str) -> bool:
    if not store._q("SELECT id FROM family_members WHERE id=? AND room_id=? AND revoked_ts IS NULL", (member_id, room_id)):
        return False
    store._x("UPDATE family_members SET revoked_ts=?, revoked_by=?, session_hash=NULL, invite_hash=NULL WHERE id=?",
             (time.time(), by, member_id))
    return True


# ------------------------------------------------------------------ messages
def post(store, room_id: str, sender: str, author: str, text: str, member_id: int | None = None) -> int:
    return store._x("INSERT INTO family_messages(room_id,ts,sender,author,member_id,text) VALUES (?,?,?,?,?,?)",
                    (room_id, time.time(), sender, author[:60], member_id, text[:2000]))


def messages(store, room_id: str, limit: int = 100) -> list[dict]:
    return list(reversed(store._q("SELECT id, ts, sender, author, text, staff_read_ts FROM family_messages "
                                  "WHERE room_id=? AND ts>=? ORDER BY ts DESC LIMIT ?",
                                  (room_id, store.room_since.get(room_id, 0), limit))))


def family_posts_today(store, member_id: int) -> int:
    return store._q("SELECT COUNT(*) n FROM family_messages WHERE member_id=? AND sender='family' AND ts>?",
                    (member_id, time.time() - 86400))[0]["n"]


def mark_read(store, room_id: str) -> None:
    store._x("UPDATE family_messages SET staff_read_ts=? WHERE room_id=? AND sender='family' AND staff_read_ts IS NULL",
             (time.time(), room_id))


def unread_counts(store) -> dict:
    rows = store._q("SELECT room_id, ts FROM family_messages WHERE sender='family' AND staff_read_ts IS NULL")
    out: dict = {}
    for r in store._current(rows, "ts"):
        out[r["room_id"]] = out.get(r["room_id"], 0) + 1
    return out


# ------------------------------------------------------------------ the family's view
def _quality(score) -> str:
    if score is None:
        return ""
    return "a good night" if score >= 75 else "a fair night" if score >= 55 else "a restless night"


def summary(hub, room) -> dict:
    """Coarse, reassuring, honest. Numbers only where they are easy to read (hours of sleep)."""
    now = time.time()
    res = room.resident or {}
    first = str(res.get("name") or "").split(" ")[0] or f"Room {room.id}"
    nights = [n for n in hub.store.sleep_reports(room.id, 10) if n["data"].get("status") == "ok"]
    nights = sorted(nights, key=lambda n: n["night"])[-7:]
    last = nights[-1]["data"] if nights else None
    days = hub.store.daily(room.id, now - 8 * 86400)
    today = time.strftime("%Y-%m-%d")
    t = next((d for d in days if d["day"] == today), None)
    usual = [d["motion_avg"] for d in days if d["day"] != today and d.get("motion_avg") is not None]
    activity = None
    if t and t.get("motion_avg") is not None and len(usual) >= 3:
        u = sum(usual) / len(usual)
        activity = ("about as active as usual" if u == 0 or 0.75 <= t["motion_avg"] / u <= 1.3
                    else "quieter than usual" if t["motion_avg"] < u else "more active than usual")
    st = hub.engine.state.get(room.id)
    monitoring_ok = bool(st and st.status not in ("offline", "unknown"))
    return {
        "facility": hub.cfg.facility_name, "resident": first, "room": room.id,
        "monitoring_ok": monitoring_ok,
        "last_night": {"hours": last.get("asleep_hours"), "words": _quality(last.get("score"))} if last else None,
        "nights": [{"night": n["night"], "hours": n["data"].get("asleep_hours")} for n in nights],
        "today_activity": activity,
        "updated_ts": now,
    }
