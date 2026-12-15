"""Room Node 2.0: call button, radar over UDP stream, node key, commands back; server hardening."""
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.app import CareHub              # noqa: E402
from carehub.scene import default_layout     # noqa: E402
from carehub.server import make_handler      # noqa: E402

CFG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "demo-facility.json")


def make_hub(radar_room=None):
    d = tempfile.mkdtemp()
    with open(CFG) as f:
        raw = json.load(f)
    raw["server"]["database"] = os.path.join(d, "t.db")
    raw["server"]["esp32_udp_port"] = 0
    if radar_room:
        lay = default_layout()
        lay["objects"].append({"id": "radar", "type": "radar", "x": 2.0, "y": 0.05, "w": 0.1, "d": 0.05, "rot": 0})
        next(r for r in raw["rooms"] if r["id"] == radar_room)["layout"] = lay
    p = os.path.join(d, "facility.json")
    with open(p, "w") as f:
        json.dump(raw, f)
    return CareHub(p, simulate=True)


def pkt(room, btn=0, calling=False, r=None, key=None):
    p = {"v": 2, "node": f"n-{room}", "room": room, "mode": "csi", "btn": btn, "calling": calling, "f": []}
    if r is not None:
        p["r"] = r
    if key:
        p["key"] = key
    return p


class NodeTest(unittest.TestCase):
    def setUp(self):
        os.environ.pop("CAREHUB_NODE_KEY", None)

    def test_call_button_alert_once_and_ack_feedback(self):
        hub = make_hub()
        sent = []
        hub.esp32.send_cmd = lambda node, cmd: sent.append((node, cmd)) or True
        hub.esp32.ingest(pkt("103", btn=0))                 # baseline, no alert
        self.assertIsNone(hub.store.find_active("103", "call_button"))
        hub.esp32.ingest(pkt("103", btn=1, calling=True))   # pressed
        hub.esp32.ingest(pkt("103", btn=2, calling=True))   # pressed again – still one alert
        a = hub.store.find_active("103", "call_button")
        self.assertEqual(a["severity"], "critical")
        self.assertEqual(len([x for x in hub.store.alerts(0) if x["kind"] == "call_button"]), 1)
        hub.store.ack_alert(a["id"], "Priya")
        hub.alert_changed(hub.store.get_alert(a["id"]))
        hub.store.resolve_alert(a["id"], "Priya", "needed water")
        hub.alert_changed(hub.store.get_alert(a["id"]))
        self.assertEqual(sent, [("n-103", "ack"), ("n-103", "clear")])

    def test_pending_call_survives_carehub_restart(self):
        hub = make_hub()
        hub.esp32.ingest(pkt("104", btn=3, calling=True))   # first packet after restart, call still pending
        self.assertIsNotNone(hub.store.find_active("104", "call_button"))

    def test_radar_over_node_stream(self):
        hub = make_hub(radar_room="101")
        hub.esp32.ingest(pkt("101", r=[[500, 2000, 0]]))
        self.assertAlmostEqual(hub.radar["101"]["persons"][0]["x"], 2.5, places=2)
        hub.esp32.ingest(pkt("102", r=[[500, 2000, 0]]))      # room without radar object: ignored
        self.assertNotIn("102", hub.radar)

    def test_node_key(self):
        os.environ["CAREHUB_NODE_KEY"] = "s3cret"
        hub = make_hub()
        hub.esp32.ingest(pkt("105", btn=0))
        hub.esp32.ingest(pkt("105", btn=1, calling=True))
        self.assertIsNone(hub.store.find_active("105", "call_button"))     # rejected
        hub.esp32.ingest(pkt("105", btn=0, key="s3cret"))
        hub.esp32.ingest(pkt("105", btn=1, calling=True, key="s3cret"))
        self.assertIsNotNone(hub.store.find_active("105", "call_button"))
        os.environ.pop("CAREHUB_NODE_KEY")

    def test_send_cmd_reaches_node(self):
        hub = make_hub()
        rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            rx.bind(("127.0.0.1", 5601))
        except OSError:
            self.skipTest("port 5601 busy")
        rx.settimeout(2)
        hub.esp32.ingest(pkt("106"), ip="127.0.0.1")
        self.assertTrue(hub.esp32.send_cmd("n-106", "identify"))
        self.assertEqual(json.loads(rx.recv(256))["cmd"], "identify")
        rx.close()


class HardeningTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for k in ("CAREHUB_TOKEN", "CAREHUB_ADMIN_TOKEN"):
            os.environ.pop(k, None)
        cls.hub = make_hub()
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.hub))
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, ""

    def test_csv_formula_injection(self):
        a = self.hub.store.open_alert("101", "Kamala Devi", "fall", "critical", "Fall", None)
        self.hub.store.resolve_alert(a, "=HYPERLINK(\"http://x\")", "=cmd|' /C calc'!A0")
        st, body = self.get("/api/export/alerts.csv?hours=1")
        self.assertEqual(st, 200)
        self.assertIn("'=cmd", body)
        self.assertNotIn(",=cmd", body)

    def test_static_traversal(self):
        self.assertEqual(self.get("/../carehub/auth.py")[0], 404)
        self.assertEqual(self.get("/%2e%2e/config/facility.json")[0], 404)
        self.assertEqual(self.get("/live")[0], 200)


if __name__ == "__main__":
    unittest.main()
