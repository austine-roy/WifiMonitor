#!/usr/bin/env python3
"""Start CareHub.

    python3 run.py --simulate            # demo with simulated residents
    python3 run.py                       # live: uses each room's "source" from config/facility.json
"""
import argparse
import logging
import os
import time
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from carehub.app import CareHub      # noqa: E402
from carehub.server import serve     # noqa: E402


def main():
    p = argparse.ArgumentParser(description="CareHub resident monitoring server")
    p.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "facility.json"))
    p.add_argument("--simulate", action="store_true", help="simulate RuView/MQTT rooms (ESP32 and HTTP-push rooms stay live)")
    p.add_argument("--port", type=int, help="override server.port")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--restore", metavar="BACKUP", help="restore a backup (.tar.gz) – stop CareHub first")
    p.add_argument("--create-admin", metavar="USERNAME", help="create/reset an admin account and exit")
    a = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    os.umask(0o077)               # health data: database, backups, keys readable by this user only
    if a.create_admin:
        return create_admin(a)
    if a.restore:
        return restore_backup(a)
    hub = CareHub(a.config, simulate=a.simulate)
    if a.port:
        hub.cfg.port = a.port
    hub.start()
    serve(hub)


def restore_backup(a):
    from carehub.backup import restore
    from carehub.config import load_config
    cfg = load_config(a.config)
    print(f"Restoring {a.restore}\n  database -> {cfg.database}\n  config   -> {a.config}")
    print("CareHub must be STOPPED (docker compose stop carehub). Current files are kept as *.before-restore-*.")
    if input("Type RESTORE to continue: ").strip() != "RESTORE":
        print("Cancelled.")
        return 1
    pw = ""
    if a.restore.endswith(".enc"):
        import getpass
        pw = os.environ.get("CAREHUB_BACKUP_PASSPHRASE", "") or getpass.getpass("Backup passphrase: ")
    r = restore(a.restore, a.config, cfg.database, pw)
    m = r["manifest"]
    print(f"Restored {', '.join(r['restored'])} from a backup made "
          f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(m.get('created_ts', 0)))} (v{m.get('version', '?')}). Start CareHub again.")
    return 0


def create_admin(a):
    import getpass
    from carehub.auth import hash_pin, valid_pin
    from carehub.config import load_config
    from carehub.store import Store
    cfg = load_config(a.config)
    store = Store(cfg.database)
    name = input(f"Full name for '{a.create_admin}': ").strip() or a.create_admin
    while True:
        pin = getpass.getpass("PIN/password (4+ chars): ")
        err = valid_pin(pin, "admin")
        if err:
            print(err)
            continue
        if getpass.getpass("Repeat: ") != pin:
            print("Does not match")
            continue
        break
    store.save_user(a.create_admin, name, "admin", None, None, True, hash_pin(pin))
    store.audit("cli", "save_user", {"user": a.create_admin.lower(), "role": "admin"})
    print(f"Admin '{a.create_admin.lower()}' ready. Log in at http://<server>:{cfg.port}/login")


if __name__ == "__main__":
    sys.exit(main() or 0)
