"""Touchscreen photo frame with a bounded, temporary page-peel animation."""
import time
from PyQt5.QtCore import QRect, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF, QFont, QPainterPath, QLinearGradient
from PyQt5.QtCore import QPointF
from PyQt5.QtWidgets import QAbstractButton, QButtonGroup, QCheckBox, QHBoxLayout, QSizePolicy, QWidget
from photo_frame import MAX_PHOTOS, shuffled_cycle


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
    for label,key in (("Artwork (Windows):","artworkWindows"),("Artwork (SMB):","artworkSmbUrl"),("Artwork IP fallback:","artworkIpWindows"),("Artwork IP (SMB):","artworkIpSmbUrl")):
        if share.get(key): lines.extend([label, str(share[key])])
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
    rows = [
        ("iPhone / iPad","Files → Browse → Connect to Server",*values(smb,ip_smb)),
        ("Android","SMB3-capable file manager → Add network storage (SMB)",*values(smb,ip_smb)),
        ("Windows PC","File Explorer → Map network drive",*values(unc,ip_unc)),
        ("Mac","Finder → Go → Connect to Server",*values(smb,ip_smb)),
    ]
    if share.get("artworkWindows"):
        rows.append(("Artwork / Windows", "File Explorer", *values(share["artworkWindows"],share.get("artworkIpWindows",""))))
    if share.get("artworkSmbUrl"):
        rows.append(("Artwork / SMB", "iPhone, Android, Mac", *values(share["artworkSmbUrl"],share.get("artworkIpSmbUrl",""))))
    return rows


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
        p.drawText(QRectF(48,0,max(0,self.width()-54),self.height()),Qt.AlignVCenter|Qt.AlignLeft|Qt.TextWordWrap,self.text())


class _GallerySegment(QAbstractButton):
    def __init__(self, label, parent):
        super().__init__(parent)
        self.setText(label)
        self.setAccessibleName(label)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setFocusPolicy(Qt.StrongFocus)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        selected, enabled = self.isChecked(), self.isEnabled()
        inset = QRectF(self.rect()).adjusted(1,1,-1,-1)
        if selected or self.isDown():
            fill = QColor(50,127,119) if self.isDown() else QColor(34,91,91)
            p.setBrush(fill if enabled else QColor(51,70,79))
            p.setPen(QPen(QColor(118,226,198,220 if enabled else 80),1.2))
            p.drawRoundedRect(inset,18,18)
        elif self.hasFocus():
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(133,166,185,150),1,Qt.DotLine))
            p.drawRoundedRect(inset,18,18)
        p.setFont(QFont("Arial",14,QFont.Bold if selected else QFont.Normal))
        p.setPen(QColor(247,251,255) if selected and enabled else
                 QColor(181,205,221) if enabled else QColor(112,132,145))
        p.drawText(self.rect(),Qt.AlignCenter,self.text())


class GallerySourceToggle(QWidget):
    """Compact, exclusive two-option control: tap a label to select it."""
    valueChanged = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(264,50)
        self.setAccessibleName("Display gallery")
        self.setAccessibleDescription("Select Photos or Artwork for automatic sleep and persistent display")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4,4,4,4)
        layout.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        for value,label in enumerate(("Photos","Artwork")):
            button = _GallerySegment(label,self)
            self._group.addButton(button,value)
            layout.addWidget(button,1)
            if value == 0:
                button.setChecked(True)
            button.toggled.connect(lambda checked, value=value:
                                   self.valueChanged.emit(value) if checked else None)

    def value(self):
        return self._group.checkedId()

    def setValue(self, value):
        button = self._group.button(int(value))
        if button is not None:
            button.setChecked(True)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor(12,25,39))
        p.setPen(QPen(QColor(133,166,185,125),1.3))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1,1,-1,-1),24,24)


