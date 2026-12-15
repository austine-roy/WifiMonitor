"""Resident photos – so new and agency staff recognise who they are caring for.

Personal data, handled accordingly:
  * stored next to the database (data/photos, owner-only), never under the public web folder;
  * served only to signed-in staff (/api/rooms/{id}/photo), never to families or the public;
  * tied to the current stay: the file name carries the residency start, so a new resident never inherits a photo;
  * small JPEG only (resized on the device before upload), checked by its magic bytes and size;
  * uploads/removals are audited; on move-out the photo goes into the archive and is deleted.
"""
from __future__ import annotations

import base64
import os

MAX_BYTES = 300_000


def _dir(cfg) -> str:
    d = os.path.join(os.path.dirname(os.path.abspath(cfg.database)), "photos")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def path(hub, room_id: str) -> str:
    stay = int(hub.store.room_since.get(room_id, 0) or 0)
    return os.path.join(_dir(hub.cfg), f"{room_id}_{stay}.jpg")


def get(hub, room_id: str) -> bytes | None:
    p = path(hub, room_id)
    if not os.path.isfile(p):
        return None
    with open(p, "rb") as f:
        return f.read()


def version(hub, room_id: str) -> int | None:
    p = path(hub, room_id)
    return int(os.path.getmtime(p)) if os.path.isfile(p) else None


def save(hub, room_id: str, b64: str) -> int:
    try:
        raw = base64.b64decode(b64.split(",", 1)[-1], validate=True)
    except (ValueError, TypeError):
        raise ValueError("not a valid image")
    if not raw.startswith(b"\xff\xd8\xff") or not raw.rstrip(b"\x00").endswith(b"\xff\xd9"):
        raise ValueError("photo must be a JPEG image")
    if len(raw) > MAX_BYTES:
        raise ValueError("photo is too large (max 300 kB) – it is resized automatically in the app")
    p = path(hub, room_id)
    tmp = p + ".part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    os.replace(tmp, p)
    return len(raw)


def delete(hub, room_id: str) -> bool:
    p = path(hub, room_id)
    if os.path.isfile(p):
        os.unlink(p)
        return True
    return False
