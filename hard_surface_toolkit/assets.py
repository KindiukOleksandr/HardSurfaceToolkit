"""Mesh identity, incremental statistics and batch viewport actions."""

from contextlib import contextmanager
from dataclasses import dataclass, field
import re
from uuid import uuid4

from maya import cmds
from maya.api import OpenMaya as om


ROLES = ("SRC", "HP", "LP", "CAGE")
ROLE_ATTR = "hstRole"
UPDATED_INFO_KEY = "hstUpdated"
ANGLE_AREA_WEIGHTED = 3
ANGLE_RANGE = (0.0, 180.0)  # degrees: edge smoothing angle and normal tolerance
EDGE_ANGLE_DEFAULT = 60.0
FACE_MASK = 34  # cmds.filterExpand selectionMask


def dag(path):
    return om.MSelectionList().add(path).getDagPath(0)


def shape_paths(nodes=None):
    if nodes is None:
        return cmds.ls(type="mesh", dag=True, allPaths=True, long=True,
                       noIntermediate=True) or []
    result = {}
    for node in nodes:
        node = node.split(".", 1)[0]
        if cmds.nodeType(node) == "mesh":
            if not cmds.getAttr(node + ".intermediateObject"):
                result.setdefault(node, None)
        else:
            result.update(dict.fromkeys(cmds.listRelatives(
                node, shapes=True, fullPath=True, noIntermediate=True, type="mesh") or []))
            result.update(dict.fromkeys(cmds.listRelatives(
                node, allDescendents=True, fullPath=True, noIntermediate=True, type="mesh") or []))
    return [path for path in result if not cmds.getAttr(path + ".intermediateObject")]


def selection():
    return shape_paths(cmds.ls(selection=True, objectsOnly=True, long=True) or [])


def transforms(paths):
    return list(dict.fromkeys(path.rsplit("|", 1)[0] for path in paths))


def role(path):
    parent = path.rsplit("|", 1)[0]
    attr = path + "." + ROLE_ATTR
    if cmds.objExists(attr):
        tag = cmds.getAttr(attr)
        if tag in ROLES:
            return tag
    name = parent.rsplit("|", 1)[-1].split(":")[-1]
    match = re.search(r"(?:^|[_-])(src|hp|lp|cage)(?:\d+)?$", name, re.IGNORECASE)
    return match[1].upper() if match else "SRC"


COMPONENT_LABELS = ((om.MFn.kMeshVertComponent, "vertices"), (om.MFn.kMeshEdgeComponent, "edges"),
                    (om.MFn.kMeshPolygonComponent, "faces"), (om.MFn.kMeshMapComponent, "UVs"))
FLAG_LABELS = (("referenced", "referenced"), ("instanced", "instanced"),
               ("history", "with history"), ("transform", "not frozen"))
MATRIX_TOLERANCE = 1e-9
IDENTITY = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]


def selection_context():
    """Selected objects and component counts by kind, read from the API without flattening."""
    counts = dict.fromkeys((label for _, label in COMPONENT_LABELS), 0)
    objects = 0
    items = om.MItSelectionList(om.MGlobal.getActiveSelectionList())
    while not items.isDone():
        if items.itemType() == om.MItSelectionList.kDagSelectionItem:
            _, component = items.getComponent()
            if component.isNull():
                objects += 1
            else:
                for kind, label in COMPONENT_LABELS:
                    if component.hasFn(kind):
                        indexed = om.MFnSingleIndexedComponent(component)
                        counts[label] += indexed.getCompleteData() or indexed.elementCount
        items.next()
    return objects, counts


def flags(paths):
    """Export-readiness flags per selected mesh: {flag: [paths]}."""
    found = {key: [] for key, _ in FLAG_LABELS}
    for path in paths:
        parent = path.rsplit("|", 1)[0]
        if cmds.referenceQuery(path, isNodeReferenced=True):
            found["referenced"].append(path)
        if dag(path).isInstanced():
            found["instanced"].append(path)
        if cmds.listHistory(path, pruneDagObjects=True):
            found["history"].append(path)
        matrix = cmds.xform(parent, query=True, matrix=True, objectSpace=True)
        if any(abs(value - expected) > MATRIX_TOLERANCE for value, expected in zip(matrix, IDENTITY)):
            found["transform"].append(path)
    return found


@dataclass
class Asset:
    path: str
    name: str
    role: str
    basic: tuple = field(default_factory=lambda: (None,) * 4)
    detail: tuple = field(default_factory=lambda: (None,) * 4)
    updated: float | None = None

    @property
    def cells(self):
        return (self.name, self.role, *self.basic, *self.detail)

    def metric(self, index):
        return self.basic[index] if index < len(self.basic) else self.detail[index - len(self.basic)]


