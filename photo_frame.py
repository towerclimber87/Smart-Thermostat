"""Bounded, device-local photo library shared by the backend and SMB importer."""
from __future__ import annotations

import copy
import fcntl
import hashlib
import io
import json
import os
import random
import re
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

PHOTO_FRAME_BRIGHTNESS_CAP = 35
MAX_PHOTOS = 60
MAX_WIDTH, MAX_HEIGHT = 1280, 800
MAX_UPLOAD = 2 * 1024 * 1024
MAX_IMPORT = 16 * 1024 * 1024
MAX_STORED = 400 * 1024
MAX_SYNC_TOMBSTONES = 20000
DEFAULT_SETTINGS = {"enabled": False, "intervalSeconds": 15, "durationMinutes": 0, "shuffle": True,
                    "networkShareEnabled": False, "syncEnabled": False, "replaceAutoSleep": False, "autoSleepGallery": "photos", "persistentGallery": False}
OPTIONAL_SETTINGS = {"networkShareEnabled", "syncEnabled", "replaceAutoSleep", "autoSleepGallery", "persistentGallery"}
ID_PATTERN = re.compile(r"[0-9a-f]{32}")


def validate_settings(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULT_SETTINGS) or set(DEFAULT_SETTINGS) - OPTIONAL_SETTINGS - set(value):
        raise ValueError("Invalid photo frame settings")
    result = {**DEFAULT_SETTINGS, **value}
    for key in ("enabled", "shuffle", "networkShareEnabled", "syncEnabled", "replaceAutoSleep", "persistentGallery"):
        if type(result[key]) is not bool:
            raise ValueError("Invalid " + key)
    if result["autoSleepGallery"] not in ("photos", "artwork"):
        raise ValueError("Invalid auto sleep gallery")
    for key, low, high in (("intervalSeconds", 5, 300), ("durationMinutes", 0, 1440)):
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f"{key} must be between {low} and {high}")
    return result


def _encode_jpeg(image):
    from PIL import Image
    image.thumbnail((MAX_WIDTH, MAX_HEIGHT), Image.Resampling.LANCZOS)
    for quality in (82, 74, 65, 55, 45, 35):
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=quality, optimize=True)
        if buffer.tell() <= MAX_STORED:
            return buffer.getvalue()
    raise ValueError("Photo could not be compressed within the storage limit")


def compress_photo(raw, *, original_file=False):
    """Browser uploads stay small; network originals have a separate bounded decoder."""
    from PIL import Image, ImageOps
    limit = MAX_IMPORT if original_file else MAX_UPLOAD
    if not raw or len(raw) > limit:
        raise ValueError("Photo exceeds the input size limit")
    formats = ["JPEG", "PNG", "WEBP"] if original_file else ["JPEG"]
    try:
        with Image.open(io.BytesIO(raw), formats=formats) as original:
            jpeg = original.format == "JPEG"
            pixels = 32_000_000 if jpeg and original_file else 16_000_000 if original_file else 4_000_000
            dimension = 10000 if original_file else 4096
            if original.width * original.height > pixels or max(original.size) > dimension:
                raise ValueError("Photo dimensions exceed the safe import limit; resize first")
            if original_file and jpeg:
                # Ask libjpeg to decode at a smaller resolution rather than
                # materializing a full 32 MP image on a Pi 3.
                original.draft("RGB", (MAX_WIDTH, MAX_WIDTH))
            image = ImageOps.exif_transpose(original)
            image.thumbnail((MAX_WIDTH, MAX_HEIGHT), Image.Resampling.LANCZOS)
            return _encode_jpeg(image.convert("RGB"))
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid or unsupported photo (use JPEG, PNG or WebP)") from exc


def validate_encoded(data):
    from PIL import Image
    if not data or len(data) > MAX_STORED:
        raise ValueError("Invalid compressed photo size")
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
            if image.width > MAX_WIDTH or image.height > MAX_HEIGHT:
                raise ValueError("Invalid compressed photo dimensions")
            image.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid compressed photo") from exc


def safe_name(name):
    return re.sub(r"[\x00-\x1f\x7f]", "", str(name)).replace("\\", "/").rsplit("/", 1)[-1].strip()[:180] or "Photo"


def valid_id(value):
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def shuffled_cycle(ids, shuffle, previous=None):
    order = list(ids)
    if shuffle:
        random.shuffle(order)
        if len(order) > 1 and order[0] == previous:
            order[0], order[1] = order[1], order[0]
    return order


