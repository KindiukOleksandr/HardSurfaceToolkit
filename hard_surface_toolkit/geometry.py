"""World-space measurements and undoable modeling operations for Maya meshes."""

from collections import Counter
import itertools
import json
import math
import random
import re
from typing import NamedTuple

import maya.api.OpenMaya as om
from maya import cmds

from .assets import components as _components, indices as _indices, picked_components as _picked, dag as _dag, ensure_local, kept_selection, scoped as _scoped, selection as _selection, shape_paths as _shape_paths, undo
from .units import from_centimeters, parse_length


BEVEL_PROFILES = {"Chamfer": (1, 1.0), "Soft": (2, 1.0), "Round": (4, 1.0)}  # segments, depth
BEVEL_DEPTH_RANGE = (-1.0, 1.0)
BEVEL_SEGMENT_RANGE = (1, 32)
BEVEL_WIDTH_DEFAULT_CM = 0.1
EXTRUDE_THICKNESS_DEFAULT_CM = 0.2
EXTRUDE_SOFT_ANGLE = 30.0  # extrude side walls: bends up to this stay soft (curved selections), sharper ones harden
EXTRUDE_RAIL_DEGREES = 45.0  # an unselected neighbor bending this much from extruded faces guides the border (see _extrude_offsets)
STRIP_REDUCTION_RANGE = (1, 99)  # keep the strip open
_extruded = {}  # extrude node: (mesh, [(cap vertex, source vertex, offset per cm)]), for edit_extrude this session
_DEGENERATE_LENGTH_CM = 1e-10
ZERO_AREA_CM2 = 1e-8
SHORT_EDGE_CM = 1e-5
SEVERITY = ("Error", "Warning", "Info")
ISSUES = {"Non-manifold edges": "Error", "Non-manifold vertices": "Error", "Lamina faces": "Error",
          "Zero-area faces": "Error", "Zero-length edges": "Warning", "N-gons": "Warning", "Open borders": "Info"}
FIXABLE = ("N-gons", "Zero-length edges")  # diagnose() kinds fix_issues() repairs, in repair order
CREASE_ANGLE_RANGE = (1.0, 179.0)
CREASE_ANGLE_DEFAULT = 30.0
_SHARP_EPSILON_RADIANS = 1e-6
CREASE_LEVEL_RANGE = (0.0, 10.0)  # Maya crease: 10 and above is fully sharp
# Smart edges: a sharp edge is skipped when it is part of a smooth bevel, fillet or cylinder strip, i.e.
# its bend is under SMART_CORNER_DEGREES and continues with the same sign across the opposite parallel edge
# of a neighboring quad (or a matching bevel-corner triangle), regardless of strip length/aspect ratio.
SMART_CORNER_DEGREES = 60.0   # bends at or above this are always sharp corners
SMART_BEND_DEGREES = 1.0      # minimum neighbor bend that continues a smooth curve
SMART_PARALLEL_COS = 0.7      # ~45 deg max angle between opposite edges of a curved quad strip
SMART_STEP_RATIO = 4.0        # max bend ratio to a neighbor segment (handles uneven bevels; tangent entry < 25 deg)
SMART_TANGENT_DEGREES = 25.0
SMOOTH_LEVEL_RANGE = (1, 4)
SMOOTH_LEVEL_DEFAULT = 2
_TRANSFORM_AXES = "xyz"
SURFACE_SNAP_AXES = ("Auto", *tuple(_TRANSFORM_AXES.upper()))
EDGE_SNAP_AXES = ("Auto", *tuple(_TRANSFORM_AXES.upper()))
PLANE_SNAP_AXES = ("Auto", *tuple(_TRANSFORM_AXES.upper()), "Normal")
ANGLE_MATCH_AXES = ("Auto", *tuple(_TRANSFORM_AXES.upper()))
SURFACE_SNAP_EPS_CM = 1e-7


def _axis_index(axis):
    axis = axis.lower()
    if len(axis) != 1 or axis not in _TRANSFORM_AXES:
        raise ValueError("Choose X, Y, or Z.")
    return _TRANSFORM_AXES.index(axis)


def _mesh_paths(paths):
    meshes = []
    for path in paths:
        dag = _dag(path)
        if dag.hasFn(om.MFn.kMesh):
            if not om.MFnDagNode(dag).isIntermediateObject:
                meshes.append(dag.fullPathName())
        elif dag.hasFn(om.MFn.kTransform):
            meshes.extend(cmds.listRelatives(path, shapes=True, noIntermediate=True, type="mesh", fullPath=True) or [])
    if not meshes:
        raise ValueError("Select at least one polygon mesh.")
    return list(dict.fromkeys(meshes))


def _transform_paths(paths):
    transforms = []
    for path in _mesh_paths(paths):
        dag = _dag(path)
        dag.pop()
        if dag.isInstanced():
            raise ValueError("Modeling actions require transforms with a single DAG path.")
        transforms.append(dag.fullPathName())
    return list(dict.fromkeys(transforms))


def _parentmost(paths):
    return [path for path in paths if not any(path.startswith(other + "|") for other in paths if other != path)]


def _ensure_settable(paths, *attributes):
    for path in paths:
        for attribute in attributes:
            channel = f"{path}.{attribute}"
            if not cmds.getAttr(channel, settable=True):
                raise ValueError(f"Unlock or disconnect {channel} before running this action.")


def _bounds_cm(paths):
    box = om.MBoundingBox()
    has_points = False
    for path in _mesh_paths(paths):
        points = om.MFnMesh(_dag(path)).getPoints(om.MSpace.kWorld)
        has_points = has_points or bool(len(points))
        for point in points:
            box.expand(point)
    if not has_points:
        raise ValueError("The selected meshes have no vertices.")
    return {
        "min": (box.min.x, box.min.y, box.min.z),
        "max": (box.max.x, box.max.y, box.max.z),
        "size": (box.width, box.height, box.depth),
    }


def bounds(paths, unit="cm"):
    """Return world-space minimum, maximum, and XYZ size for the chosen meshes."""
    return {
        key: tuple(from_centimeters(value, unit) for value in values)
        for key, values in _bounds_cm(paths).items()
    }


def _active_components(component_type):
    selection = om.MGlobal.getActiveSelectionList()
    iterator = om.MItSelectionList(selection, component_type)
    components = []
    while not iterator.isDone():
        dag, component = iterator.getComponent()
        if not component.isNull() and component.hasFn(component_type):
            ids = om.MFnSingleIndexedComponent(component).getElements()
            components.extend((dag.fullPathName(), index) for index in ids)
        iterator.next()
    return list(dict.fromkeys(components))


def vertex_distance(unit="cm"):
    vertices = _active_components(om.MFn.kMeshVertComponent)
    if len(vertices) != 2:
        raise ValueError("Select exactly two polygon vertices.")
    points = [om.MFnMesh(_dag(path)).getPoint(index, om.MSpace.kWorld) for path, index in vertices]
    return from_centimeters(points[0].distanceTo(points[1]), unit)


def _edge_points(path, index):
    mesh = om.MFnMesh(_dag(path))
    vertices = mesh.getEdgeVertices(index)
    return vertices, tuple(mesh.getPoint(vertex, om.MSpace.kWorld) for vertex in vertices)


def edge_length(unit="cm"):
    edges = _active_components(om.MFn.kMeshEdgeComponent)
    if len(edges) != 1:
        raise ValueError("Select exactly one polygon edge.")
    _, (start, end) = _edge_points(*edges[0])
    return from_centimeters(start.distanceTo(end), unit)


def edge_angle():
    """Return the corner angle for meeting edges, or the smaller angle between disjoint edges."""
    edges = _active_components(om.MFn.kMeshEdgeComponent)
    if len(edges) != 2:
        raise ValueError("Select exactly two polygon edges.")
    first, second = [_edge_points(*edge) for edge in edges]
    shared = set(first[0]).intersection(second[0]) if edges[0][0] == edges[1][0] else set()
    meeting = len(shared) == 1
    vectors = []
    for vertices, (start, end) in (first, second):
        if meeting and vertices[1] in shared:
            start, end = end, start
        vectors.append(end - start)
    if min(vector.length() for vector in vectors) <= _DEGENERATE_LENGTH_CM:
        raise ValueError("The angle is undefined for a zero-length edge.")
    angle = math.degrees(vectors[0].angle(vectors[1]))
    return angle if meeting else min(angle, 180 - angle)


def surface_area(paths=(), unit="cm"):
    """Measure selected polygon faces, or all faces on the indicated meshes, in square units."""
    faces = _by_mesh(_active_components(om.MFn.kMeshPolygonComponent))
    area = 0.0
    for path in faces or _mesh_paths(paths):
        polygons = om.MItMeshPolygon(_dag(path))
        if faces:
            for index in faces[path]:
                polygons.setIndex(index)
                area += polygons.getArea(om.MSpace.kWorld)
        else:
            while not polygons.isDone():
                area += polygons.getArea(om.MSpace.kWorld)
                polygons.next()
    return from_centimeters(area, unit, power=2)


def _center(box, axis):
    return (box["min"][axis] + box["max"][axis]) / 2


JUSTIFY = ("Skip", "Min", "Center", "Max")  # per-axis Match Size justify; Skip leaves that axis alone
PIVOT_SOURCES = ("Bounds", "Object", "Origin", "Last")  # Copy and transform pivot: justified bounds, each object pivot, world origin, last selected object


def _justified(box_min, box_max, justify, keep):
    """Per-axis point: bounds min, center or max; Skip keeps that axis of keep."""
    point = []
    for axis, mode in enumerate(justify):
        if mode not in JUSTIFY:
            raise ValueError("Choose Skip, Min, Center or Max.")
        point.append({"Min": box_min[axis], "Max": box_max[axis], "Center": (box_min[axis] + box_max[axis]) / 2,
                      "Skip": keep[axis]}[mode])
    return point


def scene_units(value_cm):
    return om.MDistance(value_cm, om.MDistance.kCentimeters).asUnits(om.MDistance.uiUnit())


def centimeters(scene_value):
    return om.MDistance(scene_value, om.MDistance.uiUnit()).asCentimeters()


def fit_size(paths, axis, target, unit="cm"):
    """Fit the aggregate world extent around its center, scaling each axis uniformly."""
    index = _axis_index(axis)
    target_cm = parse_length(target, unit)
    if target_cm <= 0:
        raise ValueError("The target size must be greater than zero.")
    paths = _mesh_paths(paths)
    transforms = _parentmost(_transform_paths(paths))
    box = _bounds_cm(paths)
    size_cm = box["size"][index]
    if size_cm <= _DEGENERATE_LENGTH_CM:
        raise ValueError("The selected meshes have no measurable size on this axis.")
    factor = target_cm / size_cm
    if not math.isfinite(factor):
        raise ValueError("The target yields a scale outside the supported range.")
    if math.isclose(factor, 1.0, rel_tol=1e-10):
        return factor
    _ensure_settable(transforms, "scaleX", "scaleY", "scaleZ", "translateX", "translateY", "translateZ")
    pivot = tuple(scene_units(_center(box, i)) for i in range(3))
    with undo("Fit size"):
        cmds.scale(factor, factor, factor, *transforms, relative=True, worldSpace=True, pivot=pivot)
        actual_cm = _bounds_cm(paths)["size"][index]
        if not math.isclose(actual_cm, target_cm, rel_tol=1e-6, abs_tol=_DEGENERATE_LENGTH_CM):
            raise RuntimeError("Maya could not apply the requested size to the selected transforms.")
    return factor


def _by_mesh(pairs):
    """{path: [indices]} from (path, index) pairs, in first-seen order."""
    grouped = {}
    for path, index in pairs:
        grouped.setdefault(path, []).append(index)
    return grouped


def bevel(width, segments, depth):
    """Bevel selected edges with an absolute world-space width in scene units, one polyBevel3 per mesh
    (Maya refuses several objects in one call). Return the node names."""
    edges = _active_components(om.MFn.kMeshEdgeComponent)
    if not edges:
        raise ValueError("Select polygon edges to bevel.")
    if width <= 0:
        raise ValueError("Bevel width must be greater than zero.")
    with undo("Bevel"), kept_selection():
        return [cmds.polyBevel3(_components(path, "e", indices), offsetAsFraction=False, offset=width,
                                segments=segments, depth=depth, worldSpace=True, constructionHistory=True)[0]
                for path, indices in _by_mesh(edges).items()]


def bevel_target(nodes, node_type="polyBevel3"):
    """The nodes of node_type (bevel or extrude) that still exist and drive a selected mesh; empty when none."""
    selected = set(cmds.ls(selection=True, objectsOnly=True, long=True) or [])
    alive = []
    for node in nodes or ():
        if not cmds.objExists(node) or cmds.nodeType(node) != node_type:
            continue
        meshes = cmds.ls(cmds.listHistory(node, future=True) or [], type="mesh", long=True) or []
        if any(mesh in selected or mesh.rsplit("|", 1)[0] in selected for mesh in meshes):
            alive.append(node)
    return alive


def edit_bevel(nodes, width, segments, depth):
    if width <= 0:
        raise ValueError("Bevel width must be greater than zero.")
    with undo("Edit bevel"):
        for node in nodes:
            cmds.setAttr(node + ".offset", width)
            cmds.setAttr(node + ".segments", segments)
            cmds.setAttr(node + ".depth", depth)
    return nodes


def _extrude_offsets(path, faces):
    """{source vertex: MVector}, object cm per 1 cm of thickness. Every selected face plane moves 1 along its normal
    (even thickness); an unselected neighbor bending EXTRUDE_RAIL_DEGREES or more from the faces is a rail: the
    border slides in its plane, so a tilted side continues straight (2026-12-08: Maya's Thickness pushed the border
    off the neighbor planes, walls kinked up to 18.6 degrees on a plate with 71-108 degree sides). Min-norm least
    squares; without rails this is Maya's Thickness."""
    import numpy  # bundled with Maya 2026
    mesh = om.MFnMesh(_dag(path))
    selected = set(faces)
    rail = math.cos(math.radians(EXTRUDE_RAIL_DEGREES))
    vertices = om.MItMeshVertex(_dag(path))
    offsets = {}
    for vertex in {v for face in faces for v in mesh.getPolygonVertices(face)}:
        vertices.setIndex(vertex)
        around = vertices.getConnectedFaces()
        caps = [mesh.getPolygonNormal(face) for face in around if face in selected]
        rails = [normal for normal in (mesh.getPolygonNormal(face) for face in around if face not in selected)
                 if all(normal * cap <= rail for cap in caps)]
        rows = numpy.array([[n.x, n.y, n.z] for n in caps + rails])
        offsets[vertex] = om.MVector(*numpy.linalg.lstsq(rows, [1.0] * len(caps) + [0.0] * len(rails), rcond=None)[0])
    return offsets


def _shift(path, moves, scale):
    """Move vertices by offset x scale (object cm), one undoable relative move each."""
    # ponytail: one move command per vertex, fine for hard-surface selections; bulk polyTweak if thousands lag
    for vertex, offset in moves:
        step = offset * scale
        cmds.move(*(scene_units(value) for value in (step.x, step.y, step.z)), f"{path}.vtx[{vertex}]",
                  relative=True, objectSpace=True)


def extrude(thickness):
    """Extrude the selected faces by thickness in scene units (negative: inward), one polyExtrudeFacet per mesh.
    Every cap stays exactly that far from its source plane, bends included (Maya's Local Translate Z thinned bends:
    0.1865 for 0.2 at 30 degrees), and tilted sides continue straight (see _extrude_offsets). Maya's own Thickness
    is not used: it ignores the scene unit and kinks tilted sides. Walls harden their cap rims and stay soft along
    curves. The caps stay selected, ready for Crease. Return the node names."""
    faces = _active_components(om.MFn.kMeshPolygonComponent)
    if not faces:
        raise ValueError("Select polygon faces to extrude.")
    if not thickness:
        raise ValueError("Extrude thickness must not be zero.")
    grouped = _by_mesh(faces)
    ensure_local(list(grouped), "Extrude")
    nodes = []
    with undo("Extrude"), kept_selection():
        for path, indices in grouped.items():  # one call per mesh, like polyBevel3
            offsets = _extrude_offsets(path, indices)
            mesh = om.MFnMesh(_dag(path))
            before, sources = mesh.numPolygons, {face: mesh.getPolygonVertices(face) for face in indices}
            node = cmds.polyExtrudeFacet(_components(path, "f", indices), keepFacesTogether=True, divisions=1,
                                         constructionHistory=True)[0]
            mesh = om.MFnMesh(_dag(path))  # caps keep the face ids and corner order, on new vertices
            pairs = {cap: source for face in indices for cap, source in zip(mesh.getPolygonVertices(face), sources[face])}
            _extruded[node] = (path, [(cap, source, offsets[source]) for cap, source in pairs.items()])
            _shift(path, [(cap, offset) for cap, _, offset in _extruded[node][1]], centimeters(thickness))
            sides = _components(path, "f", range(before, mesh.numPolygons))
            cmds.polySoftEdge(cmds.polyListComponentConversion(sides, toEdge=True), angle=EXTRUDE_SOFT_ANGLE,
                              constructionHistory=True)
            nodes.append(node)
    return nodes


def edit_extrude(nodes, thickness):
    """Set the thickness (scene units) of extrudes made by extrude() in this session; the current one is measured
    from the mesh, so Undo in between stays consistent."""
    if not thickness:
        raise ValueError("Extrude thickness must not be zero.")
    with undo("Edit extrude"):
        for node in nodes:
            if node not in _extruded:
                continue
            path, moves = _extruded[node]
            points = om.MFnMesh(_dag(path)).getPoints()
            cap, source, offset = moves[0]
            current = (points[cap] - points[source]) * offset / (offset * offset)
            _shift(path, [(cap, offset) for cap, _, offset in moves], centimeters(thickness) - current)
    return nodes


class AngleTarget(NamedTuple):
    kind: str
    vector: om.MVector
    tilt: float


def angle_target():
    """Capture a world-space target direction from one edge, 2 vertices (line), faces, or 3+ vertices (plane)."""
    picked = _picked()
    if not picked:
        raise ValueError("Select one edge, two vertices, faces, or 3+ vertices.")
    all_items = [item for items in picked.values() for item in items]
    if all(".e[" in item for item in all_items):
        edges = _active_components(om.MFn.kMeshEdgeComponent)
        if len(edges) != 1:
            raise ValueError("Select one edge, two vertices, faces, or 3+ vertices.")
        _, (a, b) = _edge_points(*edges[0])
        vec = b - a
        kind = "Edge"
    elif all(".vtx[" in item for item in all_items):
        pts = [pt for _, pt in _vertex_points(picked)]
        if len(pts) == 2:
            vec = pts[1] - pts[0]
            kind = "Line"
        elif len(pts) >= 3:
            _, vec = _fit_world_plane(pts)
            kind = "Plane"
        else:
            raise ValueError("Select one edge, two vertices, faces, or 3+ vertices.")
    elif all(".f[" in item for item in all_items):
        vec = om.MVector(0, 0, 0)
        for path, items in picked.items():
            dag = _dag(path)
            mesh = om.MFnMesh(dag)
            poly = om.MItMeshPolygon(dag)
            for idx in _indices(items):
                poly.setIndex(idx)
                area = poly.getArea(om.MSpace.kWorld)
                vec += mesh.getPolygonNormal(idx, om.MSpace.kWorld).normal() * max(area, 1e-9)
        kind = "Face"
    else:
        raise ValueError("Select one edge, two vertices, faces, or 3+ vertices.")
    if vec.length() <= SURFACE_SNAP_EPS_CM:
        raise ValueError("The selected reference has zero length or area.")
    vec = vec.normal()
    tilt = math.degrees(math.acos(min(1.0, max(abs(vec.x), abs(vec.y), abs(vec.z)))))
    return AngleTarget(kind, vec, tilt)


