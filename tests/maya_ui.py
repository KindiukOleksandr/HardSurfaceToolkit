"""Deterministic Qt / Maya asset panel smoke test. Run in mayapy."""

import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

# Offscreen Qt has no fonts unless pointed at them; real glyph widths make the tab and row fit checks meaningful.
os.environ.setdefault("QT_QPA_FONTDIR", str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"))

import maya.standalone
from PySide6 import QtCore, QtGui, QtWidgets, QtTest

APP = QtWidgets.QApplication([])
maya.standalone.initialize(name="python")
from maya import cmds

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hard_surface_toolkit import assets, bridge, geometry
from hard_surface_toolkit.theme import BODY_PX, CARD_PAD, COLORS, FONT_FAMILY, ICONS, TAB_HEIGHT, LADDER_PAD, LADDER_PX, LADDER_ROW, LADDER_VALUE_PAD, SECONDARY_PX
from hard_surface_toolkit.ladder import steps as ladder_steps
from hard_surface_toolkit.ui import Toolkit


def contrast(foreground, background):
    def luminance(hex_color):
        channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))
    light, dark = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def run():
    app = APP
    # Maya palette (decided 2026-12-07): selection and primary keep Maya's own Highlight contrast (3.9:1); text AA+.
    for foreground, background, minimum in (("text", "selected", 3.4), ("muted", "canvas", 4.5),
                                            ("text", "stripe", 7.0), ("primary_text", "primary", 3.9),
                                            ("text", "control", 4.5), ("text", "field", 7.0),
                                            ("warning", "surface", 7.0), ("error", "surface", 7.0),
                                            ("axis_x", "field", 4.5), ("axis_y", "field", 4.5), ("axis_z", "field", 4.5),
                                            ("axis_text", "axis_x", 4.5), ("axis_text", "axis_y", 4.5), ("axis_text", "axis_z", 4.5)):
        assert contrast(COLORS[foreground], COLORS[background]) >= minimum, (foreground, background)
    with TemporaryDirectory() as folder:
        settings = QtCore.QSettings(str(Path(folder) / "ui.ini"), QtCore.QSettings.Format.IniFormat)
        cube = cmds.polyCube(name="box_LP")[0]
        sphere = cmds.polySphere(name="sculpt_HP")[0]
        widget = Toolkit(settings=settings)
        widget.show()
        page = widget.assets
        try:
            assert widget.font().family() == FONT_FAMILY, widget.font().family()
            for name, color in (("chevron_down.svg", COLORS["muted"]), ("justify_min_on.svg", COLORS["axis_text"])):
                svg = (Path(ICONS) / name).read_text(encoding="utf-8")
                assert f'fill="{color}"' in svg and "viewBox=\"0 0 16 16\"" in svg, (name, svg)
            places = set()  # switching tabs must not move the cards (scroll gutter reserved even when nothing scrolls)
            for index in range(1, widget.tabs.count()):
                widget.tabs.setCurrentIndex(index)
                app.processEvents()
                card = next((c for c in widget.tabs.currentWidget().findChildren(QtWidgets.QFrame) if c.objectName() == "hstCard"), None)
                if card is not None:  # Tools has an icon grid, no cards
                    left = card.mapTo(widget.tabs, QtCore.QPoint(0, 0)).x()
                    places.add((left, card.width()))
                    assert left == widget.tabs.width() - left - card.width(), (index, left, card.width())  # even side gaps
            assert len(places) == 1, places
            widths = set()  # the selected tab must not change any tab width (no bar shift on switch)
            for index in range(widget.tabs.count()):
                widget.tabs.setCurrentIndex(index)
                app.processEvents()
                widths.add(tuple(widget.tabs.tabBar().tabRect(t).width() for t in range(widget.tabs.count())))
            assert len(widths) == 1, widths
            widget.tabs.setCurrentIndex(1)
            app.processEvents()
            header = next(b for b in widget.findChildren(QtWidgets.QToolButton) if b.objectName() == "hstSection" and b.isVisible())
            assert header.width() >= header.parentWidget().contentsRect().width() - 2 * CARD_PAD, (header.width(), header.parentWidget().width())
            assert widget.tabs.tabBar().tabRect(0).height() >= TAB_HEIGHT, widget.tabs.tabBar().tabRect(0)
            widget.tabs.setCurrentIndex(0)
            for _ in range(4):
                app.processEvents()
                page._tick()
            assert page.model.rowCount() == 2
            assert {node.asset.role for node in page.by_shape.values()} == {"LP", "HP"}
            assert page.summary.fieldGrowthPolicy() == QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
            assert all(value.width() > 100 and value.text() for value in page.totals.values()), [(v.width(), v.text()) for v in page.totals.values()]
            def select_row(row):
                page.tree.selectionModel().select(page.proxy.index(row, 0), QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect
                                                  | QtCore.QItemSelectionModel.SelectionFlag.Rows)
            def text_start(row):  # first light (text) pixel of a row: selection must not shift it
                rect = page.tree.visualRect(page.proxy.index(row, 0))
                image = page.tree.viewport().grab().toImage()
                return min(x for x in range(200) for y in range(rect.top() + 4, rect.bottom() - 4)
                           if QtGui.QColor(image.pixel(x, y)).lightness() > 180)
            plain_start = text_start(0)
            select_row(0)
            app.processEvents()
            assert text_start(0) == plain_start and not page.tree.header().highlightSections(), (text_start(0), plain_start)
            page.tree.clearSelection()
            app.processEvents()
            box_node, sculpt_node = page.nodes["|box_LP"], page.nodes["|sculpt_HP"]
            box, sculpt = box_node.asset.path, sculpt_node.asset.path
            asset = lambda shape: page.by_shape[shape].asset
            assert asset(box).basic == (8, 12, 6, 12)
            assert asset(box).detail == (None,) * 4
            widget.resize(360, 480)
            app.processEvents()
            assert page.tree.horizontalScrollBar().maximum() == 0
            page.detail_check.setChecked(True)
            page._tick()
            assert asset(box).detail == (1, 12, 0, 0), asset(box).detail
            assert not page.tree.isColumnHidden(9)
            assert "Locked corners:" in page.totals["Scene"].toolTip()
            cmds.select(cube + ".vtx[0]", replace=True)
            page._tick()
            assert page.selected() == [box_node.path]
            assert ".vtx[" in cmds.ls(selection=True)[0]
            select_row(1)
            assert assets.selection() == [sculpt]
            page.search.setText("box")
            page._tick()
            assert assets.selection() == [sculpt]
            assert page.proxy.rowCount() == 1
            page.search.setText("unknown")
            page._tick()
            assert page.empty.isVisible() and page.empty.text() == "No matching assets"
            page.search.clear()
            page._tick()
            assert page.selected() == [sculpt_node.path]
            bridge.tag([box], "SRC")
            page._tick()
            assert asset(box).role == "SRC"
            assets.batch([box], "Lock Normals")
            page._tick()
            assert asset(box).detail[3] == 24, asset(box).detail
            cmds.undo()
            page._tick()
            assert asset(box).detail[3] == 0
            assets.batch([box], "Soften")
            page._tick()
            assert asset(box).detail[1:3] == (0, 12)
            assets.batch([box], "Weighted Normals")
            assert cmds.getAttr(box + ".vertexNormalMethod") == assets.ANGLE_AREA_WEIGHTED
            cmds.undo()
            cmds.rename(sphere, "renamed_HP")
            page._tick()
            assert "|renamed_HP" in page.nodes
            cmds.polyPlane(name="sheet")
            page._tick()
            assert page.model.rowCount() == 3
            cmds.delete("sheet")
            page._tick()
            assert page.model.rowCount() == 2
            cmds.select(clear=True)
            page._tick()
            assert all(not button.isEnabled() for button in page.quick_actions)
            cmds.select(cube)
            page._tick()
            assert all(button.isEnabled() for button in page.quick_actions)
            assert page.quick_actions[0].text() == "Smart Unlock"
            assert widget.context.text() == "1 objects  ·  cm", widget.context.text()
            assert page.totals["Details"].text().startswith("SRC 1  ·  1 with history"), page.totals["Details"].text()
            cmds.select(cube + ".e[0:2]")
            widget.tabs.setCurrentIndex(2)
            page._tick()
            assert widget.context.text() == "3 edges  ·  cm", "context must update on other tabs"
            widget.tabs.setCurrentIndex(0)
            cmds.select(cube)
            page._tick()
            assert page.quick_actions[0].font().pixelSize() >= BODY_PX
            assert page.totals["Scene"].font().pixelSize() >= SECONDARY_PX

            for width, height in [(360, 480), *((w, h) for w in (1000, 1280, 1920, 2560)
                                                       for h in (720, 1080))]:
                widget.resize(width, height)
                for tab in range(widget.tabs.count()):
                    widget.tabs.setCurrentIndex(tab)
                    app.processEvents()
                    content = widget.tabs.currentWidget()
                    assert content.height() > 150
                    assert content.width() <= widget.width()
                    assert widget.tabs.tabBar().sizeHint().width() <= widget.tabs.width(), (width, "tabs scroll")
                    if tab == 0:
                        rects = [QtCore.QRect(button.mapTo(content, QtCore.QPoint()), button.size())
                                 for button in page.quick_actions]
                        assert all(content.rect().contains(rect) for rect in rects), (width, rects)
                        assert all(not a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1:])
                    elif content is widget.tools:
                        assert content.grid.horizontalScrollBar().maximum() == 0, (width, "tools grid wraps")
                    else:
                        assert content.horizontalScrollBar().maximum() == 0, (
                            width, height, tab, content.horizontalScrollBar().maximum(),
                            content.widget().minimumSizeHint().width())
            widget.tabs.setCurrentIndex(3)
            app.processEvents()
            widget.measure_input.setText("2 1/2")
            assert widget.measure_result.text() == "6.350"
            QtTest.QTest.mouseClick(widget.measure_result, QtCore.Qt.MouseButton.LeftButton)
            assert app.clipboard().text() == "6.350"
            assert widget.status.text() == "Copied 6.350"
            assert widget.precision.accessibleName() == "Digits after decimal"
            widget.precision.setValue(2)
            assert widget.measure_result.text() == "6.35"
            QtTest.QTest.mouseClick(widget.measure_result, QtCore.Qt.MouseButton.LeftButton)
            assert app.clipboard().text() == "6.35"
            widget.measure_input.setText("not a measurement")
            assert not widget.measure_result.isEnabled()
            QtTest.QTest.mouseClick(widget.measure_result, QtCore.Qt.MouseButton.LeftButton)
            assert app.clipboard().text() == "6.35"
            cmds.select(cube)
            widget.tabs.setCurrentIndex(3)
            page._tick()
            widget._refresh_size()
            assert widget.size_result.text() == "1.00 × 1.00 × 1.00 cm", widget.size_result.text()
            widget.precision.setValue(1)
            cmds.scale(2, 1, 1, cube)
            assert widget.live_timer.isActive(), "transform edit must schedule a live size refresh"
            widget._refresh_size()
            assert widget.size_result.text() == "2.0 × 1.0 × 1.0 cm", widget.size_result.text()
            assert all(f"color:{COLORS[f'axis_{a}']}" in widget.size_result.label.text() for a in "xyz"), widget.size_result.label.text()
            vectors = widget.findChildren(QtWidgets.QDoubleSpinBox, "hstVector")
            assert vectors and all(v.property("axis") in ("X", "Y", "Z") for v in vectors)
            axis_thumbs = [b for b in widget.findChildren(QtWidgets.QPushButton) if b.property("axis")]
            assert {b.property("axis") for b in axis_thumbs} == {"X", "Y", "Z"} and len(axis_thumbs) >= 6 * 3, len(axis_thumbs)
            QtTest.QTest.mouseClick(widget.size_result, QtCore.Qt.MouseButton.LeftButton)
            assert app.clipboard().text() == widget.size_result.text()
            cmds.select(clear=True)
            page._tick()
            widget._refresh_size()
            assert not widget.size_result.isEnabled()
            widget.tabs.setCurrentIndex(1)
            assert not widget.matrix_callbacks, "live size callbacks must stop outside Measure"
            cmds.select(cube + ".e[0:1]")
            widget.bevel_width.setValue(0.05)
            faces = cmds.polyEvaluate(cube, face=True)
            widget._run(lambda: next(b for b in widget.tabs.currentWidget().findChildren(QtWidgets.QPushButton)
                                     if b.text() == "Bevel").click())
            assert widget.bevel_nodes and cmds.polyEvaluate(cube, face=True) > faces, widget.status.text()
            cmds.select(cube)
            widget.bevel_segments.setValue(widget.bevel_segments.value() + 1)
            assert cmds.getAttr(widget.bevel_nodes[0] + ".segments") == widget.bevel_segments.value(), widget.status.text()
            cmds.select("renamed_HP")
            widget._run(widget._check_topology)
            assert widget.issues.item(0, 0).text() == "No issues found", widget.status.text()
            cmds.delete(cube + ".f[0]")
            cmds.select(cube)
            widget._run(widget._check_topology)
            assert widget.issues.item(widget.issues.rowCount() - 1, 0).text() == "Open borders"
            widget.issues.cellClicked.emit(widget.issues.rowCount() - 1, 0)
            assert ".e[" in cmds.ls(selection=True)[0] and widget.status.text().startswith("Selected"), widget.status.text()
            # Topology Fix turns n-gons into quads on the scene mesh.
            capped = cmds.polyCylinder(subdivisionsAxis=12)[0]
            cmds.select(capped)
            next(b for b in widget.tabs.currentWidget().findChildren(QtWidgets.QPushButton) if b.text() == "Fix").click()
            assert widget.status.text().startswith("Fixed 2 n-gons") and cmds.polyEvaluate(capped, face=True) == 22, widget.status.text()
            assert widget.issues.item(0, 0).text() == "No issues found"
            # Copy and Transform: a value change rebuilds the last copies while the source stays selected.
            widget.tabs.setCurrentIndex(2)
            model_page = widget.tabs.currentWidget()
            meshes = lambda: len(cmds.ls(type="mesh", noIntermediate=True))
            source = cmds.polyCube(name="bolt")[0]
            cmds.select(source)
            before = meshes()
            copies_box = next(b for b in model_page.findChildren(QtWidgets.QSpinBox) if b.toolTip() == "" and b.maximum() == geometry.COPY_COUNT_RANGE[1])
            copies_box.setValue(3)
            next(b for b in model_page.findChildren(QtWidgets.QPushButton) if b.text() == "Copy").click()
            assert meshes() == before + 3, widget.status.text()
            copies_box.setValue(5)
            assert meshes() == before + 5 and cmds.ls(selection=True) == ["bolt"], widget.status.text()
            cmds.select(clear=True)
            copies_box.setValue(2)
            assert meshes() == before + 5, "copies rebuilt without their source selected"
            widget.resize(360, 480)
            app.processEvents()
            for vector in model_page.findChildren(QtWidgets.QDoubleSpinBox, "hstVector"):
                text = vector.textFromValue(-360.0 if vector.suffix() else -99.99)  # typical step, full rotation
                assert vector.lineEdit().width() >= vector.fontMetrics().horizontalAdvance(text), (text, vector.lineEdit().width())
            # Value ladder: middle drag on a field; up one row picks the next larger step without a jump.
            turn_x = next(b for b in model_page.findChildren(QtWidgets.QDoubleSpinBox, "hstVector") if b.suffix())
            turn_x.setValue(0)
            events, middle, none = QtCore.QEvent.Type, QtCore.Qt.MouseButton.MiddleButton, QtCore.Qt.MouseButton.NoButton

            def mouse(kind, x, y, button=middle):
                point = QtCore.QPointF(x, y)
                QtWidgets.QApplication.sendEvent(turn_x.lineEdit(), QtGui.QMouseEvent(
                    kind, point, point, button, middle, QtCore.Qt.KeyboardModifier.NoModifier))

            mouse(events.MouseButtonPress, 100, 100)
            still, start_pos = widget.ladder.popup.size(), widget.ladder.popup.pos()
            field_y = turn_x.mapToGlobal(turn_x.rect().center()).y()

            def current_row_y():  # the step being used must sit on the field's row, wherever the step moved
                label = next(l for l in widget.ladder.labels if l.property("current"))
                return label.mapToGlobal(label.rect().center()).y()
            assert widget.ladder.popup.isVisible() and [l.text().split()[0] for l in widget.ladder.labels] == ["100", "10", "1", "0.1"]
            assert abs(current_row_y() - field_y) <= 1, (current_row_y(), field_y)
            assert abs(widget.ladder.popup.geometry().center().x() - 100) <= 1  # centered on the pressed point (global 100)
            limited = QtWidgets.QDoubleSpinBox(minimum=0, maximum=10, decimals=1)
            assert ladder_steps(limited) == [10, 1, 0.1], ladder_steps(limited)
            value_end = max(l.fontMetrics().horizontalAdvance(l.text()) for l in widget.ladder.labels) + 2 * LADDER_PAD
            assert widget.ladder.popup.width() - value_end >= LADDER_VALUE_PAD, (widget.ladder.popup.width(), value_end)
            mouse(events.MouseMove, 100 + LADDER_PX * 5, 100, none)
            assert turn_x.value() == 5, turn_x.value()
            mouse(events.MouseMove, 100 + LADDER_PX * 5, 100 - LADDER_ROW, none)
            mouse(events.MouseMove, 100 + LADDER_PX * 7, 100 - LADDER_ROW, none)
            assert widget.ladder.popup.size() == still, (widget.ladder.popup.size(), still)  # ladder never resizes
            assert widget.ladder.popup.pos() == start_pos, "the ladder must stay still while a step is picked"
            assert widget.ladder.popup.windowFlags() & QtCore.Qt.WindowType.WindowTransparentForInput
            mouse(events.MouseButtonRelease, 100 + LADDER_PX * 7, 100 - LADDER_ROW)
            assert turn_x.value() == 25 and not widget.ladder.popup.isVisible(), turn_x.value()
            # Unreal-style reset arrow: shown only while a field in its row differs from the default.
            reset = turn_x.parentWidget().parentWidget().findChild(QtWidgets.QToolButton, "hstReset")
            assert not reset.isHidden()
            reset.click()
            assert turn_x.value() == 0 and reset.isHidden()
            # Wheel guard: the wheel over an unfocused field scrolls the page and leaves the value alone.
            widget.resize(360, 480)
            app.processEvents()
            bar = turn_x.parentWidget()
            while not isinstance(bar, QtWidgets.QAbstractScrollArea):
                bar = bar.parentWidget()
            bar = bar.verticalScrollBar()
            bar.setValue(0)
            turn_x.clearFocus()
            pivot_combo = widget.tabs.widget(1).findChildren(QtWidgets.QComboBox)[0]  # Model: Arrange choices are segmented now
            for field in (turn_x.lineEdit(),):
                before = (turn_x.value(), pivot_combo.currentIndex(), bar.value())
                point = QtCore.QPointF(5, 5)
                QtWidgets.QApplication.sendEvent(field, QtGui.QWheelEvent(
                    point, point, QtCore.QPoint(), QtCore.QPoint(0, -120), QtCore.Qt.MouseButton.NoButton,
                    QtCore.Qt.KeyboardModifier.NoModifier, QtCore.Qt.ScrollPhase.NoScrollPhase, False))
                assert (turn_x.value(), pivot_combo.currentIndex()) == before[:2] and bar.value() > before[2], (before, bar.value())
            widget.tabs.setCurrentIndex(1)
            app.processEvents()
            bar = pivot_combo.parentWidget()
            while not isinstance(bar, QtWidgets.QAbstractScrollArea):
                bar = bar.parentWidget()
            bar = bar.verticalScrollBar()
            bar.setValue(0)
            before = (pivot_combo.currentIndex(), bar.maximum())
            point = QtCore.QPointF(5, 5)
            QtWidgets.QApplication.sendEvent(pivot_combo, QtGui.QWheelEvent(
                point, point, QtCore.QPoint(), QtCore.QPoint(0, -120), QtCore.Qt.MouseButton.NoButton,
                QtCore.Qt.KeyboardModifier.NoModifier, QtCore.Qt.ScrollPhase.NoScrollPhase, False))
            assert pivot_combo.currentIndex() == before[0] and (bar.value() > 0 or bar.maximum() == 0), (before, bar.value())
            widget.tabs.setCurrentIndex(2)
            # Segmented choices: one row per axis, all fit the compact dock.
            segments = model_page.findChildren(QtWidgets.QFrame, "hstSegment")
            assert len(segments) >= 9, len(segments)
            for segment in segments:
                for button in segment.findChildren(QtWidgets.QPushButton):
                    assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()), (button.text(), button.width())
            # Justify: one row of min / center / max glyphs per card; a second click clears an Align axis (Skip).
            glyphs = [g for g in segments if g.buttons[0].property("iconOnly")]
            assert len(glyphs) == 6 and all(b.width() >= 24 and b.height() >= 22 for g in glyphs for b in g.buttons)
            align_x = next(g for g in glyphs if g.skip == "Skip")
            align_x.setCurrentText("Min")
            align_x.buttons[0].click()
            assert align_x.currentText() == "Skip" and not any(b.isChecked() for b in align_x.buttons)
            copy_x = next(g for g in glyphs if g.skip is None)
            copy_x.buttons[1].click()
            copy_x.buttons[1].click()
            assert copy_x.currentText() == "Center"
            align_x.setCurrentText("Center")
            assert all(f.accessibleName() for f in model_page.findChildren(QtWidgets.QAbstractSpinBox))
            widget.resize(360, 720)
            app.processEvents()
            assert model_page.verticalScrollBar().maximum() < 280, model_page.verticalScrollBar().maximum()  # was 324 with per-axis rows; +1 row Copy Space, +1 Components pivot (2026-12-07)
            # Wide docks flow cards into columns that hug their content; narrow docks keep one column.
            assert widget.testAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground)
            for size, columns in ((360, 1), (1000, 2), (1920, 4)):
                widget.resize(size, 900)
                widget.tabs.setCurrentIndex(1)
                app.processEvents()
                grid = widget.card_stacks[0]
                assert len(grid.columns) == columns, (size, len(grid.columns))
                assert sum(c.width() for c in grid.columns) <= 1600, size
                assert all(frame.height() <= frame.sizeHint().height() + 1 for frame in grid.frames), size
            widget.tabs.setCurrentIndex(2)
            widget.resize(360, 480)
            app.processEvents()
            # Fit size lives in Arrange and accepts a unit suffix.
            fitted = cmds.polyCube(name="fitted")[0]
            cmds.select(fitted)
            widget.fit_target.setText("25 mm")
            next(b for b in model_page.findChildren(QtWidgets.QPushButton) if b.text() == "Fit").click()
            box = cmds.exactWorldBoundingBox(fitted)
            assert abs(box[3] - box[0] - 2.5) < 1e-6, (widget.status.text(), box)
            hand = QtCore.Qt.CursorShape.PointingHandCursor
            assert all(b.cursor().shape() == hand for b in widget.findChildren(QtWidgets.QAbstractButton) if b.window() is widget)
            assert widget.tabs.tabBar().cursor().shape() == hand
            sheet = widget.styleSheet()
            for state in ("QPushButton:hover", "QPushButton:pressed", "QPushButton:focus", "QPushButton:disabled",
                          "QLineEdit:disabled", "QComboBox:on", "QCheckBox:disabled", "QCheckBox::indicator:checked",
                          "QTabBar::tab:selected", "QTabBar::tab:selected:focus", "QTableView::item:hover", "QToolButton#hstSection:focus"):
                assert state in sheet, state
            body, section = widget.sections[0]
            section.click()
            assert not section.isChecked() and body.isHidden() and not widget.sections[1][0].isHidden()
            settings.sync()
            assert settings.value("collapsed/" + section.text(), type=bool)
            reopened = Toolkit(settings=settings, watch=False)
            assert not reopened.sections[0][1].isChecked() and reopened.sections[0][0].isHidden()
            reopened.deleteLater()
            section.click()
            assert not body.isHidden()
            widget.tabs.setCurrentIndex(4)
            bridge_page = widget.tabs.currentWidget()
            folder_field = next(f for f in bridge_page.findChildren(QtWidgets.QLineEdit)
                                if f.placeholderText() == "Exchange folder")
            folder_field.setText(str(Path(folder) / "exchange"))
            click = lambda label: next(b for b in bridge_page.findChildren(QtWidgets.QPushButton) if b.text() == label).click()
            crate = cmds.polyCube(name="crate_LP")[0]
            next(c for c in bridge_page.findChildren(QtWidgets.QComboBox)
                 if [c.itemText(i) for i in range(c.count())] == list(assets.ROLES)).setCurrentText("LP")
            cmds.select(crate)
            click("Export")
            assert not widget.status.property("failed") and widget.history.count() == 1, widget.status.text()
            assert widget.history.item(0).text().split("  ")[1] == "Export"
            reports = []
            widget._report = lambda title, message: reports.append(message)
            cmds.polyMapDel(crate + ".map[*]")
            cmds.select(crate)
            click("Export")
            assert reports and "LP or CAGE without UVs" in reports[0] and widget.history.count() == 1, widget.status.text()
            settings.sync()
            again = Toolkit(settings=settings, watch=False)
            again.tools.dock.setChecked(True)
            again.show()
            app.processEvents()
            strip_right = again.tools.strip.mapTo(again, QtCore.QPoint(again.tools.strip.width(), 0)).x()
            assert again.status.mapTo(again, QtCore.QPoint(0, 0)).x() >= strip_right, "status row under the docked strip"
            again.tools.dock.setChecked(False)
            assert not again.assets.tree.header().highlightSections()  # survives the restored header state
            assert again.history.count() == 1 and again.history.item(0).data(QtCore.Qt.ItemDataRole.UserRole)
            again.deleteLater()
            settings.sync()
            assert settings.value("details", type=bool)
            print("HST_UI_PASS: 9 sizes; contrast, Assets sync, Measure, Model, Bridge export, preflight block, history")
        finally:
            page.shutdown()
            widget.close()
            app.processEvents()


if __name__ == "__main__":
    try:
        run()
    finally:
        maya.standalone.uninitialize()
