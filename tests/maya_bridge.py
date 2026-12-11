"""Run with Maya 2026 mayapy and isolated MAYA_APP_DIR."""
import json
import os
from pathlib import Path
import sys
import tempfile

import maya.standalone
maya.standalone.initialize(name="python")
from maya import cmds, mel
import maya.api.OpenMaya as om

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hard_surface_toolkit import assets, bridge, geometry


def run():
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="Source", width=2, height=4, depth=6)[0]
    cmds.xform(cube, translation=(7, 8, 9), rotation=(12, 23, 34), scale=(2, 3, .5))
    shape = cmds.listRelatives(cube, shapes=True, fullPath=True)[0]
    bounds = cmds.exactWorldBoundingBox(shape)
    matrix = cmds.xform(cube, query=True, worldSpace=True, matrix=True)
    history = cmds.listHistory(shape)
    with tempfile.TemporaryDirectory(prefix="hst_bridge_") as directory:
        manifest_path = bridge.send([shape], directory, "SRC", "OBJ")
        manifest = json.loads(Path(manifest_path).read_text())
        asset = manifest["assets"][0]
        assert manifest["schema"] == 1 and asset["measurement"]["world_matrix"] == matrix
        assert cmds.exactWorldBoundingBox(shape) == bounds
        assert cmds.listHistory(shape) == history
        assert cmds.ls(selection=True) == [cube]
        second = json.loads(Path(bridge.send([shape], directory, "SRC", "OBJ")).read_text())
        assert second["assets"][0]["id"] == asset["id"] and second["version"] != manifest["version"]
        geometry = str(Path(manifest_path).parent / asset["file"])
        report = bridge.receive(manifest_path, geometry, "HP")
        receipts = list(Path(manifest_path).parent.glob("receive_*.json"))
        receipt = json.loads(receipts[0].read_text())
        assert max(abs(a-b) for a,b in zip(bounds, receipt["measurement"]["bounds"])) < .001
        assert Path(receipt["native_reference"]).is_file()
        hp = [s for s in cmds.ls(type="mesh", long=True) if bridge._get(s, bridge.ROLE_ATTR) == "HP"][0]
        assert cmds.referenceQuery(hp, isNodeReferenced=True)
        assert bridge._get(hp, bridge.ID_ATTR) == asset["id"]
        bridge.toggle_hp([hp])
        assert not cmds.getAttr(cmds.listRelatives(hp, parent=True)[0] + ".visibility")
        bridge.toggle_hp([hp])
        bridge.tag([shape], "LP")
        assert "1 bake pair" in bridge.bake([hp, shape], directory, "OBJ")
        cage = cmds.listRelatives(cmds.duplicate(cube, name="Source_cage")[0], shapes=True, fullPath=True)[0]
        bridge.tag([cage], "CAGE")
        assert bridge._get(cage, bridge.ID_ATTR) == bridge._get(shape, bridge.ID_ATTR)
        assert bridge.bake([hp, shape, cage], directory, "OBJ").count("manifest.json") == 3
        cmds.delete(cmds.listRelatives(cage, parent=True, fullPath=True))
        # Unit conversion is applied to imported OBJ only; scene units remain unchanged.
        cmds.currentUnit(linear="m")
        bridge.receive(manifest_path, geometry, "SRC")
        latest = max(Path(manifest_path).parent.glob("receive_*.json"), key=lambda p: p.stat().st_mtime_ns)
        converted = json.loads(latest.read_text())["measurement"]["bounds"]
        assert max(abs(a / 100. - b) for a, b in zip(bounds, converted)) < .0001
        assert cmds.currentUnit(query=True, linear=True) == "m"
        meters_manifest = bridge.send([shape], directory, "LP", "OBJ")
        meters_data = json.loads(Path(meters_manifest).read_text())
        cmds.currentUnit(linear="cm")
        bridge.receive(meters_manifest, str(Path(meters_manifest).parent / meters_data["assets"][0]["file"]), "LP")
        meters_receipt = json.loads(next(Path(meters_manifest).parent.glob("receive_*.json")).read_text())
        assert max(abs(a-b) for a,b in zip(bounds, meters_receipt["measurement"]["bounds"])) < .001
        try:
            bridge.bake([shape], directory, "OBJ")
            raise AssertionError("Unpaired bake accepted")
        except ValueError:
            pass
        # FBX path must also roundtrip under clean Maya export settings.
        fbx = bridge.send([shape], directory, "LP", "FBX")
        fbx_data = json.loads(Path(fbx).read_text())
        bridge.receive(fbx, str(Path(fbx).parent / fbx_data["assets"][0]["file"]), "LP")
        fbx_receipt = json.loads(next(Path(fbx).parent.glob("receive_*.json")).read_text())
        assert max(abs(a-b) for a,b in zip(bounds, fbx_receipt["measurement"]["bounds"])) < .001
        assert cmds.xform(cube, query=True, worldSpace=True, matrix=True) == matrix
        assert cmds.listHistory(shape) == history
        # FBX uses fixed settings and restores the user's; triangulation acts on the exported copy only.
        mel.eval("FBXExportSmoothMesh -v true")
        faces = cmds.polyEvaluate(shape, face=True)
        tri = bridge.send([shape], directory, "LP", "FBX", triangulate=True)
        assert json.loads(Path(tri).read_text())["triangulated"] is True
        assert cmds.polyEvaluate(shape, face=True) == faces and cmds.listHistory(shape) == history
        assert mel.eval("FBXExportSmoothMesh -q") in (1, True), "user FBX settings not restored"
        before = set(cmds.ls(type="mesh", long=True))
        bridge.receive(tri, str(Path(tri).parent / json.loads(Path(tri).read_text())["assets"][0]["file"]), "LP")
        imported = set(cmds.ls(type="mesh", long=True)) - before
        assert imported and all(cmds.polyEvaluate(m, face=True) == cmds.polyEvaluate(m, triangle=True) for m in imported)
        cmds.delete([cmds.listRelatives(m, parent=True, fullPath=True)[0] for m in imported])
        # Preflight: missing UVs block LP, CAGE must match LP topology, n-gons warn unless triangulated.
        assert bridge.preflight([shape]) == []
        cmds.polyMapDel(shape + ".map[*]")
        assert [item[:2] for item in bridge.preflight([shape])] == [("Error", "LP or CAGE without UVs")]
        cmds.undo()
        cage = cmds.listRelatives(cmds.duplicate(cube, name="Cage")[0], shapes=True, fullPath=True)[0]
        bridge.tag([cage], "CAGE")
        cmds.polySmooth(cage, divisions=1, constructionHistory=False)
        assert ("Error", "CAGE topology differs from its LP") in [item[:2] for item in bridge.preflight([shape, cage])]
        cmds.delete(cmds.listRelatives(cage, parent=True, fullPath=True))
        cmds.select(shape)
        cmds.polyAppendVertex(append=[(9, 9, 9), (10, 9, 9), (10, 10, 9), (9.5, 10.5, 9), (9, 10, 9)])
        ngon = bridge.preflight([shape])
        assert [item[0] for item in ngon] == ["Warning"] and ngon[0][1].startswith("N-gons"), ngon
        assert bridge.preflight([shape], triangulate=True) == []
        cmds.undo()
        print("HST_BRIDGE_PASS: stable IDs, immutable manifests, source preservation, OBJ/FBX world bounds, units, HP reference, toggle, bake pair + CAGE, fixed FBX settings, triangulated copy, preflight")
    cmds.file(new=True, force=True)


