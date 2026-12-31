"""Opt-in peer-to-peer photo synchronization; private images never travel in plaintext."""
from __future__ import annotations
import base64
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import subprocess
import threading
import time
from urllib import error, request
from photo_frame import MAX_PHOTOS, MAX_STORED, MAX_SYNC_TOMBSTONES, valid_id

MAX_MESSAGE = 2 * 1024 * 1024
CONTEXT = b"IHA thermostat photo sync v1"
LAN_RANGES = tuple(ipaddress.ip_network(s) for s in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))


def lan_ip(value):
    try:
        ip = ipaddress.ip_address(value)
        return ip.version == 4 and any(ip in net for net in LAN_RANGES)
    except (ValueError, TypeError):
        return False


def mdns_peers():
    """Use the panel's existing Avahi advertisement as a second discovery path.
    Ignore advertisements originating on this device and accept only RFC1918 IPv4.
    The encrypted photo protocol still authenticates every remote endpoint.
    """
    try:
        result = subprocess.run(["avahi-browse", "--resolve", "--terminate", "--parsable",
                                 "--ignore-local", "_iha-thermostat._tcp"],
                                capture_output=True, text=True, timeout=4, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    peers = {}
    for line in result.stdout.splitlines():
        fields = line.split(";")
        if len(fields) < 9 or fields[0] != "=" or fields[2] != "IPv4" or fields[4] != "_iha-thermostat._tcp":
            continue
        ip = fields[7]
        try:
            port = int(fields[8])
        except ValueError:
            continue
        if lan_ip(ip) and 1 <= port <= 65535:
            peers[(ip, port)] = {"host": ip, "port": port, "name": fields[3][:64]}
    return list(peers.values())


def merge_peers(*groups):
    peers = {}
    for group in groups:
        for peer in group:
            ip, port = peer.get("host"), peer.get("port")
            if lan_ip(ip) and type(port) is int and 1 <= port <= 65535:
                peers.setdefault((ip, port), peer)
    return list(peers.values())


class PeerSyncDisabled(ValueError):
    pass


class PeerClockError(ValueError):
    pass


# Automatic mode uses the existing Settings PIN as the trust credential, not
# a separate group secret or HA token. Ephemeral X25519 prevents passive LAN
# capture of PINs or photos. The PIN is short: this is a trusted-LAN exchange,
# not a public-network PAKE or a general-purpose internet sharing protocol.
SESSION_PATH = "/api/photo-sync/session"
_SESSION_TTL = 600.0
_SESSION_MAX = 64
_SESSIONS = {}
_ATTEMPTS = {}
_SESSION_LOCK = threading.Lock()
_DRAW_SESSIONS = {}
_DRAW_ATTEMPTS = {}
_DRAW_SESSION_LOCK = threading.Lock()
_GAME_SESSIONS = {}
_GAME_ATTEMPTS = {}
_GAME_SESSION_LOCK = threading.Lock()


class PeerSessionBusy(ValueError):
    pass


def valid_pin(pin):
    return isinstance(pin, str) and re.fullmatch(r"[0-9]{4}", pin) is not None


def _hex(value, length):
    if not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{" + str(length*2) + r"}", value) is None:
        raise ValueError("Invalid photo session")
    return bytes.fromhex(value)


def _new_private():
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    return X25519PrivateKey.generate()


def _public(private):
    from cryptography.hazmat.primitives import serialization
    return private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _session_key(private, other_public, pin, token, instance, client_pub, server_pub):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    if not valid_pin(pin):
        raise ValueError("Missing valid Settings PIN")
    info = b"IHA photo sync session v2" + _hex(instance,16) + client_pub + server_pub
    shared = private.exchange(X25519PublicKey.from_public_bytes(other_public))
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=_hex(token,16), info=info).derive(shared + pin.encode("ascii"))


def _pin_check(key, pin):
    if not valid_pin(pin):
        return b""
    return hmac.new(key, b"photo-session-pin:" + pin.encode("ascii"), hashlib.sha256).digest()


