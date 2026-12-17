from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont


class T:
    BG = QColor("#101b20")
    BG2 = QColor("#19262b")
    PANEL = QColor(38, 55, 59, 176)
    PANEL_STRONG = QColor(52, 66, 68, 198)
    PANEL_DARK = QColor(15, 27, 31, 218)
    BORDER = QColor(199, 225, 223, 78)
    BORDER_DASH = QColor(178, 205, 208, 120)
    TEXT = QColor("#f6f8ff")
    TEXT_DIM = QColor("#c5d4d6")
    TEXT_MUTED = QColor("#9aafb5")
    GLASS_ACCENT = QColor("#9ef3db")
    CYAN = QColor("#46dfff")
    CYAN2 = QColor("#4facff")
    PURPLE = QColor("#b983ff")
    GREEN = QColor("#54ffc4")
    GREEN_DARK = QColor("#0e4b3a")
    YELLOW = QColor("#ffdd75")
    ORANGE = QColor("#ff9e59")
    RED = QColor("#ff667b")
    BLUE = QColor("#3c75ff")
    WHITE = QColor("#ffffff")

    RADIUS = 26


def font(size: int, weight: int = QFont.Bold, letter_spacing: float = 0.0) -> QFont:
    f = QFont("Arial")
    f.setStyleStrategy(QFont.PreferAntialias)
    f.setPointSize(size)
    f.setWeight(weight)
    if letter_spacing:
        f.setLetterSpacing(QFont.PercentageSpacing, 100.0 + letter_spacing)
    return f


def css_color(c: QColor) -> str:
    return f"rgba({c.red()},{c.green()},{c.blue()},{c.alpha()})"


def button_style(active: bool = False, danger: bool = False, green: bool = False, purple: bool = False) -> str:
    # The tinted glass stays dark enough for text to remain readable on both
    # warm and cool backdrops. Keep the distinct action/state color families.
    if danger:
        bg = "qlineargradient(x1:0,y1:0,x2:0.9,y2:1, stop:0 #ffbe7f, stop:1 #ec7769)"
        color, border = "#241411", "rgba(255,226,192,0.72)"
    elif green:
        bg = "qlineargradient(x1:0,y1:0,x2:0.9,y2:1, stop:0 #b1f8da, stop:1 #57c5a0)"
        color, border = "#0b2924", "rgba(213,255,236,0.78)"
    elif purple:
        bg = "qlineargradient(x1:0,y1:0,x2:0.9,y2:1, stop:0 #c8adc9, stop:1 #8d73af)"
        color, border = "#21162b", "rgba(241,220,255,0.72)"
    elif active:
        bg = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #b5f4e1, stop:0.48 #91dac8, stop:1 #6cbaae)"
        color, border = "#102e2e", "rgba(221,255,240,0.84)"
    else:
        bg = "qlineargradient(x1:0,y1:0,x2:0.85,y2:1, stop:0 rgba(153,182,190,0.25), stop:0.48 rgba(69,92,99,0.40), stop:1 rgba(16,31,37,0.72))"
        color, border = "#e4eff0", "rgba(191,221,221,0.31)"
    return f"""
    QPushButton {{
        background: {bg};
        color: {color};
        border: 1px solid {border};
        border-radius: 20px;
        padding: 9px 16px;
        font-family: Arial;
        font-weight: 900;
    }}
    QPushButton:pressed {{ padding-top: 11px; padding-bottom: 7px; border: 2px solid rgba(231,255,247,0.70); }}
    QPushButton:disabled {{ color: rgba(210,224,228,0.45); background: rgba(36,50,56,0.55); border-color:rgba(183,208,213,0.14); }}
    """


def slider_style(orientation: str, track: int, handle: int, margin: int, accent: str = "#9ef3db") -> str:
    vertical = orientation == "vertical"
    thickness = "width" if vertical else "height"
    fill, empty = ("add-page", "sub-page") if vertical else ("sub-page", "add-page")
    margins = f"0 -{margin}px" if vertical else f"-{margin}px 0"
    return f"""
QSlider::groove:{orientation} {{ {thickness}:{track}px; border-radius:{track // 2}px; background:rgba(174,199,204,0.23); }}
QSlider::{fill}:{orientation} {{ {thickness}:{track}px; border-radius:{track // 2}px; background:{accent}; }}
QSlider::{empty}:{orientation} {{ {thickness}:{track}px; border-radius:{track // 2}px; background:rgba(174,199,204,0.23); }}
QSlider::handle:{orientation} {{ width:{handle}px; height:{handle}px; margin:{margins}; border-radius:{handle // 2}px; background:qlineargradient(x1:0,y1:0,x2:0.5,y2:1,stop:0 #ffffff,stop:0.42 #e6f7f2,stop:1 #90afa9); border:2px solid rgba(239,255,251,0.87); }}
QSlider::handle:{orientation}:pressed {{ background:#baf9e5; }}
"""


SLIDER_H = slider_style("horizontal", 9, 28, 10)
SLIDER_V = slider_style("vertical", 16, 38, 12)
