"""Comfort Setup → Features → Camera editor, using the existing HA picker."""
import copy
import threading
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QWidget, QDialog, QScrollArea, QFrame, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QSpinBox, QSizePolicy
from widgets import RoundButton, EntityPickerDialog, MiniTextKeyboardDialog
from theme import font, themed_stylesheet
from photo_frame_ui import PhotoOptionCheckBox
import camera_config as cc


class CameraSettingsEditor(QWidget):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.draft = cc.get(owner.s.config)
        self.catalogs = {}
        self.loading = False
        self.loaded = False
        self.saving = False
        self.setStyleSheet("QLabel{color:#e2f1f5;background:transparent;border:0;} "
                           "QComboBox,QSpinBox{background:#122b39;color:#fff;border:1px solid #557e86;"
                           "border-radius:8px;padding:8px;font-size:16px;min-height:32px;}"
                           "QComboBox QAbstractItemView{background:#142c3c;color:white;selection-background-color:#327d79;}")
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignTop)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(9)
        self.enabled = PhotoOptionCheckBox("Enable Camera tab")
        outer.addWidget(self.enabled)
        self.choose_cameras = RoundButton("Select cameras", active=True, min_h=48)
        self.choose_cameras.clicked.connect(lambda: self.pick("cameras"))
        outer.addWidget(self.choose_cameras)
        self.camera_list = QLabel()
        self.camera_list.setWordWrap(True)
        self.camera_list.setTextFormat(Qt.PlainText)
        outer.addWidget(self.camera_list)
        self.camera_order = QWidget()
        self.camera_order_rows = QVBoxLayout(self.camera_order)
        self.camera_order_rows.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.camera_order)
        row = QHBoxLayout()
        row.addWidget(QLabel("Cameras per page (required)"), 1)
        self.size = QComboBox()
        for n in cc.PAGE_SIZES:
            self.size.addItem(str(n), n)
        self.size.setMinimumWidth(140)
        row.addWidget(self.size)
        outer.addLayout(row)
        self.page_count = QLabel()
        outer.addWidget(self.page_count)
        self.trigger_enabled = PhotoOptionCheckBox("Enable camera view trigger")
        outer.addWidget(self.trigger_enabled)
        self.trigger_panel = QWidget()
        trigger_layout = QVBoxLayout(self.trigger_panel)
        trigger_layout.setContentsMargins(0, 0, 0, 0)
        trigger_layout.setSpacing(8)
        hint = QLabel("Any selected entry changing to its chosen state opens the same temporary camera view, including in Kid Mode. Triggers pause during Web UI maintenance.")
        hint.setWordWrap(True)
        trigger_layout.addWidget(hint)
        self.choose_triggers = RoundButton("Select trigger entries", active=True, min_h=46)
        self.choose_triggers.clicked.connect(lambda: self.pick("triggers"))
        trigger_layout.addWidget(self.choose_triggers)
        self.trigger_rows = QVBoxLayout()
        trigger_layout.addLayout(self.trigger_rows)
        self.choose_trigger_cameras = RoundButton("Select trigger cameras (maximum 2)", active=True, min_h=46)
        self.choose_trigger_cameras.clicked.connect(lambda: self.pick("triggerCameras"))
        trigger_layout.addWidget(self.choose_trigger_cameras)
        self.trigger_camera_list = QLabel()
        self.trigger_camera_list.setWordWrap(True)
        self.trigger_camera_list.setTextFormat(Qt.PlainText)
        trigger_layout.addWidget(self.trigger_camera_list)
        self.trigger_camera_order = QWidget()
        self.trigger_camera_order_rows = QVBoxLayout(self.trigger_camera_order)
        self.trigger_camera_order_rows.setContentsMargins(0, 0, 0, 0)
        trigger_layout.addWidget(self.trigger_camera_order)
        row = QHBoxLayout()
        row.addWidget(QLabel("Return to previous screen after"), 1)
        self.seconds = QSpinBox()
        self.seconds.setRange(cc.MIN_TIMEOUT, cc.MAX_TIMEOUT)
        self.seconds.setSingleStep(5)
        self.seconds.setSuffix(" sec")
        self.seconds.setStyleSheet("QSpinBox::up-button,QSpinBox::down-button{width:44px;}")
        self.seconds.setMinimumWidth(150)
        row.addWidget(self.seconds)
        trigger_layout.addLayout(row)
        outer.addWidget(self.trigger_panel)
        # Keep the primary save action and feedback above the long editor.
        # Both hosts move this bar outside their scroll area while open.
        self.top_bar = QWidget(self)
        top = QVBoxLayout(self.top_bar)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(4)
        row = QHBoxLayout()
        self.save = RoundButton("Save Camera Settings", active=True, min_h=48)
        self.save.clicked.connect(self.save_settings)
        row.addWidget(self.save, 1)
        self.retry = RoundButton("Reload saved Camera settings", min_h=48)
        self.retry.clicked.connect(self.refresh_from_backend)
        self.retry.hide()
        row.addWidget(self.retry)
        top.addLayout(row)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setStyleSheet("color:#e2f1f5;background:transparent;border:0;")
        top.addWidget(self.status)
        outer.insertWidget(0, self.top_bar)
        self.trigger_enabled.toggled.connect(self.trigger_panel.setVisible)
        self.size.currentIndexChanged.connect(self.update_summary)
        self.refresh()
        self.set_editable(False)

    def set_editable(self, editable):
        for widget in (self.enabled, self.choose_cameras, self.camera_order, self.size,
                       self.trigger_enabled, self.trigger_panel, self.save):
            widget.setEnabled(editable)

    def refresh_from_backend(self):
        if self.loading or self.saving:
            return
        self.loading = True
        self.loaded = False
        self.set_editable(False)
        self.retry.hide()
        self.status.setText("Loading saved Camera settings…")
        def done(result):
            self.loading = False
            try:
                if not isinstance(result, dict) or result.get("ok") is not True:
                    raise ValueError("The backend did not return saved settings.")
                config = result.get("config")
                if config is None and result.get("exists") is False:
                    config = {}
                if not isinstance(config, dict):
                    raise ValueError("Saved panel configuration is unavailable.")
                settings = cc.validate(config.get("camera") or {})
            except (ValueError, TypeError) as exc:
                failed(exc)
                return
            self.owner.s.config["camera"] = settings
            self.loaded = True
            self.refresh()
            self.set_editable(True)
            self.status.setText("Saved Camera settings loaded.")
        def failed(error):
            self.loading = False
            self.loaded = False
            self.retry.show()
            self.status.setText("Unable to load saved Camera settings: " + str(error))
        self.owner.run_settings_async("camera-load", lambda: self.owner.s.api.get_config_record(timeout=5), done, failed)

    def refresh(self):
        self.catalogs.clear()
        self.draft = copy.deepcopy(cc.get(self.owner.s.config))
        self.enabled.setChecked(self.draft["enabled"])
        self.size.setCurrentIndex(self.size.findData(self.draft["pageSize"]))
        self.trigger_enabled.setChecked(self.draft["triggerEnabled"])
        self.trigger_panel.setVisible(self.draft["triggerEnabled"])
        self.seconds.setValue(self.draft["timeoutSeconds"])
        self.status.setText("")
        self.update_summary()
        self.build_trigger_rows()
        self.build_order_rows("cameras")
        self.build_order_rows("triggerCameras")

    def build_order_rows(self, key):
        layout = self.camera_order_rows if key == "cameras" else self.trigger_camera_order_rows
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        entries = self.draft[key]
        if not entries:
            return
        hint = QLabel("Display order")
        layout.addWidget(hint)
        for index, entry in enumerate(entries):
            line = QWidget()
            row = QHBoxLayout(line)
            row.setContentsMargins(0, 0, 0, 0)
            name = QLabel(entry["name"])
            name.setTextFormat(Qt.PlainText)
            name.setWordWrap(True)
            row.addWidget(name, 1)
            order = QComboBox()
            order.setAccessibleName("Display order for " + entry["name"])
            order.setMinimumWidth(100)
            for n in range(len(entries)):
                order.addItem(str(n+1), n)
            order.setCurrentIndex(index)
            order.currentIndexChanged.connect(lambda rank, eid=entry["entityId"], group=key: self.move_camera(group, eid, rank))
            row.addWidget(order)
            layout.addWidget(line)

    def move_camera(self, key, entity_id, rank):
        entries = self.draft[key]
        old = next((i for i, entry in enumerate(entries) if entry["entityId"] == entity_id), None)
        if old is None or not 0 <= rank < len(entries) or old == rank:
            return
        entries.insert(rank, entries.pop(old))
        self.update_summary()
        self.build_order_rows(key)

    def update_summary(self, *_):
        n = len(self.draft["cameras"])
        size = self.size.currentData() or 4
        self.choose_cameras.setText(f"Select cameras ({n} selected)")
        self.camera_list.setText("  •  ".join(x["name"] for x in self.draft["cameras"]) or "No cameras selected")
        self.page_count.setText(f"{cc.page_count(n, size) if n else 0} page(s) · {size} cameras per full page")
        self.choose_triggers.setText(f"Select trigger entries ({len(self.draft['triggers'])} selected)")
        self.choose_trigger_cameras.setText(f"Select trigger cameras ({len(self.draft['triggerCameras'])}/2)")
        self.trigger_camera_list.setText("  •  ".join(x["name"] for x in self.draft["triggerCameras"]) or "No trigger cameras selected")

    def build_trigger_rows(self):
        while self.trigger_rows.count():
            item = self.trigger_rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for entry in self.draft["triggers"]:
            line = QWidget()
            row = QHBoxLayout(line)
            row.setContentsMargins(0, 0, 0, 0)
            label = QLabel(entry["name"])
            label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
            row.addWidget(label, 1)
            state = QComboBox()
            for label, value in (("Any change", "*"), ("On / active", "on"), ("Off / inactive", "off"),
                                 ("Open", "open"), ("Closed", "closed"), ("Home", "home"), ("Not home", "not_home")):
                state.addItem(label, value)
            if state.findData(entry["state"]) < 0:
                state.addItem(entry["state"], entry["state"])
            state.addItem("Custom state…", None)
            state.setCurrentIndex(state.findData(entry["state"]))
            state.setMinimumWidth(165)
            def change(_index, combo=state, item=entry):
                value = combo.currentData()
                if value is None:
                    custom = MiniTextKeyboardDialog.get_text(self.window(), "Trigger state", item["state"] if item["state"] != "*" else "")
                    if custom and len(custom.strip()) <= 100 and custom.strip().lower() not in cc.INVALID_STATES:
                        value = custom.strip().lower()
                        if combo.findData(value) < 0:
                            combo.insertItem(combo.count()-1, value, value)
                    else:
                        value = item["state"]
                    combo.blockSignals(True)
                    combo.setCurrentIndex(combo.findData(value))
                    combo.blockSignals(False)
                item["state"] = value
            state.currentIndexChanged.connect(change)
            row.addWidget(state)
            self.trigger_rows.addWidget(line)

    def pick(self, key):
        if not self.loaded or self.loading or self.saving or self.owner._settings_write_jobs:
            return
        camera = key != "triggers"
        catalog_key = "camera" if camera else "trigger"
        limit = cc.MAX_CAMERAS if key == "cameras" else cc.MAX_TRIGGER_CAMERAS if camera else cc.MAX_TRIGGERS
        def show(entities):
            self.loading = False
            if not self.isVisible():
                return
            self.catalogs[catalog_key] = entities
            self.status.setText("")
            # Keep currently assigned offline entities visible in the picker.
            by_id = {x["entityId"]: x for x in entities if isinstance(x, dict)
                     and cc.entity_id(x.get("entityId"), camera)}
            for item in by_id.values():
                item = dict(item)
                eid = item["entityId"]
                item["name"] = cc.display_name(eid, item.get("friendly_name") or item.get("name"))
                by_id[eid] = item
            for group in ("cameras", "triggerCameras", "triggers"):
                for item in self.draft[group]:
                    current = by_id.get(item["entityId"])
                    if current:
                        item["name"] = current["name"]
            self.update_summary()
            self.build_trigger_rows()
            self.build_order_rows("cameras")
            self.build_order_rows("triggerCameras")
            for item in self.draft[key]:
                by_id.setdefault(item["entityId"], item)
            previous = {x["entityId"]: x for x in self.draft[key]}
            dlg = EntityPickerDialog(f"Select {'cameras' if camera else 'trigger entries'} (max {limit})",
                                     list(by_id.values()), self.window(), multi_select=True,
                                     selected_entity_ids=list(previous), friendly_names_only=True)
            def chosen(items):
                if len(items) > limit:
                    self.status.setText(f"Choose at most {limit}. Previous selection retained.")
                    return
                # Preserve existing display order; append newly selected entries.
                ids = {x["entityId"] for x in items}
                rows = [x for x in self.draft[key] if x["entityId"] in ids]
                for x in items:
                    eid = x["entityId"]
                    if eid in previous:
                        continue
                    item = {"entityId":eid, "name":cc.display_name(eid, x.get("name"))}
                    if not camera:
                        item["state"] = "on" if eid.split(".")[0] in {"binary_sensor", "switch", "input_boolean", "light"} else "*"
                    rows.append(item)
                self.draft[key] = rows
                self.status.setText("")
                self.update_summary()
                if not camera:
                    self.build_trigger_rows()
                else:
                    self.build_order_rows(key)
            dlg.selectedMany.connect(chosen)
            dlg.exec_()
        def failed(_):
            self.loading = False
            self.status.setText("Unable to load Home Assistant entities. Check the connection.")
        if catalog_key in self.catalogs:
            show(self.catalogs[catalog_key])
        else:
            self.loading = True
            self.status.setText("Loading Home Assistant entities…")
            self.owner.load_ha_entities_async("camera-picker-"+key, ["camera"] if camera else [], show, failed)

    def save_settings(self):
        if not self.loaded or self.loading or self.saving or self.owner._settings_write_jobs:
            return
        raw = {**self.draft, "enabled": self.enabled.isChecked(), "pageSize": self.size.currentData(),
               "triggerEnabled": self.trigger_enabled.isChecked(), "timeoutSeconds": self.seconds.value()}
        try:
            settings = cc.validate(raw)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.saving = True
        self.set_editable(False)
        self.status.setText("Saving and verifying Camera settings…")
        def worker():
            result = self.owner.s.api.post("/api/settings/feature-config", {"camera":settings}, timeout=5)
            if not isinstance(result, dict) or result.get("ok") is not True:
                raise RuntimeError("Backend did not confirm Camera settings.")
            record = self.owner.s.api.get_config_record(timeout=5)
            if not isinstance(record, dict) or record.get("ok") is not True or not isinstance(record.get("config"), dict):
                raise RuntimeError("Saved Camera settings could not be read back.")
            actual = record["config"].get("camera")
            if actual is None or cc.validate(actual) != settings:
                raise RuntimeError("Saved Camera settings do not match the selection.")
            return actual
        def done(actual):
            self.saving = False
            self.owner.s.config["camera"] = copy.deepcopy(actual)
            self.loaded = True
            self.refresh()
            self.set_editable(True)
            self.status.setText("Camera settings saved and verified.")
            parent = self.owner.parent()
            if parent is not None and hasattr(parent, "refresh_camera_feature"):
                parent.refresh_camera_feature()
        def failed(error):
            self.saving = False
            self.set_editable(True)
            self.status.setText("Unable to verify Camera settings: " + str(error) + " Your selections are retained here.")
        self.owner.run_settings_write("camera-save", worker, done, failed)


