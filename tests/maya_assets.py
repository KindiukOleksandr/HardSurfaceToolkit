"""Assets table lifecycle, incremental updates and edit guards. Run in mayapy."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from PySide6 import QtCore, QtTest, QtWidgets

APP = QtWidgets.QApplication([])
import maya.standalone
maya.standalone.initialize(name="python")
from maya import cmds
from shiboken6 import delete

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hard_surface_toolkit import assets, bridge, geometry
from hard_surface_toolkit.table import AssetsPage, COLUMN_INDEX, _format_updated, _parse_hidden_columns

COUNT = 2000
RENAME_BUDGET_S = 0.05
OP_BUDGET_S = 0.15   # group / reparent of one node in a COUNT-mesh scene, Maya command included
BUILD_BUDGET_S = 3.0


def drain(page):
    while (page.structure_dirty or page.selection_dirty or page.dirty
           or page.transform_dirty or page.pending or page.role_dirty):
        page._tick()


def make_page(settings):
    return AssetsPage(settings, lambda *_: QtWidgets.QMenu(), lambda name: QtWidgets.QPushButton(name), lambda fn: fn())


def run(folder):
    settings = QtCore.QSettings(str(Path(folder) / "a.ini"), QtCore.QSettings.Format.IniFormat)
    for index in range(COUNT):
        group = cmds.group(empty=True, name=f"grp{index}")
        cmds.parent(cmds.polyCube(name=f"part{index}_LP")[0], group)
    page = make_page(settings)
    page.show()
    start = perf_counter()
    page.start()
    drain(page)
    build_s = perf_counter() - start
    assert page.model.rowCount() == COUNT and len(page.by_shape) == COUNT
    assert build_s < BUILD_BUDGET_S, build_s
    group = page.nodes["|grp7"]
    assert group.asset is None and [child.name for child in group.children] == ["part7_LP"]
    assert group.sums()[0] == 8 and group.cells()[2] == 8, "group must sum its meshes"
    resets = []
    page.model.modelReset.connect(lambda: resets.append(1))

    start = perf_counter()
    cmds.rename("part7_LP", "renamed_HP")
    drain(page)
    rename_s = perf_counter() - start
    assert not resets and page.model.rowCount() == COUNT
    node = page.by_shape["|grp7|renamed_HP|renamed_HPShape"]
    assert (node.name, node.asset.role, node.asset.basic[0]) == ("renamed_HP", "HP", 8)
    assert all(n.asset.basic[0] == 8 for n in page.by_shape.values()), "stats lost on incremental update"
    assert rename_s < RENAME_BUDGET_S, rename_s

    cmds.select("|grp9|part9_LP")
    drain(page)
    start = perf_counter()
    page.group()
    drain(page)
    group_s = perf_counter() - start
    assert not resets and "|grp9|group1|part9_LP" in page.nodes, sorted(page.nodes)[:5]
    start = perf_counter()
    page.reparent(["|grp9|group1|part9_LP"], "")
    drain(page)
    reparent_s = perf_counter() - start
    assert not resets and "|part9_LP" in page.nodes and page.model.rowCount() == COUNT + 1
    assert max(group_s, reparent_s) < OP_BUDGET_S, (group_s, reparent_s)

    shape = "|grp3|part3_LP|part3_LPShape"
    bridge.tag([shape], "SRC")
    drain(page)
    assert page.by_shape[shape].asset.role == "SRC" and not resets
    cmds.undo()
    drain(page)
    assert page.by_shape[shape].asset.role == "LP"
    cmds.setAttr(shape + "." + assets.ROLE_ATTR, "CAGE", type="string")
    drain(page)
    assert page.by_shape[shape].asset.role == "CAGE"
    cmds.deleteAttr(shape + "." + assets.ROLE_ATTR)
    drain(page)
    assert page.by_shape[shape].asset.role == assets.role(shape)
    cmds.undo()
    drain(page)
    assert page.by_shape[shape].asset.role == "CAGE"
    bridge.tag([shape], "LP")
    drain(page)

    cmds.delete("grp5")
    cmds.polySphere(name="ball_HP")
    drain(page)
    assert page.model.rowCount() == COUNT + 1 and not resets
    assert page.by_shape["|ball_HP|ball_HPShape"].asset.basic[0] > 8
    assert page.node_callbacks.keys() == page.path_by_node.keys()

    cmds.file(new=True, force=True)
    page._scene_changed()
    cmds.polyCube(name="fresh_LP")
    drain(page)
    assert page.model.rowCount() == 1 and len(page.node_callbacks) == 1
    fresh = "|fresh_LP|fresh_LPShape"
    bridge.tag([fresh], "HP")
    drain(page)
    assert page.model.root.children[0].asset.role == "HP", "node callbacks not rewired after scene change"

    callbacks, node_callbacks = page.callbacks, page.node_callbacks
    assert callbacks and node_callbacks
    delete(page)
    APP.processEvents()
    assert not callbacks and not node_callbacks, "callbacks leaked after widget deletion"
    return build_s, rename_s, group_s, reparent_s


def hierarchy(folder):
    """Outliner edits from the tree: selection both ways, keys, rename, drag reparent, undo, filter."""
    cmds.file(new=True, force=True)
    settings = QtCore.QSettings(str(Path(folder) / "h.ini"), QtCore.QSettings.Format.IniFormat)
    for name in ("a", "b", "c"):
        cmds.polyCube(name=name)
    camera = cmds.camera(name="rig")[0]
    cmds.parent(cmds.polyCube(name="lens")[0], camera)
    two = cmds.polyCube(name="two")[0]
    extra = cmds.listRelatives(cmds.polyCube(name="donor")[0], shapes=True, fullPath=True)[0]
    cmds.parent(extra, two, shape=True, relative=True)
    cmds.delete("donor")
    page = make_page(settings)
    page.show()
    page.start()
    drain(page)
    model, tree = page.model, page.tree
    root = {node.name for node in model.root.children}
    assert root == {"a", "b", "c", "lens", "two"}, root  # camera stays out, its mesh moves up
    assert [child.name for child in page.nodes["|two"].children] == ["donorShape"], "second shape under one transform"

    def cell(path):
        return page.proxy.mapFromSource(model.index_of(page.nodes[path]))

    tree.selectionModel().select(cell("|a"), QtCore.QItemSelectionModel.SelectionFlag.ClearAndSelect
                                 | QtCore.QItemSelectionModel.SelectionFlag.Rows)
    assert cmds.ls(selection=True, long=True) == ["|a"], "tree selection must select in Maya"
    cmds.select("|a", "|b")
    drain(page)
    assert sorted(page.selected()) == ["|a", "|b"], "Maya selection must select in the tree"

    QtTest.QTest.keyClick(tree, QtCore.Qt.Key.Key_G, QtCore.Qt.KeyboardModifier.ControlModifier)
    drain(page)
    group = next(node for node in model.root.children if node.asset is None)
    assert sorted(child.name for child in group.children) == ["a", "b"], "Ctrl+G must group the selection"
    assert group.sums()[0] == 16
    cmds.undo()
    drain(page)
    assert {"|a", "|b"} <= page.nodes.keys() and not any(n.asset is None for n in model.root.children), "group not one undo"
    cmds.redo()
    drain(page)
    group_path = group.path

    page.proxy.setData(cell(group_path), "crate")  # the view edits through the proxy
    drain(page)
    assert "|crate|a" in page.nodes

    data = model.mimeData([model.index_of(page.nodes["|c"])])
    model.dropMimeData(data, QtCore.Qt.DropAction.MoveAction, -1, 0, model.index_of(page.nodes["|crate"]))
    drain(page)
    assert "|crate|c" in page.nodes, "drop must reparent"
    model.dropMimeData(model.mimeData([model.index_of(page.nodes["|crate|c"])]),
                       QtCore.Qt.DropAction.MoveAction, -1, 0, QtCore.QModelIndex())
    drain(page)
    assert "|c" in page.nodes, "drop on empty space must parent to the world"

    page.search.setText("lens")
    drain(page)
    assert page.proxy.rowCount() == 1
    page.search.setText("a")
    drain(page)
    assert cell("|crate|a").isValid(), "group must stay while a child matches"
    page.search.clear()
    drain(page)

    cmds.select("|crate")
    drain(page)
    page.toggle_visibility()
    assert not cmds.getAttr("|crate.visibility")
    assert model.data(model.index_of(page.nodes["|crate"]), QtCore.Qt.ItemDataRole.ForegroundRole) is not None
    page.toggle_visibility()
    page.duplicate()
    drain(page)
    assert "|crate1|a" in page.nodes
    cmds.select("|crate")
    drain(page)
    page.ungroup()
    drain(page)
    assert {"|a", "|b"} <= page.nodes.keys() and "|crate" not in page.nodes
    cmds.select("|a")
    drain(page)
    page.delete()
    drain(page)
    assert "|a" not in page.nodes
    cmds.undo()
    drain(page)
    assert "|a" in page.nodes and page.by_shape["|a|aShape"].asset.basic[0] == 8
    try:
        cmds.select(clear=True)
        drain(page)
        page.group()
    except ValueError:
        pass
    else:
        raise AssertionError("group with nothing selected was not refused")
    delete(page)
    APP.processEvents()


def context():
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="crate_cage")[0]
    clean = cmds.polyCube(name="clean")[0]
    cmds.delete(clean, constructionHistory=True)
    cmds.move(1, 0, 0, cube)
    assert assets.role(cmds.listRelatives(cube, shapes=True, fullPath=True)[0]) == "CAGE"
    cmds.select(cube + ".e[0:3]", cube + ".f[1]", clean)
    objects, counts = assets.selection_context()
    assert (objects, counts["edges"], counts["faces"], counts["vertices"]) == (1, 4, 1, 0), counts
    found = assets.flags(assets.shape_paths([cube, clean]))
    assert [len(found[key]) for key in ("history", "transform", "referenced", "instanced")] == [1, 1, 0, 0], found
    cmds.instance(clean)
    assert len(assets.flags(assets.shape_paths([clean]))["instanced"]) == 1


def guards(folder):
    cmds.file(new=True, force=True)
    cube = cmds.polyCube(name="edit")[0]
    try:
        with assets.undo("Rollback probe"):
            cmds.move(5, 0, 0, cube, relative=True)
            raise ValueError("probe")
    except ValueError:
        pass
    assert cmds.getAttr(cube + ".translateX") == 0, "partial edit was not rolled back"

    reference = str(Path(folder) / "ref.ma")
    cmds.file(rename=reference)
    cmds.file(save=True, type="mayaAscii")
    cmds.file(new=True, force=True)
    cmds.file(reference, reference=True, namespace="r")
    shapes = assets.shape_paths()
    for operation in (lambda: geometry.freeze_transforms(shapes),
                      lambda: assets.batch(shapes, "Delete History")):
        try:
            operation()
        except ValueError as error:
            assert "referenced" in str(error), error
        else:
            raise AssertionError("edit on a referenced mesh was not refused")


def updated_goz(folder):
    """GoZ replacement keeps DAG names but may replace the watched Maya node."""
    cmds.file(new=True, force=True)
    source = cmds.polyCube(name="existing_asset")[0]
    shape = cmds.listRelatives(source, shapes=True, fullPath=True)[0]
    settings = QtCore.QSettings(str(Path(folder) / "goz.ini"), QtCore.QSettings.Format.IniFormat)
    page = make_page(settings)
    page.show()
    page.start()
    drain(page)
    try:
        for create in (cmds.polyCube, cmds.polySphere, cmds.polySphere):
            previous = page.by_shape[shape].latest_updated()
            copy = create()[0]
            cmds.move(0, 2, 0, copy + ".vtx[0]", relative=True)
            bridge._goz_replace(shape, copy)
            drain(page)
            stamp = page.by_shape[shape].latest_updated()
            assert stamp is not None and (previous is None or stamp > previous), (create, previous, stamp)
            assert page.by_shape[shape].asset.basic[0] == cmds.polyEvaluate(shape, vertex=True)
    finally:
        delete(page)
        APP.processEvents()


def updated_sorting(folder):
    """Updated column: live tracking (create/move/edit/role/group), sorting, legacy settings migration, save/reopen."""
    assert _parse_hidden_columns("3,4,6,7,8,9") == {
        "edges", "faces", "uv_shells", "hard_edges", "soft_edges", "locked_corners"}
    assert "updated" not in _parse_hidden_columns("3,4,6,7,8,9")
    assert _format_updated(None) == "–"
    assert len(_format_updated(1_700_000_000.0, now=1_700_000_060.0)) == 5  # HH:MM same day

    cmds.file(new=True, force=True)
    grp = cmds.group(empty=True, name="grp_old")
    cmds.parent(cmds.polyCube(name="mesh_a")[0], grp)
    cmds.polyCube(name="mesh_b")
    cmds.polyCube(name="mesh_c")

    settings = QtCore.QSettings(str(Path(folder) / "u.ini"), QtCore.QSettings.Format.IniFormat)
    settings.setValue("hiddenColumns", "3,4,6,7,8,9")  # verify legacy migration keeps Updated visible
    page = make_page(settings)
    page.show()
    page.start()
    drain(page)

    updated_col = COLUMN_INDEX["updated"]
    assert not page.tree.isColumnHidden(updated_col), "Updated column should be visible after legacy migration"
    assert page.nodes["|mesh_b"].latest_updated() is None, "pre-existing nodes must not be stamped on initial load"
    assert page.model.data(page.model.index_of(page.nodes["|mesh_b"], updated_col)) == "–"

    # Sort newest first: unedited nodes stay in natural order
    page.tree.sortByColumn(updated_col, QtCore.Qt.SortOrder.DescendingOrder)

    def top_order():
        return [page._node(page.proxy.index(r, 0)).name for r in range(page.proxy.rowCount())]

    # 1. Create a new mesh -> gets timestamp and sorts to top
    cmds.polyCube(name="mesh_new")
    drain(page)
    ts_new = page.nodes["|mesh_new"].latest_updated()
    assert ts_new is not None and ts_new > 0
    assert top_order()[0] == "mesh_new", top_order()

    # 2. Transform edit on mesh_b -> bumps past mesh_new
    page._stamp(page.nodes["|mesh_new"], ts_new - 60.0)
    cmds.move(2.0, 0.0, 0.0, "|mesh_b")
    drain(page)
    ts_b = page.nodes["|mesh_b"].latest_updated()
    assert ts_b is not None and ts_b > page.nodes["|mesh_new"].latest_updated()
    assert top_order()[:2] == ["mesh_b", "mesh_new"], top_order()

    # 3. Geometry edit on mesh_a inside grp_old -> group inherits newest timestamp and floats to top
    page._stamp(page.nodes["|mesh_b"], ts_b - 30.0)
    cmds.move(0.0, 1.0, 0.0, "|grp_old|mesh_a.vtx[0]", relative=True)
    drain(page)
    ts_a = page.nodes["|grp_old|mesh_a"].latest_updated()
    assert ts_a is not None and page.nodes["|grp_old"].latest_updated() == ts_a
    assert top_order()[0] == "grp_old", top_order()
    assert top_order()[-1] == "mesh_c", top_order()  # still unedited

    # 4. Persist via fileInfo on save, reopen in a clean session, verify timestamps & sort survive
    scene_file = str(Path(folder) / "updated_scene.ma")
    cmds.file(rename=scene_file)
    cmds.file(save=True, type="mayaAscii")
    saved_a, saved_b = ts_a, page.nodes["|mesh_b"].latest_updated()
    delete(page)
    APP.processEvents()

    cmds.file(new=True, force=True)
    cmds.file(scene_file, open=True, force=True)
    page2 = make_page(settings)
    page2.show()
    page2.start()
    drain(page2)
    page2.tree.sortByColumn(updated_col, QtCore.Qt.SortOrder.DescendingOrder)
    assert abs(page2.nodes["|grp_old"].latest_updated() - saved_a) < 0.01
    assert abs(page2.nodes["|mesh_b"].latest_updated() - saved_b) < 0.01
    assert page2.nodes["|mesh_c"].latest_updated() is None
    reopened_order = [page2._node(page2.proxy.index(r, 0)).name for r in range(page2.proxy.rowCount())]
    assert reopened_order[0] == "grp_old" and reopened_order[-1] == "mesh_c", reopened_order
    delete(page2)
    APP.processEvents()


if __name__ == "__main__":
    try:
        with TemporaryDirectory() as folder:
            build, rename, group, move = run(folder)
            hierarchy(folder)
            updated_sorting(folder)
            updated_goz(folder)
            guards(folder)
            context()
        print(f"HST_ASSETS_PASS: {COUNT} meshes, build {build:.2f} s, rename {rename * 1000:.1f} ms, "
              f"group {group * 1000:.1f} ms, reparent {move * 1000:.1f} ms without reset; hierarchy edits, keys, "
              "drop, filter, undo, roles, updated sorting & persistence, scene change, callback release, guards, context, flags, CAGE")
    finally:
        maya.standalone.uninitialize()
