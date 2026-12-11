"""Deterministic Qt / Maya asset panel smoke test. Run in mayapy."""

import os
from pathlib import Path
import re
import sys
import time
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
from hard_surface_toolkit.theme import BODY_PX, CARD_PAD, COLORS, CONTROL, FONT_FAMILY, ICONS, TAB_HEIGHT, LADDER_PAD, LADDER_PX, LADDER_ROW, SECONDARY_PX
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
            assert widget.context.text() == "1 object  ·  cm  ·  box_LP", widget.context.text()
            assert page.totals["Details"].text().startswith("SRC 1  ·  1 with history"), page.totals["Details"].text()
            cmds.select(cube + ".e[0:2]")
            widget.tabs.setCurrentIndex(2)
            page._tick()
            assert widget.context.text() == "3 edges  ·  cm  ·  box_LP", widget.context.text()
            for selection, prefix in (([cube + ".f[*]"], "6 faces"), ([cube + ".vtx[0]"], "1 vertex"),
                                      ([cube + ".map[0:1]"], "2 UVs"), ([cube, "renamed_HP"], "2 objects"),
                                      ([], "No selection")):
                cmds.select(selection, replace=True) if selection else cmds.select(clear=True)
                page._tick()
                assert widget.context.text().startswith(prefix + "  ·  cm"), widget.context.text()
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
                    assert widget.context.width() == widget.status.width() >= 360
                    assert widget.context.geometry().top() > widget.status.geometry().bottom()
                    assert min(widget.context.font().pixelSize(), widget.status.font().pixelSize()) >= BODY_PX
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
            snap_target = cmds.polyCube(name="snapReference", width=6, height=2, depth=2)[0]
            snap_source = cmds.polyCreateFacet(p=[(0, .8, .2), (.2, .2, .8), (.3, -.1, .1)])[0]
            snap_buttons = {button.accessibleName(): button
                            for button in widget.tabs.currentWidget().findChildren(QtWidgets.QPushButton)}
            cmds.select(snap_target)
            snap_buttons["Set Target surface snap"].click()
            vertex = f"{snap_source}.vtx[0]"
            cmds.select(vertex)
            snap_buttons["Apply surface snap"].click()
            assert widget.status.text().startswith("Snapped 1"), widget.status.text()
            assert abs(cmds.pointPosition(vertex, world=True)[1] - 1) < 1e-6
            cmds.delete(snap_target, snap_source)
            keep_axis = next(control for control in widget.findChildren(QtWidgets.QFrame, "hstSegment")
                             if control.accessibleName() == "Surface snap keep axis")
            move_axis = next(control for control in widget.findChildren(QtWidgets.QFrame, "hstSegment")
                             if control.accessibleName() == "Edge snap move axis")
            plane_axis = next(control for control in widget.findChildren(QtWidgets.QFrame, "hstSegment")
                              if control.accessibleName() == "Plane snap move axis")
            weld = next(control for control in widget.findChildren(QtWidgets.QCheckBox)
                        if control.accessibleName() == "Weld edge snap")
            assert keep_axis.currentText() == "Auto"
            edge_reference = cmds.polyCreateFacet(p=[(2, -2, 0), (5, -2, 0), (5, 2, 0), (3, 2, 0)])[0]
            edge_source = cmds.polyCreateFacet(p=[(0, 0, 0), (-1, 0, 0), (0, 1, 0)])[0]
            edge_mesh = cmds.polyUnite(edge_reference, edge_source, constructionHistory=False)[0]
            cmds.select(edge_mesh + ".e[3]")
            snap_buttons["Set Target surface snap"].click()
            app.processEvents()
            assert keep_axis.isHidden() and move_axis.isVisible() and weld.isVisible() and weld.isEnabled()
            assert move_axis.currentText() == "Auto" and not weld.isChecked()
            vertex = edge_mesh + ".vtx[4]"
            cmds.select(vertex)
            before = cmds.pointPosition(vertex, world=True)
            weld.setChecked(True)
            assert snap_buttons["Apply surface snap"].isEnabled(), widget.status.text()
            assert "world X (Auto)" in widget.status.text(), widget.status.text()
            assert cmds.pointPosition(vertex, world=True) == before
            move_axis.setCurrentText("Y")
            assert not snap_buttons["Apply surface snap"].isEnabled(), "Invalid axis must disable Apply"
            move_axis.setCurrentText("Auto")
            assert snap_buttons["Apply surface snap"].isEnabled(), widget.status.text()
            snap_buttons["Apply surface snap"].click()
            assert widget.status.text().startswith("Snapped 1"), widget.status.text()
            assert cmds.polyEvaluate(edge_mesh, vertex=True) == 7
            positions = [cmds.pointPosition(v, world=True) for v in cmds.ls(edge_mesh + ".vtx[*]", flatten=True)]
            assert sum(all(abs(a - b) < 1e-6 for a, b in zip(point, (2.5, 0, 0))) for point in positions) == 1
            assert not snap_buttons["Clear surface snap"].isEnabled(), "Weld changes edge IDs: target cleared"
            cmds.undo()
            assert cmds.polyEvaluate(edge_mesh, vertex=True) == 7
            assert cmds.pointPosition(vertex, world=True) == before
            weld.setChecked(False)
            # 4 vertices -> Plane target auto-detected; Auto picks X (dominant normal) keeping Y untouched.
            ramp = cmds.polyCreateFacet(p=[(3, 0, -2), (3, 0, 2), (4, 4, 2), (4, 4, -2)])[0]
            probe = cmds.polyCreateFacet(p=[(0, 2, 0), (-1, 0, 0), (0, -1, 0)])[0]
            cmds.select(ramp + ".vtx[0:3]")
            snap_buttons["Set Target surface snap"].click()
            app.processEvents()
            assert plane_axis.isVisible() and not keep_axis.isVisible() and not move_axis.isVisible()
            assert plane_axis.currentText() == "Auto"
            cmds.select(probe + ".vtx[0]")
            snap_buttons["Apply surface snap"].click()
            assert all(abs(a - b) < 1e-5 for a, b in zip(cmds.pointPosition(probe + ".vtx[0]", world=True), (3.5, 2, 0)))
            cmds.undo()
            snap_buttons["Clear surface snap"].click()
            assert not snap_buttons["Clear surface snap"].isEnabled()
            # All 3 target layouts fit the supported dock and desktop sizes without horizontal scrolling.
            for kind, select_fn, controls in (
                ("surface", lambda: cmds.select(ramp), [keep_axis]),
                ("edge", lambda: cmds.select(edge_mesh + ".e[3]"), [move_axis, weld]),
                ("plane", lambda: cmds.select(ramp + ".vtx[0:3]"), [plane_axis]),
            ):
                select_fn()
                snap_buttons["Set Target surface snap"].click()
                for width, height in [(360, 480), *((w, h) for w in (1000, 1280, 1920, 2560) for h in (720, 1080))]:
                    widget.resize(width, height)
                    app.processEvents()
                    assert widget.tabs.currentWidget().horizontalScrollBar().maximum() == 0, (width, height, kind)
                    for control in controls:
                        assert control.isVisible() and control.width() >= control.minimumSizeHint().width(), (
                            width, kind, control.accessibleName(), control.width(), control.minimumSizeHint().width())
                    if kind == "edge":
                        assert move_axis.geometry().right() < weld.geometry().left()
            snap_buttons["Clear surface snap"].click()
            cmds.delete(edge_mesh, ramp, probe)
            strip = cmds.polyCube(name="stripProbe")[0]
            vertices = cmds.ls(f"{strip}.vtx[*]", flatten=True)
            fixed = [v for v in vertices if cmds.pointPosition(v, local=True)[1] < 0]
            moving = [v for v in vertices if v not in fixed]
            cmds.scale(2, 1, 2, *fixed, relative=True, pivot=(0, 0, 0))
            model = widget.tabs.currentWidget()
            cancel = model.findChild(QtWidgets.QPushButton, "hstStripCancel")
            apply = next(b for b in model.findChildren(QtWidgets.QPushButton) if b.accessibleName() == "Apply strip preview")
            slider = model.findChild(QtWidgets.QSlider, "hstStripReduction")
            cmds.select(moving)
            x, y, z = cmds.pointPosition(moving[0], local=True)
            slider.setValue(50)
            assert widget.status.text().startswith("Blue: result"), widget.status.text()
            assert cmds.pointPosition(moving[0], local=True) == [x, y, z]
            cancel.click()
            assert slider.value() == 0 and not apply.isEnabled(), (slider.value(), apply.isEnabled(), widget.status.text())
            assert cmds.pointPosition(moving[0], local=True) == [x, y, z]
            slider.setValue(50)
            apply.click()
            assert widget.status.text().startswith("Moved 4 vertices"), widget.status.text()
            assert all(abs(a - b) < 1e-6 for a, b in zip(cmds.pointPosition(moving[0], local=True), (x * 1.5, y, z * 1.5)))
            cmds.delete(strip)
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
            # Copy and Transform: copies go into a group; while it (or a copy) is selected, value edits rebuild it after a pause.
            widget.tabs.setCurrentIndex(2)
            model_page = widget.tabs.currentWidget()
            meshes = lambda: len(cmds.ls(type="mesh", noIntermediate=True))

            def settle():
                deadline = time.monotonic() + 2
                while widget.copy_timer.isActive() and time.monotonic() < deadline:
                    app.processEvents()
                app.processEvents()

            source = cmds.polyCube(name="bolt")[0]
            cmds.select(source)
            before = meshes()
            copies_box = next(b for b in model_page.findChildren(QtWidgets.QSpinBox) if b.objectName() != "hstVector" and b.maximum() == geometry.COPY_COUNT_RANGE[1])
            copies_box.setValue(3)  # Linear mode: 3 copies
            settle()
            next(b for b in model_page.findChildren(QtWidgets.QPushButton) if b.text() == "Copy").click()
            assert meshes() == before + 3, widget.status.text()
            group = cmds.ls(selection=True, long=True)[0]
            assert geometry.copy_group([group]) == group, group
            for value in (4, 5):  # one drag: two edits, one rebuild (5 copies)
                copies_box.setValue(value)
            assert meshes() == before + 3 and widget.copy_timer.isActive()
            settle()
            assert meshes() == before + 5 and cmds.ls(selection=True, long=True) == [group], widget.status.text()
            cmds.select(clear=True)
            copies_box.setValue(2)
            settle()
            assert meshes() == before + 5, "copies rebuilt without their group selected"
            cmds.select(geometry.group_copies(group)[0])  # reselect a copy: promotes to pattern group & loads its values
            widget.assets.context_changed.emit("")
            assert cmds.ls(selection=True, long=True) == [group] and copies_box.value() == 5, copies_box.value()
            copies_box.setValue(1)  # 1 copy
            settle()
            assert meshes() == before + 1, widget.status.text()
            next(b for b in model_page.findChildren(QtWidgets.QPushButton) if b.text() == "Bake").click()
            assert geometry.copy_group([group]) is None and widget.status.text().startswith("Baked 1"), widget.status.text()
            widget.resize(360, 480)
            app.processEvents()
            for vector in model_page.findChildren(QtWidgets.QDoubleSpinBox, "hstVector"):
                text = vector.textFromValue(-360.0 if vector.suffix() else -99.99)  # typical step, full rotation
                assert vector.lineEdit().width() >= vector.fontMetrics().horizontalAdvance(text), (text, vector.lineEdit().width())
            # Value ladder: middle drag on a field; up one row picks the next larger step without a jump.
            turn_x = next(b for b in model_page.findChildren(QtWidgets.QDoubleSpinBox, "hstVector") if b.suffix())
            turn_x.setValue(0)
            events, middle, none = QtCore.QEvent.Type, QtCore.Qt.MouseButton.MiddleButton, QtCore.Qt.MouseButton.NoButton

            def mouse(kind, x, y, button=middle, modifiers=QtCore.Qt.KeyboardModifier.NoModifier):
                point = QtCore.QPointF(x, y)
                QtWidgets.QApplication.sendEvent(turn_x.lineEdit(), QtGui.QMouseEvent(
                    kind, point, point, button, middle, modifiers))

            y = turn_x.mapToGlobal(turn_x.rect().center()).y()  # press on the field's own row
            mouse(events.MouseButtonPress, 100, y)
            still, start_pos = widget.ladder.popup.size(), widget.ladder.popup.pos()

            def cell(label):  # [step, value]: the current cell shows its value under the step
                return [re.sub("<[^>]+>", "", part) for part in label.text().split("<br>")]

            def current_row_y():  # the step being used must sit on the field's row, wherever the step moved
                label = next(l for l in widget.ladder.labels if l.property("current"))
                return label.mapToGlobal(label.rect().center()).y()
            assert widget.ladder.popup.isVisible() and [cell(l)[0] for l in widget.ladder.labels] == ["100", "10", "1", "0.1"]
            assert abs(current_row_y() - y) <= 1, (current_row_y(), y)
            assert abs(widget.ladder.popup.geometry().center().x() - 100) <= 1  # centered on the pressed point (global 100)
            limited = QtWidgets.QDoubleSpinBox(minimum=0, maximum=10, decimals=1)
            assert ladder_steps(limited) == [10, 1, 0.1], ladder_steps(limited)
            assert widget.ladder.popup.width() <= turn_x.width(), (widget.ladder.popup.width(), turn_x.width())  # compact column
            for label in widget.ladder.labels:
                assert label.sizeHint().height() <= LADDER_ROW, (label.text(), label.sizeHint().height())
            step = lambda: cell(next(l for l in widget.ladder.labels if l.property("current")))
            far = 100 + widget.ladder.popup.width()  # well off the ladder column
            mouse(events.MouseMove, 100, y - LADDER_ROW // 2 + 2, none)  # still inside the start cell: no new step yet
            assert step()[0] == "1", step()
            mouse(events.MouseMove, 100, y - LADDER_ROW // 2 - 2, none)  # entered the cell above: 10
            mouse(events.MouseMove, 100 + LADDER_PX * 2, y - LADDER_ROW // 2 - 2, none)
            assert turn_x.value() == 20 and step()[0] == "10", (turn_x.value(), step())
            moved = int((far - 100) / LADDER_PX) * 10  # measured from where the step was picked
            mouse(events.MouseMove, far, y + LADDER_ROW * 2, none)  # off the ladder: vertical drift keeps the step
            assert step()[0] == "10" and turn_x.value() == moved, (step(), turn_x.value())
            assert step()[1] == turn_x.text(), step()  # the value sits under its step
            mouse(events.MouseMove, 100, y, none)  # back over the ladder on the start row: step 1, no jump
            assert step()[0] == "1" and turn_x.value() == moved, (step(), turn_x.value())
            mouse(events.MouseMove, 100 + LADDER_PX * 5, y, none)
            assert widget.ladder.popup.size() == still, (widget.ladder.popup.size(), still)  # ladder never resizes
            assert widget.ladder.popup.pos() == start_pos, "the ladder must stay still while a step is picked"
            assert widget.ladder.popup.windowFlags() & QtCore.Qt.WindowType.WindowTransparentForInput
            mouse(events.MouseButtonRelease, 100 + LADDER_PX * 5, y)
            assert turn_x.value() == moved + 5 and not widget.ladder.popup.isVisible(), turn_x.value()
            mouse(events.MouseButtonPress, 100, y, modifiers=QtCore.Qt.KeyboardModifier.ControlModifier)  # Houdini reset
            mouse(events.MouseButtonRelease, 100, y)
            assert turn_x.value() == 0 and not widget.ladder.popup.isVisible(), turn_x.value()
            turn_x.setValue(25)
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
            # Arrange -> Align and pivot -> Angle: Set Angle + Match + Undo.
            arrange_btns = {b.accessibleName(): b for b in model_page.findChildren(QtWidgets.QPushButton)}
            assert not arrange_btns["Match angle"].isEnabled()
            ang_ref = cmds.polyCube(width=4, height=0.5, depth=1)[0]
            cmds.rotate(0, 0, -6.0, ang_ref)
            ang_obj = cmds.polyCylinder(radius=0.2, height=4, axis=(1, 0, 0))[0]
            cmds.select(f"{ang_ref}.f[1]")
            arrange_btns["Set angle target"].click()
            assert arrange_btns["Match angle"].isEnabled() and "6.00" in widget.status.text(), widget.status.text()
            cmds.select(ang_obj)
            arrange_btns["Match angle"].click()
            assert widget.status.text().startswith("Rotated 1"), widget.status.text()
            cmds.undo()
            cmds.delete(ang_ref, ang_obj)
            widget.resize(360, 720)
            app.processEvents()
            # Keep the measured Arrange content budget independent of the shared two-line footer.
            footer_extra = widget.status.height() + widget.context.height() - CONTROL
            assert model_page.verticalScrollBar().maximum() <= 680 + footer_extra, model_page.verticalScrollBar().maximum()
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
            widget.tabs.setCurrentIndex(2)
            board = cmds.polyCube(width=4, height=1, depth=0.2, subdivisionsX=4)[0]
            cmds.select(board)
            widget.assets.context_changed.emit("")
            radial_button = next(b for b in model_page.findChildren(QtWidgets.QPushButton) if b.text() == "Radial")
            radial_button.click()
            spins = {b.accessibleName(): b for b in model_page.findChildren(QtWidgets.QAbstractSpinBox)}
            fit = next(b for b in model_page.findChildren(QtWidgets.QCheckBox) if b.text() == "Fit")
            instance = next(b for b in model_page.findChildren(QtWidgets.QCheckBox) if b.text() == "Instance")
            spins["Count"].setValue(8)
            fit.click()
            spins["Bend"].setValue(100)
            spins["Gap"].setValue(0.1)
            assert not instance.isEnabled()
            next(b for b in model_page.findChildren(QtWidgets.QPushButton) if b.text() == "Copy").click()
            ring = cmds.ls(selection=True, long=True)[0]
            assert len(geometry.group_copies(ring)) == 8 and "Fitted radius" in widget.status.text(), widget.status.text()
            spins["Count"].setValue(6)
            settle()
            assert len(geometry.group_copies(ring)) == 6, widget.status.text()
            cmds.undo()
            app.processEvents()
            assert len(geometry.group_copies(ring)) == spins["Count"].value() == 8
            spins["Bend"].setValue(0)
            twist = spins["Twist"]
            twist.setValue(-30)
            settle()
            assert not instance.isEnabled() and geometry.copy_recipe(ring)["radial"]["twist"] == -30
            cmds.undo()
            app.processEvents()
            assert twist.value() == 0 and spins["Bend"].value() == 100
            for width, height in [(360, 480), *((w, h) for w in (1000, 1280, 1920, 2560) for h in (720, 1080))]:
                widget.resize(width, height)
                app.processEvents()
                assert spins["Gap"].isVisible() and twist.isVisible() and not copies_box.isVisible()
                assert model_page.horizontalScrollBar().maximum() == 0, (width, height)
                for button in radial_button.parentWidget().findChildren(QtWidgets.QPushButton):
                    assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()), (width, button.text())
            spins["Bend"].setValue(0)
            twist.setValue(40)
            settle()
            source_edit = next(b for b in model_page.findChildren(QtWidgets.QPushButton) if b.text() == "Edit Source")
            outputs = geometry.group_copies(ring)
            ids = [geometry._uuid(path) for path in outputs]
            source = geometry._by_uuid(geometry.copy_recipe(ring)["sources"][0])
            source_edit.click()
            assert source_edit.text() == "Done" and cmds.getAttr(source + ".visibility"), widget.status.text()
            assert cmds.ls(selection=True, long=True) == [source]
            geometry.promote_copy_selection()
            assert cmds.ls(selection=True, long=True) == [source]
            _, targets = bridge.goz_targets(assets.shape_paths([source]))
            assert set(targets[ring]) == set(assets.shape_paths(outputs))

            def world_point(path):
                return tuple(cmds.pointPosition(path + ".vtx[0]", world=True))

            def await_edit(condition):
                deadline = time.monotonic() + 2
                while not condition() and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(0.001)
                assert condition(), (widget.status.text(), [world_point(path) for path in outputs], before_points)

            before_points = [world_point(path) for path in outputs]
            cmds.move(0, 0.5, 0, source + ".vtx[0]", relative=True, objectSpace=True)
            await_edit(lambda: all(world_point(path) != pt for path, pt in zip(outputs, before_points)))
            changed_points = [world_point(path) for path in outputs]
            cmds.undo()
            await_edit(lambda: all(max(abs(a - b) for a, b in zip(world_point(path), pt)) < 1e-5
                                   for path, pt in zip(outputs, before_points)))
            cmds.redo()
            await_edit(lambda: all(max(abs(a - b) for a, b in zip(world_point(path), pt)) < 1e-5
                                   for path, pt in zip(outputs, changed_points)))
            before_vertices = cmds.polyEvaluate(source, vertex=True)
            cmds.polySubdivideFacet(source + ".f[0]", divisions=1, constructionHistory=True)
            after_vertices = cmds.polyEvaluate(source, vertex=True)
            assert after_vertices > before_vertices
            await_edit(lambda: all(cmds.polyEvaluate(path, vertex=True) == after_vertices for path in outputs))
            source_edit.click()
            assert source_edit.text() == "Edit Source" and not cmds.getAttr(source + ".visibility")
            assert cmds.ls(selection=True, long=True) == [ring]
            cmds.undo()
            await_edit(lambda: all(cmds.polyEvaluate(path, vertex=True) == before_vertices for path in outputs))
            cmds.redo()
            await_edit(lambda: all(cmds.polyEvaluate(path, vertex=True) == after_vertices for path in outputs))
            assert [geometry._uuid(path) for path in geometry.group_copies(ring)] == ids
            widget.tabs.setCurrentIndex(4)
            checked, sent = [], []
            original_send, original_review = bridge.goz_send, widget._review
            try:
                widget._review = lambda paths, allow_fix: (checked.append((paths, allow_fix)) or True, "Checked.")
                bridge.goz_send = lambda paths, **_: sent.append(bridge.goz_targets(paths)) or "Sent test pattern."
                click("Objects")
            finally:
                bridge.goz_send, widget._review = original_send, original_review
            assert len(sent) == 1 and not sent[0][0] and list(sent[0][1]) == [ring], sent
            assert len(checked[0][0]) == 8 and checked[0][1] is False, checked
            print("HST_UI_PASS: 9 sizes; contrast, Assets sync, Measure, Model, Radial, Edit Source + Undo, ZBrush Objects, Bridge export, preflight block, history")
        finally:
            page.shutdown()
            widget.close()
            app.processEvents()


if __name__ == "__main__":
    try:
        run()
    finally:
        maya.standalone.uninitialize()
