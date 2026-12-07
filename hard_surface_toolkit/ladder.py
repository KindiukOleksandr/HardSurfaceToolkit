"""Mouse input on fields. Houdini-style value ladder for spin boxes: hold the middle mouse button on a number
field, move up or down to pick the step, drag left or right to change the value. Wheel guard: the wheel over an
unfocused number field or list scrolls the page instead of changing the value."""

from PySide6 import QtCore as Q, QtGui as G, QtWidgets as W

from .theme import LADDER_PAD, LADDER_PX, LADDER_ROW, LADDER_STEPS, LADDER_VALUE_PAD

_MIDDLE = Q.Qt.MouseButton.MiddleButton
_MOUSE = (Q.QEvent.Type.MouseButtonPress, Q.QEvent.Type.MouseMove, Q.QEvent.Type.MouseButtonRelease, Q.QEvent.Type.Wheel)


def steps(box):
    """Steps offered for a spin box: LADDER_STEPS down to its last decimal, largest first, without steps wider
    than the field's whole range (a 100 step on a 0-10 field only hits the limits)."""
    decimals = box.decimals() if isinstance(box, W.QDoubleSpinBox) else 0
    offered = [step for step in LADDER_STEPS if step >= 10 ** -decimals - 1e-12]
    fitting = [step for step in offered if step <= box.maximum() - box.minimum()]
    return fitting or offered[-1:]


class ValueLadder(Q.QObject):
    """One shared ladder popup; attach() adds a spin box to it."""

    def __init__(self, parent):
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

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind not in _MOUSE:
            return False
        if kind == Q.QEvent.Type.Wheel:
            return self.box is None and bool(watched.property("hstLadder")) and self._guard(watched, event)
        if kind == Q.QEvent.Type.MouseButtonPress and event.button() == _MIDDLE and watched.property("hstLadder"):
            box = watched if isinstance(watched, W.QAbstractSpinBox) else watched.parentWidget()
            if box.isEnabled() and not box.isReadOnly():
                self._start(box, event.globalPosition().toPoint())
                return True
        if self.box is None:
            return False
        if kind == Q.QEvent.Type.MouseMove:
            self._drag(event.globalPosition().toPoint())
            return True
        if kind == Q.QEvent.Type.MouseButtonRelease and event.button() == _MIDDLE:
            self.box = None
            self.popup.hide()
            return True
        return False

    def _start(self, box, point):
        self.box, self.steps = box, steps(box)
        single = box.singleStep()
        self.index = min(range(len(self.steps)), key=lambda i: abs(self.steps[i] - single))
        self.top, self.base_x, self.base_value = point.y(), point.x(), box.value()
        self.first_index = self.index
        for label in self.labels:
            label.deleteLater()
        self.labels = []
        for step in self.steps:
            label = W.QLabel(f"{step:g}")
            label.setObjectName("hstLadderStep")
            label.setAlignment(Q.Qt.AlignmentFlag.AlignLeft | Q.Qt.AlignmentFlag.AlignVCenter)  # steps stay put as the value grows
            label.setFixedHeight(LADDER_ROW)
            self.rows.addWidget(label)
            self.labels.append(label)
        self.popup.setFixedWidth(self._width(box))
        self.popup.adjustSize()
        # Centered on the pressed point, the starting step on the field's own row; the popup then stays still so the
        # rows stay under the cursor while it picks a step (a sliding popup ran away from the cursor).
        self.center_x, self.field_y = point.x(), box.mapToGlobal(box.rect().center()).y()
        self._place()
        self._paint()
        self.popup.show()

    def _place(self):
        self.popup.move(self.center_x - self.popup.width() // 2, self.field_y - LADDER_ROW * self.index - LADDER_ROW // 2)

    def _drag(self, point):
        index = max(0, min(len(self.steps) - 1, self.first_index + round((point.y() - self.top) / LADDER_ROW)))
        if index != self.index:
            # A new step rebases the drag so the value does not jump.
            self.index, self.base_x, self.base_value = index, point.x(), self.box.value()
        self.box.setValue(self.base_value + int((point.x() - self.base_x) / LADDER_PX) * self.steps[self.index])
        self._paint()

    def _paint(self):
        for i, label in enumerate(self.labels):
            current = i == self.index
            label.setText(f"{self.steps[i]:g}" + (f"   {self.box.text()}" if current else ""))
            if label.property("current") != current:
                label.setProperty("current", current)
                label.style().unpolish(label)
                label.style().polish(label)

    def _width(self, box):
        """Fixed popup width: widest step label with the widest value the field can show (its limits), in the bold
        current-row font, plus the row insets, LADDER_VALUE_PAD of room right of the value and the 1 px frame."""
        font = G.QFont(self.labels[0].font())
        font.setWeight(G.QFont.Weight.DemiBold)
        metrics = G.QFontMetrics(font)
        values = [f"{box.prefix()}{box.textFromValue(v)}{box.suffix()}" for v in (box.minimum(), box.maximum())]
        widest = max(metrics.horizontalAdvance(f"{step:g}   {value}") for step in self.steps for value in values)
        return widest + 2 * LADDER_PAD + LADDER_VALUE_PAD + 2
