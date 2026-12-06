"""Convert imported face-vertex normals into editable Maya edge smoothing.

Analysis is read-only. Apply uses native undoable commands, grouped by edge
state, and deliberately leaves existing construction history connected.
"""

from dataclasses import dataclass
import math
import uuid

import maya.cmds as cmds
import maya.api.OpenMaya as om


_NUMERIC_EPSILON = 1e-12
_DRIFT_EPSILON_DEGREES = 1e-3


def _mesh(path):
    if not isinstance(path, str) or not path.startswith("|") or "." in path:
        raise ValueError("Use a full polygon mesh shape path.")
    selection = om.MSelectionList()
    selection.add(path)
    dag = selection.getDagPath(0)
    if not dag.node().hasFn(om.MFn.kMesh):
        raise ValueError("Expected a polygon mesh shape: " + path)
    if dag.isInstanced():
        raise ValueError("Instanced meshes share normals. Make the mesh unique first: " + path)
    if cmds.getAttr(path + ".intermediateObject"):
        raise ValueError("Intermediate mesh shapes cannot be processed: " + path)
    return om.MFnMesh(dag)


def _unit(vector):
    values = tuple(float(x) for x in vector)
    length = math.sqrt(sum(x * x for x in values))
    if not math.isfinite(length) or length <= _NUMERIC_EPSILON:
        raise ValueError("Mesh contains a zero or invalid face-vertex normal.")
    return tuple(x / length for x in values)


def _angle(a, b):
    cosine = max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b))))
    return math.degrees(math.acos(cosine))


def _snapshot(path):
    mesh = _mesh(path)
    counts, vertices = mesh.getVertices()
    normal_counts, normal_ids = mesh.getNormalIds()
    if tuple(counts) != tuple(normal_counts):
        raise ValueError("Face-vertex normal topology is inconsistent: " + path)
    normal_table = tuple(_unit(n) for n in mesh.getNormals(om.MSpace.kObject))
    normals = tuple(normal_table[i] for i in normal_ids)
    locks = tuple(bool(mesh.isNormalLocked(i)) for i in normal_ids)
    smoothing = tuple(bool(mesh.isEdgeSmooth(i)) for i in range(mesh.numEdges))
    points = tuple(tuple(point) for point in mesh.getPoints(om.MSpace.kObject))
    return (tuple(counts), tuple(vertices), normals, locks, smoothing, points)


@dataclass(frozen=True)
class Plan:
    path: str
    tolerance_degrees: float
    soft_edges: tuple
    hard_edges: tuple
    border_edges: tuple
    nonmanifold_edges: tuple
    snapshot: tuple

    def summary(self):
        locked = sum(self.snapshot[3])
        return (
            f"{self.path}: {len(self.soft_edges)} soft, {len(self.hard_edges)} hard; "
            f"{len(self.border_edges)} border and {len(self.nonmanifold_edges)} "
            f"non-manifold edges preserved; {locked}/{len(self.snapshot[2])} "
            f"face-vertex normals locked; tolerance {self.tolerance_degrees:g} degrees."
        )


def analyze(path: str, tolerance_degrees: float) -> Plan:
    """Compare the two incident face normals at both endpoints of each edge."""
    tolerance = float(tolerance_degrees)
    if not math.isfinite(tolerance) or not 0 <= tolerance <= 180:
        raise ValueError("Normal tolerance must be between 0 and 180 degrees.")
    snapshot = _snapshot(path)
    counts, vertices, normals = snapshot[:3]
    face_normals = {}
    offset = 0
    for face, count in enumerate(counts):
        face_vertices = vertices[offset:offset + count]
        if len(set(face_vertices)) != count:
            raise ValueError("A polygon repeats a vertex. Repair the mesh first: " + path)
        for local, vertex in enumerate(face_vertices):
            face_normals[face, vertex] = normals[offset + local]
        offset += count
    mesh = _mesh(path)
    iterator = om.MItMeshEdge(mesh.object())
    soft, hard, borders, nonmanifold = [], [], [], []
    cosine_limit = math.cos(math.radians(tolerance))
    while not iterator.isDone():
        edge = iterator.index()
        faces = iterator.getConnectedFaces()
        if len(faces) == 1:
            borders.append(edge)
        elif len(faces) != 2:
            nonmanifold.append(edge)
        else:
            continuous = True
            for endpoint in (iterator.vertexId(0), iterator.vertexId(1)):
                a = face_normals[faces[0], endpoint]
                b = face_normals[faces[1], endpoint]
                dot = sum(x * y for x, y in zip(a, b))
                if dot + _NUMERIC_EPSILON < cosine_limit:
                    continuous = False
                    break
            (soft if continuous else hard).append(edge)
        iterator.next()
    return Plan(path, tolerance, tuple(soft), tuple(hard), tuple(borders),
                tuple(nonmanifold), snapshot)


