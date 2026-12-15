"""Notification channels + escalation.

Channels are configured via environment variables (never put secrets in facility.json):

  telegram : TELEGRAM_BOT_TOKEN                     (contact.telegram_chat_id)
  sms      : TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM   (contact.phone)
  voice    : same Twilio vars – places a call that reads the alert aloud
  email    : SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM (contact.email)
  webhook  : ALERT_WEBHOOK_URL – JSON POST for every notification (PagerDuty, n8n, nurse-call gateway…)
  dashboard: always on – pushed to every open dashboard over Server-Sent Events

An unconfigured channel is skipped and logged, so the system works out of the box.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import smtplib
import threading
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage
from xml.sax.saxutils import escape

log = logging.getLogger("carehub.notify")


def _post(url: str, data: bytes, headers: dict, timeout: float = 8.0) -> tuple[bool, str]:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, f"HTTP {resp.status}"
    except Exception as e:
        return False, str(e)


def send_telegram(contact: dict, text: str) -> tuple[bool, str]:
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), contact.get("telegram_chat_id")
    if not tok or not chat:
        return False, "skipped: telegram not configured"
    body = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
    return _post(f"https://api.telegram.org/bot{tok}/sendMessage", body,
                 {"Content-Type": "application/x-www-form-urlencoded"})


def _twilio(path: str, fields: dict) -> tuple[bool, str]:
    sid, tok, frm = (os.environ.get(k) for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM"))
    if not (sid and tok and frm):
        return False, "skipped: twilio not configured"
    fields = dict(fields, From=frm)
    auth = base64.b64encode(f"{sid}:{tok}".encode()).decode()
    return _post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/{path}",
                 urllib.parse.urlencode(fields).encode(),
                 {"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"})


def send_sms(contact: dict, text: str) -> tuple[bool, str]:
    if not contact.get("phone"):
        return False, "skipped: no phone"
    return _twilio("Messages.json", {"To": contact["phone"], "Body": text[:1500]})


def send_voice(contact: dict, text: str) -> tuple[bool, str]:
    if not contact.get("phone"):
        return False, "skipped: no phone"
    twiml = f"<Response><Say voice='alice' loop='3'>{escape(text)}</Say></Response>"
    return _twilio("Calls.json", {"To": contact["phone"], "Twiml": twiml})


def send_email(contact: dict, subject: str, text: str) -> tuple[bool, str]:
    host, to = os.environ.get("SMTP_HOST"), contact.get("email")
    if not host or not to:
        return False, "skipped: email not configured"
    msg = EmailMessage()
    msg["Subject"], msg["To"] = subject, to
    msg["From"] = os.environ.get("SMTP_FROM", os.environ.get("SMTP_USER", "carehub@localhost"))
    msg.set_content(text)
    try:
        port = int(os.environ.get("SMTP_PORT", "587"))
        with smtplib.SMTP(host, port, timeout=10) as s:
            if port != 25:
                s.starttls()
            if os.environ.get("SMTP_USER"):
                s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
            s.send_message(msg)
        return True, "sent"
    except Exception as e:
        return False, str(e)


def send_webhook(payload: dict) -> tuple[bool, str]:
    url = os.environ.get("ALERT_WEBHOOK_URL")
    if not url:
        return False, "skipped: webhook not configured"
    return _post(url, json.dumps(payload).encode(), {"Content-Type": "application/json"})


class Notifier:
    """Resolves recipients for an escalation tier and fans out on background threads."""

    def __init__(self, app):
        self.app = app   # CareHub (for cfg, store, bus)

    def recipients(self, alert: dict, names: list[str]) -> list[tuple[str, dict]]:
        cfg = self.app.cfg
        room = cfg.room(alert["room_id"])
        out = []
        for n in names:
            if n == "@duty":
                # the staff on shift right now (their own phone from Admin → Staff): this floor first, else everyone
                duty = [d for d in self.app.store.on_duty() if d.get("phone")]
                local = [d for d in duty if not d.get("floor") or (room and str(d["floor"]) == str(room.floor))]
                for d in local or duty:
                    item = (f"duty:{d['username']}", {"name": d["name"], "phone": d["phone"]})
                    if item not in out:
                        out.append(item)
                continue
            if n == "@floor" and room:
                n = cfg.floors.get(room.floor, {}).get("contact", "")
            c = cfg.contacts.get(n)
            if c and (n, c) not in out:
                out.append((n, c))
        return out

    def dispatch(self, alert: dict, level: int, tier: dict) -> None:
        room = self.app.cfg.room(alert["room_id"])
        floor = room.floor if room else "?"
        prefix = {"critical": "🚨 EMERGENCY", "warning": "⚠️ WARNING", "info": "ℹ️"}.get(alert["severity"], "")
        esc = f" (ESCALATION {level})" if level > 0 else ""
        text = (f"{prefix}{esc} – Room {alert['room_id']} (Floor {floor}) – {alert['resident']}: "
                f"{alert['message']}. Alert #{alert['id']} at {time.strftime('%H:%M', time.localtime(alert['opened_ts']))}. "
                f"Open the CareHub dashboard to acknowledge.")
        speech = (f"Emergency alert. Room {alert['room_id']}, {alert['resident']}. {alert['message']}. "
                  f"Please attend immediately.")
        payload = {"alert": alert, "level": level, "text": text}
        channels = tier.get("channels", [])
        if "dashboard" in channels:
            self.app.bus.publish("notify", {"alert_id": alert["id"], "level": level, "text": text,
                                            "severity": alert["severity"]})
            self.app.store.log_notification(alert["id"], level, "dashboard", "all", True, "pushed")

        def worker():
            push = getattr(self.app, "push", None)
            if push and "dashboard" in channels:
                # phones with the app closed: floor staff first, everyone once it escalates
                data = {"title": f"{prefix}{esc} – Room {alert['room_id']}",
                        "body": f"{alert['resident']}: {alert['message']}", "tag": f"alert-{alert['id']}",
                        "url": "/", "urgent": alert["severity"] == "critical", "alert_id": alert["id"]}
                offduty = int(self.app.cfg.raw.get("server", {}).get("push_offduty_level", 2))
                for sub in push.targets(floor if floor != "?" else None, level, offduty):
                    ok, d = push.send(sub, data, urgency="high" if alert["severity"] == "critical" else "normal")
                    self.app.store.log_notification(alert["id"], level, "push", sub.get("username") or "device", ok, d)
            if "webhook" in channels or os.environ.get("ALERT_WEBHOOK_URL"):
                ok, d = send_webhook(payload)
                self.app.store.log_notification(alert["id"], level, "webhook", "webhook", ok, d)
            for name, c in self.recipients(alert, tier.get("notify", [])):
                for ch in channels:
                    if ch == "telegram":
                        ok, d = send_telegram(c, text)
                    elif ch == "sms":
                        ok, d = send_sms(c, text)
                    elif ch == "voice" and alert["severity"] == "critical":
                        ok, d = send_voice(c, speech)
                    elif ch == "email":
                        ok, d = send_email(c, f"[CareHub] {alert['severity'].upper()} Room {alert['room_id']}", text)
                    else:
                        continue
                    self.app.store.log_notification(alert["id"], level, ch, name, ok, d)
                    (log.info if ok else log.debug)("notify %s via %s -> %s: %s", name, ch, ok, d)
            log.warning(text)

        threading.Thread(target=worker, daemon=True).start()


class Escalator:
    """Walks unacknowledged alerts up their severity's escalation ladder."""

    def __init__(self, app):
        self.app = app

    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        esc = self.app.cfg.escalation
        repeat = float(esc.get("repeat_critical_secs", 0) or 0)
        for a in self.app.store.active_alerts():
            if a["status"] != "open":
                continue
            ladder = esc.get(a["severity"], [])
            if not isinstance(ladder, list):
                continue
            elapsed = now - a["opened_ts"]
            fired = False
            for level, tier in enumerate(ladder):
                if level > a["escalation_level"] and elapsed >= tier.get("after_secs", 0):
                    self.app.store.set_escalation(a["id"], level, now)
                    a["escalation_level"] = level
                    self.app.notifier.dispatch(a, level, tier)
                    fired = True
            # still nobody responding after the last step: keep reminding on the top tier
            if (not fired and repeat > 0 and a["severity"] == "critical" and ladder
                    and a["escalation_level"] == len(ladder) - 1
                    and now - (a.get("last_notify_ts") or a["opened_ts"]) >= repeat):
                self.app.store.mark_reminder(a["id"], now)
                a["reminders"] = (a.get("reminders") or 0) + 1
                self.app.notifier.dispatch(dict(a, message=f"REMINDER #{a['reminders']} – still not acknowledged: "
                                                            f"{a['message']}"), a["escalation_level"], ladder[-1])
                fired = True
            if fired:
                self.app.bus.publish("alert", self.app.alert_view(self.app.store.get_alert(a["id"])))
