"""ZBrush exchange: versioned manual packages and live GoZ round trips."""
from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import time
import uuid

from maya import cmds, mel
from maya.api import OpenMaya as om

from . import geometry
from .assets import FACE_MASK, ROLE_ATTR, ROLES, components, dag, kept_selection, shape_paths
from .units import SCENE_CENTIMETERS_PER_UNIT as CM_PER_UNIT

ID_ATTR = "hstAssetId"
BAKE_ROLES = ("HP", "LP", "CAGE")
SCHEMA = 1
FBX_SETTINGS = ("FBXResetExport; FBXExportSmoothingGroups -v true; FBXExportHardEdges -v false; "
                "FBXExportTangents -v true; FBXExportSmoothMesh -v false; FBXExportInputConnections -v false; "
                "FBXExportEmbeddedTextures -v false; FBXExportCameras -v false; FBXExportLights -v false;")
FORMATS = {"OBJ": ("objExport", "OBJexport", ".obj"), "FBX": ("fbxmaya", "FBX export", ".fbx")}
SHORT_ID_LENGTH = 12  # hex characters in package folder, namespace and file suffixes


def _shape(path):
    matches = cmds.ls(path, long=True, type="mesh") or []
    if len(matches) != 1 or cmds.getAttr(matches[0] + ".intermediateObject"):
        raise ValueError("Select a unique, non-intermediate mesh shape: " + path)
    return matches[0]


def _set(node, attr, value):
    if not cmds.attributeQuery(attr, node=node, exists=True):
        cmds.addAttr(node, longName=attr, dataType="string")
    cmds.setAttr(node + "." + attr, value, type="string")


def _get(node, attr):
    return cmds.getAttr(node + "." + attr) if cmds.attributeQuery(attr, node=node, exists=True) else ""


def _role(role):
    if role not in ROLES:
        raise ValueError("Role must be " + ", ".join(ROLES))


def tag(paths, role):
    """Assign role; existing asset IDs retain SRC/HP/LP pairing."""
    _role(role)
    shapes = [_shape(p) for p in paths]
    if not shapes:
        raise ValueError("Select at least one mesh")
    for shape in shapes:
        if cmds.referenceQuery(shape, isNodeReferenced=True):
            raise ValueError("Referenced assets already have persisted roles; tag a local mesh")
    for shape in shapes:
        _set(shape, ID_ATTR, _get(shape, ID_ATTR) or uuid.uuid4().hex)
        _set(shape, ROLE_ATTR, role)
    return "Tagged {} mesh(es) as {}".format(len(shapes), role)


def _atomic(path, data):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=".manifest-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _mesh_fn(shape):
    return om.MFnMesh(dag(shape))


def _measure(shape):
    parent = cmds.listRelatives(shape, parent=True, fullPath=True)[0]
    return {"bounds": cmds.exactWorldBoundingBox(shape), "vertices": cmds.polyEvaluate(shape, vertex=True),
            "faces": cmds.polyEvaluate(shape, face=True), "world_matrix": cmds.xform(parent, query=True, worldSpace=True, matrix=True)}


def _snapshot(shape, name):
    """Copy evaluated geometry with baked world coordinates, without source history."""
    transform = cmds.createNode("transform", name=name)
    try:
        selection = om.MSelectionList()
        selection.add(transform)
        source = _mesh_fn(shape)
        copied = om.MFnMesh().copy(source.object(), selection.getDependNode(0))
        om.MFnMesh(copied).setPoints(source.getPoints(om.MSpace.kWorld), om.MSpace.kObject)
        cmds.sets(transform, edit=True, forceElement="initialShadingGroup")
        # Mirrored source (negative scale): baked world points turn the faces inside out; restore the winding.
        if source.dagPath().inclusiveMatrix().det4x4() < 0:
            cmds.polyNormal(transform, normalMode=0, userNormalMode=0, constructionHistory=False)
        geometry.remove_creases(transform)  # zero entries (Maya crease tools, older Uncrease) reach ZBrush as creases
    except Exception:
        cmds.delete(transform)
        raise
    return transform


def _export(node, path, file_format):
    plugin, translator, _ = FORMATS[file_format]
    if not cmds.pluginInfo(plugin, query=True, loaded=True):
        cmds.loadPlugin(plugin, quiet=True)
    cmds.select(node, replace=True)
    if file_format == "OBJ":
        cmds.file(str(path), force=True, options="groups=1;ptgroups=1;materials=0;smoothing=1;normals=1",
                  type=translator, exportSelected=True, preserveReferences=False)
    else:
        # Fixed FBX settings, independent of the user's last manual export; their settings are restored.
        mel.eval("FBXPushSettings")
        try:
            mel.eval(FBX_SETTINGS)
            mel.eval('FBXExport -f "{}" -s'.format(path.as_posix()))
        finally:
            mel.eval("FBXPopSettings")
    if not path.is_file() or not path.stat().st_size:
        raise RuntimeError("Exporter did not write geometry: " + str(path))