class PersistentGalleryToggle(PhotoOptionCheckBox):
    """Full-row touch target with a modern track and thumb."""
    def __init__(self, parent=None):
        super().__init__("Persistent Photo", parent)
        self.setMinimumHeight(54)
        self.setAccessibleDescription("Return to the selected gallery after 30 seconds without touch")

    def set_gallery(self, artwork):
        label = "Persistent Artwork" if artwork else "Persistent Photo"
        self.setText(label)
        self.setAccessibleName(label)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        active, enabled = self.isChecked(), self.isEnabled()
        p.setPen(QPen(QColor(116,226,197,185) if active else QColor(133,166,185,105), 1.3))
        p.setBrush(QColor(24,48,58) if active else QColor(14,29,43))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1,1,-1,-1),12,12)
        track = QRectF(14,(self.height()-30)/2,54,30)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(61,190,158) if active and enabled else QColor(72,95,112))
        p.drawRoundedRect(track,15,15)
        p.setBrush(QColor(245,251,255) if enabled else QColor(153,169,182))
        p.drawEllipse(QPointF(track.right()-15 if active else track.left()+15,track.center().y()),11,11)
        p.setFont(QFont("Arial",14,QFont.Bold))
        p.setPen(QColor(247,251,255) if enabled else QColor(140,160,170))
        p.drawText(QRectF(82,0,max(0,self.width()-90),self.height()),Qt.AlignLeft|Qt.AlignVCenter,self.text())


class PhotoFrameButton(QAbstractButton):
    def __init__(self, parent=None, *, artwork=False):
        super().__init__(parent)
        self.artwork = artwork
        self.setFixedSize(58, 58)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("Artwork" if artwork else "Photos")
        self.setToolTip("View Artwork" if artwork else "View Photos")

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        opacity = 255 if self.isEnabled() else 105
        p.setPen(QPen(QColor(110, 150, 175, opacity), 1.2))
        p.setBrush(QColor(23, 43, 59, 245))
        p.drawEllipse(QRectF(self.rect()).adjusted(1,1,-1,-1))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(213,230,239,opacity))
        if self.artwork:
            palette=QPainterPath(QPointF(29,12))
            palette.cubicTo(6,12,8,45,27,46)
            palette.cubicTo(34,47,36,41,32,37)
            palette.cubicTo(28,31,36,29,42,31)
            palette.cubicTo(54,29,46,12,29,12)
            palette.closeSubpath()
            p.drawPath(palette)
            p.setBrush(QColor(52,83,103,opacity))
            for x,y in ((21,20),(30,18),(39,22),(17,29)):
                p.drawEllipse(QPointF(x,y),3,3)
        else:
            p.drawRoundedRect(QRectF(14,11,30,36),5,5)
            p.setBrush(QColor(37,67,86,opacity))
            p.drawRoundedRect(QRectF(18,15,22,23),2,2)
            p.setBrush(QColor(180,208,223,opacity))
            p.drawPolygon(QPolygonF([QPointF(18,36),QPointF(26,24),QPointF(32,31),QPointF(36,27),QPointF(40,36)]))
            p.drawEllipse(QPointF(35,21),3,3)
            p.setPen(QPen(QColor(71,109,131,opacity),2,Qt.SolidLine,Qt.RoundCap))
            p.drawLine(24,42,34,42)


