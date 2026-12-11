"""Dock content and toolkit actions."""

from datetime import datetime
import html
import json
import os
from pathlib import Path
import time
import traceback

from maya import cmds
from PySide6 import QtCore as Q, QtGui as G, QtWidgets as W

from . import assets, bridge, geometry, normals, units
from maya.api import OpenMaya as om
from maya.api import OpenMayaUI as omui
from shiboken6 import isValid, wrapInstance

from .table import AssetsPage, release_callbacks
from .tools import ToolsPage
from .theme import AXIS_COLORS, COLORS, PAGE_PAD, SCROLLBAR, ISSUE_ROWS, ROW_HEIGHT, DOCK_HEIGHT, DOCK_WIDTH, CARD_COLUMN_MIN, CARD_COLUMNS_MAX, CARD_MAX_WIDTH, CARD_PAD, CONTROL, GAP, ICON, SMALL_GAP, TAB_INSET, TARGET, justify_icon, ICONS, PAGE_MAX_WIDTH, MIN_WIDTH, RESET, VECTOR_FIELD, stylesheet
from .ladder import ValueLadder
from .theme import STRIP_HALO, STRIP_STROKE


UNITS = ("in", "cm", "mm")
AXES = ("x", "y", "z")
XYZ = tuple(axis.upper() for axis in AXES)
DESTRUCTIVE = {"Delete History", "Freeze Transforms", "Reset Transforms"}
SPACES = ("World", "Local")
LIVE_DELAY_MS = 150      # live size and non-drag copy rebuilds run this long after the last edit
LIVE_DRAG_MS = 16        # smooth ~60 FPS throttle while dragging a Copy/Wrap field on the value ladder
SOURCE_PREVIEW_MS = 50   # poll the evaluated source while Edit Source is active
LIVE_WATCH_LIMIT = 64    # selected transforms watched for live size
HISTORY_FILE = "hardSurfaceToolkitHistory.jsonl"
HISTORY_KEEP = 200       # entries kept on disk
HISTORY_ROWS = 6         # entries visible without scrolling
SEVERITY_COLORS = {"Error": "error", "Warning": "warning", "Info": "muted"}


