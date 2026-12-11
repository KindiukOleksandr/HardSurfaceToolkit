"""Hard Surface Toolkit bridge inside ZBrush (loaded at startup through ZBRUSH_PLUGIN_PATH). Zplugin > HST Bridge.

Receive: Maya writes .GoZ files plus a request, then posts this button's hotkey to the ZBrush window. Each subtool is
found by name in the open Tool in one step and imported into, instead of GoZ visiting every subtool
(87 subtools: GoZ ~27 s, receiver ~30 ms, 2026-12-11). Unknown names become new subtools.
Send to Maya / Send Visible: export subtools as .GoZ into the shared GoZ project, list them in GoZ_ObjectList.txt
(the format Maya's bridge.goz_receive reads) and call Maya's GoZUpdate over its command port.
"""
import json
import os
import socket
import time
from pathlib import Path

from zbrush import commands as zbc

HOTKEY = "ALT+j"  # Keep in step with bridge.ZB_RECEIVER_VK in Maya.
MENU = "Zplugin:HST Bridge"
MAYA_PORT = ("127.0.0.1", 5555)  # bridge.GOZ_PORT: Maya's MEL command port, opened by the HST panel.
VISIBLE, FOLDER_VISIBLE = 0x1, 0x2  # get_subtool_status masks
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


def _visible(index):
    status = zbc.get_subtool_status(index)
    return bool(status & VISIBLE) and (zbc.get_subtool_folder_index(index) < 0 or bool(status & FOLDER_VISIBLE))


def _export(project, index):
    zbc.select_subtool(index)
    name = zbc.get_title("Tool:ItemInfo").rstrip(".")
    zbc.set_next_filename(str(project / (name + ".GoZ")).replace("\\", "/"))
    zbc.press("Tool:Export")
    return name


def _send(indices):
    if zbc.get_subtool_count() < 1 or not indices:
        zbc.show_note("HST Bridge: no subtool to send.")
        return
    project, active = _project(), zbc.get_active_subtool_index()
    start = time.perf_counter()
    names = [_export(project, i) for i in indices]
    if zbc.get_active_subtool_index() != active:
        zbc.select_subtool(active)
    listing = "".join(str(project / n).replace("\\", "/") + "\n" for n in names)
    (GOZ_ROOT / "GoZBrush" / "GoZ_ObjectList.txt").write_text(listing, encoding="utf-8")
    try:
        with socket.create_connection(MAYA_PORT, timeout=2) as connection:
            connection.sendall(b"GoZUpdate();\n")
    except OSError:
        zbc.show_note("HST Bridge: Maya is not listening. Open the Hard Surface Toolkit panel in Maya, "
                      "then press Send again, or use Bridge > Receive in Maya.")
        return
    zbc.set_notebar_text("HST Bridge: sent {} to Maya in {:.0f} ms".format(
        ", ".join(names), (time.perf_counter() - start) * 1000))


def send_active(sender=""):
    _send([zbc.get_active_subtool_index()])


def send_visible(sender=""):
    _send([i for i in range(zbc.get_subtool_count()) if _visible(i)])


if not zbc.exists(MENU):
    zbc.add_subpalette(MENU, 0)
for label, info, fn, key in (("Receive", "Import meshes sent from Maya (Maya presses it for you)", receive, HOTKEY),
                             ("Send to Maya", "Send the active subtool to Maya", send_active, ""),
                             ("Send Visible", "Send every visible subtool to Maya", send_visible, "")):
    if not zbc.exists(MENU + ":" + label):
        zbc.add_button(MENU + ":" + label, info, fn, hotkey=key)
