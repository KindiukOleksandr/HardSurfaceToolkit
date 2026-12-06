"""Run with Maya desktop and isolated preferences. Covers the actual Shelf and dock."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import runpy
import sys
import traceback

from maya import cmds, mel, OpenMayaUI
from PySide6 import QtCore, QtWidgets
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
    before_reinstall = dock.show()
    installer["onMayaDroppedPythonFile"]()
    assert cmds.shelfLayout(dock.SHELF, query=True, childArray=True) == shelf
    assert dock.show() is not before_reinstall
    return f"HST_DESKTOP_PASS: Shelf install/reload, dock lifecycle, Smart Unlock preview, isolate/frame, display={screen_name}, panels={panel}"


try:
    message = run()
except Exception:
    message = traceback.format_exc()
Path(os.environ["HST_TEST_RESULT"]).write_text(message, encoding="utf-8")
cmds.quit(force=True)
