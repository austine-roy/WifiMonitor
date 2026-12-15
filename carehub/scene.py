"""Live room scene: room layout (objects) + where each person is and in what posture.

Positions come from the best source available, and every person carries `estimated`:
  * `sensor`   – a device reported a position (mmWave radar via HTTP push, RuView pose with a position)
  * `inferred` – CareHub derives it from state: asleep -> lying in bed, fall -> on the floor, moving ->
                 walking between places in the room, sitting still -> chair. A single WiFi link cannot
                 localise a person, so these are honest *estimates* and the UI labels them so.

Layout units are metres. Plan origin = back-left corner; x to the right (width), y towards the door (depth).
Objects: {id, type, x, y (centre), w (along x), d (along y), rot (deg, 0/90/180/270), h?, z?}
"""
from __future__ import annotations

import copy
import math
import time

OBJECT_TYPES = {
    #            default h, base z, label
    "bed":       (0.55, 0.0, "Bed"),
    "bedside":   (0.60, 0.0, "Bedside table"),
    "chair":     (0.90, 0.0, "Chair"),
    "sofa":      (0.80, 0.0, "Sofa"),
    "table":     (0.75, 0.0, "Table"),
    "wardrobe":  (2.00, 0.0, "Wardrobe"),
    "bathroom":  (2.40, 0.0, "Bathroom"),
    "door":      (2.05, 0.0, "Door"),
    "window":    (1.20, 0.90, "Window"),
    "tv":        (0.60, 1.10, "TV"),
    "wheelchair": (0.95, 0.0, "Wheelchair"),
    "commode":   (0.50, 0.0, "Commode"),
    "sensor":    (0.08, 1.30, "WiFi sensor"),
    "router":    (0.10, 2.20, "WiFi router / AP"),
    "radar":     (0.06, 1.60, "mmWave radar"),
}
# furniture you can't walk through (used for zones and client path-finding)
SOLID = {"bed", "bedside", "table", "wardrobe", "sofa", "commode", "tv"}
SEAT = {"chair", "sofa", "wheelchair", "commode"}
POSTURES = ("standing", "walking", "sitting", "lying", "fallen")


def default_layout() -> dict:
    """A typical single care-home room, 4.0 m x 3.6 m with an en-suite bathroom."""
    return {
        "width": 4.0, "depth": 3.6, "height": 2.6,
        "objects": [
            {"id": "bed", "type": "bed", "x": 0.85, "y": 1.35, "w": 1.0, "d": 2.05, "rot": 0},
            {"id": "bedside", "type": "bedside", "x": 1.65, "y": 0.3, "w": 0.45, "d": 0.4, "rot": 0},
            {"id": "wardrobe", "type": "wardrobe", "x": 2.35, "y": 0.32, "w": 1.0, "d": 0.6, "rot": 0},
            {"id": "bathroom", "type": "bathroom", "x": 3.45, "y": 0.85, "w": 1.1, "d": 1.7, "rot": 0},
            {"id": "chair", "type": "chair", "x": 2.3, "y": 2.55, "w": 0.6, "d": 0.6, "rot": 270},
            {"id": "table", "type": "table", "x": 1.75, "y": 3.2, "w": 0.8, "d": 0.5, "rot": 0},
            {"id": "door", "type": "door", "x": 3.4, "y": 3.58, "w": 0.95, "d": 0.06, "rot": 0},
            {"id": "window", "type": "window", "x": 0.02, "y": 2.75, "w": 1.0, "d": 0.04, "rot": 90},
            {"id": "sensor", "type": "sensor", "x": 0.28, "y": 0.04, "w": 0.1, "d": 0.06, "rot": 0},
            {"id": "router", "type": "router", "x": 3.0, "y": 3.55, "w": 0.25, "d": 0.12, "rot": 0},
        ],
    }


