"""Scoped LAN update fan-out using the existing House discovery and updater."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import ipaddress
import json
import re


def discovered_update_peers(result):
    """Accept only numeric private IPv4 addresses from the local House scan."""
    if not isinstance(result, dict) or result.get("ok") is not True or not isinstance(result.get("peers"), list):
        raise ValueError("House discovery did not return a valid device list.")
    peers = []
    ids, endpoints = set(), set()
    for peer in result["peers"][:64]:
        if not isinstance(peer, dict):
            continue
        try:
            host = ipaddress.ip_address(peer["host"])
            port, identity = peer["port"], peer["id"]
        except (ValueError, TypeError, KeyError):
            continue
        if (host.version != 4 or not host.is_private or host.is_loopback
                or host.is_unspecified or host.is_multicast or host.is_reserved
                or type(port) is not int or not 1 <= port <= 65535
                or not isinstance(identity, str) or not re.fullmatch("[a-f0-9]{32}", identity)):
            continue
        endpoint = (str(host), port)
        if identity in ids or endpoint in endpoints:
            continue
        ids.add(identity)
        endpoints.add(endpoint)
        peers.append({"id": identity, "host": str(host), "port": port,
                      "name": str(peer.get("name") or "Thermostat").strip()[:64] or "Thermostat"})
    return peers


def _post(peer, path, payload, timeout):
    """No redirects, external proxies, credentials or arbitrary URLs."""
    connection = http.client.HTTPConnection(peer["host"], peer["port"], timeout=timeout)
    try:
        connection.request("POST", path, json.dumps(payload), {"Content-Type": "application/json", "Accept": "application/json"})
        response = connection.getresponse()
        raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError("Oversized response from thermostat.")
        result = json.loads(raw)
        if not isinstance(result, dict) or response.status != 200 or result.get("ok") is not True:
            detail = result.get("error") or result.get("message") if isinstance(result, dict) else None
            raise RuntimeError(str(detail or f"Thermostat returned HTTP {response.status}.")[:160])
        return result
    finally:
        connection.close()


def fetch_peer_update(peer):
    """Check instance identity, then start exactly one existing safe updater."""
    # Do not target a stale card or a device at a reassigned DHCP address.
    status = _post(peer, "/api/house/panel", {"id": peer["id"], "action": "status"}, timeout=4)
    if status.get("id") != peer["id"]:
        raise ValueError("Thermostat instance changed; update not sent.")
    # New panels recheck houseId in the fetch endpoint itself. Older panels
    # ignore the extra field but support both calls, so they can be upgraded.
    result = _post(peer, "/api/system/fetch-update", {"houseId": peer["id"]}, timeout=8)
    if result.get("alreadyRunning"):
        return "already running"
    if result.get("started") is True or result.get("inProgress") is True:
        return "started"
    raise RuntimeError("Thermostat did not confirm the update start.")


def fetch_peer_updates(peers):
    """Attempt all discovered peers, with bounded parallelism; never retry a POST."""
    peers = discovered_update_peers({"ok": True, "peers": list(peers)})
    if not peers:
        return []
    def work(peer):
        try:
            return {"name": peer["name"], "id": peer["id"], "status": fetch_peer_update(peer), "ok": True}
        except Exception as exc:
            # A lost connection may mean a peer began restarting before its
            # reply arrived. Report an unconfirmed start rather than retrying.
            return {"name": peer["name"], "id": peer["id"], "status": "not confirmed", "ok": False,
                    "error": str(exc)[:160]}
    with ThreadPoolExecutor(max_workers=min(4, len(peers)), thread_name_prefix="peer-update") as pool:
        return list(pool.map(work, peers))