def send(paths, directory, role="SRC", file_format="OBJ", triangulate=False):
    """Export world-space snapshots and an immutable version manifest. Return its path."""
    file_format = file_format.upper()
    if file_format not in FORMATS:
        raise ValueError("Choose OBJ or FBX")
    _role(role)
    shapes = [_shape(p) for p in paths]
    if not shapes:
        raise ValueError("Select at least one mesh")
    # References retain their original role and ID, without reference edits.
    local = [s for s in shapes if not cmds.referenceQuery(s, isNodeReferenced=True)]
    if local:
        tag(local, role)
    for shape in shapes:
        if not _get(shape, ID_ATTR) or _get(shape, ROLE_ATTR) != role:
            raise ValueError("Mesh role differs from export role: " + shape)
    keys = [(_get(s, ID_ATTR), role) for s in shapes]
    if len(keys) != len(set(keys)):
        raise ValueError("Duplicate asset/role; select one version of each asset")
    root = Path(directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    version = uuid.uuid4().hex
    package = root / ("exchange_" + version[:SHORT_ID_LENGTH])
    package.mkdir()
    selection = cmds.ls(selection=True, long=True) or []
    manifest = {"schema": SCHEMA, "version": version, "unit": cmds.currentUnit(query=True, linear=True), "obj_geometry_unit": "cm",
                "up_axis": cmds.upAxis(query=True, axis=True), "space": "world", "transport": "manual", "format": file_format,
                "triangulated": triangulate, "assets": []}
    try:
        for shape in shapes:
            asset_id = _get(shape, ID_ATTR)
            name = re.sub(r"[^A-Za-z0-9_]", "_", shape.rsplit("|", 1)[-1])
            filename = "{}_{}{}".format(asset_id, role, FORMATS[file_format][2])
            temporary = _snapshot(shape, "hstExchangeSnapshot")
            try:
                if triangulate:
                    cmds.polyTriangulate(temporary, constructionHistory=False)
                _export(temporary, package / filename, file_format)
            finally:
                cmds.delete(temporary)
            manifest["assets"].append({"id": asset_id, "role": role, "name": name, "source": shape,
                                       "file": filename, "measurement": _measure(shape)})
        destination = package / "manifest.json"
        _atomic(destination, manifest)
        return str(destination)
    finally:
        cmds.select(selection, replace=True) if selection else cmds.select(clear=True)


def _load_manifest(path):
    with open(path, encoding="utf-8") as stream:
        data = json.load(stream)
    if data.get("schema") != SCHEMA or data.get("space") != "world" or data.get("unit") not in CM_PER_UNIT:
        raise ValueError("Unsupported exchange manifest")
    if not isinstance(data.get("assets"), list) or not data["assets"]:
        raise ValueError("Manifest has no assets")
    for asset in data["assets"]:
        if not re.fullmatch(r"[a-f0-9]{32}", asset.get("id", "")) or Path(asset.get("file", "")).name != asset.get("file"):
            raise ValueError("Invalid manifest asset ID or filename")
    if data.get("up_axis") != cmds.upAxis(query=True, axis=True):
        raise ValueError("Match the source up axis before receiving this package")
    return data


def receive(manifest_path, exchange_path, role="HP"):
    """Import a new version in an isolated namespace. HP becomes a native Maya reference."""
    _role(role)
    manifest = _load_manifest(manifest_path)
    exchange = Path(exchange_path).expanduser().resolve()
    assets = manifest["assets"]
    if exchange.is_file() and len(assets) != 1:
        raise ValueError("A multi-asset manifest requires a directory with matching filenames")
    files = [exchange / a["file"] if exchange.is_dir() else exchange for a in assets]
    if any(not p.is_file() or p.suffix.lower() not in (".obj", ".fbx") for p in files):
        raise ValueError("Provide an existing OBJ/FBX file for each manifest asset")
    selection = cmds.ls(selection=True, long=True) or []
    reports = []
    try:
        for asset, path in zip(assets, files):
            namespace = "hst_" + uuid.uuid4().hex[:SHORT_ID_LENGTH]
            plugin = "objExport" if path.suffix.lower() == ".obj" else "fbxmaya"
            if not cmds.pluginInfo(plugin, query=True, loaded=True):
                cmds.loadPlugin(plugin, quiet=True)
            fbx = plugin == "fbxmaya"
            if fbx:  # default "add and update" merges into same-named scene nodes; always add, restore user settings
                mel.eval("FBXPushSettings; FBXResetImport; FBXImportMode -v add;")
            try:
                imported = cmds.file(str(path), i=True, namespace=namespace, returnNewNodes=True,
                                     ignoreVersion=True, executeScriptNodes=False)
            finally:
                if fbx:
                    mel.eval("FBXPopSettings")
            meshes = [n for n in imported if cmds.objExists(n) and cmds.nodeType(n) == "mesh" and not cmds.getAttr(n + ".intermediateObject")]
            if not meshes:
                raise ValueError("Exchange file contains no polygon meshes")
            roots = [n for n in imported if cmds.objExists(n) and cmds.nodeType(n) == "transform" and not cmds.listRelatives(n, parent=True)]
            group = cmds.group(roots, name=namespace + ":" + role)
            # Maya OBJ translator uses internal centimeters, independent of scene display units.
            current_shapes = cmds.listRelatives(group, allDescendents=True, fullPath=True, type="mesh") or []
            for mesh in current_shapes:
                _set(mesh, ID_ATTR, asset["id"])
                _set(mesh, ROLE_ATTR, role)
            measurement = {"bounds": cmds.exactWorldBoundingBox(current_shapes), "vertices": sum(cmds.polyEvaluate(s, vertex=True) for s in current_shapes)}
            current_unit = cmds.currentUnit(query=True, linear=True)
            source_cm = [value * CM_PER_UNIT[manifest["unit"]]
                         for value in asset["measurement"]["bounds"]]
            result_cm = [value * CM_PER_UNIT[current_unit] for value in measurement["bounds"]]
            extent_delta = [abs((result_cm[axis + 3] - result_cm[axis])
                                - (source_cm[axis + 3] - source_cm[axis])) for axis in range(3)]
            center_delta = [abs((result_cm[axis + 3] + result_cm[axis])
                                - (source_cm[axis + 3] + source_cm[axis])) / 2 for axis in range(3)]
            if role == "HP":
                native = Path(manifest_path).resolve().parent / (asset["id"] + "_HP_" + uuid.uuid4().hex[:SHORT_ID_LENGTH] + ".ma")
                cmds.select(group, replace=True)
                cmds.file(str(native), force=True, type="mayaAscii", exportSelected=True, preserveReferences=False)
                cmds.delete(group)
                cmds.file(str(native), reference=True, namespace=namespace + "_ref", executeScriptNodes=False)
            receipt = {"schema": SCHEMA, "source_manifest": str(Path(manifest_path).resolve()), "id": asset["id"],
                       "role": role, "exchange_file": str(path), "unit": current_unit,
                       "source_unit": manifest["unit"], "measurement": measurement, "source_measurement": asset["measurement"],
                       "extent_delta_cm": extent_delta, "center_delta_cm": center_delta,
                       "native_reference": str(native) if role == "HP" else None}
            receipt_path = Path(manifest_path).resolve().parent / ("receive_" + uuid.uuid4().hex + ".json")
            _atomic(receipt_path, receipt)
            reports.append(str(receipt_path))
        return "Received {} {} asset(s). Reports: {}".format(len(reports), role, "; ".join(reports))
    finally:
        cmds.select(selection, replace=True) if selection else cmds.select(clear=True)


def bake(paths, directory, file_format="FBX", triangulate=False):
    """Export complete HP/LP pairs, plus an optional CAGE, sharing asset IDs and world-space alignment."""
    shapes = [_shape(p) for p in paths]
    pairs = {}
    for shape in shapes:
        role, asset_id = _get(shape, ROLE_ATTR), _get(shape, ID_ATTR)
        if role not in BAKE_ROLES or not asset_id:
            raise ValueError("Bake export requires tagged HP, LP and optional CAGE meshes")
        if role in pairs.setdefault(asset_id, {}):
            raise ValueError("Multiple versions of the same asset/role selected")
        pairs[asset_id][role] = shape
    if not pairs or any(not {"HP", "LP"} <= set(pair) for pair in pairs.values()):
        raise ValueError("Select one matching HP and LP mesh per asset")
    results = [send([pair[role]], directory, role, file_format, triangulate)
               for pair in pairs.values() for role in BAKE_ROLES if role in pair]
    return "Exported {} bake pair(s): {}".format(len(pairs), "; ".join(results))


def preflight(paths, triangulate=False):
    """Checks before a bake/exchange export: [(severity, message, [paths])]. Errors block the export."""
    shapes = [_shape(p) for p in paths]
    found = []

    def add(severity, message, items):
        if items:
            found.append((severity, message, items))

    roles = {shape: (_get(shape, ROLE_ATTR), _get(shape, ID_ATTR)) for shape in shapes}
    add("Error", "LP or CAGE without UVs", [s for s, (role, _) in roles.items()
                                            if role in ("LP", "CAGE") and not _mesh_fn(s).numUVs()])
    lows = {asset: s for s, (role, asset) in roles.items() if role == "LP" and asset}
    add("Error", "CAGE topology differs from its LP", [
        s for s, (role, asset) in roles.items() if role == "CAGE" and asset in lows
        and _topology(s) != _topology(lows[asset])])
    issues = {}
    for issue, severity, components in geometry.diagnose(shapes):
        owners = sorted({component.split(".", 1)[0] for component in components})
        if severity == "Error" or (issue == "N-gons" and not triangulate):
            issues.setdefault(("Error" if severity == "Error" else "Warning", issue), []).extend(owners)
    for (severity, issue), owners in issues.items():
        add(severity, issue + (" (bakers triangulate them differently)" if issue == "N-gons" else ""), owners)
    return sorted(found, key=lambda item: item[0] != "Error")


def toggle_hp(paths):
    parents = set()
    for path in paths:
        shape = _shape(path)
        if _get(shape, ROLE_ATTR) == "HP":
            parents.add(cmds.listRelatives(shape, parent=True, fullPath=True)[0])
    if not parents:
        raise ValueError("Select at least one HP mesh")
    visible = not any(cmds.getAttr(p + ".visibility") for p in parents)
    for parent in parents:
        cmds.setAttr(parent + ".visibility", visible)
    return "{} {} HP mesh(es)".format("Showed" if visible else "Hid", len(parents))


# GoZ: drives the official ZBrush GoZ transport (gozMaya plug-in, GoZ_ObjectList.txt, port 5555).
GOZ_ROOT = Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Pixologic"
GOZ_PLUGIN = GOZ_ROOT / "GoZApps" / "Maya" / "Maya{}" / "gozMaya.mll"
GOZ_PORT = "127.0.0.1:5555"
GOZ_MAP = "hst_goz_map.json"
GOZ_PREFIX = "hst_"
GOZ_MESH_PREFIX = "GoZMesh_"
GOZ_HEADER_BYTES, GOZ_FACES, GOZ_CREASES = 32, 0x4E21, 0x9C42  # .GoZ layout (probed 2026-12-08)
GOZ_POLYPAINT = 0x88B9
GOZ_UNSET_COLOR = (-1.0, -1.0, -1.0, -1.0)
GOZ_NEUTRAL_COLOR = (1.0, 1.0, 1.0, 1.0)
PIECE_SUFFIX = "_piece"
MERGE_DISTANCE_CM = .001
GOZ_LEFTOVERS = ("shadingEngine", "lambert", "blinn", "phong", "materialInfo", "objectSet")
# Fast path: HST Bridge plugin in an open ZBrush (zbrush_plugin/hst_bridge.py) finds each subtool by name instead of
# GoZ visiting every subtool (87 subtools: GoZ ~27 s, receiver ~30 ms, 2026-12-11). Posted ALT+J reaches ZBrush
# without focus; ALT+J matches the receiver's HOTKEY.
ZB_PLUGIN_DIR = Path(__file__).resolve().parent / "zbrush_plugin"
ZB_WINDOW_CLASS = "ZBrush"
ZB_RECEIVER_VK = 0x4A
ZB_REQUEST, ZB_ACK = "hst_zb_request.json", "hst_zb_ack.json"
ZB_ACK_TIMEOUT_S = 2.0
ZB_ACCEPTED = ("received", "done")
ZB_PLUGIN_VAR = "ZBRUSH_PLUGIN_PATH"


def _goz_project():
    if not (GOZ_ROOT / "GoZBrush" / "GoZBrushFromApp.exe").is_file():
        raise RuntimeError("ZBrush GoZ is not installed: " + str(GOZ_ROOT))
    plugin = Path(str(GOZ_PLUGIN).format(cmds.about(majorVersion=True)))
    if not cmds.pluginInfo("gozMaya", query=True, loaded=True):
        if not plugin.is_file():
            raise RuntimeError("GoZ has no plug-in for this Maya version: " + str(plugin))
        cmds.loadPlugin(str(plugin), quiet=True)
    project = Path((GOZ_ROOT / "GoZBrush" / "GoZ_ProjectPath.txt").read_text(encoding="utf-8").strip())
    project.mkdir(parents=True, exist_ok=True)
    return project


def _goz_map(project, update=None):
    path = project / GOZ_MAP
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if update:
        data.update(update)
        _atomic(path, data)
    return data


def goz_listen():
    """Let the ZBrush GoZ button push meshes straight into this Maya session."""
    mel.eval('global proc GoZUpdate() { python("import hard_surface_toolkit.bridge as b; b.goz_update()"); }')
    if cmds.about(batch=True):
        return
    try:
        if not cmds.commandPort(GOZ_PORT, query=True):
            cmds.commandPort(name=GOZ_PORT, sourceType="mel")
    except (RuntimeError, TypeError):
        cmds.warning("HST GoZ: port {} is busy (another Maya?). Use Bridge > Receive.".format(GOZ_PORT))


def goz_update():
    try:
        message = goz_receive()
    except Exception as error:
        cmds.warning("HST GoZ: {}".format(error))
        return
    print("HST GoZ: " + message)
    if not cmds.about(batch=True):
        cmds.inViewMessage(assistMessage="GoZ: " + message, position="topCenter", fade=True)


def _goz_name(shape, taken, reserved=()):
    return _goz_unique_name(cmds.listRelatives(shape, parent=True, fullPath=True)[0], taken, reserved=reserved)


def _goz_unique_name(node, taken, suffix="", reserved=()):
    leaf = node.rsplit("|", 1)[-1].rsplit(":", 1)[-1]
    base = GOZ_PREFIX + re.sub(r"[^A-Za-z0-9_]", "_", leaf) + suffix
    name, index = base, 1
    while name in taken or name in reserved or cmds.objExists(name):
        index += 1
        name = "{}{}".format(base, index)
    taken.add(name)
    return name


def _goz_append_subtools():
    """IMPORT_AS_SUBTOOL=FALSE makes ZBrush replace the active subtool with every new mesh."""
    config = GOZ_ROOT / "GoZBrush" / "GoZ_Config.txt"
    text = config.read_text(encoding="utf-8") if config.is_file() else ""
    fixed, count = re.subn(r"(?m)^(IMPORT_AS_SUBTOOL\s*=\s*)\w+", r"\g<1>TRUE", text)
    if not count:
        fixed = text.rstrip("\n") + ("\n" if text else "") + "IMPORT_AS_SUBTOOL\t=\tTRUE\n"
    if fixed != text:
        config.write_text(fixed, encoding="utf-8")


def _ngons(shape):
    return sum(1 for c in _mesh_fn(shape).getVertices()[0] if c > 4)


@contextmanager
def _progress(total, title):
    """Maya's main progress bar and wait cursor around a GoZ batch; yields step(status). No UI in batch mode.
    A single plug-in call (gozMaya -i of a heavy mesh) cannot report inside itself: the bar moves per stage."""
    if cmds.about(batch=True):
        yield lambda status: None
        return
    bar = mel.eval("$hstTemp = $gMainProgressBar")
    cmds.progressBar(bar, edit=True, beginProgress=True, isInterruptable=False, status=title, maxValue=max(total, 1))
    cmds.waitCursor(state=True)
    try:
        yield lambda status: cmds.progressBar(bar, edit=True, step=1, status=status)
    finally:
        cmds.waitCursor(state=False)
        cmds.progressBar(bar, edit=True, endProgress=True)


def _goz_chunks(data):
    """{tag: (offset, size)} of a .GoZ (u32 tag, u32 size incl. header) and the offset of its zero end tag."""
    chunks, offset = {}, GOZ_HEADER_BYTES
    while offset + 8 <= len(data):
        tag, size = struct.unpack_from("<II", data, offset)
        if not tag or size < 8:
            break
        chunks[tag] = (offset, size)
        offset += size
    return chunks, offset


def _goz_creases(path, shape):
    """gozMaya drops the crease flag of a triangle's closing edge (probe 2026-12-08), so a crease between two
    triangles or on a triangle border never reached ZBrush. Rewrite the flags from Maya's creases over the faces
    gozMaya wrote: one byte per face, 2 bits per face edge (corner k to k+1), 1 = creased. Split n-gon diagonals
    are never creased. A triangle is stored as a quad with a -1 corner; gozMaya reads neither slot 2 nor 3 as its
    closing edge, so that edge sets both (slot 3 cannot name another edge)."""
    mesh = _mesh_fn(shape)
    try:
        ids, values = mesh.getCreaseEdges()
    except RuntimeError:  # never creased
        return
    creased = {frozenset(mesh.getEdgeVertices(e)) for e, value in zip(ids, values) if value > 0}
    if not creased:
        return
    data = bytearray(path.read_bytes())
    chunks, end = _goz_chunks(data)
    start = chunks[GOZ_FACES][0]
    count = struct.unpack_from("<Q", data, start + 8)[0]
    flags = bytearray(count)
    for face in range(count):
        corners = [v for v in struct.unpack_from("<4i", data, start + 16 + 16 * face) if v >= 0]
        for slot, vertex in enumerate(corners):
            if frozenset((vertex, corners[(slot + 1) % len(corners)])) in creased:
                flags[face] |= 1 << (2 * slot) | (1 << 6 if slot == 2 == len(corners) - 1 else 0)
    # ponytail: both triangle slots until a live ZBrush check settles which one ZBrush reads (2026-12-08)
    chunk = struct.pack("<IIQ", GOZ_CREASES, 16 + count, count) + flags
    offset, size = chunks.get(GOZ_CREASES, (end, 0))
    data[offset:offset + size] = chunk
    path.write_bytes(bytes(data))


def _goz_launch(project, names, launch, ngons=0, restore_ngons=True):
    objects = [str(project / n).replace("\\", "/") for n in names]
    (GOZ_ROOT / "GoZBrush" / "GoZ_ObjectList.txt").write_text("\n".join(objects) + "\n", encoding="utf-8")
    (GOZ_ROOT / "GoZBrush" / "GoZ_Application.txt").write_text("Maya", encoding="utf-8")
    _goz_append_subtools()
    goz_listen()
    status = "Sent to ZBrush through GoZ: "
    if launch:
        if _zbrush_receive(project, objects) in ZB_ACCEPTED:
            status = "HST > ZBrush importing: "
        else:
            subprocess.Popen([str(GOZ_ROOT / "GoZBrush" / "GoZBrushFromApp.exe")], cwd=str(GOZ_ROOT / "GoZBrush"))
    note = f"; {ngons} n-gons split into quads/tris" if ngons else ""
    if ngons and restore_ngons:
        note += " (restored on return if topology is kept)"
    return status + ", ".join(names) + note


def _post_alt_key(window, vk):
    """ALT+key as ZBrush reads it from its message queue: posted, so ZBrush needs no focus."""
    post = ctypes.windll.user32.PostMessageW
    char = ord(chr(vk).lower())
    for message, wparam, lparam in ((0x104, 0x12, 0x20380001), (0x104, vk, 0x20250001), (0x106, char, 0x20250001),
                                    (0x105, vk, 0xE0250001), (0x101, 0x12, 0xC0380001)):
        post(window, message, wparam, lparam)


def _zbrush_window():
    return ctypes.windll.user32.FindWindowW(ZB_WINDOW_CLASS, None)


def _zbrush_receive(project, objects):
    """Hand the sent meshes to the HST Bridge plugin in an open ZBrush. Returns its answer state
    ("received", "done", "no_tool") or None when ZBrush is closed or did not answer: then use GoZ."""
    window = _zbrush_window()
    if not window:
        return None
    request_id, ack = uuid.uuid4().hex, project / ZB_ACK
    ack.unlink(missing_ok=True)
    _atomic(project / ZB_REQUEST, {"id": request_id, "objects": objects})
    _post_alt_key(window, ZB_RECEIVER_VK)
    deadline = time.monotonic() + ZB_ACK_TIMEOUT_S
    while time.monotonic() < deadline:
        try:
            answer = json.loads(ack.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            answer = {}
        if answer.get("id") == request_id:
            return answer.get("state")
        time.sleep(.05)
    (project / ZB_REQUEST).unlink(missing_ok=True)  # A late hotkey then finds no request and imports nothing.
    return None


def _zbrush_plugin_paths():
    """ZBrush startup plugin folders from the user environment (the Maya process may hold a stale copy)."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return [p for p in winreg.QueryValueEx(key, ZB_PLUGIN_VAR)[0].split(os.pathsep) if p]
    except FileNotFoundError:
        return []


def _zbrush_plugin_installed():
    return any(os.path.normcase(p) == os.path.normcase(str(ZB_PLUGIN_DIR)) for p in _zbrush_plugin_paths())


def zbrush_plugin_install():
    """Point ZBrush's startup plugin path (user environment) at the HST Bridge plugin. ZBrush loads it on next start."""
    import winreg
    if _zbrush_plugin_installed():
        return "HST Bridge is already installed for ZBrush. Restart ZBrush if Zplugin > HST Bridge is missing."
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, ZB_PLUGIN_VAR, 0, winreg.REG_EXPAND_SZ,
                          os.pathsep.join(_zbrush_plugin_paths() + [str(ZB_PLUGIN_DIR)]))
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, "Environment", 2, 1000, None)
    return "HST Bridge installed for ZBrush. Restart ZBrush to load Zplugin > HST Bridge."