def validate_layout(lay: dict) -> dict:
    """Clamp and clean a layout from the editor. Raises ValueError on nonsense."""
    if not isinstance(lay, dict):
        raise ValueError("layout must be an object")
    out = {"width": float(lay.get("width", 4.0)), "depth": float(lay.get("depth", 3.6)),
           "height": float(lay.get("height", 2.6)), "objects": []}
    if not (1.5 <= out["width"] <= 20 and 1.5 <= out["depth"] <= 20 and 2 <= out["height"] <= 5):
        raise ValueError("room size must be 1.5-20 m (height 2-5 m)")
    seen = set()
    for i, o in enumerate(lay.get("objects", [])[:60]):
        t = o.get("type")
        if t not in OBJECT_TYPES:
            raise ValueError(f"unknown object type '{t}'")
        oid = str(o.get("id") or f"{t}{i}")[:24]
        while oid in seen:
            oid += "_"
        seen.add(oid)
        w, d = max(0.03, min(10, float(o.get("w", 0.5)))), max(0.03, min(10, float(o.get("d", 0.5))))
        obj = {"id": oid, "type": t, "w": round(w, 2), "d": round(d, 2),
               "x": round(max(0, min(out["width"], float(o.get("x", 1)))), 2),
               "y": round(max(0, min(out["depth"], float(o.get("y", 1)))), 2),
               "rot": int(round(float(o.get("rot", 0)) / 90) * 90) % 360}
        for k in ("h", "z"):
            if o.get(k) is not None:
                obj[k] = round(max(0, min(5, float(o[k]))), 2)
        if o.get("label"):
            obj["label"] = str(o["label"])[:30]
        out["objects"].append(obj)
    return out


def _find(lay: dict, t: str) -> dict | None:
    return next((o for o in lay["objects"] if o["type"] == t), None)


def _bed_pose(bed: dict) -> tuple[float, float, float]:
    """Centre of the mattress and heading (radians) pointing from feet to head (head at the bed's 'top' end)."""
    rot = math.radians(bed.get("rot", 0))
    long_along_y = bed["d"] >= bed["w"]
    base = -math.pi / 2 if long_along_y else math.pi        # head towards -y (or -x) before rotation
    return bed["x"], bed["y"], base + rot


def anchors(lay: dict) -> dict:
    """Named places a person can be in the room (metres)."""
    a = {}
    W, D = lay["width"], lay["depth"]
    for o in lay["objects"]:
        t = o["type"]
        if t in ("chair", "sofa", "wheelchair", "commode"):
            a.setdefault("chair", (o["x"], o["y"], math.radians(o.get("rot", 0)) + math.pi / 2))
        elif t == "bed":
            a["bed"] = _bed_pose(o)
            # standing spot beside the bed, on the side facing the room centre
            side = 1 if o["x"] < W / 2 else -1
            half_x = (o["w"] if o.get("rot", 0) % 180 == 0 else o["d"]) / 2
            a["bedside"] = (min(max(o["x"] + side * (half_x + 0.35), 0.3), W - 0.3), o["y"] + 0.3,
                            0.0 if side > 0 else math.pi)
        elif t == "door":
            a["door"] = (min(max(o["x"], 0.4), W - 0.4), min(max(o["y"] - 0.55, 0.4), D - 0.4), -math.pi / 2)
        elif t == "bathroom":
            a["bathroom"] = (o["x"], o["y"], 0.0)
        elif t == "wardrobe":
            a["wardrobe"] = (o["x"], min(o["y"] + o["d"] / 2 + 0.45, D - 0.3), -math.pi / 2)
        elif t == "table":
            a.setdefault("table", (o["x"], max(o["y"] - o["d"] / 2 - 0.4, 0.3), math.pi / 2))
    a.setdefault("centre", (W / 2, D / 2, 0.0))
    return a


def footprint_contains(o: dict, x: float, y: float, margin: float = 0.0) -> bool:
    a = -math.radians(o.get("rot", 0))
    dx, dy = x - o["x"], y - o["y"]
    lx, ly = dx * math.cos(a) - dy * math.sin(a), dx * math.sin(a) + dy * math.cos(a)
    return abs(lx) <= o["w"] / 2 + margin and abs(ly) <= o["d"] / 2 + margin