class CameraSettingsDialog(QDialog):
    """Direct Camera-tab configuration, using the exact same editor/save path."""
    completed = pyqtSignal(object)

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.s = state
        self._settings_write_jobs = 0
        self._jobs = {}
        self._seq = 0
        self.completed.connect(self._complete)
        self.setModal(True)
        self.setWindowTitle("Camera Configuration")
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        themed_stylesheet(self, """
            QDialog {background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #2a3d40,stop:0.5 #182c31,stop:1 #101c23);color:#f7fbff;}
            QLabel {color:#f7fbff;background:transparent;border:0;}
            QScrollArea {background:transparent;border:0;}
            QScrollBar:vertical {width:14px;background:rgba(255,255,255,0.05);border-radius:7px;}
            QScrollBar::handle:vertical {background:#77bdb9;min-height:36px;border-radius:7px;}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
        """, """
            QDialog {background:#09111f;color:#f7fbff;}
            QLabel {color:#f7fbff;background:transparent;border:0;}
            QScrollArea {background:transparent;border:0;}
            QScrollBar:vertical {width:14px;background:rgba(255,255,255,0.05);border-radius:7px;}
            QScrollBar::handle:vertical {background:#569bd2;min-height:36px;border-radius:7px;}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel("Camera Configuration")
        title.setFont(font(22))
        header.addWidget(title, 1)
        self.back = RoundButton("Back", min_h=46)
        self.back.clicked.connect(self.reject)
        header.addWidget(self.back)
        root.addLayout(header)
        self.editor = CameraSettingsEditor(self)
        root.addWidget(self.editor.top_bar)
        self.editor.top_bar.show()
        self.scroll = QScrollArea(self)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.editor)
        root.addWidget(self.scroll, 1)
        if parent is not None:
            self.resize(max(640, min(1120, parent.width()-60)), max(420, min(740, parent.height()-40)))
        else:
            self.resize(1000, 700)
        self.editor.refresh_from_backend()

    def run_settings_async(self, name, worker, done, failed):
        self._seq += 1
        job = self._seq
        self._jobs[job] = (done, failed)
        def target():
            try:
                payload = (job, True, worker())
            except Exception as exc:
                payload = (job, False, str(exc))
            try:
                self.completed.emit(payload)
            except RuntimeError:
                pass
        threading.Thread(target=target, name="camera-config-"+name, daemon=True).start()

    def _complete(self, payload):
        job, ok, result = payload
        callbacks = self._jobs.pop(job, None)
        if callbacks:
            callback = callbacks[0 if ok else 1]
            if callback:
                callback(result)

    def run_settings_write(self, name, worker, done, failed):
        self._settings_write_jobs += 1
        self.back.setEnabled(False)
        def finish(callback, value):
            self._settings_write_jobs -= 1
            self.back.setEnabled(not self._settings_write_jobs)
            callback(value)
        self.run_settings_async(name, worker, lambda value: finish(done, value), lambda value: finish(failed, value))

    def load_ha_entities_async(self, name, domains, done, failed):
        payload = self.s.ha_payload({"domains": list(domains)})
        self.run_settings_async(name, lambda: self.s.api.post("/api/ha/entities", payload).get("entities") or [],
                                done, failed)

    def reject(self):
        # A save disables ordinary Back/Escape, but thermal protection must
        # still be able to dismiss any modal immediately.
        if not self._settings_write_jobs or getattr(self.parentWidget(), "_thermal_protection_active", False):
            super().reject()

    def showEvent(self, event):
        super().showEvent(event)
        parent = self.parentWidget()
        if parent is not None:
            self.move(parent.frameGeometry().center() - self.rect().center())