def zbrush_status(check=False):
    """One line for the Bridge panel. check: ask the plugin in an open ZBrush to answer (no mesh is sent)."""
    if not _zbrush_plugin_installed():
        return "Not installed: click Install, then restart ZBrush"
    if not _zbrush_window():
        return "Installed; ZBrush is closed"
    if not check:
        return "Installed; ZBrush is open"
    state = _zbrush_receive(_goz_project(), [])
    if state == "no_tool":
        return "Connected; open a PolyMesh tool in ZBrush"
    return "Connected" if state in ZB_ACCEPTED else "No answer: restart ZBrush once to load HST Bridge"


def _goz_fill_unpainted(shape):
    """gozMaya encodes unassigned vertices of a sparse color set as yellow."""
    mesh = _mesh_fn(shape)
    current = mesh.currentColorSetName()
    if not current:
        return
    colors = mesh.getVertexColors(current, om.MColor(GOZ_UNSET_COLOR))
    unset = [index for index, color in enumerate(colors) if tuple(color) == GOZ_UNSET_COLOR]
    if unset:
        mesh.setVertexColors([om.MColor(GOZ_NEUTRAL_COLOR)] * len(unset), unset)


@contextmanager
def _goz_snapshot(shapes, name):
    snapshots = []
    try:
        for shape in shapes:
            snapshots.append(_snapshot(shape, name))
        if len(snapshots) == 1:
            yield snapshots[0]
        else:
            combined = cmds.polyUnite(snapshots, name=name, constructionHistory=False, mergeUVSets=1)[0]
            snapshots.append(combined)
            yield combined
    finally:
        remaining = [node for node in dict.fromkeys(snapshots) if cmds.objExists(node)]
        if remaining:
            cmds.delete(remaining)


