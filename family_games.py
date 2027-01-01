"""One RAM-only, host-authoritative family match per panel.

Existing PIN-authenticated ephemeral exchange admits invitations. A distinct
random 256-bit match capability authenticates subsequent encrypted RPCs.
No game service, thread, retry queue, database or periodic network discovery.
"""
from __future__ import annotations
import copy
import hashlib
import re
import secrets
import threading
import time
from urllib import request
import photo_sync
import game_rules

BASE = "/api/apps/games"
SESSION = BASE + "/session"
INVITE = BASE + "/invite-peer"
RPC = BASE + "/rpc"
LIMIT = 32768
TTL = 60
ID = re.compile(r"[a-f0-9]{32}")
KEY = re.compile(r"[a-f0-9]{64}")

def exchange(peer, path, header, token, key, data):
    raw=photo_sync.seal(key,data,b":game:"+path.encode())
    req=request.Request(photo_sync._peer_address(peer)+path, data=raw,
        headers={"Content-Type":"application/octet-stream",header:token},method="POST")
    opener=request.build_opener(request.ProxyHandler({}),photo_sync.NoRedirect())
    with opener.open(req,timeout=24 if data.get("action")=="transfer" else 3) as response:
        result=photo_sync.unseal(key,response.read(LIMIT+1),b":game-reply:"+hashlib.sha256(raw).digest())
    if result.get("ok") is not True:raise ValueError(result.get("error") or "Other room unavailable.")
    return result

def response(key,raw,result):
    return photo_sync.seal(key,result,b":game-reply:"+hashlib.sha256(raw).digest())

def name(s):
    return str(s or "Thermostat")[:64].strip() or "Thermostat"

