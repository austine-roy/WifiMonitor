#!/usr/bin/env python3
"""Pretend to be a CareHub LD2450 radar bridge: a person walks between places in the room.

    python3 tools/radar_emulator.py --room 101                         # radar must exist in the room layout
    python3 tools/radar_emulator.py --room 101 --token $CAREHUB_INGEST_TOKEN --visitor

It reads the room's layout from CareHub (needs a login token or setup mode) to know where the radar hangs,
then sends targets in the radar's own frame (mm, x lateral / y forward), exactly like the firmware.
"""
import argparse
import json
import math
import random
import time
import urllib.request


def call(base, path, token=None, body=None):
    req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--room", default="101")
    ap.add_argument("--base", default="http://127.0.0.1:8800")
    ap.add_argument("--token", help="ingest/staff/admin token (not needed in setup mode)")
    ap.add_argument("--visitor", action="store_true", help="a second person stands near the door")
    ap.add_argument("--speed", type=float, default=0.5, help="walking speed m/s")
    a = ap.parse_args()

    radar = None
    for _ in range(10):                                   # the layout may have just been edited
        live = call(a.base, "/api/live", a.token)
        room = next(r for r in live["rooms"] if r["id"] == a.room)
        lay = room["scene"]["layout"]
        radar = next((o for o in lay["objects"] if o["type"] == "radar"), None)
        if radar:
            break
        time.sleep(1)
    if not radar:
        raise SystemExit(f"Room {a.room} has no 'mmWave radar' in its layout – add it in Live 3D → Edit layout.")
    places = [v[:2] for v in room["scene"]["anchors"].values()]
    rot, sign = math.radians(radar.get("rot", 0)), (-1 if radar.get("mirror") else 1)

    def to_sensor(x, y):
        dx, dy = x - radar["x"], y - radar["y"]
        lx = dx * math.cos(-rot) - dy * math.sin(-rot)
        ly = dx * math.sin(-rot) + dy * math.cos(-rot)
        return int(sign * lx * 1000), int(ly * 1000)

    x, y = places[0]
    target, pause = random.choice(places), 0.0
    print(f"Radar emulator → room {a.room}, radar at ({radar['x']}, {radar['y']}) rot {radar.get('rot', 0)}°. Ctrl-C to stop.")
    while True:
        dt = 0.5
        if pause > 0:
            pause -= dt
            spd = 0
        else:
            dx, dy = target[0] - x, target[1] - y
            d = math.hypot(dx, dy)
            if d < 0.1:
                pause, target = random.uniform(4, 15), random.choice(places)
                spd = 0
            else:
                step = min(d, a.speed * dt)
                x, y = x + dx / d * step, y + dy / d * step
                spd = int(a.speed * 100)
        tx, ty = to_sensor(x + random.gauss(0, 0.03), y + random.gauss(0, 0.03))
        targets = [{"x": tx, "y": ty, "speed": spd}]
        if a.visitor:
            vx, vy = to_sensor(*room["scene"]["anchors"].get("door", places[0])[:2])
            targets.append({"x": vx, "y": vy, "speed": 0})
        try:
            call(a.base, f"/api/rooms/{a.room}/radar", a.token, {"targets": targets})
        except Exception as e:
            print("post failed:", e)
        time.sleep(dt)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
