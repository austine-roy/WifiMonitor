"""Getting-started checklist reflects the live system."""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.auth import hash_pin          # noqa: E402
from carehub.server import make_handler    # noqa: E402
from test_report import make_hub           # noqa: E402


class ChecklistTest(unittest.TestCase):
    def test_steps_follow_reality(self):
        os.environ.pop("CAREHUB_NODE_KEY", None)
        hub = make_hub()
        srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(hub))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/api/admin/checklist"
        get = lambda h=None: {s["id"]: s["done"] for s in json.loads(urllib.request.urlopen(urllib.request.Request(url, headers=h or {})).read())}
        try:
            st = get()                                       # loopback + no accounts = setup admin
            self.assertTrue(st["rooms"])                     # demo rooms have names
            self.assertFalse(st["real"])                     # but they are simulated
            self.assertFalse(st["staff"])
            self.assertFalse(st["nodekey"])
            self.assertFalse(st["https"])
            self.assertTrue(get({"X-Forwarded-Proto": "https"})["https"])
            os.environ["CAREHUB_NODE_KEY"] = "node-key-for-tests-123"
            hub.store.save_user("nina", "Nina", "nurse", None, None, True, hash_pin("4821"))
            hub.store.save_user("boss", "Boss", "admin", None, None, True, hash_pin("Boss-4821"))
            tok = hub.auth.login("boss", "Boss-4821")[0]
            st = get({"Cookie": "carehub_session=" + tok})
            self.assertTrue(st["nodekey"])
            self.assertTrue(st["staff"])
            nurse = hub.auth.login("nina", "4821")[0]
            with self.assertRaises(urllib.error.HTTPError) as e:
                get({"Cookie": "carehub_session=" + nurse})
            self.assertEqual(e.exception.code, 403)          # admins only
        finally:
            os.environ.pop("CAREHUB_NODE_KEY", None)
            srv.shutdown()


if __name__ == "__main__":
    unittest.main()
