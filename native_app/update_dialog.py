"""Touch-friendly, cancellable firmware-update scope confirmation."""

from PyQt5.QtCore import QRectF, QSize, Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPen
from PyQt5.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QScroller, QVBoxLayout, QWidget,
)

from pin_signal import RoundedPinDialog
from theme import font, original_theme, themed_stylesheet
from widgets import RoundButton


class UpdateIcon(QWidget):
    """Small, static download glyph matching the thermostat's glass controls."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(62, 62)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        accent = QColor("#68dfff" if original_theme() else "#a0eedc")
        painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 105), 1))
        painter.setBrush(QColor(accent.red(), accent.green(), accent.blue(), 20))
        painter.drawEllipse(QRectF(2, 2, 58, 58))
        painter.setPen(QPen(accent, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawLine(31, 15, 31, 37)
        painter.drawLine(23, 29, 31, 37)
        painter.drawLine(39, 29, 31, 37)
        painter.drawLine(18, 39, 18, 46)
        painter.drawLine(18, 46, 44, 46)
        painter.drawLine(44, 46, 44, 39)


class FetchUpdateDialog(RoundedPinDialog):
    """Return an explicit update scope; dismissal never starts an update."""

    ALL = "all"
    LOCAL = "local"
    CANCEL = "cancel"

    def __init__(self, peers, parent=None, *, discovery_failed=False):
        # Reuse the keypad's real window mask: the corners remain rounded
        # on the Pi's native X11 display even without a compositor.
        super().__init__(parent)
        self.choice = self.CANCEL
        self.setObjectName("fetchUpdateDialog")
        self.setWindowTitle("Fetch Update")
        self.setModal(True)
        self.setFixedSize(650, 450 if not discovery_failed else 300)
        themed_stylesheet(self, """
            QDialog#fetchUpdateDialog {
                background:qlineargradient(x1:0,y1:0,x2:1,y2:1,
                    stop:0 #344b4e, stop:0.44 #1d343b, stop:1 #101e29);
                border:1px solid rgba(196,239,230,0.44);
                border-radius:28px;
                color:#f5fcfb;
            }
            QLabel {color:#f2faf9; background:transparent; border:0;}
            QListWidget {
                background:rgba(9,23,30,0.58);
                border:1px solid rgba(182,224,219,0.25);
                border-radius:16px; padding:7px 12px; color:#edf8f7;
            }
            QListWidget::item {padding:4px 7px; border-bottom:1px solid rgba(182,224,219,0.12);}
            QScrollBar:vertical {background:rgba(255,255,255,0.05); width:14px; border-radius:7px;}
            QScrollBar::handle:vertical {background:rgba(160,238,220,0.54); min-height:28px; border-radius:7px;}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent;}
        """, """
            QDialog#fetchUpdateDialog {
                background:qlineargradient(x1:0,y1:0,x2:1,y2:1,
                    stop:0 #1b2940, stop:0.55 #111b30, stop:1 #0b1120);
                border:1px solid rgba(113,207,249,0.40);
                border-radius:28px;
                color:#f7fbff;
            }
            QLabel {color:#f0f6ff; background:transparent; border:0;}
            QListWidget {
                background:rgba(6,12,24,0.70);
                border:1px solid rgba(118,170,217,0.30);
                border-radius:16px; padding:7px 12px; color:#edf4ff;
            }
            QListWidget::item {padding:4px 7px; border-bottom:1px solid rgba(118,170,217,0.15);}
            QScrollBar:vertical {background:rgba(255,255,255,0.05); width:14px; border-radius:7px;}
            QScrollBar::handle:vertical {background:rgba(104,223,255,0.52); min-height:28px; border-radius:7px;}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent;}
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 22, 28, 24)
        root.setSpacing(10)
        root.addWidget(UpdateIcon(self), 0, Qt.AlignHCenter)

        self.title_label = QLabel(
            "Update this device?" if discovery_failed else "Do you want to update all devices?"
        )
        self.title_label.setAlignment(Qt.AlignCenter)
        self.title_label.setTextFormat(Qt.PlainText)
        self.title_label.setFont(font(22, QFont.Black))
        self.title_label.setWordWrap(True)
        root.addWidget(self.title_label)

        self.status_label = QLabel(
            "Other screens could not be discovered." if discovery_failed
            else f"{len(peers) + 1} thermostat screens detected, including this device."
        )
        self.status_label.setAlignment(Qt.AlignCenter)
        self.status_label.setWordWrap(True)
        self.status_label.setFont(font(12, QFont.Normal))
        self.status_label.setStyleSheet("color:#c7dddf;" if not original_theme() else "color:#c6d5eb;")
        root.addWidget(self.status_label)

        if not discovery_failed:
            self.device_list = QListWidget(self)
            self.device_list.setAccessibleName("Detected thermostat screens")
            self.device_list.setFont(font(11, QFont.Bold))
            self.device_list.setSelectionMode(QAbstractItemView.NoSelection)
            self.device_list.setFocusPolicy(Qt.NoFocus)
            self.device_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.device_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
            self.device_list.setTextElideMode(Qt.ElideRight)
            self.device_list.setFixedHeight(125)
            QScroller.grabGesture(self.device_list.viewport(), QScroller.LeftMouseButtonGesture)
            for name in ["This device (local)"] + [
                " ".join(str(peer["name"]).split()) or "Thermostat" for peer in peers
            ]:
                item = QListWidgetItem(name)
                item.setSizeHint(QSize(0, 33))
                item.setToolTip(name)
                self.device_list.addItem(item)
            root.addWidget(self.device_list)

        self.note_label = QLabel(
            "Only this screen will be updated. It may restart." if discovery_failed
            else "Selected devices may restart during the update."
        )
        self.note_label.setAlignment(Qt.AlignCenter)
        self.note_label.setWordWrap(True)
        self.note_label.setFont(font(11, QFont.Normal))
        self.note_label.setStyleSheet("color:#b7cdcf;" if not original_theme() else "color:#afc0d7;")
        root.addWidget(self.note_label)
        root.addStretch(1)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.cancel_button = RoundButton("Cancel", min_h=58, kind="danger")
        self.local_button = RoundButton("Update this device" if discovery_failed else "No · This device only",
                                        min_h=58, active=discovery_failed)
        self.all_button = None
        row.addWidget(self.cancel_button, 1)
        row.addWidget(self.local_button, 2)
        if not discovery_failed:
            self.all_button = RoundButton("Yes · Update all", active=True, min_h=58)
            row.addWidget(self.all_button, 2)
            self.all_button.clicked.connect(lambda: self._select(self.ALL))
        for button in (self.cancel_button, self.local_button, self.all_button):
            if button is not None:
                button.setAutoDefault(False)
                button.setDefault(False)
                button.setFont(font(12, QFont.Bold))
        self.cancel_button.clicked.connect(self.reject)
        self.local_button.clicked.connect(lambda: self._select(self.LOCAL))
        root.addLayout(row)
        self.cancel_button.setFocus(Qt.OtherFocusReason)

    def _select(self, choice):
        self.choice = choice
        self.accept()

    def reject(self):
        self.choice = self.CANCEL
        super().reject()

    def showEvent(self, event):
        super().showEvent(event)
        parent = self.parentWidget()
        screen = self.screen()
        if parent is not None:
            bounds = parent.frameGeometry()
        elif screen is not None:
            bounds = screen.availableGeometry()
        else:
            return
        self.move(bounds.center() - self.rect().center())

    @classmethod
    def ask(cls, parent, peers, *, discovery_failed=False):
        dlg = cls(peers, parent, discovery_failed=discovery_failed)
        result = dlg.exec_()
        choice = dlg.choice if result == QDialog.Accepted else cls.CANCEL
        dlg.deleteLater()
        return choice
