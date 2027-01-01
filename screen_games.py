"""Shared-screen matches and live seat handoff over the existing encrypted protocol.

A match remains on its original authoritative backend (including chess history).
Handoffs grant a fresh capability per destination and revoke the old seat only
after authenticated receipt. The original backend must remain online.
"""
import copy
import secrets
import family_games as fg
import game_rules
import photo_sync

class ScreenGames(fg.Games):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.peer_lookup=lambda _id:None
        self.credentials=lambda:("", "Screen", 0)
        self.headless_allowed=lambda:False
        self.local_available=lambda:True
        self.instance=None

    def local_start(self,game,local_name):
        if game not in game_rules.GAMES:raise ValueError("Unknown game.")
        with self.lock:
            if self.occupied():raise ValueError("Finish or leave your current match first.")
            self.remember_finished()
            engine=game_rules.initial(game)
            self.match=dict(id=secrets.token_hex(16),key=secrets.token_bytes(32),host=True,
                peer={"name":local_name},game=game,phase="active",engine=engine,
                state=game_rules.public(engine),seats=[0,1],routes={},local_name=local_name)
            return self.snapshot()

    def _enhance(self,m):
        if "routes" not in m:
            m["seats"]=[0]
            m["routes"]={m["id"]:dict(peer=m["peer"],key=m["key"],seats=[1])}
            m["local_name"]=self.credentials()[1]

    def _view(self,m,seats,remote=False):
        if not seats:return {}
        if m["host"]:
            others=[r["peer"]["name"] for r in m.get("routes",{}).values() if any(x not in seats for x in r["seats"])]
            if any(x not in seats for x in m.get("seats",[])):others.append(m.get("local_name","Screen"))
            room=" / ".join(dict.fromkeys(others)) or "Same screen"
        else:room=m.get("room",m["peer"]["name"])
        s=dict(id=m["id"],game=m["game"],phase=m["phase"],room=room,
               player=seats[0],local=len(seats)==2,remote=remote)
        if m.get("state"):s["state"]=m["state"]
        if m.get("transferred"):s["transferred"]=True
        if m["phase"]=="ended":s.update(endedBy=m["endedBy"],endReason=m["endReason"])
        return copy.deepcopy(s)

    def snapshot(self):
        with self.lock:
            self.expire();m=self.match
            if m and "seats" in m:return self._view(m,m["seats"],not m["host"])
            return super().snapshot()

    def receive_invite(self,client,payload):
        if payload.get("handoff") is not True:return super().receive_invite(client,payload)
        mid,cap,key,game,port,seats,state=(payload.get(k) for k in ("id","cap","key","game","port","seats","state"))
        if not (isinstance(mid,str) and fg.ID.fullmatch(mid) and isinstance(cap,str) and fg.ID.fullmatch(cap)
                and isinstance(key,str) and fg.KEY.fullmatch(key) and game in game_rules.GAMES and type(port) is int
                and 1<=port<=65535 and seats in ([0],[1],[0,1]) and isinstance(state,dict)
                and state.get("game")==game and type(state.get("revision")) is int
                and payload.get("phase") in ("active","finished")):
            raise ValueError("Invalid game transfer.")
        peer=dict(host=client,port=port,name=fg.name(payload.get("name")))
        photo_sync._peer_address(peer)
        with self.lock:
            # Retry of an acknowledged-but-lost receipt is harmless.
            if self.match and self.match.get("cap")==cap:return
            existing=self.match
            replacing=(existing and not existing["host"] and existing["id"]==mid
                and existing["peer"]["host"]==client and existing.get("cap",mid)==payload.get("replaces")
                and existing["phase"] in ("active","finished"))
            if self.occupied() and not replacing:raise ValueError("Destination already has a game.")
            self.remember_finished()
            self.match=dict(id=mid,cap=cap,key=bytes.fromhex(key),host=False,peer=peer,
                game=game,phase=payload["phase"],state=state,seats=seats,
                room=fg.name(payload.get("room")),transferred=True)

    def _handoff(self,m,seats,peer_id,selection,source_cap=None):
        if m["phase"] not in ("active","finished"):raise ValueError("Only a started game can transfer.")
        self._enhance(m)
        if selection=="both" and len(seats)==2:chosen=list(seats)
        elif type(selection) is int and selection in seats:chosen=[selection]
        elif len(seats)==1 and selection is None:chosen=list(seats)
        else:raise ValueError("Select which player to transfer.")
        remaining=[s for s in seats if s not in chosen]
        if source_cap and peer_id==self.instance:
            if not self.local_available():raise ValueError("Destination is no longer available.")
            m["seats"]=sorted(set(m["seats"]+chosen))
            if remaining:m["routes"][source_cap]["seats"]=remaining
            else:m["routes"].pop(source_cap,None)
            m["transferred"]=True
            return self._view(m,remaining,True)
        peer=self.peer_lookup(peer_id)
        if peer is None:raise ValueError("Destination is no longer available.")
        target_cap=next((k for k,r in m["routes"].items() if r["peer"].get("id")==peer_id
            or (r["peer"]["host"],r["peer"]["port"])==(peer["host"],peer["port"])),None)
        if source_cap and target_cap==source_cap:raise ValueError("Already on that screen.")
        target_seats=sorted(set(chosen+(m["routes"][target_cap]["seats"] if target_cap else [])))
        pin,local_name,port=self.credentials()
        cap=secrets.token_hex(16);key=secrets.token_bytes(32)
        other_names=[r["peer"]["name"] for r in m["routes"].values() if any(x not in target_seats for x in r["seats"])]
        if any(x not in target_seats for x in m["seats"]):other_names.append(local_name)
        # Keep the original rule engine on this server. No chess state or turns
        # are reconstructed from a public snapshot.
        data=dict(handoff=True,id=m["id"],cap=cap,key=key.hex(),game=m["game"],
                  name=local_name,port=port,seats=target_seats,replaces=target_cap,state=m["state"],phase=m["phase"],
                  room=" / ".join(dict.fromkeys(other_names)) or "Same screen")
        for attempt in range(2):
            token,session=photo_sync.open_session(peer,pin,path=fg.SESSION)
            try:
                fg.exchange(peer,fg.INVITE,"X-IHA-Game-Session",token,session,data)
                break
            except (OSError,TimeoutError):
                if attempt:raise
        remaining=[s for s in seats if s not in chosen]
        if source_cap:
            if remaining:m["routes"][source_cap]["seats"]=remaining
            else:m["routes"].pop(source_cap,None)
        else:m["seats"]=remaining
        if target_cap:m["routes"].pop(target_cap,None)
        m["routes"][cap]=dict(peer=peer,key=key,seats=target_seats)
        return self._view(m,remaining,source_cap is not None)

    def _seat_action(self,m,payload,seats):
        action=payload.get("action")
        if action=="status":return
        if action=="forget":
            if m["phase"] not in ("finished","ended","declined"):raise ValueError("Leave the match first.")
            return
        if action=="move":
            player=m["engine"]["turn"]
            if player not in seats:raise ValueError("Wait for the other player.")
        else:player=payload.get("player",seats[0])
        if type(player) is not int or player not in seats:raise ValueError("Invalid player.")
        if len(seats)==2 and action in ("leave","end"):
            m.update(phase="ended",endedBy=player,endReason="end")
            return
        super().host_action(m,payload,player)

    def rpc(self,mid,client,raw,allowed=True):
        with self.lock:
            m=self.match
            if (not m or not m["host"] or mid not in m.get("routes",{})) and self.previous:
                until,old,_=self.previous
                route=old.get("routes",{}).get(mid)
                if until>self.clock() and route and route["peer"]["host"]==client:
                    key=route["key"];p=photo_sync.unseal(key,raw,b":game:"+fg.RPC.encode())
                    if p.get("action") in ("status","leave","end","forget"):
                        return fg.response(key,raw,{"ok":True,"match":self._view(old,route["seats"],True)})
            if m and m["host"]:
                # Preserve standard invite/end behavior for untouched matches.
                route=m.get("routes",{}).get(mid)
                if "routes" not in m and m["id"]==mid and m["peer"].get("host")==client:
                    payload=photo_sync.unseal(m["key"],raw,b":game:"+fg.RPC.encode())
                    if payload.get("action")=="transfer":
                        self._enhance(m);route=m["routes"][mid]
                if route and route["peer"]["host"]==client:
                    key=route["key"];p=photo_sync.unseal(key,raw,b":game:"+fg.RPC.encode())
                    try:
                        act=p.get("action");seats=route["seats"]
                        if not allowed and not (not m["seats"] and self.headless_allowed()) and act not in ("status","leave","end","forget"):
                            raise ValueError("Games unavailable on original screen.")
                        if act=="transfer":
                            result=self._handoff(m,seats,p.get("peerId"),p.get("selection"),mid)
                        else:
                            self._seat_action(m,p,seats)
                            result=self._view(m,seats,True)
                        return fg.response(key,raw,{"ok":True,"match":result})
                    except Exception as e:
                        return fg.response(key,raw,{"ok":False,"error":str(e)[:160]})
                if "routes" in m:
                    raise ValueError("Match capability no longer available.")
        return super().rpc(mid,client,raw,allowed)

    def local_action(self,payload):
        action=payload.get("action")
        with self.lock:
            m=self.match
            if not m or m["id"]!=payload.get("id"):raise ValueError("Match unavailable.")
            if m["host"] and (action=="transfer" or "seats" in m):
                self._enhance(m)
                seats=m["seats"]
                if not seats:raise ValueError("Game has moved to another screen.")
                if action=="transfer":return self._handoff(m,seats,payload.get("peerId"),payload.get("selection"))
                self._seat_action(m,payload,seats)
                if action=="forget":
                    # Retain authoritative terminal board for remote clients.
                    m["seats"]=[];return {}
                return self.snapshot()
            special=not m["host"] and ("seats" in m or action=="transfer")
            if special:
                if action=="forget":
                    self.match=None;return {}
                if action=="transfer":m["transfer_epoch"]=m.get("transfer_epoch",0)+1
                epoch=m.get("transfer_epoch",0)
                cap=m.get("cap",m["id"])
                data={k:payload[k] for k in ("action","move","revision","player","peerId","selection") if k in payload}
        if not special:return super().local_action(payload)
        reply=fg.exchange(m["peer"],fg.RPC,"X-IHA-Game-Match",cap,m["key"],data)["match"]
        with self.lock:
            if self.match is not m or epoch!=m.get("transfer_epoch",0):return self.snapshot()
            if not reply:
                if action=="transfer":self.match=None;return {}
                raise ValueError("Match unavailable.")
            if reply.get("id")!=m["id"] or reply.get("game")!=m["game"]:raise ValueError("Invalid match reply.")
            if (reply.get("state") or {}).get("revision",-1)<(m.get("state") or {}).get("revision",-1):
                return self.snapshot()
            m["phase"]=reply["phase"];m["state"]=reply.get("state",m.get("state"))
            m["seats"]=[0,1] if reply.get("local") else [reply["player"]]
            m["room"]=reply["room"]
            if m["phase"]=="ended":m.update(endedBy=reply["endedBy"],endReason=reply["endReason"])
            return self.snapshot()
