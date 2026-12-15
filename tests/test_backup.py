"""Backups: consistent snapshot, owner-only files, retention, restore round-trip, tampered archives refused."""
import io
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from carehub import backup               # noqa: E402
from test_report import make_hub         # noqa: E402


class BackupTest(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp()
        os.environ["CAREHUB_BACKUP_DIR"] = self.out
        self.hub = make_hub()

    def tearDown(self):
        os.environ.pop("CAREHUB_BACKUP_DIR", None)

    def test_snapshot_while_writing(self):
        stop = threading.Event()

        def writer():
            i = 0
            while not stop.is_set():
                self.hub.store.add_note("101", "w", f"note {i}")
                i += 1
        t = threading.Thread(target=writer)
        t.start()
        try:
            time.sleep(0.05)
            b = backup.create_backup(self.hub, "test")
        finally:
            stop.set()
            t.join()
        p = os.path.join(self.out, b["name"])
        self.assertEqual(oct(os.stat(p).st_mode & 0o777), "0o600")
        with tarfile.open(p) as tar:
            names = set(tar.getnames())
            self.assertTrue({"carehub.db", "facility.json", "manifest.json"} <= names)
            tmp = tempfile.mkdtemp()
            with open(os.path.join(tmp, "db"), "wb") as f:
                f.write(tar.extractfile("carehub.db").read())
        con = sqlite3.connect(os.path.join(tmp, "db"))
        self.assertEqual(con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertGreater(con.execute("SELECT COUNT(*) FROM care_notes").fetchone()[0], 0)
        self.assertEqual(backup.last_backup_age_hours(self.out), 0.0)

    def test_retention(self):
        for i in range(5):
            with open(os.path.join(self.out, f"carehub-2026010{i + 1}-030000.tar.gz"), "wb") as f:
                f.write(b"x")
        b = backup.create_backup(self.hub, "test", keep=3)
        names = [x["name"] for x in backup.list_backups(self.out)]
        self.assertEqual(len(names), 3)
        self.assertEqual(names[0], b["name"])                       # newest kept
        self.assertEqual(sorted(b["pruned"])[0], "carehub-20260101-030000.tar.gz")

    def test_restore_round_trip(self):
        hub = self.hub
        hub.store.add_note("101", "Priya", "before backup")
        b = backup.create_backup(hub, "test")
        hub.store.add_note("101", "Priya", "after backup – should disappear")
        with open(hub.config_path) as f:
            raw = json.load(f)
        raw["facility"]["name"] = "Changed later"
        with open(hub.config_path, "w") as f:
            json.dump(raw, f)
        db = hub.cfg.database
        hub.store._db.close()                                        # CareHub stopped
        r = backup.restore(os.path.join(self.out, b["name"]), hub.config_path, db)
        self.assertIn("carehub.db", r["restored"])
        texts = [x[0] for x in sqlite3.connect(db).execute("SELECT text FROM care_notes")]
        self.assertIn("before backup", texts)
        self.assertNotIn("after backup – should disappear", texts)
        with open(hub.config_path) as f:
            self.assertNotEqual(json.load(f)["facility"]["name"], "Changed later")
        self.assertTrue(any(n.endswith(r["previous_files_suffix"]) for n in os.listdir(os.path.dirname(db))))

    def test_tampered_archive_refused(self):
        evil = os.path.join(self.out, "carehub-20260101-000000.tar.gz")
        with tarfile.open(evil, "w:gz") as tar:
            for name in ("carehub.db", "facility.json", "../../etc/evil"):
                ti = tarfile.TarInfo(name)
                ti.size = 1
                tar.addfile(ti, io.BytesIO(b"x"))
        with self.assertRaises(ValueError):
            backup.restore(evil, self.hub.config_path, self.hub.cfg.database)

    def test_health_reports_backup_age(self):
        self.assertIsNone(self.hub.health()["last_backup_hours"])
        backup.create_backup(self.hub, "test")
        self.assertEqual(self.hub.health()["last_backup_hours"], 0.0)


if __name__ == "__main__":
    unittest.main()