def issue_session(payload, client, instance, pin, *, draw=False, game=False):
    sessions, attempts_by_ip, lock = ((_GAME_SESSIONS, _GAME_ATTEMPTS, _GAME_SESSION_LOCK) if game else
        (_DRAW_SESSIONS, _DRAW_ATTEMPTS, _DRAW_SESSION_LOCK) if draw else (_SESSIONS, _ATTEMPTS, _SESSION_LOCK))
    if not lan_ip(client) or not valid_pin(pin) or not isinstance(payload, dict):
        raise ValueError("Photo session unavailable")
    if payload.get("houseId") not in (None, "", instance):
        raise ValueError("Panel instance changed")
    client_pub = _hex(payload.get("publicKey"),32)
    now = time.monotonic()
    with lock:
        for token, record in list(sessions.items()):
            if record[0] <= now:
                del sessions[token]
        for address, attempts in list(attempts_by_ip.items()):
            recent = [at for at in attempts if now-at < 60]
            if recent:
                attempts_by_ip[address] = recent
            else:
                del attempts_by_ip[address]
        attempts = attempts_by_ip.get(client, [])
        if len(attempts) >= 6 or (client not in attempts_by_ip and len(attempts_by_ip) >= _SESSION_MAX):
            raise PeerSessionBusy("Photo session rate limited")
        # One session per private peer address; no accumulation over repeated
        # background polls. A failed authentication invalidates the session.
        for token, record in list(sessions.items()):
            if record[1] == client:
                del sessions[token]
        if len(sessions) >= _SESSION_MAX:
            raise PeerSessionBusy("Photo session busy")
        attempts_by_ip[client] = attempts + [now]
        private = _new_private()
        server_pub = _public(private)
        token = secrets.token_hex(16)
        key = _session_key(private, client_pub, pin, token, instance, client_pub, server_pub)
        sessions[token] = (now + (30.0 if draw or game else _SESSION_TTL), client, key, _pin_check(key, pin))
    return {"ok":True, "session":token, "houseId":instance, "publicKey":server_pub.hex()}


def session_key(token, client, pin, *, draw=False, game=False):
    sessions, lock = ((_GAME_SESSIONS, _GAME_SESSION_LOCK) if game else
        (_DRAW_SESSIONS, _DRAW_SESSION_LOCK) if draw else (_SESSIONS, _SESSION_LOCK))
    _hex(token, 16)
    with lock:
        record = sessions.get(token)
        if not record or record[0] <= time.monotonic() or record[1] != client:
            raise ValueError("Photo session expired or invalid")
        if not hmac.compare_digest(record[3], _pin_check(record[2], pin)):
            del sessions[token]
            raise ValueError("Photo session credentials changed")
        if draw or game:
            del sessions[token]  # single-use: encrypted requests cannot be replayed
        return record[2]


def invalidate_session(token, client, *, draw=False):
    sessions, lock = (_DRAW_SESSIONS, _DRAW_SESSION_LOCK) if draw else (_SESSIONS, _SESSION_LOCK)
    with lock:
        record = sessions.get(token)
        if record and record[1] == client:
            del sessions[token]


def _peer_address(peer):
    host, port = peer.get("host"), peer.get("port")
    if not lan_ip(host) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid LAN peer")
    return f"http://{host}:{port}"


def open_session(peer, pin, *, path=SESSION_PATH):
    if not valid_pin(pin):
        raise ValueError("Missing valid Settings PIN")
    base = _peer_address(peer)
    private = _new_private()
    client_pub = _public(private)
    payload = {"publicKey":client_pub.hex()}
    if peer.get("id"):
        payload["houseId"] = peer["id"]
    req = request.Request(base+path, data=json.dumps(payload).encode(),
                          headers={"Content-Type":"application/json"}, method="POST")
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    for attempt in range(3):
        try:
            with opener.open(req, timeout=6) as response:
                raw = response.read(4097)
            break
        except error.HTTPError as exc:
            if exc.code != 429 or attempt == 2:
                raise
            exc.close()
            time.sleep(0.25*(attempt+1))
    if len(raw)>4096:
        raise ValueError("Invalid photo session reply")
    reply = json.loads(raw)
    if not isinstance(reply,dict) or reply.get("ok") is not True:
        raise ValueError("Invalid photo session reply")
    instance, token = reply.get("houseId"), reply.get("session")
    if peer.get("id") and peer["id"] != instance:
        raise ValueError("Peer instance changed")
    server_pub = _hex(reply.get("publicKey"),32)
    key = _session_key(private, server_pub, pin, token, instance, client_pub, server_pub)
    return token, key


def sync_peer_automatic(store, peer, pin):
    token, key = open_session(peer, pin)
    return sync_peer(store, peer, key, transfer=lambda p,k,payload: fetch(p,k,payload,session=token))


