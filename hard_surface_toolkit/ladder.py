"""Mouse input on fields. Houdini-style value ladder for spin boxes: hold the middle mouse button on a number
field, move up or down over the ladder to pick the step, drag left or right to change the value; away from the
ladder the step stays put (back over it to change it), like Houdini. Ctrl + middle click restores a field's default.
Wheel guard: the wheel over an unfocused number field or list scrolls the page instead of changing the value."""

import html

from PySide6 import QtCore as Q, QtGui as G, QtWidgets as W

from .theme import LADDER_PAD, LADDER_PX, LADDER_ROW, LADDER_STEPS, LADDER_VALUE_ROOM, SECONDARY_PX

_MIDDLE = Q.Qt.MouseButton.MiddleButton
_WATCHED = (Q.QEvent.Type.MouseButtonPress, Q.QEvent.Type.MouseMove, Q.QEvent.Type.MouseButtonRelease,
            Q.QEvent.Type.Wheel, Q.QEvent.Type.KeyPress, Q.QEvent.Type.WindowDeactivate,
            Q.QEvent.Type.ApplicationDeactivate)


def steps(box):
    """Steps offered for a spin box: LADDER_STEPS down to its last decimal, largest first, without steps wider
    than the field's whole range (a 100 step on a 0-10 field only hits the limits)."""
    decimals = box.decimals() if isinstance(box, W.QDoubleSpinBox) else 0
    offered = [step for step in LADDER_STEPS if step >= 10 ** -decimals - 1e-12]
    fitting = [step for step in offered if step <= box.maximum() - box.minimum()]
    return fitting or offered[-1:]