class Games:
    def __init__(self,clock=time.monotonic):
        self.clock=clock;self.lock=threading.RLock();self.operation=threading.Lock();self.status_operation=threading.Lock();self.match=None;self.previous=None

    def expire(self):
        m=self.match
        if m and m["phase"] in ("waiting","incoming") and not m.get("joining") and self.clock()>=m["deadline"]:
            self.match=None

    def remember_finished(self):
        m=self.match
        if m and m["host"] and m["phase"] in ("finished","declined","ended"):
            self.previous=(self.clock()+300,m,self.snapshot())

    def occupied(self):
        self.expire()
        return self.match is not None and self.match["phase"] in ("waiting","incoming","active")

    def snapshot(self):
        with self.lock:
            self.expire();m=self.match
            if self.previous and self.previous[0]<=self.clock():self.previous=None
            if not m:return {}
            s={"id":m["id"],"game":m["game"],"phase":m["phase"],"room":m["peer"]["name"],"player":0 if m["host"] else 1}
            if m["phase"] in ("waiting","incoming"):
                s["remaining"]=max(0,m["deadline"]-self.clock())
            if m.get("state"):s["state"]=m["state"]
            if m["phase"]=="ended":
                s["endedBy"]=m["endedBy"];s["endReason"]=m["endReason"]
            return copy.deepcopy(s)

    def invite(self,peer,game,pin,local_name,port):
        photo_sync._peer_address(peer)
        if game not in game_rules.GAMES:raise ValueError("Unknown game.")
        with self.lock:
            if self.occupied():raise ValueError("Finish or leave your current match first.")
            self.remember_finished()
            m=dict(id=secrets.token_hex(16),key=secrets.token_bytes(32),host=True,peer=peer,
                   game=game,phase="waiting",deadline=self.clock()+TTL)
            self.match=m
        try:
            token,key=photo_sync.open_session(peer,pin,path=SESSION)
            exchange(peer,INVITE,"X-IHA-Game-Session",token,key,
                dict(id=m["id"],key=m["key"].hex(),game=game,name=local_name,port=port,
                     ttl=max(0,m["deadline"]-self.clock())))
        except Exception:
            with self.lock:
                if self.match is m and m["phase"]=="waiting":self.match=None
            raise
        return self.snapshot()

    def receive_invite(self,client,payload):
        mid,secret,game,port,ttl=(payload.get(k) for k in ("id","key","game","port","ttl"))
        if not (isinstance(mid,str) and ID.fullmatch(mid) and isinstance(secret,str) and KEY.fullmatch(secret)
                and isinstance(game,str) and game in game_rules.GAMES and type(port) is int and 1<=port<=65535
                and type(ttl) in (int,float) and 0<ttl<=TTL):
            raise ValueError("Invalid or expired invitation.")
        peer=dict(host=client,port=port,name=name(payload.get("name")))
        photo_sync._peer_address(peer)
        with self.lock:
            if self.occupied():raise ValueError("Other room is busy.")
            self.remember_finished()
            self.match=dict(id=mid,key=bytes.fromhex(secret),host=False,peer=peer,game=game,
                phase="incoming",deadline=self.clock()+ttl)

    def host_action(self,m,payload,player):
        action=payload.get("action")
        phase=m["phase"]
        if action=="status":pass
        elif action=="accept" and player==1:
            if phase=="waiting":
                m["phase"]="active";m["engine"]=game_rules.initial(m["game"]);m["state"]=game_rules.public(m["engine"])
            elif phase not in ("active","finished"):raise ValueError("Invitation expired.")
        elif action=="decline" and player==1 and phase=="waiting":
            m["phase"]="declined"
        elif action in ("leave","end"):
            # A natural win/draw remains "finished" until a player explicitly
            # ends it. A resignation ends the match and awards the other player.
            if phase=="active":
                m["engine"]["result"]=str(1-player);m["engine"]["revision"]+=1
                m["state"]=game_rules.public(m["engine"])
                m.update(phase="ended",endedBy=player,endReason="resign")
            elif phase=="finished":
                m.update(phase="ended",endedBy=player,endReason="end")
            elif phase=="waiting" and player==0:m["phase"]="declined"
            elif phase!="ended":raise ValueError("Game action unavailable.")
        elif action=="move" and phase=="active":
            if type(payload.get("revision")) is not int or payload["revision"]!=m["engine"]["revision"]:
                raise ValueError("Board changed. Try again.")
            game_rules.apply(m["engine"],payload.get("move"),player)
            m["state"]=game_rules.public(m["engine"])
            if m["engine"]["result"]:m["phase"]="finished"
        else:raise ValueError("Game action unavailable.")
        return self.snapshot()

    def rpc(self,mid,client,raw,allowed=True):
        with self.lock:
            self.expire();m=self.match
            if m and not m["host"] and m["id"]==mid and m["peer"]["host"]==client:
                # Host-to-guest terminal notice uses the very same encrypted
                # match capability, source-address check and replay-safe ID.
                # It cannot move pieces or open UI, even when the app is locked.
                key=m["key"];payload=photo_sync.unseal(key,raw,b":game:"+RPC.encode())
                if (payload.get("action")!="end_notice" or payload.get("endedBy")!=0
                        or payload.get("endReason") not in ("resign","end")
                        or (m["phase"] not in ("active","finished","ended") and not m.get("joining"))):
                    return response(key,raw,{"ok":False,"error":"Invalid game end notice."})
                if m["phase"]!="ended":
                    m.update(phase="ended",endedBy=0,endReason=payload["endReason"])
                    state=payload.get("state")
                    if isinstance(state,dict) and state.get("game")==m["game"]:
                        m["state"]=state
                return response(key,raw,{"ok":True,"match":self.snapshot()})
            if not m or not m["host"] or m["id"]!=mid or m["peer"]["host"]!=client:
                previous=self.previous
                if previous and previous[0]>self.clock() and previous[1]["id"]==mid and previous[1]["peer"]["host"]==client:
                    key=previous[1]["key"]
                    payload=photo_sync.unseal(key,raw,b":game:"+RPC.encode())
                    if payload.get("action") in ("status","leave","end","accept"):
                        return response(key,raw,{"ok":True,"match":previous[2]})
                raise ValueError("Match unavailable.")
            key=m["key"];payload=photo_sync.unseal(key,raw,b":game:"+RPC.encode())
            try:
                if not allowed and payload.get("action") not in ("status","leave","end","decline"):
                    raise ValueError("Games unavailable in the other room.")
                snapshot=self.host_action(m,payload,1)
                return response(key,raw,{"ok":True,"match":snapshot})
            except ValueError as e:
                return response(key,raw,{"ok":False,"error":str(e)})

    def local_action(self,payload):
        action=payload.get("action")
        with self.lock:
            self.expire();m=self.match
            if not m or payload.get("id")!=m["id"]:
                raise ValueError("Invitation expired or match unavailable.")
            if action=="forget":
                # Only finished/declined matches or disconnected guests may
                # be abandoned locally; an active host must resign first.
                if m["host"] and m["phase"] in ("active","waiting"):
                    raise ValueError("Leave the match first.")
                self.remember_finished();self.match=None;return {}
            host_result=None
            if m["host"]:
                host_result=self.host_action(m,payload,0)
                if (action not in ("leave","end") or host_result.get("phase")!="ended"
                        or host_result.get("endedBy")!=0):
                    return host_result
            else:
                if m["phase"]=="ended":return self.snapshot()
                if m["phase"]=="incoming" and action not in ("accept","decline"):
                    raise ValueError("Accept the invitation first.")
                if action=="accept":m["joining"]=True
                data={k:payload[k] for k in ("action","move","revision") if k in payload}
        if host_result is not None:
            # One best-effort push, outside the match lock. In-flight status
            # requests remain responsive; if the guest is unreachable it can
            # still learn the terminal result via its normal status request.
            try:
                exchange(m["peer"],RPC,"X-IHA-Game-Match",m["id"],m["key"],
                         dict(action="end_notice",endedBy=0,endReason=host_result["endReason"],
                              state=host_result.get("state")))
            except Exception:
                pass
            return host_result
        try:
            reply=exchange(m["peer"],RPC,"X-IHA-Game-Match",m["id"],m["key"],data)["match"]
        except Exception:
            with self.lock:
                m.pop("joining",None)
                if self.match is m and m["phase"]=="ended":return self.snapshot()
            # A decline never sticks locally even if the other panel is gone.
            if action=="decline":
                with self.lock:
                    if self.match is m:self.match=None
                return {}
            raise
        with self.lock:
            m.pop("joining",None)
            if self.match is not m:return self.snapshot()
            if reply.get("id")!=m["id"] or reply.get("game")!=m["game"]:raise ValueError("Invalid match reply.")
            # A delayed status/move reply cannot revive a match already ended
            # by the host's authenticated push while this request was in flight.
            if m["phase"]=="ended":return self.snapshot()
            # Status reads can overlap an interactive move without serializing
            # the user behind a slow peer probe. Never allow an older reply
            # to undo a newer authoritative board or natural finish.
            current_revision=(m.get("state") or {}).get("revision",-1)
            reply_revision=(reply.get("state") or {}).get("revision",-1)
            if reply["phase"]!="ended" and (reply_revision<current_revision or
                    (m["phase"]=="finished" and reply["phase"]=="active")):
                return self.snapshot()
            m["phase"]=reply["phase"]
            if reply.get("remote") and reply.get("room"):m["peer"]["name"]=reply["room"]
            if reply.get("state"):m["state"]=reply["state"]
            if m["phase"]=="ended":
                m["endedBy"]=reply["endedBy"];m["endReason"]=reply["endReason"]
            if action=="decline":self.match=None
            return self.snapshot()
