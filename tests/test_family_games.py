"""Rules, volatile matches, authenticated transport and actual native UI."""
import copy
import json
import os
import sys
import threading
import time
import unittest
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch, Mock
import family_games as fg
import game_rules as rules
import photo_sync
import server
import draw_pad
from test_web_mirror import handler

def move(s,a,b,p=""):
    rules.apply(s,[a,b,p],s["turn"])

def chess_at(board,turn=0,castle="",ep=-1):
    s=rules.initial("chess");s.update(board=list(board),turn=turn,castle=castle,ep=ep,repetitions={});return s

class RulesTests(unittest.TestCase):
    def test_tic_win_and_draw(self):
        s=rules.initial("tic")
        for i in (0,3,1,4,2):move(s,-1,i)
        self.assertEqual(s["result"],"0")
        self.assertEqual(rules.legal(s),[])
        with self.assertRaises(ValueError):move(s,-1,5)
        s=rules.initial("tic")
        for i in (0,1,2,4,3,5,7,6,8):move(s,-1,i)
        self.assertEqual(s["result"],"draw")
    def test_connect_four_gravity_and_win(self):
        s=rules.initial("four")
        for i in (0,1,0,1,0,1,0):move(s,-1,i)
        self.assertEqual(s["result"],"0")
        self.assertEqual([s["board"][i] for i in (14,21,28,35)],["X"]*4)
        s=rules.initial("four")
        for i in (0,0,0,0,0,0):move(s,-1,i)
        self.assertNotIn([-1,0,""],rules.legal(s))
    def test_checkers_forced_capture_chain_and_crown(self):
        s=rules.initial("checkers");s["board"]=["."]*64
        for i,p in [(42,"w"),(35,"b"),(21,"b"),(53,"w"),(1,"b")]:s["board"][i]=p
        self.assertEqual(rules.legal(s),[[42,28,""]])
        move(s,42,28);self.assertEqual(s["turn"],0);self.assertEqual(s["forced"],28)
        move(s,28,14);self.assertEqual(s["turn"],1);self.assertEqual(s["board"][21],".")
        s=rules.initial("checkers");s["board"]=["."]*64;s["board"][10]="w";s["board"][44]="b"
        move(s,10,1);self.assertEqual(s["board"][1],"W")
    def test_chess_opening_count_and_fools_mate(self):
        s=rules.initial("chess")
        self.assertEqual(len(rules.legal(s)),20)
        count=0
        for m in rules.legal(s):
            c=copy.deepcopy(s);rules.apply(c,m,0);count+=len(rules.legal(c))
        self.assertEqual(count,400)
        for a,b in [(53,45),(12,28),(54,38),(3,39)]:move(s,a,b)
        self.assertEqual(s["result"],"1");self.assertTrue(rules.public(s)["check"])
    def test_en_passant_castle_promotion_and_stalemate(self):
        s=rules.initial("chess")
        for a,b in [(52,36),(8,16),(36,28),(11,27)]:move(s,a,b)
        self.assertIn([28,19,""],rules.legal(s));move(s,28,19)
        self.assertEqual(s["board"][27],".")
        s=chess_at("r...k..r"+"."*48+"R...K..R",castle="KQkq")
        self.assertIn([60,62,""],rules.legal(s));move(s,60,62)
        self.assertEqual(s["board"][61],"R");self.assertEqual(s["board"][62],"K")
        s=chess_at("....kr.."+"."*48+"R...K..R",castle="KQ")
        self.assertNotIn([60,62,""],rules.legal(s))
        b=["."]*64;b[60]="K";b[4]="k";b[8]="P"
        s=chess_at(b);self.assertEqual({m[2] for m in rules.legal(s) if m[:2]==[8,0]},set("qrbn"))
        move(s,8,0,"n");self.assertEqual(s["board"][0],"N");self.assertEqual(s["result"],"draw")
    def test_chess_repetition_and_pin(self):
        s=rules.initial("chess")
        for _ in range(2):
            for a,b in [(62,45),(6,21),(45,62),(21,6)]:move(s,a,b)
        self.assertEqual(s["result"],"draw")
        b=["."]*64
        for i,p in ((60,"K"),(52,"R"),(4,"r"),(0,"k")):b[i]=p
        s=chess_at(b);self.assertNotIn([52,51,""],rules.legal(s))

