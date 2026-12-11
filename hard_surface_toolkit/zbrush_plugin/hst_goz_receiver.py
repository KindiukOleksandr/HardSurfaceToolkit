"""Hard Surface Toolkit: fast GoZ receiver inside ZBrush (loaded at startup through ZBRUSH_PLUGIN_PATH).

Maya writes .GoZ files plus a request, then posts this button's hotkey to the ZBrush window. The receiver finds each
subtool by name in the open Tool in one step and imports into it, instead of GoZ visiting every subtool
(87 subtools: GoZ ~27 s, receiver ~30 ms, 2026-12-11). Unknown names become new subtools.
"""
import json
import os
import time
from pathlib import Path

from zbrush import commands as zbc

HOTKEY = "ALT+j"  # Keep in step with bridge.ZB_RECEIVER_VK in Maya.
MENU = "Zplugin:HST GoZ"
GOZ_ROOT = Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Pixologic"
REQUEST, ACK = "hst_zb_request.json", "hst_zb_ack.json"


def _project():
    return Path((GOZ_ROOT / "GoZBrush" / "GoZ_ProjectPath.txt").read_text(encoding="utf-8").strip())


def _ack(project, data):
    tmp = project / (ACK + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, project / ACK)


def _import(path):
    zbc.set_next_filename(path + ".GoZ")
    zbc.press("Tool:Import")


def receive(sender=""):
    project = _project()
    request = project / REQUEST
    if not request.is_file():
        return
    data = json.loads(request.read_text(encoding="utf-8"))
    request.unlink()
    start = time.perf_counter()
    if zbc.get_subtool_count() < 1:  # No polymesh Tool open: let Maya fall back to GoZ.
        _ack(project, {"id": data["id"], "state": "no_tool"})
        return
    _ack(project, {"id": data["id"], "state": "received"})
    updated, added = [], []
    for path in data["objects"]:
        name = path.rsplit("/", 1)[-1]
        index = zbc.locate_subtool_by_name(name)
        if index >= 0:
            zbc.select_subtool(index)
            updated.append(name)
        else:
            zbc.press("Tool:SubTool:Duplicate")  # Import replaces the copy and names it after the file.
            added.append(name)
        _import(path)
    _ack(project, {"id": data["id"], "state": "done", "updated": updated, "added": added,
                   "ms": round((time.perf_counter() - start) * 1000, 1)})


if not zbc.exists(MENU):
    zbc.add_subpalette(MENU, 0)
if not zbc.exists(MENU + ":Receive"):
    zbc.add_button(MENU + ":Receive", "Import meshes sent from Maya", receive, hotkey=HOTKEY)
