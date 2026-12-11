"""Run with Maya desktop and isolated preferences. Covers the actual Shelf and dock."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import runpy
import sys
import traceback

from maya import cmds, mel, OpenMayaUI
import maya.api.OpenMaya as om
from PySide6 import QtCore, QtGui, QtWidgets
from shiboken6 import wrapInstance


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("bounds", wintypes.RECT), ("work", wintypes.RECT),
                ("flags", wintypes.DWORD), ("device", wintypes.WCHAR * 32)]


def place_window(main):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                                  ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    monitors = {}

    def info(handle):
        result = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        if not user32.GetMonitorInfoW(handle, ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        return result

    @callback
    def collect(handle, _dc, _rectangle, _data):
        monitor = info(handle)
        monitors[monitor.device] = monitor.work
        return True

    user32.EnumDisplayMonitors(None, None, collect, 0)
    target = next((device for device in monitors if device.endswith("DISPLAY2")), None)
    window = int(main.winId())
    main.showNormal()
    if target:
        area = monitors[target]
        if not user32.SetWindowPos(window, None, area.left, area.top, min(1200, area.right - area.left),
                                   min(800, area.bottom - area.top), 0x4014):
            raise ctypes.WinError(ctypes.get_last_error())
    QtWidgets.QApplication.processEvents()
    actual = info(user32.MonitorFromWindow(window, 2)).device
    if target:
        assert actual == target, (actual, target)
    return actual


def run():
    package = Path(os.environ["HST_TEST_PACKAGE"])
    sys.path.insert(0, str(package))
    main = wrapInstance(int(OpenMayaUI.MQtUtil.mainWindow()), QtWidgets.QWidget)
    screen_name = place_window(main)
    installer = runpy.run_path(str(package / "InstallHardSurfaceToolkit.py"))
    installer["onMayaDroppedPythonFile"]()
    from hard_surface_toolkit import dock

    shelf = cmds.shelfLayout(dock.SHELF, query=True, childArray=True)
    assert len(shelf) == 1
    path = Path(cmds.internalVar(userShelfDir=True)) / f"shelf_{dock.SHELF}.mel"
    assert path.is_file()
    widget = dock.show()
    QtWidgets.QApplication.processEvents()
    assert widget.isVisible() and widget.parent() is not None, (
        main.isVisible(), widget.isHidden(), cmds.workspaceControl(dock.CONTROL, q=True, visible=True))
    panel = next(panel for panel in cmds.getPanel(type="modelPanel") if panel)
    assert cmds.workspaceControl(dock.CONTROL, exists=True)
    cube = cmds.polyCube()[0]
    cmds.select(cube, replace=True)
    QtWidgets.QApplication.processEvents()
    widget.assets._tick()
    assert widget.assets.model.rowCount() == 1
    assert widget.assets.quick_actions[0].text() == "Smart Unlock"
    assert widget.assets.quick_actions[0].isEnabled(), (
        cmds.ls(selection=True, long=True), widget.assets.selection_paths,
        widget.assets.selection_dirty, widget.assets.totals["Scene"].text(),
        widget.assets.totals["Scene"].toolTip(), widget.tabs.currentIndex())
    from hard_surface_toolkit import assets
    meshes = assets.selection()
    assert len(meshes) == 1
    assets.batch(meshes, "Toggle Isolate")
    assert any(cmds.isolateSelect(p, query=True, state=True) for p in cmds.getPanel(type="modelPanel"))
    assets.batch(meshes, "Frame")

    preview = []
    deadline = QtCore.QDeadlineTimer(2500)
    timer = QtCore.QTimer(interval=25)

    def inspect_preview():
        dialog = QtWidgets.QApplication.activeModalWidget()
        if dialog is None:
            return
        output = dialog.findChild(QtWidgets.QPlainTextEdit)
        if output is not None and "Undo to revert" in output.toPlainText():
            preview.append(dialog.windowTitle())
        if preview or deadline.hasExpired():
            dialog.reject()

    timer.timeout.connect(inspect_preview)
    timer.start()
    widget.assets.quick_actions[0].click()
    timer.stop()
    assert preview == ["Smart Unlock"], preview
    strip = cmds.polyCube(name="stripPreviewProbe")[0]
    vertices = cmds.ls(f"{strip}.vtx[*]", flatten=True)
    fixed = [vertex for vertex in vertices if cmds.pointPosition(vertex, local=True)[1] < 0]
    moving = [vertex for vertex in vertices if vertex not in fixed]
    cmds.scale(2, 1, 2, *fixed, relative=True, pivot=(0, 0, 0))
    cmds.select(strip)
    cmds.viewFit()
    cmds.refresh(force=True)
    cmds.select(moving)
    widget.tabs.setCurrentIndex(1)
    model = widget.tabs.currentWidget()
    slider = model.findChild(QtWidgets.QSlider, "hstStripReduction")
    before = [cmds.pointPosition(vertex, local=True) for vertex in vertices]
    slider.setValue(25)
    QtWidgets.QApplication.processEvents()
    overlay = main.findChild(QtWidgets.QWidget, "hstStripOverlay")
    assert overlay and overlay.isVisible(), widget.status.text()
    parent = overlay.parentWidget()
    assert overlay.geometry() == QtCore.QRect(parent.mapToGlobal(QtCore.QPoint()), parent.size())
    assert overlay.isWindow() and overlay.windowFlags() & QtCore.Qt.WindowType.WindowTransparentForInput
    fixed_25, moved_25 = overlay.projected
    assert len(fixed_25) == len(moved_25) == 4, overlay.projected

    def paint(frame):
        painter = QtGui.QPainter(frame)
        overlay.paint_frame(painter, frame.rect())
        painter.end()

    reused = QtGui.QImage(overlay.size(), QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    paint(reused)
    previous = reused.copy()
    fresh = QtGui.QImage(reused.size(), reused.format())
    for value in (50, 75, 99, 25, 99):
        slider.setValue(value)
        QtWidgets.QApplication.processEvents()
        assert overlay.projected[0] == fixed_25
        paint(reused)
        fresh.fill(QtCore.Qt.GlobalColor.transparent)
        paint(fresh)
        assert reused == fresh, f"Preview left pixels from a prior frame at {value}%"
    assert overlay.projected[1] != moved_25 and reused != previous
    assert reused.pixelColor(0, 0).alpha() == 0
    assert [cmds.pointPosition(vertex, local=True) for vertex in vertices] == before
    model.findChild(QtWidgets.QPushButton, "hstStripCancel").click()
    assert overlay.isHidden() and slider.value() == 0
    assert [cmds.pointPosition(vertex, local=True) for vertex in vertices] == before
    from hard_surface_toolkit import geometry

    cap = cmds.polyCube(subdivisionsX=3, subdivisionsZ=3, name="gridSelectionProbe")[0]
    cap_shape, = assets.shape_paths([cap])
    cap_mesh = om.MFnMesh(assets.dag(cap_shape))
    cmds.delete([f"{cap_shape}.f[{i}]" for i in range(cap_mesh.numPolygons)
                 if cap_mesh.getPolygonNormal(i).y > 0.9])
    om.MGlobal.setSelectionMode(om.MGlobal.kSelectComponentMode)
    om.MGlobal.setComponentSelectionMask(om.MSelectionMask(om.MSelectionMask.kSelectMeshEdges))
    edge_pick = om.MSelectionList()
    edge_pick.add(f"{cap_shape}.e[{geometry._border_edges(cap_shape)[0]}]")
    om.MGlobal.setActiveSelectionList(edge_pick)
    assert om.MGlobal.selectionMode() == om.MGlobal.kSelectComponentMode
    selected = cmds.ls(selection=True, long=True)
    assert geometry.fill_holes([cap_shape], "Grid") == 1
    assert om.MGlobal.selectionMode() == om.MGlobal.kSelectComponentMode
    assert cmds.selectType(query=True, polymeshEdge=True)
    assert cmds.ls(selection=True, long=True) == selected

    reference = cmds.polyCube(name="surfaceSnapReference", width=3, height=2, depth=2)[0]
    source = cmds.polyCreateFacet(p=[(0, .8, .2), (.3, .3, .5), (.1, .4, .4)])[0]
    cmds.select(reference)
    snap = {b.accessibleName(): b for b in model.findChildren(QtWidgets.QPushButton)}
    snap["Set Target surface snap"].click()
    cmds.select(reference, source)
    cmds.viewFit()
    cmds.refresh(force=True)
    cmds.select(f"{source}.vtx[0]")
    loop = QtCore.QEventLoop()
    QtCore.QTimer.singleShot(60, loop.quit)
    loop.exec()
    snap_overlay = main.findChild(QtWidgets.QWidget, "hstSurfaceSnapOverlay")
    assert snap_overlay and snap_overlay.isVisible() and len(snap_overlay.projected_markers) == 1, widget.status.text()
    snap_frame = QtGui.QImage(snap_overlay.size(), QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    painter = QtGui.QPainter(snap_frame)
    snap_overlay.paint_frame(painter, snap_frame.rect())
    painter.end()
    assert snap_frame.pixelColor(snap_overlay.projected_markers[0].toPoint()).alpha() > 0
    assert abs(cmds.pointPosition(f"{source}.vtx[0]", world=True)[1] - .8) < 1e-6
    snap["Clear surface snap"].click()
    assert snap_overlay.isHidden()

    cmds.workspaceControl(dock.CONTROL, edit=True, close=True)
    QtWidgets.QApplication.processEvents()
    assert not widget.isVisible()
    exec(cmds.shelfButton(shelf[0], query=True, command=True), {})
    QtWidgets.QApplication.processEvents()
    assert widget.isVisible()
    cmds.deleteUI(dock.CONTROL)
    QtWidgets.QApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
    assert not cmds.workspaceControl(dock.CONTROL, exists=True)
    dock.show()
    assert cmds.workspaceControl(dock.CONTROL, exists=True)
    # uiScript cannot be queried (returns None): read it from a saved layout. Double-wrapped python(python(...))
    # failed on restart and left the dock empty (2026-12-08).
    cmds.workspaceLayoutManager(saveAs="HSTRestoreCheck")
    layout = (Path(cmds.internalVar(userPrefDir=True)) / "workspaces" / "HSTRestoreCheck.json").read_text(encoding="utf-8")
    restore = layout[layout.index('"uiScript"', layout.index(dock.CONTROL)):][:200]
    assert restore.count("python(") == 1, restore
    before_reinstall = dock.show()
    installer["onMayaDroppedPythonFile"]()
    assert cmds.shelfLayout(dock.SHELF, query=True, childArray=True) == shelf
    assert dock.show() is not before_reinstall

    widget = dock.show()
    widget.tabs.setCurrentIndex(2)
    fan_panel = widget.tabs.currentWidget()
    blade = cmds.polyCube(name="EditSourceBlade", width=8.493, height=.102, depth=.259, subdivisionsX=51)[0]
    ring = geometry.copy_transform(assets.shape_paths([blade]), count=5, space="Object",
                                   radial=dict(axis="X", twist=100, radius=.451))
    copies = geometry.group_copies(ring)
    source = geometry.radial_edit_source(ring)
    widget.assets.context_changed.emit("")
    edit_source = next(b for b in fan_panel.findChildren(QtWidgets.QPushButton) if b.text() == "Edit Source")
    edit_source.click()
    assert edit_source.text() == "Done" and cmds.getAttr(source + ".visibility")
    mel.eval("dR_multiCutTool;")
    tool = cmds.currentCtx()
    before = cmds.polyEvaluate(source, vertex=True)
    face = om.MItMeshPolygon(assets.dag(assets.shape_paths([source])[0]))
    edges = face.getEdges()
    cmds.polySplit(source, insertpoint=[(edges[0], 0.5), (edges[2], 0.5)], constructionHistory=True)
    after = cmds.polyEvaluate(source, vertex=True)
    assert after > before

    def wait_for_copies(count):
        deadline = QtCore.QDeadlineTimer(2000)
        while not deadline.hasExpired():
            if all(cmds.polyEvaluate(path, vertex=True) == count for path in copies):
                return
            event_loop = QtCore.QEventLoop()
            QtCore.QTimer.singleShot(25, event_loop.quit)
            event_loop.exec()
        raise AssertionError((count, [cmds.polyEvaluate(path, vertex=True) for path in copies], widget.status.text()))

    wait_for_copies(after)
    assert cmds.currentCtx() == tool
    cmds.undo()
    wait_for_copies(before)
    cmds.redo()
    wait_for_copies(after)
    edit_source.click()
    assert not cmds.getAttr(source + ".visibility")
    return (f"HST_DESKTOP_PASS: Shelf/dock, previews, Grid selection, Edit Source polySplit and Undo/Redo, "
            f"6 copies {before}->{after} verts, context={tool}, display={screen_name}, panel={panel}")


try:
    message = run()
except Exception:
    message = traceback.format_exc()
Path(os.environ["HST_TEST_RESULT"]).write_text(message, encoding="utf-8")
cmds.evalDeferred("from maya import cmds; cmds.quit(force=True)", lowestPriority=True)