def match_angle(paths, target, axis="Auto"):
    """Rotate selected transforms by the shortest arc so their Auto/X/Y/Z local axis aligns with target.vector."""
    if target is None:
        raise ValueError("Set a target angle first.")
    transforms = _transform_paths(paths)
    if not transforms:
        raise ValueError("Select at least one object to rotate.")
    if len(_parentmost(transforms)) != len(transforms):
        raise ValueError("Select transforms that do not contain one another.")
    _ensure_settable(transforms, "rotateX", "rotateY", "rotateZ")
    rotations = []
    for path in transforms:
        world = _dag(path).inclusiveMatrix()
        axes = tuple((om.MVector(*basis) * world).normal() for basis in ((1, 0, 0), (0, 1, 0), (0, 0, 1)))
        idx = max(range(3), key=lambda i: abs(axes[i] * target.vector)) if axis == "Auto" else _axis_index(axis)
        current = axes[idx]
        goal = target.vector if (current * target.vector) >= 0 else -target.vector
        delta = om.MQuaternion(current, goal)
        euler = delta.asEulerRotation()
        angle = math.degrees(math.acos(max(-1.0, min(1.0, current * goal))))
        rotations.append((path, (math.degrees(euler.x), math.degrees(euler.y), math.degrees(euler.z)), angle))
    with undo("Match angle"):
        for path, deg, angle in rotations:
            if angle > 1e-5:
                cmds.rotate(*deg, path, relative=True, worldSpace=True)
    return len(rotations), max(angle for _, _, angle in rotations)


def align(paths, justify):
    """Move selected transforms so their bounds match the last one per axis, like Houdini Match Size:
    justify is (x, y, z) of JUSTIFY; Skip leaves that axis."""
    if all(mode == "Skip" for mode in justify):
        raise ValueError("Choose Min, Center or Max on at least one axis.")
    transforms = _transform_paths(paths)
    if len(transforms) < 2:
        raise ValueError("Select at least two polygon transforms to align.")
    if len(_parentmost(transforms)) != len(transforms):
        raise ValueError("Select transforms that do not contain one another to align.")
    zero = (0.0, 0.0, 0.0)
    last = _bounds_cm([transforms[-1]])
    target = _justified(last["min"], last["max"], justify, zero)
    _ensure_settable(transforms[:-1], "translateX", "translateY", "translateZ")
    offsets = []
    for path in transforms[:-1]:
        box = _bounds_cm([path])
        offsets.append((path, [b - a for a, b in zip(_justified(box["min"], box["max"], justify, zero), target)]))
    with undo("Align"):
        for path, offset in offsets:
            if max(map(abs, offset)) > _DEGENERATE_LENGTH_CM:
                cmds.move(*map(scene_units, offset), path, relative=True, worldSpace=True)
    return len(offsets)


def set_pivot(paths, justify=("Center",) * 3):
    """Move pivots to each object's bounds per axis (JUSTIFY; Skip keeps that axis); None: world origin."""
    transforms = _transform_paths(paths)
    positions = []
    for path in transforms:
        position = (0.0, 0.0, 0.0)
        if justify is not None:
            box = _bounds_cm([path])
            keep = [centimeters(value) for value in cmds.xform(path, query=True, worldSpace=True, rotatePivot=True)]
            position = _justified(box["min"], box["max"], justify, keep)
        positions.append((path, tuple(map(scene_units, position))))
    with undo("Set pivot"):
        for path, position in positions:
            cmds.xform(path, worldSpace=True, pivots=position, preserve=True)
    return len(positions)


MIRROR_PLANES = {"World": 2, "Object": 1}  # polyMirrorFace mirrorAxis: world origin or object pivot
MIRROR_SIDES = {"+ to -": 1, "- to +": 0}   # polyMirrorFace axisDirection: which half is kept and copied
MIRROR_MERGE_CM = 1e-3


def mirror(paths, axis="x", plane="World", side="+ to -"):
    """Symmetrize each mesh across the plane: cut the other half, mirror the kept half, weld the seam.
    The polyMirror node stays in history for later tweaks. Returns the mesh count."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Mirror")
    with undo("Mirror"):
        for path in meshes:
            cmds.polyMirrorFace(path, mirrorAxis=MIRROR_PLANES[plane], axis=_axis_index(axis),
                                axisDirection=MIRROR_SIDES[side], mergeMode=1, cutMesh=1,
                                mergeThreshold=scene_units(MIRROR_MERGE_CM))
    return len(meshes)


def _ladder(count, start):
    """Chords that split a polygon into parallel quad strips: (position, position) pairs, start..start+count-1.
    Even sides give only quads; odd sides leave one triangle at the far end."""
    return [((start + i) % count, (start + count + 1 - i) % count) for i in range(2, (count + 1) // 2)]


FILL_MODES = ("Smart", "Quads", "Grid", "Cap")
VISIBLE_FILL_MODES = ("Smart", "Quads", "Cap")  # Grid hidden in UI for now
GRID_RIM_LIMIT = 64
GRID_PLANE_TOLERANCE = 0.002  # relative to the widest side of the opening
GRID_ASPECT_WEIGHT = 0.03
GRID_MIN_TURN = 1e-10  # normalized corner cross product
PROFILE_ALIGNMENT_TOLERANCE = 0.015  # relative to the bottom edge
PROFILE_FLAT_TOP_TOLERANCE = 0.002
PROFILE_MIN_BASE_HEIGHT = 0.35  # preserve a distinctly tall region below the corner bevel
PROFILE_MIN_TAPER = 0.1


def _project_2d(points, ids):
    """Project a 3D polygon loop onto its Newell best-fit 2D plane with CCW winding."""
    n = len(ids)
    nx = ny = nz = 0.0
    for i in range(n):
        a, b = points[ids[i]], points[ids[(i + 1) % n]]
        nx += (a.y - b.y) * (a.z + b.z)
        ny += (a.z - b.z) * (a.x + b.x)
        nz += (a.x - b.x) * (a.y + b.y)
    normal = om.MVector(nx, ny, nz)
    normal = normal.normal() if normal.length() > 1e-10 else om.MVector(0, 1, 0)
    ref = om.MVector(1, 0, 0) if abs(normal.x) < 0.9 else om.MVector(0, 1, 0)
    u = (normal ^ ref).normal()
    v = (normal ^ u).normal()
    poly = [(om.MVector(points[i]) * u, om.MVector(points[i]) * v) for i in ids]
    area = sum(poly[i][0] * poly[(i + 1) % n][1] - poly[(i + 1) % n][0] * poly[i][1] for i in range(n))
    if area < 0:
        poly = [(x, -y) for x, y in poly]
    return poly


def _cross2(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _seg_cross(a, b, c, d):
    d1, d2 = _cross2(a, b, c), _cross2(a, b, d)
    d3, d4 = _cross2(c, d, a), _cross2(c, d, b)
    return ((d1 > 1e-9 and d2 < -1e-9) or (d1 < -1e-9 and d2 > 1e-9)) and (
        (d3 > 1e-9 and d4 < -1e-9) or (d3 < -1e-9 and d4 > 1e-9))


def _inside_poly(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _in_cone(prev, curr, nxt, target):
    """True when ray curr -> target points strictly into the interior of CCW corner (prev, curr, nxt)."""
    eps = 1e-9
    if _cross2(prev, curr, nxt) >= -eps:  # convex or straight
        return _cross2(curr, nxt, target) > eps and _cross2(prev, curr, target) > eps
    # reflex corner: interior is the complement of the exterior wedge
    return not (_cross2(curr, target, nxt) >= -eps and _cross2(target, curr, prev) >= -eps)


def _point_on_segment(pt, a, b, eps=1e-7):
    abx, aby = b[0] - a[0], b[1] - a[1]
    length_sq = abx * abx + aby * aby
    if length_sq <= eps * eps:
        return math.hypot(pt[0] - a[0], pt[1] - a[1]) <= eps
    t = ((pt[0] - a[0]) * abx + (pt[1] - a[1]) * aby) / length_sq
    if t < -eps or t > 1.0 + eps:
        return False
    px, py = a[0] + t * abx, a[1] + t * aby
    return math.hypot(pt[0] - px, pt[1] - py) <= eps


def _valid_chord(poly, i, j):
    n = len(poly)
    if abs(i - j) <= 1 or (i == 0 and j == n - 1) or (j == 0 and i == n - 1):
        return False
    a, b = poly[i], poly[j]
    if not _in_cone(poly[(i - 1) % n], a, poly[(i + 1) % n], b):
        return False
    if not _in_cone(poly[(j - 1) % n], b, poly[(j + 1) % n], a):
        return False
    for k in range(n):
        if k not in (i, j) and _point_on_segment(poly[k], a, b):
            return False
        k2 = (k + 1) % n
        if k in (i, j) or k2 in (i, j):
            continue
        if _seg_cross(a, b, poly[k], poly[k2]):
            return False
    return True


def _vec_angle_deg(u, v):
    lu, lv = math.hypot(u[0], u[1]), math.hypot(v[0], v[1])
    if lu <= 1e-12 or lv <= 1e-12:
        return 0.0
    cos_a = max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1]) / (lu * lv)))
    return math.degrees(math.acos(cos_a))


def _chord_corner_angles(p, i, j):
    """Return the 4 new interior corner angles (in degrees) created by splitting polygon p along chord (i, j)."""
    n = len(p)
    a, b = p[i], p[j]
    ab = (b[0] - a[0], b[1] - a[1])
    ba = (-ab[0], -ab[1])
    ai_prev = (p[(i - 1) % n][0] - a[0], p[(i - 1) % n][1] - a[1])
    ai_next = (p[(i + 1) % n][0] - a[0], p[(i + 1) % n][1] - a[1])
    bj_prev = (p[(j - 1) % n][0] - b[0], p[(j - 1) % n][1] - b[1])
    bj_next = (p[(j + 1) % n][0] - b[0], p[(j + 1) % n][1] - b[1])
    return (
        _vec_angle_deg(ai_prev, ab),
        _vec_angle_deg(ab, ai_next),
        _vec_angle_deg(bj_prev, ba),
        _vec_angle_deg(ba, bj_next),
    )


def _continues_edge(p, i, j, tol_deg=12.0):
    """True when chord i -> j continues an incoming straight boundary edge at vertex i within tol_deg."""
    n = len(p)
    a, b = p[i], p[j]
    ab = (b[0] - a[0], b[1] - a[1])
    in_prev = (a[0] - p[(i - 1) % n][0], a[1] - p[(i - 1) % n][1])
    in_next = (a[0] - p[(i + 1) % n][0], a[1] - p[(i + 1) % n][1])
    return _vec_angle_deg(in_prev, ab) <= tol_deg or _vec_angle_deg(in_next, ab) <= tol_deg


def _split_polygon(poly, ids, mode="Smart"):
    """Concave-safe recursive polygon split returning [(vtx_a, vtx_b), ...] chords strictly inside the polygon.
    Smart: hard-surface decomposition (continues straight edges across reflex notches, peels clean across-strip quads,
    penalizes skinny sliver angles and rim-hugging curve ears).
    Quads: strongly prefers even/4-sided sub-polygons to maximize pure quads."""
    chords = []
    stack = [(poly, ids)]
    while stack:
        p, loop = stack.pop()
        n = len(loop)
        if n <= 4:
            continue
        reflex = {i for i in range(n) if _cross2(p[(i - 1) % n], p[i], p[(i + 1) % n]) < -1e-6}
        if not reflex:
            # Convex polygon: parallel quad strips along shortest total chord span (pure quads on even sides)
            best_start = min(
                range(n),
                key=lambda s: sum(math.hypot(p[a][0] - p[b][0], p[a][1] - p[b][1]) for a, b in _ladder(n, s)))
            chords.extend((loop[a], loop[b]) for a, b in _ladder(n, best_start))
            continue
        best_pair, best_cost = None, math.inf
        for i in range(n):
            for j in range(i + 2, n):
                if i == 0 and j == n - 1:
                    continue
                if not _valid_chord(p, i, j):
                    continue
                na, nb = j - i + 1, n - j + i + 1
                dist = math.hypot(p[i][0] - p[j][0], p[i][1] - p[j][1])
                if mode == "Quads":
                    weight = 0.35 if (na == 4 or nb == 4) else (0.48 if (na % 2 == 0 and nb % 2 == 0) else 1.0)
                    if i in reflex or j in reflex:
                        weight *= 0.8
                else:  # Smart hard-surface decomposition
                    angles = _chord_corner_angles(p, i, j)
                    min_ang = min(angles)
                    weight = 1.0
                    # 1. Reflex corner resolution + straight-edge continuation (cleanly separates notches).
                    ri, rj = i in reflex, j in reflex
                    ci = ri and _continues_edge(p, i, j)
                    cj = rj and _continues_edge(p, j, i)
                    if ci and cj:
                        weight *= 0.18
                    elif ri and rj:
                        weight *= 0.50
                    elif ci or cj:
                        weight *= 0.42
                    elif ri or rj:
                        weight *= 0.72
                    # 2. Prefer peeling clean quads; avoid unnecessary triangles.
                    if na == 4 or nb == 4:
                        weight *= 0.58
                    elif na == 3 or nb == 3:
                        weight *= 1.45
                    elif na % 2 == 0 and nb % 2 == 0:
                        weight *= 0.88
                    # 3. Penalize skinny sliver corners & rim-hugging curve ears.
                    if min_ang < 22.0:
                        weight *= (22.0 / max(min_ang, 1.0)) ** 1.6
                    elif min_ang >= 55.0:
                        weight *= 0.85
                cost = dist * weight
                if cost < best_cost:
                    best_cost, best_pair = cost, (i, j)
        if best_pair is None:
            # Fallback: find any strictly valid chord ignoring weights
            for i in range(n):
                for j in range(i + 2, n):
                    if not (i == 0 and j == n - 1) and _valid_chord(p, i, j):
                        best_pair = (i, j)
                        break
                if best_pair is not None:
                    break
        if best_pair is None:
            break
        i, j = best_pair
        chords.append((loop[i], loop[j]))
        stack.append((p[i:j + 1], loop[i:j + 1]))
        stack.append((p[j:] + p[:i + 1], loop[j:] + loop[:i + 1]))
    return chords


def _quad_fill(meshes, faces=None, mode="Smart"):
    """Split n-gons (all, or only {mesh: face indices}) using concave-safe Smart or Quads decomposition;
    returns the n-gon count."""
    chords = []
    for path in meshes:
        dag = _dag(path)
        points = om.MFnMesh(dag).getPoints(om.MSpace.kWorld)
        polygons = om.MItMeshPolygon(dag)
        while not polygons.isDone():
            ids = list(polygons.getVertices())
            if len(ids) > 4 and (faces is None or faces.get(path) is None or polygons.index() in faces[path]):
                poly2d = _project_2d(points, ids)
                pairs = _split_polygon(poly2d, ids, mode=mode)
                chords.append((path, pairs))
            polygons.next()
    # Splitting through existing vertices keeps vertex IDs, so every chord stays valid.
    for path, pairs in chords:
        for a, b in pairs:
            cmds.polyConnectComponents(f"{path}.vtx[{a}]", f"{path}.vtx[{b}]")
    return len(chords)


def quad_fill(paths, mode="Quads"):
    """Turn n-gons into clean quads/strips in one Undo step: selected faces only, or every n-gon of a selected object.
    Returns the n-gon count."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Quad fill")
    faces = {path: None if indices is None else set(indices) for path, indices in _scoped(meshes, "f").items()}
    with undo("Quad fill"):
        return _quad_fill(meshes, faces, mode=mode)


def _coons_grid(border, columns, rows):
    """Transfinite interpolation with the four boundary chains held fixed."""
    import numpy as np

    half = columns + rows
    bottom = border[:columns + 1]
    right = border[columns:half + 1]
    top = border[half:half + columns + 1][::-1]
    left = np.concatenate((border[:1], border[half + columns + 1:][::-1], top[:1]))
    u = np.linspace(0.0, 1.0, columns + 1)[None, :, None]
    v = np.linspace(0.0, 1.0, rows + 1)[:, None, None]
    blends = ((1 - v) * ((1 - u) * bottom[0] + u * bottom[-1])
              + v * ((1 - u) * top[0] + u * top[-1]))
    return ((1 - v) * bottom + v * top
            + (1 - u) * left[:, None, :] + u * right[:, None, :] - blends)


def _grid_boundary(points, ids):
    """Normalize a simple, nearly planar rim without changing its winding."""
    import numpy as np

    count = len(ids)
    if count < 4 or count % 2 or count > GRID_RIM_LIMIT or len(set(ids)) != count:
        return None
    spatial = np.array([tuple(points[i])[:3] for i in ids])
    flat = np.array(_project_2d(points, ids))
    span = max(np.ptp(flat, axis=0))
    if not span:
        return None
    plane = np.linalg.svd(spatial - spatial.mean(axis=0), compute_uv=False)
    if plane[-1] > plane[0] * GRID_PLANE_TOLERANCE:
        return None
    flat = (flat - flat[0]) / span
    if any(_seg_cross(flat[a], flat[(a + 1) % count], flat[b], flat[(b + 1) % count])
           for a in range(count) for b in range(a + 2, count) if (b + 1) % count != a):
        return None

    return flat, spatial


def _profile_chords(flat, ids):
    """Match opposite bevel segments on a rounded top with a wide, unsplit base."""
    import numpy as np

    size = len(ids)
    half = size // 2
    if half < 3:
        return []
    for start in range(size):
        rim = np.roll(flat, -start, axis=0)
        across = rim[-1] - rim[0]
        width = np.linalg.norm(across)
        if not width:
            continue
        across /= width
        height_axis = np.array((-across[1], across[0]))
        left = rim[:half]
        right = rim[half:][::-1]
        center = (left + right) / 2
        levels = (center - center[0]) @ height_axis
        if levels[-1] < 0:
            levels = -levels
        top = levels[-1]
        tolerance = width * PROFILE_ALIGNMENT_TOLERANCE
        widths = (right - left) @ across
        if (top <= tolerance or levels[1] < top * PROFILE_MIN_BASE_HEIGHT
                or widths[-1] > width * (1 - PROFILE_MIN_TAPER) or widths.min() <= tolerance
                or np.max(np.abs((right - left) @ height_axis)) > tolerance
                or np.max(np.abs((center - center[0]) @ across)) > tolerance
                or np.min(np.diff(levels)) < -tolerance):
            continue

        rows = [i for i in range(1, half - 1) if top - levels[i] > width * PROFILE_FLAT_TOP_TOLERANCE]
        if not rows:
            continue
        last = rows[-1]
        chords = [(i, size - 1 - i) for i in rows]
        # A flat top can contain several collinear rim segments. Close their corners locally.
        for i in range(last + 2, half):
            chords.extend(((last, i), (size - 1 - i, size - 1 - last)))
        if all(_valid_chord(rim, i, j) for i, j in chords):
            ordered = ids[start:] + ids[:start]
            return [(ordered[i], ordered[j]) for i, j in chords]
    return []


