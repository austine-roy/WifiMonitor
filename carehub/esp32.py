"""Built-in sensing for plain ESP32 boards on an ordinary WiFi network (no RuView needed).

Firmware: firmware/carehub_esp32_csi/carehub_esp32_csi.ino (any ESP32 / S3 / C3).
Each node joins the facility's normal router, pings the gateway ~20x/s so the router
keeps sending frames, captures Channel State Information (CSI) from those frames and
streams compact per-frame features over UDP:

    {"v":1,"node":"room101-a","room":"101","mode":"csi"|"rssi","mac":"..","fw":"1.0",
     "f":[[t_ms, rssi, g0..g7], ...]}          # g = mean |H| of 8 subcarrier groups ×100

CareHub turns the stream into presence / motion / breathing / heart-rate estimates:
  * motion      – short-term amplitude variability relative to the room's still baseline
  * breathing   – spectral peak 0.1–0.5 Hz (6–30 /min) while the person is still
  * heart rate  – spectral peak 0.8–2.0 Hz; EXPERIMENTAL, low confidence on plain ESP32
  * presence    – recent motion, a clear breathing peak, or deviation from the
                  calibrated empty-room signature (Admin → Devices → Calibrate)
RSSI-only nodes (boards/cores without CSI) give presence and motion only.
"""
from __future__ import annotations

import json
import re
import logging
import math
import os
import socket
import threading
import time
from collections import deque
from statistics import median

from .sources import empty_reading
from .config import secret_env

NODE_ID = re.compile(r"^[A-Za-z0-9_.:\-]{1,40}$")    # what the firmware sends; anything else is refused
log = logging.getLogger("carehub.esp32")
GROUPS = 8


class Node:
    def __init__(self, node_id: str):
        self.id = node_id
        self.frames: deque = deque(maxlen=20 * 90)       # ~90 s at 20 Hz: (t_s, rssi, [g...])
        self.room = ""
        self.mode = "csi"
        self.mac = ""
        self.ip = ""
        self.fw = ""
        self.last_seen = 0.0
        self.t_offset = None          # maps node millis -> server time
        self.cache: dict = {}
        self.cache_ts = 0.0
        self.packets = 0
        self.last_read = None
        self.btn_count = None         # last call-button counter seen (None = no baseline yet)
        self.calling = False
        self.stat: dict = {}
        self.radar_fault = False
        self.radar_ts = 0.0
        self.br_group = None          # subcarrier group that carries breathing best
        self.br_amp_ref = None        # typical breathing oscillation amplitude (EMA)

    def fps(self) -> float:
        if len(self.frames) < 10:
            return 0.0
        span = self.frames[-1][0] - self.frames[0][0]
        return round((len(self.frames) - 1) / span, 1) if span > 0 else 0.0


