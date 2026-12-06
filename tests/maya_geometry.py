"""Run with Maya 2026 mayapy and the toolkit directory on PYTHONPATH."""

import unittest

import maya.standalone


maya.standalone.initialize(name="python")

from maya import cmds
import maya.api.OpenMaya as om

from hard_surface_toolkit import geometry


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
        self.assertEqual(geometry.align(paths, "x", "min"), 1)
        self.assertAlmostEqual(geometry.bounds([paths[0]])["min"][0], 15, places=5)
        geometry.set_pivot([paths[0]], "min", "y")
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
        self.assertEqual(cmds.polyEvaluate(originals[0], face=True), 10)
        self.assertEqual(geometry.bevel_target(node), node)
        geometry.edit_bevel(node, 0.01, 3, 0.5)
        self.assertEqual(cmds.polyEvaluate(originals[0], face=True), 12)
        cmds.undo()
        self.assertEqual(cmds.polyEvaluate(originals[0], face=True), 10)
        cmds.select(originals[1])
        self.assertIsNone(geometry.bevel_target(node))
        cmds.undo()  # selection
        cmds.undo()  # bevel
        self.assertEqual(cmds.polyEvaluate(originals[0], face=True), 6)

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

    def test_fix_crease_smooth(self):
        cylinder = self.mesh(cmds.polyCylinder(subdivisionsAxis=12)[0])
        triangle = cmds.polyCube()[0]
        cmds.polyTriangulate(f"{triangle}.f[0]")
        welded = cmds.polyCube()[0]
        cmds.move(*cmds.pointPosition(f"{welded}.vtx[0]"), f"{welded}.vtx[1]", absolute=True)
        paths = [cylinder, self.mesh(triangle), self.mesh(welded)]
        kinds = lambda: [issue for issue, _, _ in geometry.diagnose(paths)]
        self.assertEqual(kinds(), ["Zero-length edges", "N-gons"])
        self.assertEqual(geometry.fix_issues(paths, geometry.FIXABLE), {"N-gons": 2, "Zero-length edges": 1})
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
