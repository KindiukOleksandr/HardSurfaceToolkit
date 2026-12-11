"""Dock content and toolkit actions."""

from datetime import datetime
import html
import json
import os
from pathlib import Path
import traceback

from maya import cmds
from PySide6 import QtCore as Q, QtGui as G, QtWidgets as W

from . import assets, bridge, geometry, normals, units
from maya.api import OpenMaya as om

from .table import AssetsPage, release_callbacks
from .tools import ToolsPage
from .theme import AXIS_COLORS, COLORS, PAGE_PAD, SCROLLBAR, ISSUE_ROWS, ROW_HEIGHT, CONTEXT_STRETCH, STATUS_STRETCH, DOCK_HEIGHT, DOCK_WIDTH, CARD_COLUMN_MIN, CARD_COLUMNS_MAX, CARD_MAX_WIDTH, CARD_PAD, CONTROL, GAP, ICON, SMALL_GAP, TAB_INSET, TARGET, justify_icon, ICONS, PAGE_MAX_WIDTH, MIN_WIDTH, RESET, VECTOR_FIELD, stylesheet
from .ladder import ValueLadder


UNITS = ("in", "cm", "mm")
AXES = ("x", "y", "z")
XYZ = tuple(axis.upper() for axis in AXES)
DESTRUCTIVE = {"Delete History", "Freeze Transforms", "Reset Transforms"}
SPACES = ("World", "Local")
LIVE_DELAY_MS = 150      # live size recomputes this long after the last edit or drag step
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
        self.ladder = ValueLadder(self)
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
        self.context = W.QLabel()
        self.context.setObjectName("hstContext")
        self.context.setAccessibleName("Selection and scene unit")
        self.context.setAlignment(Q.Qt.AlignmentFlag.AlignRight | Q.Qt.AlignmentFlag.AlignVCenter)
        self.context.setSizePolicy(W.QSizePolicy.Policy.Ignored, W.QSizePolicy.Policy.Preferred)
        self.assets.context_changed.connect(self.context.setText)
        self.assets.context_changed.connect(self.context.setToolTip)
        status = W.QHBoxLayout()
        status.setSpacing(0)
        status.addWidget(self.status, STATUS_STRETCH)
        status.addWidget(self.context, CONTEXT_STRETCH)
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

        def bevel():
            self.bevel_nodes = geometry.bevel(*self._bevel_values())
            return f"Beveled with {', '.join(self.bevel_nodes)}. Change width, segments or depth to adjust it."

        profile.currentTextChanged.connect(pick_profile)
        for box in (self.bevel_width, self.bevel_segments, self.bevel_depth):
            box.valueChanged.connect(adjust)
        self._section(form, "Edges")
        form.addRow("Bevel", self._row(profile, self._button(
            "Bevel", bevel, primary=True, tooltip="Bevel the selected edges. Later edits adjust this bevel while its mesh is selected.")))
        form.addRow("Width", self.bevel_width)
        form.addRow("Segments", self.bevel_segments)
        form.addRow("Depth", self.bevel_depth)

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
        form.addRow("Repair", self._row(self._button(
            "Fix", fix, tooltip="Split n-gons into quad strips and collapse zero-length edges: within the selected components, or on whole selected meshes."), self._button(
            "Fill Holes", lambda: f"Capped {geometry.fill_holes(self._paths())} holes with quads. Undo to revert.",
            tooltip="Cap holes touching the selected edges, vertices or faces, or every hole of whole selected meshes, with quad strips.")))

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
        """Houdini-style Copy and Transform; edits rebuild the last copies while their sources stay selected."""
        count = W.QSpinBox(minimum=geometry.COPY_COUNT_RANGE[0], maximum=geometry.COPY_COUNT_RANGE[1])
        count.setValue(self.settings.value("copyCount", geometry.COPY_COUNT_DEFAULT, type=int))
        _default(count, geometry.COPY_COUNT_DEFAULT)
        count.valueChanged.connect(lambda value: self.settings.setValue("copyCount", value))
        move = [self._number(f"copyMove{a}", 0.0, *geometry.COPY_MOVE_RANGE, 2) for a in AXES]
        turn = [self._number(f"copyRotate{a}", 0.0, *geometry.COPY_ROTATE_RANGE, 1) for a in AXES]
        for box in turn:
            box.setSuffix("°")
        scale = self._number("copyScale", 1.0, *geometry.COPY_SCALE_RANGE, 3)
        pivot = self._segmented(geometry.PIVOT_SOURCES, "copyPivotSource", "Bounds",
                                "Point the copies scale and rotate around: selection bounds (justified per axis), each object pivot, or the world origin.")
        instance = W.QCheckBox("Instance")
        instance.setToolTip("Copies share the source mesh: edits to the source show on every copy.")
        instance.setChecked(self.settings.value("copyInstance", False, type=bool))
        instance.toggled.connect(lambda value: self.settings.setValue("copyInstance", value))
        _default(instance, False)
        space = self._segmented(geometry.COPY_SPACES, "copySpace", "World",
                                "Axes Move and Rotate use: world, or each object's own orientation (along a tilted part).")
        spread = W.QCheckBox("Spread")
        spread.setToolTip("Rotate is the total for the whole row: 360 makes a closed ring (source included), "
                          "another angle an arc that ends there. Copies sets how many.")
        spread.setChecked(self.settings.value("copySpread", False, type=bool))
        spread.toggled.connect(lambda value: self.settings.setValue("copySpread", value))
        _default(spread, False)
        accumulate = W.QCheckBox("Accumulate")
        accumulate.setToolTip("On: each copy adds the rotate and scale again, like Houdini. Off: every copy gets the same rotate and scale; Move still spaces them.")
        accumulate.setChecked(self.settings.value("copyAccumulate", True, type=bool))
        accumulate.toggled.connect(lambda value: self.settings.setValue("copyAccumulate", value))
        _default(accumulate, True)
        for box in (*move, *turn):
            box.setMinimumWidth(VECTOR_FIELD)  # range-based size hints would widen the row past a compact dock
            box.setButtonSymbols(W.QAbstractSpinBox.ButtonSymbols.NoButtons)  # wheel, arrow keys and typing still work
            box.setObjectName("hstVector")
        for axis, box in zip(AXES, move):
            box.setToolTip(f"Offset per copy along {axis.upper()} (world or object, see Space) in scene units.")
        for axis, box in zip(AXES, turn):
            box.setToolTip(f"Rotation per copy around {axis.upper()} (total with Spread); see Accumulate and Space.")
        for axis, box in zip(AXES * 2, (*move, *turn)):
            box.setProperty("axis", axis.upper())
        scale.setToolTip("Uniform scale per copy; with Accumulate, 0.9 shrinks each copy further.")
        self.copy_run = None

        def run(replace=(), originals=None):
            sources = self._paths()
            originals = originals or geometry.copy_sources(sources)
            copies = geometry.copy_transform(sources, count.value(), [b.value() for b in move], [b.value() for b in turn],
                                             scale.value(), pivot.currentText(), instance.isChecked(), replace,
                                             accumulate.isChecked(), [row.currentText() for row in justify], originals,
                                             space.currentText(), spread.isChecked())
            self.copy_run = (sources, copies, originals)
            return f"Copied into {len(copies)} new objects. Change the values to adjust them; Undo to revert."

        def adjust(*_):
            if self.copy_run and assets.selection() == self.copy_run[0]:
                self._run(lambda: run(self.copy_run[1], self.copy_run[2]))

        for box in (count, scale, *move, *turn):
            box.valueChanged.connect(adjust)
        for box in (instance, accumulate, spread):
            box.toggled.connect(adjust)
        space.currentTextChanged.connect(adjust)
        spread.toggled.connect(lambda value: accumulate.setEnabled(not value))  # Spread always accumulates
        accumulate.setEnabled(not spread.isChecked())
        self._section(form, "Copy and transform")
        form.addRow("Copies", self._row(count, instance, spread))
        form.addRow("Space", space)
        form.addRow("Move", self._row(*move))
        form.addRow("Rotate", self._row(*turn))
        form.addRow("Scale", self._row(scale, accumulate))
        form.addRow("Pivot", pivot)
        justify = self._justify_row(form, "copyJustify", "Bounds point the copies turn and scale around.")

        def bounds_only(source):
            for row in justify:
                row.setEnabled(source == "Bounds")

        bounds_only(pivot.currentText())
        pivot.currentTextChanged.connect(bounds_only)
        for row in (pivot, *justify):
            row.currentTextChanged.connect(adjust)
        form.addRow("", self._button("Copy", lambda: run(), primary=True,
                                     tooltip="Copy the selected objects; each copy applies the step once more."))

    def _bevel_values(self):
        return self.bevel_width.value(), self.bevel_segments.value(), self.bevel_depth.value()

    def _sync_bevel_unit(self):
        """Show the stored width (cm) in the current scene unit without editing a bevel."""
        width = getattr(self, "bevel_width", None)
        if width is None:
            return
        blocker = Q.QSignalBlocker(width)
        width.setSuffix(" " + cmds.currentUnit(query=True, linear=True))
        width.setValue(geometry.scene_units(self.settings.value("bevelWidthCm", geometry.BEVEL_WIDTH_DEFAULT_CM, type=float)))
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

    def _review(self, paths):
        """Topology check before a send: (go on, status). Chosen fixes run on the source mesh first."""
        found = geometry.diagnose(paths)
        self._show_issues(found)
        if not found:
            return True, "Checked: no issues."
        lines = [f"{severity}: {issue}: {geometry.component_count(items):,}" for issue, severity, items in found]
        fixable = [issue for issue, _, _ in found if issue in geometry.FIXABLE]
        box = W.QMessageBox(self)
        box.setWindowTitle("Check before send")
        box.setText("\n".join(lines))
        box.setInformativeText((f"Fix will repair {', '.join(fixable).lower()} on the scene mesh (one Undo). " if fixable else "")
                               + "Other issues need manual edits; Select shows them.")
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
        go, checked = self._review(self._paths())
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
