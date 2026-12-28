"""Device-local, bounded photo storage; the backend is the only writer."""
from __future__ import annotations

import copy
import io
import json
import os
import random
import re
import threading
import uuid
from pathlib import Path

MAX_PHOTOS = 60
MAX_WIDTH, MAX_HEIGHT = 1280, 800
MAX_UPLOAD = 2 * 1024 * 1024
MAX_STORED = 400 * 1024
DEFAULT_SETTINGS = {"enabled": False, "intervalSeconds": 15, "durationMinutes": 0, "shuffle": True}
ID_PATTERN = re.compile(r"[0-9a-f]{32}")


def validate_settings(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT_SETTINGS):
        raise ValueError("Invalid photo frame settings")
    for key in ("enabled", "shuffle"):
        if type(value[key]) is not bool:
            raise ValueError("Invalid " + key)
    for key, low, high in (("intervalSeconds", 5, 300), ("durationMinutes", 0, 1440)):
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise ValueError(f"{key} must be between {low} and {high}")
    return dict(value)


def compress_photo(raw):
    """Decode only bounded, browser-resized JPEGs and strip all metadata."""
    from PIL import Image, ImageOps
    if not raw or len(raw) > MAX_UPLOAD:
        raise ValueError("Invalid image size")
    try:
        with Image.open(io.BytesIO(raw), formats=["JPEG"]) as original:
            if original.width * original.height > 4_000_000 or max(original.size) > 4096:
                raise ValueError("Photo is too large; resize it in the browser first")
            image = ImageOps.exif_transpose(original).convert("RGB")
            image.thumbnail((MAX_WIDTH, MAX_HEIGHT), Image.Resampling.LANCZOS)
            for quality in (82, 74, 65, 55, 45, 35):
                buffer = io.BytesIO()
                image.save(buffer, "JPEG", quality=quality, optimize=True)
                if buffer.tell() <= MAX_STORED:
                    return buffer.getvalue()
            raise ValueError("Photo could not be compressed within the storage limit")
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid or unsupported image") from exc


def shuffled_cycle(ids, shuffle, previous=None):
    order = list(ids)
    if shuffle:
        random.shuffle(order)
        if len(order) > 1 and order[0] == previous:
            order[0], order[1] = order[1], order[0]
    return order


class PhotoStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.manifest = self.directory / "manifest.json"
        self._lock = threading.RLock()
        self._signature = None
        self._cached = {"settings": dict(DEFAULT_SETTINGS), "photos": [], "revision": ""}
        self._loaded = False

    def snapshot(self):
        # Stat only when unchanged; no persistent writes or image decoding.
        with self._lock:
            try:
                stat = self.manifest.stat()
                signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            except OSError:
                signature = None
            if self._loaded and signature == self._signature:
                return copy.deepcopy(self._cached)
            value = {"settings": dict(DEFAULT_SETTINGS), "photos": [], "revision": ""}
            if signature is not None:
                with self.manifest.open(encoding="utf-8") as file:
                    value = json.load(file)
                validate_settings(value["settings"])
                photos = value["photos"]
                if not isinstance(photos, list) or len(photos) > MAX_PHOTOS or not all(
                    isinstance(p, dict) and isinstance(p.get("id"), str) and ID_PATTERN.fullmatch(p["id"])
                    and isinstance(p.get("name"), str) and type(p.get("bytes")) is int for p in photos
                ):
                    raise ValueError("Invalid saved photo library")
            self._cached, self._signature, self._loaded = value, signature, True
            return copy.deepcopy(value)

    def _atomic(self, path, data):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = self.directory / (".tmp-" + uuid.uuid4().hex)
        try:
            with temporary.open("xb") as file:
                os.chmod(temporary, 0o600)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
            fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            temporary.unlink(missing_ok=True)

    def _commit(self, value):
        value["revision"] = uuid.uuid4().hex
        self._atomic(self.manifest, json.dumps(value, ensure_ascii=True, indent=2).encode())
        self._loaded = False
        return self.snapshot()

    def path_for(self, photo_id):
        if not isinstance(photo_id, str) or not ID_PATTERN.fullmatch(photo_id):
            raise ValueError("Invalid photo ID")
        return self.directory / (photo_id + ".jpg")

    def save_settings(self, settings):
        settings = validate_settings(settings)
        with self._lock:
            value = self.snapshot()
            if value["settings"] == settings:
                return value
            value["settings"] = settings
            return self._commit(value)

    def add(self, name, raw):
        with self._lock:
            value = self.snapshot()
            if len(value["photos"]) >= MAX_PHOTOS:
                raise ValueError("Photo library is full (60 photos)")
            # Remove abandoned image/temp files left by a power loss before upload.
            if self.directory.exists():
                keep = {p["id"] + ".jpg" for p in value["photos"]}
                for path in self.directory.iterdir():
                    if ((re.fullmatch(r"[0-9a-f]{32}\.jpg", path.name) and path.name not in keep)
                            or re.fullmatch(r"\.tmp-[0-9a-f]{32}", path.name)):
                        path.unlink(missing_ok=True)
            data = compress_photo(raw)
            photo_id = uuid.uuid4().hex
            path = self.path_for(photo_id)
            name = re.sub(r"[\x00-\x1f\x7f]", "", str(name)).replace("\\", "/").rsplit("/", 1)[-1].strip()[:180] or "Photo"
            self._atomic(path, data)
            value["photos"].append({"id": photo_id, "name": name, "bytes": len(data)})
            try:
                return self._commit(value)
            except Exception:
                # Do not remove a possibly committed photo after an I/O failure;
                # orphan cleanup on the next upload handles an incomplete commit.
                raise

    def remove(self, photo_id):
        path = self.path_for(photo_id)
        with self._lock:
            value = self.snapshot()
            if not any(p["id"] == photo_id for p in value["photos"]):
                raise ValueError("Photo not found")
            value["photos"] = [p for p in value["photos"] if p["id"] != photo_id]
            result = self._commit(value)
            path.unlink(missing_ok=True)
            return result
