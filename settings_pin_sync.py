"""One-shot LAN Settings PIN changes; no peer polling or rebroadcast.

The prior shared Settings PIN authorizes a change. Ephemeral X25519 and
AES-GCM keep PINs out of HTTP bodies/logs and protect against passive LAN
observation. Discovery is the existing trusted-LAN House protocol, not a
public-network identity system or a password-authenticated key exchange.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import secrets
import threading
import time

CHALLENGE_PATH = "/api/security/settings-pin/challenge"
APPLY_PATH = "/api/security/settings-pin/apply"
LOCAL_PATH = "/api/security/settings-pin/change"
_TTL = 30.0
_MAX_CHALLENGES = 64
_MAX_PER_ADDRESS = 6
_LOCK = threading.Lock()
_CHALLENGES = {}
_RECENT = {}


def pin_valid(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{4}", value) is not None


def _hex(value, n):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{" + str(n * 2) + r"}", value) is None:
        raise ValueError("Invalid Settings PIN sync request.")
    return bytes.fromhex(value)


def _private_key():
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    return X25519PrivateKey.generate()


def _public(key):
    from cryptography.hazmat.primitives import serialization
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def _material(private, other_public, pin, target, token, client_public, server_public):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    context = b"IHA-settings-pin-v1:" + _hex(target, 16) + _hex(token, 16) + client_public + server_public
    shared = private.exchange(X25519PublicKey.from_public_bytes(other_public))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=_hex(token, 16),
               info=context).derive(shared + pin.encode("ascii"))
    return key, context


def _receipt(key, context):
    return hmac.new(key, context + b":saved", hashlib.sha256).hexdigest()


def issue_challenge(payload, client, instance):
    if not isinstance(payload, dict) or payload.get("houseId") != instance:
        raise ValueError("Thermostat instance changed.")
    now = time.monotonic()
    with _LOCK:
        for token, record in list(_CHALLENGES.items()):
            if record[0] <= now:
                del _CHALLENGES[token]
        for address, attempts in list(_RECENT.items()):
            recent = [t for t in attempts if now-t < 60]
            if recent:
                _RECENT[address] = recent
            else:
                del _RECENT[address]
        attempts = _RECENT.get(client, [])
        if len(attempts) >= _MAX_PER_ADDRESS or len(_RECENT) >= _MAX_CHALLENGES or len(_CHALLENGES) >= _MAX_CHALLENGES:
            raise ValueError("Settings PIN sync temporarily rate limited.")
        private = _private_key()
        token = secrets.token_hex(16)
        _RECENT[client] = attempts + [now]
        _CHALLENGES[token] = (now + _TTL, client, instance, private)
    return {"ok": True, "houseId": instance, "challenge": token, "publicKey": _public(private).hex()}


def receive_change(payload, client, instance, current_pin, save_pin):
    """Consume one challenge and authenticate against the latest local PIN."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not isinstance(payload, dict) or payload.get("houseId") != instance:
        raise ValueError("Thermostat instance changed.")
    token = payload.get("challenge")
    _hex(token, 16)
    with _LOCK:
        record = _CHALLENGES.get(token)
        if not record or record[0] <= time.monotonic() or record[1:3] != (client, instance):
            raise ValueError("Settings PIN sync challenge expired or invalid.")
        del _CHALLENGES[token]
    private = record[3]
    try:
        if not pin_valid(current_pin):
            raise ValueError()
        client_public = _hex(payload.get("publicKey"), 32)
        key, context = _material(private, client_public, current_pin, instance, token, client_public, _public(private))
        new_pin = AESGCM(key).decrypt(_hex(payload.get("nonce"), 12), _hex(payload.get("sealed"), 20), context).decode("ascii")
        if not pin_valid(new_pin):
            raise ValueError()
    except Exception:
        # No PINs, crypto details, or validity oracle beyond accept/reject.
        raise ValueError("Peer Settings PIN differs or the request could not be authenticated.") from None
    save_pin(new_pin)
    return {"ok": True, "receipt": _receipt(key, context)}


def _post(peer, path, payload):
    host = ipaddress.ip_address(peer["host"])
    port = peer["port"]
    if (host.version != 4 or not host.is_private or host.is_loopback or host.is_multicast
            or host.is_unspecified or host.is_reserved or type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("Invalid LAN thermostat address.")
    connection = http.client.HTTPConnection(str(host), port, timeout=2.5)
    try:
        connection.request("POST", path, json.dumps(payload), {"Content-Type": "application/json", "Accept": "application/json"})
        response = connection.getresponse()
        raw = response.read(4097)
        if len(raw) > 4096:
            raise ValueError("Invalid thermostat response.")
        if response.status != 200:
            if response.status == 404:
                raise ValueError("Thermostat needs a software update.")
            raise ValueError("Peer rejected the PIN change or is unavailable.")
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError("Peer did not confirm the PIN change.")
        return result
    finally:
        connection.close()


def _send_one(peer, previous, new):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    target = peer["id"]
    _hex(target, 16)
    reply = _post(peer, CHALLENGE_PATH, {"houseId": target})
    if reply.get("houseId") != target:
        raise ValueError("Thermostat instance changed.")
    token = reply.get("challenge")
    _hex(token, 16)
    server_public = _hex(reply.get("publicKey"), 32)
    private = _private_key()
    client_public = _public(private)
    key, context = _material(private, server_public, previous, target, token, client_public, server_public)
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(key).encrypt(nonce, new.encode("ascii"), context)
    result = _post(peer, APPLY_PATH, {"houseId": target, "challenge": token, "publicKey": client_public.hex(),
                                     "nonce": nonce.hex(), "sealed": sealed.hex()})
    receipt = result.get("receipt")
    if not isinstance(receipt, str) or not hmac.compare_digest(receipt, _receipt(key, context)):
        raise ValueError("Peer change not confirmed.")


def broadcast(peers, previous, new):
    """Send once to each discovered instance; no retries or recurring sync."""
    found = {}
    endpoints = set()
    for peer in peers[:64]:
        if not isinstance(peer, dict):
            continue
        identity = peer.get("id")
        endpoint = (str(peer.get("host")), str(peer.get("port")))
        if isinstance(identity, str) and identity not in found and endpoint not in endpoints:
            found[identity] = peer
            endpoints.add(endpoint)
    def send(peer):
        name = str(peer.get("name") or "Thermostat")[:64]
        try:
            _send_one(peer, previous, new)
            return {"name": name, "ok": True}
        except Exception:
            # Avoid logging PINs or peer-supplied response bodies.
            return {"name": name, "ok": False}
    if not found:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(found)), thread_name_prefix="settings-pin-sync") as pool:
        return list(pool.map(send, found.values()))


def summary(result):
    peers = result.get("peers") or []
    if not result.get("changed"):
        return "Settings PIN unchanged."
    if result.get("discoveryFailed"):
        return "Settings PIN updated here. Other screens could not be discovered; update those individually."
    good = sum(item.get("ok") is True for item in peers)
    failures = [str(item.get("name") or "Thermostat") for item in peers if not item.get("ok")]
    message = f"Settings PIN updated here. {good}/{len(peers)} discovered screens confirmed the change."
    if failures:
        message += " Not confirmed: " + ", ".join(failures[:6]) + (" and others" if len(failures) > 6 else "") + ". Check software versions, connectivity, and the previous Settings PIN."
    elif not peers:
        message += " No other screens were discovered."
    return message
