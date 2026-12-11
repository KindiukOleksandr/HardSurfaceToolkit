"""Drop this file into the Maya viewport to add the Hard Surface Toolkit Shelf button."""

from importlib import reload
from pathlib import Path
import sys


def onMayaDroppedPythonFile(*_):
    setup()


def setup():
    root = str(Path(__file__).resolve().parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    prefix = "hard_surface_toolkit"
    active_dock = sys.modules.get(f"{prefix}.dock")
    if active_dock is not None:
        from maya import cmds
        from shiboken6 import isValid

        widget = active_dock._widget
        if widget is not None and isValid(widget):
            if hasattr(widget, "copy_finish_source"):
                widget.copy_finish_source(refresh=False, select_group=False)
            widget.assets.shutdown()
        if cmds.workspaceControl(active_dock.CONTROL, exists=True):
            cmds.deleteUI(active_dock.CONTROL)
        for name in ("units", "assets", "normals", "geometry", "bridge", "theme", "ladder", "table", "tools", "ui", "dock"):
            loaded = sys.modules.get(f"{prefix}.{name}")
            if loaded is not None:
                reload(loaded)
    from hard_surface_toolkit.bridge import zbrush_plugin_install
    from hard_surface_toolkit.dock import install_shelf
    zbrush_plugin_install()
    return install_shelf()


if __name__ == "__main__":
    setup()