def _edge_components(path, edges):
    """Compress sorted edge ids into ranges for one native command per state."""
    if not edges:
        return []
    components = []
    start = previous = edges[0]
    for edge in edges[1:]:
        if edge == previous + 1:
            previous = edge
            continue
        suffix = str(start) if start == previous else f"{start}:{previous}"
        components.append(f"{path}.e[{suffix}]")
        start = previous = edge
    suffix = str(start) if start == previous else f"{start}:{previous}"
    components.append(f"{path}.e[{suffix}]")
    return components


def apply(plans: list) -> str:
    """Unlock/rebuild all analyzed meshes as one undo step, or roll back on error.

Custom/weighted normals cannot generally be represented by hard/soft edges.
The returned angular drift describes that loss; Maya Undo restores the input.
Live input history is retained and receives normal/smoothing history nodes.
"""
    if not plans:
        raise ValueError("Analyze at least one polygon mesh first.")
    if not cmds.undoInfo(query=True, state=True):
        raise RuntimeError("Enable Maya Undo before applying Smart Unlock.")
    paths = [plan.path for plan in plans]
    if len(set(paths)) != len(paths):
        raise ValueError("A mesh appears more than once in the plan.")
    for plan in plans:
        if _snapshot(plan.path) != plan.snapshot:
            raise RuntimeError("Mesh changed after analysis. Analyze again: " + plan.path)
    chunk = "SmartUnlock_" + uuid.uuid4().hex
    reports = []
    selection = cmds.ls(selection=True, long=True) or []
    cmds.undoInfo(openChunk=True, chunkName=chunk)
    try:
        for plan in plans:
            cmds.polyNormalPerVertex(plan.path, unFreezeNormal=True)
            cmds.polySetToFaceNormal(plan.path, setUserNormal=False)
            for edges, angle in ((plan.soft_edges, 180), (plan.hard_edges, 0)):
                components = _edge_components(plan.path, edges)
                if components:
                    cmds.polySoftEdge(components, angle=angle, constructionHistory=True)
            # Native commands can replace evaluated mesh data; reacquire handles.
            result = _snapshot(plan.path)
            if result[:2] != plan.snapshot[:2] or result[5] != plan.snapshot[5]:
                raise RuntimeError("Unexpected geometry change: " + plan.path)
            if any(result[3]):
                raise RuntimeError("Some face-vertex normals remained locked: " + plan.path)
            for edges, expected in ((plan.soft_edges, True), (plan.hard_edges, False)):
                if any(result[4][edge] != expected for edge in edges):
                    raise RuntimeError("Maya did not retain classified smoothing: " + plan.path)
            preserved = plan.border_edges + plan.nonmanifold_edges
            if any(result[4][edge] != plan.snapshot[4][edge] for edge in preserved):
                raise RuntimeError("Border/non-manifold smoothing changed: " + plan.path)
            drift = [_angle(before, after) for before, after in
                     zip(plan.snapshot[2], result[2])]
            maximum = max(drift, default=0.0)
            mean = sum(drift) / len(drift) if drift else 0.0
            changed = sum(angle > _DRIFT_EPSILON_DEGREES for angle in drift)
            reports.append(
                f"{plan.path}: unlocked {sum(plan.snapshot[3])} face-vertex corners; "
                f"drift max {maximum:.6f} degrees, mean {mean:.6f} degrees, "
                f"{changed}/{len(drift)} changed above {_DRIFT_EPSILON_DEGREES:g} degrees. "
                f"Preserved {len(preserved)} border/non-manifold edge states."
            )
        cmds.select(selection, replace=True) if selection else cmds.select(clear=True)
    except Exception:
        cmds.undoInfo(closeChunk=True)
        # An empty chunk must never undo the user's preceding operation.
        if cmds.undoInfo(query=True, undoName=True) == chunk:
            cmds.undo()
        raise
    else:
        cmds.undoInfo(closeChunk=True)
    return "\n".join(reports) + "\nUndo once to restore all original normals and smoothing."