def _grid_layout(flat, spatial, ids):
    """Find a consistently oriented all-quad grid for a compatible rim."""
    import numpy as np

    count = len(ids)
    best = None
    for start in range(count):
        border = np.roll(flat, -start, axis=0)
        for columns in range(1, count // 2):
            rows = count // 2 - columns
            grid = _coons_grid(border, columns, rows)
            cell = np.stack((grid[:-1, :-1], grid[:-1, 1:], grid[1:, 1:], grid[1:, :-1]))
            edges = np.roll(cell, -1, axis=0) - cell
            following = np.roll(edges, -1, axis=0)
            turns = edges[..., 0] * following[..., 1] - edges[..., 1] * following[..., 0]
            if turns.min() <= GRID_MIN_TURN:
                continue
            lengths = np.linalg.norm(edges, axis=-1)
            cosine = np.abs(np.sum(edges * following, axis=-1) / (lengths * np.roll(lengths, -1, axis=0)))
            aspect = np.log(lengths.max(axis=0) / lengths.min(axis=0))
            score = float(cosine.max() + cosine.mean() + GRID_ASPECT_WEIGHT * aspect.mean())
            if best is None or score < best[0]:
                best = score, start, columns, rows
    if best is None:
        return None
    _, start, columns, rows = best
    ordered = ids[start:] + ids[:start]
    return ordered, _coons_grid(np.roll(spatial, -start, axis=0), columns, rows)


def _append_grid(path, layout):
    rim, grid = layout
    rows, columns, _ = grid.shape
    ring = ([(0, x) for x in range(columns)]
            + [(y, columns - 1) for y in range(1, rows)]
            + [(rows - 1, x) for x in range(columns - 2, -1, -1)]
            + [(y, 0) for y in range(rows - 2, 0, -1)])
    vertices = dict(zip(ring, rim, strict=True))
    inverse = _dag(path).inclusiveMatrixInverse()
    cmds.select(path, replace=True)
    face_count = cmds.polyEvaluate(path, face=True)
    next_index = cmds.polyEvaluate(path, vertex=True)
    for y in range(rows - 1):
        for x in range(columns - 1):
            corners = ((y, x), (y, x + 1), (y + 1, x + 1), (y + 1, x))
            append = []
            for corner in corners:
                if corner in vertices:
                    append.append(vertices[corner])
                else:
                    point = om.MPoint(*grid[corner]) * inverse
                    append.append(tuple(scene_units(coord) for coord in (point.x, point.y, point.z)))
                    vertices[corner] = next_index
                    next_index += 1
            cmds.polyAppendVertex(append=append, constructionHistory=False)
            face_count += 1
            if (cmds.polyEvaluate(path, face=True) != face_count
                    or cmds.polyEvaluate(path, vertex=True) != next_index):
                raise RuntimeError("Grid fill could not append the expected face.")


def _grid_fill(meshes, created):
    fallback = {}
    profiles = {}
    for path in meshes:
        dag = _dag(path)
        mesh = om.MFnMesh(dag)
        points = mesh.getPoints(om.MSpace.kWorld)
        patches = {}
        rails = {}
        for face in sorted(created[path]):
            ids = list(mesh.getPolygonVertices(face))
            boundary = _grid_boundary(points, ids) if len(ids) > 4 else None
            if boundary is None:
                continue
            flat, spatial = boundary
            chords = _profile_chords(flat, ids)
            if chords:
                rails[face] = chords
            else:
                layout = _grid_layout(flat, spatial, ids)
                if layout is not None:
                    patches[face] = layout
        if patches:
            cmds.delete(_components(path, "f", sorted(patches)))
        fallback[path] = {face - sum(removed < face for removed in patches)
                          for face in created[path] - patches.keys() - rails.keys()}
        profiles[path] = [chord for chords in rails.values() for chord in chords]
        first_face = cmds.polyEvaluate(path, face=True) if patches else None
        for patch in patches.values():
            _append_grid(path, patch)
        if patches:
            polygons = om.MItMeshPolygon(_dag(path))
            end_face = cmds.polyEvaluate(path, face=True)
            occurrences = Counter()
            for face in range(first_face, end_face):
                polygons.setIndex(face)
                occurrences.update(polygons.getEdges())
            interior = [edge for edge, count in occurrences.items() if count == 2]
            if interior:
                cmds.polySoftEdge(_components(path, "e", interior), angle=180, constructionHistory=False)
    fallback_count = _quad_fill(meshes, fallback, mode="Quads")
    for path, chords in profiles.items():
        for a, b in chords:
            cmds.polyConnectComponents(f"{path}.vtx[{a}]", f"{path}.vtx[{b}]")
        if chords:
            dag = _dag(path)
            mesh = om.MFnMesh(dag)
            vertices = om.MItMeshVertex(dag)
            interior = []
            for a, b in chords:
                vertices.setIndex(a)
                interior.extend(edge for edge in vertices.getConnectedEdges() if b in mesh.getEdgeVertices(edge))
            cmds.polySoftEdge(_components(path, "e", interior), angle=180, constructionHistory=False)
    return fallback_count


def fill_holes(paths, mode="Smart"):
    """Cap open borders with Smart, Quads, Grid or Cap. Return the number of holes."""
    if mode not in FILL_MODES:
        raise ValueError("Choose " + ", ".join(FILL_MODES) + ".")
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Fill holes")
    created, rims = {}, {}
    with undo("Fill holes"), kept_selection(preserve_mode=True):
        for path, scope in _scoped(meshes, "e").items():
            border = _border_edges(path)
            if scope is not None:
                border = sorted(set(border).intersection(scope))
            before = cmds.polyEvaluate(path, face=True)
            if border:
                cmds.polyCloseBorder(_components(path, "e", border))  # one edge of a hole caps the whole loop
                rims[path] = border
            created[path] = set(range(before, cmds.polyEvaluate(path, face=True)))
        if mode in ("Smart", "Quads"):
            _quad_fill(meshes, created, mode=mode)
        elif mode == "Grid":
            fallback = _grid_fill(meshes, created)
            if fallback:
                cmds.warning(f"Grid Fill used Quads for {fallback} unsupported hole(s).")
        for path, border in rims.items():
            # Clean hard/soft rim shading on the newly capped border so flat caps never get shading gradients
            cmds.polySoftEdge(_components(path, "e", border), angle=EXTRUDE_SOFT_ANGLE, constructionHistory=False)
    return sum(len(faces) for faces in created.values())


def _border_edges(path):
    edges = om.MItMeshEdge(_dag(path))
    found = []
    while not edges.isDone():
        if edges.onBoundary():
            found.append(edges.index())
        edges.next()
    return found


def _short_edges(path, points=None):
    """Zero-length edges (shorter than SHORT_EDGE_CM); with points, only edges whose both vertices are in it."""
    edges = om.MItMeshEdge(_dag(path))
    found = []
    while not edges.isDone():
        if edges.length(om.MSpace.kWorld) < SHORT_EDGE_CM and (
                points is None or (edges.vertexId(0) in points and edges.vertexId(1) in points)):
            found.append(edges.index())
        edges.next()
    return found


def mirror_duplicate(paths, axis="x"):
    """Duplicate the selected hierarchy and reflect its world matrix through the chosen origin plane."""
    index = _axis_index(axis)
    transforms = _parentmost(_transform_paths(paths))
    mirrored = []
    with undo("Mirror duplicate"):
        for path in transforms:
            matrix = cmds.xform(path, query=True, worldSpace=True, matrix=True)
            for position in range(index, len(matrix), 4):
                matrix[position] = -matrix[position]
            name = f":{path.rsplit('|', 1)[-1]}_mirror"
            duplicate = cmds.duplicate(path, name=name, returnRootsOnly=True)[0]
            full_path = path.rsplit("|", 1)[0] + "|" + duplicate.rsplit("|", 1)[-1]
            _ensure_settable([full_path], "scaleX", "scaleY", "scaleZ", "rotateX", "rotateY", "rotateZ",
                             "translateX", "translateY", "translateZ", "shearXY", "shearXZ", "shearYZ")
            cmds.xform(full_path, worldSpace=True, matrix=matrix)
            mirrored.append(full_path)
    return mirrored


def diagnose(paths):
    """Topology issues across meshes: [(issue, severity, [component names])], errors first, empty kinds omitted."""
    found = {}

    def add(issue, components):
        found.setdefault(issue, []).extend(components)

    for path in _mesh_paths(paths):
        dag = _dag(path)
        add("Non-manifold edges", cmds.polyInfo(path, nonManifoldEdges=True) or [])
        add("Non-manifold vertices", cmds.polyInfo(path, nonManifoldVertices=True) or [])
        add("Lamina faces", cmds.polyInfo(path, laminaFaces=True) or [])
        zero, ngons = [], []
        faces = om.MItMeshPolygon(dag)
        while not faces.isDone():
            if faces.getArea(om.MSpace.kWorld) < ZERO_AREA_CM2:
                zero.append(faces.index())
            if faces.polygonVertexCount() > 4:
                ngons.append(faces.index())
            faces.next()
        add("Zero-area faces", _components(path, "f", zero))
        add("Zero-length edges", _components(path, "e", _short_edges(path)))
        add("N-gons", _components(path, "f", ngons))
        add("Open borders", _components(path, "e", _border_edges(path)))
    return [(issue, ISSUES[issue], components) for issue, components in
            sorted(found.items(), key=lambda item: SEVERITY.index(ISSUES[item[0]])) if components]


def component_count(components):
    return len(cmds.ls(components, flatten=True) or [])


def live_size(space="World", unit="cm"):
    """Size of the active selection (objects or components). Local needs one object; returns XYZ in unit."""
    selection = cmds.ls(selection=True, long=True) or []
    if not selection:
        raise ValueError("Select objects or components.")
    if space == "World":
        box = cmds.exactWorldBoundingBox(*selection, calculateExactly=True)
        size_cm = [om.MDistance(box[i + 3] - box[i], om.MDistance.uiUnit()).asCentimeters() for i in range(3)]
    else:
        if len(selection) != 1 or "." in selection[0]:
            raise ValueError("Local size needs one selected object.")
        shapes = _shape_paths(selection)
        if len(shapes) != 1:
            raise ValueError("Local size needs one selected mesh.")
        shape = shapes[0]
        local = cmds.getAttr(shape + ".boundingBoxSize")[0]  # shape object space, scene units
        scale = om.MTransformationMatrix(_dag(shape).inclusiveMatrix()).scale(om.MSpace.kWorld)
        size_cm = [abs(om.MDistance(value, om.MDistance.uiUnit()).asCentimeters() * factor)
                   for value, factor in zip(local, scale)]
    return tuple(from_centimeters(value, unit) for value in size_cm)


def rename(paths, base):
    """Rename mesh transforms, preserving namespaces and reporting Maya's unique names."""
    base = base.strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", base):
        raise ValueError("Use a name that starts with a letter or underscore and contains only letters, digits, and underscores.")
    transforms = _transform_paths(paths)
    nodes = [_dag(path).node() for path in transforms]
    indices = sorted(range(len(transforms)), key=lambda index: transforms[index].count("|"), reverse=True)
    with undo("Rename"):
        for index in indices:
            path = transforms[index]
            leaf = path.rsplit("|", 1)[-1]
            namespace = leaf.rpartition(":")[0]
            name = base if len(transforms) == 1 else f"{base}_{index + 1:02d}"
            name = f":{namespace}:{name}" if namespace else f":{name}"
            cmds.rename(path, name)
    return [om.MFnDagNode(node).fullPathName() for node in nodes]


def freeze_transforms(paths):
    transforms = _parentmost(_transform_paths(paths))
    shapes = [shape for path in transforms
              for shape in cmds.listRelatives(path, allDescendents=True, type="mesh", fullPath=True) or []]
    ensure_local(transforms + shapes, "Freeze Transforms")
    if any(_dag(shape).isInstanced() for shape in shapes):
        raise ValueError("Freeze requires meshes without instances.")
    _ensure_settable(transforms, "translateX", "translateY", "translateZ", "rotateX", "rotateY", "rotateZ",
                     "scaleX", "scaleY", "scaleZ")
    with undo("Freeze transforms"):
        cmds.makeIdentity(*transforms, apply=True, translate=True, rotate=True, scale=True)
    return len(transforms)


def reset_transforms(paths):
    transforms = _transform_paths(paths)
    _ensure_settable(transforms, "translateX", "translateY", "translateZ", "rotateX", "rotateY", "rotateZ",
                     "scaleX", "scaleY", "scaleZ")
    with undo("Reset transforms"):
        for path in transforms:
            cmds.setAttr(path + ".translate", 0, 0, 0)
            cmds.setAttr(path + ".rotate", 0, 0, 0)
            cmds.setAttr(path + ".scale", 1, 1, 1)
    return len(transforms)


def fix_issues(paths, issues):
    """Repair the chosen FIXABLE issues in one Undo step; returns {issue: count}. N-gons become parallel quad
    strips (one triangle on odd sides); zero-length edges collapse. Selected components limit the repair like
    Maya's tools: n-gons among the faces they convert to, zero-length edges between their vertices; a whole
    selected mesh is repaired whole."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Fix")
    as_sets = lambda scopes: {path: None if indices is None else set(indices) for path, indices in scopes.items()}
    faces, points = as_sets(_scoped(meshes, "f")), as_sets(_scoped(meshes, "vtx"))  # read before any edit
    fixed = {}
    with undo("Fix topology"):
        if "N-gons" in issues:
            fixed["N-gons"] = _quad_fill(meshes, faces, mode="Quads")  # keeps vertex IDs, so points stay valid below
        if "Zero-length edges" in issues:
            fixed["Zero-length edges"] = 0
            for path in meshes:  # one merge per mesh: polyMergeVertex refuses several objects
                short = _short_edges(path, points[path])
                if short:
                    fixed["Zero-length edges"] += len(short)
                    cmds.polyMergeVertex(cmds.polyListComponentConversion(_components(path, "e", short), toVertex=True),
                                         distance=scene_units(SHORT_EDGE_CM))
    return fixed


def _sharp_edges(path, scope, angle, smart):
    """(sharp, rest) edge indices of one mesh within scope (None: every edge). Sharp: faces meet sharper than
    angle degrees. Smart also skips bevel, fillet and cylinder segments: bends under SMART_CORNER_DEGREES whose
    curvature continues with the same sign across an opposite parallel quad edge (or matching bevel-corner triangle)."""
    dag = _dag(path)
    mesh = om.MFnMesh(dag)
    normals = [mesh.getPolygonNormal(face, om.MSpace.kWorld).normal() for face in range(mesh.numPolygons)]
    centers = []
    rings = []
    if smart:
        polygons = om.MItMeshPolygon(dag)
        while not polygons.isDone():
            centers.append(polygons.center(om.MSpace.kWorld))
            rings.append(list(polygons.getEdges()))
            polygons.next()
    bends, signs, dirs, faces_of = {}, {}, {}, {}
    edges = om.MItMeshEdge(dag)
    while not edges.isDone():
        faces = edges.getConnectedFaces()
        index = edges.index()
        if len(faces) == 2:
            f0, f1 = faces[0], faces[1]
            bends[index] = normals[f0].angle(normals[f1])
            if smart:
                diff = centers[f1] - centers[f0]
                signs[index] = 1 if diff * (normals[f0] - normals[f1]) < 0 else -1
                vec = edges.point(1, om.MSpace.kWorld) - edges.point(0, om.MSpace.kWorld)
                dirs[index] = vec.normal() if vec.length() > _DEGENERATE_LENGTH_CM else om.MVector(0, 0, 0)
                faces_of[index] = (f0, f1)
        edges.next()
    limit = math.radians(angle) + _SHARP_EPSILON_RADIANS
    corner = math.radians(SMART_CORNER_DEGREES)
    min_bend = math.radians(SMART_BEND_DEGREES)
    tangent = math.radians(SMART_TANGENT_DEGREES)

    def continues(index, other):
        ob = bends.get(other, 0.0)
        if not (min_bend <= ob < corner) or signs.get(other) != signs[index]:
            return False
        return bends[index] <= ob * SMART_STEP_RATIO or bends[index] < tangent

    def segment(index):
        """True when edge is part of a smooth bevel, fillet, corner fan or cylinder curve."""
        if bends[index] >= corner:
            return False
        for face in faces_of[index]:
            ring = rings[face]
            if len(ring) <= 4 and any(other != index and continues(index, other) for other in ring):
                return True
        return False

    sharp, rest = [], []
    for index in (range(mesh.numEdges) if scope is None else scope):
        hard = index in bends and bends[index] > limit and not (smart and segment(index))
        (sharp if hard else rest).append(index)
    return sharp, rest


def _classified(paths, action, angle, smart):
    meshes = _mesh_paths(paths)
    ensure_local(meshes, action)
    return [(path, *_sharp_edges(path, scope, angle, smart)) for path, scope in _scoped(meshes, "e").items()]


def _crease(path, edges, value):
    """polyCrease that leaves the selection alone once kept_selection restores it: the command's edge selection is
    applied lazily on the mesh's next evaluation, so evaluate now (it otherwise narrowed the next action's scope)."""
    cmds.polyCrease(_components(path, "e", edges), value=value)
    om.MFnMesh(_dag(path)).getPoints()


def remove_creases(path, edges=None):
    """Remove crease data from edges (default: zero-value entries only), never set 0: the GoZ plugin sends every
    edge with crease data, 0 included, as creased to ZBrush (probe 2026-12-07: 3 creased + 9 zeroed arrived as 12).
    polyCrease operation=1 is ignored on meshes without history, so clear all and re-crease the rest (undoable)."""
    try:
        ids, values = om.MFnMesh(_dag(path)).getCreaseEdges()
    except RuntimeError:  # never creased: no crease data
        return
    drop = set(edges or ())
    keep = {}
    for edge, value in zip(ids, values):
        if value > 0 and edge not in drop:
            keep.setdefault(value, []).append(edge)
    if len(ids) == sum(map(len, keep.values())):
        return
    cmds.polyCrease(path + ".e[*]", operation=2)
    for value, kept in keep.items():
        _crease(path, kept, value)
    om.MFnMesh(_dag(path)).getPoints()  # see _crease


def crease_by_angle(paths, angle=CREASE_ANGLE_DEFAULT, level=CREASE_LEVEL_RANGE[1], smart=False):
    """Crease every edge whose faces meet sharper than angle (degrees); clear creases on the other edges.
    Smart skips bevel and fillet segments (see _sharp_edges). Works on the selected edges (faces and vertices
    convert to edges) or the whole selected object. Returns the creased edge count."""
    sharp = _classified(paths, "Crease", angle, smart)
    with undo("Smart crease" if smart else "Crease by angle"), kept_selection():  # polyCrease selects its edges
        for path, indices, rest in sharp:
            if rest:
                remove_creases(path, rest)
            if indices:
                _crease(path, indices, level)
    return sum(len(indices) for _, indices, _ in sharp)


def uncrease(paths):
    """Clear creases on the selected edges (faces and vertices convert to edges), or on every edge of a whole
    selected mesh. Returns how many creased edges were cleared."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Uncrease")
    cleared = []
    for path, scope in _scoped(meshes, "e").items():
        try:
            ids, values = om.MFnMesh(_dag(path)).getCreaseEdges()
        except RuntimeError:  # a mesh that was never creased has no crease data: Maya raises kFailure
            continue
        allowed = None if scope is None else set(scope)
        creased = [edge for edge, value in zip(ids, values) if value > 0 and (allowed is None or edge in allowed)]
        if creased:
            cleared.append((path, creased))
    with undo("Uncrease"), kept_selection():
        for path, creased in cleared:
            remove_creases(path, creased)
    return sum(len(creased) for _, creased in cleared)


def _crease_targets(path, picked):
    """Edges Crease acts on: the outline of selected faces (a selected patch creases its rim, not its inside),
    selected edges as they are, edges of selected vertices; every edge of a whole selected mesh."""
    if not picked:
        return list(range(om.MFnMesh(_dag(path)).numEdges))
    faces = [item for item in picked if ".f[" in item]
    rest = [item for item in picked if ".f[" not in item]
    outline = _indices(cmds.polyListComponentConversion(faces, toEdge=True, border=True)) if faces else []
    return sorted(set(outline) | set(_indices(cmds.polyListComponentConversion(rest, toEdge=True)) if rest else set()))


def crease_selected(paths, level=CREASE_LEVEL_RANGE[1]):
    """Crease at level whatever the angle (see _crease_targets for which edges). Returns the creased edge count."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Crease")
    picked = _picked()
    chosen = [(path, _crease_targets(path, picked.get(path))) for path in meshes]
    with undo("Crease"), kept_selection():  # polyCrease selects its edges
        for path, edges in chosen:
            if edges:
                _crease(path, edges, level)
    return sum(len(edges) for _, edges in chosen)


def smart_hard_soft(paths, angle):
    """Harden real hard-surface edges sharper than angle (skipping bevel and fillet segments, see _sharp_edges)
    and soften the rest, on the selected components or whole selected meshes. Returns the hard edge count."""
    sharp = _classified(paths, "Smart Hard/Soft", angle, True)
    with undo("Smart Hard/Soft"), kept_selection():
        for path, indices, rest in sharp:  # one call per mesh: polySoftEdge refuses several objects
            if rest:
                cmds.polySoftEdge(_components(path, "e", rest), angle=180, constructionHistory=False)
            if indices:
                cmds.polySoftEdge(_components(path, "e", indices), angle=0, constructionHistory=False)
    return sum(len(indices) for _, indices, _ in sharp)


def _split_edges(paths, action, keep):
    """[(mesh, edges where keep(mesh fn, edge, creases), the other edges)] within the selected components or whole
    selected meshes. creases: {edge: value > 0}."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, action)
    out = []
    for path, scope in _scoped(meshes, "e").items():
        mesh = om.MFnMesh(_dag(path))
        try:
            creases = {edge: value for edge, value in zip(*mesh.getCreaseEdges()) if value > 0}
        except RuntimeError:  # never creased
            creases = {}
        edges = range(mesh.numEdges) if scope is None else scope
        chosen = [edge for edge in edges if keep(mesh, edge, creases)]
        picked = set(chosen)
        out.append((path, chosen, [edge for edge in edges if edge not in picked]))
    return out


