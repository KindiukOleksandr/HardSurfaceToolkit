# Hard Surface Toolkit

Read `README.md`, `DESIGN.md` for UI changes, and the latest entry in `SESSION_LOG.md`.

| Owner | Scope |
| --- | --- |
| `hard_surface_toolkit/assets.py`, `table.py` | Maya mesh census, statistics cache, selection sync and batch actions |
| `hard_surface_toolkit/normals.py` | Smart Unlock analysis, transaction and shading drift |
| `hard_surface_toolkit/geometry.py`, `units.py` | Measure and Model operations |
| `hard_surface_toolkit/bridge.py`, `zbrush_plugin/` | Manual exchange, version manifests, pairing, references and the ZBrush GoZ receiver |
| `hard_surface_toolkit/tools.py` | Tools tab: copied shelf buttons, run, reorder, add, remove, icon size |
| `hard_surface_toolkit/ui.py`, `theme.py`, `dock.py`, installer | UI, design tokens, workspace restore, preferences and Shelf |
| `README.md` / `DESIGN.md` / `SESSION_LOG.md` | User workflow / UI design / verification and limits (older log rows: `docs/archive/`) |

Call Maya APIs on its main thread. Verify related tests with Maya 2026 mayapy and an isolated preference directory. Keep the installation at its fixed path for Maya workspace restore.
