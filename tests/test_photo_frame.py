"""Device-local photo storage, web authorization and Qt slideshow regression checks."""
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image

import photo_frame
import server
from test_web_mirror import handler

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native_app"))


def jpeg(w=1280, h=800, color="red"):
    out = io.BytesIO()
    Image.new("RGB", (w,h), color).save(out, "JPEG")
    return out.getvalue()


class PhotoStorageTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = photo_frame.PhotoStore(Path(root.name) / "photos")

    def test_bundled_artwork_idempotent_and_legacy_photo_retained(self):
        record=self.store.add("family.jpg",jpeg(40,30))
        photo_id=record["photos"][0]["id"]
        # Emulate 17.49 layout.
        self.store.path_for(photo_id).rename(self.store.directory/(photo_id+".jpg"))
        folder=Path(__file__).resolve().parents[1]/"artwork"
        self.store.seed_artwork(folder)
        self.assertEqual(len(self.store.artwork.snapshot()["photos"]),3)
        self.assertEqual(self.store.path_for(photo_id).parent.name,"photos")
        self.assertTrue(self.store.path_for(photo_id).exists())
        ids=[p["id"] for p in self.store.artwork.snapshot()["photos"]]
        second=photo_frame.PhotoStore(self.store.directory.parent/"second")
        second.seed_artwork(folder)
        self.assertEqual(ids,[p["id"] for p in second.artwork.snapshot()["photos"]])
        self.store.artwork.remove(ids[0])
        self.store.seed_artwork(folder)
        self.assertEqual(len(self.store.artwork.snapshot()["photos"]),2)
        self.store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,autoSleepGallery="artwork"))
        self.assertEqual(self.store.artwork.snapshot()["settings"]["autoSleepGallery"],"artwork")
        with self.assertRaises(ValueError):
            self.store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,autoSleepGallery="invalid"))

    def test_default_does_not_write_and_settings_persist(self):
        snapshot = self.store.snapshot()
        self.assertFalse(snapshot["settings"]["enabled"])
        self.assertFalse(self.store.directory.exists())
        settings = dict(snapshot["settings"], enabled=True, durationMinutes=10, intervalSeconds=22)
        saved = self.store.save_settings(settings)
        other = photo_frame.PhotoStore(self.store.directory)
        self.assertEqual(other.snapshot(), saved)
        mtime = self.store.manifest.stat().st_mtime_ns
        self.assertEqual(self.store.save_settings(settings), saved)
        self.assertEqual(self.store.manifest.stat().st_mtime_ns, mtime)
        for bad in (dict(settings, enabled=1), dict(settings, intervalSeconds=0), dict(settings, durationMinutes=-1)):
            with self.assertRaises(ValueError):
                self.store.save_settings(bad)

    def test_legacy_settings_default_and_preserve_sleep_replacement(self):
        old={k:v for k,v in photo_frame.DEFAULT_SETTINGS.items() if k!="replaceAutoSleep"}
        self.assertFalse(self.store.save_settings(old)["settings"]["replaceAutoSleep"])
        self.assertTrue(self.store.save_settings(dict(old,replaceAutoSleep=True))["settings"]["replaceAutoSleep"])
        self.assertTrue(self.store.save_settings(dict(old,shuffle=False))["settings"]["replaceAutoSleep"])
        with self.assertRaises(ValueError):
            self.store.save_settings(dict(old,replaceAutoSleep=1))

    def test_persistent_setting_is_optional_local_and_boolean(self):
        legacy = {k:v for k,v in photo_frame.DEFAULT_SETTINGS.items() if k!="persistentGallery"}
        self.assertFalse(self.store.save_settings(legacy)["settings"]["persistentGallery"])
        self.store.save_settings(dict(legacy,persistentGallery=True,autoSleepGallery="artwork"))
        self.assertTrue(self.store.save_settings(dict(legacy,shuffle=False))["settings"]["persistentGallery"])
        self.assertTrue(self.store.artwork.snapshot()["settings"]["persistentGallery"])
        with self.assertRaises(ValueError):
            self.store.save_settings(dict(legacy,persistentGallery=1))

    def test_compression_cap_and_path_safety(self):
        record = self.store.add("../../holiday.jpg", jpeg(1600,1000))
        photo = record["photos"][0]
        self.assertEqual(photo["name"], "holiday.jpg")
        path = self.store.path_for(photo["id"])
        self.assertLessEqual(path.stat().st_size, photo_frame.MAX_STORED)
        with Image.open(path) as resized:
            self.assertEqual(resized.size, (1280,800))
            self.assertFalse(resized.getexif())
        for payload in (b"not an image", jpeg(3000,1500)):
            with self.assertRaises(ValueError):
                self.store.add("bad.jpg", payload)
        with self.assertRaises(ValueError):
            self.store.remove("../manifest.json")
        self.store.remove(photo["id"])
        self.assertFalse(path.exists())
        self.assertEqual(self.store.snapshot()["photos"], [])

    def test_limit_and_cache_invalidation(self):
        reader = photo_frame.PhotoStore(self.store.directory)
        self.assertEqual(reader.snapshot()["photos"], [])
        tiny = jpeg(20,20)
        for i in range(60):
            self.store.add(f"{i}.jpg", tiny)
        self.assertEqual(len(reader.snapshot()["photos"]),60)
        with self.assertRaisesRegex(ValueError, "full"):
            self.store.add("extra.jpg",tiny)
        old = reader.snapshot()
        self.store.remove(old["photos"][0]["id"])
        self.assertEqual(len(reader.snapshot()["photos"]),59)

    def test_shuffle_is_a_permutation_and_no_immediate_repeat(self):
        values=["a","b","c","d"]
        for _ in range(30):
            order=photo_frame.shuffled_cycle(values,True,"a")
            self.assertCountEqual(order,values)
            self.assertNotEqual(order[0],"a")
        self.assertEqual(photo_frame.shuffled_cycle(values,False),values)

    def test_web_endpoints_use_existing_portal_token_and_bounds(self):
        attrs={"_CONFIG_WEB_PORTAL_ENABLED_UNTIL":0.0,"_CONFIG_WEB_PORTAL_STARTED_AT":0.0,
               "_CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT":0.0,"_CONFIG_WEB_PORTAL_TOKEN":"","_PHOTO_STORE":self.store}
        with patch.multiple(server,**attrs):
            server._config_web_portal_activate()
            token=server._CONFIG_WEB_PORTAL_TOKEN
            bad=handler("wrong")
            server._web_mirror_get(bad,"/api/web-mirror/photo-frame")
            bad.send_response.assert_called_once_with(403)
            bad=handler("wrong")
            server._web_mirror_post(bad,"/api/web-mirror/photo-frame/upload")
            bad.send_response.assert_called_once_with(403)
            disabled=handler(token)
            server._web_mirror_post(disabled,"/api/web-mirror/photo-frame/upload")
            disabled.send_response.assert_called_once_with(409)
            self.store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True))
            h=handler(token)
            raw=jpeg(80,50);h.rfile=io.BytesIO(raw)
            h.headers.replace_header("Content-Type","image/jpeg")
            h.headers.replace_header("Content-Length",str(len(raw)))
            h.headers["X-Photo-Name"]="Family%20photo.jpg"
            server._web_mirror_post(h,"/api/web-mirror/photo-frame/upload")
            h.send_response.assert_called_once_with(200)
            record=json.loads(h.wfile.getvalue())
            self.assertEqual(record["photos"][0]["name"],"Family photo.jpg")
            h=handler(token,payload={"id":record["photos"][0]["id"]})
            server._web_mirror_post(h,"/api/web-mirror/photo-frame/delete")
            h.send_response.assert_called_once_with(200)
            self.assertEqual(json.loads(h.wfile.getvalue())["photos"],[])
            self.assertEqual(self.store.snapshot()["photos"],[])

    def test_web_gallery_upload_delete(self):
        from threading import Event
        wake = Event()
        attrs={"_PHOTO_SYNC_WAKE":wake,"_CONFIG_WEB_PORTAL_ENABLED_UNTIL":0.0,"_CONFIG_WEB_PORTAL_STARTED_AT":0.0,
               "_CONFIG_WEB_PORTAL_LAST_ACTIVITY_AT":0.0,"_CONFIG_WEB_PORTAL_TOKEN":"","_PHOTO_STORE":self.store}
        self.store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True))
        with patch.multiple(server,**attrs):
            server._config_web_portal_activate()
            token=server._CONFIG_WEB_PORTAL_TOKEN
            h=handler(token)
            raw=jpeg(80,50);h.rfile=io.BytesIO(raw)
            h.headers.replace_header("Content-Type","image/jpeg")
            h.headers.replace_header("Content-Length",str(len(raw)))
            h.headers["X-Photo-Gallery"]="artwork"
            h.headers["X-Photo-Name"]="Painting.jpg"
            server._web_mirror_post(h,"/api/web-mirror/photo-frame/upload")
            h.send_response.assert_called_once_with(200)
            record=json.loads(h.wfile.getvalue())
            self.assertFalse(record["photos"])
            self.assertEqual(record["artwork"][0]["name"],"Painting.jpg")
            self.assertTrue(wake.is_set())
            wake.clear()
            h=handler(token,payload={"gallery":"artwork","id":record["artwork"][0]["id"]})
            server._web_mirror_post(h,"/api/web-mirror/photo-frame/delete")
            h.send_response.assert_called_once_with(200)
            self.assertFalse(json.loads(h.wfile.getvalue())["artwork"])

    def test_sync_now_is_local_opt_in_only(self):
        from threading import Event
        wake = Event()
        with patch.multiple(server, _PHOTO_STORE=self.store, _PHOTO_SYNC_WAKE=wake):
            remote = handler(payload={})
            remote.path = "/api/photo-frame/sync-now"
            server.SmartThermostatHandler.do_POST(remote)
            remote.send_response.assert_called_once_with(403)
            self.assertFalse(wake.is_set())
            local = handler(client="127.0.0.1", payload={})
            local.path = remote.path
            server.SmartThermostatHandler.do_POST(local)
            self.assertFalse(wake.is_set())
            self.store.save_settings(dict(photo_frame.DEFAULT_SETTINGS, enabled=True, syncEnabled=True))
            local = handler(client="127.0.0.1", payload={})
            local.path = remote.path
            server.SmartThermostatHandler.do_POST(local)
            local.send_response.assert_called_once_with(200)
            self.assertTrue(wake.is_set())
            self.assertTrue(json.loads(local.wfile.getvalue())["syncRequested"])



class PhotoUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def test_playback_and_tap_to_exit(self):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest
        from PyQt5.QtWidgets import QWidget
        from photo_frame_ui import PhotoFrameOverlay
        with tempfile.TemporaryDirectory() as root:
            store=photo_frame.PhotoStore(root)
            store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,shuffle=False,durationMinutes=1))
            store.add("red.jpg",jpeg(80,50,"red"))
            record=store.add("blue.jpg",jpeg(50,80,"blue"))
            parent=QWidget();parent.resize(1280,800);parent.show()
            overlay=PhotoFrameOverlay(store,parent);overlay.setGeometry(parent.rect())
            overlay.finished.connect(overlay.stop)
            self.assertTrue(overlay.start(record))
            self.assertEqual(overlay._previous,record["photos"][0]["id"])
            self.assertTrue(overlay._slide_timer.isActive())
            self.assertTrue(overlay._duration_timer.isActive())
            overlay._advance()
            self.assertEqual(overlay._previous,record["photos"][1]["id"])
            self.assertFalse(overlay.grab().isNull())
            QTest.mouseClick(overlay,Qt.LeftButton)
            self.assertFalse(overlay.active())
            self.assertTrue(overlay._pixmap.isNull())
            self.assertFalse(overlay._slide_timer.isActive())
            self.assertFalse(overlay._duration_timer.isActive())
            parent.close()

    def test_compact_gallery_source_toggle(self):
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest
        from PyQt5.QtWidgets import QHBoxLayout, QWidget
        from photo_frame_ui import GallerySourceToggle, PersistentGalleryToggle
        container = QWidget()
        layout = QHBoxLayout(container)
        source = GallerySourceToggle()
        persistent = PersistentGalleryToggle()
        layout.addWidget(source)
        layout.addStretch(1)
        layout.addWidget(persistent)
        source.valueChanged.connect(persistent.set_gallery)
        changes = []
        source.valueChanged.connect(changes.append)
        container.resize(1280,100)
        container.show()
        self.app.processEvents()
        try:
            self.assertEqual(source.width(),264)
            self.assertEqual(source.value(),0)
            photos, artwork = source._group.button(0),source._group.button(1)
            self.assertTrue(photos.isChecked())
            self.assertFalse(artwork.isChecked())
            QTest.mouseClick(artwork,Qt.LeftButton)
            self.assertEqual(source.value(),1)
            self.assertEqual(persistent.text(),"Persistent Artwork")
            self.assertFalse(photos.isChecked())
            QTest.mouseClick(artwork,Qt.LeftButton)
            self.assertEqual(changes,[1])
            QTest.mouseClick(photos,Qt.LeftButton)
            self.assertEqual(persistent.text(),"Persistent Photo")
            source.setValue(1)
            self.assertEqual(source.value(),1)
            self.assertEqual(persistent.text(),"Persistent Artwork")
            self.assertEqual(changes,[1,0,1])
            self.assertFalse(source.grab().isNull())
        finally:
            container.close()

    def test_persistent_toggle_and_automatic_page_peel(self):
        import time
        from PyQt5.QtCore import Qt
        from PyQt5.QtTest import QTest
        from photo_frame_ui import PhotoFrameOverlay, PersistentGalleryToggle
        switch = PersistentGalleryToggle()
        switch.resize(360,54); switch.show()
        self.assertEqual(switch.accessibleName(),"Persistent Photo")
        switch.set_gallery(True)
        self.assertEqual(switch.text(),"Persistent Artwork")
        QTest.mouseClick(switch,Qt.LeftButton)
        self.assertTrue(switch.isChecked())
        self.assertFalse(switch.grab().isNull())
        switch.close()
        with tempfile.TemporaryDirectory() as root:
            store=photo_frame.PhotoStore(root)
            store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,shuffle=False,durationMinutes=1))
            store.add("red.jpg",jpeg(1280,800,"red"))
            record=store.add("blue.jpg",jpeg(1280,800,"blue"))
            overlay=PhotoFrameOverlay(store);overlay.resize(1280,800)
            try:
                self.assertTrue(overlay.start(record,continuous=True))
                self.assertFalse(overlay._duration_timer.isActive())
                overlay._auto_advance()
                self.assertTrue(overlay._transition_timer.isActive())
                self.assertFalse(overlay._outgoing.isNull())
                overlay._transition_started=time.monotonic()-0.22
                image=overlay.grab().toImage()
                self.assertGreater(image.pixelColor(100,400).red(),200)
                self.assertGreater(image.pixelColor(1100,400).blue(),200)
                overlay._transition_started=time.monotonic()-1
                overlay._transition_tick()
                self.assertTrue(overlay._outgoing.isNull())
                self.assertFalse(overlay._transition_timer.isActive())
                overlay._rewind()
                self.assertFalse(overlay._transition_timer.isActive())
                overlay._auto_advance()
                self.assertTrue(overlay.pause())
                self.assertTrue(overlay._outgoing.isNull())
                self.assertFalse(overlay._transition_timer.isActive())
                self.assertTrue(overlay.resume())
                self.assertFalse(overlay._duration_timer.isActive())
                overlay._auto_advance()
                overlay.stop()
                self.assertFalse(overlay._transition_timer.isActive())
                self.assertTrue(overlay._outgoing.isNull())
            finally:
                overlay.stop(); overlay.close()

    def test_photo_side_navigation_and_non_navigation_taps(self):
        from PyQt5.QtCore import QPoint, Qt
        from PyQt5.QtTest import QTest
        from PyQt5.QtWidgets import QWidget
        from photo_frame_ui import PhotoFrameOverlay
        with tempfile.TemporaryDirectory() as root:
            store=photo_frame.PhotoStore(root)
            store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,shuffle=False,
                                     intervalSeconds=5,durationMinutes=1))
            store.add("landscape.jpg",jpeg(1280,800,"red"))
            record=store.add("portrait.jpg",jpeg(200,600,"blue"))
            ids=[p["id"] for p in record["photos"]]
            parent=QWidget();parent.resize(1280,800);parent.show()
            overlay=PhotoFrameOverlay(store,parent);overlay.setGeometry(parent.rect())
            overlay.finished.connect(overlay.stop)
            try:
                self.assertTrue(overlay.start(record))
                self.app.processEvents()
                image=overlay._photo_rect()
                left,right=overlay._previous_button,overlay._next_button
                # Landscape fills the entire overlay; controls sit above it.
                self.assertEqual(image,overlay.rect())
                self.assertEqual(left.geometry().left(),0)
                self.assertEqual(right.geometry().right(),overlay.width()-1)
                self.assertEqual(left.height(),overlay.height())
                self.assertEqual(right.height(),overlay.height())
                self.assertTrue(left.isVisible() and right.isVisible())
                self.assertIs(overlay.childAt(left.geometry().center()),left)
                self.assertIs(overlay.childAt(right.geometry().center()),right)
                right.setDown(True)
                overlay._auto_advance()
                self.assertEqual(overlay._previous,ids[0])
                right.setDown(False)
                overlay._slide_timer.start(100)
                overlay._duration_timer.start(45000)
                QTest.mouseClick(right,Qt.LeftButton)
                self.assertEqual(overlay._previous,ids[1])
                self.assertTrue(overlay.active())
                self.assertGreater(overlay._slide_timer.remainingTime(),4500)
                self.assertLessEqual(overlay._duration_timer.remainingTime(),46000)
                # Portrait is center-cropped to cover the screen, not letterboxed.
                self.assertTrue(overlay._photo_rect().contains(overlay.rect()))
                self.assertEqual(overlay._photo_rect().width(),overlay.width())
                self.assertGreater(overlay._photo_rect().height(),overlay.height())
                self.assertIs(overlay.childAt(QPoint(10,400)),left)
                self.assertIsNone(overlay.childAt(QPoint(640,400)))
                QTest.mouseClick(left,Qt.LeftButton)
                self.assertEqual(overlay._previous,ids[0])
                QTest.mouseClick(left,Qt.LeftButton)  # wrap backwards
                self.assertEqual(overlay._previous,ids[1])
                QTest.mouseClick(right,Qt.LeftButton)  # wrap forwards
                self.assertEqual(overlay._previous,ids[0])
                overlay.resize(1024,600);self.app.processEvents()
                self.assertEqual(right.geometry().right(),overlay.width()-1)
                self.assertTrue(overlay._photo_rect().contains(overlay.rect()))
                QTest.mouseClick(overlay,Qt.LeftButton,pos=overlay._photo_rect().center())
                self.assertFalse(overlay.active())
                self.assertTrue(overlay.start(record));overlay._advance()
                QTest.mouseClick(overlay,Qt.LeftButton,pos=QPoint(overlay.width()//2,300))
                self.assertFalse(overlay.active())
                # A lone photo fills the screen without navigation zones.
                record=store.remove(ids[1])
                self.assertTrue(overlay.start(record))
                self.assertFalse(left.isVisible() or right.isVisible())
                self.assertFalse(overlay._slide_timer.isActive())
                QTest.mouseClick(overlay,Qt.LeftButton,pos=QPoint(2,300))
                self.assertFalse(overlay.active())
            finally:
                overlay.stop();parent.close()

    def test_shuffle_navigation_retraces_actual_history_across_cycles(self):
        from photo_frame_ui import PhotoFrameOverlay
        with tempfile.TemporaryDirectory() as root:
            store=photo_frame.PhotoStore(root)
            store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,shuffle=True))
            for i in range(4):
                record=store.add(str(i)+".jpg",jpeg(20,20,("red","blue","green","orange")[i]))
            ids=[p["id"] for p in record["photos"]]
            overlay=PhotoFrameOverlay(store)
            overlay.resize(1280,800)
            try:
                self.assertTrue(overlay.start(record))
                history=[overlay._previous]
                for _ in range(11):
                    overlay._advance()
                    history.append(overlay._previous)
                for i in range(0,12,4):
                    self.assertCountEqual(history[i:i+4],ids)
                    if i:
                        self.assertNotEqual(history[i-1],history[i])
                for expected in reversed(history[:-1]):
                    overlay._rewind()
                    self.assertEqual(overlay._previous,expected)
                for expected in history[1:]:
                    overlay._advance()
                    self.assertEqual(overlay._previous,expected)
                # Navigating backwards after a sync deletion never resurrects
                # a deleted ID; a new photo is included in the live timeline.
                removed=history[-1]
                store.remove(removed)
                record=store.add("new.jpg",jpeg(20,20,"black"))
                self.assertTrue(overlay.reconcile(record))
                self.assertNotEqual(overlay._previous,removed)
                self.assertNotIn(removed,overlay._order)
                for _ in range(12):
                    overlay._rewind()
                    self.assertNotEqual(overlay._previous,removed)
                for _ in range(220):
                    overlay._advance()
                self.assertLessEqual(len(overlay._order),3*photo_frame.MAX_PHOTOS)
            finally:
                overlay.stop()

    def test_main_screen_photo_control_layout_and_feature_disabled(self):
        from contextlib import ExitStack
        from PyQt5.QtCore import QPoint,QTimer,QCoreApplication,QEvent
        from PyQt5.QtTest import QTest
        import main
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            store=photo_frame.PhotoStore(root)
            stack.enter_context(patch.object(main,"PHOTO_STORE",store))
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state",
                         "poll_visible_page_now","refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async"):
                stack.enter_context(patch.object(main.MainWindow,name,lambda *a,**k:None))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",lambda *a:100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            window=main.MainWindow()
            try:
                for owner in (window,*window.pages.values()):
                    for value in vars(owner).values():
                        if isinstance(value,QTimer):value.stop()
                window.header.clock.stop()
                window.s.thermostat={"currentTemp":70,"targetTemp":72,"mode":"cool","fan":"auto","intimacyHoldEnabled":True}
                window.resize(1280,800);window.show();window.sync_visible_page("Thermostat");self.app.processEvents()
                window.position_sleep_controls();self.assertFalse(window.photo_frame_button.isVisible())
                # A viewing-only empty panel requests a sync on tap instead of
                # telling the user to upload the photos a second time.
                store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,syncEnabled=True))
                window.refresh_photo_frame()
                with patch.object(window, "run_async") as submit:
                    self.assertFalse(window.open_photo_frame())
                    submit.assert_called_once()
                    self.assertEqual(submit.call_args.args[0], "photo-sync-now")
                    with patch.object(window.s.api, "post", return_value={}) as post:
                        submit.call_args.args[1]()
                        post.assert_called_once_with("/api/photo-frame/sync-now", {}, timeout=3)
                    submit.reset_mock()
                    self.assertFalse(window.open_photo_frame(automatic=True))
                    submit.assert_not_called()
                store.add("red.jpg",jpeg(90,60))
                store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True))
                window.refresh_photo_frame()
                for width,height in ((1280,800),(1150,720),(1024,620),(1000,620)):
                    window.resize(width,height);self.app.processEvents()
                    window.position_sleep_controls();self.app.processEvents()
                    self.assertTrue(window.photo_frame_button.isVisible())
                    def left(button):return button.mapTo(window,QPoint(0,0)).x()
                    def right(button):return left(button)+button.width()
                    self.assertLess(right(window.sleep_button),left(window.photo_frame_button))
                    self.assertLess(right(window.intimacy_button),left(window.sleep_button))
                    self.assertLess(right(window.pages["Thermostat"].fan_status_button),left(window.intimacy_button))
                    self.assertLess(right(window.pages["Thermostat"].mode_rail),left(window.pages["Thermostat"].fan_status_button))
                    page = window.pages["Thermostat"]
                    self.assertTrue(page.fan_caption.isVisible())
                    self.assertEqual(page.fan_caption.text(), "Fan")
                    self.assertLess(page.fan_caption.mapTo(window, page.fan_caption.rect().bottomLeft()).y(),
                                    page.fan_status_button.mapTo(window, QPoint(0, 0)).y())
                    self.assertLessEqual(abs(page.fan_caption.mapTo(window, page.fan_caption.rect().center()).x() -
                                             page.fan_status_button.mapTo(window, page.fan_status_button.rect().center()).x()), 2)
                import time
                window.s.thermostat["presenceHomeOverride"]={"active":True,"reason":"babysitter","expiresAt":int(time.time()*1000)+60000}
                window.sync_visible_page("Thermostat")
                window.position_sleep_controls();self.app.processEvents()
                self.assertTrue(window.pages["Thermostat"].mode_buttons["babysitter"].isVisible())
                self.assertLess(right(window.pages["Thermostat"].mode_rail),left(window.pages["Thermostat"].fan_status_button))
                for width,height in ((1280,800),(1000,620)):
                    window.resize(width,height);window.position_sleep_controls();self.app.processEvents()
                    self.assertLess(right(window.pages["Thermostat"].mode_rail),left(window.pages["Thermostat"].fan_status_button))
                    self.assertLess(right(window.pages["Thermostat"].fan_status_button),left(window.intimacy_button))
                window.s.config["display"]={"theme":"original"}
                window.apply_display_theme()
                window.position_sleep_controls();self.app.processEvents()
                self.assertLess(right(window.pages["Thermostat"].mode_rail),left(window.pages["Thermostat"].fan_status_button))
                self.assertLess(right(window.intimacy_button),left(window.sleep_button))
                window.photo_frame_button.click();self.app.processEvents()
                self.assertTrue(window.photo_frame_active())
                self.assertEqual(window._screen_brightness_pct,35)
                window.set_screen_brightness_percent(90)
                self.assertEqual(window._screen_brightness_pct,35)
                window.close_photo_frame()
                self.assertFalse(window.photo_frame_active())
                self.assertEqual(window._screen_brightness_pct,100)
                window.set_screen_brightness_percent(25)
                window.open_photo_frame()
                self.assertEqual(window._screen_brightness_pct,25)
                window.close_photo_frame()
                self.assertEqual(window._screen_brightness_pct,25)
                # Kid Mode must retain the enabled shortcut and allow
                # read-only playback at the same safety/brightness limits.
                window.s.thermostat["kidMode"]=True
                window.refresh_photo_frame()
                window.sync_visible_page("Thermostat")
                self.app.processEvents()
                self.assertTrue(window.photo_frame_button.isVisible())
                self.assertTrue(window.photo_frame_button.isEnabled())
                self.assertLess(right(window.sleep_button),left(window.photo_frame_button))
                window.photo_frame_button.click();self.app.processEvents()
                self.assertTrue(window.photo_frame_active())
                window.close_photo_frame()
                self.assertFalse(window.artwork_button.isVisible())
                art=store.artwork.add("painting.jpg",jpeg(1280,800,"blue"))
                window.refresh_photo_frame()
                window.resize(1280,800);self.app.processEvents()
                window.position_sleep_controls();self.app.processEvents()
                self.assertTrue(window.artwork_button.isVisible())
                self.assertTrue(window.artwork_button.isEnabled())  # Kid Mode
                self.assertLess(right(window.sleep_button),left(window.photo_frame_button))
                self.assertLess(right(window.photo_frame_button),left(window.artwork_button))
                self.assertLess(right(window.pages["Thermostat"].mode_rail),left(window.pages["Thermostat"].fan_status_button))
                self.assertLess(right(window.pages["Thermostat"].fan_status_button),left(window.sleep_button))
                window.artwork_button.click()
                self.assertTrue(window.photo_frame_active())
                self.assertEqual(window.photo_frame_overlay._previous,art["photos"][0]["id"])
                window.close_photo_frame()
                store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=True,replaceAutoSleep=True,autoSleepGallery="artwork"))
                self.assertTrue(window.open_photo_frame(automatic=True))
                self.assertEqual(window._active_gallery,"artwork")
                self.assertEqual(window.photo_frame_overlay._previous,art["photos"][0]["id"])
                window.close_photo_frame()
                store.artwork.remove(art["photos"][0]["id"])
                window.refresh_photo_frame()
                self.assertFalse(window.artwork_button.isVisible())
                self.assertFalse(window.open_photo_frame(automatic=True))
                store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,enabled=False))
                window.refresh_photo_frame()
                self.assertFalse(window.photo_frame_button.isVisible())
            finally:
                main.set_ui_theme("glass")
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()

    def test_optional_auto_sleep_uses_photos_and_preserves_manual_device_sleep(self):
        from contextlib import ExitStack
        from PyQt5.QtCore import QTimer,QCoreApplication,QEvent,Qt
        from PyQt5.QtTest import QTest
        from unittest.mock import Mock
        import main
        import time
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            store=photo_frame.PhotoStore(root)
            stack.enter_context(patch.object(main,"PHOTO_STORE",store))
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state",
                         "poll_visible_page_now","refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async",
                         "_run_display_power_command"):
                stack.enter_context(patch.object(main.MainWindow,name,Mock()))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            window=main.MainWindow()
            try:
                for owner in (window,*window.pages.values()):
                    for value in vars(owner).values():
                        if isinstance(value,QTimer):value.stop()
                window.header.clock.stop()
                window.resize(1280,800);window.show();self.app.processEvents()
                window.s.thermostat={"currentTemp":70,"targetTemp":72,"mode":"cool","fan":"auto"}
                window.s.config["display"]={"inactivityAutoOffEnabled":True,"inactivityAutoOffMinutes":1,
                    "motionAutoSleepEnabled":True,"motionAutoSleepMinutes":1,"motionAutoWakeEnabled":True}
                store.add("a.jpg",jpeg(90,60))
                def settings(**changes):
                    store.save_settings(dict(photo_frame.DEFAULT_SETTINGS,**changes))
                    window.refresh_photo_frame()
                def idle():
                    window._last_user_activity_at=time.monotonic()-120
                    window.check_display_sleep_idle()
                def wake():
                    window.wake_display_screen(source="touch")
                    window._display_wake_block_until=0
                settings(enabled=True)
                idle()
                self.assertTrue(window._display_sleeping)  # opt-in only
                self.assertFalse(window.photo_frame_active())
                wake()
                settings(enabled=True,replaceAutoSleep=True,durationMinutes=1)
                idle()
                self.assertTrue(window.photo_frame_active())
                self.assertTrue(window._photo_frame_auto_sleep)
                self.assertFalse(window._display_sleeping)
                self.assertEqual(window._screen_brightness_pct,35)
                # While already in automatic playback, a peer photo addition
                # enables navigation without restarting the overlay.
                store.add("b.jpg",jpeg(40,60,"blue"))
                window.refresh_photo_frame()
                overlay=window.photo_frame_overlay
                right=overlay._next_button
                left=overlay._previous_button
                self.assertTrue(right.isVisible() and left.isVisible())
                self.assertIs(window._button_at_touch_point(right.mapToGlobal(right.rect().center())),right)
                self.assertIs(window._button_at_touch_point(left.mapToGlobal(left.rect().center())),left)
                previous_id=overlay._previous
                window._activate_direct_touch_button(right)
                self.assertNotEqual(overlay._previous,previous_id)
                self.assertTrue(window.photo_frame_active())
                QTest.mouseClick(left,Qt.LeftButton)
                self.assertEqual(overlay._previous,previous_id)
                self.assertEqual(window._screen_brightness_pct,35)
                # With a single photo, an edge tap must wake rather than
                # engage the thermostat's edge brightness gesture.
                from PyQt5.QtCore import QPoint
                store.remove(next(p["id"] for p in store.snapshot()["photos"] if p["name"]=="b.jpg"))
                window.refresh_photo_frame()
                self.assertFalse(left.isVisible())
                QTest.mouseClick(overlay,Qt.LeftButton,pos=QPoint(2,400))
                self.assertFalse(window.photo_frame_active())
                self.assertFalse(window._display_sleeping)
                self.assertEqual(window._screen_brightness_pct,100)
                window.check_display_sleep_idle()
                self.assertFalse(window.photo_frame_active())
                # Duration expiration performs actual sleep, not a new slideshow.
                idle()
                window.photo_frame_overlay._duration_timer.timeout.emit()
                self.assertTrue(window._display_sleeping)
                self.assertFalse(window.photo_frame_active())
                wake()
                # The moon is still a real touch-only sleep.
                window.sleep_button.click()
                self.assertTrue(window._display_sleeping)
                self.assertEqual(window._display_sleep_source,"manual")
                self.assertFalse(window.photo_frame_active())
                window.wake_display_screen(source="motion")
                self.assertTrue(window._display_sleeping)
                wake()
                # Local no-motion timeout is also an inactivity path.
                window._last_motion_activity_at=time.monotonic()-120
                window.handle_screen_motion_completed({"result":{"available":True,"motion":False}})
                self.assertTrue(window.photo_frame_active())
                window.handle_screen_motion_completed({"result":{"available":True,"motion":True}})
                self.assertFalse(window.photo_frame_active())
                self.assertFalse(window._display_sleeping)
                # An HA sleep-by-device rule takes over an automatic slideshow,
                # remains touch-only and restores its normal rule-owned wake.
                idle()
                self.assertTrue(window.photo_frame_active())
                window.s.config["display"]["brightnessEntityRules"]=[{"entityId":"switch.sleep","state":"on","sleepScreen":True,"brightnessPercent":40}]
                window._screen_brightness_rule_states={"switch.sleep":"on"}
                window._display_wake_block_until=0
                window.evaluate_screen_brightness_automation(fresh_entity_states=True)
                self.assertTrue(window._display_sleeping)
                self.assertEqual(window._display_sleep_source,"ha_rule")
                self.assertFalse(window.photo_frame_active())
                window.wake_display_screen(source="motion")
                self.assertTrue(window._display_sleeping)
                window._screen_brightness_rule_states={"switch.sleep":"off"}
                window.evaluate_screen_brightness_automation(fresh_entity_states=True)
                self.assertFalse(window._display_sleeping)
                # The manual photo icon still returns to the thermostat when
                # its timer ends, even with replacement enabled.
                window.open_photo_frame()
                self.assertTrue(window.photo_frame_active())
                self.assertFalse(window._photo_frame_auto_sleep)
                window.photo_frame_overlay._duration_timer.timeout.emit()
                self.assertFalse(window._display_sleeping)
                self.assertFalse(window.photo_frame_active())
                # Persistent playback is independent of ordinary sleep and
                # overrides finite duration, but never owns manual/HA sleep.
                window.s.config["display"]["inactivityAutoOffEnabled"]=False
                store.artwork.add("painting.jpg",jpeg(90,60,"green"))
                settings(enabled=True,persistentGallery=True,autoSleepGallery="artwork",durationMinutes=1)
                window._last_user_activity_at=time.monotonic()-29
                window.check_display_sleep_idle()
                self.assertFalse(window.photo_frame_active())
                window._last_user_activity_at=time.monotonic()-31
                with patch.object(window,"background_interaction_busy",return_value=True):
                    window.check_display_sleep_idle()
                self.assertFalse(window.photo_frame_active())
                window._last_user_activity_at=time.monotonic()-31
                window.check_display_sleep_idle()
                self.assertTrue(window.photo_frame_active())
                self.assertTrue(window._photo_frame_persistent)
                self.assertEqual(window._active_gallery,"artwork")
                self.assertFalse(window.photo_frame_overlay._duration_timer.isActive())
                window.photo_frame_overlay._duration_timer.timeout.emit()
                self.assertTrue(window.photo_frame_active())
                window.handle_screen_motion_completed({"result":{"available":True,"motion":True}})
                self.assertTrue(window.photo_frame_active())
                with patch.object(window,"audio_page_is_music_playing",return_value=True):
                    window.photo_frame_overlay.click()
                self.assertEqual(window.current_name,"Audio")
                self.assertFalse(window.photo_frame_active())
                window.check_display_sleep_idle()
                self.assertFalse(window.photo_frame_active())
                window._last_user_activity_at=time.monotonic()-31
                window.check_display_sleep_idle()
                self.assertTrue(window.photo_frame_active())
                with patch.object(window,"audio_page_is_music_playing",return_value=False):
                    window.photo_frame_overlay.click()
                self.assertEqual(window.current_name,"Thermostat")
                settings(enabled=True,persistentGallery=True,autoSleepGallery="photos")
                window._last_user_activity_at=time.monotonic()-31
                window.check_display_sleep_idle()
                self.assertTrue(window.photo_frame_active())
                self.assertEqual(window._active_gallery,"photos")
                # Exit to the controls, explicitly select the alternate
                # gallery, and wait far beyond the idle/duration timers.
                # Refresh and idle ticks must never switch it to Photos.
                for preferred, alternate in (("photos", "artwork"), ("artwork", "photos")):
                    with patch.object(window,"audio_page_is_music_playing",return_value=False):
                        window.photo_frame_overlay.click()
                    settings(enabled=True,persistentGallery=True,autoSleepGallery=preferred,durationMinutes=1)
                    shortcut = window.artwork_button if alternate == "artwork" else window.photo_frame_button
                    shortcut.click()
                    self.assertTrue(window.photo_frame_active())
                    self.assertTrue(window._photo_frame_persistent)
                    self.assertTrue(window._photo_frame_manual_override)
                    self.assertEqual(window._active_gallery, alternate)
                    self.assertFalse(window.photo_frame_overlay._duration_timer.isActive())
                    self.assertEqual(store.snapshot()["settings"]["autoSleepGallery"], preferred)
                    image_id = window.photo_frame_overlay._previous
                    window._last_user_activity_at = time.monotonic()-120
                    window.refresh_photo_frame()
                    window.check_display_sleep_idle()
                    window.photo_frame_overlay._duration_timer.timeout.emit()
                    self.assertTrue(window.photo_frame_active())
                    self.assertEqual(window._active_gallery, alternate)
                    self.assertEqual(window.photo_frame_overlay._previous, image_id)
                    with patch.object(window,"audio_page_is_music_playing",return_value=False):
                        window.photo_frame_overlay.click()
                    self.assertFalse(window._photo_frame_manual_override)
                    self.assertFalse(window.photo_frame_active())
                    window._last_user_activity_at = time.monotonic()-29
                    window.check_display_sleep_idle()
                    self.assertFalse(window.photo_frame_active())
                    window._last_user_activity_at = time.monotonic()-31
                    window.check_display_sleep_idle()
                    self.assertTrue(window.photo_frame_active())
                    self.assertFalse(window._photo_frame_manual_override)
                    self.assertEqual(window._active_gallery, preferred)
                window.enter_display_sleep(manual=True)
                window._last_user_activity_at=time.monotonic()-31
                window.check_display_sleep_idle()
                self.assertTrue(window._display_sleeping)
                self.assertFalse(window.photo_frame_active())
                wake()
                settings(enabled=True,replaceAutoSleep=True)
                window.s.config["display"]["inactivityAutoOffEnabled"]=True
                # No stored images => auto-off, not a black/empty photo frame.
                store.remove(store.snapshot()["photos"][0]["id"])
                idle()
                self.assertTrue(window._display_sleeping)
                self.assertFalse(window.photo_frame_active())
                wake()
            finally:
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()

    def test_panel_information_shows_live_share_addresses(self):
        from contextlib import ExitStack
        from PyQt5.QtCore import QTimer,QCoreApplication,QEvent
        from PyQt5.QtWidgets import QDialog,QLabel
        from unittest.mock import Mock
        from photo_frame_ui import photo_share_connection_text
        import main
        share={"enabled":True,"active":True,"message":"Network share ready",
               "windows":r"\\bedroom-david-photos.local\Photos","smbUrl":"smb://bedroom-david-photos.local/Photos",
               "ipWindows":r"\\192.168.4.49\Photos","ipSmbUrl":"smb://192.168.4.49/Photos","username":"iha-photos"}
        for path in ("windows","smbUrl","ipWindows","ipSmbUrl"):
            self.assertIn(share[path],photo_share_connection_text(share))
        self.assertIn("Settings PIN",photo_share_connection_text(share))
        self.assertIn("Disabled",photo_share_connection_text({"enabled":False}))
        self.assertNotIn("smb://",photo_share_connection_text({"enabled":False}))
        self.assertIn("unavailable",photo_share_connection_text(None))
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            stack.enter_context(patch.object(main,"PHOTO_STORE",photo_frame.PhotoStore(root)))
            for name in ("boot","report_screen_lock_state","apply_alexa_lockout_state",
                         "poll_visible_page_now","refresh_alarm_state","update_sync_button_state","_ui_stall_watchdog","run_async"):
                stack.enter_context(patch.object(main.MainWindow,name,Mock()))
            stack.enter_context(patch.object(main.MainWindow,"read_screen_brightness_percent",return_value=100))
            stack.enter_context(patch.object(main.Page,"run_async",lambda *a,**k:None))
            window=main.MainWindow()
            try:
                for owner in (window,*window.pages.values()):
                    for value in vars(owner).values():
                        if isinstance(value,QTimer):value.stop()
                window.header.clock.stop()
                window.resize(1280,800);window.show();self.app.processEvents()
                api=Mock()
                api.get.side_effect=[{"thermostatName":"Bedroom David","address":"192.168.4.49:8080","version":"17.34",
                                      "uptime":"System 13 days 22 hours • App 3 days 5 hours","thermal":"51.3°C / 124.3°F • OK"}, {"networkShare":share}]
                with patch.object(window.s,"api",api):
                    info=window.load_panel_info()
                self.assertEqual(info["networkPhotoShare"],share)
                self.assertEqual(api.get.call_args_list[1].args,("/api/photo-frame/status",))
                inspected=[]
                def inspect_dialog(dialog):
                    dialog.show();self.app.processEvents()
                    if dialog.windowTitle()=="Thermostat Info":
                        button=dialog.findChild(main.RoundButton,"photoFrameLinkButton")
                        self.assertIsNotNone(button)
                        button.click()
                    elif dialog.windowTitle()=="Photo Frame Link":
                        labels=dialog.findChildren(QLabel,"photoFrameLinkAddress")
                        inspected.extend(label.text() for label in labels)
                        self.assertEqual(len(labels),4)
                    dialog.accept()
                    return QDialog.Accepted
                with patch.object(QDialog,"exec_",inspect_dialog):
                    window._open_info_dialog(info)
                self.assertEqual(len(inspected),4)
                self.assertTrue(any(share["smbUrl"] in text for text in inspected))
                self.assertTrue(any(share["windows"] in text for text in inspected))
                self.assertTrue(any(share["ipSmbUrl"] in text for text in inspected))
                self.assertTrue(any(share["ipWindows"] in text for text in inspected))
            finally:
                self.app.removeEventFilter(window)
                window.close();window.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
                self.app.processEvents()
