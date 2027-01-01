import unittest
from unittest.mock import patch
import copy
import screen_games
import game_rules
import family_games as fg
import photo_sync

class SharedScreenTests(unittest.TestCase):
    def setUp(self):
        self.a=screen_games.ScreenGames();self.b=screen_games.ScreenGames();self.c=screen_games.ScreenGames()
        self.peers={i:dict(id=i,host="192.168.1."+str(n),port=8080,name=i) for n,i in enumerate("abc",10)}
        self.centers=dict(a=self.a,b=self.b,c=self.c)
        for name,center in self.centers.items():
            center.instance=name;center.credentials=lambda n=name:("1234",n,8080)
            center.peer_lookup=lambda i:self.peers.get(i)
        def exchange(peer,path,header,token,key,data):
            target=self.centers[peer["id"]]
            if path==fg.INVITE:
                target.receive_invite(self.peers["a"]["host"],data)
                return {"ok":True}
            # RPC is directed at the original authority. Resolve the sender
            # from its currently granted capability, not the payload.
            source=next(p["peer"]["host"] for cap,p in self.a.match["routes"].items() if cap==token)
            raw=photo_sync.seal(key,data,b":game:"+path.encode())
            result=target.rpc(token,source,raw)
            import hashlib
            reply=photo_sync.unseal(key,result,b":game-reply:"+hashlib.sha256(raw).digest())
            if not reply["ok"]:raise ValueError(reply["error"])
            return reply
        # The destination sees the origin's address. Its guest RPC uses this
        # real addr, while test routing maps names to fake transport endpoints.
        self._patches=[patch.object(photo_sync,"open_session",return_value=("token",b"x"*32)),
                       patch.object(fg,"exchange",side_effect=exchange)]
        for p in self._patches:p.start();self.addCleanup(p.stop)
        self.a.local_start("chess","a")
        self.mid=self.a.snapshot()["id"]

    def action(self,center,action,**kwargs):
        return center.local_action(dict(id=self.mid,action=action,**kwargs))

    def fix_guest_peer(self,guest):
        guest.match["peer"].update(self.peers["a"])

    def test_local_dual_and_whole_transfer_and_return(self):
        self.assertTrue(self.a.snapshot()["local"])
        self.action(self.a,"move",revision=0,move=[52,36,""])
        self.action(self.a,"move",revision=1,move=[12,28,""])
        expected=copy.deepcopy(self.a.match["engine"])
        result=self.action(self.a,"transfer",peerId="b",selection="both")
        self.assertEqual(result,{})
        self.fix_guest_peer(self.b)
        self.assertTrue(self.b.snapshot()["local"])
        self.assertEqual(self.a.match["engine"],expected)
        self.assertEqual(self.action(self.b,"move",revision=2,move=[62,45,""])["state"]["revision"],3)
        self.assertEqual(self.action(self.b,"transfer",peerId="a",selection="both"),{})
        self.assertTrue(self.a.snapshot()["local"])
        self.assertEqual(self.a.snapshot()["state"]["revision"],3)
        self.assertFalse(self.b.snapshot())

    def test_split_then_transfer_remote_seat(self):
        self.action(self.a,"transfer",peerId="b",selection=1)
        self.fix_guest_peer(self.b)
        self.assertFalse(self.a.snapshot()["local"])
        self.assertEqual(self.a.snapshot()["player"],0)
        self.assertEqual(self.b.snapshot()["player"],1)
        self.action(self.a,"move",revision=0,move=[52,36,""])
        self.action(self.b,"status")
        self.action(self.b,"move",revision=1,move=[12,28,""])
        self.action(self.b,"transfer",peerId="c",selection=1)
        self.fix_guest_peer(self.c)
        self.assertEqual(self.c.snapshot()["state"]["revision"],2)
        self.assertFalse(self.b.snapshot())
        with self.assertRaises(ValueError):self.action(self.c,"move",revision=2,move=[6,21,""])
        self.action(self.a,"move",revision=2,move=[62,45,""])
        self.action(self.c,"status")
        self.assertEqual(self.action(self.c,"move",revision=3,move=[6,21,""])["state"]["revision"],4)

    def test_merge_both_players_onto_existing_opponent_screen(self):
        self.action(self.a,"transfer",peerId="b",selection=1)
        self.fix_guest_peer(self.b)
        self.action(self.a,"move",revision=0,move=[52,36,""])
        self.assertEqual(self.action(self.a,"transfer",peerId="b",selection=0),{})
        self.fix_guest_peer(self.b)
        self.assertTrue(self.b.snapshot()["local"])
        self.assertEqual(self.action(self.b,"move",revision=1,move=[12,28,""])["state"]["revision"],2)

    def test_busy_destination_does_not_discard_source(self):
        self.b.local_start("tic","b")
        with self.assertRaises(ValueError):self.action(self.a,"transfer",peerId="b",selection="both")
        self.assertTrue(self.a.snapshot()["local"])
        self.assertEqual(self.a.snapshot()["state"]["revision"],0)
        self.assertEqual(self.b.snapshot()["game"],"tic")

    def test_failed_delivery_keeps_original(self):
        with patch.object(fg,"exchange",side_effect=OSError("offline")):
            with self.assertRaises(OSError):self.action(self.a,"transfer",peerId="b",selection="both")
        self.assertTrue(self.a.snapshot()["local"])
        self.assertEqual(self.a.match["routes"],{})

if __name__=="__main__":unittest.main()
