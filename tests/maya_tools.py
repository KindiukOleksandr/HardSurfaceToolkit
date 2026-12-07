"""Tools tab: run, double click, reorder, remove, add, icon size and persistence. Run in mayapy."""

import __main__
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

os.environ.setdefault("QT_QPA_FONTDIR", str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"))

import maya.standalone
from PySide6 import QtCore, QtGui, QtWidgets, QtTest

APP = QtWidgets.QApplication([])
maya.standalone.initialize(name="python")
from maya import mel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hard_surface_toolkit.theme import COLORS, GAP, SMALL_GAP, TOOL_ICON, TOOL_ICON_RANGE, stylesheet
from hard_surface_toolkit.tools import ToolsPage, shelf_button_of

ENTRIES = [
    {"label": "Mel tool", "image": "polyMerge.png", "overlay": "", "command": "global int $hstToolHit; $hstToolHit += 1;",
     "source": "mel", "double": "global int $hstToolHit; $hstToolHit += 10;"},
    {"label": "Py tool", "image": "pythonFamily.png", "overlay": "PY", "command": "hst_tool_hit = 'py'",
     "source": "python", "double": ""},
    {"label": "Broken", "image": "missing_icon.png", "overlay": "", "command": "hstNoSuchProc;", "source": "mel", "double": ""},
]


def run():
    statuses = []

    def runner(operation):
        try:
            statuses.append(operation())
        except Exception as error:  # the toolkit runner reports errors; the page must not crash
            statuses.append(f"error: {error}")

    with TemporaryDirectory() as folder:
        settings = QtCore.QSettings(str(Path(folder) / "t.ini"), QtCore.QSettings.Format.IniFormat)
        page = ToolsPage(settings, runner)
        assert page.grid.count() == 0 and page.size.value() == TOOL_ICON  # no Maya UI: no shelf to import
        page.add_entries(ENTRIES)
        page.resize(360, 400)
        page.show()
        APP.processEvents()
        grid = page.grid

        def click(row, double=False):
            rect = grid.visualItemRect(grid.item(row))
            QtTest.QTest.mouseClick(grid.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=rect.center())
            if double:
                QtTest.QTest.mouseDClick(grid.viewport(), QtCore.Qt.MouseButton.LeftButton, pos=rect.center())

        click(0)
        assert mel.eval("global int $hstToolHit; $tmp = $hstToolHit") == 1, statuses
        click(1)
        assert getattr(__main__, "hst_tool_hit", None) == "py" and statuses[-1] == "Ran Py tool", statuses
        click(0, double=True)
        assert mel.eval("global int $hstToolHit; $tmp = $hstToolHit") >= 12, statuses  # clicks + double-click command
        click(2)
        assert statuses[-1].startswith("error"), statuses
        assert not grid.item(2).icon().isNull()  # missing image still gets a drawn placeholder

        grid.model().moveRow(QtCore.QModelIndex(), 2, QtCore.QModelIndex(), 0)
        grid.changed.emit()
        assert [e["label"] for e in json.loads(settings.value("tools/items"))] == ["Broken", "Mel tool", "Py tool"]
        grid.item(0).setSelected(True)
        page.remove_selected()
        assert [e["label"] for e in page.entries()] == ["Mel tool", "Py tool"]

        grid.dropped.emit(dict(ENTRIES[1], label="Dropped"), 0)  # a shelf button dropped in lands at the drop row
        assert page.entries()[0]["label"] == "Dropped" and json.loads(settings.value("tools/items"))[0]["label"] == "Dropped"
        page.grid.item(0).setSelected(True)
        page.remove_selected()
        assert shelf_button_of(grid) is None and shelf_button_of(None) is None
        assert max(s.width() for s in grid.item(0).icon().availableSizes()) == TOOL_ICON_RANGE[1]  # 32 px images upscaled
        assert not page.strip.isVisibleTo(page) or settings.value("tools/docked", type=bool)
        page.dock.setChecked(True)  # docked strip shares the grid's model and runs on click
        assert page.strip.model() is grid.model() and settings.value("tools/docked", type=bool)
        page.strip.clicked.emit(page.strip.model().index(1, 0))
        assert statuses[-1] == "Ran Py tool", statuses
        page.size.setValue(TOOL_ICON_RANGE[1])
        APP.processEvents()
        grid.doItemsLayout()
        assert grid.iconSize().width() == TOOL_ICON_RANGE[1] and grid.visualItemRect(grid.item(0)).width() >= TOOL_ICON_RANGE[1], (grid.iconSize(), grid.visualItemRect(grid.item(0)), grid.gridSize())
        page.close()

        again = ToolsPage(settings, runner)
        assert [e["label"] for e in again.entries()] == ["Mel tool", "Py tool"] and again.size.value() == TOOL_ICON_RANGE[1]
        assert again.dock.isChecked() and again.strip.width() == TOOL_ICON_RANGE[1] + 2 * GAP + 1, again.strip.width()
        again.deleteLater()

        # Even side gaps: placeholder icons (missing images) are solid control-color squares, measured in a full row.
        host = QtWidgets.QWidget()
        host.setStyleSheet(stylesheet())
        row = QtWidgets.QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        even = ToolsPage(QtCore.QSettings(str(Path(folder) / "gaps.ini"), QtCore.QSettings.Format.IniFormat), runner)
        row.addWidget(even.strip)
        row.addWidget(even, 1)
        even.add_entries([dict(ENTRIES[2], image="none.png", label=f"t{i}") for i in range(30)])
        even.dock.setChecked(True)
        want = QtGui.QColor(COLORS["control"]).rgb() & 0xFFFFFF
        for width, size in ((360, 32), (500, 48)):
            even.size.setValue(size)
            host.resize(width, 300)
            host.show()
            for _ in range(4):
                APP.processEvents()
            for view, y in ((even.strip, even.strip.visualRect(even.strip.model().index(0, 0)).center().y()),
                            (even.grid, even.grid.visualItemRect(even.grid.item(0)).center().y())):
                image = view.viewport().grab().toImage()
                xs = [x for x in range(image.width()) if image.pixel(x, y) & 0xFFFFFF == want]
                left, right = min(xs), image.width() - 1 - max(xs)
                assert abs(left - right) <= 1, (view.objectName(), width, size, left, right)
        host.deleteLater()
    print("HST_TOOLS_PASS: run, double click, error report, reorder, remove, icon size, persistence, even gaps")


if __name__ == "__main__":
    try:
        run()
    finally:
        maya.standalone.uninitialize()