class Esp32Hub:
    def __init__(self, port: int = 5600, calib_path: str = "data/calibration.json", on_radar=None, on_button=None,
                 on_node=None):
        self.port = port
        self.on_radar = on_radar          # callback(node, [{"x","y","speed"}]) – LD2450 targets in mm, radar frame
        self.on_button = on_button        # callback(node) – call button pressed
        self.on_node = on_node            # callback(node) – a node appeared or announces a different room
        self.node_key = secret_env("CAREHUB_NODE_KEY")
        self._rejected: set[str] = set()
        self.nodes: dict[str, Node] = {}
        self.lock = threading.Lock()
        self.calib_path = calib_path
        self.calib = self._load_calib()
        self.calibrating: dict[str, float] = {}           # room -> until_ts
        self._stop = threading.Event()
        self.sock = None

    # ---------------------------------------------------------------- network
    def start(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", self.port))
        self.sock.settimeout(1.0)
        threading.Thread(target=self._rx, daemon=True, name="esp32-udp").start()
        log.info("Listening for CareHub ESP32 nodes on UDP %s", self.port)

    def _rx(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(16384)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self.ingest(json.loads(data.decode("utf-8")), addr[0])
            except Exception as e:
                log.debug("bad packet from %s: %s", addr, e)

    def ingest(self, p: dict, ip: str = "", now: float | None = None) -> None:
        now = now or time.time()
        nid = str(p.get("node") or p.get("mac") or ip)[:40]
        if not NODE_ID.match(nid):
            if nid not in self._rejected and len(self._rejected) < 1000:
                self._rejected.add(nid)
                log.warning("Ignoring packet from %s: invalid node id %r", ip, nid)
            return
        if self.node_key and p.get("key") != self.node_key:
            if nid not in self._rejected:
                self._rejected.add(nid)
                log.warning("Ignoring node %s (%s): missing/wrong CAREHUB_NODE_KEY", nid, ip)
            return
        events = []
        with self.lock:
            n = self.nodes.get(nid)
            if n is None:
                n = self.nodes[nid] = Node(nid)
                log.info("New ESP32 node %s (%s) room=%s mode=%s", nid, ip, p.get("room"), p.get("mode"))
            new_room = str(p.get("room", n.room))[:20]
            if n.packets == 0 or new_room != n.room:
                events.append(("node", n))
            n.room = new_room
            n.mode = p.get("mode", n.mode)
            n.mac, n.ip, n.fw = p.get("mac", n.mac), ip or n.ip, p.get("fw", n.fw)
            n.last_seen = now
            n.packets += 1
            if isinstance(p.get("stat"), dict):
                n.stat = {k: p["stat"][k] for k in ("up", "heap", "rssi", "ip", "feat") if k in p["stat"]}
            n.calling = bool(p.get("calling"))
            n.radar_fault = bool(p.get("radar_fault"))
            btn = p.get("btn")
            if isinstance(btn, int):
                if n.btn_count is not None and btn > n.btn_count:
                    events.append(("button", n))
                elif n.btn_count is None and p.get("calling"):
                    events.append(("button", n))           # CareHub restarted while a call was pending
                n.btn_count = btn
            if isinstance(p.get("r"), list):
                n.radar_ts = now
                tg = [{"x": t[0], "y": t[1], "speed": t[2] if len(t) > 2 else 0}
                      for t in p["r"][:3] if isinstance(t, (list, tuple)) and len(t) >= 2]
                events.append(("radar", n, tg))
            frames = p.get("f") or []
            if frames:
                last_ms = frames[-1][0]
                off = now - last_ms / 1000.0
                # re-anchor if the node rebooted or clocks drifted by > 2 s
                if n.t_offset is None or abs(off - n.t_offset) > 2.0:
                    n.t_offset = off
                for fr in frames:
                    if len(fr) < 2:
                        continue
                    t = fr[0] / 1000.0 + n.t_offset
                    if n.frames and t <= n.frames[-1][0]:
                        continue
                    n.frames.append((t, float(fr[1]), [float(x) for x in fr[2:2 + GROUPS]]))
        for ev in events:                                   # callbacks outside the lock
            try:
                if ev[0] == "button" and self.on_button:
                    self.on_button(ev[1])
                elif ev[0] == "radar" and self.on_radar:
                    self.on_radar(ev[1], ev[2])
                elif ev[0] == "node" and self.on_node:
                    self.on_node(ev[1])
            except Exception:
                log.exception("node event handler failed")

    def send_cmd(self, node_id: str, cmd: str) -> bool:
        """Send a command to a node (UDP 5601): ack | clear | identify | reboot."""
        n = self.nodes.get(node_id)
        # prefer the address the node reports itself: behind Docker Desktop / NAT the packet's source address is
        # the proxy's, and commands sent there never reach the node
        ip = (n.stat or {}).get("ip") if n else None
        ip = ip if isinstance(ip, str) and re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip) and ip != "0.0.0.0" else (n.ip if n else "")
        if not n or not ip or not self.sock:
            return False
        msg = {"cmd": cmd}
        if self.node_key:
            msg["key"] = self.node_key
        try:
            self.sock.sendto(json.dumps(msg).encode(), (ip, 5601))
            return True
        except OSError as e:
            log.warning("command %s to %s failed: %s", cmd, node_id, e)
            return False

    def stop(self) -> None:
        self._stop.set()
        if self.sock:
            self.sock.close()

    # ---------------------------------------------------------------- devices
    def devices(self) -> list[dict]:
        now = time.time()
        with self.lock:
            return [{"node": n.id, "room": n.room, "mode": n.mode, "mac": n.mac,
                     "ip": (n.stat or {}).get("ip") or n.ip, "fw": n.fw,
                     "fps": n.fps(), "rssi": n.frames[-1][1] if n.frames else None,
                     "last_seen_secs": round(now - n.last_seen, 1), "online": now - n.last_seen < 10,
                     "calibrated": n.room in self.calib, "stat": n.stat, "calling": n.calling,
                     "radar": ("fault" if n.radar_fault else "live" if now - n.radar_ts < 5 else None),
                     "button_presses": n.btn_count}
                    for n in sorted(self.nodes.values(), key=lambda x: x.id)]

    def nodes_for(self, room) -> list[Node]:
        want = set(room.esp32.get("nodes", [])) if getattr(room, "esp32", None) else set()
        with self.lock:
            if want:
                return [n for n in self.nodes.values() if n.id in want]
            return [n for n in self.nodes.values() if n.room == room.id]

    # ---------------------------------------------------------------- calibration
    def _load_calib(self) -> dict:
        try:
            with open(self.calib_path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def start_calibration(self, room_id: str, secs: float = 60) -> None:
        self.calibrating[room_id] = time.time() + secs

    def _finish_calibration(self, room_id: str, nodes: list[Node]) -> None:
        sig = {}
        for n in nodes:
            fr = [f for f in n.frames if time.time() - f[0] <= 60]
            if len(fr) < 50:
                continue
            g = [[f[2][i] for f in fr if len(f[2]) > i] for i in range(GROUPS)]
            means = [sum(x) / len(x) if x else 0 for x in g]
            stds = [_std(x) for x in g]
            rssi = [f[1] for f in fr]
            sig[n.id] = {"mean": means, "std": stds, "rssi": sum(rssi) / len(rssi),
                         "motion": _motion_raw(fr)}
        if sig:
            self.calib[room_id] = {"ts": time.time(), "nodes": sig}
            os.makedirs(os.path.dirname(self.calib_path) or ".", exist_ok=True)
            with open(self.calib_path, "w", encoding="utf-8") as f:
                json.dump(self.calib, f, indent=1)
            log.info("Calibrated empty-room signature for room %s (%d nodes)", room_id, len(sig))

    # ---------------------------------------------------------------- inference
    def read(self, room) -> dict:
        now = time.time()
        nodes = [n for n in self.nodes_for(room) if now - n.last_seen < 15]
        if not nodes:
            return empty_reading(room.id, online=False)
        until = self.calibrating.get(room.id)
        if until and now >= until:
            self.calibrating.pop(room.id, None)
            self._finish_calibration(room.id, nodes)
        best = self._fuse([self._estimate(n, room.id, now) for n in nodes])
        r = empty_reading(room.id, online=True)
        r.update({k: best.get(k) for k in ("present", "motion", "heart_bpm", "breathing_bpm",
                                           "heart_conf", "breathing_conf")})
        r["nodes_used"] = best.get("nodes_used", 0)
        r["person_count"] = None if r["present"] is None else (1 if r["present"] else 0)
        if until:
            r["present"] = None                       # don't alert while staff calibrate
        return r

    def _estimate(self, n: Node, room_id: str, now: float) -> dict:
        with self.lock:
            fr = [f for f in n.frames if now - f[0] <= 60]
        if len(fr) < 30:
            return {"q": 0, "present": None, "motion": None}
        cal = self.calib.get(room_id, {}).get("nodes", {}).get(n.id)

        # --- motion (every call, cheap) ---
        # peak 1-second movement since the previous read, so short impacts (falls) are not averaged away
        win = max(2.0, min(10.0, now - (n.last_read or now - 5)))
        n.last_read = now
        subs = [[f for f in fr if t0 <= now - f[0] < t0 + 1.0] for t0 in range(0, int(win))]
        raws = [_motion_raw(w) for w in subs if len(w) > 4]
        raw = max(raws) if raws else 0.0
        # still-room noise floor: calibrated, else a typical ESP32 value (1.5 % / 0.6 dB per frame)
        base = (cal or {}).get("motion") or (0.6 if n.mode == "rssi" else 1.5)
        motion = max(0.0, min(100.0, 100.0 * (raw - base) / (base * 8)))
        if cal and n.mode == "csi":
            # Gain fluctuations scale all groups together. Look for sustained changes
            # in their proportions above the short-lag noise in the same window.
            # Keep the impact channel independent of this slower walking cue.
            ratio = _shape_change([f for f in fr if 0 <= now - f[0] < win])
            excess = max(0.0, ratio - 1.17)
            motion = max(motion, 60 * excess / (0.2 + excess))
        moving_recent = any(_motion_raw([f for f in fr if t0 <= f[0] < t0 + 3]) > base * 3
                            for t0 in (now - 60, now - 45, now - 30, now - 15))

        # Never reuse a quiet estimate during movement or a data dropout.
        if motion >= 15 or n.mode != "csi" or now - fr[-1][0] > 2:
            n.cache = {}
            n.cache_ts = 0
            n.br_group = n.br_amp_ref = None
        elif now - n.cache_ts >= 10 or not n.cache:
            n.cache = self._vitals([f for f in fr if now - f[0] <= 45], n.mode)
            n.cache_ts = now
            group = n.cache.pop("_group", None)
            if group is not None and group != n.br_group:
                n.br_group, n.br_amp_ref = group, None
        v = dict(n.cache)

        # --- breathing stopped? (apnea) – compare last 15 s oscillation with the learnt amplitude ---
        if n.mode == "csi" and n.br_group is not None and motion < 5 and all(len(f[2]) == GROUPS for f in fr):
            last = [f for f in fr if now - f[0] <= 15]
            amp = _std(_resample([f[0] for f in last], [f[2][n.br_group] for f in last], 5.0)) if len(last) > 40 else None
            if amp is not None:
                if v.get("breathing_conf", 0) >= 0.6 and (n.br_amp_ref is None or amp > 0.4 * n.br_amp_ref):
                    n.br_amp_ref = amp if n.br_amp_ref is None else 0.9 * n.br_amp_ref + 0.1 * amp
                elif n.br_amp_ref and amp < 0.25 * n.br_amp_ref:
                    v["breathing_bpm"], v["breathing_conf"] = 0.0, 0.7
                    v.pop("heart_bpm", None)
        elif motion > 30:
            n.br_amp_ref = None       # person moved / changed position: relearn

        # --- presence ---
        deviation = 0.0
        if cal and n.mode == "csi" and all(len(f[2]) == GROUPS for f in fr[-100:]):
            cur = [sum(f[2][i] for f in fr[-100:]) / len(fr[-100:]) for i in range(min(GROUPS, len(fr[-1][2])))]
            dev = [abs(c - m) / max(s, 0.5) for c, m, s in zip(cur, cal["mean"], cal["std"])]
            deviation = sum(dev) / len(dev) if dev else 0.0
        present = bool(motion > 8 or moving_recent or v.get("breathing_conf", 0) >= 0.45 or deviation > 3.0)
        if not cal and not present:
            present = None      # can't tell "empty" from "lying very still" without a calibration
        if v.get("breathing_bpm") is not None and not present:
            present = True
        return {"q": (v.get("breathing_conf") or 0) + (0.3 if present else 0), "present": present,
                "motion": round(motion, 1), **v}

    @staticmethod
    def _fuse(ests: list) -> dict:
        """Combine the estimates of several nodes in one room (v1.6).
        motion: the largest (any node seeing movement counts) · presence: someone if any node sees someone, empty
        only if a node says empty and none sees anyone · breathing / heart: confidence-weighted mean of the nodes that
        agree with the most confident one; agreement raises confidence, a confident dissenter lowers it ·
        a node reporting stopped breathing (0) is overruled while another node clearly sees breathing."""
        live = [e for e in ests if e.get("motion") is not None]
        if len(live) <= 1:
            out = dict(live[0] if live else (ests[0] if ests else {}))
            out["nodes_used"] = len(live)
            return out
        out = {"q": max(e.get("q", 0) for e in live), "nodes_used": len(live),
               "motion": max(e["motion"] for e in live)}
        pres = [e.get("present") for e in live]
        out["present"] = True if True in pres else (False if False in pres else None)
        for key, tol, cap in (("breathing", 2.5, 0.95), ("heart", 6.0, 0.7)):
            c = [(e[key + "_bpm"], e.get(key + "_conf") or 0.0) for e in live if e.get(key + "_bpm") is not None]
            if key == "breathing" and any(b > 0 and cf >= 0.6 for b, cf in c):
                c = [(b, cf) for b, cf in c if b > 0]            # one node lost the rhythm – not apnea
            if not c:
                continue
            ref = max(c, key=lambda x: x[1])
            agree = [(b, cf) for b, cf in c if abs(b - ref[0]) <= tol]
            dissent = [cf for b, cf in c if abs(b - ref[0]) > tol and cf >= 0.5]
            w = sum(cf for _, cf in agree) or 1.0
            conf = min(cap, ref[1] + 0.1 * (len(agree) - 1)) * (0.8 if dissent else 1.0)
            out[key + "_bpm"] = round(sum(b * cf for b, cf in agree) / w, 1) if ref[0] > 0 else 0.0
            out[key + "_conf"] = round(conf, 2)
        return out

    @staticmethod
    def _vitals(fr: list, mode: str) -> dict:
        if mode != "csi" or len(fr) < 125:
            return {}
        t = [f[0] for f in fr]
        span = t[-1] - t[0]
        gap = max(b - a for a, b in zip(t, t[1:]))
        if span < 25 or gap > 1.0 or len(t) < 5 * span:
            return {}
        groups = [f[2] for f in fr]
        if any(len(g) != GROUPS or min(g) < 0 or sum(g) <= 0 for g in groups):
            return {}
        # Estimate receiver gain robustly. Dividing by the group sum would
        # leak one oscillating channel into every otherwise quiet channel.
        levels = [median(column) for column in zip(*groups)]
        if sum(level > 0 for level in levels) < 5:
            return {}
        totals = [median(x / level for x, level in zip(g, levels) if level > 0)
                  for g in groups]
        if min(totals) <= 0:
            return {}
        breathing, heart = [], []
        for i, raw in enumerate(zip(*groups)):
            shape = [v / level for v, level in zip(raw, totals)]
            for normalized, series in enumerate((raw, shape)):
                signal = _resample(t, series, 5.0)
                conf, freq = _peak(signal, 5.0, 0.1, 0.5, 0.01)
                if conf >= 0.35 and _repeatable(signal, 5, .1, .5, freq, .04):
                    breathing.append((conf, freq, i, normalized))
            if gap <= 0.4 and len(t) >= 8 * span:
                # A centred difference attenuates slow respiratory drift.
                signal = _resample(t, shape, 10.0)
                pulse = [b - a for a, b in zip(signal, signal[2:])]
                conf, freq = _peak(pulse, 10.0, 0.8, 2.0, 0.01)
                if conf >= 0.35 and _repeatable(pulse, 10, .8, 2, freq, .07):
                    heart.append((conf, freq, i, True))
        out = {}
        for key, candidates, tolerance in (("breathing", breathing, .025), ("heart", heart, .04)):
            # Each physical group gets one vote, even if both transforms agree.
            for _, center, _, _ in sorted(candidates, reverse=True):
                votes = {}
                for item in sorted(candidates, reverse=True):
                    if abs(item[1] - center) <= tolerance:
                        votes.setdefault(item[2], item)
                if len(votes) < 3:
                    continue
                confidence = median(v[0] for v in votes.values())
                if confidence < .5:
                    continue
                rate = median(v[1] for v in votes.values())
                if key == "heart" and "breathing_bpm" in out:
                    if any(abs(rate * 60 - k * out["breathing_bpm"]) < 2 for k in range(2, 6)):
                        continue
                out[key + "_bpm"] = round(rate * 60, 1)
                out[key + "_conf"] = round(min(confidence, .7 if key == "heart" else .95), 2)
                if key == "breathing":
                    raw_votes = [v for v in votes.values() if not v[3]]
                    if raw_votes:
                        out["_group"] = max(raw_votes)[2]
                break
        return out


# ---------------------------------------------------------------- DSP helpers
def _std(x):
    if len(x) < 2:
        return 0.0
    m = sum(x) / len(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))


def _shape_change(fr):
    """Compare CSI group proportions over a step interval and adjacent frames."""
    samples = []
    for t, _, groups in fr:
        total = sum(groups)
        if len(groups) == GROUPS and total > 0 and min(groups) >= 0:
            samples.append((t, [g / total for g in groups]))
    near, lagged = [], []
    for i, (t, a) in enumerate(samples):
        for j in range(i + 1, len(samples)):
            u, b = samples[j]
            dt = u - t
            if dt > 0.65:
                break
            if 0.02 <= dt <= 0.09 or dt >= 0.30:
                target = near if dt < 0.30 else lagged
                target.append(50 * sum(abs(x - y) for x, y in zip(a, b)))
    if len(near) < 20 or len(lagged) < 40:
        return 0.0
    return median(lagged) / max(1.0, median(near))


def _motion_raw(fr) -> float:
    """Mean absolute frame-to-frame change across groups, normalised by mean amplitude."""
    if len(fr) < 3:
        return 0.0
    tot, cnt, lvl = 0.0, 0, 0.0
    for a, b in zip(fr, fr[1:]):
        ga, gb = a[2], b[2]
        if ga and gb:
            for i in range(min(len(ga), len(gb))):
                tot += abs(gb[i] - ga[i])
                lvl += gb[i]
                cnt += 1
        else:                                   # rssi mode
            tot += abs(b[1] - a[1])
            lvl += 1
            cnt += 1
    if cnt == 0:
        return 0.0
    if not fr[0][2]:
        return tot / cnt
    return (tot / cnt) / max(lvl / cnt, 1e-6) * 100


def _resample(t, x, fs):
    """Bin-average irregular samples onto a uniform grid at fs Hz, then detrend."""
    if len(t) < 4:
        return []
    t0, n = t[0], int((t[-1] - t[0]) * fs)
    if n < 8:
        return []
    acc, cnt = [0.0] * n, [0] * n
    for tt, v in zip(t, x):
        i = min(n - 1, int((tt - t0) * fs))
        acc[i] += v
        cnt[i] += 1
    out, last = [], None
    for a, c in zip(acc, cnt):
        if c:
            last = a / c
        out.append(last if last is not None else (x[0]))
    # linear detrend
    m = len(out)
    mx = (m - 1) / 2
    my = sum(out) / m
    sxx = sum((i - mx) ** 2 for i in range(m)) or 1
    slope = sum((i - mx) * (v - my) for i, v in enumerate(out)) / sxx
    return [v - my - slope * (i - mx) for i, v in enumerate(out)]


def _repeatable(signal, fs, low, high, freq, tolerance):
    """Reject a transient that dominates only one half of the recording."""
    mid = len(signal) // 2
    for segment in (signal[:mid], signal[mid:]):
        _, peak = _peak(segment, fs, low, high, .02)
        if peak is None or abs(freq - peak) > tolerance:
            return False
    return True


def _peak(x, fs, f_lo, f_hi, step):
    """Spectral prominence score and frequency. The score is not a probability."""
    n = len(x)
    if n < fs * 10:
        return (0.0, None)
    w = [0.5 - 0.5 * math.cos(2 * math.pi * i / (n - 1)) for i in range(n)]     # Hann
    xw = [a * b for a, b in zip(x, w)]

    def power(f):
        c = s = 0.0
        k = 2 * math.pi * f / fs
        for i, v in enumerate(xw):
            c += v * math.cos(k * i)
            s += v * math.sin(k * i)
        return c * c + s * s

    band = []
    f = f_lo
    while f <= f_hi + 1e-9:
        band.append((power(f), f))
        f += step
    if not band:
        return (0.0, None)
    pk, fpk = max(band)
    # Peak-to-noise-floor ratio: the median of the band is a robust noise estimate.
    # Pure noise gives ratios of ~3-8; a real breathing/heart rhythm gives 30-1000+.
    ps = sorted(p for p, _ in band)
    floor = ps[len(ps) // 2] or 1e-12
    ratio = pk / floor
    # share of the signal's total energy that sits in the band (Parseval: total = n*sum(x^2))
    total = n * sum(v * v for v in xw)
    share = (2 * sum(ps) * (step / (fs / n)) / total) if total > 0 else 0.0
    snr = max(0.0, min(1.0, (math.log10(max(ratio, 1.0)) - 1.0) / 1.2))    # ratio 10 -> 0, ~160 -> 1
    conf = snr * (0.6 + 0.4 * min(1.0, share * 2))
    return (round(conf, 3), fpk)
