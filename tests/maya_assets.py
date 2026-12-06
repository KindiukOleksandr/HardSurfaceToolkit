"""Assets table lifecycle, incremental updates and edit guards. Run in mayapy."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from PySide6 import QtCore, QtWidgets

APP = QtWidgets.QApplication([])
import maya.standalone
maya.standalone.initialize(name="python")
from maya import cmds
from shiboken6 import delete

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hard_surface_toolkit import assets, bridge, geometry
from hard_surface_toolkit.table import AssetsPage

COUNT = 2000
RENAME_BUDGET_S = 0.05


def drain(page):
    while page.structure_dirty or page.selection_dirty or page.dirty or page.pending or page.role_dirty:
        page._tick()


def run(folder):
    settings = QtCore.QSettings(str(Path(folder) / "a.ini"), QtCore.QSettings.Format.IniFormat)
    for index in range(COUNT):
        group = cmds.group(empty=True, name=f"grp{index}")
        cmds.parent(cmds.polyCube(name=f"part{index}_LP")[0], group)
    page = AssetsPage(settings, lambda *_: QtWidgets.QMenu(), lambda name: QtWidgets.QPushButton(name))
    page.show()
    page.start()
    drain(page)
    assert page.model.rowCount() == COUNT
    resets = []
    page.model.modelReset.connect(lambda: resets.append(1))

    start = perf_counter()
    cmds.rename("part7_LP", "renamed_HP")
    drain(page)
    rename_s = perf_counter() - start
    assert not resets and page.model.rowCount() == COUNT
    row = page.model.rows[page.rows_by_path["|grp7|renamed_HP|renamed_HPShape"]]
    assert (row.name, row.role, row.basic[0]) == ("renamed_HP", "HP", 8)
    assert all(r.basic[0] == 8 for r in page.model.rows), "stats lost on incremental update"
    assert rename_s < RENAME_BUDGET_S, rename_s

    shape = "|grp3|part3_LP|part3_LPShape"
    bridge.tag([shape], "SRC")
    drain(page)
    assert page.model.rows[page.rows_by_path[shape]].role == "SRC" and not resets
    cmds.undo()
    drain(page)
    assert page.model.rows[page.rows_by_path[shape]].role == "LP"

    cmds.delete("grp5")
    cmds.polySphere(name="ball_HP")
    drain(page)
    assert page.model.rowCount() == COUNT and not resets
    assert page.model.rows[page.rows_by_path["|ball_HP|ball_HPShape"]].basic[0] > 8
    assert len(page.node_callbacks) == len(set().union(*page.keys_by_path.values()))

    cmds.file(new=True, force=True)
    page._scene_changed()
    cmds.polyCube(name="fresh_LP")
    drain(page)
    assert page.model.rowCount() == 1 and len(page.node_callbacks) == 2
    fresh = "|fresh_LP|fresh_LPShape"
    bridge.tag([fresh], "HP")
    drain(page)
    assert page.model.rows[0].role == "HP", "node callbacks not rewired after scene change"

    callbacks, node_callbacks = page.callbacks, page.node_callbacks
    assert callbacks and node_callbacks
    delete(page)
    APP.processEvents()
    assert not callbacks and not node_callbacks, "callbacks leaked after widget deletion"
    return rename_s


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


if __name__ == "__main__":
    try:
        with TemporaryDirectory() as folder:
            seconds = run(folder)
            guards(folder)
            context()
        print(f"HST_ASSETS_PASS: {COUNT} meshes, rename {seconds * 1000:.1f} ms without reset, roles, "
              "scene change, callback release, undo rollback, referenced guards, context, flags, CAGE")
    finally:
        maya.standalone.uninitialize()