def hard_from_creases(paths):
    """Creased edges hard, the other edges soft. Returns the hard edge count."""
    split = _split_edges(paths, "Hard from creases", lambda mesh, edge, creases: edge in creases)
    with undo("Hard from creases"), kept_selection():
        for path, hard, soft in split:  # one call per mesh: polySoftEdge refuses several objects
            if soft:
                cmds.polySoftEdge(_components(path, "e", soft), angle=180, constructionHistory=False)
            if hard:
                cmds.polySoftEdge(_components(path, "e", hard), angle=0, constructionHistory=False)
    return sum(len(hard) for _, hard, _ in split)


def crease_from_hard(paths, level=CREASE_LEVEL_RANGE[1]):
    """Hard edges creased at level, creases cleared on the soft ones. Returns the creased edge count."""
    split = _split_edges(paths, "Crease from hard", lambda mesh, edge, creases: not mesh.isEdgeSmooth(edge))
    with undo("Crease from hard"), kept_selection():
        for path, hard, soft in split:
            if soft:
                remove_creases(path, soft)
            if hard:
                _crease(path, hard, level)
    return sum(len(hard) for _, hard, _ in split)


def smooth_preview(paths, level=SMOOTH_LEVEL_DEFAULT):
    """Toggle Maya smooth mesh preview (key 3) at level; creases shape it. Returns True when now on."""
    meshes = _mesh_paths(paths)
    on = not any(cmds.getAttr(path + ".displaySmoothMesh") for path in meshes)
    with undo("Smooth preview"):
        for path in meshes:
            cmds.setAttr(path + ".smoothLevel", level)
            cmds.setAttr(path + ".displaySmoothMesh", 2 if on else 0)
    return on


def smooth(paths, level=SMOOTH_LEVEL_DEFAULT):
    """Subdivide with OpenSubdiv Catmull-Clark, keeping creases; turns the preview off. Selected faces only, or
    the whole selected object. Returns mesh count."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Smooth")
    with undo("Smooth"), kept_selection():
        for path, faces in _scoped(meshes, "f").items():
            cmds.setAttr(path + ".displaySmoothMesh", 0)
            cmds.polySmooth(path if faces is None else _components(path, "f", faces), divisions=level,
                            subdivisionType=2, osdCreaseMethod=1)
    return len(meshes)


COPY_COUNT_RANGE = (1, 999)
COPY_COUNT_DEFAULT = 4
COPY_GRID_DEFAULT = (4, 1, 1)  # total items along X, Y, Z (source included)
COPY_MOVE_RANGE = (-1e6, 1e6)  # scene units
COPY_ROTATE_RANGE = (-360.0, 360.0)
COPY_SCALE_RANGE = (0.001, 1000.0)  # magnitude; negative mirrors
COPY_JITTER_RANGE = (0.0, 1e6)  # random offset amplitude per axis in scene units
COPY_SEED_RANGE = (0, 999999)
COPY_SPACES = ("World", "Object")  # axes of Move and Rotate: world or each source's own orientation
COPY_MODES = ("Linear", "Grid", "Radial")
RADIAL_DEFAULTS = dict(axis="Y", length_axis="Auto", orientation="Tangent", radius=50.0,
                       angle=360.0, start=0.0, bend=0.0, twist=0.0, auto_fit=False, gap=0.0)
COPY_WRAP_MODES = ("Off", "Stick", "Align", "Project", "Curve", "Deform")
COPY_WRAP_OFFSET_RANGE = (-1e6, 1e6)  # normal offset in scene units
FULL_TURN = 360.0
_TRS = ("translateX", "translateY", "translateZ", "rotateX", "rotateY", "rotateZ", "scaleX", "scaleY", "scaleZ")


_FLAT_RATIO = 1e-6  # eigenvalue gap below which an axis is undefined (a single vertex, a straight edge)


def selection_frame(picked=None):
    """(center, [x, y, z] unit axes) of the selected components in world space. y is the axis the selection is
    thinnest along: a face patch's normal, an edge loop's direction (along a tube); x its longest extent. Faces
    orient y like their area-weighted normal. Center (scene units) is the middle of the extents in that frame."""
    import numpy  # bundled with Maya 2026; only this needs it
    picked = _picked() if picked is None else picked
    if not picked:
        raise ValueError("Select vertices, edges or faces.")
    points, normal = [], om.MVector()
    for path, items in picked.items():
        mesh = om.MFnMesh(_dag(path))
        world = mesh.getPoints(om.MSpace.kWorld)
        points += [list(world[i])[:3] for i in _indices(cmds.polyListComponentConversion(items, toVertex=True))]
        faces = [item for item in items if ".f[" in item]
        polygons = om.MItMeshPolygon(_dag(path))
        for face in _indices(faces) if faces else []:
            polygons.setIndex(face)
            normal += polygons.getNormal(om.MSpace.kWorld) * polygons.getArea(om.MSpace.kWorld)
    data = numpy.array(points)
    values, vectors = numpy.linalg.eigh(numpy.cov((data - data.mean(axis=0)).T) if len(data) > 1 else numpy.zeros((3, 3)))
    scale = max(values[-1], 0.0)
    if scale <= 0:  # one vertex: no direction, world axes
        axes = [om.MVector(1, 0, 0), om.MVector(0, 1, 0), om.MVector(0, 0, 1)]
    else:
        x = om.MVector(*vectors[:, 2])
        if values[1] <= scale * _FLAT_RATIO:  # straight line: pick the normal least aligned with it
            y = min((om.MVector(0, 1, 0), om.MVector(1, 0, 0), om.MVector(0, 0, 1)), key=lambda a: abs(a * x))
            y = (y - x * (y * x)).normal()
        else:
            y = om.MVector(*vectors[:, 0])
        x = _positive(x)  # eigenvector signs are arbitrary: point axes the world's way, no needless 180° turns
        y = (-y if y * normal < 0 else y) if normal.length() > 0 else _positive(y)
        axes = [x, y, (x ^ y).normal()]
    local = [[om.MVector(*point) * axis for axis in axes] for point in points]
    middle = [(min(p[i] for p in local) + max(p[i] for p in local)) / 2 for i in range(3)]
    center = axes[0] * middle[0] + axes[1] * middle[1] + axes[2] * middle[2]
    return om.MVector(*(scene_units(value) for value in center)), axes  # the API works in centimeters


def _positive(axis):
    """The axis with its largest world component positive."""
    return -axis if max(axis, key=abs) < 0 else axis


MANIP_TOOLS = (("moveSuperContext", "Move", "manipMoveContext"), ("scaleSuperContext", "Scale", "manipScaleContext"),
               ("RotateSuperContext", "Rotate", "manipRotateContext"))  # Maya tool, its manip context, command


def _each_tool(action):
    """Run action(context name, context command) with each transform tool current: manipPivot and D-click edit
    only the current tool's pivot, so setting one tool left another's pivot drawn on top (owner, 2026-12-07)."""
    current = cmds.currentCtx()
    try:
        for tool, name, command in MANIP_TOOLS:
            cmds.setToolTo(tool)
            action(name, getattr(cmds, command))
    finally:
        cmds.setToolTo(current)


def pivot_to_selection():
    """Put the component pivot of Move, Scale and Rotate at the selection center, oriented by selection_frame
    (Maya switches each tool to custom orientation). Hold D and click a face, edge or vertex afterwards to take its
    orientation only: the position stays (snapPivotPos off until reset_pivot). Returns (center, Euler degrees)."""
    center, (x, y, z) = selection_frame()
    euler = om.MTransformationMatrix(om.MMatrix([*x, 0, *y, 0, *z, 0, 0, 0, 0, 1])).rotation()
    radians = [euler.x, euler.y, euler.z]
    unit = om.MAngle.uiUnit()
    orientation = [om.MAngle(value).asUnits(unit) for value in radians]

    def apply(name, context):
        # useManipPivot: Scale and Rotate otherwise keep their own pivot (Scale sat at the origin). pivotOriHandle
        # off: the custom pivot's rotate handle drew over the manipulator. snapPivotPos off: D-click orients only.
        extra = {} if name == "Move" else {"useManipPivot": True}
        context(name, edit=True, pivotOriHandle=False, snapPivotPos=False, snapPivotOri=True, **extra)
        cmds.manipPivot(position=list(center), orientation=orientation)

    _each_tool(apply)
    return center, [math.degrees(value) for value in radians]


def reset_pivot():
    """Back to Maya's default pivot on every transform tool, and D-click snapping position again."""
    def apply(name, context):
        context(name, edit=True, snapPivotPos=True)
        cmds.manipPivot(reset=True)

    _each_tool(apply)


def _vertex_points(picked):
    """[(vertex name, world MPoint in cm)] of {mesh path: component strings}, converted to vertices."""
    result = []
    for path, items in picked.items():
        world = om.MFnMesh(_dag(path)).getPoints(om.MSpace.kWorld)
        result += [(f"{path}.vtx[{i}]", world[i]) for i in _indices(cmds.polyListComponentConversion(items, toVertex=True))]
    return result


def fit_plane(picked=None):
    """(point, unit normal), world cm: least-squares plane through the selected components' vertices."""
    points = [point for _, point in _vertex_points(_picked() if picked is None else picked)]
    return _fit_world_plane(points)


def _fit_world_plane(points):
    import numpy  # bundled with Maya 2026
    if len(points) < 3:
        raise ValueError("Select 3 or more vertices, or faces, to define the plane.")
    data = numpy.array([list(point)[:3] for point in points])
    values, vectors = numpy.linalg.eigh(numpy.cov((data - data.mean(axis=0)).T))
    if values[1] <= values[2] * _FLAT_RATIO:
        raise ValueError("The plane vertices lie on one line. Select ones that span a surface.")
    return om.MPoint(*data.mean(axis=0)), om.MVector(*vectors[:, 0]).normal()


def _strip_selection():
    picked = _picked()
    if len(picked) != 1:
        raise ValueError("Select a row of vertices or edges on one polygon mesh.")
    path, items = next(iter(picked.items()))
    if any(".vtx[" not in item and ".e[" not in item for item in items):
        raise ValueError("Select vertices or edges along the strip.")
    ids = _indices(cmds.polyListComponentConversion(items, toVertex=True))
    if len(ids) < 2:
        raise ValueError("Select a row of vertices or edges along the strip.")
    return _dag(path), ids, items


def strip_target():
    """Capture the fixed row on this mesh for Narrow Strip."""
    dag, ids, _ = _strip_selection()
    mesh = om.MFnMesh(dag)
    return om.MObjectHandle(dag.node()), mesh.numVertices, mesh.numEdges, frozenset(ids)


def _manual_strip(target):
    dag, moving, items = _strip_selection()
    mesh = om.MFnMesh(dag)
    handle, vertex_count, edge_count, fixed = target
    if (not handle.isValid() or handle.object() != dag.node()
            or (vertex_count, edge_count) != (mesh.numVertices, mesh.numEdges)):
        raise ValueError("Set Target again on the same mesh after changing topology.")
    if fixed.intersection(moving) or len(fixed) != len(moving):
        raise ValueError("Select the other row, with one vertex per target vertex.")

    iterator = om.MItMeshVertex(dag)
    pairs = {}
    for index in moving:
        iterator.setIndex(index)
        neighbors = iterator.getConnectedVertices()
        connected = fixed.intersection(neighbors)
        if len(connected) != 1:
            raise ValueError("Each moving vertex must share an edge with exactly one target vertex.")
        pairs[index], = connected
    if len(set(pairs.values())) != len(fixed):
        raise ValueError("Each target vertex must match exactly one moving vertex.")

    if all(".e[" in item for item in items):
        edges = [mesh.getEdgeVertices(edge) for edge in _indices(items)]
        for a, b in edges:
            iterator.setIndex(pairs[a])
            if pairs[b] not in iterator.getConnectedVertices():
                raise ValueError("Each selected edge must match an edge on the target row.")
    else:
        edges = _manual_vertex_rail(mesh, iterator, pairs)
    if {vertex for edge in edges for vertex in edge} != pairs.keys():
        raise ValueError("Select the moving contour in Edge mode to define its edges.")
    return _StripRows(dag, pairs, tuple(edges))


def _manual_vertex_rail(mesh, iterator, pairs):
    """Trace the rail along the strip's quad faces, ignoring chords across the cap."""
    edges = set()
    seen = set()
    for index in pairs:
        iterator.setIndex(index)
        for face in iterator.getConnectedFaces():
            if face in seen:
                continue
            seen.add(face)
            quad = tuple(mesh.getPolygonVertices(face))
            if len(quad) != 4:
                continue
            moving = sorted(set(quad) & pairs.keys())
            if len(moving) != 2:
                continue
            a, b = moving
            if (quad.index(a) - quad.index(b)) % 2 and _quad_opposite(quad, a, b) == (pairs[a], pairs[b]):
                edges.add((a, b))
    return sorted(edges)


class _StripRows(NamedTuple):
    dag: om.MDagPath
    pairs: dict
    edges: tuple

    def swapped(self):
        return _StripRows(self.dag, {b: a for a, b in self.pairs.items()},
                          tuple((self.pairs[a], self.pairs[b]) for a, b in self.edges))


def _quad_opposite(quad, a, b):
    """Other two vertices in the order paired with a, b along the quad sides."""
    index = quad.index(a)
    step = 1 if quad[(index + 1) % 4] == b else -1
    return quad[(index - step) % 4], quad[(index + 2 * step) % 4]


def _strip_from_contour(dag, items):
    vertices = _indices(cmds.polyListComponentConversion(items, toVertex=True))
    if all(".e[" in item for item in items):
        edge_ids = _indices(items)
    else:
        components = [f"{dag.fullPathName()}.vtx[{index}]" for index in vertices]
        edge_ids = _indices(cmds.polyListComponentConversion(components, toEdge=True, internal=True))
    mesh = om.MFnMesh(dag)
    edges = {index: mesh.getEdgeVertices(index) for index in edge_ids}
    incident = {index: [] for index in vertices}
    for edge, endpoints in edges.items():
        for vertex in endpoints:
            incident[vertex].append(edge)
    ends = [index for index, adjacent in incident.items() if len(adjacent) == 1]
    if not edges or len(ends) not in (0, 2) or any(not 1 <= len(adjacent) <= 2 for adjacent in incident.values()):
        raise ValueError("Select one continuous row of vertices or edges.")

    order = []
    visited = set()
    a = ends[0] if ends else vertices[0]
    while remaining := [edge for edge in incident[a] if edge not in visited]:
        edge = remaining[0]
        visited.add(edge)
        b = next(vertex for vertex in edges[edge] if vertex != a)
        order.append((edge, a, b))
        a = b
    if len(visited) != len(edges):
        raise ValueError("Select one continuous row of vertices or edges.")

    candidates = None
    iterator = om.MItMeshEdge(dag)
    for edge, a, b in order:
        iterator.setIndex(edge)
        options = []
        for face in iterator.getConnectedFaces():
            quad = tuple(mesh.getPolygonVertices(face))
            if len(quad) == 4:
                c, d = _quad_opposite(quad, a, b)
                if c not in incident and d not in incident:
                    options.append((c, d))
        if candidates is None:
            candidates = [{a: c, b: d} for c, d in options]
        else:
            continued = []
            for pairs in candidates:
                matches = [(c, d) for c, d in options if pairs.get(a) == c and pairs.get(b, d) == d]
                if len(matches) == 1:
                    pairs[b] = matches[0][1]
                    continued.append(pairs)
            candidates = continued
        if not candidates:
            break
    rail = tuple((a, b) for _, a, b in order)
    return tuple(_StripRows(dag, pairs, rail) for pairs in candidates if len(set(pairs.values())) == len(vertices))


def _strip_from_faces(dag, face_ids):
    """Walk across opposite edges of a one-face-wide quad strip."""
    mesh = om.MFnMesh(dag)
    quads = {index: tuple(mesh.getPolygonVertices(index)) for index in face_ids}
    if not quads or any(len(quad) != 4 for quad in quads.values()):
        return ()
    edges = {}
    for index, (a, b, c, d) in quads.items():
        for pair in ((a, b), (b, c), (c, d), (d, a)):
            edges.setdefault(frozenset(pair), []).append(index)
    if any(len(owners) > 2 for owners in edges.values()):
        return ()
    shared = {index: [] for index in quads}
    for edge, owners in edges.items():
        if len(owners) == 2:
            for index in owners:
                shared[index].append(edge)
    tips = [index for index in shared if len(shared[index]) == 1]
    if len(quads) == 1:
        index, quad = next(iter(quads.items()))
        start = tuple((index, quad[offset], quad[offset + 1]) for offset in (0, 1))
    elif len(tips) == 2 and all(1 <= len(links) <= 2 for links in shared.values()):
        index = tips[0]
        a, b = sorted(shared[index][0])
        start = ((index, *_quad_opposite(quads[index], a, b)),)
    elif all(len(links) == 2 for links in shared.values()):
        index = next(iter(quads))
        start = ((index, *sorted(shared[index][0])),)
    else:
        return ()

    result = []
    for first, a, b in start:
        index, pairs, rail, seen = first, {a: b}, [], set()
        while index not in seen:
            seen.add(index)
            c, d = _quad_opposite(quads[index], a, b)
            if pairs.get(c, d) != d:
                break
            pairs[c] = d
            rail.append((a, c))
            neighbors = edges[frozenset((c, d))]
            a, b = c, d
            if len(neighbors) == 1:
                break
            index = next(other for other in neighbors if other != index)
        if len(seen) == len(rail) == len(quads) and not pairs.keys() & set(pairs.values()) and len(set(pairs.values())) == len(pairs):
            result.append(_StripRows(dag, pairs, tuple(rail)))
    return tuple(result)


def strip_rows(target=None):
    """Candidate moving/fixed rows from the current Maya selection."""
    if target is not None:
        return (_manual_strip(target),)
    picked = _picked()
    if picked:
        if len(picked) != 1:
            raise ValueError("Select one strip on one mesh.")
        path, items = next(iter(picked.items()))
        dag = _dag(path)
        if all(".f[" in item for item in items):
            rows = _strip_from_faces(dag, _indices(items))
        elif all(".e[" in item or ".vtx[" in item for item in items):
            rows = _strip_from_contour(dag, items)
        else:
            raise ValueError("Select a vertex or edge row, or the faces between two rows.")
    else:
        paths = _selection()
        if len(paths) != 1:
            raise ValueError("Select a vertex or edge row, or the faces between two rows.")
        dag = _dag(paths[0])
        rows = _strip_from_faces(dag, range(om.MFnMesh(dag).numPolygons))
        if len(rows) != 1:
            raise ValueError("Select the faces of one strip, or select the row you want to move.")
    if not rows:
        raise ValueError("No continuous quad strip found. Select the faces of one strip or use Set Target.")
    return rows


class StripPlan(NamedTuple):
    rows: _StripRows
    original: dict
    offsets: dict

    def positions(self, percent):
        return {index: self.original[index] + delta * (percent / 100) for index, delta in self.offsets.items()}


def plan_strip(rows):
    dag, pairs, _ = rows
    path = dag.fullPathName()
    ensure_local([path], "Narrow Strip")
    if dag.isInstanced():
        raise ValueError("Make the mesh unique before narrowing the strip.")
    ids = set(pairs) | set(pairs.values())
    mesh = om.MFnMesh(dag)
    original = {index: mesh.getPoint(index, om.MSpace.kWorld) for index in ids}
    try:
        _, normal = _fit_world_plane([original[index] for index in pairs])
    except ValueError:
        _, normal = _fit_world_plane(list(original.values()))  # two straight rows define the plane together
    offsets = {}
    for index, other in pairs.items():
        displacement = original[other] - original[index]
        offsets[index] = displacement - normal * (displacement * normal)
    if all(delta.length() <= _DEGENERATE_LENGTH_CM for delta in offsets.values()):
        raise ValueError("The rows already coincide in the profile plane.")
    return StripPlan(rows, original, offsets)


def apply_strip(plan, percent):
    if not STRIP_REDUCTION_RANGE[0] <= percent <= STRIP_REDUCTION_RANGE[1]:
        raise ValueError("Enter a reduction between 1% and 99%.")
    dag, pairs, _ = plan.rows
    if not dag.isValid():
        raise ValueError("The mesh changed. Start a new preview.")
    mesh = om.MFnMesh(dag)
    if any(index >= mesh.numVertices or mesh.getPoint(index, om.MSpace.kWorld) != point
           for index, point in plan.original.items()):
        raise ValueError("The mesh changed. Start a new preview.")
    iterator = om.MItMeshVertex(dag)
    for index, other in pairs.items():
        iterator.setIndex(index)
        if other not in iterator.getConnectedVertices():
            raise ValueError("The mesh changed. Start a new preview.")
    path = dag.fullPathName()
    edits = {index: point for index, point in plan.positions(percent).items()
             if plan.offsets[index].length() > _DEGENERATE_LENGTH_CM}
    with undo("Narrow strip"):
        _move_world_vertices(path, edits)
    return len(edits)