class PhotoNavigationButton(QAbstractButton):
    """A subtle overlaid chevron with a full-height edge touch target."""
    def __init__(self, direction, parent):
        super().__init__(parent)
        self.direction = direction
        self.setAccessibleName("Previous photo" if direction < 0 else "Next photo")
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        center = QRectF(self.rect()).center()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 125 if self.isDown() else 65))
        p.drawEllipse(center, 17, 17)
        p.setPen(QPen(QColor(255, 255, 255, 235 if self.isDown() else 175),
                      2.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        span = min(9.0, self.width()/5.0, self.height()/5.0)
        x, y = center.x(), center.y()
        p.drawPolyline(QPolygonF([QPointF(x-self.direction*span/2, y-span),
                                  QPointF(x+self.direction*span/2, y),
                                  QPointF(x-self.direction*span/2, y+span)]))


class PhotoFrameOverlay(QAbstractButton):
    finished = pyqtSignal()
    playbackEnded = pyqtSignal()  # duration elapsed or all images unreadable

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.setAccessibleName("Photo Frame — side arrows change photo; tap elsewhere to exit")
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self._pixmap = QPixmap()
        self._outgoing = QPixmap()
        self._transition_started = 0.0
        self._transition_timer = QTimer(self)
        self._transition_timer.setInterval(40)  # 25 fps, only while peeling
        self._transition_timer.timeout.connect(self._transition_tick)
        self._continuous = False
        self._settings = {}
        self._revision = None
        self._paused = False
        self._paused_slide_ms = None
        self._paused_duration_ms = None
        # A bounded timeline remembers actual shuffled playback in both
        # directions, including across automatic cycle boundaries.
        self._order = []
        self._position = -1
        self._ids = []
        self._previous = None
        self._previous_button = PhotoNavigationButton(-1, self)
        self._next_button = PhotoNavigationButton(1, self)
        self._previous_button.clicked.connect(self._rewind)
        self._next_button.clicked.connect(self._advance)
        self._slide_timer = QTimer(self)
        self._slide_timer.setSingleShot(True)
        self._slide_timer.timeout.connect(self._auto_advance)
        self._duration_timer = QTimer(self)
        self._duration_timer.setSingleShot(True)
        self._duration_timer.timeout.connect(self._duration_expired)
        self.clicked.connect(self.finished)
        self.hide()

    def active(self):
        return self._revision is not None

    def paused(self):
        return self._paused

    def pause(self):
        """Suspend the presentation, not the gallery, history or decoded frame."""
        if not self.active() or self._paused:
            return False
        self._finish_transition()
        self._paused = True
        self._paused_slide_ms = max(1, self._slide_timer.remainingTime()) if self._slide_timer.isActive() else None
        self._paused_duration_ms = max(1, self._duration_timer.remainingTime()) if self._duration_timer.isActive() else None
        self._slide_timer.stop()
        self._duration_timer.stop()
        self.setDown(False)
        self._previous_button.setDown(False)
        self._next_button.setDown(False)
        self.hide()
        return True

    def resume(self):
        if not self.active() or not self._paused:
            return False
        slide, duration = self._paused_slide_ms, self._paused_duration_ms
        self._paused = False
        self._paused_slide_ms = self._paused_duration_ms = None
        self._layout_navigation()
        self.show()
        self.raise_()
        if len(self._ids) > 1:
            self._slide_timer.start(slide if slide is not None else self._settings["intervalSeconds"] * 1000)
        if duration is not None:
            self._duration_timer.start(duration)
        return True

    def start(self, snapshot, *, continuous=False):
        self.stop()
        self._continuous = bool(continuous)
        self._settings = snapshot["settings"]
        self._ids = [p["id"] for p in snapshot["photos"]]
        if not self._settings["enabled"] or not self._ids:
            return False
        self._revision = snapshot["revision"]
        self._order = shuffled_cycle(self._ids, self._settings["shuffle"])
        if not self._load_step(1):
            self.stop()
            return False
        self.show()
        self.raise_()
        self._restart_slide_timer()
        if self._settings["durationMinutes"] and not self._continuous:
            self._duration_timer.start(self._settings["durationMinutes"] * 60000)
        return True

    def _load_step(self, direction):
        # Decode only the image being viewed. Skip unavailable photos and
        # retain at most three cycles of IDs (never decoded image history).
        index = self._position
        attempted = set()
        # History may contain repeated IDs after deleting photos from a
        # synchronized library. Skip them without repeatedly decoding them.
        for _ in range(4*MAX_PHOTOS):
            index += direction
            if index >= len(self._order):
                self._order.extend(shuffled_cycle(self._ids, self._settings["shuffle"], self._order[-1] if self._order else None))
                excess = max(0, len(self._order)-3*MAX_PHOTOS)
                if excess:
                    del self._order[:excess]
                    index -= excess
                    self._position -= excess
            elif index < 0:
                if self._settings["shuffle"]:
                    # Start an earlier cycle, avoiding an immediate repeat
                    # at the join, then keep it for repeatable forward/back.
                    cycle = shuffled_cycle(self._ids, True, self._order[0] if self._order else None)
                    cycle.reverse()
                else:
                    cycle = list(self._ids)
                self._order[:0] = cycle
                self._position += len(cycle)
                index += len(cycle)
                del self._order[3*MAX_PHOTOS:]
            photo_id = self._order[index]
            if photo_id == self._previous or photo_id in attempted:
                continue
            attempted.add(photo_id)
            pixmap = QPixmap(str(self.store.path_for(photo_id)))
            if not pixmap.isNull():
                self._pixmap = pixmap
                self._position = index
                self._previous = photo_id
                self._layout_navigation()
                self.update()
                return True
            if len(attempted) >= len(self._ids) - int(self._previous in self._ids):
                break
        # If only the current image is readable, retain it rather than
        # exiting just because the other photos are temporarily unavailable.
        if self._previous in self._ids:
            pixmap = QPixmap(str(self.store.path_for(self._previous)))
            if not pixmap.isNull():
                self._pixmap = pixmap
                self._position = min((i for i, photo_id in enumerate(self._order) if photo_id == self._previous),
                                     key=lambda i: abs(i-index), default=-1)
                self._layout_navigation()
                self.update()
                return True
        return False

    def _duration_expired(self):
        if self.active() and not self._paused and not self._continuous:
            self.playbackEnded.emit()

    def _restart_slide_timer(self):
        if self._paused:
            self._paused_slide_ms = self._settings["intervalSeconds"] * 1000 if len(self._ids) > 1 else None
            return
        if len(self._ids) > 1:
            self._slide_timer.start(self._settings["intervalSeconds"] * 1000)
        else:
            self._slide_timer.stop()

    def _navigate(self, direction, *, animate=False):
        if not self.active() or self._paused or len(self._ids) < 2:
            return
        self._finish_transition()
        previous_id = self._previous
        outgoing = self._pixmap if animate else QPixmap()
        if not self._load_step(direction):
            self.playbackEnded.emit()
            return
        if animate and self._previous != previous_id and not outgoing.isNull():
            self._outgoing = outgoing
            self._transition_started = time.monotonic()
            self._transition_timer.start()
        # Manual navigation starts a fresh interval; the overall duration
        # continues running so auto-sleep behavior remains unchanged.
        self._restart_slide_timer()

    def _auto_advance(self):
        if not self.active() or self._paused or len(self._ids)<2:
            return
        # Do not move the touch target while a finger is pressed against it.
        if self.isDown() or self._previous_button.isDown() or self._next_button.isDown():
            self._slide_timer.start(200)
        else:
            self._navigate(1, animate=True)

    def _advance(self):
        self._navigate(1)

    def _rewind(self):
        self._navigate(-1)

    def reconcile(self, snapshot):
        settings = snapshot["settings"]
        if not settings["enabled"]:
            return False
        # Playback settings take effect when the slideshow is restarted, but
        # share/sync preference changes do not interrupt the current frame.
        keys = ("shuffle","intervalSeconds") if self._continuous else ("shuffle","intervalSeconds","durationMinutes")
        if any(settings[k] != self._settings[k] for k in keys):
            return False
        if self._revision == snapshot["revision"]:
            return True
        ids = [p["id"] for p in snapshot["photos"]]
        if not ids:
            return False
        old_ids = set(self._ids)
        # Re-index the history around the existing displayed photo, dropping
        # all occurrences of deleted IDs, including old shuffled cycles.
        before = sum(i in ids for i in self._order[:max(0, self._position)])
        self._order = [i for i in self._order if i in ids]
        additions = [i for i in ids if i not in old_ids]
        self._order.extend(shuffled_cycle(additions, settings["shuffle"]))
        excess = max(0, len(self._order)-3*MAX_PHOTOS)
        trim = min(before, excess)
        del self._order[:trim]
        before -= trim
        del self._order[3*MAX_PHOTOS:]
        self._ids = ids
        self._revision = snapshot["revision"]
        if self._previous not in ids:
            self._finish_transition()
            self._position = before-1
            if not self._load_step(1):
                return False
            self._restart_slide_timer()
        else:
            self._position = before
            if len(ids)==1 or (self._paused_slide_ms is None if self._paused else not self._slide_timer.isActive()):
                self._restart_slide_timer()
        self._layout_navigation()
        self.update()
        return True

    def matches(self, snapshot):
        return self._revision == snapshot["revision"] and snapshot["settings"]["enabled"]

    def stop(self):
        self._finish_transition()
        self._continuous = False
        self._paused = False
        self._paused_slide_ms = self._paused_duration_ms = None
        self._slide_timer.stop()
        self._duration_timer.stop()
        self._revision = None
        self._order = []
        self._position = -1
        self._ids = []
        self._previous = None
        self.setDown(False)
        self._previous_button.setDown(False)
        self._next_button.setDown(False)
        self._previous_button.hide()
        self._next_button.hide()
        self.hide()
        self._pixmap = QPixmap()

    def _navigation_width(self):
        # Half a physical inch when the touchscreen reports a sensible DPI;
        # clamp inaccurate firmware/EDID reports to a usable touch width.
        return min(self.width()//4, max(40, min(96, round(self.physicalDpiX()/2))))

    def _photo_rect(self, pixmap=None):
        pixmap = self._pixmap if pixmap is None else pixmap
        if pixmap.isNull():
            return QRect()
        available = QSize(max(1, self.width()), max(1, self.height()))
        size = pixmap.size()
        size.scale(available, Qt.KeepAspectRatioByExpanding)
        return QRect((self.width()-size.width())//2, (self.height()-size.height())//2,
                     size.width(), size.height())

    def _layout_navigation(self):
        show = self.active() and not self._paused and len(self._ids)>1 and not self._pixmap.isNull()
        if show:
            width = self._navigation_width()
            self._previous_button.setGeometry(0, 0, width, self.height())
            self._next_button.setGeometry(self.width()-width, 0, width, self.height())
        self._previous_button.setVisible(show)
        self._next_button.setVisible(show)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._layout_navigation()

    def _finish_transition(self):
        self._transition_timer.stop()
        if not self._outgoing.isNull():
            self._outgoing = QPixmap()
            self.update()

    def _transition_tick(self):
        if not self.active() or self._paused or time.monotonic()-self._transition_started >= 0.44:
            self._finish_transition()
        else:
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.black)
        if not self._pixmap.isNull():
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawPixmap(QRectF(self._photo_rect()), self._pixmap, QRectF(self._pixmap.rect()))
        if not self._outgoing.isNull():
            # Paint the new image beneath a retreating sheet. A curved edge and
            # narrow gradient suggest the folded paper, without mesh rendering.
            t = min(1.0, max(0.0, (time.monotonic()-self._transition_started)/0.44))
            t = t*t*(3-2*t)
            w, h = self.width(), self.height()
            edge = w*(1-t)
            fold = min(w*0.075, edge, w-edge)
            path = QPainterPath(QPointF(0,0))
            path.lineTo(edge+fold*0.35,0)
            path.cubicTo(edge-fold*0.65,h*0.30,edge+fold*0.65,h*0.72,edge-fold*0.35,h)
            path.lineTo(0,h)
            path.closeSubpath()
            p.save()
            p.setClipPath(path)
            p.drawPixmap(QRectF(self._photo_rect(self._outgoing)),self._outgoing,QRectF(self._outgoing.rect()))
            if fold > 1:
                shade = QLinearGradient(edge-fold,0,edge+fold,0)
                shade.setColorAt(0,QColor(0,0,0,0))
                shade.setColorAt(0.55,QColor(0,0,0,105))
                shade.setColorAt(0.82,QColor(240,234,220,155))
                shade.setColorAt(1,QColor(255,255,255,25))
                p.fillRect(QRectF(edge-fold,0,fold*2,h),shade)
            p.restore()
