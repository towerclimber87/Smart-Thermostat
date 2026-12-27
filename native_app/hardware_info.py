"""Read-only, touch-friendly hardware status view for Comfort Setup."""
from __future__ import annotations

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from theme import font, themed_stylesheet
from widgets import RoundButton


def mapping(value):
    return value if isinstance(value, dict) else {}


def display(value, fallback="Unavailable"):
    return fallback if value is None or value == "" else str(value)


def on_off(value):
    return "ON" if value is True else "OFF" if value is False else "Unavailable"


def available(value):
    return "Available" if value is True else "Unavailable" if value is False else "Not reported"


def temperature(data):
    data = mapping(data)
    f, c = data.get("temperatureF"), data.get("temperatureC")
    try:
        if f is not None:
            return f"{float(f):.1f}°F" + (f" / {float(c):.1f}°C" if c is not None else "")
        if c is not None:
            return f"{float(c):.1f}°C"
    except (ValueError, TypeError):
        pass
    return "Unavailable"


class HardwareInformationDialog(QDialog):
    refresh_requested = pyqtSignal()

    def __init__(self, parent, cached_info=None):
        super().__init__(parent)
        self.setObjectName("settings-hardware")
        self.setWindowTitle("Hardware Information")
        self.setModal(True)
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.resize(min(1180, max(640, parent.width()-64)), min(690, max(430, parent.height()-70)))
        self.loading = False
        self.info = mapping(cached_info).copy()
        self.hardware = {}
        self.errors = {}
        self.value_labels = {}
        themed_stylesheet(self, """
            QDialog { background:#0b1727; color:#f7fbff; border:2px solid #5099ad; border-radius:20px; }
            QLabel { background:transparent; border:0; color:#f7fbff; }
            QScrollArea {background:transparent;border:0;}
            QScrollArea > QWidget > QWidget {background:transparent;}
            QScrollBar:vertical {background:#18282f; width:12px; border-radius:6px;}
            QScrollBar::handle:vertical {background:#55a9bb; min-height:40px; border-radius:6px;}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
        """, """
            QDialog { background:#09111f; color:#f7fbff; border:2px solid #5099ad; border-radius:20px; }
            QLabel { background:transparent; border:0; color:#f7fbff; }
            QScrollArea {background:transparent;border:0;}
            QScrollArea > QWidget > QWidget {background:transparent;}
        """)
        self.build()
        self.render()

    def showEvent(self, event):
        super().showEvent(event)
        parent = self.parentWidget()
        if parent:
            center = parent.mapToGlobal(parent.rect().center())
            frame = self.frameGeometry()
            frame.moveCenter(center)
            self.move(frame.topLeft())

    def build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 20)
        root.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel("Hardware Information")
        title.setFont(font(21, QFont.Black))
        header.addWidget(title, 1)
        self.refresh_button = RoundButton("Refresh", active=False, min_h=42)
        self.refresh_button.setMinimumWidth(125)
        self.refresh_button.clicked.connect(self.refresh_requested.emit)
        back = RoundButton("Back", active=True, min_h=42)
        back.setMinimumWidth(110)
        back.clicked.connect(self.reject)
        header.addWidget(self.refresh_button)
        header.addWidget(back)
        root.addLayout(header)
        self.status = QLabel("Read-only system and hardware status.")
        self.status.setObjectName("hardware-status")
        self.status.setWordWrap(True)
        self.status.setFont(font(10, QFont.Bold))
        self.status.setStyleSheet("color:#b3cdd5;")
        root.addWidget(self.status)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        self.grid = QGridLayout(content)
        self.grid.setContentsMargins(2, 2, 2, 4)
        self.grid.setSpacing(12)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1)
        self.grid.setRowStretch(2, 1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

    def set_loading(self, loading):
        self.loading = bool(loading)
        self.refresh_button.setEnabled(not self.loading)
        self.refresh_button.setText("Refreshing…" if self.loading else "Refresh")
        if loading:
            self.status.setText("Reading system information and scanning hardware…")
            self.status.setStyleSheet("color:#b3cdd5;")

    def set_result(self, result):
        result = mapping(result)
        self.errors = {k: str(result.get(k) or "") for k in ("infoError", "hardwareError") if result.get(k)}
        if isinstance(result.get("info"), dict):
            self.info = result["info"]
        if isinstance(result.get("hardware"), dict):
            self.hardware = result["hardware"]
        self.set_loading(False)
        if self.errors:
            sources = [name for key, name in (("infoError", "System"), ("hardwareError", "Hardware")) if key in self.errors]
            self.status.setText("Could not refresh " + " and ".join(sources) + ". Previously displayed readings may be stale. Tap Refresh to retry.")
            self.status.setStyleSheet("color:#ffbcad;")
        else:
            self.status.setText("Updated just now · Read-only status")
            self.status.setStyleSheet("color:#a0eee5;")
        self.render()

    def card(self, title, rows, row, col):
        frame = QFrame()
        frame.setObjectName("hardware-card")
        frame.setStyleSheet("QFrame#hardware-card {background:#102339; border:1px solid #3c6376; border-radius:14px;} QLabel {background:transparent;border:0;}")
        frame.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(15, 12, 15, 13)
        layout.setSpacing(7)
        heading = QLabel(title)
        heading.setFont(font(14, QFont.Black))
        heading.setStyleSheet("color:#9de9e7;")
        layout.addWidget(heading)
        for key, label, value, tone in rows:
            pair = QHBoxLayout()
            pair.setSpacing(10)
            caption = QLabel(label)
            caption.setFont(font(10, QFont.Bold))
            caption.setStyleSheet("color:#aebfd0;")
            caption.setWordWrap(True)
            val = QLabel(display(value))
            val.setObjectName("hardware-value:" + key)
            val.setTextFormat(Qt.PlainText)
            val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            val.setWordWrap(True)
            val.setFont(font(11, QFont.Bold))
            val.setStyleSheet(f"color:{tone or '#f7fbff'};")
            self.value_labels[key] = val
            pair.addWidget(caption, 2)
            pair.addWidget(val, 3)
            layout.addLayout(pair)
        layout.addStretch(1)
        self.grid.addWidget(frame, row, col)

    @staticmethod
    def color(value):
        return "#9de9e7" if value is True else "#aebfd0" if value is False else "#d1dbe5"

    def render(self):
        while self.grid.count():
            item = self.grid.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.value_labels.clear()
        info, hw = self.info, self.hardware
        gpio, relays = mapping(hw.get("gpio")), mapping(hw.get("relays"))
        rgb, manual = mapping(hw.get("rgb")), mapping(hw.get("manual"))
        i2c, sensor = mapping(hw.get("i2c")), mapping(hw.get("localTempSensor"))
        thermal = mapping(info.get("thermalProtection"))
        self.card("System", [
            ("unit", "Thermostat", info.get("thermostatName") or info.get("name"), ""),
            ("version", "Software version", info.get("version"), ""),
            ("host", "Hostname", info.get("host"), ""),
            ("address", "Network address", info.get("address") or info.get("ipAddress"), ""),
            ("uptime", "System uptime", info.get("systemUptime") or info.get("uptime"), ""),
            ("app-uptime", "App uptime", info.get("appUptime"), ""),
        ], 0, 0)
        self.card("Temperature & GPIO", [
            ("cpu", "CPU temperature", temperature({"temperatureF":info.get("cpuTempF"),"temperatureC":info.get("cpuTempC")}), ""),
            ("thermal", "Throttle status", info.get("throttled"), ""),
            ("gpio", "GPIO backend", gpio.get("backend"), ""),
            ("gpio-available", "GPIO connection", available(gpio.get("available")), self.color(gpio.get("available"))),
            ("source", "Relay control source", gpio.get("source"), ""),
            ("manual", "Manual override", on_off(manual.get("active")), self.color(manual.get("active"))),
        ], 0, 1)
        relay_rows = []
        for key, title in (("heat","Heating"),("cool","Cooling"),("fan","Fan")):
            relay = mapping(relays.get(key))
            state = relay.get("on") if gpio.get("available") is True else None
            pin = f" · GPIO {relay['gpio']}" if relay.get("gpio") is not None else ""
            relay_rows.append((key, title + pin, on_off(state), self.color(state)))
        relay_rows.extend([
            ("rgb", "RGB indicator", on_off(rgb.get("on")) if rgb.get("available") is True else "Unavailable", self.color(rgb.get("on")) if rgb.get("available") else ""),
            ("rgb-color", "Indicator color", rgb.get("color") if rgb.get("available") is True else None, ""),
        ])
        self.card("Outputs", relay_rows, 1, 0)
        addresses = i2c.get("addresses")
        addresses_text = ", ".join(str(a) for a in addresses) if isinstance(addresses, list) and addresses else "None detected" if i2c.get("available") is True else "Unavailable"
        self.card("Onboard Sensors", [
            ("sensor", "Room temperature", temperature(sensor) if sensor.get("available") is True else "Unavailable", ""),
            ("sensor-source", "Sensor", sensor.get("label") or sensor.get("source"), ""),
            ("i2c", "I²C bus", i2c.get("devicePath") or i2c.get("bus"), ""),
            ("i2c-status", "I²C scan", available(i2c.get("available")), self.color(i2c.get("available"))),
            ("i2c-addresses", "Detected addresses", addresses_text, ""),
        ], 1, 1)
