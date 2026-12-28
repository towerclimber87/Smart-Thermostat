"""Touchscreen photo frame. One decoded image, two inactive-when-closed timers."""
from PyQt5.QtCore import QRectF, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF, QFont
from PyQt5.QtCore import QPointF
from PyQt5.QtWidgets import QAbstractButton, QCheckBox, QSizePolicy
from photo_frame import shuffled_cycle


def photo_share_connection_text(share):
    """Display backend-reported connection paths without constructing guesses."""
    if not isinstance(share, dict):
        return "Network photo sharing status unavailable."
    if not share.get("enabled"):
        return "Disabled. Enable Network Photo Sharing under Features → Photo Frame."
    lines = [str(share.get("message") or ("Network share ready" if share.get("active") else "Share not ready"))]
    windows, smb_url = share.get("windows"), share.get("smbUrl")
    if windows:
        lines.extend(["Windows:", str(windows)])
    if smb_url:
        lines.extend(["iPhone / iPad Files:", str(smb_url)])
    ip_windows, ip_smb_url = share.get("ipWindows"), share.get("ipSmbUrl")
    if ip_windows and ip_windows != windows:
        lines.extend(["IP fallback:", str(ip_windows)])
        if ip_smb_url and ip_smb_url != smb_url:
            lines.append(str(ip_smb_url))
    elif ip_smb_url and ip_smb_url != smb_url:
        lines.extend(["IP fallback:", str(ip_smb_url)])
    lines.append("Username: " + str(share.get("username") or "iha-photos"))
    lines.append("Password: Settings PIN")
    return "\n".join(lines)


def photo_share_platform_rows(share):
    """Current backend-derived connection paths, with IP fallback per platform."""
    if not isinstance(share,dict) or not share.get("enabled"):
        return []
    smb=str(share.get("smbUrl") or "")
    unc=str(share.get("windows") or "")
    ip_smb=str(share.get("ipSmbUrl") or "")
    ip_unc=str(share.get("ipWindows") or "")
    def values(primary,fallback):
        return primary, fallback if fallback and fallback!=primary else ""
    return [
        ("iPhone / iPad","Files → Browse → Connect to Server",*values(smb,ip_smb)),
        ("Android","SMB3-capable file manager → Add network storage (SMB)",*values(smb,ip_smb)),
        ("Windows PC","File Explorer → Map network drive",*values(unc,ip_unc)),
        ("Mac","Finder → Go → Connect to Server",*values(smb,ip_smb)),
    ]


class PhotoOptionCheckBox(QCheckBox):
    """Large, full-row touch target with explicit tick and selected state."""
    def __init__(self, label, parent=None):
        super().__init__(label, parent)
        self.setMinimumHeight(50)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(label)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        active=self.isChecked()
        enabled=self.isEnabled()
        bg=QColor(31,63,66,230) if active else QColor(14,29,43,225)
        line=QColor(116,226,197,205) if active else QColor(133,166,185,105)
        if not enabled:
            bg.setAlpha(100);line.setAlpha(70)
        p.setPen(QPen(line,1.4))
        p.setBrush(bg)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1,1,-1,-1),12,12)
        box=QRectF(14,(self.height()-27)/2,27,27)
        p.setPen(QPen(QColor(137,224,211),1.6))
        p.setBrush(QColor(73,192,160) if active else QColor(8,20,32))
        p.drawRoundedRect(box,7,7)
        if active:
            p.setPen(QPen(QColor(8,38,35),3,Qt.SolidLine,Qt.RoundCap,Qt.RoundJoin))
            p.drawPolyline(QPolygonF([QPointF(20,box.center().y()),QPointF(25,box.bottom()-7),QPointF(35,box.top()+7)]))
        p.setFont(QFont("Arial",14,QFont.Bold))
        p.setPen(QColor(247,251,255) if enabled else QColor(140,160,170))
        p.drawText(QRectF(53,0,max(0,self.width()-65),self.height()),Qt.AlignVCenter|Qt.AlignLeft,self.text())