def _goz_export(shapes, name, project, faces=None, fresh=True, merge=False, triangulate=False):
    """Export a world-space snapshot; the source mesh, its history and transform stay untouched.
    Returns the n-gon count GoZ splits on the way to ZBrush."""
    with _goz_snapshot(shapes, name) as snapshot:
        if faces is not None:
            count = cmds.polyEvaluate(snapshot, face=True)
            drop = sorted(set(range(count)) - set(faces))
            if drop:
                cmds.delete(components(snapshot, "f", drop))
            cmds.delete(snapshot, constructionHistory=True)
        # Copy only: the source keeps its topology. Changed topology returns as a full replace.
        if merge:
            distance = geometry.scene_units(MERGE_DISTANCE_CM)
            cmds.polyMergeVertex(snapshot, distance=distance, constructionHistory=False)
        if triangulate:
            cmds.polyTriangulate(snapshot, constructionHistory=False)
        ngons = _ngons(snapshot)
        # The .GoZ stores the shape name, ZBrush's key for the subtool. The copy's own name (polySurfaceShapeN) was
        # shared by every mesh of one send and changed between sends, so ZBrush added duplicates (2026-12-07).
        # Stable, unique per object, in ZBrush's own GoZMesh_<name> form.
        cmds.rename(cmds.listRelatives(snapshot, shapes=True, fullPath=True)[0], GOZ_MESH_PREFIX + name)
        exported_shape, = cmds.listRelatives(snapshot, shapes=True, fullPath=True)
        _goz_fill_unpainted(exported_shape)
        cmds.select(snapshot, replace=True)
        (project / (name + ".GoZ")).unlink(missing_ok=True)
        mel.eval('gozMaya -o "{}"'.format(str(project / name).replace("\\", "/")))
        _goz_creases(project / (name + ".GoZ"), exported_shape)
        # Like Maxon's GoZBrushFromMaya.mel: an empty .ztn for a new object (ZBrush adds a subtool); a known object
        # keeps the .ztn ZBrush wrote, even when it names a parent tool, so ZBrush updates that subtool in place.
        # Resetting it made ZBrush add a same-named duplicate subtool (2026-12-07).
        if fresh:
            (project / (name + ".ztl")).unlink(missing_ok=True)
            (project / (name + ".ztn")).write_bytes(b"")
        else:
            (project / (name + ".ztn")).touch()
    return ngons