def seal(key, value, aad):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    raw = json.dumps(value, separators=(",",":"), ensure_ascii=True).encode()
    encrypted = nonce + AESGCM(key).encrypt(nonce, raw, CONTEXT + aad)
    result = base64.b64encode(encrypted)
    if len(result) > MAX_MESSAGE:
        raise ValueError("Photo sync message exceeds limit")
    return result


def unseal(key, raw, aad):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not raw or len(raw) > MAX_MESSAGE:
        raise ValueError("Invalid photo sync message")
    data = base64.b64decode(raw, validate=True)
    if len(data) < 28:
        raise ValueError("Invalid photo sync message")
    decoded = AESGCM(key).decrypt(data[:12], data[12:], CONTEXT + aad)
    value = json.loads(decoded)
    if not isinstance(value, dict):
        raise ValueError("Invalid photo sync payload")
    return value


def handle_request(store, key, raw):
    payload = unseal(key, raw, b":request")
    aad = b":response:" + hashlib.sha256(raw).digest()
    settings = store.snapshot()["settings"]
    if not (settings["enabled"] and settings["syncEnabled"]):
        raise PeerSyncDisabled("Photo sync disabled")
    timestamp = payload.get("time")
    if type(timestamp) not in (int,float) or not math.isfinite(timestamp):
        raise ValueError("Invalid photo sync timestamp")
    server_time = time.time()
    if abs(server_time-timestamp) > 120:
        # A cloned panel may have a stale wall clock. Respond only after
        # authenticating the encrypted request, and send no photo data.
        # A compatible caller retries once using this authenticated timestamp.
        if payload.get("clockCorrection") is True:
            return seal(key, {"error": "clock", "serverTime": server_time}, aad)
        raise PeerClockError("Photo sync clock mismatch")
    gallery = payload.get("gallery", "photos")
    selected = store.gallery(gallery)
    if payload.get("op") == "manifest":
        response = selected.sync_manifest()
        if gallery == "photos":
            response["galleries"] = ["photos", "artwork"]
            response["pushPhotos"] = True
    elif payload.get("op") == "photo":
        photo_id = payload.get("id")
        snapshot = selected.snapshot()
        if not valid_id(photo_id) or not any(p["id"] == photo_id for p in snapshot["photos"]):
            raise ValueError("Photo not found")
        data = selected.path_for(photo_id).read_bytes()
        if not data or len(data) > MAX_STORED:
            raise ValueError("Invalid photo size")
        response = {"id":photo_id, "data":base64.b64encode(data).decode()}
    elif payload.get("op") == "offer":
        # Only an authenticated, opted-in peer can send a bounded image.
        # Use the same hash, JPEG, tombstone and capacity checks as pulls.
        photo = payload.get("photo")
        records, _ = validate_manifest({"photos": [photo], "deleted": []})
        photo = records[0]
        encoded = payload.get("data")
        if not isinstance(encoded, str) or len(encoded) > MAX_STORED*2:
            raise ValueError("Invalid peer image")
        data = base64.b64decode(encoded, validate=True)
        if len(data) != photo["bytes"]:
            raise ValueError("Invalid peer photo size")
        try:
            selected.add_synced(photo["id"], photo["name"], data, photo["sha256"])
        except ValueError as exc:
            if str(exc) != "Photo library is full (60 photos)":
                raise
            response = {"accepted": False, "reason": "capacity"}
        else:
            response = {"accepted": True}
    else:
        raise ValueError("Unknown photo sync operation")
    return seal(key, response, aad)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(peer, key, payload, *, session=None):
    base = _peer_address(peer)
    # No proxy or redirects; only directly discovered RFC1918 addresses.
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    timestamp = time.time()
    for correction in range(2):
        body = seal(key, dict(payload,time=timestamp,clockCorrection=True), b":request")
        headers = {"Content-Type":"application/octet-stream"}
        if session is not None:
            headers["X-IHA-Photo-Session"] = session
        req = request.Request(base+"/api/photo-sync", data=body, headers=headers, method="POST")
        # Multiple panels can poll simultaneously. A busy peer is not a
        # credential mismatch. Do not retry a rejected key.
        for attempt in range(3):
            try:
                with opener.open(req, timeout=6) as response:
                    raw = response.read(MAX_MESSAGE+1)
                result = unseal(key, raw, b":response:" + hashlib.sha256(body).digest())
                break
            except error.HTTPError as exc:
                if exc.code != 429 or attempt == 2:
                    raise
                exc.close()
                time.sleep(0.25 * (attempt + 1))
        if result.get("error") != "clock":
            return result
        timestamp = result.get("serverTime")
        if correction or type(timestamp) not in (float, int) or not math.isfinite(timestamp):
            raise PeerClockError("Peer device clock could not be reconciled")
    raise PeerClockError("Peer device clock could not be reconciled")


