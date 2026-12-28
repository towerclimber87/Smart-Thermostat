"""Shared native settings-detail chrome for both Camera entry points."""
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout
from settings_help import section_title, section_description, help_content
from theme import font
from widgets import RoundButton


def center_dialog_on(dialog, anchor):
    center = anchor.mapToGlobal(anchor.rect().center())
    frame = dialog.frameGeometry()
    frame.moveCenter(center)
    dialog.move(frame.topLeft())


def settings_panel(radius: int = 14) -> QFrame:
    p = QFrame()
    p.setStyleSheet(f"""
        QFrame {{
            background:qlineargradient(x1:0,y1:0,x2:1,y2:1,
                stop:0 rgba(27,39,59,0.96),
                stop:1 rgba(8,15,29,0.96));
            border:1px solid rgba(111,139,166,0.38);
            border-radius:{radius}px;
        }}
    """)
    return p

def setting_info_button(owner, key: str, large: bool = False) -> QPushButton:
    """Independent touch target. Reading help never modifies a setting."""
    title, _detail = help_content(key)
    button = QPushButton("i")
    button.setObjectName("settings-info:" + key)
    button.setAccessibleName("Information: " + title)
    button.setToolTip("About " + title)
    button.setCursor(Qt.PointingHandCursor)
    size = 48 if large else 38
    button.setFixedSize(size, size)
    button.setFont(font(15 if large else 13, QFont.Black))
    button.setStyleSheet(f"""
        QPushButton {{background:#142b3b; color:#a0f5ee;
            border:2px solid #65bfcc; border-radius:{size // 2}px; padding:0;}}
        QPushButton:pressed {{background:#327b88; color:#ffffff;}}
        QPushButton:focus {{border:2px solid #c2fff7;}}
    """)
    button.clicked.connect(lambda checked=False, b=button, k=key: show_setting_help(owner, k, b.window()))
    return button

def show_setting_help(owner, key: str, parent=None):
    title, explanation = help_content(key)
    dialog = QDialog(parent or owner)
    dialog.setObjectName("settings-info-dialog")
    dialog.setWindowTitle("About " + title)
    dialog.setModal(True)
    dialog.setWindowFlag(Qt.FramelessWindowHint, True)
    dialog.setStyleSheet("""
        QDialog {background:#0d1c2b; border:2px solid #6ccfd4; border-radius:22px;}
        QLabel {color:#f7fbff; background:transparent; border:0;}
    """)
    dialog.setFixedWidth(min(650, max(320, owner.width() - 60)))
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(26, 24, 26, 22)
    layout.setSpacing(16)
    heading = QHBoxLayout()
    marker = QLabel("i")
    marker.setAlignment(Qt.AlignCenter)
    marker.setFixedSize(38, 38)
    marker.setFont(font(15, QFont.Black))
    marker.setStyleSheet("color:#a0f5ee; background:#142b3b; border:2px solid #65bfcc; border-radius:19px;")
    heading.addWidget(marker)
    title_label = QLabel(title)
    title_label.setFont(font(19, QFont.Black))
    title_label.setWordWrap(True)
    heading.addWidget(title_label, 1)
    layout.addLayout(heading)
    body = QLabel(explanation)
    body.setTextFormat(Qt.PlainText)
    body.setWordWrap(True)
    body.setFont(font(13, QFont.Normal))
    body.setStyleSheet("color:#d4e4ed; background:transparent; border:0;")
    # QLabel's sizeHint alone can underestimate wrapped text in a fixed-width
    # dialog. Reserve the actual wrapped text height before centering it.
    body.setMinimumHeight(max(0, body.heightForWidth(dialog.width() - 52)))
    layout.addWidget(body, 1)
    done = RoundButton("Got it", active=True, min_h=44)
    done.setMinimumWidth(140)
    done.clicked.connect(dialog.accept)
    footer = QHBoxLayout()
    footer.addStretch(1)
    footer.addWidget(done)
    layout.addLayout(footer)
    dialog.adjustSize()
    dialog.resize(dialog.width(), max(260, dialog.sizeHint().height()))
    QTimer.singleShot(0, lambda: center_dialog_on(dialog, owner))
    try:
        dialog.exec_()
    finally:
        dialog.deleteLater()