def _goz_entry(kind, shape, exported):
    """Map entry: UUID survives rename/regroup; sent mtime tells our own file from a ZBrush return."""
    return {"kind": kind, "source": shape, "uuid": cmds.ls(shape, uuid=True)[0],
            "id": _get(shape, ID_ATTR), "sent": exported.stat().st_mtime_ns}


def _goz_source(entry):
    found = cmds.ls(entry.get("uuid", ""), long=True) if entry.get("uuid") else []
    if found and cmds.nodeType(found[0]) == "mesh":
        return found[0]
    source = entry.get("source", "")
    return source if source and cmds.objExists(source) else ""


def goz_targets(paths):
    """Each live Copy group contributes all visible meshes, even when only a child was picked."""
    regular, patterns = [], {}
    editing = geometry.copy_edit_source()
    for shape in dict.fromkeys(_shape(path) for path in paths):
        group = geometry.copy_group([shape])
        if group is None:
            regular.append(shape)
        elif group not in patterns:
            visible = [path for path in shape_paths([group])
                       if (not editing or not path.startswith(editing + "|")) and dag(path).isVisible()]
            if not visible:
                raise ValueError("Show at least one mesh in " + group.rsplit("|", 1)[-1] + " before sending.")
            patterns[group] = visible
    return regular, patterns


