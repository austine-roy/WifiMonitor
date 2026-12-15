"""Decode frames from ruview_frame_test.cpp with an independent parser written from RuView's ADR-018 table."""
import struct, subprocess, sys, os
here = os.path.dirname(os.path.abspath(__file__))
exe = os.path.join("/tmp", "ruview_frame_test")
subprocess.check_call(["g++", "-std=c++17", "-Wall", "-Wextra", "-o", exe, os.path.join(here, "ruview_frame_test.cpp")])
data = subprocess.check_output([exe])
frames, i = [], 0
while i < len(data):
    n = struct.unpack_from("<H", data, i)[0]; frames.append(data[i + 2:i + 2 + n]); i += 2 + n

def parse(f):
    magic, node, ant, nsub, freq, seq, rssi, noise, ppdu, flags = struct.unpack_from("<IBBHIIbbBB", f, 0)
    assert magic == 0xC5110001, hex(magic)
    assert len(f) == 20 + ant * nsub * 2, (len(f), ant, nsub)
    return dict(node=node, ant=ant, nsub=nsub, freq=freq, seq=seq, rssi=rssi, noise=noise, ppdu=ppdu, flags=flags, iq=f[20:])

a, b = parse(frames[0]), parse(frames[1])
assert (a["node"], a["ant"], a["nsub"], a["freq"], a["seq"], a["rssi"], a["noise"]) == (7, 1, 192, 2437, 4242, -52, -93), a
assert a["flags"] == 0x04 | 0x20 and a["iq"][:4] == b"\0\0\0\0", a["flags"]          # STBC + first word zeroed
assert struct.unpack_from("b", a["iq"], 4)[0] == (4 * 7) % 120 - 60                    # payload untouched after word 0
assert (b["node"], b["nsub"], b["freq"], b["flags"]) == (255, 64, 2462, 0x01), b
print("ADR-018 frames OK:", {k: a[k] for k in ("node", "nsub", "freq", "seq", "rssi", "flags")}, "/", {k: b[k] for k in ("node", "nsub", "freq", "flags")})