def narrow_strip(target, percent):
    """Apply a manually paired strip in one Undo step."""
    return apply_strip(plan_strip(_manual_strip(target)), percent)


class SurfaceSnapTarget(NamedTuple):
    dag: om.MDagPath
    faces: dict


class SurfaceSnapPlan(NamedTuple):
    path: str
    axis: str
    original: dict
    positions: dict


def surface_snap_target():
    """Capture a polygon mesh or a fixed subset of its faces."""
    paths = _selection()
    if len(paths) != 1:
        raise ValueError("Select one target mesh or faces on that mesh.")
    path, = paths
    items = _picked().get(path, [])
    if any(".f[" not in item for item in items):
        raise ValueError("Select the target mesh or its faces.")
    dag = _dag(path)
    mesh = om.MFnMesh(dag)
    return SurfaceSnapTarget(dag, {face: tuple(mesh.getPolygonVertices(face)) for face in _indices(items)})


def _section_destination(source, axis, triangles, distances):
    """Closest point on the target triangles in the plane through source normal to axis."""
    import numpy as np

    eps = SURFACE_SNAP_EPS_CM
    candidates = []
    for triangle, ends in zip(triangles, distances, strict=True):
        if np.all(np.abs(ends) <= eps):
            edges = np.roll(triangle, -1, axis=0) - triangle
            normal = np.cross(edges[0], edges[1])
            if np.linalg.norm(normal) > eps ** 2 and np.all(
                    np.cross(edges, source - triangle) @ normal >= 0):
                return source
            segments = zip(triangle, np.roll(triangle, -1, axis=0), strict=True)
        else:
            hits = [triangle[i] for i in range(3) if abs(ends[i]) <= eps]
            for a, b in ((0, 1), (1, 2), (2, 0)):
                if min(ends[a], ends[b]) < -eps and max(ends[a], ends[b]) > eps:
                    hits.append(triangle[a] + (triangle[b] - triangle[a]) * (ends[a] / (ends[a] - ends[b])))
            if not hits:
                continue
            segments = ((hits[0], hits[-1]),)
        for a, b in segments:
            delta = b - a
            length_sq = delta @ delta
            t = float(np.clip((source - a) @ delta / length_sq, 0, 1)) if length_sq > eps ** 2 else 0
            point = a + t * delta
            point -= ((point - source) @ axis) * axis
            candidates.append((float(np.linalg.norm(point - source)), point, (a, b)))
    if not candidates:
        return None
    best_distance, best, ends = min(candidates, key=lambda candidate: candidate[0])
    if best_distance <= eps:
        return best
    tied = [segment for distance, point, segment in candidates
            if abs(distance - best_distance) <= eps and np.linalg.norm(point - best) > eps]
    if not tied:
        return best
    # Adjacent bevel segments can tie at their bisector. Their common endpoint
    # gives a stable feature snap instead of choosing a side on rounding noise.
    for endpoint in ends:
        if all(any(np.linalg.norm(endpoint - other) <= eps for other in segment) for segment in tied):
            return endpoint - ((endpoint - source) @ axis) * axis
    raise ValueError("Two separate surfaces are equally close. Set Target using fewer faces around the seam.")


def _snap_source(target):
    picked = _picked()
    if len(picked) != 1:
        raise ValueError("Select the vertices to snap on one mesh.")
    path, items = next(iter(picked.items()))
    if any(".vtx[" not in item for item in items):
        raise ValueError("Select only the vertices to snap.")
    ensure_local([path], "Snap")
    moving_dag = _dag(path)
    if moving_dag.isInstanced():
        raise ValueError("Make the moving mesh unique before snapping.")
    if not target.dag.isValid():
        raise ValueError("The target changed. Set Target again.")
    return path, moving_dag, _indices(items)


def plan_surface_snap(target, axis="Auto"):
    import numpy as np

    path, moving_dag, ids = _snap_source(target)
    mesh = om.MFnMesh(target.dag)
    if any(face >= mesh.numPolygons or tuple(mesh.getPolygonVertices(face)) != vertices
           for face, vertices in target.faces.items()):
        raise ValueError("The target faces changed. Set Target again.")
    if moving_dag.node() == target.dag.node() and (not target.faces or
            set(ids).intersection(itertools.chain.from_iterable(target.faces.values()))):
        raise ValueError("Choose a different target mesh, or fixed faces that do not share the moving vertices.")

    transform = target.dag.inclusiveMatrix()
    axes = [om.MVector(*basis) * transform for basis in np.eye(3)]
    if axis == "Auto":
        bounds = om.MFnDagNode(target.dag).boundingBox
        axis = _TRANSFORM_AXES[max(range(3), key=lambda i: (bounds.width, bounds.height, bounds.depth)[i] * axes[i].length())]
    index = _axis_index(axis)
    if axes[index].length() <= SURFACE_SNAP_EPS_CM:
        raise ValueError("The target axis has zero scale. Choose a different axis.")
    normal = np.array(tuple(axes[index].normal()))
    counts, indices = mesh.getTriangles()
    triangles = np.array(indices, dtype=int).reshape(-1, 3)
    if target.faces:
        triangles = triangles[np.isin(np.repeat(np.arange(len(counts)), list(counts)), list(target.faces))]
    if not len(triangles):
        raise ValueError("Select target faces with a surface.")
    world = np.array([tuple(point)[:3] for point in mesh.getPoints(om.MSpace.kWorld)])
    triangles = world[triangles]
    distances = triangles @ normal
    low, high = distances.min(axis=1), distances.max(axis=1)

    moving_mesh = om.MFnMesh(moving_dag)
    original = {i: moving_mesh.getPoint(i, om.MSpace.kWorld) for i in ids}
    positions = {}
    for index, point in original.items():
        source = np.array(tuple(point)[:3])
        level = source @ normal
        crossing = (low <= level + SURFACE_SNAP_EPS_CM) & (high >= level - SURFACE_SNAP_EPS_CM)
        destination = _section_destination(source, normal, triangles[crossing], distances[crossing] - level)
        if destination is not None:
            positions[index] = om.MPoint(*destination)
    if len(positions) != len(original):
        missed = len(original) - len(positions)
        subject = "1 vertex misses" if missed == 1 else f"{missed} vertices miss"
        raise ValueError(f"{subject} the target in the {axis.upper()} section. "
                         "Choose faces that reach the section or change the axis.")
    return SurfaceSnapPlan(path, axis.upper(), original, positions)


def apply_surface_snap(target, axis, preview):
    """Revalidate the preview and move only the picked vertices in one Undo."""
    plan = plan_surface_snap(target, axis)
    if plan != preview:
        raise ValueError("The mesh or selection changed. Preview again.")
    edits = {index: point for index, point in plan.positions.items()
             if (point - plan.original[index]).length() > SURFACE_SNAP_EPS_CM}
    if edits:
        with undo("Surface snap"), kept_selection(preserve_mode=True):
            _move_world_vertices(plan.path, edits)
    return len(edits)


class EdgeSnapTarget(NamedTuple):
    dag: om.MDagPath
    edges: dict
    virtual: bool = False


class EdgeSnapPlan(NamedTuple):
    path: str
    axis: str
    original: dict
    positions: dict
    hits: dict
    weld: bool


class PlaneSnapTarget(NamedTuple):
    dag: om.MDagPath
    vertices: tuple


class PlaneSnapPlan(NamedTuple):
    path: str
    axis: str
    original: dict
    positions: dict


def edge_snap_target():
    picked = _picked()
    if len(picked) != 1 or any(".e[" not in item for item in next(iter(picked.values()))):
        raise ValueError("Select target edges on one mesh.")
    path, items = next(iter(picked.items()))
    dag = _dag(path)
    mesh = om.MFnMesh(dag)
    return EdgeSnapTarget(dag, {i: mesh.getEdgeVertices(i) for i in _indices(items)})


def _connecting_edge(dag, a, b):
    """Return {edge: (u, v)} if vertices a and b share a mesh edge, else None."""
    mesh = om.MFnMesh(dag)
    it = om.MItMeshVertex(dag)
    it.setIndex(a)
    for edge in it.getConnectedEdges():
        pair = mesh.getEdgeVertices(edge)
        if b in pair:
            return {edge: pair}
    return None


def _plane_from_target(target):
    mesh = om.MFnMesh(target.dag)
    if any(i >= mesh.numVertices for i in target.vertices):
        raise ValueError("The target vertices changed. Set Target again.")
    return _fit_world_plane([mesh.getPoint(i, om.MSpace.kWorld) for i in target.vertices])


def snap_target():
    """Auto-detect a Surface, Edge/Line, or Plane snap target from the current Maya selection."""
    picked = _picked()
    if not picked:
        return surface_snap_target()
    if len(picked) != 1:
        raise ValueError("Select a target mesh, faces, edges, or vertices on one mesh.")
    path, items = next(iter(picked.items()))
    if all(".f[" in item for item in items):
        return surface_snap_target()
    if all(".e[" in item for item in items):
        return edge_snap_target()
    if all(".vtx[" in item for item in items):
        ids = _indices(items)
        if len(ids) < 2:
            raise ValueError("Select at least 2 vertices (line/edge) or 3 vertices (plane) for the target.")
        dag = _dag(path)
        if len(ids) == 2:
            connected = _connecting_edge(dag, ids[0], ids[1])
            if connected is not None:
                return EdgeSnapTarget(dag, connected, virtual=False)
            return EdgeSnapTarget(dag, {-1: (ids[0], ids[1])}, virtual=True)
        target = PlaneSnapTarget(dag, tuple(ids))
        _plane_from_target(target)  # validate non-collinear immediately
        return target
    raise ValueError("Select a target mesh, faces, edges, or vertices on one mesh.")


EDGE_SNAP_EPS_CM = 1e-5


def _edge_hit(point, axis, segments, require_3d=False):
    # Pass 1: exact 3D intersection along the move axis (required for Weld).
    eps = EDGE_SNAP_EPS_CM
    candidates = []
    for edge, (a, b) in segments.items():
        delta, offset = b - a, point - a
        delta[axis] = offset[axis] = 0
        if delta.length() <= eps:
            if offset.length() <= eps:
                raise ValueError("A target edge runs along the move axis. Choose another axis or fewer edges.")
            continue
        t = max(0., min(1., (offset * delta) / (delta * delta)))
        if (offset - delta * t).length() > eps:
            continue
        hit = om.MPoint(point)
        hit[axis] = a[axis] + (b[axis] - a[axis]) * t
        candidates.append((point.distanceTo(hit), edge, t, hit))
    if candidates:
        distance, edge, t, hit = min(candidates)
        if any(abs(d - distance) <= eps and p.distanceTo(hit) > eps for d, _, _, p in candidates):
            raise ValueError("Two edges are equally close. Set Target with fewer edges.")
        return hit, (edge, t)
    if require_3d:
        raise ValueError("A vertex misses the target edges in 3D. Turn off Weld to align by profile, or check the move axis.")
    # Pass 2: orthographic profile projection only when all target edges share a depth plane.
    other = [i for i in range(3) if i != axis]
    profile_hits = []
    for profile, depth in ((other[0], other[1]), (other[1], other[0])):
        if not all(abs(b[depth] - a[depth]) <= eps for a, b in segments.values()):
            continue
        for edge, (a, b) in segments.items():
            if abs(b[profile] - a[profile]) <= eps:
                continue
            low, high = min(a[profile], b[profile]), max(a[profile], b[profile])
            if low - eps <= point[profile] <= high + eps:
                t = max(0., min(1., (point[profile] - a[profile]) / (b[profile] - a[profile])))
                hit = om.MPoint(point)
                hit[axis] = a[axis] + (b[axis] - a[axis]) * t
                profile_hits.append((point.distanceTo(hit), abs(point[depth] - a[depth]), edge, t, hit))
    if not profile_hits:
        raise ValueError("A vertex misses the target edges. Check the move axis.")
    distance, gap, edge, t, hit = min(profile_hits, key=lambda item: (item[0], item[1]))
    if any(abs(d - distance) <= eps and abs(g - gap) <= eps and p.distanceTo(hit) > eps
           for d, g, _, _, p in profile_hits):
        raise ValueError("Two edges are equally close. Set Target with fewer edges.")
    return hit, (edge, t)


def _plan_edge_axis(path, source, ids, segments, axis, weld):
    index = _axis_index(axis)
    original, positions, hits = {}, {}, {}
    for i in ids:
        original[i] = source.getPoint(i, om.MSpace.kWorld)
        hit, hits[i] = _edge_hit(original[i], index, segments, require_3d=weld)
        if weld and any(hit.distanceTo(other) <= EDGE_SNAP_EPS_CM for other in positions.values()):
            raise ValueError("Multiple vertices would weld to one point. Select one per destination.")
        positions[i] = hit
    return EdgeSnapPlan(path, axis.upper(), original, positions, hits, weld)


def plan_edge_snap(target, axis="Auto", weld=False):
    path, dag, ids = _snap_source(target)
    mesh = om.MFnMesh(target.dag)
    same = dag.node() == target.dag.node()
    if weld and target.virtual:
        raise ValueError("Weld requires real target edges on the same mesh.")
    if weld and not same:
        raise ValueError("Weld requires one mesh. Combine the meshes or turn off Weld.")
    if same and set(ids).intersection(*[set(itertools.chain.from_iterable(target.edges.values()))]):
        raise ValueError("Deselect the fixed target vertices.")
    segments = {}
    for edge, pair in target.edges.items():
        if target.virtual:
            if any(i >= mesh.numVertices for i in pair):
                raise ValueError("The target vertices changed. Set Target again.")
        elif edge >= mesh.numEdges or mesh.getEdgeVertices(edge) != pair:
            raise ValueError("The target edges changed. Set Target again.")
        segments[edge] = tuple(mesh.getPoint(i, om.MSpace.kWorld) for i in pair)
    source = om.MFnMesh(dag)
    if axis == "Auto":
        best = None
        last_error = None
        for candidate in ("X", "Y", "Z"):
            try:
                plan = _plan_edge_axis(path, source, ids, segments, candidate, weld)
            except ValueError as exc:
                last_error = exc
                continue
            travel = sum(plan.original[i].distanceTo(plan.positions[i]) for i in ids)
            if best is None or travel < best[0] - EDGE_SNAP_EPS_CM:
                best = (travel, plan)
        if best is None:
            raise last_error or ValueError("No world axis hits the target edges.")
        return best[1]
    return _plan_edge_axis(path, source, ids, segments, axis, weld)


def plan_plane_snap(target, axis="Auto"):
    path, dag, ids = _snap_source(target)
    origin, normal = _plane_from_target(target)
    source = om.MFnMesh(dag)
    if axis == "Auto":
        axis = _TRANSFORM_AXES[max(range(3), key=lambda i: abs(normal[i]))].upper()
    original, positions = {}, {}
    if axis == "Normal":
        for i in ids:
            p = source.getPoint(i, om.MSpace.kWorld)
            original[i] = p
            positions[i] = p - normal * ((p - origin) * normal)
        label = "Normal"
    else:
        index = _axis_index(axis)
        direction = om.MVector(0, 0, 0)
        direction[index] = 1.0
        denom = direction * normal
        if abs(denom) <= EDGE_SNAP_EPS_CM:
            raise ValueError(f"The target plane is parallel to world {axis.upper()}. Choose Auto, Normal or another axis.")
        for i in ids:
            p = source.getPoint(i, om.MSpace.kWorld)
            original[i] = p
            t = -((p - origin) * normal) / denom
            positions[i] = p + direction * t
        label = axis.upper()
    return PlaneSnapPlan(path, label, original, positions)


def apply_plane_snap(target, axis, preview):
    plan = plan_plane_snap(target, axis)
    if plan != preview:
        raise ValueError("The mesh or selection changed. Preview again.")
    edits = {i: p for i, p in plan.positions.items() if p.distanceTo(plan.original[i]) > SURFACE_SNAP_EPS_CM}
    if edits:
        with undo("Plane snap"), kept_selection(preserve_mode=True):
            _move_world_vertices(plan.path, edits)
    return len(edits)


def _weld_edge_hits(target, plan):
    path = plan.path
    mesh = om.MFnMesh(target.dag)
    faces = mesh.numPolygons
    groups, partners = {}, {}
    for i, (edge, t) in plan.hits.items():
        for end in target.edges[edge]:
            if plan.positions[i].distanceTo(mesh.getPoint(end, om.MSpace.kWorld)) <= EDGE_SNAP_EPS_CM:
                partners[i] = end
                break
        else:
            groups.setdefault(edge, []).append((t, i))
    for edge, hits in groups.items():
        # Earlier splits can renumber edges. Resolve by the original endpoint IDs.
        a, b = target.edges[edge]
        vertex = om.MItMeshVertex(target.dag)
        vertex.setIndex(a)
        mesh = om.MFnMesh(target.dag)
        current = next(e for e in vertex.getConnectedEdges() if b in mesh.getEdgeVertices(e))
        start = mesh.getPoint(a, om.MSpace.kWorld)
        before = mesh.numVertices
        cmds.polySubdivideEdge(f"{path}.e[{current}]", divisions=len(hits), constructionHistory=False)
        mesh = om.MFnMesh(target.dag)
        added = sorted(range(before, mesh.numVertices),
                       key=lambda v: start.distanceTo(mesh.getPoint(v, om.MSpace.kWorld)))
        for (_, i), v in zip(sorted(hits), added, strict=True):
            partners[i] = v
        _move_world_vertices(path, {partners[i]: plan.positions[i] for _, i in hits})
    before = om.MFnMesh(target.dag).numVertices
    vertices = [*partners, *partners.values()]
    cmds.polyMergeVertex(_components(path, "vtx", vertices), distance=scene_units(EDGE_SNAP_EPS_CM),
                         alwaysMergeTwoVertices=False, constructionHistory=False)
    mesh = om.MFnMesh(target.dag)
    if mesh.numVertices != before - len(partners) or mesh.numPolygons != faces:
        raise ValueError("Weld would remove faces or merge unexpected vertices. Check the target.")
    points = mesh.getPoints(om.MSpace.kWorld)
    selected = [i for i, p in enumerate(points) if any(
        p.distanceTo(hit) <= EDGE_SNAP_EPS_CM for hit in plan.positions.values())]
    cmds.select(_components(path, "vtx", selected), replace=True)


def apply_edge_snap(target, axis, preview, weld=False):
    plan = plan_edge_snap(target, axis, weld)
    if plan != preview:
        raise ValueError("The mesh or selection changed. Preview again.")
    edits = {i: p for i, p in plan.positions.items() if p.distanceTo(plan.original[i]) > SURFACE_SNAP_EPS_CM}
    if weld or edits:
        with undo("Edge snap"):
            if weld:
                _move_world_vertices(plan.path, edits)
                _weld_edge_hits(target, plan)
            else:
                with kept_selection(preserve_mode=True):
                    _move_world_vertices(plan.path, edits)
    return len(plan.positions) if weld else len(edits)


def _move_world_vertices(path, edits):
    for index, point in edits.items():
        position = (scene_units(coord) for coord in (point.x, point.y, point.z))
        cmds.move(*position, f"{path}.vtx[{index}]", absolute=True, worldSpace=True)


def flatten(plane=None):
    """Move the selected vertices (edges and faces converted) straight onto plane, (point, normal) from fit_plane.
    Without a plane: fit one through the vertices that share an edge with the selection, the selection excluded.
    Returns the number of vertices moved; one Undo."""
    picked = _picked()
    if not picked:
        raise ValueError("Select the vertices to flatten.")
    moving = _vertex_points(picked)
    if plane is None:
        around = {}
        for path, items in picked.items():
            vertices = cmds.polyListComponentConversion(items, toVertex=True)
            ring = cmds.polyListComponentConversion(cmds.polyListComponentConversion(vertices, toEdge=True), toVertex=True)
            rest = set(_indices(ring)) - set(_indices(vertices))
            if rest:
                around[path] = [f"{path}.vtx[{i}]" for i in sorted(rest)]
        plane = fit_plane(around)
    point, normal = plane
    with undo("Flatten"):
        for name, position in moving:
            target = position - normal * ((position - point) * normal)
            cmds.move(*(scene_units(value) for value in (target.x, target.y, target.z)), name, absolute=True, worldSpace=True)
    return len(moving)