def _goz_pattern_export(group, shapes, project, taken, known, active, merge, triangulate):
    uid = cmds.ls(group, uuid=True)[0]
    name = next((key for key, entry in known.items()
                 if entry.get("kind") == "pattern" and entry.get("uuid") == uid and key not in taken), None)
    fresh = name is None or active
    if name is None:
        name = _goz_unique_name(group, taken, "_sculpt", reserved=known)
    taken.add(name)
    with kept_selection():
        ngons = _goz_export(shapes, name, project, fresh=fresh, merge=merge, triangulate=triangulate)
    return name, _goz_entry("pattern", group, project / (name + ".GoZ")), ngons


def goz_send(paths, launch=True, merge=False, triangulate=False, active=False):
    """Send whole meshes and one combined snapshot per live Copy group. Regular meshes return in place.
    A combined snapshot returns as a new mesh beside its group. active: drop each mesh's
    ZBrush tool link, so it lands as a new subtool in the tool open in ZBrush; otherwise a known mesh follows its
    link and updates its subtool there, and ZBrush reopens that tool's saved .ztl when the tool is closed."""
    shapes, patterns = goz_targets(paths)
    total = len(shapes) + len(patterns)
    if not total:
        raise ValueError("Select at least one mesh")
    project = _goz_project()
    selection = cmds.ls(selection=True, long=True) or []
    taken, entries, known, ngons = set(), {}, _goz_map(project), 0
    reserved = {key for key, entry in known.items() if entry.get("kind") == "pattern"}
    try:
        with _progress(total, "GoZ: sending") as step:
            # Export loose meshes first, so pattern file keys cannot collide with them in this send.
            for index, shape in enumerate(shapes, 1):
                if not cmds.referenceQuery(shape, isNodeReferenced=True) and not _get(shape, ID_ATTR):
                    _set(shape, ID_ATTR, uuid.uuid4().hex)
                name = _goz_name(shape, taken, reserved)
                step(f"GoZ: sending {name} ({index}/{total})")
                asset_id = _get(shape, ID_ATTR)
                fresh = active or not asset_id or known.get(name, {}).get("id") != asset_id
                ngons += _goz_export((shape,), name, project, fresh=fresh,
                                     merge=merge, triangulate=triangulate)
                entries[name] = _goz_entry("mesh", shape, project / (name + ".GoZ"))
            for index, (group, visible) in enumerate(patterns.items(), len(shapes) + 1):
                step(f"GoZ: combining {len(visible)} meshes ({index}/{total})")
                name, entry, split = _quiet(
                    lambda: _goz_pattern_export(group, visible, project, taken, known, active, merge, triangulate))
                entries[name] = entry
                ngons += split
    finally:
        cmds.select(selection, replace=True) if selection else cmds.select(clear=True)
    _goz_map(project, entries)
    return _goz_launch(project, entries, launch, ngons, restore_ngons=not patterns)


