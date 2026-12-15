"""Family portal: isolation from staff access, single-use hashed invites, revocation, room binding, data minimisation."""
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import family as fam            # noqa: E402
from carehub.auth import hash_pin            # noqa: E402
from carehub.server import make_handler      # noqa: E402
from test_report import make_hub             # noqa: E402


class FamilyTest(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub()
        s = self.hub.store
        s.save_user("sr", "Sunita Senior", "senior", None, None, True, hash_pin("4821"))
        s.save_user("nu", "Nina Nurse", "nurse", None, None, True, hash_pin("4821"))
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.hub))
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.sr = self.login("sr")
        self.nu = self.login("nu")

    def tearDown(self):
        self.srv.shutdown()

    def req(self, m, path, body=None, ck=None):
        r = urllib.request.Request(self.base + path, method=m, data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Content-Type": "application/json", **({"Cookie": ck} if ck else {})})
        try:
            with urllib.request.urlopen(r) as x:
                return x.status, json.loads(x.read() or b"{}"), x.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), e.headers

    def login(self, u):
        st, d, h = self.req("POST", "/api/login", {"username": u, "pin": "4821"})
        return h["Set-Cookie"].split(";")[0]

    def invite(self, room="101", ck=None, **kw):
        body = {"name": "Ravi Devi", "relationship": "son", "consent": True, **kw}
        return self.req("POST", f"/api/rooms/{room}/family/invite", body, ck or self.sr)

    def claim(self, code):
        st, d, h = self.req("POST", "/api/family/claim", {"code": code})
        return st, (h["Set-Cookie"].split(";")[0] if st == 200 else None)

    def test_invite_rules(self):
        self.assertEqual(self.invite(ck=self.nu)[0], 403)                       # nurse can't invite
        self.assertEqual(self.invite(consent=False)[0], 400)                    # consent required
        st, d, _ = self.invite()
        self.assertEqual(st, 200)
        raw = json.dumps(self.hub.store._q("SELECT * FROM family_members"))
        self.assertNotIn(d["code"], raw)                                        # stored hashed only
        self.assertIn(fam._h(d["code"]), raw)

    def test_single_use_and_family_cookie_isolated_from_staff(self):
        code = self.invite()[1]["code"]
        st, fck = self.claim(code)
        self.assertEqual(st, 200)
        self.assertIn("carehub_family=", fck)
        self.assertEqual(self.claim(code)[0], 403)                              # second use refused
        # the family cookie opens nothing on the staff side
        for path in ("/api/rooms", "/api/summary", "/api/alerts", "/api/events", "/api/rooms/101", "/api/admin/users",
                     "/api/rooms/101/fhir", "/api/duty", "/api/staff"):
            self.assertEqual(self.req("GET", path, ck=fck)[0], 401, path)
        # and a staff session is not a family session
        self.assertEqual(self.req("GET", "/api/family/summary", ck=self.sr)[0], 401)

    def test_summary_is_minimal_and_bound_to_room(self):
        fck = self.claim(self.invite("101")[1]["code"])[1]
        self.hub.store.open_alert("101", "Kamala Devi", "fall", "critical", "Fall detected", None)
        st, s, _ = self.req("GET", "/api/family/summary", ck=fck)
        self.assertEqual((st, s["room"], s["resident"]), (200, "101", "Kamala"))
        blob = json.dumps(s).lower()
        for leak in ("fall", "alert", "heart", "bpm", "breathing", "status", "present", "position"):
            self.assertNotIn(leak, blob, leak)
        # messages of another room never appear
        fam.post(self.hub.store, "102", "staff", "x", "secret about room 102")
        fam.post(self.hub.store, "101", "staff", "Sunita", "Kamala enjoyed lunch")
        st, msgs, _ = self.req("GET", "/api/family/messages", ck=fck)
        self.assertEqual([m["text"] for m in msgs], ["Kamala enjoyed lunch"])
        self.assertEqual(self.req("GET", "/api/family/summary?room=102", ck=fck)[1]["room"], "101")

    def test_two_way_messages_and_unread(self):
        fck = self.claim(self.invite()[1]["code"])[1]
        self.assertEqual(self.req("POST", "/api/family/messages", {"text": "<b>Hello</b> from Ravi"}, fck)[0], 200)
        st, rooms, _ = self.req("GET", "/api/rooms", ck=self.nu)
        self.assertEqual(next(r for r in rooms if r["id"] == "101")["family_unread"], 1)
        st, f, _ = self.req("GET", "/api/rooms/101/family", ck=self.nu)          # opening marks read
        self.assertEqual(f["messages"][-1]["text"], "<b>Hello</b> from Ravi")   # stored as text, escaped on display
        self.assertFalse(f["can_manage"])
        st, rooms, _ = self.req("GET", "/api/rooms", ck=self.nu)
        self.assertEqual(next(r for r in rooms if r["id"] == "101")["family_unread"], 0)
        self.assertEqual(self.req("POST", "/api/rooms/101/family/messages", {"text": "Lunch was good"}, self.nu)[0], 200)
        st, msgs, _ = self.req("GET", "/api/family/messages", ck=fck)
        self.assertEqual((msgs[-1]["sender"], msgs[-1]["author"]), ("staff", "Nina Nurse"))

    def test_revoke_and_expiry(self):
        st, d, _ = self.invite()
        fck = self.claim(d["code"])[1]
        self.assertEqual(self.req("DELETE", f"/api/rooms/101/family/{d['id']}", ck=self.nu)[0], 403)
        self.assertEqual(self.req("DELETE", f"/api/rooms/102/family/{d['id']}", ck=self.sr)[0], 404)   # wrong room
        self.assertEqual(self.req("DELETE", f"/api/rooms/101/family/{d['id']}", ck=self.sr)[0], 200)
        self.assertEqual(self.req("GET", "/api/family/summary", ck=fck)[0], 401)                      # signed out at once
        d2 = self.invite()[1]
        self.hub.store._x("UPDATE family_members SET invite_expires=? WHERE id=?", (time.time() - 1, d2["id"]))
        self.assertEqual(self.claim(d2["code"])[0], 403)                                               # expired

    def test_guessing_is_throttled_and_messages_limited(self):
        for _ in range(10):
            self.assertEqual(self.claim("guess-" + str(_))[0], 403)
        self.assertEqual(self.claim(self.invite()[1]["code"])[0], 429)      # blocked now, even a real code
        self.hub.auth._fails.clear()
        m = self.hub.store._q("SELECT id FROM family_members")[0]["id"]
        for _ in range(fam.MAX_FAMILY_MSGS_PER_DAY):
            fam.post(self.hub.store, "101", "family", "Ravi", "hi", m)
        tok = "t-" + "x" * 30
        self.hub.store._x("UPDATE family_members SET session_hash=?, claimed_ts=? WHERE id=?", (fam._h(tok), time.time(), m))
        self.assertEqual(self.req("POST", "/api/family/messages", {"text": "one more"}, "carehub_family=" + tok)[0], 429)


if __name__ == "__main__":
    unittest.main()
