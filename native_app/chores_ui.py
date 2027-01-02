"""Compact daily Family Center board with inline parent approval actions."""
from __future__ import annotations

from datetime import date
from copy import deepcopy
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea,
                             QScroller, QSizePolicy, QVBoxLayout, QWidget)


STATES = {
    "completed": ("Done", "#86efac", "#183c2c"),
    "pending": ("Not done", "#fca5a5", "#482a32"),
    "awaiting_approval": ("Waiting for approval", "#93c5fd", "#233f68"),
    "waived": ("N/A", "#cbd5e1", "#303e50"),
}


def time_block(value):
    """Normalize the server's local time, leaving unscheduled chores last."""
    try:
        hours, minutes = (int(part) for part in str(value).strip().split(":")[:2])
        if 0 <= hours < 24 and 0 <= minutes < 60:
            return hours * 60 + minutes, f"{hours % 12 or 12}:{minutes:02d} {'AM' if hours < 12 else 'PM'}"
    except (ValueError, TypeError):
        pass
    return 1440, "Anytime"


def group_assignments(assignments):
    groups = {}
    for item in assignments:
        if not isinstance(item, dict):
            continue
        block = time_block(item.get("start_time"))
        groups.setdefault(block, []).append(item)
    # Kids supplies the correct current-day-first and planner order within a group.
    return sorted(groups.items(), key=lambda group: group[0][0])


def label(text, size=16, color="#f0f5ff", bold=False):
    w = QLabel(str(text))
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(True)
    w.setStyleSheet(f"QLabel {{background:transparent;color:{color};font-size:{size}px;"
                    f"font-weight:{700 if bold else 400};}}")
    return w


class CompactLabel(QLabel):
    """Keep a pending row the same height even beside its action buttons."""
    def __init__(self, text, size, color):
        super().__init__()
        self.full_text = str(text)
        self.setTextFormat(Qt.PlainText)
        self.setStyleSheet(f"QLabel {{background:transparent;color:{color};font-size:{size}px;font-weight:700;}}")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setToolTip(self.full_text)
        self.setAccessibleName(self.full_text)
        self.setText(self.full_text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self.full_text, Qt.ElideRight, max(0, self.width())))


def approval_button(text, accessible, color, callback):
    b = QPushButton(text)
    b.setObjectName("choreDecision")
    b.setFixedSize(66, 36)
    b.setAccessibleName(accessible)
    b.setToolTip(accessible)
    b.setStyleSheet(f"QPushButton {{background:{color};color:white;border:0;border-radius:7px;"
                    "font-size:13px;font-weight:700;padding:2px;}"
                    "QPushButton:pressed {background:#5683b5;}"
                    "QPushButton:disabled {background:#32465a;color:#8498ad;}")
    b.clicked.connect(callback)
    return b


def friendly_day(value):
    try:
        parsed = date.fromisoformat(str(value))
        return f"{parsed.strftime('%a, %b')} {parsed.day}"
    except (ValueError, TypeError):
        return ""