def goz_send_piece(launch=True, merge=False, triangulate=False):
    """Send selected faces as separate meshes. They return as new objects next to the source."""
    faces = cmds.filterExpand(cmds.ls(selection=True, long=True) or [], selectionMask=FACE_MASK, fullPath=True) or []
    if not faces:
        raise ValueError("Select faces to send as a piece")
    by_shape = {}
    for face in faces:
        node, index = re.fullmatch(r"(.+)\.f\[(\d+)\]", face).groups()
        shape = node if cmds.nodeType(node) == "mesh" else cmds.listRelatives(node, shapes=True, fullPath=True, noIntermediate=True)[0]
        by_shape.setdefault(_shape(shape), []).append(int(index))
    project = _goz_project()
    selection = cmds.ls(selection=True, long=True) or []
    taken, entries, ngons = set(), {}, 0
    try:
        with _progress(len(by_shape), "GoZ: sending") as step:
            for index, (shape, indices) in enumerate(by_shape.items(), 1):
                name = _goz_name(shape, taken) + PIECE_SUFFIX
                step(f"GoZ: sending {name} ({index}/{len(by_shape)})")
                ngons += _goz_export((shape,), name, project, indices, merge=merge, triangulate=triangulate)
                entries[name] = _goz_entry("piece", shape, project / (name + ".GoZ"))
    finally:
        cmds.select(selection, replace=True)
    _goz_map(project, entries)
    return _goz_launch(project, entries, launch, ngons)


def _quiet(operation):
    """Run outside the undo queue: the gozMaya import itself is not undoable."""
    state = cmds.undoInfo(query=True, state=True)
    cmds.undoInfo(stateWithoutFlush=False)
    try:
        return operation()
    finally:
        cmds.undoInfo(stateWithoutFlush=state)


def _goz_import(path, parent, engine):
    """Import a .GoZ, bake it into parent space, drop GoZ material and return the root UUID."""
    before = set(cmds.ls(long=True))
    mel.eval('gozMaya -i "{}"'.format(path.as_posix()))
    created = [n for n in cmds.ls(long=True) if n not in before]
    roots = [n for n in created if cmds.nodeType(n) == "transform" and n.count("|") == 1]
    if not roots:
        raise RuntimeError("GoZ import created no mesh: " + path.name)
    root = roots[0]
    if parent:
        uid = cmds.ls(root, uuid=True)[0]
        cmds.parent(root, parent)
        root = cmds.ls(uid, long=True)[0]
        cmds.makeIdentity(root, apply=True, translate=True, rotate=True, scale=True)
    cmds.sets(root, edit=True, forceElement=engine)
    # Material and selection sets go before the undoable copy; deleting them later crashes Undo.
    leftovers = [n for n in created if cmds.objExists(n) and cmds.nodeType(n) in GOZ_LEFTOVERS]
    if leftovers:
        cmds.delete(leftovers)
    cmds.delete(root, constructionHistory=True)
    return cmds.ls(root, uuid=True)[0]