def node_uuids(paths):
    """Return {dag_path: maya_uuid} for existing paths using one Maya query when possible."""
    unique = list(dict.fromkeys(paths))
    if not unique:
        return {}
    try:
        uuids = cmds.ls(unique, uuid=True) or []
        if len(uuids) == len(unique):
            return dict(zip(unique, uuids))
    except RuntimeError:
        pass
    result = {}
    for path in unique:
        if cmds.objExists(path):
            found = cmds.ls(path, uuid=True) or []
            if found:
                result[path] = found[0]
    return result


def load_updated_times():
    """Read {maya_uuid: unix_timestamp} stored in Maya scene fileInfo."""
    raw = cmds.fileInfo(UPDATED_INFO_KEY, query=True)
    if not raw:
        return {}
    text = raw[0] if isinstance(raw, (list, tuple)) else str(raw)
    result = {}
    for item in text.split(";"):
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        try:
            stamp = float(value)
        except ValueError:
            continue
        if key and stamp > 0:
            result[key] = stamp
    return result


def save_updated_times(by_uuid):
    """Persist {maya_uuid: unix_timestamp} into Maya scene fileInfo without touching nodes or Undo."""
    entries = [f"{key}={float(value):.3f}" for key, value in by_uuid.items()
               if key and isinstance(value, (int, float)) and value > 0]
    if entries:
        cmds.fileInfo(UPDATED_INFO_KEY, ";".join(entries))
    elif cmds.fileInfo(UPDATED_INFO_KEY, query=True):
        cmds.fileInfo(rm=UPDATED_INFO_KEY)


def basic(path):
    mesh = om.MFnMesh(dag(path))
    return mesh.numVertices, mesh.numEdges, mesh.numPolygons, cmds.polyEvaluate(path, triangle=True)


def details(path):
    mesh = om.MFnMesh(dag(path))
    shell_count = mesh.getUvShellsIds(mesh.currentUVSetName())[0] if mesh.numUVs() else 0
    soft = sum(mesh.isEdgeSmooth(edge) for edge in range(mesh.numEdges))
    _, ids = mesh.getNormalIds()
    locked = {index for index in set(ids) if mesh.isNormalLocked(index)}
    return shell_count, mesh.numEdges - soft, soft, sum(index in locked for index in ids)


def locked_vertices(path):
    mesh = om.MFnMesh(dag(path))
    _, ids = mesh.getNormalIds()
    _, verts = mesh.getVertices()
    locked = {index for index in set(ids) if mesh.isNormalLocked(index)}
    return {vertex for vertex, normal in zip(verts, ids) if normal in locked}


def picked_components():
    """{mesh shape path: selected component strings} from the active selection, e.g. ['|a|aShape.f[0:3]']."""
    picked = {}
    items = om.MItSelectionList(om.MGlobal.getActiveSelectionList())
    while not items.isDone():
        if items.itemType() == om.MItSelectionList.kDagSelectionItem:
            path, component = items.getComponent()
            if not component.isNull():
                if not path.hasFn(om.MFn.kMesh):
                    path.extendToShape()
                picked.setdefault(path.fullPathName(), []).extend(items.getStrings())
        items.next()
    return picked


def indices(converted):
    return sorted({int(item.rsplit("[", 1)[1][:-1]) for item in cmds.ls(converted or [], flatten=True)})


def scoped(paths, kind):
    """{mesh path: component indices or None}. A mesh with selected components is limited to them, converted to
    kind ('vtx' vertices, 'e' edges, 'f' faces) like Maya's own tools; None where the whole object is selected."""
    picked = picked_components()
    flag = {"vtx": "toVertex", "e": "toEdge", "f": "toFace"}[kind]
    result = {}
    for path in paths:
        selected = picked.get(path)
        result[path] = indices(cmds.polyListComponentConversion(selected, **{flag: True})) if selected else None
    return result


def targets(paths, kind):
    """Per mesh: its selected components as kind, or every component of kind when the whole object is selected."""
    return [components(path, kind, indices) if indices is not None else [f"{path}.{kind}[*]"]
            for path, indices in scoped(paths, kind).items()]


def components(path, kind, indices):
    """Compress runs into Maya range syntax."""
    result = []
    first = last = None
    for index in sorted(set(indices)):
        if last is not None and index != last + 1:
            result.append(f"{path}.{kind}[{first}:{last}]" if first != last
                          else f"{path}.{kind}[{first}]")
            first = None
        if first is None:
            first = index
        last = index
    if first is not None:
        result.append(f"{path}.{kind}[{first}:{last}]" if first != last
                      else f"{path}.{kind}[{first}]")
    return result


