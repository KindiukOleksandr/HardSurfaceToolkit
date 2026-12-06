"""Run with Maya 2026 mayapy; no GUI, scene file, or user settings required."""

import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock

import maya.standalone

maya.standalone.initialize(name="python")
import maya.cmds as cmds
import maya.api.OpenMaya as om

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hard_surface_toolkit import normals


def shape(transform):
    return cmds.listRelatives(transform, shapes=True, fullPath=True)[0]


def cube(history=True):
    return shape(cmds.polyCube(constructionHistory=history)[0])


def mesh_fixture(points, faces):
    fn = om.MFnMesh()
    node = fn.create([om.MPoint(*point) for point in points],
                     [len(face) for face in faces],
                     [vertex for face in faces for vertex in face])
    dag = om.MDagPath.getAPathTo(node)
    dag.extendToShape()
    return dag.fullPathName()


class NormalsTests(unittest.TestCase):
    timings = {}

    def setUp(self):
        cmds.file(new=True, force=True)
        cmds.undoInfo(state=True)

    def test_mixed_history_roundtrip_and_selection(self):
        path = cube()
        cmds.polySoftEdge(path + ".e[0:3]", angle=180)
        cmds.polyNormalPerVertex(path, freezeNormal=True)
        original = normals._snapshot(path)
        history = set(cmds.listHistory(path, pruneDagObjects=True))
        selected = cmds.ls(selection=True, long=True)
        plan = normals.analyze(path, 0.1)
        self.assertTrue(plan.soft_edges)
        self.assertTrue(plan.hard_edges)
        report = normals.apply([plan])
        self.assertIn("drift max", report)
        self.assertFalse(any(normals._snapshot(path)[3]))
        self.assertTrue(history.issubset(set(cmds.listHistory(path, pruneDagObjects=True))))
        self.assertEqual(cmds.ls(selection=True, long=True), selected)
        applied = normals._snapshot(path)
        cmds.undo()
        self.assertEqual(normals._snapshot(path), original)
        cmds.redo()
        self.assertEqual(normals._snapshot(path), applied)

    def test_both_edge_endpoints_and_tolerance(self):
        path = mesh_fixture(
            [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0)],
            [(0, 1, 2), (1, 3, 2)])
        mesh = normals._mesh(path)
        tilt = math.radians(2)
        mesh.setFaceVertexNormals(
            [om.MVector(0, 0, 1)] * 5 + [om.MVector(math.sin(tilt), 0, math.cos(tilt))],
            [0, 0, 0, 1, 1, 1], [0, 1, 2, 1, 3, 2])
        strict = normals.analyze(path, 1)
        loose = normals.analyze(path, 3)
        self.assertEqual(len(strict.hard_edges), 1)
        self.assertEqual(len(loose.soft_edges), 1)
        self.assertEqual(len(strict.border_edges), 4)
        self.assertIn("degrees", normals.apply([strict]))

    def test_border_and_nonmanifold_states_preserved(self):
        path = mesh_fixture(
            [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1)],
            [(0, 1, 2), (1, 0, 3), (0, 1, 4)])
        cmds.polyNormalPerVertex(path, freezeNormal=True)
        plan = normals.analyze(path, 0.1)
        self.assertEqual(len(plan.nonmanifold_edges), 1)
        self.assertEqual(len(plan.border_edges), 6)
        before = plan.snapshot
        normals.apply([plan])
        self.assertEqual(normals._snapshot(path)[4], before[4])
        cmds.undo()
        self.assertEqual(normals._snapshot(path), before)

    def test_invalid_shared_stale_duplicate_and_undo_disabled(self):
        path = cube()
        plan = normals.analyze(path, 0.1)
        for tolerance in (-1, 181, float("nan")):
            with self.assertRaises(ValueError):
                normals.analyze(path, tolerance)
        with self.assertRaises(ValueError):
            normals.analyze(cmds.listRelatives(path, parent=True, fullPath=True)[0], 0.1)
        with self.assertRaises(ValueError):
            normals.apply([plan, plan])
        cmds.move(0.1, 0, 0, path + ".vtx[0]", relative=True)
        with self.assertRaises(RuntimeError):
            normals.apply([plan])
        cmds.instance(cmds.listRelatives(path, parent=True, fullPath=True)[0])
        with self.assertRaises(ValueError):
            normals.analyze(path, 0.1)
        path = cube()
        plan = normals.analyze(path, 0.1)
        cmds.undoInfo(state=False)
        try:
            with self.assertRaises(RuntimeError):
                normals.apply([plan])
        finally:
            cmds.undoInfo(state=True)

    def test_atomic_failure_two_meshes(self):
        paths = [cube(), cube()]
        for path in paths:
            cmds.polyNormalPerVertex(path, freezeNormal=True)
        plans = [normals.analyze(path, 0.1) for path in paths]
        real_command = cmds.polySoftEdge

        def failing_command(components, **kwargs):
            if components[0].startswith(paths[1] + "."):
                raise RuntimeError("Injected second-mesh failure")
            return real_command(components, **kwargs)

        with mock.patch.object(cmds, "polySoftEdge", side_effect=failing_command):
            with self.assertRaisesRegex(RuntimeError, "Injected"):
                normals.apply(plans)
        for plan in plans:
            self.assertEqual(normals._snapshot(plan.path), plan.snapshot)

    def test_live_input_history(self):
        path = cube()
        input_node = cmds.listHistory(path, pruneDagObjects=True)[0]
        cmds.polyNormalPerVertex(path, freezeNormal=True)
        normals.apply([normals.analyze(path, 0.1)])
        cmds.setAttr(input_node + ".width", 2)
        bounds = cmds.exactWorldBoundingBox(path)
        self.assertAlmostEqual(bounds[3] - bounds[0], 2)

    def test_weighted_custom_normals_report_loss(self):
        path = cube(False)
        mesh = normals._mesh(path)
        counts, vertices = mesh.getVertices()
        faces = [face for face, count in enumerate(counts) for _ in range(count)]
        mesh.setFaceVertexNormals([om.MVector(0, 1, 0)] * len(vertices), faces, vertices)
        self.assertEqual(sum(normals._snapshot(path)[3]), len(vertices))
        cmds.polyNormalPerVertex(path, freezeNormal=True)
        before = normals._snapshot(path)
        report = normals.apply([normals.analyze(path, 0.1)])
        after = normals._snapshot(path)
        drift = max(normals._angle(a, b) for a, b in zip(before[2], after[2]))
        self.assertGreater(drift, 1)
        self.assertIn(f"{drift:.6f}", report)
        cmds.undo()
        self.assertEqual(normals._snapshot(path), before)

    def test_fbx_import_locked_normals(self):
        from maya import mel

        if not cmds.pluginInfo("fbxmaya", query=True, loaded=True):
            cmds.loadPlugin("fbxmaya", quiet=True)
        path = cube()
        cmds.polySoftEdge(path + ".e[0:3]", angle=180)
        cmds.select(path)
        with TemporaryDirectory(prefix="hst-fbx-") as folder:
            file_path = (Path(folder) / "locked.fbx").as_posix()
            mel.eval("FBXExportSmoothingGroups -v false")
            cmds.file(file_path, force=True, type="FBX export", exportSelected=True)
            cmds.file(new=True, force=True)
            mel.eval("FBXImportSmoothingGroups -v false")
            cmds.file(file_path, i=True, type="FBX")
        imported, = cmds.ls(type="mesh", long=True, noIntermediate=True)
        plan = normals.analyze(imported, 0.1)
        self.assertTrue(any(plan.snapshot[3]), "FBX fixture must import locked normals")
        self.assertTrue(plan.hard_edges and plan.soft_edges)
        normals.apply([plan])
        self.assertFalse(any(normals._snapshot(imported)[3]))
        cmds.undo()
        self.assertEqual(normals._snapshot(imported), plan.snapshot)

    def test_medium_mesh_performance_and_grouped_commands(self):
        path = shape(cmds.polySphere(subdivisionsX=80, subdivisionsY=40)[0])
        cmds.polyNormalPerVertex(path, freezeNormal=True)
        start = time.perf_counter()
        plan = normals.analyze(path, 0.1)
        analyze_seconds = time.perf_counter() - start
        start = time.perf_counter()
        with mock.patch.object(cmds, "polySoftEdge", wraps=cmds.polySoftEdge) as command:
            normals.apply([plan])
            self.assertLessEqual(command.call_count, 2)
            calls = command.call_count
        self.timings.update(vertices=len(plan.snapshot[5]),
                            face_vertices=len(plan.snapshot[2]),
                            analyze_seconds=analyze_seconds,
                            apply_seconds=time.perf_counter() - start,
                            smoothing_commands=calls)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(NormalsTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("NORMALS_RESULT " + json.dumps({"tests": result.testsRun,
          "failures": len(result.failures), "errors": len(result.errors),
          "performance": NormalsTests.timings}, sort_keys=True))
    maya.standalone.uninitialize()
    sys.exit(not result.wasSuccessful())
