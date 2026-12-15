"""First-time setup lock (v1.6): before the first account, only this machine or the one-time code gives admin."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub.auth import hash_pin        # noqa: E402
from test_report import make_hub         # noqa: E402


class SetupLockTest(unittest.TestCase):
    def setUp(self):
        for k in ("CAREHUB_TOKEN", "CAREHUB_ADMIN_TOKEN"):
            os.environ.pop(k, None)
        self.hub = make_hub()
        self.auth = self.hub.auth

    def test_lan_needs_code(self):
        self.assertTrue(self.auth.setup_mode())
        self.assertIsNone(self.auth.identify("", "", "", "192.168.1.77"))           # LAN, no code
        self.assertIsNone(self.auth.identify("", "", "WRONG-CODE-XX", "192.168.1.77"))
        p = self.auth.identify("", "", self.auth.setup_code, "192.168.1.77")
        self.assertEqual((p.kind, p.role), ("setup", "admin"))
        self.assertEqual(self.auth.identify("", "", "", "127.0.0.1").kind, "setup")   # this computer

    def test_code_attempts_throttled(self):
        for _ in range(10):
            self.assertFalse(self.auth.check_setup_code("NOPE", "10.0.0.9"))
        self.assertFalse(self.auth.check_setup_code(self.auth.setup_code, "10.0.0.9"))  # blocked now
        self.assertTrue(self.auth.check_setup_code(self.auth.setup_code.lower(), "10.0.0.10"))

    def test_code_file_lifecycle(self):
        f = os.path.join(tempfile.mkdtemp(), "setup-code.txt")
        self.assertEqual(self.auth.publish_setup_code(f), self.auth.setup_code)
        self.assertEqual(oct(os.stat(f).st_mode & 0o777), "0o600")
        self.hub.store.save_user("boss", "Boss", "admin", None, None, True, hash_pin("1234"))
        self.assertIsNone(self.auth.publish_setup_code())
        self.assertFalse(os.path.exists(f))
        # setup over: the code no longer grants anything
        self.assertIsNone(self.auth.identify("", "", self.auth.setup_code, "127.0.0.1"))


if __name__ == "__main__":
    unittest.main()


class SecretEnvTest(unittest.TestCase):
    def test_comment_is_not_a_token(self):
        from carehub.config import secret_env
        os.environ["CAREHUB_TOKEN"] = "# nurse-station kiosk screen"
        try:
            self.assertEqual(secret_env("CAREHUB_TOKEN"), "")
            hub = make_hub()
            self.assertTrue(hub.auth.setup_mode())                        # not locked into token mode
            self.assertIsNone(hub.auth.identify("# nurse-station kiosk screen", "", "", "10.0.0.5"))
        finally:
            os.environ.pop("CAREHUB_TOKEN", None)