class TransportTests(unittest.TestCase):
    def test_expiry_exactly_60_seconds_and_busy(self):
        clock=[10.];g=fg.Games(lambda:clock[0])
        payload=dict(id="a"*32,key="b"*64,game="chess",name="Kitchen",port=8080,ttl=60)
        g.receive_invite("192.168.1.20",payload)
        self.assertEqual(g.snapshot()["remaining"],60)
        with self.assertRaises(ValueError):g.receive_invite("192.168.1.21",payload)
        clock[0]=69.99;self.assertGreater(g.snapshot()["remaining"],0)
        clock[0]=70.;self.assertEqual(g.snapshot(),{})
        with self.assertRaises(ValueError):g.local_action({"id":"a"*32,"action":"accept"})
        self.assertEqual(fg.Games().snapshot(),{})

    def test_real_encrypted_lan_invite_accept_move_and_result(self):
        host,guest=fg.Games(),fg.Games()
        with patch.object(photo_sync,"lan_ip",return_value=True), patch.object(server,"_photo_sync_pin",return_value="4321"), patch.object(server,"_games_allowed",return_value=True):
            http=ThreadingHTTPServer(("127.0.0.1",0),server.SmartThermostatHandler)
            t=threading.Thread(target=http.serve_forever,daemon=True);t.start()
            port=http.server_address[1];peer=dict(host="127.0.0.1",port=port,id=server._HOUSE_ID,name="Bedroom")
            try:
                with patch.object(server,"_GAME_CENTER",guest):
                    m=host.invite(peer,"tic","4321","Kitchen",port)
                    self.assertEqual(m["phase"],"waiting")
                    self.assertEqual(guest.snapshot()["room"],"Kitchen")
                    self.assertNotIn("key",guest.snapshot())
                with patch.object(server,"_GAME_CENTER",host):
                    mid=m["id"]
                    def guest_act(action,**kwargs):return guest.local_action(dict(id=mid,action=action,**kwargs))
                    self.assertEqual(guest_act("accept")["phase"],"active")
                    self.assertEqual(host.snapshot()["player"],0)
                    self.assertEqual(guest.snapshot()["player"],1)
                    with self.assertRaises(ValueError):guest_act("move",move=[-1,0,""],revision=0)
                    for i in (0,1):
                        host.local_action(dict(id=mid,action="move",move=[-1,i,""],revision=2*i))
                        m=guest_act("status")
                        self.assertEqual(m["state"]["board"][i],"X")
                        guest_act("move",move=[-1,3+i,""],revision=2*i+1)
                    host.local_action(dict(id=mid,action="move",move=[-1,2,""],revision=4))
                    host.local_action(dict(id=mid,action="forget"))
                    self.assertEqual(guest_act("status")["state"]["result"],"0")
                    self.assertEqual(guest_act("forget"),{})
                    self.assertEqual(host.snapshot(),{})
            finally:http.shutdown();http.server_close();t.join(1)
    def test_authenticated_host_and_guest_end_with_lost_push_fallback(self):
        # Real encrypted HTTP, switching the single test listener to the
        # receiving panel for each direction (production uses two listeners).
        with patch.object(photo_sync,"lan_ip",return_value=True), patch.object(server,"_photo_sync_pin",return_value="4321"), patch.object(server,"_games_allowed",return_value=True):
            http=ThreadingHTTPServer(("127.0.0.1",0),server.SmartThermostatHandler)
            t=threading.Thread(target=http.serve_forever,daemon=True);t.start()
            port=http.server_address[1];peer=dict(host="127.0.0.1",port=port,id=server._HOUSE_ID,name="Bedroom")
            try:
                for terminator,finished,drop_push in ((0,False,False),(1,False,False),(0,True,False),(1,True,False),(0,False,True)):
                    with self.subTest(terminator=terminator,finished=finished,drop_push=drop_push):
                        host,guest=fg.Games(),fg.Games()
                        with patch.object(server,"_GAME_CENTER",guest):
                            mid=host.invite(peer,"tic","4321","Kitchen",port)["id"]
                        with patch.object(server,"_GAME_CENTER",host):
                            guest.local_action(dict(id=mid,action="accept"))
                            if finished:
                                for i in (0,1):
                                    host.local_action(dict(id=mid,action="move",move=[-1,i,""],revision=2*i))
                                    guest.local_action(dict(id=mid,action="move",move=[-1,3+i,""],revision=2*i+1))
                                host.local_action(dict(id=mid,action="move",move=[-1,2,""],revision=4))
                                self.assertEqual(guest.local_action(dict(id=mid,action="status"))["phase"],"finished")
                        if terminator==0:
                            with patch.object(server,"_GAME_CENTER",guest):
                                if drop_push:
                                    with patch.object(fg,"exchange",side_effect=OSError("peer temporarily offline")):
                                        host.local_action(dict(id=mid,action="leave"))
                                    self.assertEqual(guest.snapshot()["phase"],"active")
                                    with patch.object(server,"_GAME_CENTER",host):
                                        guest.local_action(dict(id=mid,action="status"))
                                else:
                                    host.local_action(dict(id=mid,action="end" if finished else "leave"))
                        else:
                            with patch.object(server,"_GAME_CENTER",host):
                                guest.local_action(dict(id=mid,action="end" if finished else "leave"))
                        for center in (host,guest):
                            snapshot=center.snapshot()
                            self.assertEqual(snapshot["phase"],"ended")
                            self.assertEqual(snapshot["endedBy"],terminator)
                            self.assertEqual(snapshot["endReason"],"end" if finished else "resign")
                            self.assertEqual(snapshot["state"]["result"],"0" if finished else str(1-terminator))
                            self.assertFalse(center.occupied())
                        # A normal local cleanup does not lose the final result for a late guest.
                        host.local_action(dict(id=mid,action="forget"))
                        self.assertEqual(host.snapshot(),{})
                        self.assertEqual(host.previous[2]["phase"],"ended")
            finally:http.shutdown();http.server_close();t.join(1)

    def test_end_notice_authenticated_idempotent_and_ignores_stale_reply(self):
        host,guest=fg.Games(),fg.Games()
        mid="a"*32;key=b"x"*32;peer={"host":"192.168.1.10","port":8080,"name":"Room"}
        engine=rules.initial("tic")
        guest.match=dict(id=mid,key=key,host=False,peer=peer,game="tic",phase="active",state=rules.public(engine))
        stale=dict(guest.snapshot())
        terminal=dict(action="end_notice",endedBy=0,endReason="resign",state=rules.public(engine))
        raw=photo_sync.seal(key,terminal,b":game:"+fg.RPC.encode())
        with self.assertRaises(ValueError):guest.rpc(mid,"192.168.1.11",raw)
        with self.assertRaises(Exception):guest.rpc(mid,peer["host"],photo_sync.seal(b"z"*32,terminal,b":game:"+fg.RPC.encode()))
        def status_race(*args):
            guest.rpc(mid,peer["host"],raw,allowed=False)
            return {"match":stale}
        with patch.object(fg,"exchange",side_effect=status_race):
            self.assertEqual(guest.local_action(dict(id=mid,action="status"))["phase"],"ended")
        guest.rpc(mid,peer["host"],raw)
        self.assertEqual(guest.snapshot()["phase"],"ended")
        self.assertFalse(guest.occupied())

    def test_slow_status_does_not_block_move_or_revert_board(self):
        # Status snapshots the old revision, then stalls on the LAN. An actual
        # local API move must complete before the old status is released.
        host,guest=fg.Games(),fg.Games()
        mid="a"*32;key=b"x"*32;peer={"host":"192.168.1.10","port":8080,"name":"Room"}
        engine=rules.initial("tic");rules.apply(engine,[-1,0,""],0)
        host.match=dict(id=mid,key=key,host=True,peer=peer,game="tic",phase="active",
                        engine=engine,state=rules.public(engine))
        guest.match=dict(id=mid,key=key,host=False,peer=peer,game="tic",phase="active",
                         state=copy.deepcopy(rules.public(engine)))
        started=threading.Event();release=threading.Event()
        def exchange(_peer,_path,_header,_mid,_key,data):
            with host.lock:snapshot=host.host_action(host.match,data,1)
            if data["action"]=="status":
                started.set()
                if not release.wait(3):raise RuntimeError("test timed out")
            return {"match":snapshot}
        path=fg.BASE+"/action"
        status=handler(client="127.0.0.1",payload={"id":mid,"action":"status"})
        with patch.object(server,"_GAME_CENTER",guest),patch.object(server,"_games_allowed",return_value=True),patch.object(fg,"exchange",side_effect=exchange):
            thread=threading.Thread(target=server._games_post,args=(status,path),daemon=True);thread.start()
            try:
                self.assertTrue(started.wait(1))
                duplicate=handler(client="127.0.0.1",payload={"id":mid,"action":"status"})
                server._games_post(duplicate,path);duplicate.send_response.assert_called_once_with(409)
                move=handler(client="127.0.0.1",payload={"id":mid,"action":"move","move":[-1,4,""],"revision":1})
                server._games_post(move,path)
                move.send_response.assert_called_once_with(200)
                self.assertEqual(guest.snapshot()["state"]["board"][4],"O")
                self.assertEqual(guest.snapshot()["state"]["revision"],2)
                self.assertFalse(release.is_set())
            finally:
                release.set();thread.join(3)
            status.send_response.assert_called_once_with(200)
            self.assertEqual(json.loads(status.wfile.getvalue())["match"]["state"]["revision"],2)
            self.assertEqual(guest.snapshot()["state"]["board"][4],"O")

    def test_remote_local_api_denied_and_pin_lock(self):
        with patch.object(server,"_games_allowed",return_value=False):
            for ip in ("192.168.1.8","127.0.0.1"):
                h=handler(client=ip,payload={"action":"move"})
                server._games_post(h,fg.BASE+"/action")
                self.assertNotEqual(h.send_response.call_args.args[0],200)
        self.assertEqual(draw_pad.locks({"appLocks":{"games":True}})["games"],True)

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"native_app"))
from PyQt5.QtCore import QTimer, QCoreApplication, QEvent, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication,QPushButton,QLabel,QToolButton
import main
import apps_ui
from camera_view import CameraController,CameraScreen

class GamesUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def test_board_selection_and_banner_expiry_priority(self):
        with ExitStack() as stack:
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state","poll_visible_page_now","refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async"):
                stack.enter_context(patch.object(main.MainWindow,name,lambda *a,**k:None))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            stack.enter_context(patch.object(CameraController,"tick",lambda *a:None))
            stack.enter_context(patch.object(CameraScreen,"poll",lambda *a:None))
            stack.enter_context(patch.object(apps_ui.AppsController,"submit",lambda *a,**k:False))
            w=main.MainWindow()
            try:
                for timer in w.findChildren(QTimer):timer.stop()
                w.resize(1000,620);w.show();self.app.processEvents()
                c=w.apps_controller;g=c.games
                self.assertIn("games",c.page.tiles)
                invite=dict(id="a"*32,phase="incoming",room="Kitchen",game="chess",remaining=60,player=1)
                g.update(invite);self.app.processEvents()
                self.assertTrue(g.banner.isVisible());self.assertEqual(w._button_at_touch_point(g.b_accept.mapToGlobal(g.b_accept.rect().center())),g.b_accept)
                with patch.object(w,"camera_presentation_active",return_value=True):
                    g.reconcile_banner();self.assertFalse(g.banner.isVisible())
                g.deadline=time.monotonic()-1;g.expired();self.assertFalse(g.banner.isVisible());self.assertEqual(g.match,{})
                g.update(invite);self.assertFalse(g.banner.isVisible())
                w.set_page("Apps");g.match=dict(id="b"*32,phase="active",room="Bedroom",game="chess",player=0,state=rules.public(rules.initial("chess")))
                g.open();self.app.processEvents()
                self.assertEqual(len(g.board.cells),64)
                self.assertLessEqual(g.board.geometry().bottom(),620)
                g.tap(52);self.assertEqual(g.selected,52)
                with patch.object(g,"send") as send:
                    g.tap(36);send.assert_called_once_with("move",move=[52,36,""],revision=0)
                if os.environ.get("GAME_SCREENSHOT"):w.grab().save(os.environ["GAME_SCREENSHOT"])
                c.close();self.assertIsNone(g.board)
                # Four illustrated launcher tiles, not text-only buttons.
                g.match={};w.resize(800,480);g.open();self.app.processEvents()
                tiles=[b for b in c.surface.findChildren(QPushButton) if b.isVisible() and b.accessibleName() in rules.GAMES.values()]
                self.assertEqual(len(tiles),4)
                self.assertEqual(len({b.icon().cacheKey() for b in tiles}),4)
                self.assertTrue(all(not b.icon().isNull() and b.size()==c.page.tiles["games"][0].size() for b in tiles))
                self.assertTrue(all(b.mapTo(c.surface,b.rect().bottomRight()).x()<w.width() for b in tiles))
                if os.environ.get("GAME_LOBBY_SCREENSHOT"):w.grab().save(os.environ["GAME_LOBBY_SCREENSHOT"])
                def room_scan(name,work,done,failed=None):
                    if name=="game-discover":
                        done({"peers":[{"id":"room1","name":"Kitchen"},{"id":"room2","name":"Bedroom"}]})
                        return True
                    return False
                with patch.object(c,"submit",side_effect=room_scan):
                    QTest.mouseClick(next(b for b in tiles if b.accessibleName()=="Connect Four"),Qt.LeftButton)
                self.assertEqual(g.choice,"four");self.app.processEvents()
                rooms=[b for b in c.surface.findChildren(QToolButton) if b.isVisible() and b.accessibleName().startswith("Invite ")]
                self.assertEqual(len(rooms),2)
                self.assertTrue(all(not b.icon().isNull() and b.width()<200 for b in rooms))
                self.assertEqual(rooms[0].mapTo(c.surface,rooms[0].rect().topLeft()).y(),
                                 rooms[1].mapTo(c.surface,rooms[1].rect().topLeft()).y())
                if os.environ.get("ROOM_PICKER_SCREENSHOT"):w.grab().save(os.environ["ROOM_PICKER_SCREENSHOT"])
                with patch.object(g,"command") as invite_room:
                    QTest.mouseClick(rooms[0],Qt.LeftButton)
                    invite_room.assert_called_once_with("/api/apps/games/invite",{"peerId":"room1","game":"four"})
                g.back_to_lobby()
                # Actual touchscreen tap during a stalled background status.
                engine=rules.initial("tic");rules.apply(engine,[-1,0,""],0)
                slow=dict(id="2"*32,phase="active",room="Bedroom",game="tic",player=1,state=rules.public(engine))
                g.match=copy.deepcopy(slow);g.show_view(force=True);c.reconcile();self.app.processEvents()
                resign=next(b for b in c.surface.findChildren(QPushButton) if b.isVisible() and b.accessibleName()=="Resign")
                self.assertEqual(resign.width(),resign.height())
                self.assertLess(resign.mapTo(c.surface,resign.rect().bottomRight()).y(),c.surface.height()*.8)
                self.assertEqual(c.status_timer.interval(),350)
                if os.environ.get("RESIGN_SCREENSHOT"):w.grab().save(os.environ["RESIGN_SCREENSHOT"])
                jobs={}
                def deferred(name,work,done,failed=None):
                    jobs[name]=(done,failed);return True
                with patch.object(c,"submit",side_effect=deferred):
                    g.send("status",quiet=True)
                    self.assertTrue(g.refreshing);self.assertFalse(g.inflight)
                    self.assertNotIn("Sending",g.error_text.text())
                    QTest.mouseClick(g.board.cells[4],Qt.LeftButton)
                    self.assertTrue(g.inflight);self.assertIn("game-command",jobs)
                    self.assertEqual(g.board.cells[4].piece,"O")
                    self.assertEqual(g.board.cells[4].mark,"pending")
                    self.assertEqual(g.match["state"]["board"][4],".")  # preview only
                    jobs["game-status"][0]({"match":copy.deepcopy(slow)})
                    self.assertTrue(g.inflight)
                    self.assertEqual(g.board.cells[4].mark,"pending")
                    rules.apply(engine,[-1,4,""],1)
                    jobs["game-command"][0]({"match":{**slow,"state":rules.public(engine)}})
                    self.assertFalse(g.inflight);self.assertIsNone(g.pending_move)
                    self.assertEqual(g.match["state"]["board"][4],"O")
                    self.assertNotEqual(g.board.cells[4].mark,"pending")
                    g.update(slow)
                    self.assertEqual(g.match["state"]["revision"],2)
                c.close();c.reconcile();self.assertEqual(c.status_timer.interval(),1000)
                g.match={};g.open()
                # Explicit end clears either player's visible board and goes
                # home, while a natural finish remains to show its result.
                g.match=dict(id="c"*32,phase="active",room="Bedroom",game="tic",player=1,state=rules.public(rules.initial("tic")))
                g.show_view(force=True)
                completed=copy.deepcopy(g.match);completed["phase"]="finished";completed["state"]["result"]="0"
                g.update(completed);self.assertIsNotNone(g.board);self.assertEqual(w.current_name,"Apps")
                terminal={**completed,"phase":"ended","endedBy":0,"endReason":"end"}
                g.update(terminal);self.assertEqual(w.current_name,"Thermostat");self.assertEqual(c.mode,"");self.assertIsNone(g.board)
                w.set_page("Apps");g.open()
                g.update(terminal);self.assertEqual(c.mode,"games");self.assertEqual(w.current_name,"Apps")
                g.update(completed);self.assertIsNone(g.board)  # stale response cannot resurrect a finished board
                # Starting a new game locally stays in its menu; the same
                # terminal snapshot on the other panel still goes home.
                active=dict(id="d"*32,phase="finished",room="Bedroom",game="tic",player=0,state=completed["state"])
                g.update(active)
                g.inflight=True
                g.send("end",new_game=True)
                self.assertEqual(g.pending_end,(active["id"],"end",True))
                g.inflight=False
                with patch.object(g,"send") as send:
                    g.flush_end()
                    send.assert_called_once_with("end",new_game=True)
                self.assertIsNone(g.pending_end)
                g.update({**active,"phase":"ended","endedBy":0,"endReason":"end"},new_game=True)
                self.assertEqual(c.mode,"games");self.assertIsNone(g.board)
                # Camera remains in charge and returns to Thermostat after end.
                g.update({**active,"id":"e"*32,"phase":"active"})
                w.camera_controller.prior="Apps"
                with patch.object(w,"camera_trigger_active",return_value=True),patch.object(w,"set_page") as switch:
                    g.update({**active,"id":"e"*32,"phase":"ended","endedBy":1,"endReason":"resign"})
                    switch.assert_not_called()
                    self.assertEqual(w.camera_controller.prior,"Thermostat")
                w.camera_controller.prior=None;self.assertEqual(c.mode,"")
                # Ending a background match must not dismiss unsent drawing.
                w.set_page("Apps");c.open_draw();canvas=c.canvas
                g.update({**active,"id":"f"*32,"phase":"ended","endedBy":1,"endReason":"resign"})
                self.assertIs(c.canvas,canvas);self.assertEqual(c.mode,"draw")
                c.close()
            finally:
                self.app.removeEventFilter(w);w.close();w.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete);self.app.processEvents()