class PhotoFrameButton(QAbstractButton):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(58, 58)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Photo Frame")
        self.setToolTip("Start Photo Frame")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        opacity = 255 if self.isEnabled() else 105
        p.setPen(QPen(QColor(186, 226, 220, 140), 1.4))
        p.setBrush(QColor(32, 57, 65, 235))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 20, 20)
        p.setPen(QPen(QColor(235, 246, 255, opacity), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(13, 15, 32, 28), 4, 4)
        p.drawEllipse(QRectF(20, 20, 6, 6))
        p.drawPolyline(QPolygonF([QPointF(15, 38), QPointF(24, 29), QPointF(30, 35),
                                  QPointF(37, 27), QPointF(43, 33)]))


class PhotoFrameOverlay(QAbstractButton):
    finished = pyqtSignal()
    playbackEnded = pyqtSignal()  # duration elapsed or all images unreadable

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.setAccessibleName("Photo Frame — tap anywhere to exit")
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._pixmap = QPixmap()
        self._settings = {}
        self._revision = None
        self._order = []
        self._ids = []
        self._previous = None
        self._slide_timer = QTimer(self)
        self._slide_timer.setSingleShot(True)
        self._slide_timer.timeout.connect(self._advance)
        self._duration_timer = QTimer(self)
        self._duration_timer.setSingleShot(True)
        self._duration_timer.timeout.connect(self.playbackEnded)
        self.clicked.connect(self.finished)
        self.hide()

    def active(self):
        return self._revision is not None

    def start(self, snapshot):
        self.stop()
        self._settings = snapshot["settings"]
        self._ids = [p["id"] for p in snapshot["photos"]]
        if not self._settings["enabled"] or not self._ids:
            return False
        self._revision = snapshot["revision"]
        self._order = shuffled_cycle(self._ids, self._settings["shuffle"])
        if not self._load_next():
            self.stop()
            return False
        self.show()
        self.raise_()
        if len(self._ids) > 1:
            self._slide_timer.start(self._settings["intervalSeconds"] * 1000)
        if self._settings["durationMinutes"]:
            self._duration_timer.start(self._settings["durationMinutes"] * 60000)
        return True

    def _load_next(self):
        # A missing/corrupted image must not trap the user on a black display.
        for _ in range(len(self._ids)):
            if not self._order:
                self._order = shuffled_cycle(self._ids, self._settings["shuffle"], self._previous)
            photo_id = self._order.pop(0)
            pixmap = QPixmap(str(self.store.path_for(photo_id)))
            if not pixmap.isNull():
                self._pixmap = pixmap
                self._previous = photo_id
                self.update()
                return True
        return False

    def _advance(self):
        if not self.active():
            return
        if not self._load_next():
            self.playbackEnded.emit()
            return
        self._slide_timer.start(self._settings["intervalSeconds"] * 1000)

    def reconcile(self, snapshot):
        settings = snapshot["settings"]
        if not settings["enabled"]:
            return False
        # Playback settings take effect when the slideshow is restarted, but
        # share/sync preference changes do not interrupt the current frame.
        if any(settings[k] != self._settings[k] for k in ("shuffle","intervalSeconds","durationMinutes")):
            return False
        if self._revision == snapshot["revision"]:
            return True
        ids = [p["id"] for p in snapshot["photos"]]
        if not ids:
            return False
        old_ids = set(self._ids)
        self._order = [i for i in self._order if i in ids]
        additions = [i for i in ids if i not in old_ids]
        self._order.extend(shuffled_cycle(additions, settings["shuffle"]))
        self._ids = ids
        self._revision = snapshot["revision"]
        if self._previous not in ids:
            if not self._load_next():
                return False
            if len(ids)>1:
                self._slide_timer.start(settings["intervalSeconds"]*1000)
        if len(ids)==1:
            self._slide_timer.stop()
        elif not self._slide_timer.isActive():
            self._slide_timer.start(settings["intervalSeconds"]*1000)
        return True

    def matches(self, snapshot):
        return self._revision == snapshot["revision"] and snapshot["settings"]["enabled"]

    def stop(self):
        self._slide_timer.stop()
        self._duration_timer.stop()
        self._revision = None
        self._order = []
        self._ids = []
        self._previous = None
        self.hide()
        self._pixmap = QPixmap()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.black)
        if not self._pixmap.isNull():
            size = self._pixmap.size()
            size.scale(self.size(), Qt.KeepAspectRatio)
            target = QRectF((self.width()-size.width())/2, (self.height()-size.height())/2, size.width(), size.height())
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(target, self._pixmap, QRectF(self._pixmap.rect()))