class ChoresBoard(QWidget):
    def __init__(self, close, decide=None):
        super().__init__()
        self._decide = decide
        self._online = False
        self._action_busy = False
        self.setObjectName("choresBoard")
        self.setStyleSheet("QWidget#choresBoard {background:#121d2d;}")
        self._snapshot = None
        self._has_data = False
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 4, 8, 4)
        root.setSpacing(8)
        header = QHBoxLayout()
        header.addWidget(label("Chores", 28, bold=True), 1)
        self.date_label = label("", 18, "#9eb8d4", True)
        self.date_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.date_label)
        close_button = QPushButton("✕")
        close_button.setAccessibleName("Close Chores")
        close_button.setFixedSize(70, 52)
        close_button.setStyleSheet("QPushButton {background:#cf3440;color:white;border:0;"
                                   "border-radius:12px;font-size:28px;font-weight:700;}"
                                   "QPushButton:pressed {background:#92212a;}")
        close_button.clicked.connect(close)
        header.addWidget(close_button, 0, Qt.AlignTop | Qt.AlignRight)
        root.addLayout(header)
        self.message = label("Loading today's chores…", 15, "#a9bfd8")
        root.addWidget(self.message)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet(
            "QScrollArea {border:0;background:#121d2d;}"
            "QScrollBar:vertical {background:#1d2c40;width:14px;}"
            "QScrollBar:horizontal {background:#1d2c40;height:14px;}"
            "QScrollBar::handle {background:#58728e;min-height:42px;min-width:42px;border-radius:6px;}"
            "QScrollBar::add-line,QScrollBar::sub-line {width:0;height:0;}"
        )
        QScroller.grabGesture(self.scroll.viewport(), QScroller.LeftMouseButtonGesture)
        self.content = QWidget()
        self.content.setObjectName("choreColumns")
        self.content.setStyleSheet("QWidget#choreColumns {background:#121d2d;}")
        self.columns = QHBoxLayout(self.content)
        self.columns.setContentsMargins(0, 0, 0, 0)
        self.columns.setSpacing(12)
        self.columns.setAlignment(Qt.AlignTop)
        self.scroll.setWidget(self.content)
        root.addWidget(self.scroll, 1)

    def failed(self, message):
        self._online = False
        self._sync_actions()
        # Preserve the last successful board only with an explicit offline label.
        self.message.setText(("Offline · Showing last available chores. " if self._has_data else "")
                             + str(message or "Could not load chores.")[:180])
        self.message.show()

    def apply(self, payload):
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            self.failed((payload or {}).get("error") if isinstance(payload, dict) else "")
            return
        kids = payload.get("kids")
        if not isinstance(kids, list):
            self.failed("Invalid Family Center response.")
            return
        configured = payload.get("configured") is True
        enabled = payload.get("enabled") is True
        snapshot = (configured, enabled, payload.get("date"), kids)
        self.date_label.setText(friendly_day(payload.get("date")))
        self._has_data = bool(configured and enabled)
        self._online = self._has_data
        if not configured:
            self.message.setText("Configure the Family Center URL and API key in Settings.")
        elif not enabled:
            self.message.setText("Chores are turned off in Family Center.")
        elif not kids:
            self.message.setText("No active children in Family Center.")
        else:
            self.message.setText("")
        self.message.setVisible(bool(self.message.text()))
        if snapshot == self._snapshot:
            self._sync_actions()
            return  # Keep scroll position and avoid routine widget churn.
        self._snapshot = deepcopy(snapshot)
        x, y = self.scroll.horizontalScrollBar().value(), self.scroll.verticalScrollBar().value()
        while self.columns.count():
            item = self.columns.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        if configured and enabled:
            for kid in kids:
                if isinstance(kid, dict):
                    self.columns.addWidget(self.child_column(kid), 1)
        self.columns.activate()
        self._sync_actions()
        self.scroll.horizontalScrollBar().setValue(x)
        self.scroll.verticalScrollBar().setValue(y)

    def set_action_busy(self, busy):
        self._action_busy = bool(busy)
        self._sync_actions()

    def _sync_actions(self):
        for b in self.findChildren(QPushButton, "choreDecision"):
            b.setEnabled(self._online and not self._action_busy)

    def apply_decision(self, kid_id, assignment_id, state):
        # The server has acknowledged this exact decision. Update only the
        # matching row; the controller will still refresh the authoritative board.
        if not self._snapshot or state not in ("completed", "waived", "pending"):
            return
        configured, enabled, day, kids = deepcopy(self._snapshot)
        for kid in kids:
            if kid.get("id") != kid_id:
                continue
            for item in kid["assignments"]:
                if item.get("id") == assignment_id:
                    item["state"] = state
                    item["pending_kind"] = ""
                    item["overdue"] = bool(item.get("carried_over") and state == "pending")
                    self.apply({"ok": True, "configured": configured, "enabled": enabled, "date": day, "kids": kids})
                    return

    def child_column(self, kid):
        card = QFrame()
        card.setObjectName("childChoreColumn")
        card.setMinimumWidth(240)
        card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        card.setStyleSheet("QFrame#childChoreColumn {background:#1a2a40;border:1px solid #344b67;border-radius:14px;}")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(7)
        # Prefer the assigned friendly nickname, otherwise the server display name.
        name = str(kid.get("nickname") or "").strip() or str(kid.get("display_name") or "Kid")
        heading = label(name, 24, bold=True)
        heading.setAlignment(Qt.AlignCenter)
        layout.addWidget(heading)
        assignments = kid.get("assignments")
        groups = group_assignments(assignments if isinstance(assignments, list) else [])
        if not groups:
            empty = label("No chores today", 16, "#a9bfd8")
            empty.setAlignment(Qt.AlignCenter)
            layout.addWidget(empty)
        for (_, time_text), items in groups:
            layout.addWidget(label(time_text, 17, "#a4c6ec", True))
            for item in items:
                layout.addWidget(self.chore_row(item, kid.get("id")))
        layout.addStretch(1)
        return card

    def chore_row(self, item, kid_id=None):
        status, fg, bg = STATES.get(item.get("state"), STATES["pending"])
        if item.get("state") == "awaiting_approval" and item.get("pending_kind") == "skip":
            status = "N/A awaiting approval"
        if item.get("carried_over"):
            due = friendly_day(item.get("scheduled_date"))
            status += (" · Overdue" if item.get("overdue") else " · Carried over") + (f" from {due}" if due else "")
        row = QFrame()
        row.setObjectName("choreStatus")
        row.setStyleSheet(f"QFrame#choreStatus {{background:{bg};border-radius:9px;border-left:4px solid {fg};}}")
        name = item.get("name") or "Chore"
        actionable = (self._decide is not None and item.get("state") == "awaiting_approval"
                      and item.get("pending_kind") in ("done", "skip")
                      and type(kid_id) is int and type(item.get("id")) is int)
        if actionable:
            line = QHBoxLayout(row)
            line.setContentsMargins(10, 6, 8, 7)
            line.setSpacing(5)
            text = QVBoxLayout()
            text.setSpacing(1)
            text.addWidget(CompactLabel(name, 17, "#ffffff"))
            text.addWidget(CompactLabel(status, 14, fg))
            line.addLayout(text, 1)
            skip = item.get("pending_kind") == "skip"
            line.addWidget(approval_button("✓ N/A" if skip else "✓ Done",
                                          "Confirm N/A" if skip else "Confirm Done", "#20754e",
                                          lambda: self._decide(kid_id, dict(item), "approve")))
            line.addWidget(approval_button("↶ Back", "Send Back", "#9a414a",
                                          lambda: self._decide(kid_id, dict(item), "reject")))
        else:
            layout = QVBoxLayout(row)
            layout.setContentsMargins(10, 6, 8, 7)
            layout.setSpacing(1)
            layout.addWidget(label(name, 17, "#ffffff", True))
            layout.addWidget(label(status, 14, fg, True))
        return row