def zone_of(lay: dict, x: float, y: float) -> str:
    """bed | chair | bathroom | room – the place a position belongs to."""
    for t, name, m in (("bed", "bed", 0.15), ("bathroom", "bathroom", 0.0)):
        for o in lay["objects"]:
            if o["type"] == t and footprint_contains(o, x, y, m):
                return name
    for o in lay["objects"]:
        if o["type"] in SEAT and footprint_contains(o, x, y, 0.2):
            return "chair"
    return "room"


def radar_to_room(lay: dict, targets: list[dict]) -> list[dict]:
    """Convert LD2450-style targets (mm, sensor frame: x lateral, y forward) into room metres.

    The radar's pose is the layout object of type "radar": x/y = where it hangs, rot = direction it faces
    (0 = facing +y, i.e. mounted on the back wall looking into the room). `mirror: true` flips left/right."""
    r = next((o for o in lay["objects"] if o["type"] == "radar"), None)
    if not r:
        return []
    a = math.radians(r.get("rot", 0))
    sign = -1 if r.get("mirror") else 1
    out = []
    for t in targets[:6]:
        try:
            lx, ly = sign * float(t["x"]) / 1000.0, float(t["y"]) / 1000.0
        except (KeyError, TypeError, ValueError):
            continue
        if lx == 0 and ly == 0:
            continue                                  # empty slot
        x = r["x"] + lx * math.cos(a) - ly * math.sin(a)
        y = r["y"] + lx * math.sin(a) + ly * math.cos(a)
        if -0.3 <= x <= lay["width"] + 0.3 and -0.3 <= y <= lay["depth"] + 0.3:   # ignore reflections through walls
            out.append({"x": round(min(max(x, 0.05), lay["width"] - 0.05), 3),
                        "y": round(min(max(y, 0.05), lay["depth"] - 0.05), 3),
                        "speed": abs(float(t.get("speed", 0) or 0))})
    return out


