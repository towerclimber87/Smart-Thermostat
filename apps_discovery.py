"""Apps-only discovery. Does not advertise non-thermostats to House/Photo Sync."""
import json
import secrets
import socket
import time
import re
import photo_sync

PORT = 45820
PREFIX = b"IHA-APPS/1 "

def responder(instance, port, name, available):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("", PORT))
            while True:
                raw, addr = sock.recvfrom(128)
                if not (raw.startswith(PREFIX) and len(raw) == len(PREFIX)+16 and photo_sync.lan_ip(addr[0])):
                    continue
                try:
                    if available():
                        sock.sendto(raw+json.dumps(dict(id=instance,port=port,name=str(name())[:64])).encode(),addr)
                except Exception:
                    continue
    except OSError:
        return

def discover(instance, destination="255.255.255.255"):
    query=PREFIX+secrets.token_bytes(16)
    peers={}
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET,socket.SO_BROADCAST,1)
        for _ in range(2):
            sock.sendto(query,(destination,PORT))
            until=time.monotonic()+.35
            while time.monotonic()<until and len(peers)<64:
                sock.settimeout(max(.001,until-time.monotonic()))
                try:raw,(ip,port)=sock.recvfrom(1536)
                except socket.timeout:break
                if port!=PORT or not photo_sync.lan_ip(ip) or not raw.startswith(query):continue
                try:
                    data=json.loads(raw[len(query):]);key=data["id"];p=data["port"]
                    if key==instance or not re.fullmatch("[a-f0-9]{32}",key) or type(p) is not int or not 1<=p<=65535:continue
                    peers[key]=dict(id=key,host=ip,port=p,name=str(data["name"])[:64].strip() or "Screen")
                except (ValueError,TypeError,KeyError):continue
    return sorted(peers.values(),key=lambda p:(p["name"].casefold(),p["host"]))

def combined(instance, legacy=lambda:[]):
    try: new=discover(instance)
    except OSError:new=[]
    try: old=legacy()
    except OSError:old=[]
    return photo_sync.merge_peers(new,old)