@contextmanager
def kept_selection(*, preserve_mode=False):
    """Restore the selection after Maya component commands (polySoftEdge, polyNormal, polySmooth) add to it,
    so the next action still sees only what the user picked."""
    saved = cmds.ls(selection=True, long=True) or []
    mode = om.MGlobal.selectionMode() if preserve_mode else None
    mask = om.MGlobal.componentSelectionMask() if preserve_mode else None
    try:
        yield
    finally:
        alive = cmds.ls(saved, long=True) or []
        cmds.select(alive, replace=True) if alive else cmds.select(clear=True)
        if preserve_mode:
            if om.MGlobal.selectionMode() != mode:
                om.MGlobal.setSelectionMode(mode)
            om.MGlobal.setComponentSelectionMask(mask)


@contextmanager
def undo(label):
    """One Maya Undo step; on error the partial edit is undone before re-raising."""
    if not cmds.undoInfo(query=True, state=True):
        raise RuntimeError("Enable Maya Undo before editing meshes.")
    chunk = f"Hard-Surface Toolkit: {label} [{uuid4().hex[:8]}]"
    cmds.undoInfo(openChunk=True, chunkName=chunk)
    try:
        yield
    except Exception:
        cmds.undoInfo(closeChunk=True)
        if cmds.undoInfo(query=True, undoName=True) == chunk:
            cmds.undo()
        raise
    cmds.undoInfo(closeChunk=True)


def ensure_local(nodes, action):
    referenced = [node for node in nodes if cmds.referenceQuery(node, isNodeReferenced=True)]
    if referenced:
        names = ", ".join(node.rsplit("|", 1)[-1] for node in referenced[:3])
        more = f" and {len(referenced) - 3} more" if len(referenced) > 3 else ""
        raise ValueError(f"{action} cannot edit referenced nodes: {names}{more}. Import the reference first.")


def isolated():
    """Isolate Select state of the viewport the toolkit acts on; False without one."""
    try:
        return bool(cmds.isolateSelect(viewport(), query=True, state=True))
    except RuntimeError:
        return False


def viewport():
    focused = cmds.getPanel(withFocus=True)
    if focused and cmds.getPanel(typeOf=focused) == "modelPanel":
        return focused
    panels = cmds.getPanel(visiblePanels=True) or []
    for panel in panels:
        if cmds.getPanel(typeOf=panel) == "modelPanel":
            return panel
    raise RuntimeError("Open a model viewport first.")


def batch(paths, action, angle=EDGE_ANGLE_DEFAULT):
    if not paths:
        raise ValueError("Select at least one mesh.")
    parents = transforms(paths)
    if action == "Frame":
        camera = cmds.modelPanel(viewport(), query=True, camera=True)
        cmds.viewFit(camera, *parents, animate=False)
    elif action == "Toggle Isolate":
        panel = viewport()
        state = cmds.isolateSelect(panel, query=True, state=True)
        cmds.isolateSelect(panel, state=not state)
        if not state:
            cmds.isolateSelect(panel, loadSelected=True)
        return f"Isolate {'off' if state else 'on'} in {panel}"
    elif action == "Select Locked":
        selected = [component for path in paths
                    for component in components(path, "vtx", locked_vertices(path))]
        cmds.select(selected, replace=True) if selected else cmds.select(clear=True)
        return f"{len(cmds.ls(selected, flatten=True) or [])} vertices with locked corners"
    else:
        with undo(action), kept_selection():
            if action in {"Harden", "Soften", "By Angle"}:
                smoothing = {"Harden": ANGLE_RANGE[0], "Soften": ANGLE_RANGE[1], "By Angle": angle}
                for edges in targets(paths, "e"):  # one call per mesh: polySoftEdge refuses several objects
                    if edges:
                        cmds.polySoftEdge(edges, angle=smoothing[action], constructionHistory=False)
            elif action in {"Unlock Normals", "Lock Normals"}:
                flag = "unFreezeNormal" if action == "Unlock Normals" else "freezeNormal"
                for vertices in targets(paths, "vtx"):  # selected components only, like the other edits
                    if vertices:
                        cmds.polyNormalPerVertex(vertices, **{flag: True})
            elif action == "Reverse Normals":
                for faces in targets(paths, "f"):
                    if faces:
                        cmds.polyNormal(faces, normalMode=0, userNormalMode=True, constructionHistory=False)
            elif action == "Show Hard Edges":
                cmds.polyOptions(paths, hardEdge=True)
            elif action == "Show All Edges":
                cmds.polyOptions(paths, allEdges=True)
            elif action == "Weighted Normals":
                for path in paths:
                    attribute = path + ".vertexNormalMethod"
                    if not cmds.objExists(attribute) or not cmds.getAttr(attribute, settable=True):
                        raise ValueError(f"Weighted normals are unavailable on {path}.")
                for path in paths:
                    cmds.setAttr(path + ".vertexNormalMethod", ANGLE_AREA_WEIGHTED)
            elif action == "Delete History":
                ensure_local(paths, action)
                cmds.delete(parents, constructionHistory=True)
            else:
                raise ValueError(f"Unknown action: {action}")
    return f"{action} · {len(paths)} meshes"
