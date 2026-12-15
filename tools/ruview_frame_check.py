#!/usr/bin/env python3
"""Check that an ESP32 is sending valid RuView ADR-018 CSI frames – without RuView running.

    python3 tools/ruview_frame_check.py            # listen on UDP 5005 (RuView's port) for 20 s
    python3 tools/ruview_frame_check.py --port 5005 --secs 60

Set the node's "RuView IP" to this computer's IP first. Stop RuView while testing (only one program can own the port).
Prints per node: frames/s, subcarrier count, channel frequency, RSSI, noise floor, sequence gaps and flag bits.
"""
import argparse
import socket
import struct
import time

MAGIC_CSI, MAGIC_VITALS = 0xC5110001, 0xC5110002


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5005)
    ap.add_argument("--secs", type=float, default=20)
    a = ap.parse_args()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", a.port))
    s.settimeout(0.5)
    print(f"Listening for ADR-018 frames on UDP {a.port} for {a.secs:.0f} s …")
    stats, end, bad = {}, time.time() + a.secs, 0
    while time.time() < end:
        try:
            data, addr = s.recvfrom(4096)
        except socket.timeout:
            continue
        if len(data) < 20:
            bad += 1
            continue
        magic = struct.unpack_from("<I", data)[0]
        if magic == MAGIC_VITALS:
            continue
        if magic != MAGIC_CSI:
            bad += 1
            continue
        _, node, ant, nsub, freq, seq, rssi, noise, ppdu, flags = struct.unpack_from("<IBBHIIbbBB", data)
        ok = len(data) == 20 + ant * nsub * 2
        st = stats.setdefault((addr[0], node), {"n": 0, "bad_len": 0, "gaps": 0, "last": None, "first": time.time()})
        st["n"] += 1
        st["bad_len"] += 0 if ok else 1
        if st["last"] is not None and seq != (st["last"] + 1) & 0xFFFFFFFF:
            st["gaps"] += 1
        st["last"] = seq
        st.update(nsub=nsub, ant=ant, freq=freq, rssi=rssi, noise=noise, flags=flags)
    if not stats:
        print("No ADR-018 frames received. Check: node's RuView IP = this computer, port, firewall, same network.")
        return
    for (ip, node), st in stats.items():
        rate = st["n"] / max(1e-3, time.time() - st["first"])
        fl = [n for b, n in ((0x01, "40MHz"), (0x04, "STBC"), (0x20, "word0-zeroed")) if st["flags"] & b]
        verdict = "OK" if st["bad_len"] == 0 and rate >= 10 else "CHECK"
        print(f"[{verdict}] {ip} node {node}: {rate:.1f} frames/s · {st['nsub']} subcarriers × {st['ant']} ant · "
              f"{st['freq']} MHz · RSSI {st['rssi']} dBm · noise {st['noise']} · seq gaps {st['gaps']} · "
              f"bad length {st['bad_len']} · flags {','.join(fl) or '-'}")
    if bad:
        print(f"{bad} packets were not ADR-018 (e.g. CareHub's own stream on a shared port).")
    print("RuView wants ≥ 20 frames/s per node for vitals; below 10 is too slow (router too far/busy).")


if __name__ == "__main__":
    main()