def _translation(vector):
    matrix = om.MMatrix()
    for column in range(3):
        matrix.setElement(3, column, vector[column])
    return matrix


def _local_bounds(transforms, group_inv, local_matrices=None):
    """Exact bounding box of transforms in the copy group's local space (rotation-invariant when the group moves)."""
    low, high = [math.inf] * 3, [-math.inf] * 3
    scale = 1.0 if local_matrices is not None else 1.0 / centimeters(1.0)
    for index, path in enumerate(transforms):
        shapes = _shape_paths([path])
        if not shapes:
            continue
        box = om.MFnDagNode(_dag(shapes[0])).boundingBox
        bmin, bmax = box.min, box.max
        to_local = (om.MMatrix(local_matrices[index]) if local_matrices is not None
                    else om.MMatrix(cmds.xform(path, query=True, worldSpace=True, matrix=True)) * group_inv)
        for x in (bmin.x * scale, bmax.x * scale):
            for y in (bmin.y * scale, bmax.y * scale):
                for z in (bmin.z * scale, bmax.z * scale):
                    pt = om.MPoint(x, y, z) * to_local
                    for i, v in enumerate((pt.x, pt.y, pt.z)):
                        if v < low[i]:
                            low[i] = v
                        if v > high[i]:
                            high[i] = v
    return low, high


def _copy_pivot_local(transforms, source, justify, group_inv, target=None, local_matrices=None):
    """Pivot in group-local space, or None for each source's own rotate pivot."""
    if source == "Object":
        return None
    if source == "Origin":
        return om.MVector(om.MPoint() * group_inv)
    if source == "Last":
        if not target:
            raise ValueError("Pivot Last: select the objects to copy, then the pivot object last.")
        return _object_pivot_local(target, group_inv, local_matrices is not None)
    if source != "Bounds":
        raise ValueError("Choose Bounds, Object, Origin or Last.")
    low, high = _local_bounds(transforms, group_inv, local_matrices)
    return om.MVector(_justified(low, high, justify, [(low[i] + high[i]) / 2 for i in range(3)]))


def _object_pivot_local(path, group_inv, internal):
    pivot = cmds.xform(path, query=True, worldSpace=True, rotatePivot=True)
    return om.MVector(om.MPoint(*(map(centimeters, pivot) if internal else pivot)) * group_inv)


def _frame(world):
    """Orientation of a matrix, without scale or position: the axes Object space moves and turns along."""
    return om.MTransformationMatrix(om.MMatrix(world)).rotation(asQuaternion=True).asMatrix()


def spread(rotate, count):
    """Per-copy rotation that spreads rotate (the total) over the row: a whole number of turns gives a closed ring
    of count + 1 objects (source included, last copy not on top of the source), any other angle an arc whose last
    copy ends at the total."""
    return [value / (count + 1) if value and not value % FULL_TURN else value / count for value in rotate]


def copy_step(pivot, translate, rotate, scale, frame=None):
    """One Copy and Transform step: scale and rotate about pivot, then translate. frame (_frame):
    rotate and translate along those axes instead of group-local ones. Copy k gets step^k, so rotation, scale and
    offset accumulate like Houdini Copy and Transform."""
    rotation = om.MTransformationMatrix()
    rotation.setScale((scale, scale, scale), om.MSpace.kTransform)
    rotation.setRotation(om.MEulerRotation(*(math.radians(value) for value in rotate)))
    turn, offset = rotation.asMatrix(), om.MVector(translate)
    if frame is not None:
        turn, offset = frame.inverse() * turn * frame, offset * frame
    return _translation(-pivot) * turn * _translation(pivot + offset)


def copy_indices(count, center=False):
    """Step counts of the copies: 1..count, or with center half of them on the negative side (the source stays in
    the middle; an odd count puts the extra copy on the positive side)."""
    before = count // 2 if center else 0
    return [*range(-before, 0), *range(1, count - before + 1)]


def _powers(step, indices):
    """step ** k for each k in indices (negative k: the inverse), built incrementally."""
    found = {0: om.MMatrix()}
    for sign, matrix in ((1, step), (-1, step.inverse())):
        current = om.MMatrix()
        for k in range(1, max([k * sign for k in indices if k * sign > 0], default=0) + 1):
            current = current * matrix
            found[k * sign] = current
    return [found[k] for k in indices]


def _set_trs_locked(node, locked):
    for attr in _TRS:
        cmds.setAttr(f"{node}.{attr}", lock=locked)


COPY_RECIPE = "hstCopyRecipe"  # string attribute on a copy group: JSON of its copy_transform values, sources, matrices


def _uuid(path):
    return cmds.ls(path, uuid=True)[0]


def _by_uuid(uuid):
    found = cmds.ls(uuid, long=True)
    if not found:
        raise ValueError("An object these copies were made from was deleted. Bake or delete the copies.")
    return found[0]


def _heal_copied_recipe(group, recipe):
    """If group was duplicated via native Ctrl+D, its hstCopyRecipe still references the original group's source UUIDs.
    Rebind recipe['sources'] to this group's own corresponding children so both patterns stay 100% independent."""
    if recipe.get("external", False):
        return recipe
    sources = recipe.get("sources", ())
    if not sources:
        return recipe
    resolved = [cmds.ls(uid, long=True) for uid in sources]
    if all(found and found[0].startswith(group + "|") for found in resolved):
        return recipe
    children = cmds.listRelatives(group, children=True, fullPath=True, type="transform") or []
    if not children:
        return recipe
    new_sources = []
    for i, found in enumerate(resolved):
        if found and found[0].startswith(group + "|"):
            new_sources.append(sources[i])
            continue
        idx = i
        if found:
            old_parent = found[0].rsplit("|", 1)[0]
            old_kids = cmds.listRelatives(old_parent, children=True, fullPath=True, type="transform") or []
            if found[0] in old_kids:
                idx = old_kids.index(found[0])
        chosen = children[min(idx, len(children) - 1)]
        new_sources.append(_uuid(chosen))
    recipe = dict(recipe, sources=new_sources)
    cmds.setAttr(f"{group}.{COPY_RECIPE}", json.dumps(recipe), type="string")
    return recipe


def duplicate_copy_group(group, mirror_axis=None):
    """Duplicate a live procedural copy group into a fully independent live pattern (with its own source UUIDs).
    Optional mirror_axis ('X', 'Y', or 'Z'): mirrors the new group's position across world 0 on that axis and rewraps."""
    if not cmds.objExists(group) or not cmds.attributeQuery(COPY_RECIPE, node=group, exists=True):
        raise ValueError("Select a copy group or one of its copies.")
    with undo("Duplicate pattern"):
        parent = group.rsplit("|", 1)[0]
        dup = cmds.duplicate(group, returnRootsOnly=True)[0]
        new_group = (parent + "|" if parent else "|") + dup.rsplit("|", 1)[-1]
        recipe = _heal_copied_recipe(new_group, copy_recipe(new_group))
        if mirror_axis is not None:
            axis_i = ("X", "Y", "Z").index(mirror_axis.upper())
            pos = list(cmds.xform(new_group, query=True, worldSpace=True, translation=True))
            pos[axis_i] = -pos[axis_i]
            cmds.xform(new_group, worldSpace=True, translation=pos)
            if recipe.get("wrap_mode", "Off") != "Off" and recipe.get("wrap_surface"):
                rewrap_copies(new_group)
        cmds.select(new_group, replace=True)
    return new_group


def group_copies(group):
    """Generated copy transforms inside a copy group (excluding its embedded source transforms while live)."""
    children = cmds.listRelatives(group, children=True, fullPath=True, type="transform") or []
    if not children or not cmds.attributeQuery(COPY_RECIPE, node=group, exists=True):
        return children
    sources = set(copy_recipe(group).get("sources", ()))
    uuids = cmds.ls(*children, uuid=True) or []
    return [child for child, uid in zip(children, uuids) if uid not in sources]


def copy_group(paths):
    """The copy group among paths or their parents (the group or one of its copies/sources selected), or None."""
    for path in paths:
        node = path
        while node:
            if cmds.attributeQuery(COPY_RECIPE, node=node, exists=True):
                return node
            node = (cmds.listRelatives(node, parent=True, fullPath=True) or [None])[0]
    return None


def copy_groups(paths):
    """All unique live copy/wrap groups among paths or their parents, preserving selection order."""
    found = []
    seen = set()
    for path in paths:
        g = copy_group([path])
        if g and g not in seen:
            seen.add(g)
            found.append(g)
    return found


def apply_copy_patch(group, patch):
    """Rebuild an existing copy/wrap group overriding ONLY the keys in patch (preserving every untouched
    parameter on that group). Vector keys may be tuples like ('translate', 2) to update a single axis."""
    recipe = _heal_copied_recipe(group, copy_recipe(group))
    is_single = recipe.get("count") == 0 and recipe.get("grid") is None
    data = dict(
        count=0 if is_single else recipe.get("count"),
        grid=list(recipe["grid"]) if recipe.get("grid") is not None else None,
        translate=list(recipe.get("translate", (0.0, 0.0, 0.0))),
        rotate=list(recipe.get("rotate", (0.0, 0.0, 0.0))),
        scale=recipe.get("scale", 1.0),
        pivot=recipe.get("pivot", "Bounds"),
        instance=recipe.get("instance", False),
        accumulate=recipe.get("accumulate", True),
        justify=list(recipe.get("justify", ("Center", "Center", "Center"))),
        space=recipe.get("space", "World"),
        spread_total=recipe.get("spread_total", False),
        center=recipe.get("center", False),
        jitter=list(recipe.get("jitter", (0.0, 0.0, 0.0))),
        seed=recipe.get("seed", 0),
        wrap_surface=None,  # None preserves existing surface UUID in copy_transform; "" clears it
        wrap_mode=recipe.get("wrap_mode", "Off"),
        wrap_offset=recipe.get("wrap_offset", 0.0),
        radial=recipe.get("radial"),
    )
    if "mode" in patch:
        data["radial"] = dict(data["radial"] or RADIAL_DEFAULTS) if patch["mode"] == "Radial" else None
    for key, val in patch.items():
        if isinstance(key, tuple):
            vec_key, axis_i = key
            if vec_key == "radial":
                if data["radial"] is not None:
                    data["radial"][axis_i] = val
            elif vec_key == "grid":
                if data["grid"] is None:
                    data["grid"] = [max(1, (data["count"] or 0) + 1), 1, 1]
                data["grid"][axis_i] = val
                data["count"] = None
            else:
                data[vec_key][axis_i] = val
        elif key == "mode":
            if val == "Grid" and data["grid"] is None:
                data["grid"] = [max(2, (data["count"] or 1) + 1), 1, 1]
                data["count"] = None
            elif val in ("Linear", "Radial") and data["grid"] is not None:
                g = data["grid"]
                data["count"] = patch.get("count", max(1, g[0] * g[1] * g[2] - 1))
                data["grid"] = None
        else:
            data[key] = val
    return copy_transform((), group=group, **data)


def copy_recipe(group):
    """The copy_transform values a copy group was last built with (keys as its arguments)."""
    return json.loads(cmds.getAttr(f"{group}.{COPY_RECIPE}"))


_COPY_EDIT_SOURCE = None


def set_copy_edit_source(source=None):
    """Show the template while editing. Visibility and selection are UI state outside Maya Undo."""
    global _COPY_EDIT_SOURCE
    if _COPY_EDIT_SOURCE and _COPY_EDIT_SOURCE.isAlive() and _COPY_EDIT_SOURCE.isValid():
        om.MFnDependencyNode(_COPY_EDIT_SOURCE.object()).findPlug("visibility", False).setBool(False)
    _COPY_EDIT_SOURCE = om.MObjectHandle(_dag(source).node()) if source else None
    if _COPY_EDIT_SOURCE:
        om.MFnDependencyNode(_COPY_EDIT_SOURCE.object()).findPlug("visibility", False).setBool(True)


def copy_edit_source():
    if _COPY_EDIT_SOURCE and _COPY_EDIT_SOURCE.isAlive() and _COPY_EDIT_SOURCE.isValid():
        return om.MDagPath.getAPathTo(_COPY_EDIT_SOURCE.object()).fullPathName()
    return None


def promote_copy_selection():
    """In object mode, replace any selected child of a live copy group with its pattern group so dragging any part
    moves the whole pattern. Component selections are untouched. Returns True when Maya's selection changed."""
    if cmds.selectMode(query=True, component=True):
        return False
    raw = cmds.ls(selection=True, long=True) or []
    if not raw or any("." in item for item in raw):
        return False
    source = copy_edit_source()
    if source and (source in raw or any(path.startswith(source + "|") for path in raw)):
        return False
    promoted = list(dict.fromkeys(copy_group([item]) or item for item in raw))
    if promoted == raw:
        return False
    undo_state = cmds.undoInfo(query=True, state=True)
    cmds.undoInfo(stateWithoutFlush=False)
    try:
        cmds.select(promoted, replace=True, noExpand=True)
    finally:
        cmds.undoInfo(stateWithoutFlush=undo_state)
    return True


def bake_copies(group):
    """Keep a copy group's copies as plain unlocked objects: the recipe goes, so nothing rebuilds them.
    For a single-object wrap (count == 0), unparents the baked mesh and removes the empty wrapper group.
    Returns the count of generated copies baked (or 1 for a single-object wrap)."""
    with undo("Bake copies"):
        recipe = _heal_copied_recipe(group, copy_recipe(group))
        single = recipe.get("count") == 0 and recipe.get("grid") is None
        baked = len(group_copies(group))
        for child in cmds.listRelatives(group, children=True, fullPath=True, type="transform") or []:
            _set_trs_locked(child, False)
        for uuid in recipe.get("sources", ()):
            found = cmds.ls(uuid, long=True)
            if found:
                _set_trs_locked(found[0], False)
                if _deformed_recipe(recipe) and not recipe.get("external", False):
                    cmds.delete(found[0])  # Deform hid the clean template and made a deformed copy in its slot
        cmds.deleteAttr(f"{group}.{COPY_RECIPE}")
        if single:
            remaining = cmds.listRelatives(group, children=True, fullPath=True, type="transform") or []
            parent = group.rsplit("|", 1)[0]
            if remaining:
                moved = [cmds.parent(c, parent)[0] if parent else cmds.parent(c, world=True)[0] for c in remaining]
                cmds.delete(group)
                cmds.select(moved, replace=True)
                return max(baked, len(moved))
    return baked


_WRAP_CACHE = {}  # (uuid, matrix_tuple, num_polys): (handle, dag, fn, intersector, accel)
_TRS_ATTRS = ("translateX", "translateY", "translateZ", "rotateX", "rotateY", "rotateZ", "scaleX", "scaleY", "scaleZ")


def _set_local_matrix_fast(path, matrix):
    """Set a transform's local matrix via OpenMaya C++ even when TRS channels are locked (no MEL / Undo overhead)."""
    dag = _dag(path)
    dep = om.MFnDependencyNode(dag.node())
    plugs = [dep.findPlug(name, False) for name in _TRS_ATTRS]
    locked = [plug.isLocked for plug in plugs]
    for plug, was in zip(plugs, locked):
        if was:
            plug.isLocked = False
    try:
        om.MFnTransform(dag).setTransformation(om.MTransformationMatrix(matrix))
    finally:
        for plug, was in zip(plugs, locked):
            if was:
                plug.isLocked = True