def _returned(root, *names):
    """Simulate ZBrush rewriting the files: newer mtime, listed in GoZ_ObjectList.txt."""
    paths = [root / "Project" / n for n in names]
    for path in paths:
        stamp = path.with_suffix(".GoZ").stat().st_mtime + 2
        os.utime(path.with_suffix(".GoZ"), (stamp, stamp))
    (root / "GoZBrush" / "GoZ_ObjectList.txt").write_text("".join(p.as_posix() + "\n" for p in paths))


def _hard_edges(shape):
    cmds.select(shape + ".e[*]")
    cmds.polySelectConstraint(mode=2, type=0x8000, smoothness=1)
    count = len(cmds.ls(selection=True, flatten=True))
    cmds.polySelectConstraint(mode=0, smoothness=0)
    cmds.select(clear=True)
    return count


def _volume(shape):
    """Signed volume from world points: negative means faces point inward."""
    fn = bridge._mesh_fn(shape)
    points, total = fn.getPoints(om.MSpace.kWorld), 0.0
    counts, connects = fn.getVertices()
    start = 0
    for count in counts:
        ids = connects[start:start + count]
        start += count
        for i in range(1, count - 1):
            total += om.MVector(points[ids[0]]) * (om.MVector(points[ids[i]]) ^ om.MVector(points[ids[i + 1]])) / 6
    return total