class ValueLadder(Q.QObject):
    """One shared ladder popup; attach() adds a spin box to it. reset(widget): restores a widget that carries the
    hstDefault property (Ctrl + middle click). Emits drag_started(box) and drag_finished(box) so live edits can
    throttle smoothly inside a single Undo chunk."""
    drag_started = Q.Signal(object)
    drag_finished = Q.Signal(object)

    def __init__(self, parent, reset=None):
        super().__init__(parent)
        # Input-transparent at OS level: the popup sits under the cursor and must not take the drag.
        self.popup = W.QFrame(None, Q.Qt.WindowType.ToolTip | Q.Qt.WindowType.FramelessWindowHint
                              | Q.Qt.WindowType.WindowTransparentForInput)
        self.popup.setObjectName("hstLadder")
        self.popup.setAttribute(Q.Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.popup.setAttribute(Q.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.popup.setStyleSheet(parent.styleSheet())
        self.rows = W.QVBoxLayout(self.popup)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(0)
        self.labels = []
        self.box = None
        self._last_paint = None
        self.reset = reset
        parent.destroyed.connect(self.popup.deleteLater)
        # Maya filters middle presses at application level (its drag and drop), before any widget filter;
        # a later application filter runs first. Qt drops it when this object is deleted with its parent.
        W.QApplication.instance().installEventFilter(self)

    def attach(self, field):
        """Spin boxes get the ladder and the wheel guard, combo boxes the wheel guard."""
        field.setFocusPolicy(Q.Qt.FocusPolicy.StrongFocus)  # the wheel alone never focuses a field
        for widget in (field, field.lineEdit()) if isinstance(field, W.QAbstractSpinBox) else (field,):
            widget.setProperty("hstLadder", True)

    def _guard(self, watched, event):
        """Unfocused field: hand the wheel to the page scroll bar. Returns True when handled."""
        field = watched if isinstance(watched, (W.QAbstractSpinBox, W.QComboBox)) else watched.parentWidget()
        if field.hasFocus() or (field.lineEdit() is not None and field.lineEdit().hasFocus()):
            return False
        scroll = field.parentWidget()
        while scroll is not None and not isinstance(scroll, W.QAbstractScrollArea):
            scroll = scroll.parentWidget()
        if scroll is not None:
            W.QApplication.sendEvent(scroll.verticalScrollBar(), event)
        return True

    def _finish(self, cancel=False):
        box = self.box
        if box is None:
            return
        if cancel:
            box.setValue(self.start_value)
        self.box = None
        self._last_paint = None
        self.popup.hide()
        self.drag_finished.emit(box)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind not in _WATCHED:
            return False
        if kind in (Q.QEvent.Type.WindowDeactivate, Q.QEvent.Type.ApplicationDeactivate):
            if self.box is not None:
                self._finish()
            return False
        if kind == Q.QEvent.Type.KeyPress:
            if self.box is not None and event.key() == Q.Qt.Key.Key_Escape:
                self._finish(cancel=True)
                return True
            return False
        if kind == Q.QEvent.Type.Wheel:
            return self.box is None and bool(watched.property("hstLadder")) and self._guard(watched, event)
        if (kind == Q.QEvent.Type.MouseButtonPress and event.button() == _MIDDLE and self.reset
                and event.modifiers() & Q.Qt.KeyboardModifier.ControlModifier and isinstance(watched, W.QWidget)):
            widget = watched
            for _ in range(3):  # the field itself, its line edit or a check box label part
                if widget is None or widget.property("hstDefault") is not None:
                    break
                widget = widget.parentWidget()
            if widget is not None and widget.property("hstDefault") is not None:
                if widget.isEnabled():
                    self.reset(widget)
                return True
        if kind == Q.QEvent.Type.MouseButtonPress and event.button() == _MIDDLE and watched.property("hstLadder"):
            box = watched if isinstance(watched, W.QAbstractSpinBox) else watched.parentWidget()
            if box.isEnabled() and not box.isReadOnly():
                self._start(box, event.globalPosition().toPoint())
                return True
        if self.box is None:
            return False
        if kind == Q.QEvent.Type.MouseMove:
            if not (event.buttons() & _MIDDLE):
                self._finish()
                return False
            self._drag(event.globalPosition().toPoint())
            return True
        if kind == Q.QEvent.Type.MouseButtonRelease and event.button() == _MIDDLE:
            self._finish()
            return True
        return False

    def _start(self, box, point):
        self.box, self.steps = box, steps(box)
        single = box.singleStep()
        self.index = min(range(len(self.steps)), key=lambda i: abs(self.steps[i] - single))
        self.base_x = point.x()
        self.base_value = self.start_value = box.value()
        self._last_paint = None
        for label in self.labels:
            self.rows.removeWidget(label)
            label.setParent(None)
            label.deleteLater()
        self.labels = []
        for step in self.steps:
            label = W.QLabel(f"{step:g}")
            label.setObjectName("hstLadderStep")
            label.setAlignment(Q.Qt.AlignmentFlag.AlignCenter)
            label.setFixedHeight(LADDER_ROW)
            self.rows.addWidget(label)
            self.labels.append(label)
        self.popup.setFixedWidth(self._width(box))
        self.popup.setFixedHeight(LADDER_ROW * len(self.steps) + 2)
        # Centered on the pressed point, the starting step on the field's own row; the popup then stays still so the
        # rows stay under the cursor while it picks a step (a sliding popup ran away from the cursor).
        self.center_x, self.field_y = point.x(), box.mapToGlobal(box.rect().center()).y()
        self._place()
        self._paint()
        self.popup.show()
        self.drag_started.emit(box)

    def _place(self):
        x = self.center_x - self.popup.width() // 2
        y = self.field_y - LADDER_ROW * self.index - LADDER_ROW // 2
        screen = G.QGuiApplication.screenAt(Q.QPoint(self.center_x, self.field_y))
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left(), min(x, avail.right() - self.popup.width() + 1))
            y = max(avail.top(), min(y, avail.bottom() - self.popup.height() + 1))
        self.popup.move(x, y)
        self.cells_top = self.popup.y() + self.popup.contentsRect().top()

    def _drag(self, point):
        index = self.index
        if abs(point.x() - self.center_x) <= self.popup.width() // 2:  # over the ladder: the cell under the cursor
            index = max(0, min(len(self.steps) - 1, (point.y() - self.cells_top) // LADDER_ROW))
        if index != self.index:
            # A new step rebases the drag so the value does not jump.
            self.index, self.base_x, self.base_value = index, point.x(), self.box.value()
        delta = int((point.x() - self.base_x) / LADDER_PX)
        target = self.base_value + delta * self.steps[self.index]
        if target != self.box.value():
            self.box.setValue(target)
        self._paint()

    def _paint(self):
        state = (self.index, self.box.text())
        if state == self._last_paint:
            return
        self._last_paint = state
        for i, label in enumerate(self.labels):
            current = i == self.index
            label.setText(f"{self.steps[i]:g}" + (  # value under its step, smaller
                f"<br><span style='font-size:{SECONDARY_PX}px'>{html.escape(state[1])}</span>" if current else ""))
            if label.property("current") != current:
                label.setProperty("current", current)
                label.style().unpolish(label)
                label.style().polish(label)

    def _width(self, box):
        """Fixed popup width: the widest bold step, or the starting value plus LADDER_VALUE_ROOM spare digits in the
        value size, plus the cell insets and the 1 px frame. Field limits (often +-1e6) made it far too wide; a value
        that outgrows the room is clipped in the ladder while the field still shows it."""
        font = G.QFont(self.labels[0].font())
        font.setWeight(G.QFont.Weight.DemiBold)
        metrics = G.QFontMetrics(font)
        small = G.QFont(font)
        small.setPixelSize(SECONDARY_PX)
        widest = max(G.QFontMetrics(small).horizontalAdvance(f"{box.text()}{LADDER_VALUE_ROOM}"),
                     *(metrics.horizontalAdvance(f"{step:g}") for step in self.steps))
        return widest + 2 * LADDER_PAD + 2
