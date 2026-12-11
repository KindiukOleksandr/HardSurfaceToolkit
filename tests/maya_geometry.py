"""Run with Maya 2026 mayapy and the toolkit directory on PYTHONPATH."""

import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import maya.standalone


maya.standalone.initialize(name="python")

from maya import cmds
import maya.api.OpenMaya as om

from hard_surface_toolkit import assets, geometry


class GeometryTests(unittest.TestCase):
    def setUp(self):
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="m")
        cmds.undoInfo(state=True)

    def check_vector(self, actual, expected):
        for observed, target in zip(actual, expected, strict=True):
            self.assertAlmostEqual(observed, target, places=5)

    def mesh(self, transform):
        return cmds.listRelatives(transform, shapes=True, noIntermediate=True, type="mesh", fullPath=True)[0]

    def test_measure_non_centimeter_scene(self):
        cube, _ = cmds.polyCube(width=0.1, height=0.2, depth=0.3)
        path = self.mesh(cube)
        self.check_vector(geometry.bounds([path], "mm")["size"], (100, 200, 300))
        self.assertAlmostEqual(geometry.surface_area([path], "cm"), 2200)
        cmds.select(f"{path}.f[0]")
        self.assertAlmostEqual(geometry.surface_area(unit="cm"), 200)
        cmds.select(f"{path}.e[0]")
        self.assertAlmostEqual(geometry.edge_length("mm"), 100)
        cmds.select(f"{path}.e[0]", f"{path}.e[8]")
        self.assertAlmostEqual(geometry.edge_angle(), 90)
        cmds.select(f"{path}.vtx[0:1]")
        self.assertAlmostEqual(geometry.vertex_distance("in"), 10 / 2.54)

    def test_fit_aggregate_and_undo(self):
        left, _ = cmds.polyCube(width=0.1, height=0.1, depth=0.1)
        right, _ = cmds.polyCube(width=0.1, height=0.1, depth=0.1)
        cmds.move(0.3, 0, 0, right)
        group = cmds.group(left, name="scaledParent")
        cmds.setAttr(f"{group}.scale", 0.5, 2.0, 1.5)
        left_path = self.mesh(f"{group}|{left}")
        paths = [left_path, self.mesh(right)]
        before = geometry.bounds(paths)
        factor = geometry.fit_size(paths, "X", '20"')
        after = geometry.bounds(paths)
        self.assertAlmostEqual(factor, 50.8 / before["size"][0], places=6)
        self.check_vector(after["size"], tuple(distance * factor for distance in before["size"]))
        self.check_vector(after["min"], tuple(
            (low + high) / 2 - (high - low) * factor / 2
            for low, high in zip(before["min"], before["max"], strict=True)
        ))
        cmds.undo()
        self.check_vector(geometry.bounds(paths)["size"], before["size"])
        cmds.setAttr(f"{right}.scaleX", lock=True)
        with self.assertRaisesRegex(ValueError, "Unlock"):
            geometry.fit_size(paths, "X", "1 cm")
        self.check_vector(geometry.bounds(paths)["size"], before["size"])

    def test_modeling_on_translated_and_rotated_meshes(self):
        first, _ = cmds.polyCube(width=0.1, height=0.2, depth=0.3)
        second, _ = cmds.polyCube(width=0.1, height=0.2, depth=0.3)
        cmds.move(0.6, 0.8, 0.4, first)
        cmds.move(0.2, 0.3, 0.1, second)
        cmds.rotate(0, 35, 0, first)
        paths = [self.mesh(first), self.mesh(second)]
        self.assertEqual(geometry.align(paths, ("Min", "Skip", "Skip")), 1)
        self.assertAlmostEqual(geometry.bounds([paths[0]])["min"][0], 15, places=5)
        geometry.set_pivot([paths[0]], ("Center", "Min", "Center"))
        self.check_vector(cmds.xform(first, query=True, worldSpace=True, rotatePivot=True),
                          (sum(geometry.bounds([paths[0]])[edge][0] for edge in ("min", "max")) / 200, 0.7, 0.4))
        before = geometry.bounds([paths[0]])
        mirrored, = geometry.mirror_duplicate([paths[0]], "X")
        self.check_vector(geometry.bounds([mirrored])["size"], before["size"])
        self.assertAlmostEqual(geometry.bounds([mirrored])["min"][0], -before["max"][0])
        self.assertEqual(geometry.diagnose(paths), [])
        originals = geometry.rename(paths, "part")
        self.assertEqual(originals, ["|part_01", "|part_02"])
        cmds.select(f"{self.mesh(originals[0])}.e[0:1]")
        node = geometry.bevel(0.01, 2, 1.0)
        self.assertEqual(len(node), 1)
        self.assertEqual(cmds.polyEvaluate(originals[0], face=True), 10)
        self.assertEqual(geometry.bevel_target(node), node)
        geometry.edit_bevel(node, 0.01, 3, 0.5)
        self.assertEqual(cmds.polyEvaluate(originals[0], face=True), 12)
        cmds.undo()
        self.assertEqual(cmds.polyEvaluate(originals[0], face=True), 10)
        cmds.select(originals[1])
        self.assertEqual(geometry.bevel_target(node), [])
        cmds.undo()  # selection
        cmds.undo()  # bevel
        self.assertEqual(cmds.polyEvaluate(originals[0], face=True), 6)
        cmds.select(f"{self.mesh(originals[0])}.e[0]", f"{self.mesh(originals[1])}.e[0]")
        nodes = geometry.bevel(0.01, 1, 1.0)  # edges on two objects used to fail
        self.assertEqual(len(nodes), 2)
        geometry.edit_bevel(geometry.bevel_target(nodes), 0.01, 2, 1.0)
        self.assertEqual([cmds.getAttr(n + ".segments") for n in nodes], [2, 2])

    def test_extrude_even_thickness(self):
        """Scene in meters: 0.2 m caps sit 20 cm from their planes; tilted sides continue in their own planes."""
        cylinder = self.mesh(cmds.polyCylinder(subdivisionsAxis=24)[0])
        cube = self.mesh(cmds.polyCube()[0])
        tilted = self.mesh(cmds.polyCube()[0])
        cmds.move(0.003, 0, 0, f"{tilted}.vtx[3]", f"{tilted}.vtx[5]", relative=True)  # 1 cm cube: +X side leans 16.7 degrees
        cases = {cylinder: range(24), cube: range(2), tilted: [4]}  # curved side, 90 degree bend, tilted side
        picked = [f"{cylinder}.f[0:23]", f"{cube}.f[0:1]", f"{tilted}.f[4]"]
        before = {}
        for path, faces in cases.items():
            mesh = om.MFnMesh(assets.dag(path))
            points = mesh.getPoints()
            before[path] = (mesh.numPolygons, {face: (om.MVector(points[mesh.getPolygonVertices(face)[0]]),
                                                      mesh.getPolygonNormal(face)) for face in faces})
        neighbors = {face: om.MFnMesh(assets.dag(tilted)).getPolygonNormal(face) for face in (0, 1, 2, 3)}
        cmds.select(picked)
        nodes = geometry.extrude(0.2)
        self.assertEqual([cmds.nodeType(node) for node in nodes], ["polyExtrudeFace"] * 3)
        self.assertEqual(sorted(cmds.ls(selection=True, long=True)), sorted(cmds.ls(picked, long=True)), "caps stay selected")

        def distances(path):
            mesh = om.MFnMesh(assets.dag(path))
            points = mesh.getPoints()
            return [(om.MVector(points[vertex]) - origin) * normal for face, (origin, normal) in before[path][1].items()
                    for vertex in mesh.getPolygonVertices(face)]

        for path, (count, planes) in before.items():
            self.check_vector(distances(path), [20.0] * len(distances(path)))
            mesh = om.MFnMesh(assets.dag(path))
            edges = om.MItMeshEdge(assets.dag(path))
            while not edges.isDone():
                faces = list(edges.getConnectedFaces())
                walls = [face for face in faces if face >= count]
                if len(walls) == 1 and any(face in planes for face in faces):  # cap rim
                    self.assertFalse(mesh.isEdgeSmooth(edges.index()), f"{path} cap rim edge {edges.index()} is hard")
                elif len(walls) == 2 and path == cylinder:
                    self.assertTrue(mesh.isEdgeSmooth(edges.index()), "walls stay soft along the curve")
                elif len(walls) == 1 and path == tilted:  # wall on an old side: it continues that side's plane
                    old = next(face for face in faces if face < count)
                    self.assertLess(mesh.getPolygonNormal(walls[0]).angle(neighbors[old]), 1e-4, "no kink")
                edges.next()
        self.assertEqual(geometry.bevel_target(nodes, "polyExtrudeFace"), nodes)
        geometry.edit_extrude(nodes, -0.1)
        self.check_vector(distances(tilted) + distances(cube), [-10.0] * 12)
        cmds.undo()
        self.check_vector(distances(cube), [20.0] * 8)
        geometry.edit_extrude(nodes, 0.05)  # measured after Undo, not remembered
        self.check_vector(distances(cube), [5.0] * 8)
        cmds.undo()
        cmds.undo()
        self.assertEqual(om.MFnMesh(assets.dag(cylinder)).numPolygons, before[cylinder][0])
        with self.assertRaises(ValueError):
            geometry.extrude(0.0)

    def test_diagnose_and_live_size(self):
        cube, _ = cmds.polyCube(width=2, height=4, depth=6)
        path = self.mesh(cube)
        cmds.delete(f"{cube}.f[0]")
        cmds.polyAppendVertex(append=[(0, 0, 9), (1, 0, 9), (1, 1, 9), (0.5, 1.5, 9), (0, 1, 9)])
        found = geometry.diagnose([path])
        self.assertEqual([(issue, severity, geometry.component_count(items)) for issue, severity, items in found],
                         [("N-gons", "Warning", 1), ("Open borders", "Info", 9)])
        cmds.select(found[0][2])
        self.assertEqual(len(cmds.ls(selection=True, flatten=True)), 1)
        self.assertEqual(cmds.polyEvaluate(faceComponent=True), 1)
        cube, _ = cmds.polyCube(width=2, height=4, depth=6)
        cmds.rotate(0, 90, 0, cube)
        cmds.scale(2, 1, 1, cube)
        cmds.select(cube)
        self.check_vector(geometry.live_size("Local", "cm"), (400, 400, 600))
        self.check_vector(geometry.live_size("World", "cm"), (600, 400, 400))
        cmds.select(f"{cube}.vtx[0:1]")
        self.assertAlmostEqual(geometry.live_size("World", "cm")[2], 400)
        with self.assertRaises(ValueError):
            geometry.live_size("Local", "cm")

    def test_quad_fill_holes_mirror(self):
        sides = lambda mesh: {len(cmds.polyInfo(face, faceToVertex=True)[0].split(":")[1].split())
                              for face in cmds.ls(f"{mesh}.f[*]", flatten=True)}
        cylinder = self.mesh(cmds.polyCylinder(subdivisionsAxis=24)[0])
        self.assertEqual(geometry.quad_fill([cylinder]), 2)
        self.assertEqual((cmds.polyEvaluate(cylinder, face=True), sides(cylinder)), (24 + 2 * 11, {4}))
        odd = self.mesh(cmds.polyCylinder(subdivisionsAxis=7)[0])
        geometry.quad_fill([odd])
        self.assertEqual(sides(odd), {3, 4})
        hollow = cmds.polyCylinder(subdivisionsAxis=12)[0]
        cmds.delete(f"{hollow}.f[12:13]")
        cmds.select(hollow)
        self.assertEqual(geometry.fill_holes([self.mesh(hollow)]), 2)
        self.assertEqual(sides(hollow), {4})
        self.assertEqual(geometry.diagnose([self.mesh(hollow)]), [])
        cmds.undo()
        self.assertEqual(cmds.polyEvaluate(hollow, face=True), 12)
        half = cmds.polyCube(subdivisionsX=2)[0]
        cmds.move(0.3, 0, 0, half)
        self.assertEqual(geometry.mirror([self.mesh(half)], "x", "World", "+ to -"), 1)
        box = cmds.exactWorldBoundingBox(half)
        self.assertAlmostEqual(box[0], -box[3], places=5)
        self.assertEqual(geometry.diagnose([self.mesh(half)]), [])

    def test_radial_copy_arc_and_instance(self):
        source, _ = cmds.polyCube(width=2, height=1, depth=0.2)
        cmds.move(5, 1, 0, source)
        group = geometry.copy_transform([self.mesh(source)], count=3, pivot="Origin", instance=True,
                                        radial=dict(radius=3, orientation="Keep"))
        children = cmds.listRelatives(group, children=True, fullPath=True)
        self.assertEqual(len(children), 4)
        for child, expected in zip(children, ((3, 1, 0), (0, 1, -3), (-3, 1, 0), (0, 1, 3)), strict=True):
            self.check_vector(cmds.objectCenter(child), expected)
            self.check_vector(cmds.xform(child, query=True, worldSpace=True, rotation=True), (0, 0, 0))
        self.assertEqual(len({geometry._uuid(self.mesh(child)) for child in children}), 1)
        geometry.apply_copy_patch(group, {"count": 2, ("radial", "angle"): 180, ("radial", "start"): 90})
        children = cmds.listRelatives(group, children=True, fullPath=True)
        for child, expected in zip(children, ((0, 1, -3), (-3, 1, 0), (0, 1, 3)), strict=True):
            self.check_vector(cmds.objectCenter(child), expected)
        cmds.undo()
        self.assertEqual(len(cmds.listRelatives(group, children=True)), 4)
        geometry.apply_copy_patch(group, {"mode": "Grid"})
        self.assertIsNone(geometry.copy_recipe(group)["radial"])
        geometry.apply_copy_patch(group, {"count": 5, "mode": "Radial"})
        self.assertEqual(geometry.copy_recipe(group)["count"], 5)

    def test_radial_bend_auto_fit_duplicate_bake_and_undo(self):
        board, _ = cmds.polyCube(width=2, height=1, depth=0.2, subdivisionsX=4)
        group = geometry.copy_transform([self.mesh(board)], count=7, pivot="Object", instance=True,
                                        radial=dict(bend=100, auto_fit=True, gap=0.1))
        recipe = geometry.copy_recipe(group)
        self.assertFalse(recipe["instance"])
        radius = recipe["fitted_radius"]
        self.assertEqual(len(geometry.group_copies(group)), 8)
        source = geometry._by_uuid(recipe["sources"][0])
        self.assertFalse(cmds.getAttr(source + ".visibility"))

        def radii(pattern):
            result = []
            for child in geometry.group_copies(pattern):
                mesh = om.MFnMesh(geometry._dag(self.mesh(child)))
                result.extend(math.hypot(p.x, p.z) / 100 for p in mesh.getPoints(om.MSpace.kWorld))
            return sorted(result)

        before = radii(group)
        self.assertAlmostEqual(before[0], radius - 0.1, places=5)
        self.assertAlmostEqual(before[-1], radius + 0.1, places=5)

        def joint_gap(children):
            left, right = [om.MFnMesh(geometry._dag(self.mesh(child))).getPoints(om.MSpace.kWorld)
                           for child in children[:2]]
            return min(a.distanceTo(b) for a in left for b in right) / 100

        self.assertAlmostEqual(joint_gap(geometry.group_copies(group)), 0.1, places=5)
        # Repeat on the same recipe, restore with native Undo/Redo, then verify an independent copy.
        geometry.apply_copy_patch(group, {("radial", "gap"): 0.2})
        self.assertAlmostEqual(joint_gap(geometry.group_copies(group)), 0.2, places=5)
        cmds.undo()
        self.check_vector(radii(group), before)
        cmds.redo()
        self.assertAlmostEqual(joint_gap(geometry.group_copies(group)), 0.2, places=5)
        twin = geometry.duplicate_copy_group(group)
        self.assertNotEqual(geometry.copy_recipe(twin)["sources"], recipe["sources"])
        geometry.apply_copy_patch(twin, {("radial", "bend"): 50})
        self.assertAlmostEqual(joint_gap(geometry.group_copies(twin)), 0.2, places=5)
        geometry.apply_copy_patch(twin, {("radial", "bend"): 0})
        self.assertTrue(cmds.getAttr(geometry._by_uuid(geometry.copy_recipe(twin)["sources"][0]) + ".visibility"))
        self.assertAlmostEqual(joint_gap(cmds.listRelatives(twin, children=True, fullPath=True)), 0.2, places=5)
        self.assertEqual(geometry.bake_copies(group), 8)
        self.assertFalse(cmds.objExists(source))
        self.assertEqual(len(cmds.listRelatives(group, children=True)), 8)
        cmds.undo()
        self.assertTrue(cmds.objExists(source))
        self.assertFalse(cmds.getAttr(source + ".visibility"))
        with TemporaryDirectory() as folder:
            scene = str(Path(folder) / "radial.ma")
            cmds.file(rename=scene)
            cmds.file(save=True, type="mayaAscii")
            cmds.file(scene, open=True, force=True)
            self.assertAlmostEqual(joint_gap(geometry.group_copies(group)), 0.2, places=5)

    def test_radial_world_axis_with_rotated_parent_and_moved_pattern(self):
        source, _ = cmds.polyCube(width=2, height=1, depth=0.2)
        parent = cmds.group(source)
        cmds.rotate(30, 50, 20, parent)
        cmds.move(5, 1, 0, source, worldSpace=True)
        group = geometry.copy_transform([self.mesh(source)], count=3, pivot="Origin",
                                        radial=dict(radius=3, orientation="Radial", length_axis="X"))
        children = cmds.listRelatives(group, children=True, fullPath=True)
        self.check_vector(cmds.objectCenter(children[0]), (3, 1, 0))
        self.check_vector(cmds.objectCenter(children[1]), (0, 1, -3))
        for child in children[:2]:
            center = om.MVector(*cmds.objectCenter(child))
            self.assertAlmostEqual(abs(om.MVector(*cmds.xform(child, query=True, worldSpace=True, matrix=True)[:3])
                                       * om.MVector(center.z, 0, -center.x)), 0.0, places=5)
        cmds.move(10, 0, 0, group, relative=True, worldSpace=True)
        geometry.apply_copy_patch(group, {("radial", "radius"): 4})
        self.check_vector(cmds.objectCenter(children[0]), (14, 1, 0))

    def test_radial_twist_rotates_axial_sections_and_pins_first_end(self):
        cmds.currentUnit(linear="cm")
        axis = om.MVector(1, 0, 0)
        for orientation, bend in (("Keep", 0), ("Tangent", 100)):
            with self.subTest(orientation=orientation):
                blade, _ = cmds.polyCube(width=8.49324, height=0.10171, depth=0.25897, subdivisionsX=51)
                group = geometry.copy_transform([self.mesh(blade)], count=5, space="Object",
                                                radial=dict(axis="X", start=30, radius=0.471,
                                                            orientation=orientation, bend=bend))
                recipe = geometry.copy_recipe(group)
                source = geometry._by_uuid(recipe["sources"][0])
                # Simulate a pattern saved before Twist was added.
                recipe["radial"].pop("twist")
                cmds.setAttr(f"{group}.{geometry.COPY_RECIPE}", json.dumps(recipe), type="string")

                def mesh_points():
                    children = geometry.group_copies(group)
                    assert len(children) == 6
                    return [om.MFnMesh(geometry._dag(self.mesh(child))).getPoints(om.MSpace.kWorld)
                            for child in children]

                baseline = [om.MFnMesh(geometry._dag(self.mesh(child))).getPoints(om.MSpace.kWorld)
                            for child in (geometry.group_copies(group) if bend else
                                          [source, *geometry.group_copies(group)])]
                for degrees in (30, -45):
                    geometry.apply_copy_patch(group, {("radial", "twist"): degrees, "instance": True})
                    self.assertFalse(geometry.copy_recipe(group)["instance"])
                    self.assertFalse(cmds.getAttr(source + ".visibility"))
                    for original, twisted in zip(baseline, mesh_points(), strict=True):
                        low, high = min(p.x for p in original), max(p.x for p in original)
                        for p, q in zip(original, twisted, strict=True):
                            theta = math.radians(degrees) * (p.x - low) / (high - low)
                            rotated = om.MVector(p).rotateBy(om.MQuaternion(theta, axis))
                            self.check_vector(q, (*rotated, 1.0))

                last = mesh_points()
                cmds.undo()
                self.assertEqual(geometry.copy_recipe(group)["radial"]["twist"], 30)
                cmds.redo()
                for expected, actual in zip(last, mesh_points(), strict=True):
                    for p, q in zip(expected, actual, strict=True):
                        self.check_vector(q, p)
                self.assertEqual(geometry.bake_copies(group), 6)
                self.assertFalse(cmds.objExists(source))

    def test_copy_transform(self):
        cmds.currentUnit(linear="cm")
        cube = cmds.polyCube(width=2, height=2, depth=2)[0]
        cmds.move(5, 1, 0, cube)
        copies = geometry.group_copies
        group = geometry.copy_transform([self.mesh(cube)], 3, (0, 0, 0), (0, 90, 0), 1.0, "Origin")
        self.assertEqual(len(copies(group)), 3)
        self.assertEqual(cmds.ls(selection=True, long=True), [group])  # the group stays selected for live edits
        self.assertEqual(geometry.copy_group(copies(group)[1:2]), group)  # a selected copy finds its group
        for copy, expected in zip(copies(group), ((0, 1, -5), (-5, 1, 0), (0, 1, 5))):
            self.check_vector(cmds.objectCenter(copy), expected)
        geometry.copy_transform((), 2, (0, 3, 0), (0, 0, 0), 0.5, "Bounds", justify=("Center", "Min", "Center"),
                                group=group)
        count = lambda: len(cmds.ls(type="mesh", noIntermediate=True))
        self.assertEqual(count(), 1 + 2)  # earlier copies replaced, not stacked
        again = copies(group)
        self.check_vector(cmds.exactWorldBoundingBox(again[0])[1:2], (3,))  # scaled about the bottom, lifted by 3
        self.check_vector(cmds.exactWorldBoundingBox(again[1])[1:2], (4.5,))  # step applied twice about the fixed pivot
        self.assertAlmostEqual(cmds.exactWorldBoundingBox(again[1])[4] - cmds.exactWorldBoundingBox(again[1])[1], 0.5)
        self.assertEqual(geometry.copy_recipe(group)["count"], 2)
        cmds.undo()
        self.assertEqual(count(), 1 + 3)
        self.assertEqual(geometry.copy_recipe(group)["count"], 3)  # Undo brings the recipe back with the copies
        shared = copies(geometry.copy_transform([self.mesh(cube)], 1, (1, 0, 0), instance=True))
        self.assertEqual(cmds.listRelatives(shared[0], shapes=True, fullPath=True, allParents=False)[0].rsplit("|", 1)[-1],
                         self.mesh(cube).rsplit("|", 1)[-1])
        same = geometry.copy_transform([self.mesh(cube)], 3, (0, 2, 0), (0, 90, 0), 1.0, "Origin", accumulate=False)
        for copy, expected in zip(copies(same), ((0, 3, -5), (0, 5, -5), (0, 7, -5))):  # one 90 degree turn each, offset still steps
            self.check_vector(cmds.objectCenter(copy), expected)
        self.check_vector(cmds.objectCenter(cube), (0, 1, -5))  # the source turns too: the row starts with it
        cmds.select(clear=True)  # a rebuild needs only the group, not the selection
        geometry.copy_transform((), 3, (0, 2, 0), (0, 90, 0), 1.0, "Origin", accumulate=False, group=same)
        self.check_vector(cmds.objectCenter(cube), (0, 1, -5))  # live edit: no stacked turn
        self.check_vector(cmds.objectCenter(copies(same)[0]), (0, 3, -5))
        for _ in range(3):  # rebuild, clear selection, first run
            cmds.undo()
        self.check_vector(cmds.objectCenter(cube), (5, 1, 0))  # Undo restores the source
        with self.assertRaises(ValueError):
            geometry.copy_transform([self.mesh(cube)], 0)
        ring = copies(geometry.copy_transform([self.mesh(cube)], 3, rotate=(0, 360, 0), pivot="Origin",
                                              spread_total=True, accumulate=False))  # 4 objects on a closed ring
        for copy, expected in zip(ring, ((0, 1, -5), (-5, 1, 0), (0, 1, 5))):
            self.check_vector(cmds.objectCenter(copy), expected)
        self.assertEqual(geometry.spread((0, 90, 720), 3), [0, 30, 180])  # arc ends at 90; 2 turns still a ring
        row = copies(geometry.copy_transform([self.mesh(cube)], 4, (8, 0, 0), spread_total=True))
        self.check_vector(cmds.objectCenter(row[-1]), (13, 1, 0))  # Spread: Move is where the last copy lands
        self.check_vector(cmds.objectCenter(row[0]), (7, 1, 0))
        self.assertEqual(geometry.copy_indices(4, True), [-2, -1, 1, 2])
        self.assertEqual(geometry.copy_indices(3, True), [-1, 1, 2])  # odd: the extra copy on the + side
        both = copies(geometry.copy_transform([self.mesh(cube)], 4, (100, 0, 0), spread_total=True, center=True))
        self.assertEqual([round(cmds.objectCenter(copy)[0]) for copy in both], [-45, -20, 30, 55])  # 100 wide, source (5) in the middle
        self.assertEqual(geometry.copy_recipe(cmds.listRelatives(both[0], parent=True, fullPath=True)[0])["center"], True)
        arc = copies(geometry.copy_transform([self.mesh(cube)], 2, rotate=(0, 90, 0), pivot="Origin", center=True))
        for copy, expected in zip(arc, ((0, 1, 5), (0, 1, -5))):  # -90 and +90 about the origin
            self.check_vector(cmds.objectCenter(copy), expected)
        hub = cmds.spaceLocator()[0]
        cmds.move(5, 0, 5, hub)
        with self.assertRaises(ValueError):
            geometry.copy_transform([self.mesh(cube)], 1, pivot="Last")  # no pivot object
        around = geometry.copy_transform([self.mesh(cube)], 1, rotate=(0, 180, 0), pivot="Last", target=hub)
        self.check_vector(cmds.objectCenter(copies(around)[0]), (5, 1, 10))  # half a turn about the locator
        cmds.move(5, 0, 0, hub)
        geometry.copy_transform((), 1, rotate=(0, 180, 0), pivot="Last", group=around)  # recorded pivot object, moved
        self.check_vector(cmds.objectCenter(copies(around)[0]), (5, 1, 0))
        nested = geometry.copy_transform(assets.shape_paths(copies(around)), 2, (0, 0, 20))  # copies of a copy: their own group beside it
        geometry.copy_transform((), 1, rotate=(0, 90, 0), pivot="Last", group=around)
        self.assertEqual(geometry.copy_group(copies(nested)), nested)
        self.assertEqual(len(copies(nested)), 2)  # the rebuild cleared only its own group
        self.assertEqual(geometry.bake_copies(nested), 2)
        self.assertIsNone(geometry.copy_group(copies(nested)))
        tilted = cmds.polyCube()[0]
        cmds.rotate(0, 0, 90, tilted)  # local X points along world Y
        along = copies(geometry.copy_transform([self.mesh(tilted)], 2, (1, 0, 0), (10, 0, 0), space="Object"))
        self.check_vector(cmds.xform(along[1], query=True, worldSpace=True, translation=True), (0, 2, 0))
        self.check_vector(cmds.xform(along[0], query=True, worldSpace=True, rotation=True), (10, 0, 90))  # turned about local X
        with self.assertRaises(ValueError):
            geometry.copy_transform([self.mesh(tilted)], 1, space="Local")

    def test_copy_procedural_grid_and_scatter(self):
        """Pattern group moves/rotates persist across rebuilds, copies stay locked until Bake,
        object-mode selection promotes to the group (components untouched), 3D grid and deterministic scatter work."""
        cmds.currentUnit(linear="cm")
        box = cmds.polyCube(width=2, height=2, depth=2)[0]
        cmds.move(10, 0, 0, box)
        # 2x2x2 grid = 8 items total (1 source + 7 copies)
        group = geometry.copy_transform([self.mesh(box)], translate=(4, 6, 8), grid=(2, 2, 2))
        self.assertEqual(len(geometry.group_copies(group)), 7)
        # Group pivot starts on the source bounds center; source & copies are locked inside group
        self.check_vector(cmds.xform(group, query=True, worldSpace=True, translation=True), (10, 0, 0))
        first_copy = geometry.group_copies(group)[0]
        self.assertTrue(cmds.getAttr(f"{first_copy}.translateX", lock=True))
        # Selection promotion: clicking a copy in object mode selects the pattern group
        cmds.select(first_copy, replace=True)
        self.assertTrue(geometry.promote_copy_selection())
        self.assertEqual(cmds.ls(selection=True, long=True), [group])
        # Component selection is NOT promoted so mesh editing works directly
        cmds.select(f"{first_copy}.vtx[0]", replace=True)
        self.assertFalse(geometry.promote_copy_selection())
        # Moving and rotating the pattern group persists across rebuilds
        cmds.move(25, 5, -3, group, absolute=True)
        cmds.rotate(0, 90, 0, group, absolute=True)
        geometry.copy_transform((), translate=(4, 0, 0), grid=(3, 1, 1), group=group)
        self.assertEqual(len(geometry.group_copies(group)), 2)
        self.check_vector(cmds.xform(group, query=True, worldSpace=True, translation=True), (25, 5, -3))
        # With group rotated +90 deg around Y, local +X points along world -Z
        self.check_vector(cmds.objectCenter(geometry.group_copies(group)[0]), (25, 5, -7))
        self.check_vector(cmds.objectCenter(geometry.group_copies(group)[1]), (25, 5, -11))
        # Even count + Center: 4 items sit symmetrically at -1.5, -0.5, +0.5, +1.5 around group pivot
        geometry.copy_transform((), translate=(2, 0, 0), grid=(4, 1, 1), center=True, group=group)
        all_kids = cmds.listRelatives(group, children=True, fullPath=True, type="transform")
        # Group is at (25, 5, -3) rotated +90Y -> local +X is world -Z, so Z coords center on -3
        zs = sorted(round(cmds.objectCenter(k)[2], 3) for k in all_kids)
        self.assertEqual(zs, [-6.0, -4.0, -2.0, 0.0])
        # Deterministic scatter on all axes driven by seed
        geometry.copy_transform((), translate=(2, 2, 2), grid=(2, 2, 2), jitter=(1.0, 0.5, 1.0), seed=42, group=group)
        pos_a = [tuple(cmds.objectCenter(c)) for c in geometry.group_copies(group)]
        geometry.copy_transform((), translate=(2, 2, 2), grid=(2, 2, 2), jitter=(1.0, 0.5, 1.0), seed=42, group=group)
        pos_b = [tuple(cmds.objectCenter(c)) for c in geometry.group_copies(group)]
        self.assertEqual(pos_a, pos_b)
        geometry.copy_transform((), translate=(2, 2, 2), grid=(2, 2, 2), jitter=(1.0, 0.5, 1.0), seed=99, group=group)
        pos_c = [tuple(cmds.objectCenter(c)) for c in geometry.group_copies(group)]
        self.assertNotEqual(pos_a, pos_c)
        # Bake unlocks all children and removes the recipe
        baked_count = geometry.bake_copies(group)
        self.assertEqual(baked_count, 7)
        self.assertIsNone(geometry.copy_group([group]))
        for child in cmds.listRelatives(group, children=True, fullPath=True, type="transform"):
            self.assertFalse(cmds.getAttr(f"{child}.translateX", lock=True))
        with self.assertRaises(ValueError):
            geometry.copy_transform([self.mesh(box)], grid=(1, 1, 1))

    def test_copy_surface_wrap(self):
        """Surface Wrap modes (Stick, Align, Project, Deform) conform copies to a curved cylinder with Offset."""
        cmds.currentUnit(linear="cm")
        cyl = cmds.polyCylinder(radius=10, height=20, subdivisionsAxis=32, subdivisionsHeight=4)[0]
        box = cmds.polyCube(width=1, height=1, depth=1)[0]
        cmds.move(14, 0, 0, box)
        # 1) Stick + Offset: centers land at radius 10 + 0.5 = 10.5 while keeping identity rotation
        group = geometry.copy_transform([self.mesh(box)], translate=(0, 3, 2), grid=(1, 2, 3),
                                        wrap_surface=cyl, wrap_mode="Stick", wrap_offset=0.5)
        for child in cmds.listRelatives(group, children=True, fullPath=True, type="transform"):
            cx, _, cz = cmds.objectCenter(child)
            self.assertAlmostEqual(math.hypot(cx, cz), 10.5, delta=0.15)
            self.check_vector(cmds.xform(child, query=True, worldSpace=True, rotation=True), (0, 0, 0))
        # 2) Align: centers land on surface (offset=0 -> radius ~10) and off-center copies tilt around Y to follow curvature (Auto-Up: no 90 deg flip)
        geometry.copy_transform((), translate=(0, 3, 2), grid=(1, 2, 3),
                                wrap_surface=cyl, wrap_mode="Align", wrap_offset=0.0, group=group)
        y_rots = []
        for child in cmds.listRelatives(group, children=True, fullPath=True, type="transform"):
            cx, _, cz = cmds.objectCenter(child)
            self.assertAlmostEqual(math.hypot(cx, cz), 10.0, delta=0.15)
            y_rots.append(abs(cmds.xform(child, query=True, worldSpace=True, rotation=True)[1]))
        self.assertGreater(max(y_rots), 10.0)  # copies further around Z tilt smoothly around Y
        # 3) Project: raycasts along pure -X onto cylinder wall, keeping rows strictly level in Y
        geometry.copy_transform((), translate=(0, 3, 2), grid=(1, 2, 3),
                                wrap_surface=cyl, wrap_mode="Project", wrap_offset=0.2, group=group)
        ys = sorted(round(cmds.objectCenter(c)[1], 3) for c in cmds.listRelatives(group, children=True, fullPath=True, type="transform"))
        self.assertEqual(len(set(ys)), 2)  # 2 horizontal rows: exact same Y across each row
        for child in cmds.listRelatives(group, children=True, fullPath=True, type="transform"):
            cx, _, cz = cmds.objectCenter(child)
            self.assertAlmostEqual(math.hypot(cx, cz), 10.2, delta=0.15)
        # 3b) Curve (arc-length walk): wraps 8 copies around a curved cylinder with uniform spacing (no bunching!)
        geometry.copy_transform((), translate=(0, 0, 2.5), grid=(1, 1, 8), center=True,
                                wrap_surface=cyl, wrap_mode="Curve", wrap_offset=0.0, group=group)
        pts_c = [cmds.objectCenter(c) for c in cmds.listRelatives(group, children=True, fullPath=True, type="transform")]
        # Sort by angle around cylinder axis and check every adjacent chord length is uniform (~2.49 cm for R=10, arc=2.5)
        pts_c.sort(key=lambda p: math.atan2(p[2], p[0]))
        dists = [math.hypot(b[0] - a[0], b[2] - a[2]) for a, b in zip(pts_c, pts_c[1:])]
        self.assertLess(max(dists) - min(dists), 0.15, dists)
        for d in dists:
            self.assertAlmostEqual(d, 2.5, delta=0.15)
        # 4) Deform: bends vertices onto cylinder preserving 3D thickness (~1 cm), hides clean template source
        geometry.copy_transform((), translate=(0, 3, 2), grid=(1, 2, 3), instance=True,
                                wrap_surface=cyl, wrap_mode="Deform", wrap_offset=0.0, group=group)
        deformed = geometry.group_copies(group)
        self.assertEqual(len(deformed), 6)  # all 6 slots are deformed copies; template source is hidden
        src = cmds.ls(geometry.copy_recipe(group)["sources"][0], long=True)[0]
        self.assertFalse(cmds.getAttr(src + ".visibility"))
        # Verify thickness preserved: radial span of vertices on a deformed cube is ~1.0 (not flattened to 0!)
        radii = [math.hypot(p[0], p[2]) for p in (cmds.pointPosition(f"{deformed[0]}.vtx[{i}]", w=True) for i in range(8))]
        self.assertGreater(max(radii) - min(radii), 0.7)
        # Switching back to Off unhides the clean source template
        geometry.copy_transform((), translate=(0, 3, 2), grid=(1, 2, 3), wrap_mode="Off", group=group)
        self.assertTrue(cmds.getAttr(src + ".visibility"))
        # Bake in Deform mode removes the hidden template so only the 6 deformed meshes remain
        geometry.copy_transform((), translate=(0, 3, 2), grid=(1, 2, 3),
                                wrap_surface=cyl, wrap_mode="Deform", group=group)
        self.assertEqual(geometry.bake_copies(group), 6)
        self.assertEqual(len(cmds.listRelatives(group, children=True, type="transform")), 6)
        # 5) Single plain object Wrap (count=0, no extra copies): Align + Deform + Bake
        solo = cmds.polyCube(width=1, height=1, depth=1)[0]
        cmds.move(14, 2, 0, solo)
        wgrp = geometry.copy_transform([self.mesh(solo)], count=0, wrap_surface=cyl, wrap_mode="Align", wrap_offset=0.5)
        self.assertTrue(wgrp.endswith("_wrap"))
        self.assertEqual(len(geometry.group_copies(wgrp)), 0)
        cx, _, cz = cmds.objectCenter(cmds.listRelatives(wgrp, children=True, fullPath=True, type="transform")[0])
        self.assertAlmostEqual(math.hypot(cx, cz), 10.5, delta=0.15)
        geometry.copy_transform((), count=0, wrap_surface=cyl, wrap_mode="Deform", wrap_offset=0.0, group=wgrp)
        self.assertEqual(len(geometry.group_copies(wgrp)), 1)  # 1 deformed mesh + hidden clean template
        # Switching a single-object wrap to Off restores the original mesh position and unhides it
        geometry.copy_transform((), count=0, wrap_surface=cyl, wrap_mode="Off", group=wgrp)
        self.assertEqual(len(geometry.group_copies(wgrp)), 0)
        self.assertAlmostEqual(cmds.objectCenter(cmds.listRelatives(wgrp, children=True, fullPath=True, type="transform")[0])[0], 14.0, delta=1e-3)
        geometry.copy_transform((), count=0, wrap_surface=cyl, wrap_mode="Deform", wrap_offset=0.0, group=wgrp)
        self.assertEqual(geometry.bake_copies(wgrp), 1)
        self.assertFalse(cmds.objExists(wgrp))
        self.assertEqual(len(cmds.ls(selection=True, long=True)), 1)

    def test_duplicate_copy_group_and_native_ctrl_d(self):
        """Duplicate Pattern and native Maya Ctrl+D both produce independent live patterns without touching the original."""
        cmds.currentUnit(linear="cm")
        cyl = cmds.polyCylinder(radius=10, height=20, subdivisionsAxis=32, subdivisionsHeight=4)[0]
        box = cmds.polyCube(width=1, height=1, depth=1)[0]
        cmds.move(11, 0, 0, box)
        orig = geometry.copy_transform([self.mesh(box)], translate=(0, 2, 2), grid=(1, 2, 3),
                                       wrap_surface=cyl, wrap_mode="Curve")
        # 1) Duplicate with mirror_axis='X' puts an independent live copy on the opposite (-X) side of the cylinder
        mirrored = geometry.duplicate_copy_group(orig, mirror_axis="X")
        self.assertNotEqual(geometry.copy_recipe(orig)["sources"], geometry.copy_recipe(mirrored)["sources"])
        self.assertLess(cmds.xform(mirrored, query=True, worldSpace=True, translation=True)[0], -9.0)
        # Rebuilding mirrored does NOT alter orig's count or positions
        orig_pts = [cmds.objectCenter(c) for c in cmds.listRelatives(orig, children=True, fullPath=True, type="transform")]
        geometry.copy_transform((), translate=(0, 2, 2), grid=(1, 2, 2), wrap_surface=cyl, wrap_mode="Curve", group=mirrored)
        self.assertEqual(len(geometry.group_copies(orig)), 5)
        self.assertEqual(len(geometry.group_copies(mirrored)), 3)
        self.assertEqual([cmds.objectCenter(c) for c in cmds.listRelatives(orig, children=True, fullPath=True, type="transform")], orig_pts)
        # 2) Native Maya Ctrl+D (cmds.duplicate) auto-heals source UUIDs on first rebuild
        raw_dup = "|" + cmds.duplicate(orig, returnRootsOnly=True)[0].rsplit("|", 1)[-1]
        cmds.move(0, 5, 0, raw_dup, relative=True)
        geometry.copy_transform((), translate=(0, 2, 2), grid=(1, 3, 2), wrap_surface=cyl, wrap_mode="Curve", group=raw_dup)
        self.assertNotEqual(geometry.copy_recipe(orig)["sources"], geometry.copy_recipe(raw_dup)["sources"])
        self.assertEqual(len(geometry.group_copies(orig)), 5)
        self.assertEqual(len(geometry.group_copies(raw_dup)), 5)

    def test_copy_undo_redo_sync(self):
        """Undo/Redo restores hstCopyRecipe and sync_copy_group restores exact copy transforms for both Off and Wrap."""
        cmds.currentUnit(linear="cm")
        cyl = cmds.polyCylinder(radius=10, height=20, subdivisionsAxis=32, subdivisionsHeight=4)[0]
        box = cmds.polyCube(width=1, height=1, depth=1)[0]
        cmds.move(11, 0, 0, box)
        g = geometry.copy_transform([self.mesh(box)], translate=(0, 2, 2), grid=(1, 2, 3), wrap_surface=cyl, wrap_mode="Off")
        p0 = [cmds.objectCenter(c) for c in cmds.listRelatives(g, children=True, fullPath=True, type="transform")]
        geometry.copy_transform((), translate=(0, 4, 3), grid=(1, 2, 3), wrap_surface=cyl, wrap_mode="Curve", group=g)
        p1 = [cmds.objectCenter(c) for c in cmds.listRelatives(g, children=True, fullPath=True, type="transform")]
        self.assertNotEqual(p0, p1)
        cmds.undo()
        self.assertEqual(geometry.copy_recipe(g)["wrap_mode"], "Off")
        self.assertTrue(geometry.sync_copy_group(g))
        p_undo = [cmds.objectCenter(c) for c in cmds.listRelatives(g, children=True, fullPath=True, type="transform")]
        for a, b in zip(p0, p_undo):
            self.check_vector(a, b)
        cmds.redo()
        self.assertEqual(geometry.copy_recipe(g)["wrap_mode"], "Curve")
        self.assertTrue(geometry.sync_copy_group(g))
        p_redo = [cmds.objectCenter(c) for c in cmds.listRelatives(g, children=True, fullPath=True, type="transform")]
        for a, b in zip(p1, p_redo):
            self.check_vector(a, b)

    def test_multi_group_patch(self):
        """Multi-group editing patches only changed keys/axes while keeping untouched parameters independent."""
        cmds.currentUnit(linear="cm")
        a = cmds.polyCube(width=1, height=1, depth=1)[0]
        b = cmds.polyCube(width=1, height=1, depth=1)[0]
        cmds.move(5, 0, 0, b)
        ga = geometry.copy_transform([self.mesh(a)], translate=(0, 2, 1), scale=0.5, grid=(1, 2, 3))
        gb = geometry.copy_transform([self.mesh(b)], translate=(0, 4, 1), scale=0.8, grid=(1, 3, 2))
        self.assertEqual(geometry.copy_groups([ga, gb]), [ga, gb])
        # Patch ONLY Move Z and Scale? Patch ONLY Move Z -> Move Y, Scale and Grid stay independent!
        for g in (ga, gb):
            geometry.apply_copy_patch(g, {("translate", 2): 3.0})
        ra, rb = geometry.copy_recipe(ga), geometry.copy_recipe(gb)
        self.assertEqual(ra["translate"], [0.0, 2.0, 3.0])
        self.assertEqual(rb["translate"], [0.0, 4.0, 3.0])
        self.assertEqual((ra["scale"], rb["scale"]), (0.5, 0.8))
        self.assertEqual((ra["grid"], rb["grid"]), ([1, 2, 3], [1, 3, 2]))

    def test_smart_fill_holes_concave_modes(self):
        """Fill Holes Smart, Quads and Cap modes handle concave L-shaped open borders cleanly with 0 n-gons in Smart/Quads."""
        cmds.currentUnit(linear="cm")
        # Concave 27-vertex hard-surface profile (notched base + two concave fillets + rounded arch):
        # Smart must leave 0 n-gons, isolate the bottom notch as 1 pure quad, and preserve Undo.
        profile = [
            (6.0384, 5.4806), (6.5907, 5.4806), (6.5303, 5.3282), (7.077, 5.3282),
            (7.0165, 5.4806), (7.256, 5.4806), (7.256, 5.5895), (7.2464, 5.6405),
            (7.219, 5.6846), (7.1775, 5.7158), (7.1275, 5.7298), (7.1046, 5.6844),
            (7.0926, 5.6654), (7.0772, 5.6491), (7.059, 5.6361), (7.0385, 5.6269),
            (7.0167, 5.6217), (6.9943, 5.6209), (6.4493, 5.6532), (6.4271, 5.6568),
            (6.406, 5.6647), (6.387, 5.6767), (6.3706, 5.6922), (6.3577, 5.7106),
            (6.3487, 5.7312), (6.3266, 5.8), (6.079, 5.8218),
        ]
        hs = cmds.polyCreateFacet(p=[(x, y, 0) for x, y in profile], constructionHistory=False)[0]
        hs_shape = self.mesh(hs)
        self.assertEqual(geometry.quad_fill([hs_shape], mode="Smart"), 1)
        hmesh = om.MFnMesh(geometry._dag(hs_shape))
        hsizes = [len(hmesh.getPolygonVertices(f)) for f in range(hmesh.numPolygons)]
        self.assertEqual(sum(1 for s in hsizes if s > 4), 0, hsizes)
        self.assertEqual(hsizes.count(4), 12, hsizes)
        self.assertEqual(hsizes.count(3), 1, hsizes)
        self.assertTrue(any(set(hmesh.getPolygonVertices(f)) == {1, 2, 3, 4} for f in range(hmesh.numPolygons)))
        cmds.undo()
        self.assertEqual(cmds.polyEvaluate(hs_shape, face=True), 1)
        cmds.delete(hs)
        # Build a hollow L-shaped rim (6-vertex concave loop, open top & bottom like a hard-surface plate)
        pts = [(0, 0, 0), (4, 0, 0), (4, 0, 1), (1, 0, 1), (1, 0, 3), (0, 0, 3)]
        for mode, expect_ngons in (("Smart", 0), ("Quads", 0), ("Cap", 2)):
            plate = cmds.polyCreateFacet(p=pts, constructionHistory=False)[0]
            cmds.polyExtrudeFacet(f"{plate}.f[0]", ltz=1.0, constructionHistory=False)
            caps = [f"{plate}.f[{i}]" for i in range(cmds.polyEvaluate(plate, face=True))
                    if len(cmds.polyInfo(f"{plate}.f[{i}]", faceToVertex=True)[0].split()) - 2 > 4]
            cmds.delete(caps)  # open top & bottom L-shaped concave holes (12 border edges)
            holes = geometry.fill_holes([self.mesh(plate)], mode=mode)
            self.assertEqual(holes, 2)
            ngons = sum(1 for i in range(cmds.polyEvaluate(plate, face=True))
                        if len(cmds.polyInfo(f"{plate}.f[{i}]", faceToVertex=True)[0].split()) - 2 > 4)
            self.assertEqual(ngons, expect_ngons, (mode, ngons))
            cmds.undo()
            self.assertEqual(len(geometry._border_edges(self.mesh(plate))), 12)

    def test_grid_fill_rounded_cap_and_undo(self):
        rim = (
               (1.17352, 0), (1.18757, 1.80607), (1.17352, 1.9313), (1.13679, 2.07065),
               (1.06154, 2.19355), (0.95411, 2.28959), (0.82359, 2.35068), (0.68101, 2.37163),
               (0.59191, 2.37163), (-0.59191, 2.37163), (-0.68101, 2.37163), (-0.82359, 2.35068),
               (-0.95411, 2.28959), (-1.06154, 2.19355), (-1.13679, 2.07065), (-1.17352, 1.9313),
               (-1.18757, 1.80606), (-1.18756, 0),
        )
        count = len(rim)
        transform = cmds.createNode("transform")
        points = [om.MPoint(x, y, z) for z in (0, 1) for x, y in rim]
        faces = [v for i in range(count) for v in (i, (i + 1) % count, (i + 1) % count + count, i + count)]
        faces += list(range(count, 2 * count))
        obj = om.MFnMesh().create(points, [4] * count + [count], faces, parent=assets.dag(transform).node())
        path = om.MFnDagNode(obj).fullPathName()
        cmds.rotate(-15, 35, 20, transform)
        cmds.select(f"{path}.e[{geometry._border_edges(path)[0]}]")
        selected = cmds.ls(selection=True, long=True)
        original = [tuple(point) for point in om.MFnMesh(assets.dag(path)).getPoints()]
        self.assertEqual(geometry.fill_holes([path], "Grid"), 1)
        mesh = om.MFnMesh(assets.dag(path))
        self.assertEqual(mesh.numVertices, 2 * count)
        self.assertEqual(mesh.numPolygons, count + 1 + 9)
        self.assertFalse(geometry._border_edges(path))
        self.assertEqual(sorted(mesh.polygonVertexCount(i) for i in range(count + 1, mesh.numPolygons)),
                         [3, 3] + [4] * 7)
        self.assertIn({0, 1, count - 2, count - 1},
                      [set(mesh.getPolygonVertices(i)) for i in range(count + 1, mesh.numPolygons)])
        filled = [tuple(point) for point in mesh.getPoints()]
        self.assertEqual(filled, original)

        def area(loop, positions):
            return sum(positions[a][0] * positions[b][1] - positions[b][0] * positions[a][1]
                       for a, b in zip(loop, loop[1:] + loop[:1], strict=True)) / 2

        border_area = area(list(range(count)), filled)
        cells = [area(list(mesh.getPolygonVertices(i)), filled) for i in range(count + 1, mesh.numPolygons)]
        self.assertTrue(all(cell * border_area < 0 for cell in cells))
        self.assertAlmostEqual(sum(cells), -border_area, places=5)
        edges = om.MItMeshEdge(assets.dag(path))
        horizontal = 0
        while not edges.isDone():
            cap_faces = sum(face >= count + 1 for face in edges.getConnectedFaces())
            if cap_faces:
                self.assertEqual(mesh.isEdgeSmooth(edges.index()), cap_faces == 2)
            if cap_faces == 2:
                a, b = (filled[edges.vertexId(i)] for i in (0, 1))
                horizontal += abs(a[1] - b[1]) < 1e-4
            edges.next()
        self.assertEqual(horizontal, 6)
        self.assertEqual(cmds.ls(selection=True, long=True), selected)
        cmds.undo()
        self.assertEqual(len(geometry._border_edges(path)), count)
        self.assertEqual(cmds.polyEvaluate(path, vertex=True), 2 * count)

    def test_grid_fill_rectangular_patch_keeps_selection(self):
        cube = cmds.polyCube(subdivisionsX=3, subdivisionsZ=3)[0]
        path = self.mesh(cube)
        mesh = om.MFnMesh(assets.dag(path))
        cmds.delete([f"{path}.f[{i}]" for i in range(mesh.numPolygons)
                     if mesh.getPolygonNormal(i).y > 0.9])
        initial_vertices = cmds.polyEvaluate(path, vertex=True)
        border = geometry._border_edges(path)
        cmds.select(f"{path}.e[{border[0]}]")
        selected = cmds.ls(selection=True, long=True)
        self.assertEqual(geometry.fill_holes([path], "Grid"), 1)
        self.assertEqual(cmds.polyEvaluate(path, vertex=True), initial_vertices + 4)
        self.assertFalse(geometry._border_edges(path))
        self.assertEqual(cmds.ls(selection=True, long=True), selected)

    def test_surface_snap_keeps_rotated_target_axis_and_selection(self):
        target = cmds.polyCube(width=0.6, height=0.2, depth=0.2)[0]
        group = cmds.group(target)
        moving = cmds.polyCreateFacet(p=[(3, 13, 14), (-4, 7, 2), (1, -5, -2)])[0]
        cmds.parent(moving, group)
        cmds.rotate(15, 31, 27, group)
        cmds.move(0.2, -0.1, 0.3, group)
        cmds.select(target)
        reference = geometry.surface_snap_target()
        path = self.mesh(moving)
        mesh = om.MFnMesh(assets.dag(path))
        original = [tuple(p) for p in mesh.getPoints()]
        cmds.select(f"{path}.vtx[0:1]")
        picked = cmds.ls(selection=True, long=True)
        plan = geometry.plan_surface_snap(reference)
        self.assertEqual(plan.axis, "X")
        self.assertEqual([tuple(p) for p in mesh.getPoints()], original)
        soft = cmds.softSelect(query=True, softSelectEnabled=True)
        cmds.softSelect(softSelectEnabled=True)
        try:
            self.assertEqual(geometry.apply_surface_snap(reference, "Auto", plan), 2)
            expected = [(3, 10, 10), (-4, 10, 2)]
            points = [tuple(p) for p in mesh.getPoints()]
            for point, target_position in zip(points[:2], expected, strict=True):
                self.check_vector(point[:3], target_position)
            self.assertEqual(points[2], original[2])
            self.assertEqual(cmds.ls(selection=True, long=True), picked)
            cmds.undo()
            self.assertEqual([tuple(p) for p in mesh.getPoints()], original)
        finally:
            cmds.softSelect(softSelectEnabled=soft)

    def test_surface_snap_face_scope_and_missing_section(self):
        target = cmds.polyCube(width=0.6, height=0.2, depth=0.2)[0]
        shape = self.mesh(target)
        mesh = om.MFnMesh(assets.dag(shape))
        face = next(i for i in range(mesh.numPolygons) if mesh.getPolygonNormal(i).y > 0.9)
        cmds.select(f"{shape}.f[{face}]")
        reference = geometry.surface_snap_target()
        moving = cmds.polyCreateFacet(p=[(3, 1, 8), (50, 5, 2), (1, -5, -2)])[0]
        cmds.select(f"{moving}.vtx[0]")
        plan = geometry.plan_surface_snap(reference, "X")
        self.check_vector(tuple(plan.positions[0])[:3], (3, 10, 8))
        cmds.select(f"{moving}.vtx[0:1]")
        with self.assertRaisesRegex(ValueError, "1 vertex misses"):
            geometry.plan_surface_snap(reference, "X")
        cmds.select(f"{moving}.vtx[0]")
        cmds.move(0, 0.1, 0, target, relative=True)
        with self.assertRaisesRegex(ValueError, "changed"):
            geometry.apply_surface_snap(reference, "X", plan)
        self.check_vector(cmds.pointPosition(f"{moving}.vtx[0]", world=True), (0.03, 0.01, 0.08))
        cmds.select(target)
        reference = geometry.surface_snap_target()
        center = f"{moving}.vtx[2]"
        cmds.move(0, 0.1, 0, center, absolute=True, worldSpace=True)
        cmds.select(center)
        with self.assertRaisesRegex(ValueError, "equally close"):
            geometry.plan_surface_snap(reference, "X")

    def test_surface_snap_prefers_shared_corner_for_adjacent_tie(self):
        import numpy as np

        axis = np.array((1, 0, 0))
        source = np.array((0, 1, 1))
        triangles = np.array([((-1, 0, 0), (1, 0, 0), (0, 0, 2)),
                              ((-1, 0, 0), (1, 0, 0), (0, 2, 0))])
        point = geometry._section_destination(source, axis, triangles, triangles @ axis)
        self.check_vector(point.tolist(), (0, 0, 0))

    def test_edge_snap_axes_multi_vertex_weld_and_guards(self):
        # 1. All three world axes (X, Y, Z) across separate meshes, with Soft Select and Undo.
        for axis, target_pts, src_pt, expected in (
            ("X", [(2, -2, 0), (5, -2, 0), (5, 2, 0), (3, 2, 0)], (0, 0, 0), (2.5, 0, 0)),
            ("Y", [(0, 2, -2), (0, 5, -2), (0, 5, 2), (0, 3, 2)], (0, 0, 0), (0, 2.5, 0)),
            ("Z", [(-2, 0, 2), (-2, 0, 5), (2, 0, 5), (2, 0, 3)], (0, 0, 0), (0, 0, 2.5)),
        ):
            cmds.file(new=True, force=True)
            cmds.currentUnit(linear="cm")
            ref = cmds.polyCreateFacet(p=target_pts)[0]
            src = cmds.polyCreateFacet(p=[src_pt, (src_pt[0] - 1, src_pt[1] - 1, src_pt[2] - 1),
                                          (src_pt[0] - 1, src_pt[1] + 1, src_pt[2] + 1)])[0]
            cmds.select(f"{ref}.e[3]")
            target = geometry.edge_snap_target()
            vtx = f"{self.mesh(src)}.vtx[0]"
            cmds.select(vtx)
            picked = cmds.ls(selection=True, long=True)
            plan = geometry.plan_edge_snap(target, axis, weld=False)
            self.check_vector(tuple(plan.positions[0])[:3], expected)
            soft = cmds.softSelect(query=True, softSelectEnabled=True)
            cmds.softSelect(softSelectEnabled=True)
            try:
                self.assertEqual(geometry.apply_edge_snap(target, axis, plan, weld=False), 1)
                self.check_vector(cmds.pointPosition(vtx, world=True), expected)
                self.assertEqual(cmds.ls(selection=True, long=True), picked)
                cmds.undo()
                self.check_vector(cmds.pointPosition(vtx, world=True), src_pt)
            finally:
                cmds.softSelect(softSelectEnabled=soft)
            # Weld across separate meshes must be refused.
            with self.assertRaisesRegex(ValueError, "one mesh"):
                geometry.plan_edge_snap(target, axis, weld=True)

        # 2. Multiple vertices onto one edge + endpoint weld in a single mesh, plus 1-step Undo.
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        ref = cmds.polyCreateFacet(p=[(2, -2, 0), (6, -2, 0), (6, 2, 0), (4, 2, 0)])[0]
        # Three moving vertices at y = -1, y = 1 (interior of e[3]) and y = 2 (endpoint (4, 2, 0)).
        src = cmds.polyCreateFacet(p=[(0, -1, 0), (0, 1, 0), (0, 2, 0), (-1, 0, 0)])[0]
        mesh = cmds.polyUnite(ref, src, constructionHistory=False)[0]
        shape = self.mesh(mesh)
        before_verts = cmds.polyEvaluate(shape, vertex=True)
        before_faces = cmds.polyEvaluate(shape, face=True)
        before_pts = [cmds.pointPosition(f"{shape}.vtx[{i}]", world=True) for i in range(before_verts)]
        cmds.select(f"{shape}.e[3]")
        target = geometry.edge_snap_target()
        cmds.select(f"{shape}.vtx[4:6]")
        plan = geometry.plan_edge_snap(target, "X", weld=True)
        self.check_vector(tuple(plan.positions[4])[:3], (2.5, -1, 0))
        self.check_vector(tuple(plan.positions[5])[:3], (3.5, 1, 0))
        self.check_vector(tuple(plan.positions[6])[:3], (4.0, 2, 0))
        self.assertEqual(geometry.apply_edge_snap(target, "X", plan, weld=True), 3)
        # 2 interior splits (+2) minus 3 merged pairs (-3) = before_verts - 1; face count unchanged.
        self.assertEqual(cmds.polyEvaluate(shape, vertex=True), before_verts - 1)
        self.assertEqual(cmds.polyEvaluate(shape, face=True), before_faces)
        positions = [cmds.pointPosition(v, world=True) for v in cmds.ls(f"{shape}.vtx[*]", flatten=True)]
        for expected in ((2.5, -1, 0), (3.5, 1, 0), (4.0, 2, 0)):
            matches = sum(all(abs(a - b) < 1e-5 for a, b in zip(p, expected)) for p in positions)
            self.assertEqual(matches, 1, (expected, positions))
        cmds.undo()
        self.assertEqual(cmds.polyEvaluate(shape, vertex=True), before_verts)
        for i, pt in enumerate(before_pts):
            self.check_vector(cmds.pointPosition(f"{shape}.vtx[{i}]", world=True), pt)

        # 3. Profile projection at different Z depth (works without Weld, refused with Weld), real miss, parallel, tie.
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        ref = cmds.polyCreateFacet(p=[(2, -2, 0), (5, -2, 0), (5, 2, 0), (3, 2, 0)])[0]
        src = cmds.polyCreateFacet(p=[(0, 0, 0.5), (0, 5, 0.5), (1, 0, 0)])[0]
        cmds.select(f"{ref}.e[3]")
        target = geometry.edge_snap_target()
        # Different Z depth (0.5 vs 0) aligns by XY profile when Weld is off, preserving Y=0 and Z=0.5.
        cmds.select(f"{src}.vtx[0]")
        prof = geometry.plan_edge_snap(target, "X", weld=False)
        self.check_vector(tuple(prof.positions[0])[:3], (2.5, 0, 0.5))
        # Outside Y range (y=5 vs [-2, 2]) still misses.
        cmds.select(f"{src}.vtx[1]")
        with self.assertRaisesRegex(ValueError, "misses the target edges"):
            geometry.plan_edge_snap(target, "X", weld=False)
        # Parallel target edge along move axis (e[0] runs along X at y=-2, z=0).
        cmds.select(f"{ref}.e[0]")
        parallel_target = geometry.edge_snap_target()
        cmds.move(0, -2, 0, f"{src}.vtx[1]", absolute=True, worldSpace=True)
        cmds.select(f"{src}.vtx[1]")
        with self.assertRaisesRegex(ValueError, "runs along the move axis"):
            geometry.plan_edge_snap(parallel_target, "X")
        # Duplicate weld destination and 3D depth guard with Weld on same mesh.
        mesh = cmds.polyUnite(ref, src, constructionHistory=False)[0]
        cmds.move(0, 0, 0.5, f"{mesh}.vtx[4]", absolute=True, worldSpace=True)
        cmds.move(0, 0, 0, f"{mesh}.vtx[5]", absolute=True, worldSpace=True)
        cmds.move(1, 0, 0, f"{mesh}.vtx[6]", absolute=True, worldSpace=True)
        cmds.select(f"{mesh}.e[3]")
        same_target = geometry.edge_snap_target()
        cmds.select(f"{mesh}.vtx[4]")
        with self.assertRaisesRegex(ValueError, "misses the target edges in 3D"):
            geometry.plan_edge_snap(same_target, "X", weld=True)
        cmds.select(f"{mesh}.vtx[5:6]")
        with self.assertRaisesRegex(ValueError, "Multiple vertices would weld to one point"):
            geometry.plan_edge_snap(same_target, "X", weld=True)
        # Fixed target vertex selected.
        cmds.select(f"{mesh}.vtx[0]")
        with self.assertRaisesRegex(ValueError, "Deselect the fixed target vertices"):
            geometry.plan_edge_snap(same_target, "X")
        # Stale preview after moving target.
        cmds.select(f"{mesh}.vtx[5]")
        stale = geometry.plan_edge_snap(same_target, "X", weld=False)
        cmds.move(0.5, 0, 0, f"{mesh}.vtx[0]", relative=True, worldSpace=True)
        with self.assertRaisesRegex(ValueError, "changed"):
            geometry.apply_edge_snap(same_target, "X", stale, weld=False)
        # Equal-distance tie between two target edges.
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        wall_a = cmds.polyCreateFacet(p=[(-2, -2, 0), (-2, 2, 0), (-3, 2, 0), (-3, -2, 0)])[0]
        wall_b = cmds.polyCreateFacet(p=[(2, -2, 0), (2, 2, 0), (3, 2, 0), (3, -2, 0)])[0]
        walls = cmds.polyUnite(wall_a, wall_b, constructionHistory=False)[0]
        probe = cmds.polyCreateFacet(p=[(0, 0, 0), (0, 1, 1), (1, 1, 1)])[0]
        cmds.select(f"{walls}.e[0]", f"{walls}.e[4]")
        tie_target = geometry.edge_snap_target()
        cmds.select(f"{probe}.vtx[0]")
        with self.assertRaisesRegex(ValueError, "equally close"):
            geometry.plan_edge_snap(tie_target, "X")

    def test_snap_target_autodetect_line_chain_and_plane(self):
        # 1. Object / faces -> SurfaceSnapTarget; edges -> EdgeSnapTarget.
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        plane = cmds.polyPlane(width=4, height=4, subdivisionsX=2, subdivisionsY=2)[0]
        cmds.select(plane)
        self.assertIsInstance(geometry.snap_target(), geometry.SurfaceSnapTarget)
        cmds.select(f"{plane}.f[0]")
        self.assertIsInstance(geometry.snap_target(), geometry.SurfaceSnapTarget)
        cmds.select(f"{plane}.e[0]")
        edge_t = geometry.snap_target()
        self.assertIsInstance(edge_t, geometry.EdgeSnapTarget)
        self.assertFalse(edge_t.virtual)

        # 2. 2 adjacent vertices -> real EdgeSnapTarget (1 edge); 3+ non-collinear vertices -> PlaneSnapTarget.
        cmds.select(f"{plane}.vtx[0:1]")
        adj_t = geometry.snap_target()
        self.assertIsInstance(adj_t, geometry.EdgeSnapTarget)
        self.assertFalse(adj_t.virtual)
        self.assertEqual(len(adj_t.edges), 1)
        # 4 vertices forming a U-shape of 3 edges on a flat plane must become PlaneSnapTarget, not Edge.
        cmds.select(f"{plane}.vtx[0]", f"{plane}.vtx[1]", f"{plane}.vtx[3]", f"{plane}.vtx[4]")
        self.assertIsInstance(geometry.snap_target(), geometry.PlaneSnapTarget)

        # 3. 2 disconnected vertices -> virtual Line EdgeSnapTarget (Weld refused, Auto picks X).
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        ref = cmds.polyCreateFacet(p=[(2, -2, 0), (5, -2, 0), (5, 2, 0), (3, 2, 0)])[0]
        src = cmds.polyCreateFacet(p=[(0, 0, 0), (-1, 0, 0), (0, 1, 0)])[0]
        # vtx[0]=(2,-2,0) and vtx[2]=(5,2,0) are opposite corners (not connected by an edge): midpoint at y=0 is (3.5, 0, 0).
        cmds.select(f"{ref}.vtx[0]", f"{ref}.vtx[2]")
        line_t = geometry.snap_target()
        self.assertIsInstance(line_t, geometry.EdgeSnapTarget)
        self.assertTrue(line_t.virtual)
        cmds.select(f"{src}.vtx[0]")
        with self.assertRaisesRegex(ValueError, "real target edges"):
            geometry.plan_edge_snap(line_t, "X", weld=True)
        plan = geometry.plan_edge_snap(line_t, "Auto", weld=False)
        self.assertEqual(plan.axis, "X")
        self.check_vector(tuple(plan.positions[0])[:3], (3.5, 0, 0))
        self.assertEqual(geometry.apply_edge_snap(line_t, "Auto", plan, weld=False), 1)
        self.check_vector(cmds.pointPosition(f"{src}.vtx[0]", world=True), (3.5, 0, 0))
        cmds.undo()
        self.check_vector(cmds.pointPosition(f"{src}.vtx[0]", world=True), (0, 0, 0))

        # 4. 4 corner vertices (steep ramp mostly facing X) -> PlaneSnapTarget: Auto picks X, Normal/X/Y/Z work + Undo.
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        # Steep slanted quad: top at x=4, y=4; bottom at x=3, y=0 (normal mostly along X -> Auto picks X).
        ramp = cmds.polyCreateFacet(p=[(3, 0, -2), (3, 0, 2), (4, 4, 2), (4, 4, -2)])[0]
        probe = cmds.polyCreateFacet(p=[(0, 2, 0), (1, 1, 1), (-1, 0, 0)])[0]
        cmds.select(f"{ramp}.vtx[0:3]")
        plane_t = geometry.snap_target()
        self.assertIsInstance(plane_t, geometry.PlaneSnapTarget)
        cmds.select(f"{probe}.vtx[0]")
        # Auto picks X (dominant normal component): (0,2,0) -> (3.5, 2, 0), Y stays untouched!
        p_auto = geometry.plan_plane_snap(plane_t, "Auto")
        self.assertEqual(p_auto.axis, "X")
        self.check_vector(tuple(p_auto.positions[0])[:3], (3.5, 2, 0))
        # Normal projects orthogonally (changes both X and Y).
        p_norm = geometry.plan_plane_snap(plane_t, "Normal")
        self.assertEqual(p_norm.axis, "Normal")
        self.assertNotAlmostEqual(p_norm.positions[0].y, 2.0, places=3)
        # Along world Z: plane is parallel to Z -> refused.
        with self.assertRaisesRegex(ValueError, "parallel"):
            geometry.plan_plane_snap(plane_t, "Z")
        self.assertEqual(geometry.apply_plane_snap(plane_t, "Auto", p_auto), 1)
        self.check_vector(cmds.pointPosition(f"{probe}.vtx[0]", world=True), (3.5, 2, 0))
        cmds.undo()
        self.check_vector(cmds.pointPosition(f"{probe}.vtx[0]", world=True), (0, 2, 0))

    def test_match_angle_edge_line_face_plane_and_group(self):
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        # Reference slope tilted -7.5 deg around Z (runs along X, slopes down toward +X).
        slope = cmds.polyCube(width=4, height=0.5, depth=1)[0]
        cmds.rotate(0, 0, -7.5, slope)
        tube = cmds.polyCylinder(radius=0.3, height=4, axis=(1, 0, 0))[0]
        grp = cmds.group(tube)
        cmds.rotate(12, 0, 0, grp)  # inside a rotated parent group

        # 1. Edge target -> Auto aligns tube's X axis to the -7.5 deg slope.
        edge_idx = next(i for i in range(cmds.polyEvaluate(slope, edge=True))
                        if abs((geometry._edge_points(self.mesh(slope), i)[1][1]
                                - geometry._edge_points(self.mesh(slope), i)[1][0]).x) > 2.0)
        cmds.select(f"{slope}.e[{edge_idx}]")
        t_edge = geometry.angle_target()
        self.assertEqual(t_edge.kind, "Edge")
        self.assertAlmostEqual(t_edge.tilt, 7.5, places=3)
        cmds.select(tube)
        count, turned = geometry.match_angle([tube], t_edge, "Auto")
        self.assertEqual(count, 1)
        self.assertAlmostEqual(turned, 7.5, places=3)
        x_after = (om.MVector(1, 0, 0) * geometry._dag(tube).inclusiveMatrix()).normal()
        self.assertAlmostEqual(abs(x_after * t_edge.vector), 1.0, places=5)
        cmds.undo()
        x_undone = (om.MVector(1, 0, 0) * geometry._dag(tube).inclusiveMatrix()).normal()
        self.assertAlmostEqual(abs(x_undone.x), 1.0, places=5)

        # 2. 2-vertex line target -> identical result.
        a, b = geometry._edge_points(self.mesh(slope), edge_idx)[0]
        cmds.select(f"{slope}.vtx[{a}]", f"{slope}.vtx[{b}]")
        t_line = geometry.angle_target()
        self.assertEqual(t_line.kind, "Line")
        self.assertAlmostEqual(t_line.tilt, 7.5, places=3)
        geometry.match_angle([tube], t_line, "X")
        x_after = (om.MVector(1, 0, 0) * geometry._dag(tube).inclusiveMatrix()).normal()
        self.assertAlmostEqual(abs(x_after * t_line.vector), 1.0, places=5)
        cmds.undo()

        # 3. Top face target -> Auto aligns tube's Y axis to face normal (so tube's X is parallel to slope!).
        mesh = om.MFnMesh(geometry._dag(self.mesh(slope)))
        top_face = next(f for f in range(mesh.numPolygons) if mesh.getPolygonNormal(f, om.MSpace.kWorld).y > 0.9)
        cmds.select(f"{slope}.f[{top_face}]")
        t_face = geometry.angle_target()
        self.assertEqual(t_face.kind, "Face")
        self.assertAlmostEqual(t_face.tilt, 7.5, places=3)
        geometry.match_angle([tube], t_face, "Auto")
        y_after = (om.MVector(0, 1, 0) * geometry._dag(tube).inclusiveMatrix()).normal()
        self.assertAlmostEqual(abs(y_after * t_face.vector), 1.0, places=5)
        cmds.undo()

        # 4. 3+ vertex plane target -> same normal alignment.
        verts = list(mesh.getPolygonVertices(top_face))
        cmds.select([f"{slope}.vtx[{v}]" for v in verts])
        t_plane = geometry.angle_target()
        self.assertEqual(t_plane.kind, "Plane")
        self.assertAlmostEqual(t_plane.tilt, 7.5, places=3)
        geometry.match_angle([tube], t_plane, "Auto")
        y_after = (om.MVector(0, 1, 0) * geometry._dag(tube).inclusiveMatrix()).normal()
        self.assertAlmostEqual(abs(y_after * t_plane.vector), 1.0, places=5)
        cmds.undo()

    def test_component_scope(self):
        """Selected components limit edge and face actions; whole objects stay whole; the selection is kept."""
        first = cmds.polyCylinder(subdivisionsAxis=8)[0]
        second = cmds.polyCylinder(subdivisionsAxis=8)[0]
        for node in (first, second):
            cmds.polySoftEdge(node, angle=0, constructionHistory=False)
        shape = self.mesh(first)
        smooth = lambda: [i for i in range(cmds.polyEvaluate(shape, edge=True)) if om.MFnMesh(geometry._dag(shape)).isEdgeSmooth(i)]
        cmds.select(first + ".e[0]")
        picked = cmds.ls(selection=True)
        assets.batch(assets.selection(), "Soften")
        self.assertEqual(smooth(), [0])
        self.assertEqual(cmds.ls(selection=True), picked)
        cmds.select(first, second)
        assets.batch(assets.selection(), "Soften")  # several objects in one call used to fail
        self.assertEqual(len(smooth()), cmds.polyEvaluate(shape, edge=True))
        self.assertEqual(cmds.ls(selection=True), [first, second])
        cmds.polyCrease(shape + ".e[16]", value=5)  # cap edge, outside the selection below
        cmds.select(first + ".e[8]")  # one sharp side-to-cap edge
        self.assertEqual(geometry.crease_by_angle(assets.selection(), 30), 1)
        self.assertAlmostEqual(cmds.polyCrease(shape + ".e[16]", query=True, value=True)[0], 5)
        faces = cmds.polyEvaluate(shape, face=True)
        cmds.select(first + ".f[8]")  # one 8-sided cap
        self.assertEqual(geometry.quad_fill(assets.selection()), 1)
        self.assertEqual(cmds.polyEvaluate(shape, face=True), faces + 2)
        cmds.polyNormalPerVertex(shape, freezeNormal=True)
        cmds.select(first + ".vtx[0]")
        assets.batch(assets.selection(), "Unlock Normals")  # used to unlock the whole mesh
        self.assertEqual(assets.locked_vertices(shape), set(range(cmds.polyEvaluate(shape, vertex=True))) - {0})

    def test_fill_and_fix_scope(self):
        """Fill Holes and Fix act on what the selected components touch; a whole selected mesh is done whole."""
        def hollow():
            node = cmds.polyCylinder(subdivisionsAxis=12, subdivisionsHeight=2)[0]
            cmds.delete(f"{node}.f[24:25]")  # both caps: two 12-edge holes; side rows touch one rim each
            return node

        def fill(*selection):
            cmds.select(*selection, replace=True)
            return geometry.fill_holes(assets.selection())

        for picked, holes in ((lambda n: [n], 2), (lambda n: [n + ".e[0]"], 1), (lambda n: [n + ".vtx[0]"], 1),
                              (lambda n: [n + ".f[0]"], 1), (lambda n: [n + ".e[12]"], 0)):  # e[12]: middle ring
            cmds.file(new=True, force=True)
            node = hollow()
            self.assertEqual(fill(*picked(node)), holes, picked(node))
        cmds.file(new=True, force=True)
        whole, edge = hollow(), hollow()
        self.assertEqual(fill(whole, edge + ".e[0]"), 3, "a whole object next to components on another mesh")

        def fix(*selection):
            cmds.select(*selection, replace=True)
            return geometry.fix_issues(assets.selection(), geometry.FIXABLE)

        cmds.file(new=True, force=True)
        cylinder = cmds.polyCylinder(subdivisionsAxis=12)[0]  # f[12], f[13]: 12-gon caps
        for picked, ngons in (([cylinder + ".f[0]"], 0), ([cylinder + ".f[12]"], 1), ([cylinder + ".e[0]"], 1),
                              ([cylinder], 2)):
            self.assertEqual(fix(*picked)["N-gons"], ngons, picked)
            cmds.undo()
        cube = cmds.polyCube()[0]
        cmds.move(*cmds.pointPosition(f"{cube}.vtx[0]"), f"{cube}.vtx[1]", absolute=True)  # zero edge e[0]
        cmds.move(*cmds.pointPosition(f"{cube}.vtx[6]"), f"{cube}.vtx[7]", absolute=True)  # zero edge on the far side
        self.assertEqual(fix(cube + ".e[0]")["Zero-length edges"], 1)
        self.assertEqual(len(geometry._short_edges(self.mesh(cube))), 1, "the unselected zero edge must stay")
        cmds.undo()
        self.assertEqual(fix(cube + ".f[1]")["Zero-length edges"], 0, "face away from both zero edges")
        self.assertEqual(fix(cube)["Zero-length edges"], 2)
        cmds.undo()
        cmds.select(cylinder + ".f[12]", cube + ".e[0]", replace=True)  # n-gon cap and a zero edge in one Fix
        self.assertEqual(geometry.fix_issues(assets.selection(), geometry.FIXABLE), {"N-gons": 1, "Zero-length edges": 1})

    def test_selection_frame(self):
        """Pivot to Selection: center of the extents; Y the thin axis (loop direction, face normal); X the longest."""
        bar = cmds.polyCube(width=10, height=1, depth=2)[0]
        shape = self.mesh(bar)
        side = [f for f in range(6) if om.MFnMesh(geometry._dag(shape)).getPolygonNormal(f).x > 0.99]
        loop = cmds.polyListComponentConversion(f"{shape}.f[{side[0]}]", toEdge=True)
        cmds.select(loop, replace=True)  # ring of edges around the bar's +X end
        center, (x, y, z) = geometry.selection_frame()
        self.check_vector(center, (5, 0, 0))
        self.check_vector(y, (1, 0, 0))  # along the bar, pointing the world's way
        self.check_vector(x, (0, 0, 1))  # longest side of the end: depth 2
        cmds.select(f"{shape}.f[1]", replace=True)  # top face
        center, (x, y, z) = geometry.selection_frame()
        self.check_vector(center, (0, 0.5, 0))
        self.check_vector(y, (0, 1, 0))  # normal side up
        self.assertAlmostEqual(abs(x.x), 1, places=5)
        cmds.select(f"{shape}.e[0]", replace=True)  # one straight edge
        center, (x, y, z) = geometry.selection_frame()
        self.assertAlmostEqual(abs(x * y) + abs(y * z) + abs(x * z), 0, places=5)
        cmds.select(bar, replace=True)
        with self.assertRaises(ValueError):
            geometry.selection_frame()

    def test_narrow_strip_in_rotated_profile(self):
        inner = [(-2, -2), (-2, 1), (-1, 2), (1, 2), (2, 1), (2, -2)]
        outer = [(-3, -2), (-3, 1.5), (-1.5, 3), (1.5, 3), (3, 1.5), (3, -2)]
        count = len(inner)
        points = [om.MPoint(x, y, 0) for x, y in inner] + [om.MPoint(x, y, 2) for x, y in outer]
        faces = [index for i in range(count - 1) for index in (i, i + 1, count + i + 1, count + i)]
        transform = cmds.createNode("transform")
        obj = om.MFnMesh().create(points, [4] * (count - 1), faces, parent=assets.dag(transform).node())
        path = om.MFnDagNode(obj).fullPathName()
        cmds.rotate(20, 65, 15, transform)
        dag = assets.dag(path)
        mesh = om.MFnMesh(dag)
        before = mesh.getPoints()
        before_world = mesh.getPoints(om.MSpace.kWorld)
        cmds.select(f"{path}.vtx[{count}:{2 * count - 1}]")
        target = geometry.strip_target()
        cmds.select(f"{path}.vtx[0:{count - 1}]")
        selection = cmds.ls(selection=True, long=True)
        self.assertEqual(geometry.narrow_strip(target, 50), count)
        moved = mesh.getPoints()
        for i, ((x, y), (tx, ty)) in enumerate(zip(inner, outer, strict=True)):
            self.check_vector(tuple(moved[i])[:3], ((x + tx) / 2, (y + ty) / 2, 0))
            self.assertEqual(moved[count + i], before[count + i])
            self.assertAlmostEqual(moved[i].x, -moved[count - 1 - i].x, places=5)
        self.assertGreater(abs(mesh.getPoints(om.MSpace.kWorld)[0].z - before_world[0].z), 0.1)
        self.assertEqual(cmds.ls(selection=True, long=True), selection)
        cmds.undo()
        self.assertEqual(list(mesh.getPoints()), list(before))
        cmds.redo()
        self.assertEqual(list(mesh.getPoints()), list(moved))
        cmds.select(f"{path}.vtx[0:{count}]")
        with self.assertRaisesRegex(ValueError, "other row"):
            geometry.narrow_strip(target, 50)
        self.assertEqual(list(mesh.getPoints()), list(moved))

        cmds.undo()  # restore selection
        cmds.undo()
        expected = dict(zip(range(count), range(count, 2 * count), strict=True))
        edge_ids = [i for i in range(mesh.numEdges) if max(mesh.getEdgeVertices(i)) < count]
        for selection in ([f"{path}.vtx[0:{count - 1}]"],
                          [f"{path}.e[{i}]" for i in edge_ids], [f"{path}.f[*]"], [transform]):
            with self.subTest(selection=selection):
                cmds.select(selection)
                rows, = geometry.strip_rows()
                if rows.pairs != expected:
                    rows = rows.swapped()
                self.assertEqual(rows.pairs, expected)
                draft = geometry.plan_strip(rows)
                self.assertEqual(list(mesh.getPoints()), list(before))
                for i, point in draft.positions(50).items():
                    self.check_vector(tuple(point)[:3], tuple(moved[i] * dag.inclusiveMatrix())[:3])

    def test_manual_strip_omits_cap_diagonals(self):
        transform = cmds.createNode("transform")
        corners = ((-2, 0), (0, 2), (2, 0), (-3, 0), (0, 3), (3, 0))
        points = [om.MPoint(x, y, 0) for x, y in corners]
        faces = (0, 1, 4, 3, 1, 2, 5, 4, 1, 0, 2, 3, 4, 5)
        obj = om.MFnMesh().create(points, [4, 4, 3, 3], faces, parent=assets.dag(transform).node())
        path = om.MFnDagNode(obj).fullPathName()
        mesh = om.MFnMesh(assets.dag(path))
        cmds.select(f"{path}.vtx[3:5]")
        target = geometry.strip_target()
        expected = {(0, 1), (1, 2)}
        picked = [f"{path}.e[{i}]" for i in range(mesh.numEdges)
                  if tuple(sorted(mesh.getEdgeVertices(i))) in expected]
        for selection in (picked, [f"{path}.vtx[0:2]"]):
            with self.subTest(selection=selection):
                cmds.select(selection)
                rows, = geometry.strip_rows(target)
                self.assertEqual({tuple(sorted(edge)) for edge in rows.edges}, expected)
                self.assertEqual({tuple(sorted(edge)) for edge in rows.swapped().edges}, {(3, 4), (4, 5)})

    def test_strip_two_sides_and_stale_preview(self):
        transform = cmds.polyPlane(subdivisionsX=3, subdivisionsY=2)[0]
        path = self.mesh(transform)
        mesh = om.MFnMesh(assets.dag(path))
        middle = [f"{path}.vtx[{i}]" for i, point in enumerate(mesh.getPoints()) if abs(point.z) < 1e-8]
        cmds.select(middle)
        left, right = geometry.strip_rows()
        self.assertFalse(set(left.pairs.values()) & set(right.pairs.values()))
        draft = geometry.plan_strip(right)
        cmds.move(0, 0.1, 0, middle[0], relative=True)
        before = list(mesh.getPoints())
        with self.assertRaisesRegex(ValueError, "mesh changed"):
            geometry.apply_strip(draft, 50)
        self.assertEqual(list(mesh.getPoints()), before)
        cmds.select(cmds.polyCube()[0])
        with self.assertRaisesRegex(ValueError, "faces of one strip"):
            geometry.strip_rows()
        cylinder = cmds.polyCylinder(subdivisionsAxis=8)[0]
        path = self.mesh(cylinder)
        mesh = om.MFnMesh(assets.dag(path))
        cmds.select([f"{path}.f[{i}]" for i in range(mesh.numPolygons) if mesh.polygonVertexCount(i) == 4])
        closed, = geometry.strip_rows()
        self.assertEqual(len(closed.edges), len(closed.pairs))
        self.assertEqual(len(closed.pairs), 8)

    def test_flatten(self):
        """Flatten: a raised vertex returns onto its neighbors' plane, or onto a set plane; one Undo."""
        grid = self.mesh(cmds.polyPlane(width=2, height=2, subdivisionsX=2, subdivisionsY=2)[0])
        cmds.rotate(30, 0, 20, grid, worldSpace=True)  # tilted: the plane is not a world axis
        center = f"{grid}.vtx[4]"
        before = cmds.pointPosition(center, world=True)
        cmds.move(0, 0.4, 0, center, relative=True, objectSpace=True)
        cmds.select(center, replace=True)
        self.assertEqual(geometry.flatten(), 1)
        self.check_vector(cmds.pointPosition(center, world=True), before)
        cmds.undo()
        self.assertGreater(abs(cmds.pointPosition(center, world=True)[1] - before[1]), 0.1)
        cmds.select(f"{grid}.vtx[0]", f"{grid}.vtx[2]", f"{grid}.vtx[8]", replace=True)
        plane = geometry.fit_plane()
        cmds.select(center, replace=True)
        geometry.flatten(plane)
        self.check_vector(cmds.pointPosition(center, world=True), before)
        cmds.select(f"{grid}.vtx[0]", f"{grid}.vtx[1]", replace=True)
        with self.assertRaises(ValueError):
            geometry.fit_plane()  # two points: no plane

    def test_hard_crease_transfer(self):
        """Creases to hard/soft and back, on whole meshes or within the selected edges."""
        cube = self.mesh(cmds.polyCube()[0])
        mesh = lambda: om.MFnMesh(geometry._dag(cube))
        hard = lambda: {e for e in range(12) if not mesh().isEdgeSmooth(e)}
        creased = lambda: {e for e, v in zip(*mesh().getCreaseEdges()) if v > 0}
        cmds.polyCrease(cube + ".e[0:2]", value=10)
        cmds.select(cube, replace=True)
        self.assertEqual(geometry.hard_from_creases(assets.selection()), 3)
        self.assertEqual(hard(), {0, 1, 2})
        cmds.polySoftEdge(cube + ".e[5]", angle=0, constructionHistory=False)  # hard, not creased
        cmds.select(cube, replace=True)  # polySoftEdge selects its edges
        self.assertEqual(geometry.crease_from_hard(assets.selection(), 7), 4)
        self.assertEqual(creased(), {0, 1, 2, 5})
        cmds.polySoftEdge(cube + ".e[0:1]", angle=180, constructionHistory=False)
        cmds.select(cube + ".e[0]", replace=True)  # scope: only edge 0 loses its crease
        self.assertEqual(geometry.crease_from_hard(assets.selection(), 7), 0)
        self.assertEqual(creased(), {1, 2, 5})
        self.assertEqual(cmds.ls(selection=True), [cube.rsplit("|", 1)[0].lstrip("|") + ".e[0]"], "selection kept")
        cmds.undo()
        self.assertEqual(creased(), {0, 1, 2, 5})

    def test_smart_crease_hard_soft(self):
        """Smart keeps real corners and skips bevel and fillet segments; Uncrease and both actions honor the scope."""
        bends = lambda shape: {e: math.degrees(geometry._dag(shape) and om.MFnMesh(geometry._dag(shape)).getPolygonNormal(f[0]).angle(
            om.MFnMesh(geometry._dag(shape)).getPolygonNormal(f[1])))
            for e, f in ((i, cmds.polyInfo(f"{shape}.e[{i}]", edgeToFace=True)[0].split(":")[1].split()) for i in
                         range(cmds.polyEvaluate(shape, edge=True))) if len(f) == 2 for f in [list(map(int, f))]}
        def creased(shape):
            try:
                return {e for e, v in zip(*om.MFnMesh(geometry._dag(shape)).getCreaseEdges()) if v > 0}
            except RuntimeError:  # all crease data removed
                return set()
        box = cmds.polyCube(width=4, height=4, depth=4)[0]
        cmds.polyBevel3(f"{box}.e[0:3]", offset=0.4, segments=2, constructionHistory=False)  # front face rim
        shape = self.mesh(box)
        corners = {e for e, degrees in bends(shape).items() if degrees > 80}
        geometry.crease_by_angle([shape], 1, 10, smart=True)
        self.assertEqual(creased(shape), corners, "smart must crease the 90 degree corners only")
        self.assertTrue(all(degrees < geometry.SMART_CORNER_DEGREES for e, degrees in bends(shape).items() if e not in corners))
        plain = geometry.crease_by_angle([shape], 1, 10)
        self.assertGreater(plain, len(corners), "plain angle creases the bevel segments too")
        plate = cmds.polyCube(width=10, height=0.2, depth=10)[0]  # thin sides: real corners, not a bevel
        self.assertEqual(geometry.crease_by_angle([self.mesh(plate)], 30, 10, smart=True), 12)
        tube = self.mesh(cmds.polyCylinder(subdivisionsAxis=24, height=4)[0])
        self.assertEqual(geometry.crease_by_angle([tube], 1, 10, smart=True), 48, "cylinder seams are a fillet, rims are corners")
        self.assertEqual(geometry.crease_by_angle([tube], 1, 10), 72)
        self.assertEqual(geometry.crease_by_angle(assets.selection(), 1, 10), 72, "polyCrease must not change the selection")
        cmds.select(f"{tube}.e[0]", replace=True)  # one creased rim edge
        self.assertEqual(geometry.uncrease(assets.selection()), 1)
        self.assertEqual(len(creased(tube)), 71)
        cmds.undo()
        self.assertEqual(len(creased(tube)), 72)
        cmds.select(tube, plate, replace=True)
        self.assertEqual(geometry.uncrease(assets.selection()), 84)
        for node in (tube, self.mesh(plate)):  # removed, not zeroed: GoZ sends zero entries to ZBrush as creases
            self.assertRaises(RuntimeError, om.MFnMesh(geometry._dag(node)).getCreaseEdges)
        fresh = cmds.polyCube()[0]  # never creased: Maya has no crease data and raises on the query
        cmds.select(fresh, replace=True)
        self.assertEqual(geometry.uncrease(assets.selection()), 0)
        cmds.select(f"{fresh}.e[0:1]", replace=True)
        self.assertEqual(geometry.crease_selected(assets.selection(), 7), 2)
        self.assertEqual(sorted(zip(*om.MFnMesh(geometry._dag(self.mesh(fresh))).getCreaseEdges()))[:2], [(0, 7.0), (1, 7.0)])
        self.assertEqual(cmds.ls(selection=True, flatten=True), [f"{fresh}.e[0]", f"{fresh}.e[1]"], "selection kept")
        cmds.select(fresh, replace=True)
        self.assertEqual(geometry.crease_selected(assets.selection(), 10), 12, "whole object: every edge")
        grid = self.mesh(cmds.polyPlane(subdivisionsX=4, subdivisionsY=4)[0])
        cmds.select(f"{grid}.f[5:6]", f"{grid}.f[9:10]", replace=True)  # 2x2 patch in the middle
        self.assertEqual(geometry.crease_selected(assets.selection(), 10), 8, "a face patch creases its outline only")
        inside = set(assets.indices(cmds.polyListComponentConversion(f"{grid}.f[5:6]", f"{grid}.f[9:10]", toEdge=True, internal=True)))
        self.assertEqual(len(inside), 4)
        self.assertFalse(inside & {e for e, v in zip(*om.MFnMesh(geometry._dag(grid)).getCreaseEdges()) if v > 0})
        cmds.select(f"{grid}.f[0]", f"{grid}.e[39]", replace=True)  # corner face plus one far edge
        self.assertEqual(geometry.crease_selected(assets.selection(), 10), 5)
        self.assertEqual(creased(tube), set())
        cmds.select(f"{tube}.f[0]", replace=True)  # one side face: its two rim edges, two seams
        self.assertEqual(geometry.crease_by_angle(assets.selection(), 1, 10, smart=True), 2)
        self.assertEqual(len(creased(tube)), 2)
        smooth = lambda shape: {i for i in range(cmds.polyEvaluate(shape, edge=True)) if om.MFnMesh(geometry._dag(shape)).isEdgeSmooth(i)}
        cmds.select(box, replace=True)
        self.assertEqual(geometry.smart_hard_soft(assets.selection(), 1), len(corners))
        self.assertEqual(set(range(cmds.polyEvaluate(shape, edge=True))) - smooth(shape), corners)
        self.assertEqual(cmds.ls(selection=True), [box], "selection kept")
        cmds.polySoftEdge(tube, angle=180, constructionHistory=False)
        cmds.select(f"{tube}.f[0]", replace=True)
        self.assertEqual(geometry.smart_hard_soft(assets.selection(), 1), 2)
        self.assertEqual(len(set(range(cmds.polyEvaluate(tube, edge=True))) - smooth(tube)), 2, "only the selected face edges")
        # Short low-poly 8-side cylinder (height << width: used to fail SMART_STRIP_RATIO): only 16 cap rims creased.
        short_cyl = self.mesh(cmds.polyCylinder(subdivisionsAxis=8, radius=1.0, height=0.2)[0])
        self.assertEqual(geometry.crease_by_angle([short_cyl], 1, 10, smart=True), 16)
        # Crisp 30-degree ridge between two flat panels (opposite edges flat): MUST be creased by Smart.
        ridge = self.mesh(cmds.polyPlane(width=2, height=2, subdivisionsX=2, subdivisionsY=1)[0])
        cmds.move(0, 0.58, 0, f"{ridge}.vtx[1]", f"{ridge}.vtx[4]", relative=True)  # ~30 deg tent ridge
        self.assertEqual(geometry.crease_by_angle([ridge], 10, 10, smart=True), 1)

    def test_fix_crease_smooth(self):
        cylinder = self.mesh(cmds.polyCylinder(subdivisionsAxis=12)[0])
        triangle = cmds.polyCube()[0]
        cmds.polyTriangulate(f"{triangle}.f[0]")
        welded = cmds.polyCube()[0]
        cmds.move(*cmds.pointPosition(f"{welded}.vtx[0]"), f"{welded}.vtx[1]", absolute=True)
        twin = cmds.polyCube()[0]  # a second mesh to weld: polyMergeVertex refuses several objects
        cmds.move(*cmds.pointPosition(f"{twin}.vtx[0]"), f"{twin}.vtx[1]", absolute=True)
        paths = [cylinder, self.mesh(triangle), self.mesh(welded), self.mesh(twin)]
        kinds = lambda: [issue for issue, _, _ in geometry.diagnose(paths)]
        self.assertEqual(kinds(), ["Zero-length edges", "N-gons"])
        self.assertEqual(geometry.fix_issues(paths, geometry.FIXABLE), {"N-gons": 2, "Zero-length edges": 2})
        self.assertEqual(kinds(), [])
        self.assertEqual(cmds.polyEvaluate(cylinder, face=True), 22)  # 12-gon caps become 5 quads each
        self.assertEqual(cmds.polyEvaluate(triangle, face=True), 7)  # existing triangles stay
        cmds.undo()
        self.assertEqual(kinds(), ["Zero-length edges", "N-gons"])
        self.assertEqual(geometry.crease_by_angle([cylinder], 45, 10), 24)  # cap rims only
        self.assertTrue(geometry.smooth_preview([cylinder], 2))
        self.assertFalse(geometry.smooth_preview([cylinder], 2))
        height = cmds.exactWorldBoundingBox(cylinder)[1::3]
        geometry.smooth([cylinder], 2)
        self.check_vector(cmds.exactWorldBoundingBox(cylinder)[1::3], height)  # creased caps keep the height
        cmds.undo()
        self.assertEqual(cmds.polyEvaluate(cylinder, face=True), 14)

    def test_reset_and_freeze(self):
        cube, _ = cmds.polyCube(width=0.1, height=0.2, depth=0.3)
        cmds.move(0.2, 0.3, 0.4, cube)
        cmds.rotate(5, 10, 15, cube)
        cmds.scale(0.5, 1.5, 2.0, cube)
        path = self.mesh(cube)
        before = geometry.bounds([path])
        self.assertEqual(geometry.freeze_transforms([path]), 1)
        self.check_vector(geometry.bounds([path])["min"], before["min"])
        self.check_vector(geometry.bounds([path])["size"], before["size"])
        self.check_vector(cmds.getAttr(f"{cube}.scale")[0], (1, 1, 1))
        cmds.undo()
        geometry.reset_transforms([path])
        self.check_vector(geometry.bounds([path])["size"], (10, 20, 30))


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        maya.standalone.uninitialize()