def run_goz():
    """GoZ transport without ZBrush: a returned .GoZ is simulated by re-exporting through gozMaya."""
    cmds.file(new=True, force=True)
    zeroed = cmds.polyCube()[0]  # GoZ sends every edge with crease data, 0 included, as creased
    cmds.polyCrease(zeroed + ".e[0:2]", value=10)
    cmds.polyCrease(zeroed + ".e[3:11]", value=0)
    copy = bridge._snapshot(cmds.listRelatives(zeroed, shapes=True, fullPath=True)[0], "zeroed_copy")
    assert sorted(bridge._mesh_fn(copy).getCreaseEdges()[0]) == [0, 1, 2], "zero creases must not reach GoZ"
    cmds.file(new=True, force=True)
    with tempfile.TemporaryDirectory(prefix="hst_goz_") as directory:
        root = Path(directory)
        (root / "GoZBrush").mkdir()
        (root / "GoZBrush" / "GoZBrushFromApp.exe").write_bytes(b"")
        (root / "GoZBrush" / "GoZ_ProjectPath.txt").write_text(str(root / "Project"))
        (root / "GoZBrush" / "GoZ_Config.txt").write_text('PATH = "x"\nIMPORT_AS_SUBTOOL\t=\tFALSE\n')
        bridge.GOZ_ROOT = root
        cmds.file(new=True, force=True)  # gozMaya alone drops the closing edge of creased triangles
        tri = cmds.polyPlane(name="Tri", subdivisionsX=1, subdivisionsY=1, constructionHistory=False)[0]
        cmds.polyTriangulate(tri, constructionHistory=False)
        cmds.polyCrease(tri + ".e[0:4]", value=10)
        bridge.goz_send([cmds.listRelatives(tri, shapes=True, fullPath=True)[0]], launch=False)
        data = (root / "Project" / "hst_Tri.GoZ").read_bytes()
        offset = bridge._goz_chunks(data)[0][bridge.GOZ_CREASES][0]
        assert list(data[offset + 16:offset + 18]) == [0b1010101] * 2, "closing triangle edges must stay creased"
        painted = cmds.polyCube(name="SparsePaint", constructionHistory=False)[0]
        painted_shape, = cmds.listRelatives(painted, shapes=True, fullPath=True)
        mesh = bridge._mesh_fn(painted_shape)
        color_set = "Polypaint"
        cmds.polyColorSet(painted_shape, create=True, colorSet=color_set, representation="RGBA")
        cmds.polyColorSet(painted_shape, currentColorSet=True, colorSet=color_set)
        mesh.setVertexColor(om.MColor((1, 1, 0, 1)), 0)
        before = [tuple(color) for color in mesh.getVertexColors(color_set)]
        bridge.goz_send([painted_shape], launch=False)
        exported = (root / "Project" / "hst_SparsePaint.GoZ").read_bytes()
        start, size = bridge._goz_chunks(exported)[0][bridge.GOZ_POLYPAINT]
        colors = [exported[i:i + 3] for i in range(start + 16, start + size, 4)]
        assert colors[0][0] < 5 and min(colors[0][1:]) >= 250, colors
        assert len(colors) == 8 and all(min(color) >= 250 for color in colors[1:]), colors
        assert [tuple(color) for color in mesh.getVertexColors(color_set)] == before
        for unit in ("cm", "mm"):
            cmds.file(new=True, force=True)
            cmds.currentUnit(linear=unit)
            cube = cmds.polyCube(name="Body", width=2, height=4, depth=6)[0]
            cmds.xform(cube, translation=(7, 8, 9), rotation=(12, 23, 34), scale=(2, 3, .5))
            cmds.xform(cube, pivots=(1, 1, 1), objectSpace=True)
            shape = cmds.listRelatives(cube, shapes=True, fullPath=True)[0]
            bounds, matrix = cmds.exactWorldBoundingBox(shape), cmds.xform(cube, query=True, worldSpace=True, matrix=True)
            pivot = cmds.xform(cube, query=True, rotatePivot=True, objectSpace=True)
            red = cmds.sets(renderable=True, noSurfaceShader=True, empty=True, name="redSG")
            cmds.sets(cube + ".f[0:2]", forceElement=red)
            assert "hst_Body" in bridge.goz_send([shape], launch=False)
            listing = root / "GoZBrush" / "GoZ_ObjectList.txt"
            assert "IMPORT_AS_SUBTOOL	=	TRUE" in (root / "GoZBrush" / "GoZ_Config.txt").read_text()
            assert listing.read_text().strip().endswith("Project/hst_Body") and (root / "Project" / "hst_Body.GoZ").is_file()
            assert b"GoZMesh_hst_Body\x00" in (root / "Project" / "hst_Body.GoZ").read_bytes()[:200], "stable mesh name"
            ztn = root / "Project" / "hst_Body.ztn"
            assert ztn.read_bytes() == b""
            own = (root / "Project" / "hst_Body").as_posix()
            ztn.write_text(own); (root / "Project" / "hst_Body.ztl").write_text("old")
            bridge.goz_send([shape], launch=False)
            assert ztn.read_text() == own, "same asset must keep its ZBrush tool"
            parent = (root / "Project" / "hst_Gun").as_posix()  # ZBrush: came back from a subtool of the Gun tool
            ztn.write_text(parent)
            bridge.goz_send([shape], launch=False)
            assert ztn.read_text() == parent, "a known mesh must keep ZBrush's tool link (reset = duplicate subtool)"
            bridge.goz_send([shape], launch=False, active=True)
            assert ztn.read_bytes() == b"", "As New drops the link"
            ztn.write_text(parent)
            ztn.write_text(own)
            bridge._goz_map(root / "Project", {"hst_Body": {"kind": "mesh", "source": "", "id": "other"}})
            bridge.goz_send([shape], launch=False)
            assert ztn.read_bytes() == b"" and not (root / "Project" / "hst_Body.ztl").exists(), "stale tool reused"
            assert cmds.listHistory(shape) and cmds.xform(cube, query=True, worldSpace=True, matrix=True) == matrix
            try:
                bridge.goz_receive()
                raise AssertionError("Receive before ZBrush returned re-imported our own snapshot")
            except ValueError:
                pass
            # Same topology: positions only; hard edges and per-face materials survive.
            hard = _hard_edges(shape)
            _returned(root, "hst_Body")
            assert "updated Body" in bridge.goz_receive()
            assert _hard_edges(shape) == hard == 12, hard
            assert sorted(set(cmds.listConnections(shape, type="shadingEngine"))) == ["initialShadingGroup", "redSG"], cmds.listConnections(shape, type="shadingEngine")
            assert cmds.ls("Body*", type="transform") == ["Body"] and cmds.xform(cube, query=True, worldSpace=True, matrix=True) == matrix
            assert cmds.xform(cube, query=True, rotatePivot=True, objectSpace=True) == pivot
            assert max(abs(a - b) for a, b in zip(bounds, cmds.exactWorldBoundingBox(shape))) < .001, unit
            # Sculpted result with new topology replaces geometry in place.
            sculpt = cmds.polySphere(name="hst_Body", radius=1, subdivisionsX=12, subdivisionsY=8)[0]
            cmds.move(7, 8, 9, sculpt)
            cmds.select(sculpt)
            mel.eval('gozMaya -o "{}"'.format((root / "Project" / "hst_Body").as_posix()))
            cmds.delete(sculpt)
            _returned(root, "hst_Body")
            assert "replaced (new topology) Body" in bridge.goz_receive()
            assert cmds.polyEvaluate(shape, vertex=True) == 12 * 7 + 2
            center = [(a + b) / 2 for a, b in zip(cmds.exactWorldBoundingBox(shape)[:3], cmds.exactWorldBoundingBox(shape)[3:])]
            assert max(abs(c - t) for c, t in zip(center, (7, 8, 9))) < .01, (unit, center)
            cmds.undo()
            assert cmds.polyEvaluate(shape, vertex=True) == 8 and cmds.ls(assemblies=True)[4:] == ["Body"], cmds.ls(assemblies=True)
            cmds.redo()
            assert cmds.polyEvaluate(shape, vertex=True) == 86
            cmds.undo()
            # Face piece returns as a new object; the source is untouched.
            cmds.select(cube + ".f[0:1]")
            bridge.goz_send_piece(launch=False)
            _returned(root, "hst_Body_piece")
            got = bridge.goz_receive()
            assert "new Body_piece" in got, (got, cmds.ls(assemblies=True))
            assert cmds.polyEvaluate("Body_piece", face=True) == 2 and cmds.polyEvaluate(shape, face=True) == 6
            assert bridge._get(cmds.listRelatives("Body_piece", shapes=True, fullPath=True)[0], bridge.ID_ATTR) == bridge._get(shape, bridge.ID_ATTR)
            try:
                bridge.goz_receive()
                raise AssertionError("Empty GoZ list accepted")
            except ValueError:
                pass
        # Renamed and regrouped sources update in place; one Undo reverts the whole batch.
        cmds.file(new=True, force=True)
        a, b = cmds.polyCube(name="A")[0], cmds.polyCube(name="B")[0]
        bridge.goz_send([cmds.listRelatives(n, shapes=True, fullPath=True)[0] for n in (a, b)], launch=False)
        cmds.rename(cmds.group(a, name="grp") + "|A", "A_renamed")
        for name in ("hst_A", "hst_B"):
            sphere = cmds.polySphere(name=name)[0]
            cmds.select(sphere)
            mel.eval('gozMaya -o "{}"'.format((root / "Project" / name).as_posix()))
            cmds.delete(sphere)
        _returned(root, "hst_A", "hst_B")
        report = bridge.goz_receive()
        assert report.count("replaced") == 2 and cmds.ls(assemblies=True)[4:] == ["B", "grp"], (report, cmds.ls(assemblies=True))
        assert cmds.polyEvaluate("A_renamed", vertex=True) == 382 == cmds.polyEvaluate("B", vertex=True)
        cmds.undo()
        assert cmds.polyEvaluate("A_renamed", vertex=True) == 8 == cmds.polyEvaluate("B", vertex=True)
        # Pre-send options act on the copy only; the source keeps its topology until ZBrush returns.
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="mm")
        split = cmds.polyCube(name="Split", width=20, height=20, depth=20)[0]
        cmds.polyChipOff(split + ".f[0]", duplicate=False)
        split_shape = cmds.listRelatives(split, shapes=True, fullPath=True)[0]
        assert cmds.polyEvaluate(split_shape, vertex=True) == 12
        bridge.goz_send([split_shape], launch=False, merge=True, triangulate=True)
        assert cmds.polyEvaluate(split_shape, vertex=True) == 12 and cmds.polyEvaluate(split_shape, face=True) == 6
        _returned(root, "hst_Split")
        assert "replaced" in bridge.goz_receive()
        assert cmds.polyEvaluate(split_shape, vertex=True) == 8 and cmds.polyEvaluate(split_shape, face=True) == 12
        cmds.currentUnit(linear="cm")
        # Mirrored source with n-gons: ZBrush gets outward faces; an unchanged return keeps n-gons and hard edges.
        cmds.file(new=True, force=True)
        cyl = cmds.polyCylinder(name="Mir", subdivisionsAxis=8)[0]
        cmds.xform(cyl, scale=(-1, 2, 1), translation=(3, 0, 0))
        mir = cmds.listRelatives(cyl, shapes=True, fullPath=True)[0]
        hard, faces = _hard_edges(mir), cmds.polyEvaluate(mir, face=True)
        assert "2 n-gons split" in bridge.goz_send([mir], launch=False)
        before = set(cmds.ls(type="mesh", long=True))
        mel.eval('gozMaya -i "{}"'.format((root / "Project" / "hst_Mir").as_posix()))
        sent = [n for n in cmds.ls(type="mesh", long=True) if n not in before][0]
        assert _volume(sent) > 0, "mirrored mesh sent inside out"
        cmds.delete(cmds.listRelatives(sent, parent=True, fullPath=True))
        _returned(root, "hst_Mir")
        assert "updated Mir" in bridge.goz_receive()
        assert cmds.polyEvaluate(mir, face=True) == faces and _hard_edges(mir) == hard
        assert abs(_volume(mir) - _volume(cmds.listRelatives(cmds.polyCylinder(subdivisionsAxis=8)[0], shapes=True)[0]) * -2) < 1e-6
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        blade = cmds.polyCube(name="Blade", width=8, height=0.1, depth=0.3, subdivisionsX=6)[0]
        cmds.polyCrease(blade + ".e[0]", value=5)
        group = geometry.copy_transform(assets.shape_paths([blade]), count=5, radial=dict(axis="X", twist=30, radius=1))
        hidden, *visible = geometry.group_copies(group)
        cmds.hide(hidden)
        picked = assets.shape_paths([visible[0]])
        def point_bounds(paths):
            box = om.MBoundingBox()
            for path in paths:
                for point in bridge._mesh_fn(path).getPoints(om.MSpace.kWorld):
                    box.expand(point)
            return list(box.min)[:3] + list(box.max)[:3]

        cmds.select(group)
        recipe = geometry.copy_recipe(group)
        before = set(cmds.ls(long=True))
        count = sum(cmds.polyEvaluate(node, vertex=True) for node in visible)
        expected_bounds = point_bounds(assets.shape_paths(visible))
        bridge.goz_send(picked, launch=False)
        assert cmds.ls(selection=True, long=True) == [group] and set(cmds.ls(long=True)) == before
        listing = root / "GoZBrush" / "GoZ_ObjectList.txt"
        key = "hst_Blade_copies_sculpt"
        assert [Path(row).name for row in listing.read_text().splitlines()] == [key]
        entry = bridge._goz_map(root / "Project")[key]
        assert entry["kind"] == "pattern" and entry["uuid"] == geometry._uuid(group)
        group = cmds.rename(group, "Fan")
        parent = cmds.group(empty=True, name="Housing")
        cmds.rotate(15, 30, 10, parent)
        group = cmds.ls(cmds.parent(group, parent)[0], long=True)[0]
        bridge.goz_send(assets.shape_paths([group]), launch=False)
        assert [Path(row).name for row in listing.read_text().splitlines()] == [key]
        _returned(root, key)
        assert "new Blade_copies_sculpt" in bridge.goz_receive()
        result = "|Housing|Blade_copies_sculpt"
        assert cmds.polyEvaluate(result, vertex=True) == count and cmds.polyEvaluate(result, shell=True) == 5
        actual_bounds = point_bounds(assets.shape_paths([result]))
        assert max(abs(a - b) for a, b in zip(actual_bounds, expected_bounds)) < 0.001, (actual_bounds, expected_bounds)
        assert geometry.copy_recipe(group) == recipe and len(geometry.group_copies(group)) == 6
        assert len(bridge._mesh_fn(assets.shape_paths([result])[0]).getCreaseEdges()[0]) == 5
        cmds.undo()
        assert not cmds.objExists(result) and geometry.copy_recipe(group) == recipe
        cmds.redo()
        assert cmds.objExists(result)
    print("HST_GOZ_PASS: combined live pattern and sibling return, mirrored + n-gon round trip, merge/triangulate options, in place (cm, mm), hard edges and per-face materials kept, early Receive blocked, "
          "topology change, rename/regroup, batch undo, face piece")


if __name__ == "__main__":
    try:
        run()
        run_goz()
    finally:
        maya.standalone.uninitialize()
