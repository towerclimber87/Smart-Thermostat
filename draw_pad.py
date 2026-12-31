"""Bounded, volatile Draw Pad inbox and authenticated LAN delivery."""
from __future__ import annotations

import base64
import hashlib
import io
import re
import secrets
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from urllib import request

import photo_sync

APP_NAMES = ("drawPad", "storage", "games", "chores")
MAX_IMAGE = 512 * 1024
MAX_BODY = 720 * 1024
DURATION = 60
THUMBNAIL_SIZE = (256, 160)
SESSION_PATH = "/api/apps/draw-session"
RECEIVE_PATH = "/api/apps/draw-receive"


def locks(config):
    raw = config.get("appLocks") if isinstance(config, dict) else None
    return {name: isinstance(raw, dict) and raw.get(name) is True for name in APP_NAMES}


def validate_image(value):
    """Accept only small, static PNGs; bound decoded pixels before loading."""
    from PIL import Image
    if not isinstance(value, str) or len(value) > (MAX_IMAGE + 2) // 3 * 4:
        raise ValueError("Drawing exceeds size limit.")
    try:
        raw = base64.b64decode(value, validate=True)
        if not raw or len(raw) > MAX_IMAGE:
            raise ValueError()
        with Image.open(io.BytesIO(raw)) as img:
            if (img.format != "PNG" or not 1 <= img.width <= 1280 or
                    not 1 <= img.height <= 800 or getattr(img, "n_frames", 1) != 1):
                raise ValueError()
            img.verify()
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
    except Exception as exc:
        raise ValueError("Invalid drawing image.") from exc
    return value


class Inbox:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.RLock()
        self.items = deque(maxlen=10)
        self.seen = deque(maxlen=128)
        self.instance = secrets.token_hex(16)
        self.last_send = float("-inf")
        self.sending = False
        self.delivery = None

    def accept(self, drawing_id, image, *, validated=False):
        if not isinstance(drawing_id, str) or not re.fullmatch(r"[a-f0-9]{32}", drawing_id):
            raise ValueError("Invalid drawing ID.")
        image = image if validated else validate_image(image)
        with self.lock:
            if drawing_id in self.seen:
                return False
            self.seen.append(drawing_id)
            self.items.appendleft({"id": drawing_id, "image": image, "at": self.clock()})
            return True

    def begin_send(self, image):
        image = validate_image(image)
        with self.lock:
            if self.sending or self.clock() - self.last_send < 3:
                raise ValueError("Please wait for the previous drawing to finish sending.")
            drawing_id = secrets.token_hex(16)
            self.sending = True
            self.last_send = self.clock()
            self.delivery = {"id": drawing_id, "pending": True}
            self.accept(drawing_id, image, validated=True)
            return drawing_id

    def finish_send(self, drawing_id, delivered, total):
        with self.lock:
            self.sending = False
            self.delivery = {"id": drawing_id, "pending": False, "delivered": delivered, "total": total}

    def status(self):
        with self.lock:
            latest = self.items[0] if self.items else None
            return {"ok": True, "instance": self.instance,
                    "ids": [item["id"] for item in self.items],
                    "remaining": max(0, DURATION - (self.clock() - latest["at"])) if latest else 0,
                    "delivery": self.delivery}

    def gallery(self):
        """One consistent, newest-first RAM snapshot of up to ten thumbnails."""
        from PIL import Image
        with self.lock:
            items = list(self.items)
            instance = self.instance
        previews = []
        for item in items:
            with self.lock:
                thumbnail = item.get("thumbnail")
            if thumbnail is None:
                try:
                    with Image.open(io.BytesIO(base64.b64decode(item["image"]))) as image:
                        image = image.convert("RGB")
                        image.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
                        output = io.BytesIO()
                        image.save(output, "PNG", compress_level=3)
                    thumbnail = base64.b64encode(output.getvalue()).decode("ascii")
                    with self.lock:
                        # Cache in the item itself; deque eviction also evicts
                        # its preview. No filesystem paths and no disk writes.
                        item["thumbnail"] = thumbnail
                except (ValueError,OSError):
                    thumbnail = ""
            previews.append({"id":item["id"], "thumbnail":thumbnail})
        return {"ok":True,"instance":instance,"ids":[item["id"] for item in items],
                "items":previews}

    def image(self, drawing_id):
        with self.lock:
            return next((item["image"] for item in self.items if item["id"] == drawing_id), None)


def deliver(peer, pin, drawing_id, image):
    token, key = photo_sync.open_session(peer, pin, path=SESSION_PATH)
    body = photo_sync.seal(key, {"id": drawing_id, "image": image}, b":draw-request")
    opener = request.build_opener(request.ProxyHandler({}), photo_sync.NoRedirect())
    req = request.Request(photo_sync._peer_address(peer) + RECEIVE_PATH, data=body,
                          headers={"Content-Type": "application/octet-stream",
                                   "X-IHA-Draw-Session": token}, method="POST")
    with opener.open(req, timeout=5) as response:
        result = photo_sync.unseal(key, response.read(4097),
                                  b":draw-response:" + hashlib.sha256(body).digest())
    return result.get("ok") is True


def broadcast(inbox, drawing_id, image, pin, discover):
    delivered = total = 0
    try:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="draw-discovery") as pool:
            mdns = pool.submit(photo_sync.mdns_peers)
            try:
                house = discover()
            except OSError:
                house = []
            peers = photo_sync.merge_peers(house, mdns.result())[:64]
        total = len(peers)
        def attempt(peer):
            try:
                return deliver(peer, pin, drawing_id, image)
            except Exception:
                return False
        if peers:
            with ThreadPoolExecutor(max_workers=4, thread_name_prefix="draw-peer") as pool:
                delivered = sum(pool.map(attempt, peers))
    finally:
        inbox.finish_send(drawing_id, delivered, total)
