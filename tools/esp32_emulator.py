#!/usr/bin/env python3
"""Pretend to be one or more CareHub ESP32 sensors (for testing without hardware).

    python3 tools/esp32_emulator.py --rooms 101 102 --host 127.0.0.1
    python3 tools/esp32_emulator.py --rooms 104 --event apnea --at 90      # breathing stops after 90 s
    python3 tools/esp32_emulator.py --rooms 206 --event fall --at 60       # walk, sudden fall, then still

Then in Admin -> Rooms set those rooms' source to "esp32" (or assign the nodes in Admin -> Devices).
"""
import argparse
import json
import math
import random
import socket
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rooms", nargs="+", default=["101"])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5600)
    ap.add_argument("--bpm", type=float, default=15, help="breathing rate")
    ap.add_argument("--hr", type=float, default=68, help="heart rate")
    ap.add_argument("--event", choices=["none", "apnea", "fall", "leave", "tachypnea", "tachycardia"], default="none")
    ap.add_argument("--at", type=float, default=90, help="seconds after start for the event")
    ap.add_argument("--mode", choices=["csi", "rssi"], default="csi")
    ap.add_argument("--button-at", type=float, help="press the call button N seconds after start (Room Node 2.0)")
    ap.add_argument("--suffix", default="", help="node-id suffix, to run 2+ emulated nodes in one room (e.g. -b)")
    ap.add_argument("--key", default="", help="CAREHUB_NODE_KEY, if the server requires one")
    a = ap.parse_args()
    try:                                     # our LAN address, reported in "stat" like the real firmware
        _s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); _s.connect((a.host, a.port)); a.self_ip = _s.getsockname()[0]; _s.close()
    except OSError:
        a.self_ip = ""

    # listen for CareHub commands like a real Room Node (ack / clear / identify / reboot on UDP 5601)
    import threading
    def listen():
        try:
            c = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            c.bind(("0.0.0.0", 5601))
        except OSError as e:
            print("command port 5601 busy:", e)
            return
        while True:
            data, addr = c.recvfrom(512)
            print(f"<- command from {addr[0]}: {data.decode(errors='replace')}", flush=True)
            if b'"ack"' in data or b'"clear"' in data:
                calling.clear()
    calling = threading.Event()
    threading.Thread(target=listen, daemon=True).start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    rng = random.Random()
    t_start = time.time()
    phase = {r: rng.uniform(0, 6) for r in a.rooms}
    print(f"Emulating {len(a.rooms)} sensor(s) -> {a.host}:{a.port}  (event={a.event} at {a.at}s). Ctrl-C to stop.")
    batch = {r: [] for r in a.rooms}
    presses = {r: 0 for r in a.rooms}
    while True:
        now = time.time()
        el = now - t_start
        for r in a.rooms:
            br, hr, present, move = a.bpm, a.hr, True, 0.0
            if a.event != "none" and el >= a.at:
                if a.event == "apnea":
                    br = 0
                elif a.event == "leave":
                    present = False
                elif a.event == "tachypnea":
                    br = 34
                elif a.event == "tachycardia":
                    hr = 140
                elif a.event == "fall":
                    move = 8.0 if el < a.at + 2 else 0.0          # violent 2 s spike, then still
                    br = a.bpm
            if a.event == "fall" and a.at - 30 <= el < a.at:
                move = 2.0                                          # walking before the fall
            t = el + phase[r]
            g = []
            for k in range(8):
                v = 40 + 2 * k + rng.gauss(0, 0.25)
                if present:
                    v += (1.5 + 0.2 * k) * math.sin(2 * math.pi * br / 60 * t) + 0.25 * math.sin(2 * math.pi * hr / 60 * t + k)
                    v += rng.gauss(0, move)
                g.append(int(max(v, 0) * 100))
            rssi = -50 + int(rng.gauss(0, 0.8 + move))
            batch[r].append([int(el * 1000), rssi] + (g if a.mode == "csi" else []))
            if len(batch[r]) >= 10:
                if a.button_at is not None and el >= a.button_at and presses[r] == 0:
                    presses[r] = 1
                    calling.set()
                    print(f"room {r}: call button pressed")
                pkt = {"v": 2, "btn": presses[r], "calling": calling.is_set(), "key": a.key or None,
                       "stat": {"up": int(el), "heap": 180000, "ip": a.self_ip, "feat": f"{a.mode} button"}, "node": f"emu-{r}{a.suffix}", "room": r, "mode": a.mode, "fw": "emu", "mac": f"02:00:00:00:{int(r) % 256:02x}:01" if r.isdigit() else "02:00:00:00:00:01", "f": batch[r]}
                sock.sendto(json.dumps(pkt).encode(), (a.host, a.port))
                batch[r] = []
        time.sleep(max(0, 0.05 - (time.time() - now)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
