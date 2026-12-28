"""Camera configuration, protected snapshot route, bounded playback and trigger navigation."""
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import camera_config as cc
import camera_backend
import server
from test_web_mirror import handler

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))
from PyQt5.QtCore import QTimer, QCoreApplication, QEvent, Qt
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QApplication, QDialog, QWidget, QComboBox
from PyQt5.QtTest import QTest
import main
from camera_view import CameraScreen, CameraController, download_frame
from test_photo_frame import jpeg


def entry(n):
    return {"entityId":f"camera.camera_{n}", "name":f"Camera {n}"}


def config(count=8, size=4, trigger=True):
    return cc.validate({"enabled":True, "cameras":[entry(n) for n in range(count)], "pageSize":size,
                        "triggerEnabled":trigger, "triggers":[{"entityId":"binary_sensor.door","name":"Door","state":"on"},
                             {"entityId":"event.doorbell","name":"Doorbell","state":"*"}],
                        "triggerCameras":[entry(50),entry(51)], "timeoutSeconds":30})


class CameraConfigTests(unittest.TestCase):
    def test_defaults_validation_and_pagination(self):
        self.assertFalse(cc.get({})["enabled"])
        self.assertEqual(cc.page_count(8,4),2)
        self.assertEqual([x["entityId"] for x in cc.page_entries(config()["cameras"],4,1)],
                         [entry(n)["entityId"] for n in range(4,8)])
        for n, shape in ((2,(1,2)),(4,(2,2)),(6,(2,3)),(8,(2,4)),(10,(3,4))):
            self.assertEqual(cc.grid_shape(n),shape)
        for bad in (dict(pageSize=3),dict(pageSize=True),dict(cameras=[]),dict(triggerCameras=[entry(0),entry(1),entry(2)]),
                    dict(triggers=[]),dict(timeoutSeconds=0),dict(cameras=[{"entityId":"http://bad","name":"bad"}])):
            with self.assertRaises(ValueError):
                cc.validate({**config(),**bad})
        self.assertIn("camera.camera_50",cc.allowed_ids(config()))
        self.assertNotIn("camera.camera_50",cc.allowed_ids(config(trigger=False)))
        self.assertEqual(cc.allowed_ids({"enabled":False}),set())

    def test_trigger_any_entry_edge_no_startup_or_reconnect_false_trigger(self):
        rules=config()["triggers"]
        e=cc.TriggerEdges()
        self.assertEqual(e.update(rules,{"binary_sensor.door":"on","event.doorbell":"first"}),[])
        self.assertEqual(e.update(rules,{"binary_sensor.door":"on","event.doorbell":"first"}),[])
        self.assertFalse(e.update(rules,{"binary_sensor.door":"off","event.doorbell":"first"}))
        self.assertEqual(e.update(rules,{"binary_sensor.door":"on","event.doorbell":"second"}),
                         ["binary_sensor.door","event.doorbell"])
        self.assertFalse(e.update(rules,{"binary_sensor.door":"unavailable","event.doorbell":"unknown"}))
        self.assertFalse(e.update(rules,{"binary_sensor.door":"on","event.doorbell":"third"}))
        e.reset()
        self.assertFalse(e.update(rules,{"binary_sensor.door":"on"}))

    def test_stale_config_does_not_erase_camera_feature(self):
        original={"camera":config()}
        stale={"camera":cc.get({})}
        server._preserve_panel_settings(stale,original)
        self.assertEqual(stale["camera"],original["camera"])
        explicit={"camera":cc.get({})}
        server._preserve_panel_settings(explicit, original, camera_settings=True)
        self.assertFalse(explicit["camera"]["enabled"])
        with tempfile.TemporaryDirectory() as root, patch.multiple(
                server, PANEL_CONFIG_FILE=Path(root)/"panel.json", PANEL_CONFIG_BACKUP_FILE=Path(root)/"backup.json"), \
                patch.object(server, "_read_thermostat_record", return_value={"thermostat":{}}):
            server._write_panel_config_record({"security":{"settingsCode":"1234"}})
            out=server._save_panel_feature_config({"camera":config()})
            self.assertEqual(out["config"]["camera"],config())
            self.assertEqual(out["config"]["security"]["settingsCode"],"1234")
            # Actual disk round-trip, unrelated stale saves and disabled choices.
            self.assertEqual(server._read_panel_config_record()["config"]["camera"], config())
            server._write_panel_config_record({"camera":cc.get({})})
            self.assertEqual(server._read_panel_config_record()["config"]["camera"], config())
            disabled={**config(),"enabled":False}
            server._save_panel_feature_config({"camera":disabled})
            self.assertEqual(server._read_panel_config_record()["config"]["camera"], disabled)

    def test_house_sync_copies_all_camera_fields_and_keeps_older_peer_compatible(self):
        with tempfile.TemporaryDirectory() as root, patch.multiple(
                server, PANEL_CONFIG_FILE=Path(root)/"panel.json", PANEL_CONFIG_BACKUP_FILE=Path(root)/"backup.json"), \
                patch.object(server, "_read_thermostat_record", return_value={"thermostat":{}}), \
                patch.object(server, "_stable_panel_serial", return_value="destination"):
            sections={key:{"room":"main","rooms":{"main":{"label":"Main",item_key:[]}}}
                      for key,item_key in server.HOUSE_SYNC_SECTION_SPECS.items()}
            source_camera=config(7,6)
            source_camera["cameras"].reverse()
            source_camera["triggerCameras"]=[entry(51)]
            source_camera["timeoutSeconds"]=65
            server._write_panel_config_record({**sections,"camera":config(),"security":{"settingsCode":"1234"},
                                               "integrations":{"homeAssistant":{"token":"local-secret"}}})
            self.assertEqual(server._house_sync_profile_payload()["sections"]["camera"],config())
            profile={"ok":True,"schemaVersion":1,"source":{"serial":"source","name":"Other"},
                     "sections":{**sections,"camera":source_camera}}
            with patch.object(server,"_fetch_house_sync_profile",return_value=("http://peer",profile)):
                result=server._apply_house_sync_payload({"panelUrl":"http://peer"})
                self.assertTrue(result["ok"],result)
                self.assertIn("camera",result["sections"])
                saved=server._read_panel_config_record()["config"]
                self.assertEqual(saved["camera"], source_camera)
                self.assertEqual(saved["security"]["settingsCode"], "1234")
                self.assertEqual(saved["integrations"]["homeAssistant"]["token"], "local-secret")
                profile["sections"]["camera"]={"enabled":True}
                self.assertFalse(server._apply_house_sync_payload({"panelUrl":"http://peer"})["ok"])
                del profile["sections"]["camera"]
                result=server._apply_house_sync_payload({"panelUrl":"http://peer"})
                self.assertTrue(result["ok"])
                self.assertNotIn("camera",result["sections"])
                self.assertEqual(server._read_panel_config_record()["config"]["camera"],source_camera)

    def test_snapshot_local_only_and_assignment_allowlist(self):
        with patch.object(server,"_camera_context",return_value=(config(),"http://ha.local:8123","secret")), \
             patch.object(camera_backend,"snapshot",return_value=(b"fake-image","image/jpeg")) as fetch:
            remote=handler(client="192.168.1.20")
            server._serve_camera_image(remote,{"entity_id":["camera.camera_0"]})
            remote.send_response.assert_called_once_with(403)
            unassigned=handler(client="127.0.0.1")
            server._serve_camera_image(unassigned,{"entity_id":["camera.other"]})
            unassigned.send_response.assert_called_once_with(403)
            fetch.assert_not_called()
            local=handler(client="127.0.0.1")
            server._serve_camera_image(local,{"entity_id":["camera.camera_50"]})
            local.send_response.assert_called_once_with(200)
            self.assertEqual(local.wfile.getvalue(),b"fake-image")
            fetch.assert_called_once_with("http://ha.local:8123","secret","camera.camera_50")
        with patch.object(server,"_camera_context",return_value=(cc.get({}),"","")), patch.object(camera_backend,"snapshot") as fetch:
            local=handler(client="127.0.0.1")
            server._serve_camera_image(local,{"entity_id":["camera.camera_0"]})
            local.send_response.assert_called_once_with(403)
            fetch.assert_not_called()

    def test_friendly_names_prefer_ha_and_fallback_without_entity_id(self):
        self.assertEqual(cc.display_name("camera.front_door", "Front Porch"), "Front Porch")
        self.assertEqual(cc.display_name("camera.front_door", "camera.front_door"), "Front Door")
        settings=cc.validate(config())
        first=settings["cameras"][0]["entityId"]
        with patch.object(server,"_ha_json_request",return_value={first:"Porch","camera.other":"Other"}) as req:
            self.assertEqual(server._camera_friendly_names(settings,"http://ha","token"),{first:"Porch"})
            self.assertEqual(req.call_count,1)
            self.assertIn("friendly_name",req.call_args.args[4]["template"])
        with patch.object(server,"_ha_json_request") as req:
            self.assertEqual(server._camera_friendly_names(cc.validate({}),"http://ha","token"),{})
            req.assert_not_called()

    def test_one_batched_trigger_query_and_no_disabled_traffic(self):
        states={"binary_sensor.door":"on","event.doorbell":"2026-12-28"}
        with patch.object(server,"_ha_json_request",return_value=states) as ha:
            self.assertEqual(server._camera_trigger_states(cc.get({}),"",""),{})
            ha.assert_not_called()
            self.assertEqual(server._camera_trigger_states(config(),"http://ha","secret"),states)
            ha.assert_called_once()
            self.assertEqual(ha.call_args.args[2:4],("POST","/api/template"))
            self.assertIn("binary_sensor.door",ha.call_args.args[4]["template"])

    def test_snapshot_transport_uses_ha_proxy_bounded_response_and_no_redirect(self):
        resp=Mock()
        resp.headers.get_content_type.return_value="image/jpeg"
        resp.read.return_value=b"jpeg"
        ctx=Mock()
        ctx.__enter__=Mock(return_value=resp)
        ctx.__exit__=Mock(return_value=False)
        opener=Mock()
        opener.open.return_value=ctx
        with patch.object(camera_backend.request,"build_opener",return_value=opener) as build:
            self.assertEqual(camera_backend.snapshot("http://ha:8123","abc","camera.front"),(b"jpeg","image/jpeg"))
            req=opener.open.call_args.args[0]
            self.assertEqual(req.full_url,"http://ha:8123/api/camera_proxy/camera.front")
            self.assertEqual(req.headers["Authorization"],"Bearer abc")
            resp.read.assert_called_with(camera_backend.MAX_IMAGE_BYTES+1)
            self.assertTrue(any(isinstance(a,camera_backend.NoRedirect) for a in build.call_args.args))
            resp.headers.get_content_type.return_value="text/html"
            with self.assertRaises(ValueError):
                camera_backend.snapshot("http://ha:8123","abc","camera.front")

    def test_config_context_cache_invalidates_on_atomic_settings_change(self):
        with tempfile.TemporaryDirectory() as root:
            primary=Path(root)/"config.json"
            backup=Path(root)/"backup.json"
            primary.write_text("{}")
            with patch.multiple(server, PANEL_CONFIG_FILE=primary,PANEL_CONFIG_BACKUP_FILE=backup,
                                _CAMERA_CONTEXT_SIGNATURE=None,_CAMERA_CONTEXT_CACHE=None), \
                 patch.object(server,"_read_panel_config_record",return_value={"config":{"camera":config()}}) as read:
                self.assertEqual(server._camera_context()[0],config())
                server._camera_context()
                self.assertEqual(read.call_count,1)
                new=Path(root)/"new"
                new.write_text("{}"); new.replace(primary)
                read.return_value={"config":{"camera":cc.get({})}}
                self.assertFalse(server._camera_context()[0]["enabled"])
                self.assertEqual(read.call_count,2)


class CameraQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def test_camera_editor_order_save_readback_and_reopen_stale_cache(self):
        from camera_settings import CameraSettingsEditor
        class API:
            def __init__(self):
                self.saved=config(7,4)
                self.fail_verify=False
            def get_config_record(self, **kwargs):
                return {"ok":True,"exists":True,"config":{"camera":copy.deepcopy(self.saved)}}
            def post(self,path,payload,**kwargs):
                if not self.fail_verify:
                    self.saved=copy.deepcopy(payload["camera"])
                return {"ok":True}
        class Owner(QWidget):
            def __init__(self):
                super().__init__()
                self.s=main.AppState(API())
                self._settings_write_jobs=0
            def run_settings_async(self,name,worker,done,failed):
                try:
                    result=worker()
                except Exception as exc:
                    failed(str(exc))
                else:
                    done(result)
            run_settings_write=run_settings_async
        owner=Owner()
        editor=CameraSettingsEditor(owner)
        try:
            editor.refresh_from_backend()
            self.assertTrue(editor.loaded)
            order=editor.camera_order_rows.itemAt(1).widget().findChild(QComboBox)
            self.assertEqual([order.itemText(i) for i in range(order.count())],list("1234567"))
            order.setCurrentIndex(6)
            self.assertEqual([x["entityId"] for x in editor.draft["cameras"]],
                             [entry(n)["entityId"] for n in [1,2,3,4,5,6,0]])
            editor.size.setCurrentIndex(editor.size.findData(6))
            editor.seconds.setValue(80)
            editor.save_settings()
            self.assertIn("saved and verified",editor.status.text())
            expected=copy.deepcopy(owner.s.api.saved)
            # Reopening must not rely on this stale native state.
            owner.s.config["camera"]=cc.get({})
            editor.refresh_from_backend()
            self.assertEqual(editor.draft,expected)
            self.assertEqual(editor.size.currentData(),6)
            self.assertEqual(editor.seconds.value(),80)
            owner.s.api.fail_verify=True
            editor.move_camera("cameras",entry(0)["entityId"],0)
            editor.save_settings()
            self.assertIn("Unable to verify",editor.status.text())
            self.assertEqual(editor.draft["cameras"][0],entry(0))
            self.assertEqual(owner.s.api.saved,expected)
        finally:
            editor.close(); editor.deleteLater()
            owner.close(); owner.deleteLater()

    def test_snapshot_decodes_to_small_tile_without_distortion(self):
        raw=jpeg(1280,720)
        resp=Mock()
        resp.read.return_value=raw
        ctx=Mock()
        ctx.__enter__=Mock(return_value=resp)
        ctx.__exit__=Mock(return_value=False)
        with patch("camera_view.urlopen",return_value=ctx) as open_url:
            result=download_frame("http://127.0.0.1:8080","camera.front",(320,240))
            self.assertFalse(result.isNull())
            self.assertEqual((result.width(),result.height()),(320,180))
            self.assertIn("camera.front",open_url.call_args.args[0].full_url)

    def test_picker_displays_friendly_names_and_can_still_search_by_id(self):
        from widgets import EntityPickerDialog
        picker=EntityPickerDialog("Cameras",[
            {"entityId":"camera.front_door","name":"Front Porch"},
            {"entityId":"camera.garage_1","name":"Garage"},
            {"entityId":"camera.garage_2","name":"Garage"}],friendly_names_only=True)
        self.assertEqual(picker.list.item(0).text(),"Front Porch")
        self.assertIn("camera.garage_1",picker.list.item(1).text())
        picker.search.setText("camera.front_door")
        self.assertEqual(picker.list.count(),1)
        self.assertEqual(picker.list.item(0).text(),"Front Porch")
        picker.close()

    def test_name_update_does_not_rebuild_tiles_or_request_images(self):
        state=main.AppState(Mock(base_url="http://127.0.0.1:8080"))
        page=CameraScreen(state)
        page.sync({"camera":config()})
        eid=entry(0)["entityId"]
        tile=page.tiles[eid]
        page._names_busy=True
        page._apply_names((page._names_epoch,{eid:"Front Porch"}))
        self.assertIs(page.tiles[eid],tile)
        self.assertEqual(tile.entry["name"],"Front Porch")
        self.assertFalse(page._names_busy)
        self.assertFalse(page.timer.isActive())
        page.deleteLater()

    def test_page_arrows_layout_only_visible_requests_and_stale_results(self):
        state=main.AppState(Mock(base_url="http://127.0.0.1:8080"))
        page=CameraScreen(state)
        page.resize(1024,600)
        # Fake a bounded, non-running pool for deterministic scheduling.
        pool=Mock()
        page.guard=lambda: True
        try:
            page.sync({"camera":config()})
            page._pool=pool
            page._names_due=time.monotonic()+300
            page.show(); self.app.processEvents()
            self.assertEqual(len(page.tiles),4)
            self.assertTrue(page.previous.isHidden())
            self.assertFalse(page.next.isHidden())
            self.assertEqual(set(page._busy),{entry(n)["entityId"] for n in range(4)})
            self.assertEqual(pool.submit.call_count,4)
            page.poll()
            self.assertEqual(pool.submit.call_count,4)
            old_epoch=page._generation
            token=page._busy[entry(0)["entityId"]]
            page.next.click(); self.app.processEvents()
            self.assertEqual(page.page_index,1)
            self.assertFalse(page.previous.isHidden())
            self.assertTrue(page.next.isHidden())
            self.assertEqual(set(page.tiles),{entry(n)["entityId"] for n in range(4,8)})
            self.assertTrue(all(tile.width()>100 and tile.height()>100 for tile in page.tiles.values()))
            page._apply_frame((entry(0)["entityId"],token,old_epoch,QImage(20,20,QImage.Format_RGB32)))
            self.assertNotIn(entry(0)["entityId"],page.tiles)
            for eid, serial in list(page._busy.items()):
                page._apply_frame((eid,serial,old_epoch,None))
            page.poll()
            self.assertEqual(set(page._busy),set(page.tiles))
            self.assertEqual(len(page._busy),4)
            before=pool.submit.call_count
            page.hide(); self.app.processEvents()
            self.assertFalse(page.timer.isActive())
            page.poll()
            self.assertEqual(pool.submit.call_count,before)
            self.assertTrue(all(tile.image.isNull() for tile in page.tiles.values()))
        finally:
            page.close();page.deleteLater()
            QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
            self.app.processEvents()

    def test_ten_camera_grid_limits_requests_and_sizes_all_tiles(self):
        state=main.AppState(Mock(base_url="http://127.0.0.1:8080"))
        page=CameraScreen(state)
        page.resize(1024,600)
        try:
            page.sync({"camera":config(12,10)})
            page._pool=Mock()
            page._names_due=time.monotonic()+300
            page.show();self.app.processEvents()
            self.assertEqual(len(page.tiles),10)
            self.assertLessEqual(len(page._busy),4)
            self.assertTrue(all(t.width()>80 and t.height()>100 for t in page.tiles.values()))
            now=time.monotonic()
            # Complete every first batch; previously unrequested feeds are
            # favored while due times prevent faster-than-1Hz refresh.
            fetched=set()
            for _ in range(3):
                for eid,serial in list(page._busy.items()):
                    fetched.add(eid)
                    page._apply_frame((eid,serial,page._generation,None))
                page.poll()
            self.assertEqual(fetched,set(page.tiles))
            self.assertTrue(all(deadline>=now for deadline in page._due.values()))
            page.navigate(1);self.app.processEvents()
            self.assertEqual(len(page.tiles),2)
            self.assertTrue(page.next.isHidden())
        finally:
            page.hide();page.deleteLater()
            QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)

    def test_camera_trigger_preempts_jarvis_and_suppresses_overlapping_requests(self):
        with ExitStack() as stack:
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state","poll_visible_page_now",
                        "refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async"):
                stack.enter_context(patch.object(main.MainWindow,name,lambda *a,**k:None))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            stack.enter_context(patch.object(CameraController,"tick",lambda *a:None))
            stack.enter_context(patch.object(CameraScreen,"poll",lambda *a:None))
            window=main.MainWindow()
            try:
                for timer in window.findChildren(QTimer): timer.stop()
                window.resize(1280,800);window.show();self.app.processEvents()
                window.s.config["camera"]={**config(),"triggerCameras":[entry(50)]}
                window.refresh_camera_feature()
                ctrl=window.camera_controller
                overlay=window.assistant_overlay
                def assistant(request_id,stage):
                    window._handle_assistant_status_completed({"data":{"assistant":{
                        "active":stage!="idle","stage":stage,"requestId":request_id,
                        "spokenResponse":"Test response","speechPlayed":True}}})
                    self.app.processEvents()

                # JARVIS first, then real matching camera edge: monitoring
                # remains active and its baseline/generation is not lost.
                ctrl.apply_states((ctrl._generation,{"binary_sensor.door":"off","event.doorbell":"old"}))
                generation=ctrl._generation
                assistant(101,"processing")
                self.assertTrue(overlay.isVisible())
                self.assertTrue(ctrl.allowed())
                self.assertTrue(ctrl.monitor.isActive())
                self.assertEqual(ctrl._generation,generation)
                ctrl.apply_states((generation,{"binary_sensor.door":"on","event.doorbell":"old"}))
                self.app.processEvents()
                self.assertEqual(window.current_name,"Camera")
                self.assertEqual(ctrl.prior,"Thermostat")
                self.assertTrue(window.pages["Camera"].timer.isActive())
                self.assertTrue(window.pages["Camera"].single_trigger_full_screen())
                self.assertFalse(overlay.isVisible())
                self.assertFalse(overlay.animation.isActive())
                self.assertFalse(overlay.is_active())
                self.assertEqual(ctrl.timeout.interval(),30000)

                # Later JARVIS status and entirely new requests cannot cover
                # the camera or reset its playback/return timeout.
                for request,stage in ((101,"speaking"),(102,"processing"),(102,"speaking")):
                    assistant(request,stage)
                    window.position_sleep_controls()
                    self.assertFalse(overlay.isVisible())
                    self.assertFalse(overlay.animation.isActive())
                    self.assertEqual(window.current_name,"Camera")
                    self.assertTrue(ctrl.timeout.isActive())
                    self.assertTrue(window.pages["Camera"].timer.isActive())
                ctrl.timeout.timeout.emit()
                self.app.processEvents()
                self.assertEqual(window.current_name,"Thermostat")
                self.assertIsNone(ctrl.prior)
                assistant(102,"speaking")
                self.assertFalse(overlay.isVisible())  # no delayed replay
                assistant(102,"idle")
                assistant(103,"processing")
                self.assertTrue(overlay.isVisible())  # normal new request
                assistant(103,"idle")

                # Camera first, then assistant. Manual dismissal restores
                # the prior screen without showing that ignored request.
                window.set_page("Lights")
                ctrl.apply_states((ctrl._generation,{"binary_sensor.door":"on","event.doorbell":"new"}))
                self.app.processEvents()
                self.assertEqual(window.current_name,"Camera")
                assistant(104,"speaking")
                self.assertFalse(overlay.isVisible())
                QTest.mouseClick(window.pages["Camera"].tiles[entry(50)["entityId"]],Qt.LeftButton)
                self.app.processEvents()
                self.assertEqual(window.current_name,"Lights")
                assistant(104,"speaking")
                self.assertFalse(overlay.isVisible())
                assistant(105,"processing")
                self.assertTrue(overlay.isVisible())
                assistant(105,"idle")

                # Existing stronger guards and disabled triggers stay intact.
                window.navigation_locked=True
                self.assertFalse(ctrl.allowed())
                ctrl.show_trigger()
                self.assertNotEqual(window.current_name,"Camera")
                window.navigation_locked=False
                window.s.ha_actions_paused=True
                self.assertFalse(ctrl.allowed())
                ctrl.show_trigger()
                self.assertNotEqual(window.current_name,"Camera")
                window.s.ha_actions_paused=False
                window.s.config["camera"]={**config(),"triggerEnabled":False}
                window.refresh_camera_feature()
                self.assertFalse(ctrl.allowed())
                assistant(106,"processing")
                self.assertTrue(overlay.isVisible())
            finally:
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()

    def test_gallery_presentation_resumes_after_jarvis_and_camera(self):
        import photo_frame
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            store=photo_frame.PhotoStore(root)
            store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,shuffle=False,
                                     intervalSeconds=10,durationMinutes=2,replaceAutoSleep=True,autoSleepGallery="artwork"))
            for gallery in (store,store.artwork):
                gallery.add("one.jpg",jpeg(80,50))
                gallery.add("two.jpg",jpeg(80,50,"blue"))
            stack.enter_context(patch.object(main,"PHOTO_STORE",store))
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state","poll_visible_page_now",
                        "refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async","_run_display_power_command"):
                stack.enter_context(patch.object(main.MainWindow,name,lambda *a,**k:None))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            stack.enter_context(patch.object(CameraController,"tick",lambda *a:None))
            stack.enter_context(patch.object(CameraScreen,"poll",lambda *a:None))
            window=main.MainWindow()
            try:
                for timer in window.findChildren(QTimer):timer.stop()
                window.resize(1280,800);window.show();self.app.processEvents()
                window.s.config["camera"]={**config(),"triggerCameras":[entry(50)]}
                window.refresh_camera_feature()
                ctrl=window.camera_controller
                frame=window.photo_frame_overlay
                assistant=window.assistant_overlay
                def status(request,stage):
                    window._handle_assistant_status_completed({"data":{"assistant":{"active":stage!="idle",
                        "stage":stage,"requestId":request,"spokenResponse":"Announcement","speechPlayed":True}}})
                    self.app.processEvents()
                def verify_resumed(gallery,photo_id,order,pos):
                    self.assertTrue(frame.active())
                    self.assertFalse(frame.paused())
                    self.assertTrue(frame.isVisible())
                    self.assertEqual(window._active_gallery,gallery)
                    self.assertEqual(frame._previous,photo_id)
                    self.assertEqual(frame._order,order)
                    self.assertEqual(frame._position,pos)
                    self.assertTrue(frame._slide_timer.isActive())
                    self.assertEqual(frame._duration_timer.isActive(),not window._photo_frame_persistent)
                    self.assertEqual(window._screen_brightness_pct,35)

                for i,(gallery,persistent) in enumerate((("photos",False),("artwork",False),("artwork",True))):
                    if persistent:
                        store.save_settings(dict(store.snapshot()["settings"],persistentGallery=True))
                        window.refresh_photo_frame()
                    self.assertTrue(window.open_photo_frame(automatic=gallery=="artwork",gallery=gallery))
                    self.assertEqual(window._photo_frame_persistent,persistent)
                    frame._advance()
                    photo_id,order,pos=frame._previous,list(frame._order),frame._position
                    # Preserve both remaining timers and the exact slide.
                    frame._slide_timer.start(6000)
                    if not persistent:
                        frame._duration_timer.start(45000)
                    status(200+i*10,"speaking")
                    self.assertTrue(assistant.isVisible())
                    self.assertTrue(frame.active())
                    self.assertTrue(frame.paused())
                    self.assertFalse(frame.isVisible())
                    self.assertFalse(frame._slide_timer.isActive())
                    self.assertFalse(frame._duration_timer.isActive())
                    self.assertEqual(window._screen_brightness_pct,100)
                    # Stale timer callbacks cannot advance or end a paused gallery.
                    frame._slide_timer.timeout.emit()
                    frame._duration_timer.timeout.emit()
                    self.assertEqual(frame._previous,photo_id)
                    self.assertTrue(frame.active())
                    status(200+i*10,"idle")
                    verify_resumed(gallery,photo_id,order,pos)
                    self.assertGreater(frame._slide_timer.remainingTime(),4800)
                    self.assertLessEqual(frame._slide_timer.remainingTime(),6500)
                    if not persistent:
                        self.assertGreater(frame._duration_timer.remainingTime(),42000)
                        self.assertLessEqual(frame._duration_timer.remainingTime(),46000)
                    else:
                        self.assertEqual(frame._duration_timer.remainingTime(),-1)

                    # The trigger monitor must establish an edge while artwork
                    # is on screen; camera overrides the gallery and JARVIS.
                    ctrl.reset_edges()
                    self.assertTrue(ctrl.allowed())
                    ctrl.apply_states((ctrl._generation,{"binary_sensor.door":"off","event.doorbell":"old"}))
                    status(201+i*10,"processing")
                    ctrl.apply_states((ctrl._generation,{"binary_sensor.door":"on","event.doorbell":"old"}))
                    self.app.processEvents()
                    self.assertEqual(window.current_name,"Camera")
                    self.assertTrue(frame.paused())
                    self.assertFalse(assistant.isVisible())
                    self.assertTrue(window.pages["Camera"].timer.isActive())
                    status(201+i*10,"speaking")
                    status(202+i*10,"speaking")
                    self.assertFalse(assistant.isVisible())
                    self.assertFalse(frame.isVisible())
                    # A second camera event extends the same interruption.
                    ctrl.apply_states((ctrl._generation,{"binary_sensor.door":"on","event.doorbell":"fresh"}))
                    self.assertTrue(ctrl.timeout.isActive())
                    if gallery=="photos":
                        ctrl.timeout.timeout.emit()
                    else:
                        window._display_wake_block_until=0
                        QTest.mouseClick(window.pages["Camera"].tiles[entry(50)["entityId"]],Qt.LeftButton)
                    self.app.processEvents()
                    self.assertEqual(window.current_name,"Thermostat")
                    verify_resumed(gallery,photo_id,order,pos)
                    status(202+i*10,"speaking")
                    self.assertFalse(assistant.isVisible())
                    status(202+i*10,"idle")
                    verify_resumed(gallery,photo_id,order,pos)
                    window.close_photo_frame()

                # A manually selected camera likewise ignores announcements.
                window.set_page("Camera")
                status(300,"speaking")
                self.assertFalse(assistant.isVisible())
                self.assertTrue(window.pages["Camera"].timer.isActive())
                window.set_page("Thermostat")
                status(300,"idle")

                # Explicit sleep during an interruption cancels the saved
                # gallery instead of resurrecting it after JARVIS ends.
                window.open_photo_frame(gallery="artwork")
                status(301,"processing")
                self.assertTrue(frame.paused())
                window.enter_display_sleep(manual=True)
                self.assertFalse(frame.active())
                status(301,"idle")
                self.assertFalse(frame.active())
                self.assertTrue(window._display_sleeping)
            finally:
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()

    def test_main_navigation_trigger_timeout_and_disable(self):
        with ExitStack() as stack:
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state","poll_visible_page_now",
                         "refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async"):
                stack.enter_context(patch.object(main.MainWindow,name,lambda *a,**k:None))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            stack.enter_context(patch.object(CameraController,"tick",lambda *a:None))
            stack.enter_context(patch.object(CameraScreen,"poll",lambda *a:None))
            window=main.MainWindow()
            try:
                for timer in window.findChildren(QTimer):timer.stop()
                window.resize(1024,620);window.show();self.app.processEvents()
                self.assertTrue(window.header.nav.buttons["Camera"].isHidden())
                window.s.config["camera"]=config()
                window.refresh_camera_feature()
                self.assertFalse(window.header.nav.buttons["Camera"].isHidden())
                # Kid Mode must not block the configured read-only tab or its
                # edge-triggered view. Exercise the real header button.
                window.s.thermostat["kidMode"]=True
                window.refresh_camera_feature()
                self.assertTrue(window.kid_mode_active())
                self.assertTrue(window.camera_controller.allowed())
                self.assertTrue(window.header.nav.buttons["Camera"].isEnabled())
                window.header.nav.buttons["Camera"].click()
                self.app.processEvents()
                self.assertEqual(window.current_name,"Camera")
                self.assertTrue(window.pages["Camera"].timer.isActive())
                window.set_page("Thermostat")
                kid_ctrl=window.camera_controller
                kid_ctrl.apply_states((kid_ctrl._generation,{"binary_sensor.door":"off","event.doorbell":"old"}))
                kid_ctrl.apply_states((kid_ctrl._generation,{"binary_sensor.door":"on","event.doorbell":"old"}))
                self.assertEqual(window.current_name,"Camera")
                self.assertEqual(kid_ctrl.prior,"Thermostat")
                kid_ctrl.finish()
                self.assertEqual(window.current_name,"Thermostat")
                self.assertTrue(window.kid_mode_active())
                # Maintenance and true lock remain separate, stronger guards.
                window.s.ha_actions_paused=True
                self.assertFalse(kid_ctrl.allowed())
                kid_ctrl.show_trigger()
                self.assertEqual(window.current_name,"Thermostat")
                window.s.ha_actions_paused=False
                window.navigation_locked=True
                self.assertFalse(kid_ctrl.allowed())
                window.set_page("Camera")
                self.assertEqual(window.current_name,"Thermostat")
                window.navigation_locked=False
                kid_ctrl.reset_edges()
                window.header.nav.buttons["House"].show()
                window.set_page("Audio")
                self.app.processEvents()
                self.assertLessEqual(window.header.gear.geometry().right(),window.header.width())
                self.assertLess(window.header.nav.geometry().right(),window.header.time_pill.geometry().left())
                camera=window.pages["Camera"]
                ctrl=window.camera_controller
                ctrl.apply_states((ctrl._generation,{"binary_sensor.door":"off","event.doorbell":"old"}))
                self.assertEqual(window.current_name,"Audio")
                ctrl.apply_states((ctrl._generation,{"binary_sensor.door":"on","event.doorbell":"old"}))
                self.assertEqual(window.current_name,"Camera")
                self.assertTrue(camera.temporary)
                self.assertEqual(set(camera.tiles),{"camera.camera_50","camera.camera_51"})
                self.assertTrue(camera.previous.isHidden() and camera.next.isHidden())
                self.assertEqual(ctrl.timeout.interval(),30000)
                # Two-trigger grid can be expanded and collapsed without
                # changing its origin, trigger timeout or selected cameras.
                camera.tiles[entry(50)["entityId"]].click()
                self.app.processEvents()
                self.assertTrue(camera.full_screen_active())
                self.assertTrue(window.header.isHidden())
                self.assertEqual(list(camera.tiles), [entry(50)["entityId"]])
                camera.tiles[entry(50)["entityId"]].click()
                self.app.processEvents()
                self.assertFalse(camera.full_screen_active())
                self.assertFalse(window.header.isHidden())
                self.assertTrue(ctrl.timeout.isActive())
                self.assertEqual(ctrl.prior,"Audio")
                self.assertEqual(ctrl.timeout.interval(),30000)
                ctrl.apply_states((ctrl._generation,{"binary_sensor.door":"on","event.doorbell":"new"}))
                self.assertEqual(ctrl.prior,"Audio")
                ctrl.timeout.timeout.emit()
                self.assertEqual(window.current_name,"Audio")
                self.assertFalse(camera.temporary)
                self.assertFalse(camera.timer.isActive())
                window.set_page("Camera");self.app.processEvents()
                camera.navigate(1)
                ctrl.show_trigger()
                ctrl.finish()
                self.assertEqual(window.current_name,"Camera")
                self.assertEqual(camera.page_index,1)
                ctrl.show_trigger()
                window.set_page("Lights")
                self.assertIsNone(ctrl.prior)
                self.assertFalse(ctrl.timeout.isActive())
                self.assertEqual(window.current_name,"Lights")
                window.navigation_locked=True
                ctrl.show_trigger()
                self.assertEqual(window.current_name,"Lights")
                window.navigation_locked=False
                window.s.config["camera"]={**config(),"triggerCameras":[entry(50)]}
                window.refresh_camera_feature()
                ctrl.show_trigger()
                self.app.processEvents()
                self.assertEqual(window.current_name,"Camera")
                self.assertTrue(camera.single_trigger_full_screen())
                self.assertTrue(window.header.isHidden())
                self.assertTrue(window.sleep_button.isHidden())
                self.assertTrue(camera.footer.isHidden())
                tile=camera.tiles[entry(50)["entityId"]]
                self.assertEqual(tile.size(),camera.size())
                self.assertFalse(hasattr(camera, "dismiss"))
                QTest.mouseClick(tile, Qt.LeftButton)
                self.app.processEvents()
                self.assertEqual(window.current_name,"Lights")
                self.assertFalse(window.header.isHidden())
                self.assertFalse(camera.single_trigger_full_screen())
                # A normal singleton opens in full screen every time.
                window.s.config["camera"]=config(1)
                window.refresh_camera_feature()
                window.set_page("Camera")
                self.app.processEvents()
                self.assertTrue(camera.full_screen_active())
                self.assertTrue(window.header.isHidden())
                tile=camera.tiles[entry(0)["entityId"]]
                self.assertEqual(tile.size(),camera.size())
                tile.click()
                self.app.processEvents()
                self.assertEqual(window.current_name,"Lights")
                self.assertFalse(window.header.isHidden())
                # Multi-camera page expands a tile and restores the precise
                # previous page; a last page with one leftover tile still
                # has navigation arrows until the tile is tapped.
                window.s.config["camera"]=config(5,4)
                window.refresh_camera_feature()
                window.set_page("Camera")
                camera.navigate(1)
                self.app.processEvents()
                self.assertFalse(camera.full_screen_active())
                self.assertFalse(camera.previous.isHidden())
                self.assertEqual(camera.page_index,1)
                tile=camera.tiles[entry(4)["entityId"]]
                tile.set_frame(QImage(80,60,QImage.Format_RGB32))
                tile.click()
                self.app.processEvents()
                self.assertTrue(camera.full_screen_active())
                self.assertEqual(camera.tiles[entry(4)["entityId"]].size(),camera.size())
                self.assertFalse(camera.tiles[entry(4)["entityId"]].image.isNull())
                self.assertTrue(window.header.isHidden())
                self.assertTrue(camera.previous.isHidden())
                camera.tiles[entry(4)["entityId"]].click()
                self.app.processEvents()
                self.assertEqual(camera.page_index,1)
                self.assertFalse(camera.full_screen_active())
                self.assertFalse(window.header.isHidden())
                self.assertFalse(camera.previous.isHidden())

                # Idle auto-navigation uses the regular 120-second base x3
                # for Camera only; new triggers have their independent timer.
                window.s.config["audio"]={"autoNavigate":True}
                window._last_auto_nav_at=0
                with patch.object(window,"poll_audio_for_auto_navigation"), patch.object(window,"audio_page_is_music_playing",return_value=False):
                    window._last_page_change_at=time.monotonic()-400
                    window._last_user_activity_at=time.monotonic()-359
                    window.check_auto_navigation()
                    self.assertEqual(window.current_name,"Camera")
                    window._last_user_activity_at=time.monotonic()-361
                    ctrl.show_trigger()
                    window._last_page_change_at=time.monotonic()-400
                    window.check_auto_navigation()
                    self.assertEqual(window.current_name,"Camera")
                    ctrl.finish()
                    self.assertEqual(window.current_name,"Camera")
                    window.check_auto_navigation()
                    self.assertEqual(window.current_name,"Thermostat")
                    window.set_page("Lights")
                    window._last_auto_nav_at=0
                    window._last_user_activity_at=time.monotonic()-121
                    window.check_auto_navigation()
                    self.assertEqual(window.current_name,"Thermostat")
                window.set_page("Camera")
                window.s.config["camera"]={**config(),"enabled":False}
                window.refresh_camera_feature()
                self.assertEqual(window.current_name,"Thermostat")
                self.assertTrue(window.header.nav.buttons["Camera"].isHidden())
                self.assertFalse(camera.timer.isActive())
                self.assertFalse(ctrl.monitor.isActive())
                self.assertFalse(ctrl.timeout.isActive())
            finally:
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()
