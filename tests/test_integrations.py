"""Nurse-call / PA / light / Home Assistant integrations against a real local HTTP receiver."""
import hashlib
import hmac
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.integrations import Integrations, validate   # noqa: E402
from test_report import make_hub                          # noqa: E402


class Receiver:
    def __init__(self, fail_first=0):
        self.got, self.fail = [], fail_first
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                if outer.fail > 0:
                    outer.fail -= 1
                    self.send_response(500); self.end_headers(); return
                outer.got.append({"method": self.command, "path": self.path, "headers": dict(self.headers), "body": body})
                self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
            do_GET = do_POST = do_PUT = _do
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def wait(self, n, secs=5):
        end = time.time() + secs
        while time.time() < end and len(self.got) < n:
            time.sleep(0.02)
        return self.got


class IntegrationsTest(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        self.rx = Receiver()

    def tearDown(self):
        self.rx.srv.shutdown()

    def use(self, *items):
        validate(list(items))
        self.hub.cfg.raw["integrations"] = list(items)

    def open(self, room="101", kind="fall", sev="critical", msg="Fall detected"):
        aid = self.hub.store.open_alert(room, "R", kind, sev, msg, None)
        self.hub.bus.publish("alert", self.hub.alert_view(self.hub.store.get_alert(aid)))
        return aid

    def act(self, aid, what):
        (self.hub.store.ack_alert if what == "ack" else lambda i, b: self.hub.store.resolve_alert(i, b, "ok"))(aid, "Priya")
        self.hub.bus.publish("alert", self.hub.alert_view(self.hub.store.get_alert(aid)))

    def test_events_mode_json(self):
        self.use({"name": "ha", "url": self.rx.url + "/hook", "events": ["open", "ack", "resolve"]})
        aid = self.open(msg='Fall "near bed"')
        self.act(aid, "ack")
        self.act(aid, "resolve")
        got = self.rx.wait(3)
        self.assertEqual([json.loads(g["body"])["event"] for g in got], ["open", "ack", "resolve"])
        first = json.loads(got[0]["body"])
        self.assertEqual((first["room"], first["severity"], first["message"]), ("101", "critical", 'Fall "near bed"'))
        self.assertEqual(json.loads(got[1]["body"])["by"], "Priya")
        self.assertEqual(self.hub.store.notifications(aid)[0]["channel"], "integration:ha")

    def test_light_on_until_all_acknowledged(self):
        self.use({"name": "light", "mode": "light", "method": "GET", "severities": ["critical"],
                  "url": self.rx.url + "/on?room={room}", "url_off": self.rx.url + "/off"})
        a1 = self.open("101")
        a2 = self.open("102")                  # still on: no second request
        self.act(a1, "ack")                    # 102 still unanswered: stays on
        self.open("103", "inactivity", "warning")   # filtered out (warning)
        self.act(a2, "ack")                    # nothing unanswered: off
        got = self.rx.wait(2)
        time.sleep(0.3)
        self.assertEqual([g["path"] for g in self.rx.got], ["/on?room=101", "/off"])

    def test_floor_filter_and_url_encoding(self):
        self.use({"name": "f2", "method": "GET", "floors": ["2"], "url": self.rx.url + "/say?t={message}"})
        self.open("101")                       # floor 1: ignored
        self.open("201", msg="Fall & help?")
        got = self.rx.wait(1)
        time.sleep(0.3)
        self.assertEqual([g["path"] for g in self.rx.got], ["/say?t=Fall%20%26%20help%3F"])

    def test_text_body_and_signature(self):
        os.environ["CAREHUB_HOOK_SECRET"] = "s3cret-for-tests-1234"
        try:
            self.use({"name": "pa", "url": self.rx.url + "/say", "content_type": "text/plain",
                      "body": "Emergency in room {room}: {label}", "sign_env": "CAREHUB_HOOK_SECRET",
                      "headers": {"X-Api": "env:CAREHUB_HOOK_SECRET", "X-Plain": "abc"}})
            self.open("104")
            g = self.rx.wait(1)[0]
        finally:
            os.environ.pop("CAREHUB_HOOK_SECRET", None)
        self.assertEqual(g["body"], b"Emergency in room 104: Fall detected")
        h = {k.lower(): v for k, v in g["headers"].items()}
        exp = hmac.new(b"s3cret-for-tests-1234", h["x-carehub-timestamp"].encode() + b"." + g["body"], hashlib.sha256).hexdigest()
        self.assertEqual(h["x-carehub-signature"], "sha256=" + exp)
        self.assertEqual((h["x-api"], h["x-plain"]), ("s3cret-for-tests-1234", "abc"))

    def test_retry_then_success(self):
        self.rx.fail = 2
        it = {"name": "r", "url": self.rx.url + "/x"}
        with mock.patch("time.sleep"):
            ok, d = self.hub.integrations.send(it, {"id": 1, "room_id": "101"}, "open", it["url"], None)
        self.assertTrue(ok, d)

    def test_restart_no_reannounce_but_light_resynced(self):
        aid = self.hub.store.open_alert("101", "R", "fall", "critical", "Fall", None)
        self.use({"name": "light", "mode": "light", "method": "GET", "url": self.rx.url + "/on", "url_off": self.rx.url + "/off"},
                 {"name": "ev", "url": self.rx.url + "/ev"})
        self.hub.integrations = Integrations(self.hub)          # as after a restart
        self.hub.bus.on_alert = self.hub.integrations.observe
        self.hub.bus.publish("alert", self.hub.alert_view(self.hub.store.get_alert(aid)))   # same state: no event
        self.hub.integrations.sync_lights(force=True)
        self.rx.wait(1)
        time.sleep(0.3)
        self.assertEqual([g["path"] for g in self.rx.got], ["/on"])

    def test_inbound_call_and_cancel(self):
        room = self.hub.cfg.room("105")
        a = self.hub.nurse_call(room, message="Pull-cord bathroom")
        self.assertEqual((a["kind"], a["severity"], a["status"]), ("call_button", "critical", "open"))
        self.assertEqual(self.hub.nurse_call(room)["id"], a["id"])             # no duplicate
        r = self.hub.nurse_call(room, cancel=True)
        self.assertEqual(r["status"], "resolved")
        self.assertIsNone(self.hub.store.find_active("105", "call_button"))

    def test_validate(self):
        for bad in ([{"url": "http://x"}], [{"name": "a", "url": "ftp://x"}], [{"name": "a", "mode": "light", "url": "http://x"}],
                    [{"name": "a", "url": "http://x", "events": ["boom"]}], [{"name": "a", "url": "http://x"}, {"name": "a", "url": "http://y"}]):
            with self.assertRaises(ValueError):
                validate(bad)


if __name__ == "__main__":
    unittest.main()
