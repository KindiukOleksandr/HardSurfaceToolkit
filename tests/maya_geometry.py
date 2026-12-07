"""Run with Maya 2026 mayapy and the toolkit directory on PYTHONPATH."""

import math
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

    def test_copy_transform(self):
        cmds.currentUnit(linear="cm")
        cube = cmds.polyCube(width=2, height=2, depth=2)[0]
        cmds.move(5, 1, 0, cube)
        copies = geometry.copy_transform([self.mesh(cube)], 3, (0, 0, 0), (0, 90, 0), 1.0, "Origin")
        self.assertEqual(len(copies), 3)
        centers = [cmds.objectCenter(copy) for copy in copies]
        for center, expected in zip(centers, ((0, 1, -5), (-5, 1, 0), (0, 1, 5))):
            self.check_vector(center, expected)
        again = geometry.copy_transform([self.mesh(cube)], 2, (0, 3, 0), (0, 0, 0), 0.5, "Bounds", replace=copies,
                                       justify=("Center", "Min", "Center"))
        count = lambda: len(cmds.ls(type="mesh", noIntermediate=True))
        self.assertEqual(count(), 1 + 2)  # earlier copies replaced, not stacked
        self.check_vector(cmds.exactWorldBoundingBox(again[0])[1:2], (3,))  # scaled about the bottom, lifted by 3
        self.check_vector(cmds.exactWorldBoundingBox(again[1])[1:2], (4.5,))  # step applied twice about the fixed pivot
        self.assertAlmostEqual(cmds.exactWorldBoundingBox(again[1])[4] - cmds.exactWorldBoundingBox(again[1])[1], 0.5)
        cmds.undo()
        self.assertEqual(count(), 1 + 3)
        shared = geometry.copy_transform([self.mesh(cube)], 1, (1, 0, 0), instance=True)
        self.assertEqual(cmds.listRelatives(shared[0], shapes=True, fullPath=True, allParents=False)[0].rsplit("|", 1)[-1],
                         self.mesh(cube).rsplit("|", 1)[-1])
        originals = geometry.copy_sources([self.mesh(cube)])
        same = geometry.copy_transform([self.mesh(cube)], 3, (0, 2, 0), (0, 90, 0), 1.0, "Origin", accumulate=False,
                                       originals=originals)
        for copy, expected in zip(same, ((0, 3, -5), (0, 5, -5), (0, 7, -5))):  # one 90 degree turn each, offset still steps
            self.check_vector(cmds.objectCenter(copy), expected)
        self.check_vector(cmds.objectCenter(cube), (0, 1, -5))  # the source turns too: the row starts with it
        again = geometry.copy_transform([self.mesh(cube)], 3, (0, 2, 0), (0, 90, 0), 1.0, "Origin", replace=same,
                                        accumulate=False, originals=originals)  # live edit: no stacked turn
        self.check_vector(cmds.objectCenter(cube), (0, 1, -5))
        self.check_vector(cmds.objectCenter(again[0]), (0, 3, -5))
        cmds.undo()
        cmds.undo()
        self.check_vector(cmds.objectCenter(cube), (5, 1, 0))  # Undo restores the source
        with self.assertRaises(ValueError):
            geometry.copy_transform([self.mesh(cube)], 0)
        ring = geometry.copy_transform([self.mesh(cube)], 3, rotate=(0, 360, 0), pivot="Origin", spread_rotate=True,
                                       accumulate=False)  # Spread: 4 objects on a closed ring, Accumulate ignored
        for copy, expected in zip(ring, ((0, 1, -5), (-5, 1, 0), (0, 1, 5))):
            self.check_vector(cmds.objectCenter(copy), expected)
        self.assertEqual(geometry.spread((0, 90, 720), 3), [0, 30, 180])  # arc ends at 90; 2 turns still a ring
        tilted = cmds.polyCube()[0]
        cmds.rotate(0, 0, 90, tilted)  # local X points along world Y
        along = geometry.copy_transform([self.mesh(tilted)], 2, (1, 0, 0), (10, 0, 0), space="Object")
        self.check_vector(cmds.xform(along[1], query=True, worldSpace=True, translation=True), (0, 2, 0))
        self.check_vector(cmds.xform(along[0], query=True, worldSpace=True, rotation=True), (10, 0, 90))  # turned about local X
        with self.assertRaises(ValueError):
            geometry.copy_transform([self.mesh(tilted)], 1, space="Local")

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
