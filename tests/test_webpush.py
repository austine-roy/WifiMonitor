"""Web Push: RFC 8291 encryption (official test vector), VAPID JWT, endpoint allow-list, targeting, cleanup."""
import base64
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import webpush             # noqa: E402
from carehub.auth import hash_pin        # noqa: E402
from test_report import make_hub         # noqa: E402

SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc123",
       "p256dh": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
       "auth": "BTBZMqHH6r4Tts7J_aSIgg"}


@unittest.skipUnless(webpush.AVAILABLE, "cryptography not installed")
class WebPushTest(unittest.TestCase):
    def test_rfc8291_vector(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        key = ec.derive_private_key(int.from_bytes(webpush.b64u_dec("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
                                    ec.SECP256R1())
        body = webpush.encrypt(b"When I grow up, I want to be a watermelon", SUB["p256dh"], SUB["auth"],
                               salt=webpush.b64u_dec("DGv6ra1nlYgDCS1FRnbzlw"), as_key=key)
        self.assertEqual(webpush.b64u(body),
                         "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzA"
                         "C8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

    def test_endpoint_allow_list(self):
        ok = webpush.endpoint_ok
        self.assertTrue(ok("https://fcm.googleapis.com/fcm/send/x"))
        self.assertTrue(ok("https://web.push.apple.com/QAbc"))
        self.assertTrue(ok("https://updates.push.services.mozilla.com/wpush/v2/x"))
        for bad in ("http://fcm.googleapis.com/x", "https://evil.com/fcm.googleapis.com", "https://fcm.googleapis.com.evil.com/x",
                    "https://192.168.1.1/x", "https://fcm.googleapis.com:8443/x", "file:///etc/passwd"):
            self.assertFalse(ok(bad), bad)

    def test_vapid_and_send(self):
        hub = make_hub()
        p = hub.push
        self.assertTrue(os.path.exists(p.key_path))
        self.assertEqual(oct(os.stat(p.key_path).st_mode & 0o777), "0o600")
        self.assertEqual(webpush.WebPush(hub.store, p.key_path).public_key, p.public_key)   # key persists
        seen = {}

        class Resp:
            status = 201
            def __enter__(self): return self
            def __exit__(self, *a): pass

        def fake(req, timeout=0):
            seen.update(url=req.full_url, headers=dict(req.header_items()), body=req.data)
            return Resp()
        hub.store.push_subscribe(SUB["endpoint"], SUB["p256dh"], SUB["auth"], "nina", "test")
        with mock.patch("urllib.request.urlopen", fake):
            ok, d = p.send(SUB, {"title": "t", "body": "b"})
        self.assertTrue(ok, d)
        h = {k.lower(): v for k, v in seen["headers"].items()}
        self.assertEqual(h["content-encoding"], "aes128gcm")
        jwt = h["authorization"].split("t=")[1].split(",")[0]
        claims = json.loads(base64.urlsafe_b64decode(jwt.split(".")[1] + "=="))
        self.assertEqual(claims["aud"], "https://fcm.googleapis.com")
        # verify the ES256 signature with the public key
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        sig = webpush.b64u_dec(jwt.split(".")[2])
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), webpush.b64u_dec(p.public_key))
        pub.verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                   ".".join(jwt.split(".")[:2]).encode(), ec.ECDSA(hashes.SHA256()))
        self.assertIsNotNone(hub.store.push_subscriptions("nina")[0]["last_ok_ts"])

    def test_expired_subscription_removed(self):
        hub = make_hub()
        hub.store.push_subscribe(SUB["endpoint"], SUB["p256dh"], SUB["auth"], "nina", "test")

        def gone(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 410, "Gone", {}, None)
        with mock.patch("urllib.request.urlopen", gone):
            ok, d = hub.push.send(SUB, {"title": "t"})
        self.assertFalse(ok)
        self.assertEqual(hub.store.push_subscriptions(), [])

    def test_floor_targeting(self):
        hub = make_hub()
        hub.store.save_user("f1", "Floor One", "nurse", "1", None, True, hash_pin("1234"))
        hub.store.save_user("f2", "Floor Two", "nurse", "2", None, True, hash_pin("1234"))
        hub.store.save_user("any", "Night lead", "senior", None, None, True, hash_pin("1234"))
        for u in ("f1", "f2", "any"):
            hub.store.push_subscribe(f"https://fcm.googleapis.com/x/{u}", SUB["p256dh"], SUB["auth"], u, "")
        users = lambda subs: sorted(s["username"] for s in subs)
        # nobody on duty: home floor decides
        self.assertEqual(users(hub.push.targets("2", 0)), ["any", "f2"])
        self.assertEqual(users(hub.push.targets("2", 1)), ["any", "f1", "f2"])               # escalated
        # shifts: only staff on duty, floor first; off-duty phones only from level 2
        hub.store.duty_start("f1", "1")
        hub.store.duty_start("any", "2")
        self.assertEqual(users(hub.push.targets("2", 0)), ["any"])                           # f2 is off duty
        self.assertEqual(users(hub.push.targets("3", 0)), ["any", "f1"])                     # nobody on floor 3: all on duty
        self.assertEqual(users(hub.push.targets("2", 1)), ["any", "f1"])
        self.assertEqual(users(hub.push.targets("2", 2)), ["any", "f1", "f2"])               # still unanswered: wake f2
        hub.store.duty_end("any")
        self.assertEqual(users(hub.push.targets("2", 0)), ["f1"])

    def test_alert_dispatch_pushes(self):
        hub = make_hub()
        hub.store.push_subscribe(SUB["endpoint"], SUB["p256dh"], SUB["auth"], "nina", "")
        sent = []
        hub.push.send = lambda sub, data, ttl=3600, urgency="high": (sent.append((data, urgency)) or (True, "ok"))
        aid = hub.store.open_alert("101", "Kamala Devi", "fall", "critical", "Fall detected", None)
        a = hub.store.get_alert(aid)
        with mock.patch("threading.Thread") as T:          # run the worker inline
            T.side_effect = lambda target, daemon=True: mock.Mock(start=target)
            hub.notifier.dispatch(a, 0, {"channels": ["dashboard"], "notify": []})
        self.assertEqual(len(sent), 1)
        self.assertIn("Room 101", sent[0][0]["title"])
        self.assertTrue(sent[0][0]["urgent"])
        self.assertEqual(sent[0][1], "high")
        self.assertEqual(hub.store.notifications(aid)[-1]["channel"], "push")


if __name__ == "__main__":
    unittest.main()