class SceneTracker:
    """Keeps a short memory per room so estimated people move plausibly (falls stay where they happened)."""

    def __init__(self):
        self.mem: dict[str, dict] = {}

    def update(self, room, st, reading: dict, active_alerts: list[dict]) -> dict:
        lay = room.layout or default_layout()
        anc = anchors(lay)
        m = self.mem.setdefault(room.id, {"pos": anc.get("bedside", anc["centre"]), "posture": "standing",
                                          "since": time.time(), "fall_pos": None})
        now = time.time()
        persons: list[dict] = []
        kinds = {a["kind"] for a in active_alerts}
        sev = "critical" if any(a["severity"] == "critical" for a in active_alerts) else \
              "warning" if active_alerts else "ok"
        hr, br = reading.get("heart_bpm"), reading.get("breathing_bpm")
        common = {"heart_bpm": hr, "breathing_bpm": br, "level": sev}

        # 1) positions reported by a device (radar / RuView pose)
        raw = reading.get("persons_raw") or []
        located = [p for p in raw if isinstance(p, dict) and p.get("x") is not None and p.get("y") is not None]
        if located:
            fallen_now = bool({a["kind"] for a in active_alerts} & {"fall", "suspected_fall", "fall_no_movement"})
            prev = m.get("tracks", {})
            tracks = {}
            for i, p in enumerate(located[:6]):
                x, y = float(p["x"]), float(p["y"])
                # heading from movement since the last update (nearest previous track)
                near = min(prev.values(), key=lambda q: (q[0] - x) ** 2 + (q[1] - y) ** 2, default=None)
                heading = p.get("heading")
                if heading is None and near and math.hypot(x - near[0], y - near[1]) > 0.05:
                    heading = math.atan2(y - near[1], x - near[0])
                elif heading is None:
                    heading = near[2] if near else 0.0
                zone = zone_of(lay, x, y)
                speed = p.get("speed") or 0
                if p.get("posture") in POSTURES:
                    posture = p["posture"]
                elif i == 0 and fallen_now:
                    posture = "fallen"
                elif zone == "bed" and (st.sleeping or speed < 5):
                    posture = "lying"
                elif zone == "chair" and speed < 10:
                    posture = "sitting"
                else:
                    posture = "walking" if speed >= 15 or (reading.get("motion") or 0) > 25 else "standing"
                if posture == "lying" and "bed" in anc:
                    heading = anc["bed"][2]
                tracks[f"p{i}"] = (x, y, heading)
                persons.append({"id": f"p{i}", "x": x, "y": y, "heading": heading, "posture": posture, "zone": zone,
                                "estimated": "sensor", "keypoints": p.get("keypoints"),
                                **(common if i == 0 else {"level": "ok", "label": "2nd person"})})
            m["tracks"] = tracks
            m["pos"] = (persons[0]["x"], persons[0]["y"], persons[0]["heading"])
            m["posture"] = persons[0]["posture"]
            return {"layout": lay, "persons": persons, "anchors": anc, "presence": True}

        online, present = reading.get("online"), reading.get("present")
        motion = reading.get("motion") or 0.0
        fallen = bool(kinds & {"fall", "suspected_fall", "fall_no_movement"})

        if not online:
            return {"layout": lay, "persons": [], "anchors": anc, "presence": None, "offline": True}

        if fallen:
            if not m["fall_pos"]:
                if m["posture"] in ("walking", "standing"):
                    px, py, ph = m["pos"]                  # where they were walking
                    m["fall_pos"] = (px, py, ph + 0.4)
                else:
                    # most falls happen getting in/out of bed: on the floor alongside the bed
                    bx, by, bh = anc.get("bed", anc["centre"])
                    sx, sy, _ = anc.get("bedside", anc["centre"])
                    m["fall_pos"] = (sx + (0.1 if sx > bx else -0.1), by + 0.15, bh + 0.25)
            x, y, h = m["fall_pos"]
            persons.append({"id": "p0", "x": x, "y": y, "heading": h, "posture": "fallen", "estimated": "inferred",
                            "zone": zone_of(lay, x, y), **common})
        else:
            m["fall_pos"] = None
            if present is False:
                m["posture"] = "away"
                return {"layout": lay, "persons": [], "anchors": anc, "presence": False}
            if present is None and motion < 5 and br is None:
                return {"layout": lay, "persons": [], "anchors": anc, "presence": None}
            if st.sleeping or (m["posture"] == "lying" and motion < 8):
                posture, (x, y, h) = "lying", anc.get("bed", anc["centre"])
            elif motion >= 25 or (m["posture"] == "walking" and motion >= 12):
                posture, (x, y, h) = "walking", m["pos"]
            elif motion >= 8 and m["posture"] == "lying":
                posture, (x, y, h) = "sitting", (*anc.get("bedside", anc["centre"])[:2], 0.0)   # sitting up / on bed edge
            else:
                posture, (x, y, h) = "sitting", anc.get("chair", anc["centre"])
            if posture != m["posture"]:
                m["since"] = now
            m["posture"], m["pos"] = posture, (x, y, h)
            persons.append({"id": "p0", "x": x, "y": y, "heading": h, "posture": posture, "estimated": "inferred",
                            "zone": "room" if posture == "walking" else zone_of(lay, x, y),
                            "keypoints": (raw[0].get("keypoints") if raw else None), **common})

        if (reading.get("person_count") or 0) > 1:
            dx, dy, dh = anc.get("door", anc["centre"])
            persons.append({"id": "p1", "x": dx - 0.4, "y": dy, "heading": dh, "posture": "standing",
                            "estimated": "inferred", "level": "ok", "label": "visitor / staff"})
        return {"layout": lay, "persons": persons, "anchors": anc, "presence": True}


def public_layout(lay: dict) -> dict:
    return copy.deepcopy(lay)