class Toolkit(W.QWidget):
    def __init__(self, parent=None, *, watch=True, settings=None):
        super().__init__(parent)
        self.setObjectName("hardSurfaceToolkitContent")
        self.setAttribute(Q.Qt.WidgetAttribute.WA_StyledBackground)  # QWidget subclasses skip QSS backgrounds otherwise
        self.setMinimumWidth(MIN_WIDTH)
        preferences = Path(cmds.internalVar(userPrefDir=True)) / "hardSurfaceToolkit.ini"
        self.settings = settings or Q.QSettings(str(preferences), Q.QSettings.Format.IniFormat)
        self.setStyleSheet(stylesheet())
        self.sections = []
        self.section_defaults = {}
        self.card_stacks = []
        self.matrix_callbacks = []
        self.bevel_nodes = []
        self.extrude_nodes = []
        self.live_timer = Q.QTimer(self, singleShot=True, interval=LIVE_DELAY_MS)
        self.live_timer.timeout.connect(self._refresh_size)
        self.destroyed.connect(lambda *_, c=self.matrix_callbacks: release_callbacks(c, {}))
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.tabs = W.QTabWidget()
        self.assets = AssetsPage(self.settings, self._asset_menu, self._quick_action, self._run)
        self.tabs.addTab(self.assets, "Assets")
        self.tabs.addTab(self._model(), "Model")
        self.tabs.addTab(self._arrange(), "Arrange")
        self.tabs.addTab(self._measure(), "Measure")
        self.tabs.addTab(self._bridge(), "Bridge")
        self.tools = ToolsPage(self.settings, self._run)
        self.tabs.addTab(self.tools, "Tools")
        self.ladder = ValueLadder(self, reset=_restore)
        for on_start, on_end in getattr(self, "ladder_hooks", ()):
            self.ladder.drag_started.connect(on_start)
            self.ladder.drag_finished.connect(on_end)
        for kind in (W.QAbstractSpinBox, W.QComboBox):
            for field in self.tabs.findChildren(kind):  # tabs join this widget only later, in the layout
                self.ladder.attach(field)
        index = self.settings.value("tab", 0, type=int)
        self.tabs.setCurrentIndex(max(0, min(index, self.tabs.count() - 1)))
        self.tabs.currentChanged.connect(lambda value: self.settings.setValue("tab", value))
        self.tabs.currentChanged.connect(lambda *_: self._live_selection())
        self.assets.context_changed.connect(lambda *_: self._live_selection())
        self.assets.context_changed.connect(lambda *_: self._sync_bevel_unit())
        self.assets.context_changed.connect(lambda *_: self._sync_fit_unit())
        self.assets.context_changed.connect(self.isolate_sync)
        self.assets.geometry_changed.connect(lambda: self._measuring() and self.live_timer.start())
        body = W.QHBoxLayout()  # docked tool strip (hidden unless Tools > Dock to side) beside the tabs
        body.setSpacing(0)
        main = W.QVBoxLayout()  # tabs over the status row; the strip runs the full height beside both
        main.setSpacing(0)
        main.addWidget(self.tabs, 1)
        body.addWidget(self.tools.strip)
        body.addLayout(main, 1)
        layout.addLayout(body, 1)
        fit = lambda *_: self.setMinimumWidth(MIN_WIDTH + (self.tools.strip.width() if self.tools.dock.isChecked() else 0))
        self.tools.dock.toggled.connect(fit)  # the strip takes its width from the panel, not from the tabs
        self.tools.size.valueChanged.connect(fit)
        fit()
        self.status = W.QLineEdit(readOnly=True, placeholderText="No actions yet")
        self.status.setObjectName("hstStatus")
        self.status.setAccessibleName("Last action")
        self.context = W.QLabel("No selection")
        self.context.setObjectName("hstContext")
        self.context.setAccessibleName("Selection and scene unit")
        self.context.setTextFormat(Q.Qt.TextFormat.PlainText)
        self.context.setAlignment(Q.Qt.AlignmentFlag.AlignLeft | Q.Qt.AlignmentFlag.AlignVCenter)
        self.context.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Preferred)
        self.assets.context_changed.connect(self.context.setText)
        self.assets.context_changed.connect(self.context.setToolTip)
        status = W.QVBoxLayout()
        status.setSpacing(0)
        status.addWidget(self.status)
        status.addWidget(self.context)
        main.addLayout(status)
        self._apply_sections()
        for stack in self.card_stacks:
            stack.align_labels()
        # Hand cursor on everything clickable; text fields keep the I-beam, spin boxes the arrow.
        for kind in (W.QAbstractButton, W.QComboBox, W.QTabBar):
            for clickable in self.findChildren(kind):
                clickable.setCursor(Q.Qt.CursorShape.PointingHandCursor)
        if watch:
            self.assets.start()

    def _say(self, result, failed=False):
        if self.status.property("failed") != failed:
            self.status.setProperty("failed", failed)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)
        text = str(result or "Done")
        self.status.setText(text.replace("\n", " · "))
        self.status.setToolTip(text)
        self.status.setCursorPosition(0)

    def _run(self, operation):
        try:
            result = operation()
            self._say(result)
        except (RuntimeError, ValueError, OSError) as error:
            self._say(str(error), failed=True)
        except Exception as error:
            traceback.print_exc()
            self._say(f"Action failed: {error}", failed=True)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.isolate_sync()  # Isolate may have changed in a viewport menu or by hotkey

    def _form(self):
        """Scrollable page of section cards; returns (page widget, card grid). Rows go to the latest card."""
        form = _Cards()
        form.setObjectName("hstForm")
        self.card_stacks.append(form)
        scroll = W.QScrollArea()
        scroll.setObjectName("hstFormPage")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(W.QFrame.Shape.NoFrame)
        # Gutter always reserved so cards keep their place across tabs; the handle hides while nothing scrolls.
        scroll.setVerticalScrollBarPolicy(Q.Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        bar = scroll.verticalScrollBar()
        bar.rangeChanged.connect(lambda _low, high: bar.setEnabled(high > 0))
        scroll.setWidget(form)
        return scroll, form

    def _section(self, form, title, collapsed=False):
        """Collapsible card; it owns the rows added until the next section. collapsed: first-run state."""
        self.section_defaults[title] = collapsed
        button = W.QToolButton(text=title, checkable=True, checked=True)
        button.setObjectName("hstSection")
        button.setToolButtonStyle(Q.Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setAccessibleName(f"{title} section")
        button.setSizePolicy(W.QSizePolicy.Policy.Expanding, W.QSizePolicy.Policy.Fixed)  # whole header row toggles
        self.sections.append((form.card(button), button))

    def _apply_sections(self):
        for body, button in self.sections:
            def show(expanded, body=body, button=button):
                button.setArrowType(Q.Qt.ArrowType.DownArrow if expanded else Q.Qt.ArrowType.RightArrow)
                body.setVisible(expanded)
                self.settings.setValue(f"collapsed/{button.text()}", not expanded)

            button.toggled.connect(show)
            button.setChecked(not self.settings.value(f"collapsed/{button.text()}", self.section_defaults[button.text()], type=bool))
            show(button.isChecked())

    def _button(self, label, operation, *, primary=False, tooltip=""):
        button = W.QPushButton(label)
        if primary:
            button.setObjectName("hstPrimary")
        button.setToolTip(tooltip)
        button.clicked.connect(lambda: self._run(operation))
        return button

    def _combo(self, values, setting=None, default=None):
        combo = W.QComboBox()
        combo.addItems(values)
        if setting:
            combo.setCurrentText(self.settings.value(setting, default or values[0]))
            _default(combo, default or values[0])
            combo.currentTextChanged.connect(lambda value: self.settings.setValue(setting, value))
        return combo

    def _segmented(self, values, setting, default=None, tooltip=""):
        """One-click choice for 2 to 4 short options; the stored value is used when still offered."""
        stored = self.settings.value(setting, default or values[0])
        segmented = _Segmented(values, stored if stored in values else default or values[0], tooltip=tooltip)
        segmented.currentTextChanged.connect(lambda value: self.settings.setValue(setting, value))
        return segmented

    def _justify_row(self, form, setting, tooltip, skip=None):
        """Houdini Match Size style in one row: min / center / max glyphs for X, Y and Z. With skip, a click on the
        selected glyph clears it (that axis is left alone). Returns the three controls."""
        values = ("Min", "Center", "Max")
        rows = []
        for axis in XYZ:
            stored = self.settings.value(f"{setting}{axis}", "Center")
            row = _Segmented(values, stored, icons=True, skip=skip, tooltip=f"{axis} {{value}}. " + tooltip, axis=axis)
            row.currentTextChanged.connect(lambda value, key=f"{setting}{axis}": self.settings.setValue(key, value))
            rows.append(row)
        container = W.QWidget()
        box = W.QHBoxLayout(container)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(SMALL_GAP)  # three groups of three 24 px targets fit the 360 px dock
        for row in rows:
            box.addWidget(row)
        form.addRow("Justify", container)
        return rows

    def _number(self, setting, default, minimum, maximum, decimals=2):
        number = W.QDoubleSpinBox()
        number.setDecimals(decimals)
        number.setRange(minimum, maximum)
        number.setValue(self.settings.value(setting, default, type=float))
        number.valueChanged.connect(lambda value: self.settings.setValue(setting, value))
        return _default(number, default)

    def _row(self, *widgets):
        container = W.QWidget()
        box = W.QHBoxLayout(container)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(GAP)
        for widget in widgets:
            box.addWidget(widget, int(isinstance(widget, W.QLineEdit)))
        return container

    def _paths(self):
        paths = assets.selection()
        if not paths:
            raise ValueError("Select at least one mesh.")
        return paths

    def _confirm(self, name, message):
        return W.QMessageBox.question(self, name, message, defaultButton=W.QMessageBox.StandardButton.No
                                     ) == W.QMessageBox.StandardButton.Yes

    def _report(self, title, message):
        dialog = W.QDialog(self)
        dialog.setWindowTitle(title)
        layout = W.QVBoxLayout(dialog)
        output = W.QPlainTextEdit(message, readOnly=True)
        layout.addWidget(output)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(DOCK_WIDTH, DOCK_HEIGHT)
        dialog.exec()
        dialog.deleteLater()
        return title

    def _asset_action(self, name):
        paths = self._paths()
        if name in DESTRUCTIVE and not self._confirm(
                name, f"{name} on {len(assets.transforms(paths))} selected transforms?"):
            return "Canceled"
        angle = self.settings.value("edgeAngle", assets.EDGE_ANGLE_DEFAULT, type=float)
        if name in ("By Angle", "Smart Hard/Soft"):
            angle, accepted = W.QInputDialog.getDouble(self, name, "Angle (degrees)",
                                                        angle, *assets.ANGLE_RANGE, 2)
            if not accepted:
                return "Canceled"
            self.settings.setValue("edgeAngle", angle)
        if name == "Smart Hard/Soft":
            return f"Hardened {geometry.smart_hard_soft(paths, angle)} edges, softened the rest. Undo to revert."
        if name == "Freeze Transforms":
            return f"Froze {geometry.freeze_transforms(paths)} transforms. Undo to revert."
        return assets.batch(paths, name, angle)

    def _smart(self):
        paths = self._paths()
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Smart Unlock")
        dialog.resize(DOCK_WIDTH, DOCK_HEIGHT)
        layout = W.QVBoxLayout(dialog)
        tolerance = self._number("normalTolerance", normals.TOLERANCE_DEFAULT, *assets.ANGLE_RANGE, 3)
        tolerance.setSuffix("°")
        tolerance.setAccessibleName("Normal tolerance")
        analyze = W.QPushButton("Analyze")
        controls = W.QHBoxLayout()
        controls.addWidget(W.QLabel("Normal tolerance"))
        controls.addWidget(tolerance)
        controls.addWidget(analyze)
        controls.addStretch()
        layout.addLayout(controls)
        output = W.QPlainTextEdit(readOnly=True)
        layout.addWidget(output)
        buttons = W.QDialogButtonBox(W.QDialogButtonBox.StandardButton.Cancel)
        apply = buttons.addButton("Apply and Unlock", W.QDialogButtonBox.ButtonRole.AcceptRole)
        apply.setObjectName("hstPrimary")
        apply.setEnabled(False)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        plans = []
        failures = []
        position = 0
        timer = Q.QTimer(dialog, interval=0)

        def start_analysis():
            nonlocal position
            plans.clear()
            failures.clear()
            position = 0
            output.clear()
            apply.setEnabled(False)
            analyze.setEnabled(False)
            tolerance.setEnabled(False)
            timer.start()

        def require_analysis():
            apply.setEnabled(False)
            output.setPlainText("Tolerance changed. Analyze again to refresh the preview.")

        def scan_next():
            nonlocal position
            if position == len(paths):
                timer.stop()
                apply.setEnabled(bool(plans) and not failures)
                analyze.setEnabled(True)
                tolerance.setEnabled(True)
                output.appendPlainText("\nCustom shading can change after unlock. "
                                       "The result reports angular drift. Use Maya Undo to revert.")
                return
            path = paths[position]
            position += 1
            try:
                plan = normals.analyze(path, tolerance.value())
                plans.append(plan)
                output.appendPlainText(plan.summary())
            except (RuntimeError, ValueError) as error:
                failures.append(path)
                output.appendPlainText(f"{path}\n{error}")

        timer.timeout.connect(scan_next)
        analyze.clicked.connect(start_analysis)
        tolerance.valueChanged.connect(require_analysis)
        start_analysis()
        acceptance = dialog.exec()
        timer.stop()
        dialog.deleteLater()
        if acceptance != W.QDialog.DialogCode.Accepted:
            return "Preview closed. Meshes unchanged."
        report = normals.apply(plans)
        return self._report("Smart Unlock Result", report)

    def _quick_action(self, name):
        if name == "Smart Unlock":
            return self._button(name, self._smart, primary=True,
                                tooltip="Preview how locked normals convert to hard and soft edges.")
        if name == "Toggle Isolate":
            button = self._button("Isolate", lambda: self._asset_action(name),
                                  tooltip="Show only the selection in the active viewport. Filled while isolated.")
            button.setCheckable(True)  # filled state mirrors Maya, also after the viewport menu or a hotkey changes it

            def sync(*_):
                button.setChecked(assets.isolated())

            button.clicked.connect(sync)
            self.isolate_sync = sync
            return button
        return self._button(name, lambda: self._asset_action(name),
                            tooltip="Frame the selected meshes in the active viewport.")

    def _asset_menu(self, parent, include_quick=True):
        menu = W.QMenu(parent)
        quick = (("Smart Unlock", "Frame", "Toggle Isolate"),) if include_quick else ()
        for group in (*quick,
            ("Harden", "Soften", "By Angle", "Smart Hard/Soft", "Show Hard Edges", "Show All Edges"),
            ("Unlock Normals", "Lock Normals", "Select Locked", "Reverse Normals", "Weighted Normals"),
            ("Delete History", "Freeze Transforms"),
        ):
            if not menu.isEmpty():
                menu.addSeparator()
            for label in group:
                operation = self._smart if label == "Smart Unlock" else lambda name=label: self._asset_action(name)
                menu.addAction(label, lambda checked=False, fn=operation: self._run(fn))
        return menu

    def _measure(self):
        page, form = self._form()
        self.measure_input = W.QLineEdit(placeholderText="e.g. 2 1/2")
        self.measure_from = self._combo(UNITS, "measureFrom", "in")
        self.measure_to = self._combo(UNITS, "measureTo", "cm")
        self.precision = W.QSpinBox()
        self.precision.setRange(0, 9)
        self.precision.setValue(self.settings.value("precision", 3, type=int))
        _default(self.precision, 3)
        self.precision.valueChanged.connect(lambda value: self.settings.setValue("precision", value))
        self.precision.setAccessibleName("Digits after decimal")
        self.precision.setToolTip("Round the displayed and copied result. With 2 digits, 6.357 displays as 6.36.")
        self.measure_result = _AxisResult("–", lambda: self._run(self._copy_measure_result))
        self.measure_result.setToolTip("Click to copy the result.")
        self.measure_result.setAccessibleName("Copy measurement result")
        self.measure_result.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Fixed)
        self.measure_result.setEnabled(False)
        reading = None

        def render_result(error=""):
            if reading is None:
                self.measure_result.setText(error or "–")
                self.measure_result.setToolTip(error or "Enter a value or measure selection.")
                self.measure_result.setEnabled(False)
                return ""
            values, suffix = reading
            result = " × ".join(self._format(value) for value in values) + suffix
            self.measure_result.setText(result)
            self.measure_result.setToolTip(f"Click to copy {result}")
            self.measure_result.setEnabled(True)
            return result

        def convert(*_):
            nonlocal reading
            reading = None
            value = self.measure_input.text().strip()
            if not value:
                render_result()
                return
            try:
                cm = units.parse_length(value, self.measure_from.currentText())
                result = units.from_centimeters(cm, self.measure_to.currentText())
                reading = ((result,), "")
                render_result()
            except ValueError as error:
                render_result(str(error))

        for signal in (self.measure_input.textChanged, self.measure_from.currentTextChanged,
                       self.measure_to.currentTextChanged):
            signal.connect(convert)
        self.precision.valueChanged.connect(lambda _: render_result() if reading is not None else None)

        def swap():
            old_source = self.measure_from.currentText()
            old_value = self.measure_input.text()
            target = self.measure_to.currentText()
            converted = ""
            if old_value.strip():
                cm = units.parse_length(old_value, old_source)
                converted = format(units.from_centimeters(cm, target), ".15g")
            self.measure_from.setCurrentText(target)
            self.measure_to.setCurrentText(old_source)
            self.measure_input.setText(converted)

        self._section(form, "Convert units")
        form.addRow("From", self._row(self.measure_input, self.measure_from))
        form.addRow("To", self._row(self.measure_to, self._button("Swap", swap)))
        form.addRow("Digits after decimal", self.precision)
        form.addRow("Result", self.measure_result)

        def world_measure(kind):
            nonlocal reading
            unit = self.measure_to.currentText()
            if kind == "Distance":
                reading = ((geometry.vertex_distance(unit),), f" {unit}")
            elif kind == "Length":
                reading = ((geometry.edge_length(unit),), f" {unit}")
            elif kind == "Angle":
                reading = ((geometry.edge_angle(),), "°")
            else:
                reading = ((geometry.surface_area(self._paths(), unit),), f" {unit}²")
            return render_result()

        self._section(form, "Measure selection")
        self.size_space = self._combo(SPACES, "sizeSpace")
        self.size_space.setToolTip("World: axis-aligned size in the scene. Local: one mesh along its own axes, with scale.")
        self.size_result = _AxisResult("–", lambda: self._run(lambda: self._copy_measure_result(self.size_result)))
        self.size_result.setAccessibleName("Copy live size")
        self.size_result.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Fixed)
        self.size_result.setEnabled(False)
        for signal in (self.size_space.currentTextChanged, self.measure_to.currentTextChanged,
                       self.precision.valueChanged):
            signal.connect(lambda *_: self.live_timer.start())
        form.addRow("Size", self._row(self.size_space, self.size_result))
        for label, buttons in (
                ("Objects", (("Area", "Surface area of the selected faces or objects."),)),
                ("Vertices", (("Distance", "Distance between two selected vertices."),)),
                ("Edges", (("Length", "Length of one selected edge."),
                           ("Angle", "Angle between two selected edges.")))):
            form.addRow(label, self._row(*(self._button(name, lambda item=name: world_measure(item), tooltip=tip)
                                          for name, tip in buttons)))
        self.measure_page = page
        return page

    def _copy_measure_result(self, button=None):
        value = (button or self.measure_result).text()
        G.QGuiApplication.clipboard().setText(value)
        return f"Copied {value}"

    def _measuring(self):
        return self.tabs.currentWidget() is self.measure_page and self.isVisible()

    def _live_selection(self):
        """Watch selected transforms while Measure is open so moves and scales refresh the live size."""
        release_callbacks(self.matrix_callbacks, {})
        if not self._measuring():
            return
        for path in (cmds.ls(selection=True, objectsOnly=True, long=True) or [])[:LIVE_WATCH_LIMIT]:
            item = assets.dag(path)
            if item.hasFn(om.MFn.kTransform) or item.hasFn(om.MFn.kShape):
                self.matrix_callbacks.append(om.MDagMessage.addWorldMatrixModifiedCallback(
                    item, lambda *_: self.live_timer.start()))
        self.live_timer.start()

    def _refresh_size(self):
        if not self._measuring():
            return
        unit = self.measure_to.currentText()
        try:
            size = geometry.live_size(self.size_space.currentText(), unit)
        except (RuntimeError, ValueError) as error:
            self.size_result.setText("–")
            self.size_result.setToolTip(str(error))
            self.size_result.setEnabled(False)
            return
        text = " × ".join(self._format(value) for value in size) + f" {unit}"
        self.size_result.setText(text)
        self.size_result.setToolTip(f"Click to copy {text}")
        self.size_result.setEnabled(True)

    def _format(self, number):
        return f"{number:.{self.precision.value()}f}"

    def _strip_controls(self, form, page):
        target = None
        candidates = ()
        plan = selection = overlay = None
        side, swapped = 0, False
        maximum = geometry.STRIP_REDUCTION_RANGE[1]
        slider = W.QSlider(Q.Qt.Orientation.Horizontal)
        slider.setObjectName("hstStripReduction")
        slider.setMinimumHeight(CONTROL)
        slider.setRange(0, maximum)
        slider.setAccessibleName("Strip reduction")
        slider.setToolTip("Select a vertex or edge row, or the faces of a strip, then drag to preview.")
        percent = W.QSpinBox(minimum=0, maximum=maximum, suffix="%")
        percent.setAccessibleName("Strip reduction percent")
        timer = Q.QTimer(page, interval=LIVE_DRAG_MS)

        def current_selection():
            return tuple(om.MGlobal.getActiveSelectionList().getSelectionStrings())

        def reset():
            nonlocal candidates, plan, selection, overlay, side, swapped
            timer.stop()
            if overlay is not None and isValid(overlay):
                overlay.hide()
                overlay.deleteLater()
            candidates, plan, selection, overlay, side, swapped = (), None, None, None, 0, False
            with Q.QSignalBlocker(slider), Q.QSignalBlocker(percent):
                slider.setValue(0)
                percent.setValue(0)
            for control in (swap, next_side, cancel, apply):
                control.setEnabled(False)

        def refresh():
            if selection != current_selection() or not plan.rows.dag.isValid() or not page.isVisible():
                reset()
                return
            if overlay is not None and isValid(overlay):
                overlay.sync()

        def show_preview():
            nonlocal overlay
            if not cmds.about(batch=True):
                if overlay is None or not isValid(overlay):
                    overlay = _ModelOverlay(page, "hstStripOverlay")
                overlay.positions(plan, slider.value())
            apply.setEnabled(True)
            cancel.setEnabled(True)
            swap.setEnabled(True)
            next_side.setEnabled(len(candidates) > 1)
            timer.start()

        def update_preview(value):
            nonlocal candidates, plan, selection
            percent.setValue(value)
            if not value:
                reset()
                return
            try:
                started = plan is None
                if started:
                    candidates = geometry.strip_rows(target)
                    plan = geometry.plan_strip(candidates[0])
                    selection = current_selection()
                show_preview()
                if started:
                    self._say("Blue: result. White: fixed. Click Apply to commit.")
            except (RuntimeError, ValueError) as error:
                reset()
                self._say(str(error), failed=True)

        def switch_side(reverse):
            nonlocal side, swapped, plan
            new_side = side if reverse else (side + 1) % len(candidates)
            new_swap = not swapped if reverse else swapped
            rows = candidates[new_side]
            plan = geometry.plan_strip(rows.swapped() if new_swap else rows)
            side, swapped = new_side, new_swap
            show_preview()
            return f"Side {side + 1} of {len(candidates)}. Blue: result. White: fixed."

        def set_target():
            nonlocal target
            if target is not None:
                target = None
                target_button.setText("Set Target")
                reset()
                return "Automatic strip detection restored."
            target = geometry.strip_target()
            target_button.setText("Use Auto")
            reset()
            return "Target set. Select the row to move and drag the Strip slider."

        def commit():
            try:
                if selection != current_selection():
                    raise ValueError("Selection changed. Drag to start a new preview.")
                count = geometry.apply_strip(plan, slider.value())
                return f"Moved {count} vertices. Undo to revert."
            finally:
                reset()

        def dismiss():
            reset()
            return "Strip preview canceled."

        target_button = self._button("Set Target", set_target, tooltip="Optional: use the selected row as a manual target.")
        next_side = self._button("Next Side", lambda: switch_side(False), tooltip="Use the other detected neighboring row.")
        swap = self._button("Swap", lambda: switch_side(True), tooltip="Move the other row instead.")
        cancel = self._button("Cancel", dismiss)
        apply = self._button("Apply", commit, primary=True)
        cancel.setObjectName("hstStripCancel")
        apply.setAccessibleName("Apply strip preview")
        form.addRow("Strip", self._row(slider, percent))
        form.addRow("Target", self._row(target_button, next_side))
        form.addRow("Preview", self._row(swap, cancel, apply))
        slider.valueChanged.connect(update_preview)
        percent.valueChanged.connect(slider.setValue)
        timer.timeout.connect(refresh)
        self.tabs.currentChanged.connect(lambda *_: reset() if self.tabs.currentWidget() is not page else None)
        reset()

    def _surface_snap_controls(self, form, page):
        target = plan = picked = target_selection = overlay = None
        axis = self._segmented(geometry.SURFACE_SNAP_AXES, "surfaceSnapAxis", "Auto",
                               "Keep position along this local axis of the target. Auto uses its longest axis.")
        axis.setAccessibleName("Surface snap keep axis")
        move_axis = self._segmented(geometry.EDGE_SNAP_AXES, "edgeSnapAxis", "Auto",
                                    "Move selected vertices along this world axis to the target edges. Auto picks the shortest valid hit.")
        move_axis.setAccessibleName("Edge snap move axis")
        weld = W.QCheckBox("Weld")
        weld.setAccessibleName("Weld edge snap")
        weld.setToolTip("Merge with target edges on the same mesh. Single-point joins can create non-manifold vertices. Capture again afterward.")
        edge_controls = self._row(move_axis, weld)
        plane_axis = self._segmented(geometry.PLANE_SNAP_AXES, "planeSnapAxis", "Auto",
                                     "Auto slides along the world axis closest to the plane normal (keeps other axes straight). Normal projects orthogonally.")
        plane_axis.setAccessibleName("Plane snap move axis")
        target_label = W.QLabel()
        target_label.setObjectName("hstSecondary")
        target_label.setTextFormat(Q.Qt.TextFormat.PlainText)
        target_label.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Preferred)
        timer = Q.QTimer(page, interval=LIVE_DRAG_MS)

        def selection():
            return tuple(om.MGlobal.getActiveSelectionList().getSelectionStrings())

        sel_callback = None

        def unwatch_selection():
            nonlocal sel_callback
            if sel_callback is not None:
                try:
                    om.MMessage.removeCallback(sel_callback)
                except Exception:
                    pass
                sel_callback = None

        def watch_selection():
            nonlocal sel_callback
            if sel_callback is None:
                sel_callback = om.MEventMessage.addEventCallback("SelectionChanged", lambda *_: refresh())

        def target_kind():
            if isinstance(target, geometry.EdgeSnapTarget):
                return "edge"
            if isinstance(target, geometry.PlaneSnapTarget):
                return "plane"
            return "surface"

        def sync_axis_row():
            kind = target_kind()
            snap_form.setRowVisible(axis, kind == "surface")
            snap_form.setRowVisible(edge_controls, kind == "edge")
            snap_form.setRowVisible(plane_axis, kind == "plane")
            if kind == "edge":
                can_weld = not target.virtual
                weld.setEnabled(can_weld)
                if not can_weld:
                    weld.setChecked(False)

        def clear_preview(*, keep_picked=False):
            nonlocal plan, picked, overlay
            if overlay is not None and isValid(overlay):
                overlay.hide()
                overlay.deleteLater()
            plan = overlay = None
            if not keep_picked:
                picked = None
            apply.setEnabled(False)

        def reset_target():
            nonlocal target, target_selection
            timer.stop()
            unwatch_selection()
            clear_preview()
            target = target_selection = None
            text = "Mesh, faces, edges, or vertices"
            target_label.setText(text)
            target_label.setToolTip(text)
            clear_btn.setEnabled(False)
            sync_axis_row()

        def compute_preview(*, announce=True):
            nonlocal plan, picked, overlay
            if target is None or not target.dag.isValid():
                reset_target()
                return
            current = selection()
            picked = current
            if not current or current == target_selection or not any(".vtx[" in item for item in current):
                clear_preview(keep_picked=True)
                return
            kind = target_kind()
            try:
                if kind == "edge":
                    proposed = geometry.plan_edge_snap(target, move_axis.currentText(), weld=weld.isChecked())
                    auto = " (Auto)" if move_axis.currentText() == "Auto" else ""
                    direction = f"Moving along world {proposed.axis}{auto}"
                elif kind == "plane":
                    proposed = geometry.plan_plane_snap(target, plane_axis.currentText())
                    auto = " (Auto)" if plane_axis.currentText() == "Auto" else ""
                    direction = ("Projecting onto plane" if proposed.axis == "Normal"
                                 else f"Moving along world {proposed.axis}{auto} to plane")
                else:
                    proposed = geometry.plan_surface_snap(target, axis.currentText())
                    direction = f"Keeping target-local {proposed.axis}"
            except ValueError as exc:
                clear_preview(keep_picked=True)
                if announce:
                    self._say(str(exc), failed=True)
                return
            if not cmds.about(batch=True):
                if overlay is None or not isValid(overlay):
                    overlay = _ModelOverlay(page, "hstSurfaceSnapOverlay")
                overlay.points(proposed.positions.values())
            plan = proposed
            apply.setEnabled(True)
            if announce:
                self._say(f"Previewing {len(plan.positions)} vertices. {direction}. Apply to snap.")

        def refresh():
            if target is None or not target.dag.isValid():
                reset_target()
                return
            if not page.isVisible():
                clear_preview()
                return
            if selection() != picked:
                compute_preview(announce=True)
            elif overlay is not None and isValid(overlay):
                overlay.sync()

        def set_target():
            nonlocal target, target_selection, picked
            clear_preview()
            target = geometry.snap_target()
            target_selection = picked = selection()
            name = target.dag.fullPathName().split("|")[-2]
            if isinstance(target, geometry.EdgeSnapTarget):
                text = f"Line · {name}" if target.virtual else f"Edge · {name} · {len(target.edges)} edges"
            elif isinstance(target, geometry.PlaneSnapTarget):
                text = f"Plane · {name} · {len(target.vertices)} verts"
            else:
                text = f"Surface · {name} · {len(target.faces)} faces" if target.faces else f"Surface · {name}"
            target_label.setText(text)
            target_label.setToolTip(text)
            clear_btn.setEnabled(True)
            sync_axis_row()
            watch_selection()
            timer.start()
            return f"Target set ({text}). Select vertices to preview live."

        def apply_snap():
            if target is None or not target.dag.isValid():
                reset_target()
                raise ValueError("Set a target first.")
            if plan is None or picked != selection():
                compute_preview(announce=False)
            if plan is None:
                # Re-run to surface the exact validation error to the user.
                kind = target_kind()
                if kind == "edge":
                    geometry.plan_edge_snap(target, move_axis.currentText(), weld=weld.isChecked())
                elif kind == "plane":
                    geometry.plan_plane_snap(target, plane_axis.currentText())
                else:
                    geometry.plan_surface_snap(target, axis.currentText())
                raise ValueError("Select the vertices to snap.")
            kind = target_kind()
            try:
                if kind == "edge":
                    count = geometry.apply_edge_snap(target, move_axis.currentText(), plan, weld=weld.isChecked())
                    if weld.isChecked():
                        reset_target()
                elif kind == "plane":
                    count = geometry.apply_plane_snap(target, plane_axis.currentText(), plan)
                else:
                    count = geometry.apply_surface_snap(target, axis.currentText(), plan)
                return f"Snapped {count} vertices. Undo to revert." if count else "Selected vertices are already on the target."
            finally:
                if target is not None:
                    clear_preview(keep_picked=True)

        def clear_snap():
            reset_target()
            return "Snap target cleared."

        def on_option_changed():
            if target is not None and page.isVisible():
                compute_preview(announce=True)

        self._section(form, "Surface Snap")
        capture = self._button("Set Target", set_target,
                               tooltip="Capture selected mesh/faces (Surface), edges or 2 vertices (Edge/Line), or 3+ vertices (Plane).")
        clear_btn = self._button("Clear", clear_snap, tooltip="Clear the active snap target and preview.")
        apply = self._button("Apply", apply_snap, primary=True)
        for button in (capture, clear_btn, apply):
            button.setAccessibleName(f"{button.text()} surface snap")
        form.addRow("Target", self._row(capture, target_label))
        form.addRow("Keep axis", axis)
        form.addRow("Move axis", edge_controls)
        form.addRow("Move axis", plane_axis)
        form.addRow("Snap", self._row(clear_btn, apply))
        snap_form = form.form
        axis.currentTextChanged.connect(lambda *_: on_option_changed())
        move_axis.currentTextChanged.connect(lambda *_: on_option_changed())
        plane_axis.currentTextChanged.connect(lambda *_: on_option_changed())
        weld.toggled.connect(lambda *_: on_option_changed())
        timer.timeout.connect(refresh)
        page.destroyed.connect(unwatch_selection)
        self.tabs.currentChanged.connect(lambda *_: clear_preview() if self.tabs.currentWidget() is not page else refresh())
        reset_target()

    def _model(self):
        """Everything that changes the mesh shape: edges, subdivision, topology, normals."""
        page, form = self._form()
        profile = self._combo(tuple(geometry.BEVEL_PROFILES), "bevelProfile", "Soft")
        profile.setToolTip("Preset for segments and depth.")
        self.bevel_width = W.QDoubleSpinBox(decimals=4, minimum=0.0001, maximum=1e6)
        self.bevel_width.setToolTip("Absolute world-space width in scene units.")
        self.bevel_segments = W.QSpinBox(minimum=geometry.BEVEL_SEGMENT_RANGE[0], maximum=geometry.BEVEL_SEGMENT_RANGE[1])
        self.bevel_depth = W.QDoubleSpinBox(decimals=2, singleStep=0.1, minimum=geometry.BEVEL_DEPTH_RANGE[0],
                                            maximum=geometry.BEVEL_DEPTH_RANGE[1])
        self.bevel_depth.setToolTip("Profile curvature: 1 convex, 0 flat, -1 concave. Needs 2+ segments.")
        self.extrude_thickness = W.QDoubleSpinBox(decimals=4, minimum=-1e6, maximum=1e6)
        self.extrude_thickness.setToolTip("Even thickness in scene units on every face, bends included; negative goes inward.")
        segments, depth = geometry.BEVEL_PROFILES[profile.currentText()]
        self.bevel_segments.setValue(self.settings.value("bevelSegments", segments, type=int))
        self.bevel_depth.setValue(self.settings.value("bevelDepth", depth, type=float))
        _default(self.bevel_segments, segments)
        _default(self.bevel_depth, depth)
        self._sync_bevel_unit()

        def pick_profile(name):
            _default(self.bevel_segments, geometry.BEVEL_PROFILES[name][0])  # reset returns to the preset
            _default(self.bevel_depth, geometry.BEVEL_PROFILES[name][1])
            self.bevel_segments.setValue(geometry.BEVEL_PROFILES[name][0])
            self.bevel_depth.setValue(geometry.BEVEL_PROFILES[name][1])

        def adjust(*_):
            self.settings.setValue("bevelWidthCm", geometry.centimeters(self.bevel_width.value()))
            self.settings.setValue("bevelSegments", self.bevel_segments.value())
            self.settings.setValue("bevelDepth", self.bevel_depth.value())
            nodes = geometry.bevel_target(self.bevel_nodes)
            if nodes:
                self._run(lambda: f"Edited {', '.join(geometry.edit_bevel(nodes, *self._bevel_values()))}. Undo to revert.")

        def adjust_extrude(value):
            self.settings.setValue("extrudeThicknessCm", geometry.centimeters(value))
            nodes = geometry.bevel_target(self.extrude_nodes, "polyExtrudeFace")
            if nodes and value:
                self._run(lambda: f"Edited {', '.join(geometry.edit_extrude(nodes, value))}. Undo to revert.")

        def extrude():
            self.extrude_nodes = geometry.extrude(self.extrude_thickness.value())
            return f"Extruded with {', '.join(self.extrude_nodes)}. Change Thickness to adjust it; Crease outlines the caps."

        def bevel():
            self.bevel_nodes = geometry.bevel(*self._bevel_values())
            return f"Beveled with {', '.join(self.bevel_nodes)}. Change width, segments or depth to adjust it."

        profile.currentTextChanged.connect(pick_profile)
        self.extrude_thickness.valueChanged.connect(adjust_extrude)
        for box in (self.bevel_width, self.bevel_segments, self.bevel_depth):
            box.valueChanged.connect(adjust)
        self._section(form, "Edges")
        form.addRow("Bevel", self._row(profile, self._button(
            "Bevel", bevel, primary=True, tooltip="Bevel the selected edges. Later edits adjust this bevel while its mesh is selected.")))
        form.addRow("Width", self.bevel_width)
        form.addRow("Segments", self.bevel_segments)
        form.addRow("Depth", self.bevel_depth)
        form.addRow("Extrude", self._row(self.extrude_thickness, self._button(
            "Extrude", extrude, tooltip="Extrude the selected faces at an even thickness with hard side rims. "
                                        "Later Thickness edits adjust it while its mesh is selected.")))

        self._strip_controls(form, page)

        crease_angle = self._number("creaseAngle", geometry.CREASE_ANGLE_DEFAULT, *geometry.CREASE_ANGLE_RANGE, decimals=0)
        crease_angle.setSuffix("°")
        crease_angle.setToolTip("Edges whose faces meet sharper than this angle get creased.")
        crease_level = self._number("creaseLevel", geometry.CREASE_LEVEL_RANGE[1], *geometry.CREASE_LEVEL_RANGE, decimals=1)
        crease_level.setToolTip("Crease strength: how many subdivision levels the edge stays sharp. 10 is fully sharp.")
        smooth_level = W.QSpinBox(minimum=geometry.SMOOTH_LEVEL_RANGE[0], maximum=geometry.SMOOTH_LEVEL_RANGE[1])
        smooth_level.setValue(self.settings.value("smoothLevel", geometry.SMOOTH_LEVEL_DEFAULT, type=int))
        _default(smooth_level, geometry.SMOOTH_LEVEL_DEFAULT)
        smooth_level.valueChanged.connect(lambda value: self.settings.setValue("smoothLevel", value))
        smooth_level.setToolTip("Subdivision level for preview and Apply.")
        self._section(form, "Subdivision")
        crease = lambda smart: (f"Creased {geometry.crease_by_angle(self._paths(), crease_angle.value(), crease_level.value(), smart)} "
                                "edges. Undo to revert.")
        form.addRow("Sharpness", crease_level)
        form.addRow("Crease", self._row(
            self._button("Crease", lambda: f"Creased {geometry.crease_selected(self._paths(), crease_level.value())} edges. Undo to revert.",
                         tooltip="Crease at Sharpness whatever the angle: the outline of selected faces, selected edges, or every edge of whole selected meshes."),
            self._button("Uncrease", lambda: f"Cleared {geometry.uncrease(self._paths())} creased edges. Undo to revert.",
                         tooltip="Clear creases on the selected components, or on whole selected meshes.")))
        form.addRow("Crease angle", crease_angle)
        form.addRow("Auto crease", self._row(
            self._button("Smart", lambda: crease(True), tooltip="Crease hard-surface corners sharper than the angle, skipping "
                         "bevel and fillet segments; clear the rest. Selected components, or whole selected meshes."),
            self._button("By Angle", lambda: crease(False), tooltip="Crease every edge sharper than the angle and clear the rest. "
                         "Selected components, or whole selected meshes."),
            self._button("From Hard", lambda: f"Creased {geometry.crease_from_hard(self._paths(), crease_level.value())} hard edges, "
                         "cleared the rest. Undo to revert.", tooltip="Crease the hard edges at Sharpness and clear creases on "
                         "soft ones. Selected components, or whole selected meshes.")))
        form.addRow("Smooth level", smooth_level)
        form.addRow("Smooth", self._row(self._button(
            "Preview", lambda: "Smooth preview " + ("on" if geometry.smooth_preview(self._paths(), smooth_level.value()) else "off"),
            tooltip="Toggle smooth mesh preview (key 3) on the selected meshes."), self._button(
            "Apply", lambda: f"Smoothed {geometry.smooth(self._paths(), smooth_level.value())} meshes. Undo to revert.",
            tooltip="Subdivide with OpenSubdiv, keeping creases.")))

        self.issues = W.QTableWidget(1, 3)
        self.issues.setHorizontalHeaderLabels(("Issue", "Severity", "Count"))
        self.issues.setAccessibleName("Topology issues")
        self.issues.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.issues.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.issues.setSelectionMode(W.QAbstractItemView.SelectionMode.SingleSelection)
        self.issues.verticalHeader().hide()
        self.issues.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.issues.horizontalHeader().setSectionResizeMode(0, W.QHeaderView.ResizeMode.Stretch)
        self.issues.setVerticalScrollBarPolicy(Q.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.issues.setHorizontalScrollBarPolicy(Q.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.issues.setToolTip("Click an issue to select its components in Maya.")
        self.issue_components = []
        self._show_issues(None)
        self.issues.cellClicked.connect(lambda row, _: self._run(lambda: self._select_issue(row)))

        def fix():
            paths = self._paths()
            fixed = geometry.fix_issues(paths, geometry.FIXABLE)
            self._show_issues(geometry.diagnose(paths))
            done = [f"{count} {issue.lower()}" for issue, count in fixed.items() if count]
            return ("Fixed " + ", ".join(done) + ". Undo to revert.") if done else "Nothing to fix: no n-gons or zero-length edges."

        self._section(form, "Topology")
        form.addRow("Find", self._button("Check", lambda: self._check_topology(),
                                         tooltip="Find non-manifold, zero-size, n-gon and open-border components."))
        form.addRow(self.issues)
        fill_mode = self._segmented(geometry.VISIBLE_FILL_MODES, "fillHolesMode", "Smart",
                                    "Smart: hard-surface cuts separating notches, parallel arch quads & clean corners. "
                                    "Quads: quad-first concave-safe decomposition. "
                                    "Cap: clean planar cap with hard rim shading.")

        def fill_holes():
            mode = fill_mode.currentText()
            count = geometry.fill_holes(self._paths(), mode)
            if not count:
                return "No open borders in the selection."
            return f"Filled {count:,} {'hole' if count == 1 else 'holes'} ({mode}). Undo to revert."

        form.addRow("Repair", self._row(self._button(
            "Fix", fix, tooltip="Split n-gons into clean quads and collapse zero-length edges: within the selected components, or on whole selected meshes."), self._button(
            "Fill Holes", fill_holes,
            tooltip="Cap holes touching the selected edges, vertices or faces, or every hole of whole selected meshes.")))
        form.addRow("Fill mode", fill_mode)

        self._plane = None  # (point, normal) from Set Plane; None: Flatten fits the selection's neighbors

        def set_plane():
            self._plane = geometry.fit_plane()
            return "Plane set. Flatten moves the selection onto it until Clear."

        def flatten():
            count = geometry.flatten(self._plane)
            return f"Flattened {count} vertices onto the {'set plane' if self._plane else 'plane of their neighbors'}. Undo to revert."

        form.addRow("Flatten", self._row(self._button(
            "Flatten", flatten, primary=True,
            tooltip="Move the selected vertices straight onto a plane: the set one, or one fitted through the vertices "
                    "sharing an edge with them."), self._button(
            "Set Plane", set_plane, tooltip="Fit a plane through the selected vertices or faces (3 or more vertices) for Flatten."), self._button(
            "Clear", lambda: (setattr(self, "_plane", None), "Plane cleared. Flatten uses the neighbors again.")[1],
            tooltip="Forget the set plane.")))

        self._section(form, "Normals")
        form.addRow("Edges", self._row(*(self._button(label, lambda name=label: self._asset_action(name), tooltip=tip)
                                         for label, tip in (("Harden", "Make every edge of the selected meshes hard."),
                                                            ("Soften", "Make every edge of the selected meshes soft."),
                                                            ("By Angle", "Harden edges sharper than an angle, soften the rest.")))))
        form.addRow("Smart edges", self._row(self._button(
            "Smart Hard/Soft", lambda: self._asset_action("Smart Hard/Soft"),
            tooltip="Harden hard-surface corners sharper than an angle, skipping bevel and fillet segments; soften the rest."),
            self._button("From Creases", lambda: f"Hardened {geometry.hard_from_creases(self._paths())} creased edges, softened the rest. "
                         "Undo to revert.", tooltip="Harden the creased edges and soften the rest. Selected components, or whole selected meshes.")))
        form.addRow("Faces", self._row(self._button("Reverse", lambda: self._asset_action("Reverse Normals"),
                                                    tooltip="Flip face direction on the selected meshes."),
                                       self._button("Weighted", lambda: self._asset_action("Weighted Normals"),
                                                    tooltip="Weight vertex normals by face angle and area.")))
        self._surface_snap_controls(form, page)
        return page

    def _arrange(self):
        """Everything that moves, copies or resizes whole objects."""
        page, form = self._form()
        self._section(form, "Align and pivot")
        justify = self._justify_row(form, "alignJustify", "Click the selected one again to leave this axis unchanged.",
                                    skip="Skip")
        sides = lambda: [row.currentText() for row in justify]
        form.addRow("", self._row(
            self._button("Align", lambda: f"Aligned {geometry.align(self._paths(), sides())} to the last selected",
                         primary=True, tooltip="Move the selected objects so their bounds match the last selected one per axis."),
            self._button("Pivot", lambda: f"Moved {geometry.set_pivot(self._paths(), sides())} pivots",
                         tooltip="Move each pivot to its own bounds per axis."),
            self._button("Origin", lambda: f"Moved {geometry.set_pivot(self._paths(), None)} pivots to the origin",
                         tooltip="Move pivots to the world origin.")))

        def components_pivot():
            center, angles = geometry.pivot_to_selection()
            return ("Pivot at " + ", ".join(self._format(v) for v in center) + ", turned "
                    + ", ".join(f"{v:.1f}°" for v in angles) + ". Move and Scale follow it; D-click a face to turn it.")

        form.addRow("Components", self._row(
            self._button("Pivot to Selection", components_pivot,
                         tooltip="Put the Move and Scale manipulator at the center of the selected vertices, edges or faces, "
                                 "turned to them: Y along a face normal or an edge loop's direction, X along the longest side. "
                                 "Then hold D and click a face, edge or vertex to take its orientation; the pivot stays."),
            self._button("Reset Pivot", lambda: (geometry.reset_pivot(), "Pivot reset to Maya's default.")[1],
                         tooltip="Return the component pivot to Maya's default; D-click snaps position again.")))

        angle_ref = None
        angle_axis = self._segmented(geometry.ANGLE_MATCH_AXES, "alignAngleAxis", "Auto",
                                     "Object local axis to align with the target direction. Auto picks the closest axis.")
        angle_axis.setAccessibleName("Align angle axis")
        angle_label = W.QLabel("Edge, 2 verts, or face")
        angle_label.setObjectName("hstSecondary")
        angle_label.setTextFormat(Q.Qt.TextFormat.PlainText)
        angle_label.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Preferred)

        def set_angle():
            nonlocal angle_ref
            angle_ref = geometry.angle_target()
            text = f"{angle_ref.kind} · {angle_ref.tilt:.2f}°"
            angle_label.setText(text)
            angle_label.setToolTip(text)
            match_btn.setEnabled(True)
            return f"Angle set ({text}). Select object(s) and click Match."

        def do_match_angle():
            count, turned = geometry.match_angle(self._paths(), angle_ref, angle_axis.currentText())
            if turned <= 1e-4:
                return "Selected objects already match the target angle."
            return f"Rotated {count} {'object' if count == 1 else 'objects'} by {turned:.2f}°. Undo to revert."

        set_angle_btn = self._button("Set Angle", set_angle,
                                     tooltip="Capture slope direction from one edge, 2 vertices, faces, or 3+ vertices.")
        match_btn = self._button("Match", do_match_angle,
                                 tooltip="Rotate selected object(s) to match the captured angle along the chosen axis.")
        set_angle_btn.setAccessibleName("Set angle target")
        match_btn.setAccessibleName("Match angle")
        match_btn.setEnabled(False)
        form.addRow("Angle", self._row(set_angle_btn, match_btn, angle_label))
        form.addRow("Axis", angle_axis)

        mirror_axis = self._segmented(XYZ, "mirrorAxisSeg", "X")
        plane = self._segmented(tuple(geometry.MIRROR_PLANES), "mirrorPlane",
                                tooltip="World mirrors across the scene origin; Object across each mesh pivot.")
        side = self._segmented(tuple(geometry.MIRROR_SIDES), "mirrorSide",
                               tooltip="Which half is kept and copied onto the other side along the axis.")
        self._section(form, "Mirror")
        form.addRow("Axis", mirror_axis)
        form.addRow("Plane", plane)
        form.addRow("Keep", side)
        form.addRow("", self._row(self._button(
            "Mirror", lambda: f"Mirrored {geometry.mirror(self._paths(), mirror_axis.currentText(), plane.currentText(), side.currentText())} meshes. Undo to revert.",
            primary=True, tooltip="Cut the mesh at the plane, mirror the kept half and weld the seam."), self._button(
            "Duplicate", lambda: f"Duplicated {len(geometry.mirror_duplicate(self._paths(), mirror_axis.currentText()))} objects as mirrored copies",
            tooltip="Create a mirrored copy across the world axis without welding.")))

        self._copy_section(form)

        fit_axis = self._segmented(XYZ, "fitAxisSeg", "X", "Axis whose size is matched.")
        target = W.QLineEdit()
        target.setMinimumWidth(0)
        target.setAccessibleName("Target length")
        target.setToolTip("Length with an optional unit: 10, 25 mm, 2 1/2 in. Without a unit the scene unit is used.")

        def scene_unit():
            unit = cmds.currentUnit(query=True, linear=True)
            return unit if unit in UNITS else "cm"

        def fit():
            unit = scene_unit()
            value = units.from_centimeters(units.parse_length(target.text(), unit), unit)
            factor = geometry.fit_size(self._paths(), fit_axis.currentText(), value, unit)
            return f"Scaled by {self._format(factor)}. Undo to revert."

        self.fit_target = target
        name = W.QLineEdit(placeholderText="Base name")

        def reset():
            paths = self._paths()
            if not self._confirm("Reset Transforms", "Reset translate, rotate and scale on selected transforms?"):
                return "Canceled"
            return f"Reset {geometry.reset_transforms(paths)} transforms"

        self._section(form, "Objects")
        form.addRow("Fit size", self._row(fit_axis, target, self._button(
            "Fit", fit, tooltip="Scale uniformly so the size along the axis matches the target.")))
        form.addRow("Transforms", self._row(
            self._button("Freeze", lambda: self._asset_action("Freeze Transforms")),
            self._button("Reset", reset)))
        form.addRow("Rename", self._row(name, self._button(
            "Rename", lambda: f"Renamed {len(geometry.rename(self._paths(), name.text()))} assets")))
        self._sync_fit_unit()
        return page

    def _sync_fit_unit(self):
        target = getattr(self, "fit_target", None)
        if target is not None:
            target.setPlaceholderText("Length, " + cmds.currentUnit(query=True, linear=True))

    def _copy_section(self, form):
        """Live Linear, Grid and Radial copy patterns."""
        mode = self._segmented(geometry.COPY_MODES, "copyMode", "Linear",
                               "Linear: one Copies count steps along the full Move/Rotate vector (rows, diagonals, rings). "
                               "Grid: Copies X/Y/Z match Move/Rotate by axis. Radial: arrange and bend copies around a pivot.")
        linear_count = W.QSpinBox(minimum=geometry.COPY_COUNT_RANGE[0], maximum=geometry.COPY_COUNT_RANGE[1])
        linear_count.setValue(self.settings.value("copyCount", geometry.COPY_COUNT_DEFAULT, type=int))
        _default(linear_count, geometry.COPY_COUNT_DEFAULT)
        linear_count.valueChanged.connect(lambda value: self.settings.setValue("copyCount", value))
        linear_count.setToolTip("Number of copies along the full Move/Rotate step (source not included).")
        radial_count = W.QSpinBox(minimum=2, maximum=1000)
        radial_count.setValue(self.settings.value("copyRadialCount", 8, type=int))
        _default(radial_count, 8)
        radial_count.valueChanged.connect(lambda value: self.settings.setValue("copyRadialCount", value))
        radial_count.setToolTip("Total items around the arc, including the source.")
        radial = {}
        for key, options in (("axis", XYZ), ("length_axis", ("Auto", *XYZ)),
                             ("orientation", ("Keep", "Radial", "Tangent"))):
            radial[key] = self._combo(options, f"copyRadial/{key}", geometry.RADIAL_DEFAULTS[key])
        for key, limits, decimals in (("radius", (0.001, geometry.COPY_MOVE_RANGE[1]), 3),
                                      ("angle", (0.01, 360.0), 2),
                                      ("start", geometry.COPY_ROTATE_RANGE, 2),
                                      ("bend", (0.0, 100.0), 1),
                                      ("twist", geometry.COPY_ROTATE_RANGE, 2),
                                      ("gap", (0.0, geometry.COPY_MOVE_RANGE[1]), 3)):
            radial[key] = self._number(f"copyRadial/{key}", geometry.RADIAL_DEFAULTS[key], *limits, decimals)
        for key in ("angle", "start", "twist"):
            radial[key].setSuffix("°")
        radial["bend"].setSuffix("%")
        radial["auto_fit"] = W.QCheckBox("Fit")
        radial["auto_fit"].setChecked(self.settings.value("copyRadial/auto_fit", False, type=bool))
        _default(radial["auto_fit"], False)
        radial["auto_fit"].toggled.connect(lambda value: self.settings.setValue("copyRadial/auto_fit", value))
        for key, tip in {
                "axis": "Rotation axis in the selected Space.",
                "length_axis": "Source length axis used for tangent orientation, fitting and bending.",
                "orientation": "Keep the source rotation, face outward (Radial), or follow the circle (Tangent).",
                "radius": "Circle radius in scene units; Fit calculates it from source length and Gap.",
                "angle": "Total arc angle; 360 closes the ring without repeating the source.",
                "start": "Starting angle around the chosen axis.",
                "bend": "Bend source geometry along the circle; Tangent only, disables Instance.",
                "twist": "Pin the low end on the ring axis and rotate the high end around the ring. Use negative degrees to reverse.",
                "auto_fit": "Calculate radius from source length, Count, Angle and Gap; Tangent only.",
                "gap": "Space between fitted items in scene units."}.items():
            radial[key].setToolTip(tip)
        copies = []
        for axis, default in zip(AXES, geometry.COPY_GRID_DEFAULT):
            box = W.QSpinBox(minimum=geometry.COPY_COUNT_RANGE[0], maximum=geometry.COPY_COUNT_RANGE[1])
            box.setValue(self.settings.value(f"copyGrid{axis}", default, type=int))
            _default(box, default)
            box.valueChanged.connect(lambda value, a=axis: self.settings.setValue(f"copyGrid{a}", value))
            box.setToolTip(f"Total items along {axis.upper()} (source included), strictly paired with Move/Rotate {axis.upper()}.")
            copies.append(box)
        move = [self._number(f"copyMove{a}", 0.0, *geometry.COPY_MOVE_RANGE, 2) for a in AXES]
        turn = [self._number(f"copyRotate{a}", 0.0, *geometry.COPY_ROTATE_RANGE, 1) for a in AXES]
        for box in turn:
            box.setSuffix("°")
        scale = self._number("copyScale", 1.0, *geometry.COPY_SCALE_RANGE, 3)
        scatter = [self._number(f"copyScatter{a}", 0.0, *geometry.COPY_JITTER_RANGE, 2) for a in AXES]
        seed = W.QSpinBox(minimum=geometry.COPY_SEED_RANGE[0], maximum=geometry.COPY_SEED_RANGE[1])
        seed.setValue(self.settings.value("copySeed", 0, type=int))
        _default(seed, 0)
        seed.valueChanged.connect(lambda value: self.settings.setValue("copySeed", value))
        seed.setToolTip("Random seed for Scatter; same seed reproduces the same layout.")
        wrap_mode = W.QComboBox()
        wrap_mode.addItems(geometry.COPY_WRAP_MODES)
        wrap_mode.setCurrentText(self.settings.value("copyWrapMode", "Off"))
        wrap_mode.currentTextChanged.connect(lambda value: self.settings.setValue("copyWrapMode", value))
        _default(wrap_mode, "Off")
        wrap_mode.setToolTip("Wrap pattern onto the chosen Surface: Stick (nearest point), Align (nearest + normal), "
                             "Project (level raycast + smooth normal), Curve (arc-length walk: uniform spacing around corners), "
                             "Deform (bend vertices keeping 3D thickness; disables Instance).")
        wrap_offset = self._number("copyWrapOffset", 0.0, *geometry.COPY_WRAP_OFFSET_RANGE, 2)
        wrap_offset.setToolTip("Normal offset from the wrap surface in scene units (+ pushes out, - sinks in for booleans).")
        self.copy_wrap_surface = None  # current wrap surface DAG path (or None)
        pivot = self._segmented(geometry.PIVOT_SOURCES, "copyPivotSource", "Bounds",
                                "Point the copies scale and rotate around: selection bounds (justified per axis), each object pivot, "
                                "the world origin, or the last selected object (not copied).")
        instance = W.QCheckBox("Instance")
        instance.setToolTip("Copies share the source mesh: edits to the source show on every copy.")
        instance.setChecked(self.settings.value("copyInstance", False, type=bool))
        instance.toggled.connect(lambda value: self.settings.setValue("copyInstance", value))
        _default(instance, False)
        space = self._segmented(geometry.COPY_SPACES, "copySpace", "World",
                                "Axes Move, Rotate and Scatter use: pattern group (World) or each object's own orientation (Object).")
        spread = W.QCheckBox("Spread")
        spread.setToolTip("Rotate and Move are totals for each active axis: 360 makes a closed ring (source included), "
                          "another angle an arc that ends there; Move is where the last copy lands.")
        spread.setChecked(self.settings.value("copySpread", False, type=bool))
        spread.toggled.connect(lambda value: self.settings.setValue("copySpread", value))
        _default(spread, False)
        center = W.QCheckBox("Center")
        center.setToolTip("Copies on both sides of the source along each active axis instead of one way "
                          "(with Spread, over the total centered on it).")
        center.setChecked(self.settings.value("copyCenter", False, type=bool))
        center.toggled.connect(lambda value: self.settings.setValue("copyCenter", value))
        _default(center, False)
        accumulate = W.QCheckBox("Accumulate")
        accumulate.setToolTip("On: each copy adds the rotate and scale again, like Houdini. Off: every copy gets the same rotate and scale; Move still spaces them.")
        accumulate.setChecked(self.settings.value("copyAccumulate", True, type=bool))
        accumulate.toggled.connect(lambda value: self.settings.setValue("copyAccumulate", value))
        _default(accumulate, True)
        for box in (*copies, *move, *turn, *scatter):
            box.setMinimumWidth(VECTOR_FIELD)  # range-based size hints would widen the row past a compact dock
            box.setButtonSymbols(W.QAbstractSpinBox.ButtonSymbols.NoButtons)  # wheel, arrow keys and typing still work
            box.setObjectName("hstVector")
        for axis, box in zip(AXES, move):
            box.setToolTip(f"Offset per copy along {axis.upper()} (total with Spread; group or object, see Space) in scene units.")
        for axis, box in zip(AXES, turn):
            box.setToolTip(f"Rotation per copy around {axis.upper()} (total with Spread); see Accumulate and Space.")
        for axis, box in zip(AXES, scatter):
            box.setToolTip(f"Random offset amplitude along {axis.upper()} (±value, scene units); 0 disables scatter on {axis.upper()}.")
        for axis, box in zip(AXES * 4, (*copies, *move, *turn, *scatter)):
            box.setProperty("axis", axis.upper())
        scale.setToolTip("Uniform scale per copy; with Accumulate, 0.9 shrinks each copy further.")
        self.copy_loading = False
        self.copy_dragging = False
        self.copy_drag_chunk = False
        self.copy_rebuilding = False
        self.copy_single_wrap = False  # True when the active single group is a 1-object wrap (count == 0)
        self.copy_group = None  # primary active group (first selected)
        self.copy_groups = []  # all selected live copy/wrap groups for multi-object editing
        self.copy_dirty = set()  # parameter keys edited since last rebuild (multi-edit only patches these!)
        self.last_copy_group = None  # remembered across picking a wrap surface
        self.copy_wrap_cbs = []  # attribute callbacks on active wrapped group(s) for live surface glide
        self.copy_undo_cbs = []  # global Undo/Redo callbacks so UI & geometry always stay in sync with hstCopyRecipe
        self.source_edit_group = None
        edited_groups = set()
        source_state = None
        self.copy_last_follow = 0.0
        self.destroyed.connect(lambda *_, c=self.copy_wrap_cbs: release_callbacks(c, {}))
        self.destroyed.connect(lambda *_, c=self.copy_undo_cbs: release_callbacks(c, {}))
        self.destroyed.connect(lambda *_: geometry.set_copy_edit_source() if self.source_edit_group else None)
        self.copy_timer = Q.QTimer(self, singleShot=True, interval=LIVE_DELAY_MS)  # one rebuild per pause, 60 FPS on drag
        self.copy_follow_timer = Q.QTimer(self, singleShot=True, interval=0)  # post-gizmo 0 ms tick (no mid-setAttr fight)
        self.copy_undo_timer = Q.QTimer(self, singleShot=True, interval=0)  # post-Undo/Redo UI + geometry resync
        self.source_edit_timer = Q.QTimer(self, interval=SOURCE_PREVIEW_MS)

        def edit_group(uid):
            found = cmds.ls(uid, long=True, type="transform") if uid else []
            return found[0] if found and cmds.attributeQuery(geometry.COPY_RECIPE, node=found[0], exists=True) else None

        def refresh_source():
            nonlocal source_state
            group = edit_group(self.source_edit_group)
            if not group:
                finish_source_edit(refresh=False)
                return
            try:
                state = geometry.radial_source_state(group)
                if state == source_state:
                    return
                if (source_state is not None and state[0] != source_state[0]
                        and W.QApplication.mouseButtons() != Q.Qt.MouseButton.NoButton):
                    return  # wait for the modeling tool to commit its topology edit
                show_fitted_radius(geometry.refresh_radial_source(
                    group, check_topology=source_state is None or state[0] != source_state[0]))
                source_state = state
                if self.status.property("failed"):
                    self._say("Editing source.")
            except (RuntimeError, ValueError) as error:
                self._say(str(error), failed=True)

        def finish_source_edit(*, refresh=True, select_group=True):
            uid = self.source_edit_group
            if not uid:
                return
            group = edit_group(uid)
            self.source_edit_timer.stop()
            try:
                if refresh and group:
                    show_fitted_radius(geometry.refresh_radial_source(group))
            finally:
                self.source_edit_group = None
                geometry.set_copy_edit_source()
                if group and select_group:
                    selection = om.MSelectionList()
                    selection.add(group)
                    om.MGlobal.setActiveSelectionList(selection)
                sync_source_button()

        def toggle_source_edit():
            nonlocal source_state
            if self.source_edit_group:
                finish_source_edit()
                return "Source hidden. Pattern updated."
            if self.copy_timer.isActive():
                self.copy_timer.stop()
                rebuild()
            groups = selected_groups()
            if len(groups) != 1:
                raise ValueError("Select a single radial pattern to edit its source.")
            group = groups[0]
            source = geometry.radial_edit_source(group)
            source_state = geometry.radial_source_state(group)
            self.source_edit_group = geometry._uuid(group)
            edited_groups.add(self.source_edit_group)
            geometry.set_copy_edit_source(source)
            selection = om.MSelectionList()
            selection.add(source)
            om.MGlobal.setActiveSelectionList(selection)
            self.source_edit_timer.start()
            sync_source_button()
            return "Editing source. Move vertices or add edges, then click Done."

        def sync_source_button():
            active = bool(self.source_edit_group)
            source_edit_button.setText("Done" if active else "Edit Source")
            groups = self.copy_groups
            eligible = False
            if len(groups) == 1 and cmds.objExists(groups[0]) and cmds.attributeQuery(
                    geometry.COPY_RECIPE, node=groups[0], exists=True):
                recipe = geometry.copy_recipe(groups[0])
                eligible = (geometry._radial_deforms(recipe.get("radial")) and not recipe.get("external")
                            and len(recipe["sources"]) == 1)
            source_edit_button.setEnabled(active or eligible)
            copy_form.setRowVisible(source_edit_button, active or eligible)

        self.source_edit_timer.timeout.connect(refresh_source)
        self.copy_finish_source = finish_source_edit

        def reset_source_edit(*_):
            finish_source_edit(refresh=False, select_group=False)
            edited_groups.clear()

        self.copy_undo_cbs.extend(om.MSceneMessage.addCallback(event, reset_source_edit)
                                  for event in (om.MSceneMessage.kBeforeNew, om.MSceneMessage.kBeforeOpen))

        def set_mixed(widget, is_mixed):
            if bool(widget.property("mixed")) != bool(is_mixed):
                widget.setProperty("mixed", bool(is_mixed))
                widget.style().unpolish(widget)
                widget.style().polish(widget)

        def live_rewrap():
            groups = [g for g in self.copy_groups if cmds.objExists(g)]
            if not groups or self.copy_rebuilding or self.copy_loading:
                return
            self.copy_rebuilding = True
            self.copy_last_follow = time.monotonic()
            try:
                for g in groups:
                    geometry.rewrap_copies(g)
            except (RuntimeError, ValueError):
                pass
            finally:
                self.copy_rebuilding = False

        def on_wrap_attr(msg, plug, *_):
            if self.copy_rebuilding or self.copy_loading or not (msg & om.MNodeMessage.kAttributeSet):
                return
            attr = plug.partialName(useLongNames=True, includeNodeName=False)
            if not attr.startswith(("translate", "rotate", "scale")):
                return
            if not self.copy_follow_timer.isActive():
                # Defer to next tick (0 ms) after Maya finishes setting all tx/ty/tz of this drag event
                delay = 0 if (time.monotonic() - self.copy_last_follow >= 0.016) else 16
                self.copy_follow_timer.start(delay)

        def watch_wrap_group():
            release_callbacks(self.copy_wrap_cbs, {})
            for g in self.copy_groups:
                if not g or not cmds.objExists(g) or not cmds.attributeQuery(geometry.COPY_RECIPE, node=g, exists=True):
                    continue
                rec = geometry.copy_recipe(g)
                if rec.get("wrap_mode", "Off") == "Off" or not rec.get("wrap_surface"):
                    continue
                try:
                    dag = assets.dag(g)
                except RuntimeError:
                    continue
                self.copy_wrap_cbs.append(om.MNodeMessage.addAttributeChangedCallback(dag.node(), on_wrap_attr))

        def build_patch(keys):
            """Extract only the edited parameter values for multi-group patching."""
            patch = {}
            for key in keys:
                if key == "mode":
                    patch["mode"] = mode.currentText()
                    if patch["mode"] == "Radial":
                        patch["count"] = radial_count.value() - 1
                elif key == "count":
                    patch["count"] = radial_count.value() - 1 if mode.currentText() == "Radial" else linear_count.value()
                elif isinstance(key, tuple):
                    vec_key, axis_i = key
                    if vec_key == "radial":
                        patch[key] = radial_value(axis_i)
                    else:
                        src_boxes = {"grid": copies, "translate": move, "rotate": turn, "jitter": scatter, "justify": justify}[vec_key]
                        patch[key] = src_boxes[axis_i].currentText() if vec_key == "justify" else src_boxes[axis_i].value()
                elif key == "scale":
                    patch["scale"] = scale.value()
                elif key == "seed":
                    patch["seed"] = seed.value()
                elif key == "pivot":
                    patch["pivot"] = pivot.currentText()
                elif key == "space":
                    patch["space"] = space.currentText()
                elif key == "wrap_mode":
                    patch["wrap_mode"] = wrap_mode.currentText()
                elif key == "wrap_offset":
                    patch["wrap_offset"] = wrap_offset.value()
                elif key == "wrap_surface":
                    patch["wrap_surface"] = self.copy_wrap_surface or ""
                elif key in ("instance", "accumulate", "spread_total", "center"):
                    box = {"instance": instance, "accumulate": accumulate, "spread_total": spread, "center": center}[key]
                    if box.checkState() != Q.Qt.CheckState.PartiallyChecked:
                        patch[key] = box.isChecked()
            return patch

        def run(group=None, single_wrap=False, groups=None):
            finish_source_edit()
            target = None
            self.copy_rebuilding = True
            try:
                if groups and len(groups) > 1:
                    patch = build_patch(self.copy_dirty)
                    self.copy_dirty.clear()
                    if not patch:
                        return ""
                    with assets.undo("Edit patterns"):
                        for g in groups:
                            geometry.apply_copy_patch(g, patch)
                        cmds.select(groups, replace=True)
                    watch_wrap_group()
                    return f"Updated {len(groups)} patterns."
                if not group:
                    picked = cmds.ls(selection=True, objectsOnly=True, long=True) or []
                    if single_wrap:
                        meshes = [p for p in picked if assets.shape_paths([p]) and p != self.copy_wrap_surface]
                        if not meshes:
                            raise ValueError("Select at least one mesh to wrap.")
                        if not self.copy_wrap_surface or not cmds.objExists(self.copy_wrap_surface):
                            raise ValueError("Set a Wrap Surface first.")
                        wmode = wrap_mode.currentText()
                        if wmode == "Off":
                            wmode = "Project"
                            self.copy_loading = True
                            try:
                                wrap_mode.setCurrentText(wmode)
                            finally:
                                self.copy_loading = False
                        self.copy_single_wrap = True
                        group = self.copy_group = self.last_copy_group = geometry.copy_transform(
                            assets.shape_paths(meshes), count=0, grid=None,
                            wrap_surface=self.copy_wrap_surface, wrap_mode=wmode, wrap_offset=wrap_offset.value())
                        self.copy_groups = [group]
                        watch_wrap_group()
                        return f"Wrapped {group.rsplit('|', 1)[-1]} onto {self.copy_wrap_surface.rsplit('|', 1)[-1]} ({wmode}). Use Slide to glide; Bake to finish."
                    self.copy_single_wrap = False
                    if pivot.currentText() == "Last" and len(picked) > 1:
                        target, picked = picked[-1], picked[:-1]
                    copy_vals = values()
                    # Brand-new Copy starts clean at the object's location (never secretly teleports to an old Wrap surface!)
                    copy_vals.update(wrap_surface="", wrap_mode="Off", wrap_offset=0.0)
                    group = self.copy_group = self.last_copy_group = geometry.copy_transform(
                        assets.shape_paths(picked), target=target, **copy_vals)
                    self.copy_groups = [group]
                    self.copy_loading = True
                    try:
                        wrap_mode.setCurrentText("Off")
                    finally:
                        self.copy_loading = False
                    recipe = geometry.copy_recipe(group)
                    sync_source_button()
                    fitted = show_fitted_radius(recipe)
                    watch_wrap_group()
                    if recipe.get("radial"):
                        return f"Arranged {recipe['count'] + 1} items per source." + fitted
                    return f"Copied into {len(geometry.group_copies(group))} objects in {group.rsplit('|', 1)[-1]}. Drag any piece to move the pattern; Bake to unlock."
                self.copy_dirty.clear()
                vals = values()
                if self.copy_single_wrap:
                    vals["count"], vals["grid"], vals["radial"] = 0, None, None
                geometry.copy_transform((), group=group, **vals)
                recipe = geometry.copy_recipe(group)
                sync_source_button()
                fitted = show_fitted_radius(recipe)
                self.last_copy_group = group
                watch_wrap_group()
                if recipe.get("radial"):
                    return f"Arranged {recipe['count'] + 1} items per source." + fitted
                n = len(geometry.group_copies(group))
                return f"Updated {group.rsplit('|', 1)[-1]}." if self.copy_single_wrap else f"Rebuilt {n} copies in {group.rsplit('|', 1)[-1]}."
            finally:
                self.copy_rebuilding = False

        def radial_value(key):
            box = radial[key]
            if isinstance(box, W.QCheckBox):
                return box.isChecked()
            return box.currentText() if isinstance(box, W.QComboBox) else box.value()

        def values():
            is_grid = mode.currentText() == "Grid"
            is_radial = mode.currentText() == "Radial"
            return dict(count=None if is_grid else radial_count.value() - 1 if is_radial else linear_count.value(),
                        radial={key: radial_value(key) for key in radial} if is_radial else None,
                        grid=[b.value() for b in copies] if is_grid else None,
                        translate=[b.value() for b in move],
                        rotate=[b.value() for b in turn], scale=scale.value(), jitter=[b.value() for b in scatter],
                        seed=seed.value(), pivot=pivot.currentText(), instance=instance.isChecked(),
                        accumulate=accumulate.isChecked(), justify=[row.currentText() for row in justify],
                        space=space.currentText(), spread_total=spread.isChecked(), center=center.isChecked(),
                        wrap_surface="" if is_radial else self.copy_wrap_surface or "",
                        wrap_mode="Off" if is_radial else wrap_mode.currentText(),
                        wrap_offset=wrap_offset.value())

        def selected_groups():
            return geometry.copy_groups(cmds.ls(selection=True, long=True) or [])

        def selected_group():
            groups = selected_groups()
            return groups[0] if groups else None

        def show_fitted_radius(recipe):
            fitted = recipe.get("fitted_radius")
            unit = cmds.currentUnit(query=True, linear=True)
            result = f" Fitted radius {fitted:.3f} {unit}." if fitted is not None else ""
            radial["radius"].setToolTip("Circle radius in scene units." + result)
            radial["auto_fit"].setToolTip("Calculate radius from the source length, Count, Angle and Gap." + result)
            for key in ("radius", "gap"):
                radial[key].setSuffix(" " + unit)
            return result

        def clear_all_mixed():
            for w in (mode, linear_count, radial_count, *radial.values(), *copies, *move, *turn, *scatter, scale, seed,
                      pivot, space, wrap_mode, wrap_offset, *justify):
                set_mixed(w, False)
            for chk in (instance, accumulate, spread, center, radial["auto_fit"]):
                chk.setTristate(False)

        def load(*_, force=False):
            """Promote child selection to its pattern group(s) and load single or multi-group recipes into the fields."""
            geometry.promote_copy_selection()
            groups = selected_groups()
            if groups == self.copy_groups and not force:
                return  # reloading during a drag would undo the values not yet applied
            self.copy_groups = groups
            self.copy_group = groups[0] if groups else None
            self.copy_dirty.clear()
            sync_source_button()
            if not groups:
                clear_all_mixed()
                watch_wrap_group()
                return
            self.last_copy_group = groups[0]
            recipes = [geometry._heal_copied_recipe(g, geometry.copy_recipe(g)) for g in groups]
            recipe = recipes[0]
            multi = len(recipes) > 1
            self.copy_loading = True
            try:
                clear_all_mixed()
                self.copy_single_wrap = (not multi and recipe.get("count") == 0 and recipe.get("grid") is None)
                modes = ["Radial" if r.get("radial") is not None else "Grid" if r.get("grid") is not None else "Linear" for r in recipes]
                mode.setCurrentText(modes[0])
                set_mixed(mode, len(set(modes)) > 1)
                if modes[0] == "Radial":
                    cnts = [r["count"] + 1 for r in recipes]
                    radial_count.setValue(cnts[0])
                    set_mixed(radial_count, len(set(cnts)) > 1)
                for key, box in radial.items():
                    vals_r = [(r.get("radial") or geometry.RADIAL_DEFAULTS).get(key, geometry.RADIAL_DEFAULTS[key]) for r in recipes]
                    if isinstance(box, W.QCheckBox):
                        box.setTristate(len(set(vals_r)) > 1)
                        box.setCheckState(Q.Qt.CheckState.PartiallyChecked if len(set(vals_r)) > 1 else
                                          Q.Qt.CheckState.Checked if vals_r[0] else Q.Qt.CheckState.Unchecked)
                    elif isinstance(box, W.QComboBox):
                        box.setCurrentText(vals_r[0])
                    else:
                        box.setValue(vals_r[0])
                    set_mixed(box, len(set(vals_r)) > 1)
                show_fitted_radius(recipe)
                if modes[0] == "Grid":
                    for i, box in enumerate(copies):
                        vals_i = [(r.get("grid") or [r["count"] + 1, 1, 1])[i] for r in recipes]
                        box.setValue(vals_i[0])
                        set_mixed(box, len(set(vals_i)) > 1)
                elif modes[0] == "Linear" and not self.copy_single_wrap:
                    cnts = [r["count"] for r in recipes]
                    linear_count.setValue(cnts[0])
                    set_mixed(linear_count, len(set(cnts)) > 1)
                for boxes, key, fallback in ((move, "translate", (0.0, 0.0, 0.0)),
                                             (turn, "rotate", (0.0, 0.0, 0.0)),
                                             (scatter, "jitter", (0.0, 0.0, 0.0))):
                    for i, box in enumerate(boxes):
                        vals_i = [round(r.get(key, fallback)[i], 6) for r in recipes]
                        box.setValue(vals_i[0])
                        set_mixed(box, len(set(vals_i)) > 1)
                for box, key, fallback in ((scale, "scale", 1.0), (seed, "seed", 0), (wrap_offset, "wrap_offset", 0.0)):
                    vals_k = [round(r.get(key, fallback), 6) if isinstance(fallback, float) else r.get(key, fallback) for r in recipes]
                    box.setValue(vals_k[0])
                    set_mixed(box, len(set(vals_k)) > 1)
                surfs = [r.get("wrap_surface") for r in recipes]
                found_surf = cmds.ls(surfs[0], long=True) if surfs[0] else []
                self.copy_wrap_surface = found_surf[0] if found_surf else None
                sync_surface_label(mixed=len(set(surfs)) > 1)
                wmodes = [r.get("wrap_mode", "Off") for r in recipes]
                wrap_mode.setCurrentText(wmodes[0])
                set_mixed(wrap_mode, len(set(wmodes)) > 1)
                for check, key in ((instance, "instance"), (accumulate, "accumulate"), (spread, "spread_total"),
                                   (center, "center")):
                    states = {bool(r.get(key, False)) for r in recipes}
                    if len(states) > 1:
                        check.setTristate(True)
                        check.setCheckState(Q.Qt.CheckState.PartiallyChecked)
                    else:
                        check.setTristate(False)
                        check.setChecked(next(iter(states)))
                for row, key in ((pivot, "pivot"), (space, "space")):
                    vals_r = [r.get(key) for r in recipes]
                    row.setCurrentText(vals_r[0])
                    set_mixed(row, len(set(vals_r)) > 1)
                for i, row in enumerate(justify):
                    vals_j = [r["justify"][i] for r in recipes]
                    row.setCurrentText(vals_j[0])
                    set_mixed(row, len(set(vals_j)) > 1)
            finally:
                self.copy_loading = False
            sync_radial()
            watch_wrap_group()

        def on_undo_redo(*_):
            # Cancel any pending timer immediately so it never overwrites the undone state or wipes Redo!
            self.copy_timer.stop()
            self.copy_follow_timer.stop()
            self.source_edit_timer.stop()
            if not self.copy_rebuilding and not self.copy_undo_timer.isActive():
                self.copy_undo_timer.start(0)

        def sync_after_undo():
            nonlocal source_state
            if self.copy_rebuilding:
                return
            self.copy_rebuilding = True
            try:
                groups = selected_groups() or [g for g in self.copy_groups if cmds.objExists(g)
                                               and cmds.attributeQuery(geometry.COPY_RECIPE, node=g, exists=True)]
                for g in groups:
                    if cmds.objExists(g) and cmds.attributeQuery(geometry.COPY_RECIPE, node=g, exists=True):
                        geometry.sync_copy_group(g)
                for uid in tuple(edited_groups):
                    group = edit_group(uid)
                    if group and geometry._radial_deforms(geometry.copy_recipe(group).get("radial")):
                        try:
                            geometry.refresh_radial_source(group)
                            if uid == self.source_edit_group:
                                source_state = geometry.radial_source_state(group)
                        except (RuntimeError, ValueError) as error:
                            self._say(str(error), failed=True)
                load(force=True)
            except (RuntimeError, ValueError):
                pass
            finally:
                self.copy_rebuilding = False
                if self.source_edit_group:
                    self.source_edit_timer.start()

        self.copy_undo_timer.timeout.connect(sync_after_undo)
        self.copy_undo_cbs.extend([
            om.MEventMessage.addEventCallback("Undo", on_undo_redo),
            om.MEventMessage.addEventCallback("Redo", on_undo_redo),
        ])

        def rebuild():
            groups = selected_groups()
            if groups and groups == self.copy_groups and all(cmds.objExists(g) for g in groups):
                if len(groups) > 1:
                    self._run(lambda: run(groups=groups))
                else:
                    self._run(lambda: run(groups[0]))
            elif groups and all(cmds.objExists(g) for g in groups):
                load()  # selected since the last refresh: show its values before editing it

        def adjust_key(key, widget=None):
            if self.copy_loading:
                return
            if widget is not None:
                set_mixed(widget, False)
                if isinstance(widget, W.QCheckBox) and widget.isTristate():
                    widget.setTristate(False)
            self.copy_dirty.add(key)
            if self.copy_dragging:
                if not self.copy_timer.isActive():
                    self.copy_timer.start(LIVE_DRAG_MS)
            else:
                self.copy_timer.start(LIVE_DELAY_MS)

        copy_fields = set((linear_count, radial_count, *radial.values(), *copies, scale, seed, *move, *turn, *scatter, wrap_offset))

        def drag_start(box):
            if box not in copy_fields:
                return
            groups = selected_groups()
            if groups and groups == self.copy_groups:
                self.copy_dragging = True
                if cmds.undoInfo(query=True, state=True):
                    cmds.undoInfo(openChunk=True, chunkName="Hard-Surface Toolkit: Copy and transform")
                    self.copy_drag_chunk = True

        def drag_end(box):
            if not self.copy_dragging:
                return
            self.copy_dragging = False
            try:
                if self.copy_timer.isActive():
                    self.copy_timer.stop()
                    rebuild()
            finally:
                if self.copy_drag_chunk:
                    self.copy_drag_chunk = False
                    cmds.undoInfo(closeChunk=True)

        self.ladder_hooks = getattr(self, "ladder_hooks", [])
        self.ladder_hooks.append((drag_start, drag_end))

        def wrap_selected():
            reject_radial_wrap()
            picked = cmds.ls(selection=True, objectsOnly=True, long=True) or []
            if not picked:
                raise ValueError("Select an object (or pattern) to wrap, optionally followed by the target surface last.")
            # 1-step Maya workflow: [object/pattern..., target_surface] -> last plain mesh becomes Surface automatically!
            if len(picked) >= 2 and assets.shape_paths([picked[-1]]) and geometry.copy_group([picked[-1]]) is None:
                self.copy_wrap_surface = picked[-1]
                sync_surface_label()
                picked = picked[:-1]
                cmds.select(picked, replace=True)
            groups = geometry.copy_groups(picked)
            if groups:
                if not self.copy_wrap_surface or not cmds.objExists(self.copy_wrap_surface):
                    raise ValueError("Set a Surface first, or Shift-select the target surface last and click Wrap.")
                wmode = wrap_mode.currentText()
                if wmode == "Off":
                    wmode = "Project"
                    self.copy_loading = True
                    try:
                        wrap_mode.setCurrentText(wmode)
                    finally:
                        self.copy_loading = False
                self.copy_groups = groups
                self.copy_group = self.last_copy_group = groups[0]
                if len(groups) > 1:
                    self.copy_dirty.update(("wrap_surface", "wrap_mode", "wrap_offset"))
                    return run(groups=groups)
                return run(groups[0])
            return run(None, single_wrap=True)

        def duplicate_pattern():
            finish_source_edit()
            groups = selected_groups()
            if not groups:
                raise ValueError("Select a copy group or one of its copies.")
            with assets.undo("Duplicate patterns"):
                made = [geometry.duplicate_copy_group(g) for g in groups]
                cmds.select(made, replace=True)
            self.copy_groups = made
            self.copy_group = self.last_copy_group = made[0]
            watch_wrap_group()
            if len(made) == 1:
                return f"Duplicated pattern into {made[0].rsplit('|', 1)[-1]}. Move or Slide it anywhere independently."
            return f"Duplicated {len(made)} patterns independently."

        def bake():
            finish_source_edit()
            groups = selected_groups()
            if not groups:
                raise ValueError("Select a copy group or one of its copies.")
            if slide_btn.isChecked():
                slide_btn.setChecked(False)
            release_callbacks(self.copy_wrap_cbs, {})
            self.copy_group = None
            self.copy_groups = []
            with assets.undo("Bake copies"):
                total = sum(geometry.bake_copies(g) for g in groups)
            clear_all_mixed()
            return f"Baked {total} copies: they are now plain unlocked objects."

        def sync_surface_label(mixed=False):
            name = self.copy_wrap_surface.rsplit("|", 1)[-1] if self.copy_wrap_surface else ""
            set_surface_btn.setText("Surface: (Mixed)" if mixed else (f"Surface: {name}" if name else "Set Surface"))
            has_surf = bool(self.copy_wrap_surface)
            clear_surface_btn.setEnabled(has_surf or mixed)
            slide_btn.setEnabled(has_surf and not mixed)
            if (not has_surf or mixed) and slide_btn.isChecked():
                slide_btn.setChecked(False)

        def toggle_slide(on):
            if on:
                if not self.copy_wrap_surface or not cmds.objExists(self.copy_wrap_surface):
                    slide_btn.setChecked(False)
                    return
                cmds.makeLive(self.copy_wrap_surface)
                alive = [g for g in self.copy_groups if cmds.objExists(g)]
                if alive:
                    cmds.select(alive, replace=True)
            else:
                cmds.makeLive(none=True)

        slide_btn = W.QPushButton("Slide")
        slide_btn.setCheckable(True)
        slide_btn.setToolTip("Make the Wrap surface Live in Maya so dragging the pattern group (W) glides locked directly on the surface.")
        slide_btn.toggled.connect(toggle_slide)
        self.destroyed.connect(lambda *_: slide_btn.isChecked() and cmds.makeLive(none=True))

        def reject_radial_wrap():
            groups = selected_groups()
            if mode.currentText() == "Radial" or any(geometry.copy_recipe(g).get("radial") is not None for g in groups):
                raise ValueError("Radial patterns cannot use Surface wrap. Choose Linear or Grid first.")

        def set_surface():
            reject_radial_wrap()
            picked = cmds.ls(selection=True, objectsOnly=True, long=True) or []
            picked_groups = geometry.copy_groups(picked)
            meshes = [p for p in picked if assets.shape_paths([p]) and geometry.copy_group([p]) is None]
            if not meshes:
                raise ValueError("Select a target mesh surface (not inside a copy group).")
            self.copy_wrap_surface = meshes[-1]
            sync_surface_label()
            surf_name = self.copy_wrap_surface.rsplit("|", 1)[-1]
            if picked_groups:
                if wrap_mode.currentText() == "Off":
                    self.copy_loading = True
                    try:
                        wrap_mode.setCurrentText("Project")
                    finally:
                        self.copy_loading = False
                self.copy_groups = picked_groups
                self.copy_group = self.last_copy_group = picked_groups[0]
                if len(picked_groups) > 1:
                    self.copy_dirty.update(("wrap_surface", "wrap_mode"))
                    run(groups=picked_groups)
                    return f"Wrapped {len(picked_groups)} patterns onto {surf_name}."
                run(picked_groups[0])
                return f"Wrapped {picked_groups[0].rsplit('|', 1)[-1]} onto {surf_name}."
            return f"Wrap surface set to {surf_name}. Select an object or pattern and click Wrap."

        def clear_surface():
            self.copy_wrap_surface = None
            sync_surface_label()
            self.copy_loading = True
            try:
                wrap_mode.setCurrentText("Off")
            finally:
                self.copy_loading = False
            groups = [g for g in self.copy_groups if cmds.objExists(g)]
            if len(groups) > 1:
                self.copy_dirty.update(("wrap_surface", "wrap_mode"))
                run(groups=groups)
            elif len(groups) == 1:
                run(groups[0])
            else:
                watch_wrap_group()
            return "Cleared wrap surface."

        set_surface_btn = self._button("Set Surface", set_surface,
                                       tooltip="Use the selected mesh as the Wrap surface (if pattern(s) are also selected, wraps them right away).")
        clear_surface_btn = self._button("Clear", clear_surface,
                                         tooltip="Remove the Wrap surface and restore the flat pattern(s).")
        sync_surface_label()

        def sync_radial(*_):
            active = mode.currentText() == "Radial"
            tangent = radial["orientation"].currentText() == "Tangent"
            for key in ("bend", "auto_fit"):
                radial[key].setEnabled(tangent)
            radial["gap"].setEnabled(tangent and radial["auto_fit"].isChecked())
            radial["radius"].setEnabled(not (tangent and radial["auto_fit"].isChecked()))
            deformed = active and (radial["twist"].value() != 0.0 or (tangent and radial["bend"].value() > 0.0))
            if deformed:
                instance.setChecked(False)
            instance.setEnabled(not deformed and (active or wrap_mode.currentText() != "Deform"))
            wrap_mode.setEnabled(not active)
            wrap_offset.setEnabled(not active and wrap_mode.currentText() != "Off")

        wrap_mode.currentTextChanged.connect(sync_radial)
        wrap_mode.currentTextChanged.connect(lambda *_: adjust_key("wrap_mode", wrap_mode))

        def sync_mode(value):
            active = value == "Radial"
            if active:
                self.copy_single_wrap = False
                if slide_btn.isChecked():
                    slide_btn.setChecked(False)
            wrap_card.setVisible(not active)
            linear_count.setVisible(value == "Linear")
            for box in copies:
                box.setVisible(value == "Grid")
            for row in linear_rows:
                copy_form.setRowVisible(row, not active)
            for row in radial_rows:
                copy_form.setRowVisible(row, active)
            sync_radial()

        mode.currentTextChanged.connect(sync_mode)
        mode.currentTextChanged.connect(lambda *_: adjust_key("mode", mode))
        radial_count.valueChanged.connect(lambda *_: adjust_key("count", radial_count))
        for key, box in radial.items():
            signal = box.clicked if isinstance(box, W.QCheckBox) else box.currentTextChanged if isinstance(box, W.QComboBox) else box.valueChanged
            signal.connect(lambda *_, k=key, b=box: adjust_key(("radial", k), b))
        for key in ("orientation", "auto_fit", "bend", "twist"):
            box = radial[key]
            signal = box.toggled if isinstance(box, W.QCheckBox) else box.currentTextChanged if isinstance(box, W.QComboBox) else box.valueChanged
            signal.connect(sync_radial)
        self.copy_timer.timeout.connect(rebuild)
        self.copy_follow_timer.timeout.connect(live_rewrap)
        self.assets.context_changed.connect(load)
        linear_count.valueChanged.connect(lambda *_: adjust_key("count", linear_count))
        scale.valueChanged.connect(lambda *_: adjust_key("scale", scale))
        seed.valueChanged.connect(lambda *_: adjust_key("seed", seed))
        wrap_offset.valueChanged.connect(lambda *_: adjust_key("wrap_offset", wrap_offset))
        for vec_key, boxes in (("grid", copies), ("translate", move), ("rotate", turn), ("jitter", scatter)):
            for i, box in enumerate(boxes):
                box.valueChanged.connect(lambda *_, k=(vec_key, i), b=box: adjust_key(k, b))
        for key, chk in (("instance", instance), ("accumulate", accumulate), ("spread_total", spread), ("center", center)):
            chk.clicked.connect(lambda *_, k=key, b=chk: adjust_key(k, b))
        space.currentTextChanged.connect(lambda *_: adjust_key("space", space))
        spread.toggled.connect(lambda value: accumulate.setEnabled(not value))  # Spread always accumulates
        accumulate.setEnabled(not spread.isChecked())
        self._section(form, "Copy and transform")
        form.addRow("Mode", mode)
        copy_form = form.form
        copies_row = copy_form.rowCount()
        form.addRow("Copies", self._row(linear_count, *copies))
        form.addRow("Space", self._row(space, instance))
        radial_rows = []
        for label, field in (("Count", radial_count), ("Axis", radial["axis"]), ("Length", radial["length_axis"]),
                             ("Orient", radial["orientation"]),
                             ("Radius", self._row(radial["radius"], radial["auto_fit"])),
                             ("Angle", radial["angle"]), ("Start", radial["start"]),
                             ("Bend", radial["bend"]), ("Twist", radial["twist"]), ("Gap", radial["gap"])):
            radial_rows.append(copy_form.rowCount())
            form.addRow(label, field)
        linear_rows = [copies_row, *range(copy_form.rowCount(), copy_form.rowCount() + 5)]
        form.addRow("Move", self._row(*move))
        form.addRow("Rotate", self._row(*turn))
        form.addRow("Scale", self._row(scale, accumulate))
        form.addRow("Scatter", self._row(*scatter))
        form.addRow("Seed", self._row(seed, spread, center))
        form.addRow("Pivot", pivot)
        justify = self._justify_row(form, "copyJustify", "Bounds point the copies turn and scale around.")

        def bounds_only(source):
            for row in justify:
                row.setEnabled(source == "Bounds")

        bounds_only(pivot.currentText())
        pivot.currentTextChanged.connect(bounds_only)
        pivot.currentTextChanged.connect(lambda *_: adjust_key("pivot", pivot))
        for i, row in enumerate(justify):
            row.currentTextChanged.connect(lambda *_, k=("justify", i), r=row: adjust_key(k, r))
        form.addRow("", self._row(
            self._button("Copy", lambda: run(), primary=True,
                         tooltip="Copy the selected objects into a procedural pattern group; drag any piece to move the whole pattern, "
                                 "edit values to rebuild, or Bake to unlock as plain objects."),
            self._button("Duplicate", duplicate_pattern,
                         tooltip="Duplicate the selected pattern into an independent live copy with all Wrap/Scatter settings."),
            self._button("Bake", bake, tooltip="Unlock the pattern group and keep its copies as plain objects.")))
        source_edit_button = self._button("Edit Source", toggle_source_edit,
                                          tooltip="Edit the original mesh and update this radial pattern live.")
        form.addRow("", source_edit_button)
        self._section(form, "Surface wrap")
        wrap_card = form.frames[-1]
        form.addRow("Wrap", self._row(wrap_mode, wrap_offset))
        form.addRow("Surface", self._row(set_surface_btn, slide_btn, clear_surface_btn))
        form.addRow("", self._row(
            self._button("Wrap", wrap_selected, primary=True,
                         tooltip="Wrap the selected mesh(es) or Copy pattern onto the chosen Surface (supports single objects and patterns)."),
            self._button("Bake", bake, tooltip="Bake the wrapped object or pattern into plain unlocked meshes.")))
        show_fitted_radius({})
        sync_mode(mode.currentText())
        load()  # sync if a pattern group is already selected on open/reload
        sync_source_button()

    def _bevel_values(self):
        return self.bevel_width.value(), self.bevel_segments.value(), self.bevel_depth.value()

    def _sync_bevel_unit(self):
        """Show the stored lengths (cm) in the current scene unit without editing a bevel or extrude."""
        for name, key, fallback in (("bevel_width", "bevelWidthCm", geometry.BEVEL_WIDTH_DEFAULT_CM),
                                    ("extrude_thickness", "extrudeThicknessCm", geometry.EXTRUDE_THICKNESS_DEFAULT_CM)):
            box = getattr(self, name, None)
            if box is None:
                continue
            blocker = Q.QSignalBlocker(box)
            box.setSuffix(" " + cmds.currentUnit(query=True, linear=True))
            box.setValue(geometry.scene_units(self.settings.value(key, fallback, type=float)))
            del blocker

    def _check_topology(self):
        paths = self._paths()
        found = geometry.diagnose(paths)
        self._show_issues(found)
        errors = sum(severity == "Error" for _, severity, _ in found)
        return f"Checked {len(paths)} meshes: {len(found)} issue kinds, {errors} errors." if found \
            else f"Checked {len(paths)} meshes: no issues."

    def _show_issues(self, found):
        rows = [(issue, severity, f"{geometry.component_count(items):,}") for issue, severity, items in found] \
            if found else [("Not checked" if found is None else "No issues found", "–", "–")]
        self.issue_components = [items for _, _, items in found or ()]
        self.issues.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                item = W.QTableWidgetItem(value)
                if column == 1 and value in SEVERITY_COLORS:
                    item.setForeground(G.QColor(COLORS[SEVERITY_COLORS[value]]))
                if column == 2:
                    item.setTextAlignment(Q.Qt.AlignmentFlag.AlignRight | Q.Qt.AlignmentFlag.AlignVCenter)
                self.issues.setItem(row, column, item)
        self.issues.setFixedHeight(ROW_HEIGHT * (min(len(rows), ISSUE_ROWS) + 1) + 2)

    def _select_issue(self, row):
        if row >= len(self.issue_components):
            return "Run Check first."
        cmds.select(self.issue_components[row], replace=True)
        return f"Selected {self.issues.item(row, 2).text()} {self.issues.item(row, 0).text().lower()}."

    def _review(self, paths, allow_fix=True):
        """Topology check before a send: (go on, status). Chosen fixes run on the source mesh first."""
        found = geometry.diagnose(paths)
        self._show_issues(found)
        if not found:
            return True, "Checked: no issues."
        lines = [f"{severity}: {issue}: {geometry.component_count(items):,}" for issue, severity, items in found]
        fixable = [issue for issue, _, _ in found if allow_fix and issue in geometry.FIXABLE]
        box = W.QMessageBox(self)
        box.setWindowTitle("Check before send")
        box.setText("\n".join(lines))
        box.setInformativeText((f"Fix will repair {', '.join(fixable).lower()} on the scene mesh (one Undo). " if fixable else "")
                               + "Select shows the affected components.")
        fix = box.addButton("Fix and Send", W.QMessageBox.ButtonRole.AcceptRole) if fixable else None
        send = box.addButton("Send as is", W.QMessageBox.ButtonRole.DestructiveRole)
        select = box.addButton("Select", W.QMessageBox.ButtonRole.ActionRole)
        box.addButton(W.QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(fix or select)
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        if clicked is select:
            cmds.select([c for _, _, items in found for c in items], replace=True)
            return False, "Selected the problem components."
        if clicked is fix:
            fixed = geometry.fix_issues(paths, fixable)
            self._show_issues(geometry.diagnose(paths))
            return True, "Fixed " + ", ".join(f"{count} {issue.lower()}" for issue, count in fixed.items()) + ". Undo to revert."
        return clicked is send, "Sent with known issues." if clicked is send else "Canceled."

    def _goz_send(self, active=False):
        picked = cmds.ls(selection=True, objectsOnly=True, long=True) or []
        skipped = [n.rsplit("|", 1)[-1] for n in picked if not assets.shape_paths([n])]
        regular, patterns = bridge.goz_targets(self._paths())
        go, checked = self._review([*regular, *(p for meshes in patterns.values() for p in meshes)], allow_fix=not patterns)
        if not go:
            return checked
        message = bridge.goz_send(self._paths(), active=active, **self._goz_options())
        message = (checked + " " if checked.startswith("Fixed") else "") + message
        return message + (". Skipped, not polygon meshes: " + ", ".join(skipped) if skipped else "")

    def _goz_options(self):
        return {key: box.isChecked() for key, box in self.goz_checks.items()}

    def _bridge(self):
        page, form = self._form()
        if (bridge.GOZ_ROOT / "GoZBrush").is_dir():
            bridge.goz_listen()
        self._section(form, "GoZ")
        bridge.zbrush_plugin_install()  # Idempotent: a fresh machine gets Zplugin > HST Bridge on the next ZBrush start.
        more = W.QPushButton("More")
        more.setAccessibleName("More GoZ actions")
        more.setProperty("menuButton", True)
        menu = W.QMenu(more)
        menu.setToolTipsVisible(True)
        for label, operation, tip in (
                ("Send as New", lambda: self._goz_send(active=True),
                 "GoZ fallback only: send selected meshes as new subtools into the tool open in ZBrush, ignoring the tool "
                 "they were linked to. HST Bridge always works in the open tool."),
                ("Receive Returned", bridge.goz_receive,
                 "Import what ZBrush returned, if the automatic update did not run (for example another Maya held the port)."),
                ("Reinstall ZBrush Plugin", bridge.zbrush_plugin_install,
                 "Add HST Bridge to ZBrush again (Zplugin > HST Bridge). Takes effect after ZBrush restarts.")):
            action = menu.addAction(label)
            action.setToolTip(tip)
            action.triggered.connect(lambda _=False, operation=operation: self._run(operation))
        more.setMenu(menu)
        form.addRow("Send", self._row(
            self._button("Mesh", self._goz_send, primary=True,
                         tooltip="Send selected meshes. HST Bridge in the open ZBrush updates the subtool with the same name "
                                 "in the open tool or adds a new one; without it GoZ is used. Each live copy pattern sends its "
                                 "visible meshes as one SubTool and returns as a separate mesh beside the pattern."),
            self._button("Faces", lambda: bridge.goz_send_piece(**self._goz_options()),
                         tooltip="Send selected faces as a piece. It returns as a new object."),
            more))
        self.goz_checks = {}
        for key, label, tip in (
                ("merge", "Merge vertices", "Weld coincident vertices on the sent copy. Open seams split when ZBrush subdivides."),
                ("triangulate", "Triangulate", "Triangulate the sent copy. ZBrush subdivides quads more cleanly; use for DynaMesh or decimated targets.")):
            box = W.QCheckBox(label)
            box.setToolTip(tip + " Changed topology returns as a full replace: hard edges must be set again.")
            box.setChecked(self.settings.value("goz_" + key, False, type=bool))
            box.toggled.connect(lambda value, key=key: self.settings.setValue("goz_" + key, value))
            self.goz_checks[key] = box
        form.addRow("Prepare", self._row(self.goz_checks["merge"], self.goz_checks["triangulate"]))
        zbrush_state = W.QLabel(bridge.zbrush_status())
        zbrush_state.setObjectName("hstSecondary")

        def check_zbrush():
            zbrush_state.setText(bridge.zbrush_status(check=True))
            return "ZBrush: " + zbrush_state.text()

        form.addRow("ZBrush", self._row(zbrush_state, self._button(
            "Check", check_zbrush, tooltip="Ask HST Bridge in the open ZBrush to answer. Nothing is sent.")))
        self._section(form, "FBX / OBJ exchange")
        role = self._combo(assets.ROLES, "bridgeRole")
        file_format = self._combo(("FBX", "OBJ"), "bridgeFormat")
        directory = W.QLineEdit(self.settings.value("bridgeDirectory", ""))
        directory.setPlaceholderText("Exchange folder")
        directory.editingFinished.connect(lambda: self.settings.setValue("bridgeDirectory", directory.text()))

        def browse():
            folder = W.QFileDialog.getExistingDirectory(self, "Exchange Folder", directory.text())
            if folder:
                directory.setText(folder)
                self.settings.setValue("bridgeDirectory", folder)
            return folder or "Canceled"

        def destination():
            value = directory.text().strip()
            if not value:
                raise ValueError("Choose an exchange folder.")
            self.settings.setValue("bridgeDirectory", value)
            return value

        def receive():
            manifest, _ = W.QFileDialog.getOpenFileName(self, "Export Manifest", destination(), "JSON (*.json)")
            if not manifest:
                return "Canceled"
            folder = str(Path(manifest).parent)
            if len(json.loads(Path(manifest).read_text(encoding="utf-8")).get("assets", [])) > 1:
                path = W.QFileDialog.getExistingDirectory(self, "Folder With Returned Meshes", folder)
            else:
                path, _ = W.QFileDialog.getOpenFileName(self, "Returned Mesh", folder, "Meshes (*.fbx *.obj)")
            if not path:
                return "Canceled"
            result = bridge.receive(manifest, path, role.currentText())
            return self._log("Import", result, Path(manifest).parent)

        def options():
            return file_format.currentText(), self.exchange_triangulate.isChecked()

        def export():
            paths, (kind, tri) = self._paths(), options()
            if not self._preflight(paths, tri):
                return "Export canceled by preflight."
            manifest = bridge.send(paths, destination(), role.currentText(), kind, tri)
            return self._log("Export", f"Exported {len(paths)} {role.currentText()} meshes as {kind}: {manifest}",
                             Path(manifest).parent)

        def bake():
            paths, (kind, tri) = self._paths(), options()
            if not self._preflight(paths, tri):
                return "Bake export canceled by preflight."
            return self._log("Bake", bridge.bake(paths, destination(), kind, tri), destination())

        form.addRow("Folder", self._row(directory, self._button("Browse", browse)))
        form.addRow("Asset Role", self._row(role, self._button(
            "Assign", lambda: bridge.tag(self._paths(), role.currentText()),
            tooltip="Assign the role to the selected meshes. Existing asset IDs stay.")))
        self.exchange_triangulate = W.QCheckBox("Triangulate")
        self.exchange_triangulate.setToolTip("Triangulate the exported copy so bakers and engines share one tangent basis. The scene mesh is unchanged.")
        self.exchange_triangulate.setChecked(self.settings.value("exchangeTriangulate", False, type=bool))
        self.exchange_triangulate.toggled.connect(lambda value: self.settings.setValue("exchangeTriangulate", value))
        form.addRow("Format", self._row(file_format, self.exchange_triangulate))
        form.addRow("Exchange", self._row(self._button(
            "Export", export, tooltip="Preflight, then export world-space copies with a version manifest."),
            self._button("Import", receive)))
        self._section(form, "Bake and high poly")
        form.addRow("Bake", self._button("Export Bake Set", bake,
            tooltip="Preflight, then export HP and LP with a shared asset ID, plus CAGE when it is selected."))
        form.addRow("High Poly", self._button("Toggle HP Visibility", lambda: bridge.toggle_hp(self._paths())))
        self._section(form, "History", collapsed=True)
        self.history = W.QListWidget()
        self.history.setAccessibleName("Bridge history")
        self.history.setToolTip("Double-click to open the folder of an operation.")
        self.history.setFixedHeight(ROW_HEIGHT * HISTORY_ROWS + 2)
        self.history.itemDoubleClicked.connect(lambda item: self._run(lambda: self._open_folder(item)))
        form.addRow(self.history)
        self._load_history()
        self.tabs.currentChanged.connect(
            lambda *_: zbrush_state.setText(bridge.zbrush_status()) if self.tabs.currentWidget() is page else None)
        return page

    def _history_path(self):
        return Path(self.settings.fileName()).parent / HISTORY_FILE

    def _history_item(self, entry):
        item = W.QListWidgetItem(f"{entry['time'][11:16]}  {entry['operation']}  {entry['summary']}")
        item.setToolTip(f"{entry['time']}\n{entry['summary']}\n{entry['folder']}")
        item.setData(Q.Qt.ItemDataRole.UserRole, entry["folder"])
        return item

    def _load_history(self):
        path = self._history_path()
        lines = path.read_text(encoding="utf-8").splitlines()[-HISTORY_KEEP:] if path.is_file() else []
        for line in reversed(lines):
            self.history.addItem(self._history_item(json.loads(line)))

    def _log(self, operation, summary, folder):
        """Record a Bridge operation on disk and in the list; returns the summary for the status row."""
        entry = {"time": datetime.now().isoformat(timespec="seconds"), "operation": operation,
                 "summary": str(summary), "folder": str(folder)}
        path = self._history_path()
        lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
        path.write_text("\n".join([*lines[-(HISTORY_KEEP - 1):], json.dumps(entry)]) + "\n", encoding="utf-8")
        self.history.insertItem(0, self._history_item(entry))
        return summary

    def _open_folder(self, item):
        folder = item.data(Q.Qt.ItemDataRole.UserRole)
        if not Path(folder).is_dir():
            raise OSError(f"Folder no longer exists: {folder}")
        os.startfile(folder)
        return f"Opened {folder}"

    def _preflight(self, paths, triangulate):
        """Errors block with a report; warnings ask once. Clean selections pass without a dialog."""
        found = bridge.preflight(paths, triangulate)
        if not found:
            return True
        lines = [f"{severity}: {message}: " + ", ".join(path.rsplit("|", 1)[-1] for path in items)
                 for severity, message, items in found]
        if any(severity == "Error" for severity, _, _ in found):
            self._report("Preflight", "Export blocked. Fix these errors and export again.\n\n" + "\n".join(lines))
            return False
        return self._confirm("Preflight", "\n".join(lines) + "\n\nExport anyway?")


class _AxisResult(W.QPushButton):
    """Click-to-copy result. An "x × y × z" reading shows each value in its axis color; text() stays plain."""

    def __init__(self, text, copy):
        super().__init__(objectName="hstResult")
        self.label = W.QLabel(self)
        self.label.setAttribute(Q.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        box = W.QHBoxLayout(self)
        box.setContentsMargins(GAP + SMALL_GAP, 0, GAP + SMALL_GAP, 0)  # the QPushButton text inset in theme.py
        box.addWidget(self.label)
        self.clicked.connect(copy)
        self.setText(text)

    def text(self):
        return self.plain

    def setText(self, text):
        self.plain = text
        self.setAccessibleDescription(text)
        self._render()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == Q.QEvent.Type.EnabledChange:
            self._render()  # disabled text takes the disabled color, not the axis colors

    def _render(self):
        parts = self.plain.split(" × ")
        if len(parts) == 3 and self.isEnabled():
            self.label.setText(" × ".join(f'<span style="color:{AXIS_COLORS[a]}">{html.escape(v)}</span>' for a, v in zip(XYZ, parts)))
        else:
            self.label.setText(html.escape(self.plain))


class _Segmented(W.QFrame):
    """Segmented pill with the QComboBox text API (currentText, setCurrentText, currentTextChanged).
    icons: glyph-only options (value in the tooltip); skip: value reported when a click clears the selection."""
    currentTextChanged = Q.Signal(str)

    def __init__(self, values, current, *, icons=False, skip=None, tooltip="", axis=None):
        super().__init__(objectName="hstSegment")
        self.skip = skip
        inset = SMALL_GAP // 2 if icons else TAB_INSET
        box = W.QHBoxLayout(self)
        box.setContentsMargins(inset, inset, inset, inset)
        box.setSpacing(0)
        self.buttons = []
        for value in values:
            button = W.QPushButton("" if icons else value, checkable=True)
            button.setProperty("value", value)
            button.setProperty("axis", axis or (value if value in XYZ else None))  # axis-colored thumb
            button.setCursor(Q.Qt.CursorShape.PointingHandCursor)
            button.setMinimumWidth(TARGET if icons else 0)
            if icons:
                icon = G.QIcon(justify_icon(value))
                icon.addFile(justify_icon(value, on=True), state=G.QIcon.State.On)
                button.setIcon(icon)
                button.setIconSize(Q.QSize(ICON, ICON))
                button.setProperty("iconOnly", True)
                button.setToolTip(tooltip.format(value=value))
                button.setAccessibleName(tooltip.format(value=value).split(".")[0])
            button.clicked.connect(lambda *_, b=button: self.setCurrentText(b.property("value") if b.isChecked() else self.skip))
            box.addWidget(button, 1)
            self.buttons.append(button)
        self.value = None
        self.setCurrentText(current if current in values or current == skip else values[len(values) // 2])
        if not icons:
            self.setToolTip(tooltip)

    def currentText(self):
        return self.value

    def setCurrentText(self, value):
        if value is None:  # a click on the selected option without skip keeps it
            value = self.value
        for button in self.buttons:
            button.setChecked(button.property("value") == value)
        if value != self.value:
            self.value = value
            self.currentTextChanged.emit(value)


_SIGNALS = ((W.QComboBox, "currentTextChanged"), (W.QAbstractButton, "toggled"), (W.QAbstractSpinBox, "valueChanged"))


def _default(widget, value):
    """Record the value the row reset arrow restores."""
    widget.setProperty("hstDefault", value)
    return widget


def _changed(widget):
    default = widget.property("hstDefault")
    if isinstance(widget, W.QComboBox):
        return widget.currentText() != default
    if isinstance(widget, W.QAbstractButton):
        return widget.isChecked() != default
    tolerance = 10 ** -widget.decimals() / 2 if isinstance(widget, W.QDoubleSpinBox) else 0
    return abs(widget.value() - default) > tolerance


def _restore(widget):
    default = widget.property("hstDefault")
    if isinstance(widget, W.QComboBox):
        widget.setCurrentText(default)
    elif isinstance(widget, W.QAbstractButton):
        widget.setChecked(default)
    else:
        widget.setValue(default)


def _with_reset(field, tracked):
    """Unreal-style reset: field plus an arrow that restores every tracked default in it."""
    container = W.QWidget()
    box = W.QHBoxLayout(container)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(GAP // 2)
    box.addWidget(field, 1)
    button = W.QToolButton(objectName="hstReset", toolTip="Reset to default")
    button.setIcon(G.QIcon(f"{ICONS}/reset.svg"))
    button.setFixedSize(RESET, CONTROL)
    button.setCursor(Q.Qt.CursorShape.PointingHandCursor)
    policy = button.sizePolicy()
    policy.setRetainSizeWhenHidden(True)  # the row keeps its width when the arrow hides
    button.setSizePolicy(policy)
    box.addWidget(button)

    def refresh(*_):
        button.setVisible(any(_changed(w) for w in tracked))

    button.clicked.connect(lambda: [_restore(w) for w in tracked])
    for widget in tracked:
        getattr(widget, next(name for kind, name in _SIGNALS if isinstance(widget, kind))).connect(refresh)
    refresh()
    return container


class _ModelOverlay(W.QWidget):
    """Separate composited window over the Maya viewport."""

    def __init__(self, owner, name):
        view = omui.M3dView.active3dView()
        pointer = view.widget()
        if not pointer:
            raise RuntimeError("Open a model viewport to see the preview.")
        flags = (Q.Qt.WindowType.Tool | Q.Qt.WindowType.FramelessWindowHint
                 | Q.Qt.WindowType.WindowTransparentForInput | Q.Qt.WindowType.WindowDoesNotAcceptFocus)
        super().__init__(wrapInstance(int(pointer), W.QWidget), flags)
        self.setObjectName(name)
        self.setAttribute(Q.Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Q.Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Q.Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.view = view
        self.lines = (), ()
        self.projected = (), ()
        self.markers = self.projected_markers = ()
        owner.destroyed.connect(self.deleteLater)

    def positions(self, plan, percent):
        _, pairs, edges = plan.rows
        moved = plan.positions(percent)
        self.lines = (tuple((plan.original[pairs[a]], plan.original[pairs[b]]) for a, b in edges),
                      tuple((moved[a], moved[b]) for a, b in edges))
        self.sync()

    def points(self, markers):
        self.markers = tuple(markers)
        self.sync()

    def sync(self):
        parent = self.parentWidget()
        if not parent.isVisible() or W.QApplication.applicationState() != Q.Qt.ApplicationState.ApplicationActive:
            self.hide()
            return
        rect = Q.QRect(parent.mapToGlobal(Q.QPoint()), parent.size())
        if self.geometry() != rect:
            self.setGeometry(rect)
        width, height = self.view.portWidth(), self.view.portHeight()
        if not width or not height:
            self.hide()
            return
        sx, sy = self.width() / width, self.height() / height

        def project(point):
            x, y, visible = self.view.worldToView(point)
            return Q.QPointF(x * sx, (height - y - 1) * sy) if visible else None

        lines = tuple(tuple(Q.QLineF(a, b) for start, end in segments
                            if (a := project(start)) is not None and (b := project(end)) is not None)
                      for segments in self.lines)
        markers = tuple(pos for point in self.markers if (pos := project(point)) is not None)
        if lines != self.projected or markers != self.projected_markers:
            self.projected = lines
            self.projected_markers = markers
            self.update()
        if self.isHidden():
            self.show()
            self.raise_()

    def paintEvent(self, event):
        painter = G.QPainter(self)
        self.paint_frame(painter, event.rect())

    def paint_frame(self, painter, rect):
        painter.setCompositionMode(G.QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(rect, Q.Qt.GlobalColor.transparent)
        painter.setCompositionMode(G.QPainter.CompositionMode.CompositionMode_SourceOver)
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        for lines, color, style in zip(self.projected, (COLORS["primary_text"], COLORS["axis_z"]),
                                       (Q.Qt.PenStyle.DashLine, Q.Qt.PenStyle.SolidLine), strict=True):
            if lines:
                painter.setPen(G.QPen(G.QColor(COLORS["line"]), STRIP_HALO, style))
                painter.drawLines(lines)
                painter.setPen(G.QPen(G.QColor(color), STRIP_STROKE, style))
                painter.drawLines(lines)
        if self.projected_markers:
            for color, width in (("line", STRIP_HALO * 2), ("axis_z", STRIP_HALO)):
                pen = G.QPen(G.QColor(COLORS[color]))
                pen.setWidth(width)
                pen.setCapStyle(Q.Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                painter.drawPoints(self.projected_markers)


class _Cards(W.QWidget):
    """Section cards in responsive columns: one per CARD_COLUMN_MIN of width, up to CARD_COLUMNS_MAX,
    each at most CARD_MAX_WIDTH, the grid at most PAGE_MAX_WIDTH and centered. Cards keep reading order top to bottom, left to right.
    addRow() fills the latest card's two-column form."""

    def __init__(self):
        super().__init__()
        self.setAttribute(Q.Qt.WidgetAttribute.WA_StyledBackground)
        self.row = W.QHBoxLayout(self)
        # Equal visible side gaps: the right one includes the always-reserved scroll bar gutter.
        self.row.setContentsMargins(PAGE_PAD, PAGE_PAD, PAGE_PAD - SCROLLBAR, PAGE_PAD)
        self.row.setSpacing(GAP)
        self.frames = []
        self.columns = []
        self.form = None
        self.forms = []

    def align_labels(self):
        """One label column per page: every card's controls start at the same x."""
        labels = [form.itemAt(row, W.QFormLayout.ItemRole.LabelRole) for form in self.forms for row in range(form.rowCount())]
        labels = [item.widget() for item in labels if item and item.widget()]
        width = max((label.sizeHint().width() for label in labels), default=0)
        for label in labels:
            label.setMinimumWidth(width)

    def card(self, header):
        frame = W.QFrame()
        frame.setObjectName("hstCard")
        frame.setSizePolicy(W.QSizePolicy.Policy.Preferred, W.QSizePolicy.Policy.Maximum)  # cards hug content; columns end in a stretch
        outer = W.QVBoxLayout(frame)
        outer.setContentsMargins(CARD_PAD, CARD_PAD // 2, CARD_PAD, CARD_PAD)
        outer.setSpacing(CARD_PAD // 2)
        outer.addWidget(header)
        body = W.QWidget()
        self.form = W.QFormLayout(body)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setSpacing(GAP)
        self.form.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.form.setRowWrapPolicy(W.QFormLayout.RowWrapPolicy.WrapLongRows)
        self.forms.append(self.form)
        outer.addWidget(body)
        self.frames.append(frame)
        self._flow(1 if not self.columns else len(self.columns), force=True)
        return body

    def addRow(self, *args):
        """Rows whose fields have a default get one reset arrow at the end, shown only while a field differs."""
        if len(args) == 2 and isinstance(args[1], W.QWidget):
            tracked = [w for w in (args[1], *args[1].findChildren(W.QWidget)) if w.property("hstDefault") is not None]
            if isinstance(args[0], str) and args[0]:
                inputs = [w for w in (args[1], *args[1].findChildren(W.QWidget))
                          if isinstance(w, (W.QComboBox, W.QAbstractSpinBox, W.QLineEdit)) and not w.accessibleName()
                          and not isinstance(w.parentWidget(), (W.QAbstractSpinBox, W.QComboBox))]
                for index, widget in enumerate(inputs):  # screen readers announce the row label with the field
                    widget.setAccessibleName(args[0] if len(inputs) == 1 else
                                             f"{args[0]} {XYZ[index] if len(inputs) == 3 else index + 1}")
            if tracked:
                args = (args[0], _with_reset(args[1], tracked))
        self.form.addRow(*args)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._flow(max(1, min(CARD_COLUMNS_MAX, len(self.frames), min(event.size().width(), PAGE_MAX_WIDTH) // CARD_COLUMN_MIN)))

    def _flow(self, count, force=False):
        """Split cards into count contiguous columns of similar height."""
        if count == len(self.columns) and not force:
            return
        heights = [frame.sizeHint().height() for frame in self.frames]
        target, groups, total = sum(heights) / count, [[]], 0
        for frame, height in zip(self.frames, heights):
            if groups[-1] and total + height / 2 > target * len(groups) and len(groups) < count:
                groups.append([])
            groups[-1].append(frame)
            total += height
        while self.row.count():
            self.row.takeAt(0)  # stretches and old columns; frames move to the new columns below
        for column in self.columns:
            column.deleteLater()
        self.columns = []
        self.row.addStretch()
        for group in groups:
            column = W.QWidget()
            column.setMaximumWidth(min(CARD_MAX_WIDTH, (PAGE_MAX_WIDTH - GAP * (count + 1)) // count))
            stack = W.QVBoxLayout(column)
            stack.setContentsMargins(0, 0, 0, 0)
            stack.setSpacing(GAP)
            for frame in group:
                stack.addWidget(frame)
            stack.addStretch()
            self.row.addWidget(column, 1)
            self.columns.append(column)
        self.row.addStretch()
