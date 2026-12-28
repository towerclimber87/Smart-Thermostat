"""Opt-in peer-to-peer photo synchronization; private images never travel in plaintext."""
from __future__ import annotations
import base64
import hashlib
import ipaddress
import json
import os
import re
import time
from urllib import request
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


def key_from_token(token):
    if not isinstance(token, str) or len(token) < 32:
        raise ValueError("Photo sync requires a shared Home Assistant access token")
    return hashlib.sha256(CONTEXT + b"\x00" + token.encode()).digest()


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
    timestamp = payload.get("time")
    if type(timestamp) not in (int,float) or abs(time.time()-timestamp) > 120:
        raise ValueError("Photo sync clock mismatch")
    settings = store.snapshot()["settings"]
    if not (settings["enabled"] and settings["syncEnabled"]):
        raise ValueError("Photo sync disabled")
    if payload.get("op") == "manifest":
        response = store.sync_manifest()
    elif payload.get("op") == "photo":
        photo_id = payload.get("id")
        snapshot = store.snapshot()
        if not valid_id(photo_id) or not any(p["id"] == photo_id for p in snapshot["photos"]):
            raise ValueError("Photo not found")
        data = store.path_for(photo_id).read_bytes()
        if not data or len(data) > MAX_STORED:
            raise ValueError("Invalid photo size")
        response = {"id":photo_id, "data":base64.b64encode(data).decode()}
    else:
        raise ValueError("Unknown photo sync operation")
    return seal(key, response, b":response:" + hashlib.sha256(raw).digest())


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(peer, key, payload):
    host, port = peer.get("host"), peer.get("port")
    if not lan_ip(host) or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid LAN peer")
    body = seal(key, dict(payload,time=time.time()), b":request")
    req = request.Request(f"http://{host}:{port}/api/photo-sync", data=body,
                          headers={"Content-Type":"application/octet-stream"}, method="POST")
    # No proxy or redirects; only directly discovered RFC1918 addresses.
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=6) as response:
        raw = response.read(MAX_MESSAGE+1)
    return unseal(key, raw, b":response:" + hashlib.sha256(body).digest())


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
    photos, deleted = validate_manifest(transfer(peer,key,{"op":"manifest"}))
    value = store.apply_deletions(deleted)
    known = {p["id"] for p in value["photos"]}
    tombstones = set(value["deleted"])
    missing = [p for p in photos if p["id"] not in known and p["id"] not in tombstones]
    if len(known)+len(missing)>MAX_PHOTOS:
        return "Library limit would be exceeded; delete photos before merging"
    for p in missing:
        result = transfer(peer,key,{"op":"photo","id":p["id"]})
        if result.get("id")!=p["id"] or not isinstance(result.get("data"),str) or len(result["data"])>MAX_STORED*2:
            raise ValueError("Invalid peer image")
        data = base64.b64decode(result["data"],validate=True)
        if len(data)!=p["bytes"]:
            raise ValueError("Invalid peer photo size")
        store.add_synced(p["id"],p["name"],data,p["sha256"])
    return "Synced"