class _SurfaceWrap:
    """Fast OpenMaya surface projector/conformer for Copy and Transform (Stick, Align, Project, Curve, Deform)."""

    def __init__(self, surface_path, group_world, mode, offset=0.0, grid=None):
        shapes = _shape_paths([surface_path])
        if not shapes:
            raise ValueError("Wrap surface must be a polygon mesh.")
        shape = shapes[0]
        dag = _dag(shape)
        fn = om.MFnMesh(dag)
        uid = _uuid(shape)
        key = (uid, tuple(dag.inclusiveMatrix()), fn.numPolygons)
        cached = _WRAP_CACHE.get(key)
        if cached is not None and cached[0].isValid() and cached[0].isAlive():
            _, self.dag, self.fn, self.intersector, self.accel = cached
            if mode in ("Project", "Deform") and self.accel is None:
                self.accel = self.fn.autoUniformGridParams()
                _WRAP_CACHE[key] = (cached[0], self.dag, self.fn, self.intersector, self.accel)
        else:
            if len(_WRAP_CACHE) >= 4:
                _WRAP_CACHE.clear()
            handle = om.MObjectHandle(dag.node())
            self.dag, self.fn = dag, fn
            self.intersector = om.MMeshIntersector()
            self.intersector.create(dag.node(), dag.inclusiveMatrix())
            self.accel = fn.autoUniformGridParams() if mode in ("Project", "Deform") else None
            _WRAP_CACHE[key] = (handle, self.dag, self.fn, self.intersector, self.accel)
        self.mode = mode
        self.to_cm = centimeters(1.0)
        self.from_cm = 1.0 / self.to_cm
        self.offset_cm = centimeters(offset)
        g_frame = _frame(group_world)
        axes = [(om.MVector(1, 0, 0) * g_frame).normal(),
                (om.MVector(0, 1, 0) * g_frame).normal(),
                (om.MVector(0, 0, 1) * g_frame).normal()]
        self.g_scales = [
            om.MVector(group_world.getElement(r, 0), group_world.getElement(r, 1), group_world.getElement(r, 2)).length()
            for r in range(3)
        ]
        g_pos = om.MPoint(group_world.getElement(3, 0) * self.to_cm,
                          group_world.getElement(3, 1) * self.to_cm,
                          group_world.getElement(3, 2) * self.to_cm)
        g_hit, g_norm = self._closest(g_pos)
        # For a 2D sheet grid (one axis == 1, two > 1), its normal axis is ALWAYS that thin axis so sliding
        # 90-360 deg around a curved surface NEVER flips the grid into a spike!
        thin = [i for i, n in enumerate(grid) if n == 1] if grid is not None else []
        if len(thin) == 1:
            self.up_idx = thin[0]
        else:
            self.up_idx = max(range(3), key=lambda i: abs(axes[i] * g_norm))
        self.up_sign = 1.0
        self.group_up = axes[self.up_idx]
        self.g_pos_cm = g_pos
        self.g_hit_cm, self.g_norm = g_hit, g_norm
        self.axes = axes
        tan_axes = [i for i in range(3) if i != self.up_idx]
        # Prefer Y as the primary vertical walk axis when available so horizontal rows stay level
        self.v_idx = 1 if 1 in tan_axes else tan_axes[0]
        self.u_idx = next(i for i in tan_axes if i != self.v_idx)
        # Level Project ray: pure group cardinal axis toward the surface so rows stay level on tapered meshes
        raw_ray = om.MVector(g_hit - g_pos)
        ref = raw_ray.normal() if raw_ray.length() > 1e-6 else -g_norm
        ray_idx = max(range(3), key=lambda i: abs(axes[i] * ref))
        ray_sign = 1.0 if (axes[ray_idx] * ref) >= 0 else -1.0
        self.ray_dir = axes[ray_idx] * ray_sign

    def _walk(self, p, n, tangent, dist, plane_normal=None):
        """Walk exact arc-length dist along the surface from (p, n) along tangent.
        When plane_normal is given, constrains the path to the slice plane perpendicular to plane_normal through p
        so rows stay strictly parallel to the group's tilt even on tapered cones."""
        if abs(dist) < 1e-6:
            return p, n, (tangent - n * (tangent * n)).normal()
        sign = 1.0 if dist > 0 else -1.0
        rem = abs(dist)
        steps = max(4, min(64, int(math.ceil(rem / 0.25))))
        ds = rem / steps
        p0 = om.MPoint(p)
        t = tangent - n * (tangent * n)
        t = t.normal() if t.length() > 1e-6 else tangent.normal()
        for _ in range(steps):
            if plane_normal is not None:
                c = plane_normal ^ n
                if c.length() > 1e-6:
                    c = c.normal()
                    t = c if (c * t) >= 0 else -c
            p, n = self._closest(p + t * (sign * ds))
            if plane_normal is not None:
                err = om.MVector(p - p0) * plane_normal
                if abs(err) > 1e-5:
                    tv = plane_normal - n * (plane_normal * n)
                    denom = tv * plane_normal
                    if denom > 1e-4:
                        p, n = self._closest(p - tv * (err / denom))
            t_proj = t - n * (t * n)
            if t_proj.length() > 1e-6:
                t = t_proj.normal()
        return p, n, t

    def _curve_wrap(self, local_mat, group_world, group_inv):
        """Planar arc-length surface walk: constant spacing around tight curves, pure right-handed quaternion
        orientation (det=+1, zero mirroring/deformation), continuous 360-deg wrap around any grip."""
        du = local_mat.getElement(3, self.u_idx) * self.g_scales[self.u_idx] * self.to_cm
        dv = local_mat.getElement(3, self.v_idx) * self.g_scales[self.v_idx] * self.to_cm
        dn = local_mat.getElement(3, self.up_idx) * self.g_scales[self.up_idx] * self.to_cm
        plane_v = self.axes[self.v_idx]
        p1, n1, tv1 = self._walk(self.g_hit_cm, self.g_norm, plane_v, dv)
        # Continuous 360-deg horizontal tangent: n1 ^ plane_v gives +Z on +X face (matches right-hand rule, never flips)
        tu1 = n1 ^ plane_v
        if tu1.length() < 1e-6:
            tu1 = self.axes[self.u_idx] - n1 * (self.axes[self.u_idx] * n1)
        tu1 = tu1.normal()
        p2, n2, tu2 = self._walk(p1, n1, tu1, du, plane_normal=plane_v)
        target_cm = p2 + n2 * (dn if self.mode == "Deform" else dn + self.offset_cm)
        target_ws = om.MVector(target_cm.x * self.from_cm, target_cm.y * self.from_cm, target_cm.z * self.from_cm)
        world = local_mat * group_world
        if self.mode == "Stick":
            out_ws = om.MMatrix(world)
            for col in range(3):
                out_ws.setElement(3, col, target_ws[col])
            return out_ws * group_inv
        tv2 = (n2 ^ tu2).normal()
        if (tv2 * plane_v) < 0:
            tv2 = -tv2
        # Pure right-handed rotation (two quaternions: align group_up -> n2, then twist v_axis -> tv2)
        q1 = om.MQuaternion(self.group_up, n2)
        v_rot = self.axes[self.v_idx].rotateBy(q1)
        q2 = om.MQuaternion(v_rot, tv2)
        rot_ws = (q1 * q2).asMatrix()
        origin_ws = om.MMatrix(world)
        for col in range(3):
            origin_ws.setElement(3, col, 0.0)
        return (origin_ws * rot_ws * _translation(target_ws)) * group_inv

    def _closest(self, pt_cm):
        on = self.intersector.getClosestPoint(pt_cm)
        mat = self.dag.inclusiveMatrix()
        hit = om.MPoint(on.point) * mat
        norm = (om.MVector(on.normal) * mat).normal()
        return hit, norm

    def _project(self, pt_cm):
        best_hit, best_dist = None, math.inf
        for sign in (1.0, -1.0):
            res = self.fn.closestIntersection(
                om.MFloatPoint(pt_cm), om.MFloatVector(self.ray_dir * sign),
                om.MSpace.kWorld, 1e6, False, accelParams=self.accel)
            if res is not None and res[2] >= 0:
                hit_pt = om.MPoint(res[0])
                dist = hit_pt.distanceTo(pt_cm)
                if dist < best_dist:
                    best_hit, best_dist = hit_pt, dist
        if best_hit is not None:
            # Smooth normal at the hit point (avoids faceted stepping on low-poly curved surfaces)
            _, norm = self._closest(best_hit)
            return best_hit, norm
        return self._closest(pt_cm)

    def wrap_local_matrix(self, local_mat, group_world, group_inv, geom_center_local=None):
        """Wrap a transform matrix so its actual geometry center (not just a frozen/offset transform origin)
        lands cleanly on the surface."""
        offset = geom_center_local if geom_center_local is not None else om.MVector()
        has_off = offset.length() > 1e-6
        centered = (_translation(offset) * local_mat) if has_off else local_mat
        if self.mode in ("Stick", "Curve", "Deform"):
            out = self._curve_wrap(centered, group_world, group_inv)
            return (_translation(-offset) * out) if has_off else out
        world = centered * group_world
        pos_cm = om.MPoint(world.getElement(3, 0) * self.to_cm,
                           world.getElement(3, 1) * self.to_cm,
                           world.getElement(3, 2) * self.to_cm)
        hit_cm, norm = self._project(pos_cm) if self.mode == "Project" else self._closest(pos_cm)
        target_cm = hit_cm + norm * self.offset_cm
        target_ws = om.MVector(target_cm.x * self.from_cm, target_cm.y * self.from_cm, target_cm.z * self.from_cm)
        # Align / Project: rotate Auto-Up axis onto surface normal while keeping copy's local rotation & scale
        rot = om.MQuaternion(self.group_up, norm).asMatrix()
        origin_ws = om.MMatrix(world)
        for col in range(3):
            origin_ws.setElement(3, col, 0.0)
        out = (origin_ws * rot * _translation(target_ws)) * group_inv
        return (_translation(-offset) * out) if has_off else out

    def deform_mesh(self, transform_path, base_points_obj=None):
        """Bend each vertex of transform_path onto the curved surface while preserving its 3D height/thickness.
        When base_points_obj is provided, transforms those clean template vertices in-place (zero delete/duplicate)."""
        shapes = _shape_paths([transform_path])
        if not shapes:
            return
        dag = _dag(shapes[0])
        fn = om.MFnMesh(dag)
        mat = dag.inclusiveMatrix()
        if base_points_obj is not None:
            pts = om.MPointArray([p * mat for p in base_points_obj])
        else:
            pts = fn.getPoints(om.MSpace.kWorld)
        if not pts:
            return
        # True world geometry center (works even when transforms were frozen or vertices moved off transform origin)
        n_pts = float(len(pts))
        origin = om.MPoint(sum(p.x for p in pts) / n_pts, sum(p.y for p in pts) / n_pts, sum(p.z for p in pts) / n_pts)
        # Always measure 3D thickness along the true surface normal at the copy's center (never skewed by copy Rotate!)
        _, up = self._closest(origin)
        for i, pt in enumerate(pts):
            rel = om.MVector(pt - origin)
            height = rel * up  # signed 3D thickness along copy's auto-facing axis
            base = pt - up * height
            hit_cm, norm = self._closest(base)
            pts[i] = hit_cm + norm * (height + self.offset_cm)
        fn.setPoints(pts, om.MSpace.kWorld)


def copy_slots(total, center=False):
    """Symmetric slot positions for total items (source included): returns (source_slot, copy_slots).
    When center is True, slots are centered symmetrically around 0 for both odd (e.g. -1, 0, 1) and even
    (e.g. -1.5, -0.5, +0.5, +1.5) counts so the group pivot stays at the exact geometric center."""
    if not center:
        return 0.0, [float(k) for k in range(1, total)]
    half = (total - 1) / 2.0
    slots = [i - half for i in range(total)]
    src_idx = (total - 1) // 2  # 0.0 for odd total, -0.5 for even total
    return slots[src_idx], [s for i, s in enumerate(slots) if i != src_idx]


def _slot_matrices(point, translate, rotate, scale, frame, slots):
    """step ** k for integer or half-integer k in slots."""
    step = copy_step(point, translate, rotate, scale, frame)
    int_ks = set()
    need_half = False
    for k in slots:
        m = math.floor(k)
        int_ks.add(m)
        if k != m:
            need_half = True
    pows = dict(zip(int_ks, _powers(step, list(int_ks))))
    half_step = (copy_step(point, [v * 0.5 for v in translate], [v * 0.5 for v in rotate],
                           scale ** 0.5 if scale > 0 else scale, frame) if need_half else None)
    out = {}
    for k in slots:
        m = math.floor(k)
        out[k] = pows[m] if k == m else half_step * pows[m]
    return out


def _copy_transforms_list(count, grid, point, translate, rotate, scale, frame, accumulate, spread_total, center, jitter, seed):
    """Build local-space transform matrices for (source_mat, copy_mats) plus deterministic jitter.
    count == 0 -> single wrapped object (no extra copies).
    grid is None -> Linear mode (1D chain along full XYZ); grid=(nx,ny,nz) -> strict per-axis Grid mode."""
    if count == 0:
        return None, []
    rng = random.Random(int(seed))
    use_grid = grid is not None
    if not use_grid:
        eff_rotate, eff_translate, eff_acc = rotate, translate, accumulate
        if spread_total:
            eff_rotate = spread(rotate, count)
            eff_translate = [v / count for v in translate]
            eff_acc = True
        src_k, copy_ks = copy_slots(count + 1, center)
        fixed = copy_step(point, (0, 0, 0), eff_rotate, scale, frame)
        offset = om.MVector(eff_translate) * frame if frame is not None else om.MVector(eff_translate)
        if eff_acc:
            by_k = _slot_matrices(point, eff_translate, eff_rotate, scale, frame, [src_k, *copy_ks])
            src_mat = by_k[src_k] if src_k != 0.0 else None
            mats = [by_k[k] for k in copy_ks]
        else:
            apply_fixed = any(eff_rotate) or scale != 1
            base = fixed if apply_fixed else om.MMatrix()
            src_mat = base * _translation(offset * src_k) if (apply_fixed or src_k != 0.0) else None
            mats = [base * _translation(offset * k) for k in copy_ks]
    else:
        eff_acc = True if spread_total else accumulate
        axes_all, src_ks, step_t, step_r = [], [], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
        for a, n in enumerate(grid):
            if n <= 1:
                axes_all.append([0.0])
                src_ks.append(0.0)
            else:
                sk, cks = copy_slots(n, center)
                axes_all.append(sorted([sk, *cks]))
                src_ks.append(sk)
                step_t[a] = translate[a] / (n - 1) if spread_total else translate[a]
                step_r[a] = spread((rotate[a],), n - 1)[0] if spread_total else rotate[a]
        src_tuple = tuple(src_ks)
        fixed = copy_step(point, (0, 0, 0), step_r, scale, frame)
        if eff_acc:
            axis_pows = []
            for a, idxs in enumerate(axes_all):
                t_vec = [0.0, 0.0, 0.0]
                r_vec = [0.0, 0.0, 0.0]
                t_vec[a], r_vec[a] = step_t[a], step_r[a]
                axis_pows.append(_slot_matrices(point, t_vec, r_vec, scale if grid[a] > 1 else 1.0, frame, idxs))
            src_mat = (axis_pows[0][src_tuple[0]] * axis_pows[1][src_tuple[1]] * axis_pows[2][src_tuple[2]]
                       if any(k != 0.0 for k in src_tuple) else None)
            mats = [axis_pows[0][ix] * axis_pows[1][iy] * axis_pows[2][iz]
                    for ix, iy, iz in itertools.product(*axes_all) if (ix, iy, iz) != src_tuple]
        else:
            apply_fixed = any(step_r) or scale != 1
            base = fixed if apply_fixed else om.MMatrix()
            basis = [om.MVector(step_t[0], 0, 0), om.MVector(0, step_t[1], 0), om.MVector(0, 0, step_t[2])]
            if frame is not None:
                basis = [v * frame for v in basis]
            src_off = basis[0] * src_tuple[0] + basis[1] * src_tuple[1] + basis[2] * src_tuple[2]
            src_mat = base * _translation(src_off) if (apply_fixed or any(k != 0.0 for k in src_tuple)) else None
            mats = [base * _translation(basis[0] * ix + basis[1] * iy + basis[2] * iz)
                    for ix, iy, iz in itertools.product(*axes_all) if (ix, iy, iz) != src_tuple]
    if any(jitter):
        jittered = []
        for mat in mats:
            j_vec = om.MVector(*(rng.uniform(-abs(j), abs(j)) if j else 0.0 for j in jitter))
            if frame is not None:
                j_vec = j_vec * frame
            jittered.append(mat * _translation(j_vec))
        mats = jittered
    return src_mat, mats


def _geom_center_obj(path):
    """Exact object-space bounding-box center of path's mesh shape in scene units
    (non-zero when transforms were frozen or vertices moved off the transform origin)."""
    shapes = _shape_paths([path])
    if not shapes:
        return om.MVector()
    c = om.MFnDagNode(_dag(shapes[0])).boundingBox.center
    scale = 1.0 / centimeters(1.0)
    return om.MVector(c.x * scale, c.y * scale, c.z * scale)


def _radial_deforms(radial):
    return bool(radial and (radial.get("bend") or radial.get("twist")))


def _deformed_recipe(recipe):
    return ((recipe.get("wrap_mode") == "Deform" and bool(recipe.get("wrap_surface")))
            or _radial_deforms(recipe.get("radial")))


def _radial_options(radial):
    config = dict(RADIAL_DEFAULTS, **radial)
    if (config["axis"] not in ("X", "Y", "Z") or
            config["length_axis"] not in ("Auto", "X", "Y", "Z") or
            config["orientation"] not in ("Keep", "Radial", "Tangent")):
        raise ValueError("Choose a radial axis, length axis and orientation.")
    for key in ("radius", "angle", "start", "bend", "twist", "gap"):
        config[key] = float(config[key])
        if not math.isfinite(config[key]):
            raise ValueError("Radial values must be finite.")
    if (config["radius"] <= 0 or not 0 < config["angle"] <= FULL_TURN
            or not 0 <= config["bend"] <= 100 or config["gap"] < 0):
        raise ValueError("Radial needs a positive radius and sweep, Bend from 0 to 100%, and Gap >= 0.")
    if not COPY_ROTATE_RANGE[0] <= config["twist"] <= COPY_ROTATE_RANGE[1]:
        raise ValueError("Twist must be between -360 and 360 degrees.")
    if config["orientation"] != "Tangent":
        config.update(bend=0.0, auto_fit=False)
    return config


class _RadialPattern:
    def __init__(self, config, count, path, source, point, frame):
        self.config = config
        self.pitch = math.radians(config["angle"]) / (count + (config["angle"] == FULL_TURN))
        self.axis = self._axis(config["axis"]) * (frame if frame is not None else om.MMatrix())
        shapes = _shape_paths([path])
        box = om.MFnDagNode(_dag(shapes[0])).boundingBox
        self.center = om.MVector(box.center * source)
        offset = self.center - point
        self.hub = point + self.axis * (offset * self.axis)
        out = self._plane(offset)
        if out.length() < 1e-8:
            axes = ("X", "Y", "Z")
            out = self._axis(axes[(axes.index(config["axis"]) + 1) % 3])
            if frame is not None:
                out *= frame
        self.out = out.normal()
        self.radius = centimeters(config["radius"])
        self.bend = config["bend"] / 100
        self.twist = math.radians(config["twist"])
        self._slot_points = None
        tangent = self.axis ^ self.out
        self.alignment = self._align(source, box, tangent)
        if self.bend or self.twist or config["auto_fit"]:
            if len(shapes) != 1:
                raise ValueError("Bend, Twist and Auto Fit require one mesh shape. Combine the source shapes first.")
            points = om.MFnMesh(_dag(shapes[0])).getPoints(om.MSpace.kObject)
            coords = [om.MVector(p * source - om.MPoint(self.center)) * self.alignment for p in points]
            width = 2 * max(abs(p * tangent) for p in coords)
            inner = max(0.0, -min(p * self.out for p in coords))
            if config["auto_fit"]:
                # Use the smallest angular interval, including the opening on near-full arcs.
                pitch = self.pitch
                if config["angle"] < FULL_TURN:
                    pitch = min(pitch, math.radians(FULL_TURN - config["angle"]))
                self.radius = self._fit_radius(width, inner, pitch, centimeters(config["gap"]))
            if self.bend and self.radius / self.bend <= inner:
                raise ValueError("Increase Radius or reduce Bend so the inside stays outside the bend center.")
            if self.bend and width * self.bend >= math.tau * self.radius:
                raise ValueError("Increase Radius or reduce Bend so one item does not wrap over itself.")
            if self.twist:
                heights = [p * self.axis for p in coords]
                self.twist_base = min(heights)
                span = max(heights) - self.twist_base
                if span <= 1e-8:
                    raise ValueError("Twist needs a source that extends along the ring axis.")
                self.twist_rate = self.twist / span
            self.points = coords

    def _align(self, source, box, tangent):
        if self.config["orientation"] == "Keep":
            return om.MMatrix()
        lengths = (box.width, box.height, box.depth)
        axes = ("X", "Y", "Z")
        directions = [self._plane(self._axis(a) * source) for a in axes]
        length_axis = self.config["length_axis"]
        index = (max(range(3), key=lambda i: lengths[i] * directions[i].length())
                 if length_axis == "Auto" else axes.index(length_axis))
        length = directions[index]
        if length.length() < 1e-8:
            raise ValueError("Choose a length axis that lies across the plane of the ring.")
        length.normalize()
        goal = tangent if self.config["orientation"] == "Tangent" else self.out
        return om.MQuaternion(math.atan2(self.axis * (length ^ goal), length * goal), self.axis).asMatrix()

    @staticmethod
    def _axis(name):
        return om.MVector(*(float(a == name) for a in ("X", "Y", "Z")))

    def _plane(self, vector):
        return vector - self.axis * (vector * self.axis)

    def _fit_radius(self, width, inner, pitch, gap):
        if width <= 1e-8:
            raise ValueError("Auto Fit needs a mesh with length along the chosen axis.")
        half = pitch / 2
        if self.bend == 0.0:
            return max(inner + (width * math.cos(half) + gap) / (2 * math.sin(half)), 1e-6)
        # Solve the distance between the inside end corners measured across the joint.
        def clearance(radius):
            bend_radius = radius / self.bend
            angle = width / (2 * bend_radius)
            layer = bend_radius - inner
            corner_r = radius - inner - 2 * layer * math.sin(angle / 2) ** 2
            corner_t = layer * math.sin(angle)
            return 2 * (corner_r * math.sin(half) - corner_t * math.cos(half))

        lo = max(width * self.bend / pitch, inner * self.bend + 1e-6)
        hi = lo + inner + (width + gap) / pitch
        while clearance(hi) < gap:
            hi *= 2
        for _ in range(40):
            radius = (lo + hi) / 2
            if clearance(radius) < gap:
                lo = radius
            else:
                hi = radius
        return hi

    def _slot(self, index):
        return om.MQuaternion(math.radians(self.config["start"]) + self.pitch * index, self.axis).asMatrix()

    def matrix(self, index):
        slot = self._slot(index)
        center = self.hub + (self.out * slot) * self.radius
        turn = self.alignment * slot if self.config["orientation"] != "Keep" else self.alignment
        return _translation(-self.center) * turn * _translation(center)

    def deformed_points(self, index, final):
        # Following the slot rotates both the deformed mesh and its local frame by the same angle.
        # A rigid Keep orientation still needs different object-space points per slot.
        if self._slot_points is not None:
            return self._slot_points
        slot = self._slot(index)
        out = self.out * slot
        tangent = self.axis ^ out
        base_tangent = self.axis ^ self.out
        if self.config["orientation"] == "Keep":
            # Keep preserves the source orientation in every slot.
            base_out, base_tangent = out, tangent
        else:
            base_out = self.out
        inv = final.inverse()
        bend_radius = self.radius / self.bend if self.bend else None
        points = []
        for p in self.points:
            height = p * self.axis
            across, depth = p * base_tangent, p * base_out
            radial = self.radius + depth
            if bend_radius is not None:
                angle = across / bend_radius
                layer = bend_radius + depth
                radial -= 2 * layer * math.sin(angle / 2) ** 2
                across = layer * math.sin(angle)
            if self.twist:
                angle = (height - self.twist_base) * self.twist_rate
                c, s = math.cos(angle), math.sin(angle)
                radial, across = radial * c - across * s, radial * s + across * c
            group_point = self.hub + out * radial + tangent * across + self.axis * height
            points.append(om.MPoint(group_point) * inv)
        array = om.MPointArray(points)
        if self.config["orientation"] != "Keep":
            self._slot_points = array
        return array

    def deform(self, path, index, final):
        om.MFnMesh(_dag(_shape_paths([path])[0])).setPoints(self.deformed_points(index, final), om.MSpace.kObject)


def radial_edit_source(group):
    """Resolve an embedded source of a deformed radial pattern. The source stays in its original local space."""
    recipe = copy_recipe(group)
    if not _radial_deforms(recipe.get("radial")) or recipe.get("external") or len(recipe["sources"]) != 1:
        raise ValueError("Select one radial pattern with Bend or Twist and one embedded source mesh.")
    return _by_uuid(_heal_copied_recipe(group, recipe)["sources"][0])


