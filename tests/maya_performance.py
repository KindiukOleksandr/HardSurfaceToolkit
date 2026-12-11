"""Paired Maya 2026 workload timings. Run in mayapy with isolated prefs and offscreen Qt."""

import cProfile
import json
import math
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

import maya.standalone
from PySide6 import QtCore, QtWidgets

APP = QtWidgets.QApplication([])
maya.standalone.initialize(name="python")
from maya import cmds

from hard_surface_toolkit import assets, geometry
from hard_surface_toolkit.table import AssetsPage


def profile(operation, samples=21):
    for index in range(3):
        operation(index)
    times = []
    for index in range(samples):
        start = perf_counter()
        operation(index + 3)
        times.append((perf_counter() - start) * 1000)
    return [round(value, 3) for value in (median(times), sorted(times)[math.ceil(0.95 * samples) - 1])]


def measure():
    results = {}
    for count in (6, 60):
        cmds.file(new=True, force=True)
        cmds.currentUnit(linear="cm")
        blade = cmds.polyCube(width=8.493, height=.102, depth=.259, subdivisionsX=51)[0]
        ring = geometry.copy_transform(assets.shape_paths([blade]), count=count - 1, space="Object",
                                       radial=dict(axis="X", twist=100, radius=.451))
        original = geometry.radial_edit_source(ring)

        def edit(index):
            cmds.move(0, 0.0125 * (-1 if index % 2 else 1), 0, original + ".vtx[0]", relative=True)
            geometry.radial_source_state(ring)
            geometry.refresh_radial_source(ring)

        results[f"source_idle_{count}"] = profile(lambda _: geometry.radial_source_state(ring))
        results[f"source_edit_{count}"] = profile(edit)
        results[f"twist_{count}"] = profile(
            lambda index: geometry.apply_copy_patch(ring, {("radial", "twist"): 102 + index % 2}))
        results[f"count_{count}"] = profile(
            lambda index: geometry.apply_copy_patch(ring, {"count": count - 1 + index % 2}))
        assert len(geometry.group_copies(ring)) in (count, count + 1)

    # The Count benchmark alternates 60/61. Reset the Assets fixture to exactly 60.
    geometry.apply_copy_patch(ring, {"count": 59})
    assert len(geometry.group_copies(ring)) == 60
    with TemporaryDirectory() as folder:
        parent = cmds.group(empty=True, name="Parts")
        cubes = [cmds.polyCube(name=f"fixture{index}")[0] for index in range(2000)]
        cmds.parent(*cubes, parent)
        settings = QtCore.QSettings(str(Path(folder) / "a.ini"), QtCore.QSettings.Format.IniFormat)
        page = AssetsPage(settings, lambda *_: QtWidgets.QMenu(), lambda name: QtWidgets.QPushButton(name), lambda fn: fn())
        page.show()
        page.start()
        while page.pending or page.structure_dirty or page.selection_dirty:
            page._tick()

        def select(index):
            cmds.select(cubes[index % len(cubes)], replace=True)

        def select_with_assets(index):
            select(index)
            page._tick()

        results["assets_idle_tick"] = profile(lambda _: page._tick())
        results["assets_selection_on"] = profile(select_with_assets)
        results["assets_source_edit_on"] = profile(lambda index: (edit(index), page._tick()))
        if os.environ.get("HST_PROFILE_ASSETS"):
            profiler = cProfile.Profile()
            profiler.enable()
            for index in range(12):
                edit(index)
                page._tick()
            profiler.disable()
            profiler.dump_stats(os.environ["HST_PROFILE_ASSETS"])
        page.shutdown()
        results["assets_selection_off"] = profile(select)
        results["assets_source_edit_off"] = profile(edit)
    return results


if __name__ == "__main__":
    try:
        print("HST_PERF " + json.dumps(measure(), sort_keys=True))
    finally:
        maya.standalone.uninitialize()