def _topology(shape):
    counts, connects = _mesh_fn(shape).getVertices()
    return list(counts), list(connects)


def _same_topology(source, shape):
    """True when shape keeps every vertex and every edge of source, so only positions change. Identical face
    lists settle it in a fraction of a second; the edge-set walk (1M faces: 3.4 s) runs only when they differ,
    as after GoZ split n-gons."""
    source_fn, shape_fn = _mesh_fn(source), _mesh_fn(shape)
    if source_fn.numVertices != shape_fn.numVertices:
        return False
    (counts, connects), (other_counts, other_connects) = source_fn.getVertices(), shape_fn.getVertices()
    if len(counts) == len(other_counts) and list(counts) == list(other_counts) and list(connects) == list(other_connects):
        return True
    return _edges(source) <= _edges(shape)


def _edges(shape):
    fn = _mesh_fn(shape)
    return {frozenset(fn.getEdgeVertices(i)) for i in range(fn.numEdges)}


def _goz_replace(source, copy):
    """Apply the returned mesh to the source; transform, pivot, name, tags and shading stay.
    Same vertices and every source edge kept: only positions change, so n-gons (GoZ splits them),
    hard edges, UVs and per-face materials survive."""
    shape = cmds.listRelatives(copy, shapes=True, fullPath=True, noIntermediate=True)[0]
    if _same_topology(source, shape):
        cmds.polyTransfer(source, alternateObject=copy, vertices=True, uvSets=False, vertexColor=False)
        cmds.delete(source, constructionHistory=True)
        cmds.delete(copy)
        return "updated"
    parent = cmds.listRelatives(source, parent=True, fullPath=True)[0]
    tags = {a: _get(source, a) for a in (ID_ATTR, ROLE_ATTR) if _get(source, a)}
    name = source.rsplit("|", 1)[-1]
    shape = cmds.parent(shape, parent, shape=True, relative=True)[0]
    cmds.delete(source, copy)
    shape = cmds.rename(cmds.ls(parent + "|" + shape, long=True)[0], name)
    for attr, value in tags.items():
        _set(shape, attr, value)
    return "replaced (new topology)"


def goz_receive():
    """Import every mesh ZBrush returned in GoZ_ObjectList.txt. One Undo reverts the batch."""
    project = _goz_project()
    listing = GOZ_ROOT / "GoZBrush" / "GoZ_ObjectList.txt"
    objects = [Path(line.strip()) for line in listing.read_text(encoding="utf-8").splitlines() if line.strip()] if listing.is_file() else []
    known = _goz_map(project)
    # Files still carrying our send timestamp were not returned by ZBrush yet.
    objects = [o for o in objects if o.with_suffix(".GoZ").is_file()
               and o.with_suffix(".GoZ").stat().st_mtime_ns != known.get(o.name, {}).get("sent")]
    if not objects:
        raise ValueError("ZBrush has not returned any mesh. Press GoZ in ZBrush first")
    imported = []
    try:
        with _progress(2 * len(objects), "GoZ: receiving") as step:
            for index, path in enumerate(objects, 1):
                step(f"GoZ: importing {path.name} ({index}/{len(objects)})")
                entry = known.get(path.name, {})
                source = _goz_source(entry)
                engine = ((cmds.listConnections(source, type="shadingEngine") if source else None) or ["initialShadingGroup"])[0]
                in_place = entry.get("kind") == "mesh" and source
                parent = cmds.listRelatives(source, parent=True, fullPath=True)[0] if in_place else None
                if entry.get("kind") == "pattern":
                    group = cmds.ls(entry["uuid"], long=True, type="transform")
                    if group:
                        parent = (cmds.listRelatives(group[0], parent=True, fullPath=True) or [None])[0]
                imported.append((path, entry, source if in_place else "", _quiet(lambda: _goz_import(path, parent, engine))))
            results = []
            cmds.undoInfo(openChunk=True, chunkName="HST GoZ Receive")
            try:
                for index, (path, entry, source, uid) in enumerate(imported, 1):
                    step(f"GoZ: applying {path.name} ({index}/{len(imported)})")
                    original = cmds.ls(uid, long=True)[0]
                    copy = original.rsplit("|", 1)[0] + "|" + cmds.duplicate(original)[0].rsplit("|", 1)[-1]
                    if source:
                        results.append("{} {}".format(_goz_replace(source, copy), source.rsplit("|", 1)[-1]))
                    else:
                        base = path.name[len(GOZ_PREFIX):] if path.name.startswith(GOZ_PREFIX) else path.name
                        copy = cmds.rename(copy, base)
                        if entry.get("id"):
                            _set(cmds.listRelatives(copy, shapes=True, fullPath=True)[0], ID_ATTR, entry["id"])
                        results.append("new " + copy)
            finally:
                cmds.undoInfo(closeChunk=True)
    finally:
        _quiet(lambda: [cmds.delete(n) for n in (cmds.ls(i[3], long=True) for i in imported) if n])
    listing.write_text("", encoding="utf-8")
    return "; ".join(results)
