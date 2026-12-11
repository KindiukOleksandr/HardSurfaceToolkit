"""Maya workspace control and idempotent shelf installation."""

from datetime import datetime
from pathlib import Path
from shutil import copy2

from maya import cmds, mel, OpenMayaUI as omui
from shiboken6 import getCppPointer, isValid

from . import TITLE
from .ui import DOCK_HEIGHT, DOCK_WIDTH, MIN_WIDTH, Toolkit


CONTROL = "HardSurfaceToolkitWorkspace"
SHELF = "HardSurfaceToolkit"
BUTTON_TAG = "HardSurfaceToolkit.launch"
PACKAGE_ROOT = Path(__file__).resolve().parent.parent
_widget = None


def _python_call(function):
    return (f"import sys\np = {str(PACKAGE_ROOT)!r}\n"
            "if p not in sys.path: sys.path.insert(0, p)\n"
            f"from hard_surface_toolkit.dock import {function}\n{function}()")


def build():
    global _widget
    control = omui.MQtUtil.findControl(CONTROL)
    if not control:
        control = omui.MQtUtil.getCurrentParent()
    if not control:
        raise RuntimeError("Maya workspace control is unavailable.")
    if _widget is not None and isValid(_widget):
        return _widget
    _widget = Toolkit()
    omui.MQtUtil.addWidgetToMayaLayout(int(getCppPointer(_widget)[0]), int(control))
    _widget.show()
    return _widget


def show():
    if cmds.about(batch=True):
        raise RuntimeError("Open the Maya desktop to use the toolkit.")
    # uiScript from Python is stored as Python and wrapped in python() by Maya: a MEL python() call here was
    # wrapped twice and failed on restart, leaving the dock empty (2026-12-08). Edit heals saved workspaces.
    script = _python_call("build")
    if cmds.workspaceControl(CONTROL, exists=True):
        cmds.workspaceControl(CONTROL, edit=True, restore=True, uiScript=script)
    else:
        cmds.workspaceControl(CONTROL, label=TITLE, retain=True, loadImmediately=True,
                              initialWidth=DOCK_WIDTH, initialHeight=DOCK_HEIGHT,
                              minimumWidth=MIN_WIDTH, uiScript=script)
    return build()


def install_shelf():
    top = mel.eval("$hstShelfRoot = $gShelfTopLevel")
    if not top:
        raise RuntimeError("Maya Shelf is unavailable.")
    shelves = cmds.shelfTabLayout(top, query=True, childArray=True) or []
    destination = Path(cmds.internalVar(userShelfDir=True)) / f"shelf_{SHELF}.mel"
    if SHELF in shelves:
        shelf = SHELF
        for child in cmds.shelfLayout(shelf, query=True, childArray=True) or []:
            if not cmds.shelfButton(child, exists=True):
                continue
            if cmds.shelfButton(child, query=True, docTag=True) == BUTTON_TAG:
                cmds.shelfTabLayout(top, edit=True, selectTab=shelf)
                return show()
    else:
        if destination.exists():
            raise RuntimeError(f"Shelf file exists but is unloaded: {destination}")
        shelf = cmds.shelfLayout(SHELF, parent=top)
    if destination.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        copy2(destination, destination.with_suffix(f".{stamp}.mel.bak"))
    button = cmds.shelfButton(parent=shelf, label=TITLE, annotation=f"Open {TITLE}",
                              image="commandButton.png", imageOverlayLabel="HST",
                              sourceType="python", command=_python_call("show"), docTag=BUTTON_TAG)
    try:
        if not cmds.saveShelf(shelf, destination.with_suffix("").as_posix()):
            raise RuntimeError("Maya could not save the toolkit shelf.")
    except Exception:
        cmds.deleteUI(button)
        raise
    cmds.shelfTabLayout(top, edit=True, selectTab=shelf)
    return show()
