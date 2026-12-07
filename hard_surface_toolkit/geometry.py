"""World-space measurements and undoable modeling operations for Maya meshes."""

import math
import re

import maya.api.OpenMaya as om
from maya import cmds

from .assets import components as _components, indices as _indices, picked_components as _picked, dag as _dag, ensure_local, kept_selection, scoped as _scoped, shape_paths as _shape_paths, undo
from .units import from_centimeters, parse_length


BEVEL_PROFILES = {"Chamfer": (1, 1.0), "Soft": (2, 1.0), "Round": (4, 1.0)}  # segments, depth
BEVEL_DEPTH_RANGE = (-1.0, 1.0)
BEVEL_SEGMENT_RANGE = (1, 32)
BEVEL_WIDTH_DEFAULT_CM = 0.1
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
# Smart edges: a sharp edge is skipped when it is one segment of a bevel or fillet, i.e. the bend is spread over
# a narrow face strip instead of sitting on one edge.
SMART_CORNER_DEGREES = 60.0  # a single bend this sharp or more is always a real corner, never a bevel segment
SMART_STRIP_RATIO = 0.35     # a face narrower than this x the edge length, measured across the edge, is a strip
SMART_BEND_DEGREES = 1.0     # another edge of the strip bending at least this much continues the curve
SMOOTH_LEVEL_RANGE = (1, 4)
SMOOTH_LEVEL_DEFAULT = 2
_TRANSFORM_AXES = "xyz"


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
PIVOT_SOURCES = ("Bounds", "Object", "Origin")  # Copy and transform pivot: justified bounds, each object pivot, world origin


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


def bevel_target(nodes):
    """The bevel nodes that still exist and drive a selected mesh; empty when none."""
    selected = set(cmds.ls(selection=True, objectsOnly=True, long=True) or [])
    alive = []
    for node in nodes or ():
        if not cmds.objExists(node) or cmds.nodeType(node) != "polyBevel3":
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


def _quad_fill(meshes, faces=None):
    """Split n-gons (all, or only {mesh: face indices}) into quad strips; returns the n-gon count.
    The start vertex is picked for the shortest total chord length, so strips run across the short side."""
    chords = []
    for path in meshes:
        dag = _dag(path)
        points = om.MFnMesh(dag).getPoints(om.MSpace.kWorld)
        polygons = om.MItMeshPolygon(dag)
        while not polygons.isDone():
            ids = list(polygons.getVertices())
            if len(ids) > 4 and (faces is None or faces.get(path) is None or polygons.index() in faces[path]):
                plans = [_ladder(len(ids), start) for start in range(len(ids))]
                best = min(plans, key=lambda plan: sum(points[ids[a]].distanceTo(points[ids[b]]) for a, b in plan))
                chords.append((path, [(ids[a], ids[b]) for a, b in best]))
            polygons.next()
    # Splitting through existing vertices keeps vertex IDs, so every chord stays valid.
    for path, pairs in chords:
        for a, b in pairs:
            cmds.polyConnectComponents(f"{path}.vtx[{a}]", f"{path}.vtx[{b}]")
    return len(chords)


