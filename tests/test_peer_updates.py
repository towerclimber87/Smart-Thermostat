"""House discovery + firmware fan-out tests; no real firmware installs."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog
import main
from update_dialog import FetchUpdateDialog
from theme import current_theme, set_ui_theme
import peer_updates as pu
import server
from test_web_mirror import handler


def peer(n):
    return {"id":f"{n:032x}","host":f"192.168.1.{n+10}","port":8080,"name":f"Panel {n}"}


class PeerUpdateTests(unittest.TestCase):
    def test_discovery_validation_dedup_and_local_addresses(self):
        rows=[peer(1),peer(1),{**peer(2),"host":"8.8.8.8"},{**peer(3),"host":"127.0.0.1"},
              {**peer(4),"port":"8080"}, {**peer(5),"id":"bad"}, {**peer(6),"host":peer(1)["host"]}, peer(7)]
        self.assertEqual(pu.discovered_update_peers({"ok":True,"peers":rows}),[peer(1),peer(7)])
        with self.assertRaises(ValueError):
            pu.discovered_update_peers({"ok":False,"peers":[]})

    def test_peer_identity_check_precedes_update_and_no_retry(self):
        target=peer(1)
        with patch.object(pu,"_post",side_effect=[{"ok":True,"id":target["id"]},{"ok":True,"started":True}]) as post:
            self.assertEqual(pu.fetch_peer_update(target),"started")
            self.assertEqual(post.call_args_list[0].args[1],"/api/house/panel")
            self.assertEqual(post.call_args_list[1].args[1:],("/api/system/fetch-update",{"houseId":target["id"]}))
        with patch.object(pu,"_post",return_value={"ok":True,"id":peer(2)["id"]}) as post:
            with self.assertRaises(ValueError):
                pu.fetch_peer_update(target)
            self.assertEqual(post.call_count,1)
        with patch.object(pu,"_post",side_effect=[{"ok":True,"id":target["id"]},TimeoutError("disconnected")]) as post:
            self.assertFalse(pu.fetch_peer_updates([target])[0]["ok"])
            self.assertEqual(post.call_count,2)

    def test_direct_http_no_redirect_and_acknowledgment(self):
        connection=Mock()
        response=Mock(status=302)
        response.read.return_value=b'{"ok":true,"started":true}'
        connection.getresponse.return_value=response
        with patch.object(pu.http.client,"HTTPConnection",return_value=connection) as http:
            with self.assertRaises(RuntimeError):
                pu._post(peer(1),"/api/system/fetch-update",{},timeout=8)
            http.assert_called_once_with(peer(1)["host"],8080,timeout=8)
            connection.request.assert_called_once()
            connection.close.assert_called_once()

    def test_all_attempted_even_if_a_peer_is_unreachable(self):
        def send(target):
            if target["id"]==peer(2)["id"]:
                raise OSError("offline")
            return "started" if target["id"]==peer(1)["id"] else "already running"
        with patch.object(pu,"fetch_peer_update",side_effect=send) as send_mock:
            results=pu.fetch_peer_updates([peer(1),peer(2),peer(3)])
            self.assertEqual([r["status"] for r in results],["started","not confirmed","already running"])
            self.assertEqual(send_mock.call_count,3)

    def test_receiving_updated_peer_rejects_stale_identity(self):
        for client,payload,code in [
                ("192.168.1.22",{"houseId":"stale"},409),
                ("8.8.8.8",{"houseId":server._HOUSE_ID},403),
                ("192.168.1.22",{"houseId":server._HOUSE_ID},200),
                ("127.0.0.1",{},200)]:
            h=handler(client=client,payload=payload)
            h.path="/api/system/fetch-update"
            with patch.object(server,"_fetch_update_payload",return_value={"ok":True,"started":True}) as updater:
                server.SmartThermostatHandler.do_POST(h)
                h.send_response.assert_called_once_with(code)
                self.assertEqual(updater.call_count,int(code==200))


class UpdateFlowTests(unittest.TestCase):
    def flow(self, peers, choice, *, fail_discovery=False, fail_peer=False, failure_choice=FetchUpdateDialog.CANCEL):
        log=[]
        ui=SimpleNamespace(navigation_locked=False,_thermal_protection_active=False,
                           s=SimpleNamespace(api=Mock()),toast=Mock(),confirm_fetch_all=Mock(return_value=choice),
                           confirm_fetch_local_after_discovery_failure=Mock(return_value=failure_choice))
        def get(path, **kw):
            log.append("discover")
            if fail_discovery:
                raise OSError("offline")
            return {"ok":True,"peers":peers}
        def post(path, body, **kw):
            self.assertEqual(path,"/api/system/fetch-update")
            log.append("local")
            return {"ok":True,"started":True}
        def send(rows):
            log.append("peers")
            return [{"name":r["name"],"status":"not confirmed" if fail_peer else "started","ok":not fail_peer,"error":"offline"} for r in rows]
        def run_async(name, worker, done, failed):
            try:
                result=worker()
            except Exception as exc:
                failed(str(exc))
            else:
                done(result)
        ui.run_async=run_async
        ui.s.api.get.side_effect=get
        ui.s.api.post.side_effect=post
        with patch.object(main,"fetch_peer_updates",side_effect=send):
            main.MainWindow.do_fetch_update(ui)
        return ui,log

    def test_yes_dispatches_peers_before_local_even_if_some_fail(self):
        ui,log=self.flow([peer(1),peer(2)],FetchUpdateDialog.ALL,fail_peer=True)
        self.assertEqual(log,["discover","peers","local"])
        ui.confirm_fetch_all.assert_called_once_with([peer(1),peer(2)])
        self.assertIn("Not confirmed",ui.toast.show_message.call_args.args[0])
        self.assertFalse(ui._fetch_update_flow_busy)

    def test_no_or_single_device_only_updates_local(self):
        ui,log=self.flow([peer(1)],FetchUpdateDialog.LOCAL)
        self.assertEqual(log,["discover","local"])
        ui.confirm_fetch_all.assert_called_once()
        ui,log=self.flow([],FetchUpdateDialog.CANCEL)
        self.assertEqual(log,["discover","local"])
        ui.confirm_fetch_all.assert_not_called()

    def test_discovery_failure_never_silently_launches_all(self):
        ui,log=self.flow([peer(1)],FetchUpdateDialog.ALL,fail_discovery=True)
        self.assertEqual(log,["discover"])
        ui.confirm_fetch_all.assert_not_called()
        self.assertFalse(ui._fetch_update_flow_busy)

    def test_cancel_and_unrecognized_results_never_launch_local_or_remote(self):
        for choice in (FetchUpdateDialog.CANCEL, None, False, "unknown"):
            with self.subTest(choice=choice):
                ui,log=self.flow([peer(1),peer(2)],choice)
                self.assertEqual(log,["discover"])
                ui.s.api.post.assert_not_called()
                self.assertFalse(ui._fetch_update_flow_busy)
                self.assertIn("No update requests sent",ui.toast.show_message.call_args.args[0])
                # A cancellation releases the guard for a subsequent attempt.
                ui.confirm_fetch_all.return_value=FetchUpdateDialog.LOCAL
                main.MainWindow.do_fetch_update(ui)
                self.assertEqual(log,["discover","discover","local"])

    def test_discovery_error_requires_explicit_local_choice(self):
        for choice, expected in [
            (FetchUpdateDialog.CANCEL,["discover"]),
            (FetchUpdateDialog.ALL,["discover"]),
            (FetchUpdateDialog.LOCAL,["discover","local"]),
        ]:
            ui,log=self.flow([peer(1)], FetchUpdateDialog.ALL, fail_discovery=True, failure_choice=choice)
            self.assertEqual(log,expected)
            ui.confirm_fetch_local_after_discovery_failure.assert_called_once()
            self.assertFalse(ui._fetch_update_flow_busy)


class FetchUpdateDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def choose(self, action, *, failed=False):
        def interact():
            dialog=QApplication.activeModalWidget()
            self.assertIsInstance(dialog,FetchUpdateDialog)
            if action == "escape":
                QTest.keyClick(dialog,Qt.Key_Escape)
            elif action == "close":
                dialog.close()
            elif action == "accept":
                # An implicit acceptance still must not select an update.
                dialog.accept()
            else:
                QTest.mouseClick(getattr(dialog,action),Qt.LeftButton)
        QTimer.singleShot(0,interact)
        return FetchUpdateDialog.ask(None,[peer(1),peer(2)],discovery_failed=failed)

    def test_actual_dialog_returns_explicit_three_choices(self):
        self.assertEqual(self.choose("all_button"),FetchUpdateDialog.ALL)
        self.assertEqual(self.choose("local_button"),FetchUpdateDialog.LOCAL)
        self.assertEqual(self.choose("cancel_button"),FetchUpdateDialog.CANCEL)

    def test_escape_close_or_implicit_accept_are_cancel(self):
        for action in ("escape","close","accept"):
            with self.subTest(action=action):
                self.assertEqual(self.choose(action),FetchUpdateDialog.CANCEL)

    def test_discovery_error_dialog_allows_only_local_or_cancel(self):
        self.assertEqual(self.choose("local_button",failed=True),FetchUpdateDialog.LOCAL)
        self.assertEqual(self.choose("cancel_button",failed=True),FetchUpdateDialog.CANCEL)
        self.assertEqual(self.choose("escape",failed=True),FetchUpdateDialog.CANCEL)

    def test_rounded_theme_layout_and_no_auto_default_update(self):
        initial=current_theme()
        self.addCleanup(set_ui_theme,initial)
        for theme in ("glassy","original"):
            set_ui_theme(theme)
            dialog=FetchUpdateDialog([peer(i) for i in range(1,65)])
            dialog.show()
            self.app.processEvents()
            self.assertTrue(dialog.windowFlags() & Qt.FramelessWindowHint)
            self.assertFalse(dialog.mask().contains(dialog.rect().topLeft()))
            self.assertTrue(dialog.mask().contains(dialog.rect().center()))
            self.assertEqual(dialog.device_list.count(),65)
            for button in [dialog.cancel_button,dialog.local_button,dialog.all_button]:
                self.assertFalse(button.autoDefault())
                self.assertFalse(button.isDefault())
                self.assertGreaterEqual(button.height(),58)
                self.assertGreaterEqual(button.width(),button.sizeHint().width())
                self.assertTrue(dialog.rect().contains(button.geometry()))
            dialog.close()
            dialog.deleteLater()

    def test_no_peers_error_has_no_all_button(self):
        dlg=FetchUpdateDialog([],discovery_failed=True)
        self.assertIsNone(dlg.all_button)
        dlg.close()
        dlg.deleteLater()