class PhotoStore:
    def __init__(self, directory, *, parent=None):
        self.directory = Path(directory)
        self.parent = parent
        self._artwork = None
        self.manifest = self.directory / "manifest.json"
        self._lock = threading.RLock()
        self._signature = None
        self._cached = self._empty()
        self._loaded = False

    @property
    def artwork(self):
        if self.parent is not None:
            raise ValueError("Nested gallery")
        with self._lock:
            if self._artwork is None:
                self._artwork = PhotoStore(self.directory / "artwork", parent=self)
            return self._artwork

    def gallery(self, name):
        if name == "photos":
            return self
        if name == "artwork":
            return self.artwork
        raise ValueError("Invalid gallery")

    def _with_settings(self, value):
        result = copy.deepcopy(value)
        if self.parent is not None:
            result["settings"] = self.parent.snapshot()["settings"]
        return result

    @staticmethod
    def _empty():
        return {"settings": dict(DEFAULT_SETTINGS), "photos": [], "deleted": [], "revision": ""}

    @contextmanager
    def _mutating(self):
        # The SMB worker is a separate low-priority process. All writers take
        # this same flock; readers use the atomically replaced manifest.
        with self._lock:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.directory / ".library.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def snapshot(self):
        with self._lock:
            try:
                stat = self.manifest.stat()
                signature = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            except OSError:
                signature = None
            if self._loaded and signature == self._signature:
                return self._with_settings(self._cached)
            value = self._empty()
            if signature is not None:
                with self.manifest.open(encoding="utf-8") as file:
                    value = json.load(file)
                value["settings"] = validate_settings(value["settings"])
                value.setdefault("deleted", [])
                photos = value["photos"]
                if not isinstance(photos, list) or len(photos) > MAX_PHOTOS or not all(
                    isinstance(p, dict) and valid_id(p.get("id")) and isinstance(p.get("name"), str)
                    and type(p.get("bytes")) is int and 0 < p["bytes"] <= MAX_STORED for p in photos
                ):
                    raise ValueError("Invalid saved photo library")
                if not isinstance(value["deleted"], list) or not all(valid_id(p) for p in value["deleted"]):
                    raise ValueError("Invalid saved photo deletion log")
            self._cached, self._signature, self._loaded = value, signature, True
            return self._with_settings(value)

    def _atomic(self, path, data):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = path.parent / (".tmp-" + uuid.uuid4().hex)
        try:
            with temporary.open("xb") as file:
                os.chmod(temporary, 0o600)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
            fd = os.open(path.parent, os.O_RDONLY)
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
        if not valid_id(photo_id):
            raise ValueError("Invalid photo ID")
        legacy = self.directory / (photo_id + ".jpg")
        if self.parent is not None or legacy.exists():
            return legacy
        return self.directory / "photos" / legacy.name

    def save_settings(self, settings):
        with self._mutating():
            value = self.snapshot()
            if not isinstance(settings, dict):
                raise ValueError("Invalid photo frame settings")
            # Older clients can still save their original settings
            # without accidentally changing new optional local preferences.
            settings = validate_settings({**{k: value["settings"][k] for k in OPTIONAL_SETTINGS}, **settings})
            if value["settings"] == settings:
                return value
            value["settings"] = settings
            return self._commit(value)

    def _cleanup_orphans(self, value):
        keep = {p["id"] + ".jpg" for p in value["photos"]}
        paths = list(self.directory.iterdir())
        if self.parent is None and (self.directory / "photos").is_dir():
            paths.extend((self.directory / "photos").iterdir())
        for path in paths:
            if ((re.fullmatch(r"[0-9a-f]{32}\.jpg", path.name) and path.name not in keep)
                    or re.fullmatch(r"\.tmp-[0-9a-f]{32}", path.name)):
                path.unlink(missing_ok=True)

    def _append(self, value, photo_id, name, data):
        if len(value["photos"]) >= MAX_PHOTOS:
            raise ValueError("Photo library is full (60 photos)")
        self._cleanup_orphans(value)
        self._atomic(self.path_for(photo_id), data)
        value["photos"].append({"id": photo_id, "name": safe_name(name), "bytes": len(data),
                                "sha256": hashlib.sha256(data).hexdigest()})
        return self._commit(value)

    def add(self, name, raw, *, original_file=False):
        # Compress outside the process-wide lock so concurrent thermostat
        # settings reads/writes do not wait for image decoding.
        if len(self.snapshot()["photos"]) >= MAX_PHOTOS:
            raise ValueError("Photo library is full (60 photos)")
        data = compress_photo(raw, original_file=original_file)
        with self._mutating():
            value = self.snapshot()
            if original_file and not (value["settings"]["enabled"] and value["settings"]["networkShareEnabled"]):
                raise ValueError("Network Photo Sharing is disabled")
            return self._append(value, uuid.uuid4().hex, name, data)

    def seed_artwork(self, folder):
        # Keep legacy manifests and IDs intact. Move legacy image files only
        # when the new location is empty; path_for supports both during upgrades.
        with self._mutating():
            photos_dir = self.directory / "photos"
            photos_dir.mkdir(mode=0o700, exist_ok=True)
            for photo in self.snapshot()["photos"]:
                old = self.directory / (photo["id"] + ".jpg")
                new = photos_dir / old.name
                if old.is_file() and not new.exists():
                    os.replace(old, new)
        art = self.artwork
        marker = art.directory / ".bundled-v1"
        if marker.exists():
            return
        with art._mutating():
            if marker.exists():
                return
            value = art.snapshot()
            for path in sorted(Path(folder).glob("*.jpg")):
                data = compress_photo(path.read_bytes(), original_file=True)
                photo_id = hashlib.sha256(b"IHA-bundled-artwork-v1:" + path.name.encode()).hexdigest()[:32]
                if photo_id in value["deleted"] or any(p["id"] == photo_id for p in value["photos"]):
                    continue
                if len(value["photos"]) >= MAX_PHOTOS:
                    break
                value = art._append(value, photo_id, path.name, data)
            art._atomic(marker, b"1")

    def add_synced(self, photo_id, name, data, expected_hash):
        if not valid_id(photo_id) or hashlib.sha256(data).hexdigest() != expected_hash:
            raise ValueError("Photo sync integrity check failed")
        validate_encoded(data)
        with self._mutating():
            value = self.snapshot()
            if not (value["settings"]["enabled"] and value["settings"]["syncEnabled"]):
                raise ValueError("Photo sync is disabled")
            if photo_id in value["deleted"] or any(p["id"] == photo_id for p in value["photos"]):
                return value
            return self._append(value, photo_id, name, data)

    def remove(self, photo_id, *, from_share=False):
        path = self.path_for(photo_id)
        with self._mutating():
            value = self.snapshot()
            if from_share and not (value["settings"]["enabled"] and value["settings"]["networkShareEnabled"]):
                raise ValueError("Network Photo Sharing is disabled")
            if not any(p["id"] == photo_id for p in value["photos"]):
                raise ValueError("Photo not found")
            value["photos"] = [p for p in value["photos"] if p["id"] != photo_id]
            value["deleted"] = sorted(set(value["deleted"]) | {photo_id})
            result = self._commit(value)
            path.unlink(missing_ok=True)
            return result

    def apply_deletions(self, ids):
        if not isinstance(ids, list) or len(ids) > MAX_SYNC_TOMBSTONES or not all(valid_id(i) for i in ids):
            raise ValueError("Invalid photo sync deletion log")
        with self._mutating():
            value = self.snapshot()
            if not (value["settings"]["enabled"] and value["settings"]["syncEnabled"]):
                raise ValueError("Photo sync is disabled")
            removed = set(ids) - set(value["deleted"])
            if not removed:
                return value
            value["deleted"] = sorted(set(value["deleted"]) | removed)
            value["photos"] = [p for p in value["photos"] if p["id"] not in removed]
            result = self._commit(value)
            for photo_id in removed:
                self.path_for(photo_id).unlink(missing_ok=True)
            return result

    def sync_key(self):
        path = self.directory / ".sync-key"
        try:
            key = path.read_bytes()
            if len(key) != 32:
                raise ValueError("Invalid saved photo sync group key")
            return key
        except FileNotFoundError:
            return None

    def save_sync_key(self, secret):
        if not isinstance(secret, str) or len(secret)>256 or (secret and len(secret)<20):
            raise ValueError("Use a shared Photo Sync key of at least 20 characters, or clear the key to stop syncing.")
        with self._mutating():
            path = self.directory / ".sync-key"
            if not secret:
                path.unlink(missing_ok=True)
            else:
                key = hashlib.scrypt(secret.encode(),salt=b"IHA-Photo-Sync-Group-v1",n=16384,r=8,p=1,dklen=32)
                self._atomic(path,key)

    def sync_manifest(self):
        with self._mutating():
            value = self.snapshot()
            if len(value["deleted"]) > MAX_SYNC_TOMBSTONES:
                raise ValueError("Photo deletion log exceeds sync limit")
            changed = False
            entries = []
            for photo in value["photos"]:
                path = self.path_for(photo["id"])
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                if not 0 < size <= MAX_STORED or size != photo["bytes"]:
                    continue
                if not re.fullmatch(r"[a-f0-9]{64}", str(photo.get("sha256") or "")):
                    photo["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
                    changed = True
                entries.append({"id": photo["id"], "name": safe_name(photo["name"]), "bytes": size,
                                "sha256": photo["sha256"]})
            if changed:
                self._commit(value)
            return {"photos": entries, "deleted": value["deleted"]}