def _mesh_connectivity(mesh):
    counts, connects = mesh.getVertices()
    return mesh.numVertices, tuple(counts), tuple(connects)


def radial_source_state(group):
    """Read the evaluated shape, including edits that replace the watched DAG node."""
    source = radial_edit_source(group)
    shape, = _shape_paths([source])
    mesh = om.MFnMesh(_dag(shape))
    return _mesh_connectivity(mesh), tuple((point.x, point.y, point.z) for point in mesh.getPoints())


def _replace_radial_preview_shape(path, old, source_mesh, points):
    """Install a fresh shape for changed connectivity without mutating a live shape's topology."""
    old_name = old.fullPathName()
    parent = _dag(path).node()
    created = om.MFnMesh().copy(source_mesh, parent)
    new_mesh = om.MFnMesh(created)
    new_name = new_mesh.fullPathName()
    try:
        new_mesh.setPoints(points, om.MSpace.kObject)
        engines = cmds.listConnections(old_name, type="shadingEngine") or ["initialShadingGroup"]
        cmds.sets(new_name, edit=True, forceElement=engines[0])
    except Exception:
        cmds.delete(new_name)
        raise
    cmds.delete(old_name)
    cmds.rename(new_name, old_name.rsplit("|", 1)[-1])


def refresh_radial_source(group, check_topology=True):
    """Refresh derived meshes in place after a source edit, outside the source's Undo history."""
    source = radial_edit_source(group)
    recipe = copy_recipe(group)
    radial, count = _radial_options(recipe["radial"]), recipe["count"]
    copies = group_copies(group)
    if len(copies) != count + 1:
        raise ValueError("The radial pattern has a missing copy. Rebuild it before editing the source.")
    group_inv = om.MMatrix(cmds.xform(group, query=True, worldSpace=True, matrix=True)).inverse()
    local = om.MMatrix(recipe["local_originals"][0])
    if recipe["pivot"] == "Origin" and "radial_origin" in recipe:
        point = om.MVector(recipe["radial_origin"])
    else:
        target = recipe.get("target") and _by_uuid(recipe["target"])
        point = _copy_pivot_local([source], recipe["pivot"], recipe["justify"], group_inv, target, [local])
        if point is None:
            point = om.MVector(om.MFnTransform(_dag(source)).rotatePivot(om.MSpace.kTransform) * local)
    frame = _frame(local) if recipe["space"] == "Object" else None
    orbit = _RadialPattern(radial, count, source, local, point, frame)
    source_dag = _dag(_shape_paths([source])[0])
    source_mesh = source_dag.node()
    outputs = [_dag(_shape_paths([path])[0]) for path in copies]
    source_fn = om.MFnMesh(source_dag)
    if check_topology:
        connectivity = _mesh_connectivity(source_fn)
        replaced = [_mesh_connectivity(om.MFnMesh(mesh)) != connectivity for mesh in outputs]
    else:
        replaced = [om.MFnMesh(mesh).numVertices != source_fn.numVertices for mesh in outputs]
    replacing = any(replaced)
    undo_state = cmds.undoInfo(query=True, state=True)
    if replacing:
        cmds.undoInfo(stateWithoutFlush=False)
    try:
        for index, (path, mesh, replace) in enumerate(zip(copies, outputs, replaced)):
            final = local * orbit.matrix(index)
            points = orbit.deformed_points(index, final)
            parent = om.MDagPath(mesh)
            parent.pop()
            if replace:
                _replace_radial_preview_shape(path, mesh, source_mesh, points)
            else:
                target_mesh = om.MFnMesh(mesh)
                target_mesh.setPoints(points, om.MSpace.kObject)
                target_mesh.updateSurface()
            if not om.MFnTransform(parent).transformation().asMatrix().isEquivalent(final, 1e-10):
                _set_local_matrix_fast(path, final)
    finally:
        if replacing:
            cmds.undoInfo(stateWithoutFlush=undo_state)
    if radial["auto_fit"]:
        recipe["fitted_radius"] = scene_units(orbit.radius)
        plug = om.MFnDependencyNode(_dag(group).node()).findPlug(COPY_RECIPE, False)
        plug.setString(json.dumps(recipe))
    return recipe


def copy_transform(paths, count=None, translate=(0, 0, 0), rotate=(0, 0, 0), scale=1.0, pivot="Bounds",
                   instance=False, accumulate=True, justify=("Center",) * 3, space="World", spread_total=False,
                   target=None, group=None, center=False, grid=None, jitter=(0, 0, 0), seed=0,
                   wrap_surface=None, wrap_mode="Off", wrap_offset=0.0, radial=None):
    """Make a procedural pattern group of copies in group-local space so moving, rotating or scaling the group
    persists across rebuilds, and child TRS channels stay locked until Bake.
    count: 1D copy count (1..999). grid: optional (nx, ny, nz) total items per axis (source included); when set,
    builds a strict per-axis X/Y/Z grid. jitter: per-axis random offset amplitude (scene units) driven by seed.
    wrap_surface: optional mesh transform/shape to wrap onto using wrap_mode (COPY_WRAP_MODES) and wrap_offset.
    group (copy_group): rebuild that group's copies in one Undo step; paths are ignored."""
    radial = _radial_options(radial) if radial is not None else None
    if radial is not None:
        if grid is not None or count is None or count < 1:
            raise ValueError("Radial needs at least two items, source included.")
        wrap_mode, wrap_surface = "Off", ""
    allow_single = bool(group) or (wrap_mode != "Off" and bool(wrap_surface))
    if grid is not None:
        grid = tuple(int(v) for v in grid)
        if len(grid) != 3 or any(v < 1 for v in grid):
            raise ValueError("Grid counts must be three integers >= 1.")
        total = grid[0] * grid[1] * grid[2] - 1
        if total < (0 if allow_single else 1):
            raise ValueError("Set at least one Copies axis above 1.")
        if total > COPY_COUNT_RANGE[1]:
            raise ValueError(f"Total copies ({total}) exceeds {COPY_COUNT_RANGE[1]}.")
        count = total
    elif count is None or not (0 if allow_single else COPY_COUNT_RANGE[0]) <= count <= COPY_COUNT_RANGE[1]:
        raise ValueError(f"Copies must be {COPY_COUNT_RANGE[0]} to {COPY_COUNT_RANGE[1]}.")
    if space not in COPY_SPACES:
        raise ValueError("Choose World or Object space.")
    if wrap_mode not in COPY_WRAP_MODES:
        raise ValueError("Choose Off, Stick, Align, Project, Curve or Deform.")
    if not COPY_SCALE_RANGE[0] <= abs(scale) <= COPY_SCALE_RANGE[1]:
        raise ValueError(f"Scale must be {COPY_SCALE_RANGE[0]:g} to {COPY_SCALE_RANGE[1]:g}.")
    jitter = tuple(float(v) for v in jitter)
    seed = int(seed)
    wrap_offset = float(wrap_offset)
    values = dict(count=count, grid=list(grid) if grid is not None else None, translate=list(translate),
                  rotate=list(rotate), scale=scale, pivot=pivot, instance=instance, accumulate=accumulate,
                  justify=list(justify), space=space, spread_total=spread_total, center=center,
                  jitter=list(jitter), seed=seed, wrap_mode=wrap_mode, wrap_offset=wrap_offset, radial=radial)
    with undo("Copy and transform"):
        was_deformed = False
        recipe = {}
        if group:
            recipe = _heal_copied_recipe(group, copy_recipe(group))
            was_deformed = _deformed_recipe(recipe)
            transforms = [_by_uuid(uuid) for uuid in recipe["sources"]]
            target = target or (recipe.get("target") and _by_uuid(recipe["target"]))
            if wrap_surface is None and recipe.get("wrap_surface"):
                found_surf = cmds.ls(recipe["wrap_surface"], long=True)
                wrap_surface = found_surf[0] if found_surf else None
            elif wrap_surface == "":
                wrap_surface = None
            external = recipe.get("external", False)
            use_wrap = wrap_mode != "Off" and bool(wrap_surface)
            deform = (use_wrap and wrap_mode == "Deform") or _radial_deforms(radial)
            eff_instance = False if deform else instance
            existing = group_copies(group)
            extra_slot = deform or bool(radial and external)
            expected_copies = (count + extra_slot) * len(transforms)
            reuse = (len(existing) == expected_copies
                     and (deform == was_deformed)
                     and bool(radial) == bool(recipe.get("radial"))
                     and not (radial and deform)
                     and (deform or recipe.get("instance") == eff_instance)
                     and "local_originals" in recipe)
            if not reuse and existing:
                cmds.delete(existing)
                existing = []
            group_world = om.MMatrix(cmds.xform(group, query=True, worldSpace=True, matrix=True))
            group_inv = group_world.inverse()
            if "local_originals" in recipe:
                local_originals = recipe["local_originals"]
                for path, lmat in zip(transforms, local_originals):
                    if radial and external:
                        continue
                    _set_trs_locked(path, False)
                    if not external:
                        cmds.xform(path, objectSpace=True, matrix=lmat)
                    else:
                        cmds.xform(path, worldSpace=True, matrix=list(om.MMatrix(lmat) * group_world))
            else:
                local_originals = []
                for i, (path, wmat) in enumerate(zip(transforms, recipe["originals"])):
                    _set_trs_locked(path, False)
                    cmds.xform(path, worldSpace=True, matrix=wmat)
                    if not external and not path.startswith(group + "|"):
                        path = group + "|" + cmds.parent(path, group)[0].rsplit("|", 1)[-1]
                        transforms[i] = path
                    local_originals.append(list(om.MMatrix(wmat) * group_inv))
        else:
            reuse, existing = False, []
            if wrap_surface == "":
                wrap_surface = None
            use_wrap = wrap_mode != "Off" and bool(wrap_surface)
            deform = (use_wrap and wrap_mode == "Deform") or _radial_deforms(radial)
            eff_instance = False if deform else instance
            transforms = _parentmost(_transform_paths(paths))
            if not transforms:
                raise ValueError("Select at least one mesh.")
            external = any(copy_group([path]) is not None for path in transforms)
            parent = (copy_group(transforms[:1]) or transforms[0]).rsplit("|", 1)[0]
            name = transforms[0].rsplit("|", 1)[-1] + ("_wrap" if count == 0 else "_copies")
            box = cmds.exactWorldBoundingBox(*transforms, calculateExactly=True)
            center_ws = [(box[i] + box[i + 3]) / 2 for i in range(3)]
            made = cmds.group(empty=True, name=name, **({"parent": parent} if parent else {"world": True}))
            group = (parent + "|" if parent else "|") + made.rsplit("|", 1)[-1]
            if radial:
                cmds.xform(group, worldSpace=True, matrix=list(_translation(tuple(map(centimeters, center_ws)))))
            else:
                cmds.xform(group, worldSpace=True, translation=center_ws)
            cmds.addAttr(group, longName=COPY_RECIPE, dataType="string")
            if not external:
                moved = []
                for path in transforms:
                    _set_trs_locked(path, False)
                    moved.append(group + "|" + cmds.parent(path, group)[0].rsplit("|", 1)[-1])
                transforms = moved
            group_world = om.MMatrix(cmds.xform(group, query=True, worldSpace=True, matrix=True))
            group_inv = group_world.inverse()
            local_originals = [list(om.MMatrix(cmds.xform(path, query=True, worldSpace=True, matrix=True)) * group_inv)
                               for path in transforms]
        if radial and radial["auto_fit"] and len(transforms) != 1:
            raise ValueError("Auto Fit needs one source mesh.")
        wrapper = _SurfaceWrap(wrap_surface, group_world, wrap_mode, wrap_offset, grid=grid) if use_wrap else None
        shared = _copy_pivot_local(transforms, pivot, justify, group_inv, target, local_originals if radial else None)
        if radial and pivot == "Origin":
            if "radial_origin" in recipe:
                shared = om.MVector(recipe["radial_origin"])
            values["radial_origin"] = list(shared)
        copy_iter = iter(existing) if reuse else None
        for path, lmat in zip(transforms, local_originals):
            local_src = om.MMatrix(lmat)
            geom_off = _geom_center_obj(path) if wrapper is not None else None
            if shared is not None:
                point = shared
            elif radial:
                point = om.MVector(om.MFnTransform(_dag(path)).rotatePivot(om.MSpace.kTransform) * local_src)
            else:
                point = _object_pivot_local(path, group_inv, False)
            frame = _frame(local_src) if space == "Object" else None
            orbit = _RadialPattern(radial, count, path, local_src, point, frame) if radial else None
            if orbit:
                src_mat = orbit.matrix(0)
                mats = [orbit.matrix(index) for index in range(1, count + 1)]
                if radial["auto_fit"]:
                    values["fitted_radius"] = scene_units(orbit.radius)
            else:
                src_mat, mats = _copy_transforms_list(
                    count, grid, point, translate, rotate, scale, frame, accumulate, spread_total, center, jitter, seed)
            if not (external and radial):
                _set_trs_locked(path, False)
            src_base_pts = None
            if deform:
                if not reuse and not external:
                    cmds.setAttr(path + ".visibility", True)  # duplicate inherits visibility=True before hiding template
                src_shapes = _shape_paths([path])
                if src_shapes and wrapper is not None:
                    src_base_pts = om.MFnMesh(_dag(src_shapes[0])).getPoints(om.MSpace.kObject)
                mats = [src_mat if src_mat is not None else om.MMatrix(), *mats]
            elif radial and external:
                mats = [src_mat, *mats]
            if not deform and was_deformed and not external:
                cmds.setAttr(path + ".visibility", True)
            shared_shape = not reuse and orbit and deform and radial["orientation"] != "Keep"
            deformed_template = None
            for index, current in enumerate(mats):
                final_local = local_src * current
                if wrapper is not None:
                    final_local = wrapper.wrap_local_matrix(final_local, group_world, group_inv, geom_off)
                if reuse:
                    full = next(copy_iter)
                    if radial:
                        _set_trs_locked(full, False)
                        cmds.xform(full, objectSpace=True, matrix=list(final_local))
                        _set_trs_locked(full, True)
                    else:
                        _set_local_matrix_fast(full, final_local)
                else:
                    template = deformed_template or path
                    made = cmds.instance(template)[0] if eff_instance else cmds.duplicate(template, returnRootsOnly=True)[0]
                    template_parent = template.rsplit("|", 1)[0]
                    full = template_parent + "|" + made.rsplit("|", 1)[-1]
                    if template_parent != group:
                        full = group + "|" + cmds.parent(full, group)[0].rsplit("|", 1)[-1]
                    cmds.xform(full, objectSpace=True, matrix=list(final_local))
                if deform:
                    if orbit:
                        if not deformed_template:
                            orbit.deform(full, index, final_local)
                            if shared_shape:
                                deformed_template = full
                    else:
                        wrapper.deform_mesh(full, src_base_pts)
                if not reuse and full != deformed_template:
                    _set_trs_locked(full, True)
            if deformed_template:
                _set_trs_locked(deformed_template, True)
            if deform:
                if not external:
                    cmds.setAttr(path + ".visibility", False)
            elif (src_mat is not None or wrapper is not None) and not (radial and external):
                _ensure_settable([path], *_TRS)
                final_src = local_src * (src_mat if src_mat is not None else om.MMatrix())
                if wrapper is not None:
                    final_src = wrapper.wrap_local_matrix(final_src, group_world, group_inv, geom_off)
                if not external:
                    cmds.xform(path, objectSpace=True, matrix=list(final_src))
                else:
                    cmds.xform(path, worldSpace=True, matrix=list(final_src * group_world))
            if not external:
                _set_trs_locked(path, True)
        if deform and radial:
            values["instance"] = False
        recipe = dict(values, sources=[_uuid(path) for path in transforms], local_originals=local_originals,
                      external=external, target=target and _uuid(target),
                      wrap_surface=wrap_surface and _uuid(wrap_surface))
        cmds.setAttr(f"{group}.{COPY_RECIPE}", json.dumps(recipe), type="string")
        cmds.select(group, replace=True)
    return group


def sync_copy_group(group):
    """60 FPS C++ OpenMaya fast-path: re-sync all copy transforms (and Deform vertices) from hstCopyRecipe
    and the group's current world matrix — used for live surface gliding AND Undo/Redo restoration.
    Works for all wrap modes including Off, Stick, Align, Project, Curve, Deform."""
    if not cmds.objExists(group) or not cmds.attributeQuery(COPY_RECIPE, node=group, exists=True):
        return False
    recipe = _heal_copied_recipe(group, copy_recipe(group))
    if recipe.get("radial"):
        # Native undo restores transforms and the generated bent nodes without recomputing the orbit.
        return True
    wrap_mode = recipe.get("wrap_mode", "Off")
    surf_uid = recipe.get("wrap_surface")
    found_surf = cmds.ls(surf_uid, long=True) if surf_uid else []
    use_wrap = wrap_mode != "Off" and bool(found_surf)
    if "local_originals" not in recipe:
        copy_transform((), count=recipe.get("count"), translate=recipe["translate"], rotate=recipe["rotate"],
                       scale=recipe["scale"], pivot=recipe["pivot"], instance=recipe["instance"],
                       accumulate=recipe["accumulate"], justify=recipe["justify"], space=recipe["space"],
                       spread_total=recipe["spread_total"], group=group, center=recipe.get("center", False),
                       grid=recipe.get("grid"), jitter=recipe.get("jitter", (0, 0, 0)), seed=recipe.get("seed", 0),
                       wrap_surface=found_surf[0] if found_surf else "", wrap_mode=wrap_mode,
                       wrap_offset=recipe.get("wrap_offset", 0.0))
        return True
    transforms = [_by_uuid(uid) for uid in recipe["sources"]]
    existing = group_copies(group)
    count = recipe["count"]
    deform = use_wrap and wrap_mode == "Deform"
    expected = (count + 1) * len(transforms) if deform else count * len(transforms)
    if len(existing) != expected:
        return False
    target = recipe.get("target") and _by_uuid(recipe["target"])
    group_world = om.MMatrix(cmds.xform(group, query=True, worldSpace=True, matrix=True))
    group_inv = group_world.inverse()
    local_originals = recipe["local_originals"]
    external = recipe.get("external", False)
    for path, lmat in zip(transforms, local_originals):
        if not external:
            _set_local_matrix_fast(path, om.MMatrix(lmat))
        else:
            cmds.xform(path, worldSpace=True, matrix=list(om.MMatrix(lmat) * group_world))
    wrapper = (_SurfaceWrap(found_surf[0], group_world, wrap_mode, recipe.get("wrap_offset", 0.0),
                            grid=recipe.get("grid")) if use_wrap else None)
    shared = _copy_pivot_local(transforms, recipe["pivot"], recipe["justify"], group_inv, target)
    copy_iter = iter(existing)
    for path, lmat in zip(transforms, local_originals):
        local_src = om.MMatrix(lmat)
        geom_off = _geom_center_obj(path) if wrapper is not None else None
        point = (shared if shared is not None else
                 om.MVector(om.MPoint(*cmds.xform(path, query=True, worldSpace=True, rotatePivot=True)) * group_inv))
        frame = _frame(local_src) if recipe["space"] == "Object" else None
        src_mat, mats = _copy_transforms_list(
            count, recipe.get("grid"), point, recipe["translate"], recipe["rotate"], recipe["scale"], frame,
            recipe["accumulate"], recipe["spread_total"], recipe.get("center", False),
            recipe.get("jitter", (0, 0, 0)), recipe.get("seed", 0))
        src_base_pts = None
        if deform:
            src_shapes = _shape_paths([path])
            if src_shapes:
                src_base_pts = om.MFnMesh(_dag(src_shapes[0])).getPoints(om.MSpace.kObject)
            mats = [src_mat if src_mat is not None else om.MMatrix(), *mats]
        for current in mats:
            full = next(copy_iter)
            final_local = local_src * current
            if wrapper is not None:
                final_local = wrapper.wrap_local_matrix(final_local, group_world, group_inv, geom_off)
            _set_local_matrix_fast(full, final_local)
            if deform:
                wrapper.deform_mesh(full, src_base_pts)
        if not deform:
            final_src = local_src * (src_mat if src_mat is not None else om.MMatrix())
            if wrapper is not None:
                final_src = wrapper.wrap_local_matrix(final_src, group_world, group_inv, geom_off)
            if not external:
                _set_local_matrix_fast(path, final_src)
            else:
                cmds.xform(path, worldSpace=True, matrix=list(final_src * group_world))
    return True


rewrap_copies = sync_copy_group