def build_settings_detail(dlg, title, panel, anchor, close, top_bar=None):
    """Build the same compact, scrollable settings shell regardless of entry point."""
    dlg.setObjectName("settings-detail:" + title)
    dlg.setWindowTitle(section_title(title))
    dlg.setModal(True)
    dlg.setWindowFlag(Qt.FramelessWindowHint, True)
    dlg.setStyleSheet("""
        QDialog {
            background:qlineargradient(x1:0,y1:0,x2:1,y2:1,
                stop:0 #0b172b,
                stop:0.58 #081321,
                stop:1 #050d18);
            color:#f7fbff;
            border:2px solid rgba(85,240,255,0.58);
            border-radius:24px;
        }
        QLabel {
            color:#f7fbff;
            font-family:Arial;
        }
        QScrollArea {
            background:transparent;
            border:0;
        }
        QScrollArea > QWidget > QWidget {
            background:transparent;
        }
        QScrollBar:vertical {
            background:rgba(255,255,255,0.05);
            width:12px;
            margin:0;
            border-radius:6px;
        }
        QScrollBar::handle:vertical {
            background:rgba(70,223,255,0.72);
            min-height:42px;
            border-radius:6px;
        }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
            height:0;
        }
    """)

    available_width = max(640, int(anchor.width()) - 110)
    available_height = max(430, int(anchor.height()) - 90)
    dlg.resize(min(1120, available_width), min(680, available_height))

    root = QVBoxLayout(dlg)
    root.setContentsMargins(16, 14, 16, 14)
    root.setSpacing(10)

    modal_header = QHBoxLayout()
    modal_header.setSpacing(10)
    heading = QLabel(section_title(title))
    heading.setFont(font(20, QFont.Black))
    heading.setStyleSheet("color:#ffffff; background:transparent; border:0;")
    close_button = RoundButton("Back", active=True, min_h=42)
    close_button.setMinimumWidth(104)
    close_button.clicked.connect(close)
    modal_header.addWidget(heading, 1)
    modal_header.addWidget(setting_info_button(anchor, title, large=True))
    modal_header.addWidget(close_button)
    root.addLayout(modal_header)
    description = QLabel(section_description(title))
    description.setWordWrap(True)
    description.setFont(font(11, QFont.Bold))
    description.setStyleSheet("color:#afc5d4; background:transparent; border:0;")
    root.addWidget(description)

    divider = QFrame()
    divider.setFixedHeight(1)
    divider.setStyleSheet("background:rgba(85,240,255,0.28); border:0;")
    root.addWidget(divider)
    if top_bar is not None:
        root.addWidget(top_bar)
        top_bar.show()

    content_scroll = QScrollArea()
    content_scroll.setWidgetResizable(True)
    content_scroll.setFrameShape(QFrame.NoFrame)
    content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    if title == "Camera":
        # The viewport is a separate Qt widget. Make its background explicit
        # so its default light palette cannot bleed around the rounded panel.
        content_scroll.viewport().setStyleSheet("background:#0d1727; border:0;")
    content_scroll.setWidget(panel)
    panel.show()
    root.addWidget(content_scroll, 1)

    footer = QLabel("Use Save " + title + " Settings above to apply changes." if title in {"Photo Frame", "Camera"} else "Return to Comfort Setup and tap Save Settings to apply pending changes.")
    footer.setWordWrap(True)
    footer.setFont(font(8, QFont.Bold))
    footer.setStyleSheet("color:#8fa5c2; background:transparent; border:0; padding:2px 4px 0 4px;")
    root.addWidget(footer)

    return content_scroll, close_button