def quad_fill(paths):
    """Turn n-gons into quad strips in one Undo step: selected faces only, or every n-gon of a selected object.
    Returns the n-gon count."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Quad fill")
    faces = {path: None if indices is None else set(indices) for path, indices in _scoped(meshes, "f").items()}
    with undo("Quad fill"):
        return _quad_fill(meshes, faces)


def fill_holes(paths):
    """Cap open borders with quad strips: holes touching the selected components (edges, vertices or faces,
    converted to edges like Maya's tools), or every hole of a whole selected mesh. Returns the hole count."""
    meshes = _mesh_paths(paths)
    ensure_local(meshes, "Fill holes")
    created = {}
    with undo("Fill holes"):
        for path, scope in _scoped(meshes, "e").items():
            border = _border_edges(path)
            if scope is not None:
                border = sorted(set(border).intersection(scope))
            before = cmds.polyEvaluate(path, face=True)
            if border:
                cmds.polyCloseBorder(_components(path, "e", border))  # one edge of a hole caps the whole loop
            created[path] = set(range(before, cmds.polyEvaluate(path, face=True)))
        _quad_fill(meshes, created)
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
            fixed["N-gons"] = _quad_fill(meshes, faces)  # keeps vertex IDs, so points stay valid below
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
    angle degrees. Smart also skips bevel and fillet segments: bends under SMART_CORNER_DEGREES next to a narrow
    face (SMART_STRIP_RATIO) whose other edges keep bending (SMART_BEND_DEGREES), as on chamfers, rounded
    corners and cylinder sides."""
    dag = _dag(path)
    mesh = om.MFnMesh(dag)
    normals = [mesh.getPolygonNormal(face, om.MSpace.kWorld) for face in range(mesh.numPolygons)]
    bends, lengths, faces_of = {}, {}, {}
    edges = om.MItMeshEdge(dag)
    while not edges.isDone():
        faces = edges.getConnectedFaces()
        index = edges.index()
        if len(faces) == 2:
            bends[index] = normals[faces[0]].angle(normals[faces[1]])
            lengths[index], faces_of[index] = edges.length(om.MSpace.kWorld), faces
        edges.next()
    strips = {}
    if smart:
        polygons = om.MItMeshPolygon(dag)
        while not polygons.isDone():
            strips[polygons.index()] = (polygons.getArea(om.MSpace.kWorld), polygons.polygonVertexCount(),
                                        list(polygons.getEdges()))
            polygons.next()
    limit, corner, bend = math.radians(angle) + _SHARP_EPSILON_RADIANS, math.radians(SMART_CORNER_DEGREES), math.radians(SMART_BEND_DEGREES)

    def segment(index):
        """Bevel or fillet segment: the curve continues across a narrow neighbour face."""
        if bends[index] >= corner or not lengths[index]:
            return False
        for face in faces_of[index]:
            area, count, ring = strips[face]
            width = (2 if count == 3 else 1) * area / lengths[index]  # triangle height, quad width across the edge
            if width <= SMART_STRIP_RATIO * lengths[index] and any(
                    other != index and bend <= bends.get(other, 0.0) < corner for other in ring):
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
COPY_MOVE_RANGE = (-1e6, 1e6)  # scene units
COPY_ROTATE_RANGE = (-360.0, 360.0)
COPY_SCALE_RANGE = (0.001, 1000.0)  # magnitude; negative mirrors
COPY_SPACES = ("World", "Object")  # axes of Move and Rotate: world or each source's own orientation
FULL_TURN = 360.0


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


def _translation(vector):
    matrix = om.MMatrix()
    for column in range(3):
        matrix.setElement(3, column, vector[column])
    return matrix


def _copy_pivot(transforms, source, justify):
    """World pivot (scene units) shared by all sources; None means each object's own rotate pivot."""
    if source == "Object":
        return None
    if source == "Origin":
        return om.MVector()
    if source != "Bounds":
        raise ValueError("Choose Bounds, Object or Origin.")
    box = cmds.exactWorldBoundingBox(*transforms, calculateExactly=True)
    return om.MVector(_justified(box[:3], box[3:], justify, [(box[i] + box[i + 3]) / 2 for i in range(3)]))


def _frame(world):
    """Orientation of a world matrix, without scale or position: the axes Object space moves and turns along."""
    return om.MTransformationMatrix(om.MMatrix(world)).rotation(asQuaternion=True).asMatrix()


def spread(rotate, count):
    """Per-copy rotation that spreads rotate (the total) over the row: a whole number of turns gives a closed ring
    of count + 1 objects (source included, last copy not on top of the source), any other angle an arc whose last
    copy ends at the total."""
    return [value / (count + 1) if value and not value % FULL_TURN else value / count for value in rotate]


def copy_step(pivot, translate, rotate, scale, frame=None):
    """One Copy and Transform step in world space: scale and rotate about pivot, then translate. frame (_frame):
    rotate and translate along those axes instead of world ones. Copy k gets step^k, so rotation, scale and offset
    accumulate like Houdini Copy and Transform."""
    rotation = om.MTransformationMatrix()
    rotation.setScale((scale, scale, scale), om.MSpace.kTransform)
    rotation.setRotation(om.MEulerRotation(*(math.radians(value) for value in rotate)))
    turn, offset = rotation.asMatrix(), om.MVector(translate)
    if frame is not None:
        turn, offset = frame.inverse() * turn * frame, offset * frame
    return _translation(-pivot) * turn * _translation(pivot + offset)


def copy_sources(paths):
    """{source transform: world matrix} for Copy and transform; pass it back as originals on live edits."""
    return {path: cmds.xform(path, query=True, worldSpace=True, matrix=True)
            for path in _parentmost(_transform_paths(paths))}


def copy_transform(paths, count, translate=(0, 0, 0), rotate=(0, 0, 0), scale=1.0, pivot="Bounds",
                   instance=False, replace=(), accumulate=True, justify=("Center",) * 3, originals=None,
                   space="World", spread_rotate=False):
    """Make count copies of the selected objects, each one step further. replace: copies of an earlier run
    deleted in the same Undo step (live edit). pivot: PIVOT_SOURCES; Bounds uses justify per axis (Skip = center).
    accumulate=False gives every copy and the source itself the same rotate and scale while the offset still
    steps (otherwise the source looked like a copy that ignored the rotation). originals (copy_sources): the
    sources' matrices before the first run, restored first so live edits never stack. space: COPY_SPACES.
    spread_rotate: rotate is the total for the whole row (see spread), which implies accumulate.
    Returns the new copy paths."""
    if space not in COPY_SPACES:
        raise ValueError("Choose World or Object space.")
    if spread_rotate:
        rotate, accumulate = spread(rotate, count), True
    if not COPY_COUNT_RANGE[0] <= count <= COPY_COUNT_RANGE[1]:
        raise ValueError(f"Copies must be {COPY_COUNT_RANGE[0]} to {COPY_COUNT_RANGE[1]}.")
    if not COPY_SCALE_RANGE[0] <= abs(scale) <= COPY_SCALE_RANGE[1]:
        raise ValueError(f"Scale must be {COPY_SCALE_RANGE[0]:g} to {COPY_SCALE_RANGE[1]:g}.")
    transforms = _parentmost(_transform_paths(paths))
    settable = ("translateX", "translateY", "translateZ", "rotateX", "rotateY", "rotateZ", "scaleX", "scaleY", "scaleZ")
    copies = []
    with undo("Copy and transform"):
        stale = [path for path in replace if cmds.objExists(path)]
        if stale:
            cmds.delete(stale)
        for path, matrix in (originals or {}).items():
            if path in transforms:
                cmds.xform(path, worldSpace=True, matrix=matrix)
        shared = _copy_pivot(transforms, pivot, justify)
        for path in transforms:
            point = shared if shared is not None else om.MVector(cmds.xform(path, query=True, worldSpace=True, rotatePivot=True))
            world = om.MMatrix(cmds.xform(path, query=True, worldSpace=True, matrix=True))
            frame = _frame(world) if space == "Object" else None
            step = copy_step(point, translate, rotate, scale, frame)
            fixed = copy_step(point, (0, 0, 0), rotate, scale, frame)
            offset = om.MVector(translate) * frame if frame is not None else om.MVector(translate)
            current = om.MMatrix()
            for k in range(1, count + 1):
                current = current * step if accumulate else fixed * _translation(offset * k)
                made = cmds.instance(path)[0] if instance else cmds.duplicate(path, returnRootsOnly=True)[0]
                full = path.rsplit("|", 1)[0] + "|" + made.rsplit("|", 1)[-1]
                _ensure_settable([full], *settable)
                cmds.xform(full, worldSpace=True, matrix=list(world * current))
                copies.append(full)
            if not accumulate and (any(rotate) or scale != 1):
                _ensure_settable([path], *settable)
                cmds.xform(path, worldSpace=True, matrix=list(world * fixed))
        cmds.select(transforms, replace=True)  # sources stay selected so live edits can rebuild the copies
    return copies