def validate_manifest(manifest):
    photos, deleted = manifest.get("photos"), manifest.get("deleted")
    if not isinstance(photos,list) or len(photos)>MAX_PHOTOS or not isinstance(deleted,list) or len(deleted)>MAX_SYNC_TOMBSTONES:
        raise ValueError("Invalid peer library")
    if not all(valid_id(i) for i in deleted):
        raise ValueError("Invalid peer deletion log")
    for photo in photos:
        if (not isinstance(photo,dict) or not valid_id(photo.get("id")) or not isinstance(photo.get("name"),str)
                or len(photo["name"])>180 or type(photo.get("bytes")) is not int or not 0<photo["bytes"]<=MAX_STORED
                or not isinstance(photo.get("sha256"),str) or not re.fullmatch(r"[a-f0-9]{64}",photo["sha256"])):
            raise ValueError("Invalid peer photo")
    if len({p["id"] for p in photos}) != len(photos):
        raise ValueError("Duplicate peer photo IDs")
    return photos, deleted


def sync_peer(store, peer, key, *, transfer=fetch):
    manifest = transfer(peer,key,{"op":"manifest"})
    push = manifest.get("pushPhotos") is True
    photo_result = _merge_gallery(store, peer, key, manifest, transfer, push=push)
    # Older firmware only understands photos. Never send artwork to it.
    if "artwork" in manifest.get("galleries", []):
        art_manifest = transfer(peer,key,{"op":"manifest","gallery":"artwork"})
        art_result = _merge_gallery(store.artwork, peer, key, art_manifest,
                                    lambda p,k,q: transfer(p,k,dict(q,gallery="artwork")), push=push)
        if art_result != "Synced":
            return art_result
    return photo_result


def _merge_gallery(store, peer, key, manifest, transfer, *, push=False):
    photos, deleted = validate_manifest(manifest)
    value = store.apply_deletions(deleted)
    known = {p["id"] for p in value["photos"]}
    tombstones = set(value["deleted"])
    missing = [p for p in photos if p["id"] not in known and p["id"] not in tombstones]
    if len(known)+len(missing)>MAX_PHOTOS:
        return "Library limit would be exceeded; delete photos before merging"
    if push:
        remote_ids = {p["id"] for p in photos}
    for p in missing:
        result = transfer(peer,key,{"op":"photo","id":p["id"]})
        if result.get("id")!=p["id"] or not isinstance(result.get("data"),str) or len(result["data"])>MAX_STORED*2:
            raise ValueError("Invalid peer image")
        data = base64.b64decode(result["data"],validate=True)
        if len(data)!=p["bytes"]:
            raise ValueError("Invalid peer photo size")
        store.add_synced(p["id"],p["name"],data,p["sha256"])
    if push:
        # Send local-only images in the same authenticated session, rather
        # than waiting for the other panel's next independent pull.
        for photo in store.sync_manifest()["photos"]:
            if photo["id"] in remote_ids or photo["id"] in deleted:
                continue
            # Check opt-in again between images, including after a long pull.
            settings = store.snapshot()["settings"]
            if not (settings["enabled"] and settings["syncEnabled"]):
                raise PeerSyncDisabled("Photo sync disabled")
            try:
                data = store.path_for(photo["id"]).read_bytes()
            except FileNotFoundError:
                continue
            if len(data) != photo["bytes"] or hashlib.sha256(data).hexdigest() != photo["sha256"]:
                raise ValueError("Local photo changed during sync")
            result = transfer(peer,key,{"op":"offer","photo":photo,
                                       "data":base64.b64encode(data).decode()})
            if result.get("accepted") is not True:
                if result.get("reason") == "capacity":
                    return "Library limit would be exceeded; delete photos before merging"
                raise ValueError("Peer did not accept photo")
    return "Synced"
