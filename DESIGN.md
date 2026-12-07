# Hard Surface Toolkit UI

Compact Maya utility in a calm dark product style (decided 2026-12-07 from the owner's reference): near-black canvas, rounded section cards, filled pill controls without outlines, a segmented pill tab bar whose selected tab is inverted (light fill, dark text), and a light primary pill. A periwinkle accent marks focus, checked boxes and table selection. No gradients, glow or glass: they cost legibility in a Maya dock. Combo, spin and menu arrows are single-color SVG chevrons in `hard_surface_toolkit/icons`. Tabs follow the work order (decided 2026-12-07): Assets, Model (changes mesh shape: Edges, Subdivision, Topology, Normals), Arrange (moves, copies, resizes whole objects: Align and pivot, Mirror, Copy and transform, Objects), Measure (read-only measuring), Bridge. Every action lives in one place; each card owns its own axis control. The tab bar is one segmented track (surface color, pill ends) with an inverted thumb for the selected tab; five tabs fit at 360 px. Palette and density retuned 2026-12-07 for compactness: hover/control contrast 1.30 (was 1.19), pressed 1.70, card labels in the muted color so values and actions lead; tab hover is a pill; chevrons and the reset glyph are generated from the muted token by `theme._write_icons`.

| Token | Value |
| --- | --- |
| Gap | 8 px |
| Body / secondary | 13 / 12 px |
| Control (pill radius 14) / table row | 28 / 26 px |
| Card radius / padding | 14 px / 8 px sides and bottom, 4 px top |
| Card header / reset arrow | 24 / 20 px |
| Value ladder row / drag per step | 24 / 8 px |
| Table and list radius | 10 px |
| Card column min / max / page cap | 400 / 560 / 1600 px |
| Initial dock | 720 × 520 px |
| Minimum content width | 360 px |
| Status : context width | 3 : 2 |

Assets keeps search and display options on the first row, with Smart Unlock, Frame, Isolate and More on the second. Name and count columns have individual default widths. Numeric cells align right. Selection, Details and Scene each have a labeled metric row with extended counts on hover. Details lists roles and export checks (referenced, instanced, with history, not frozen) with object names on hover. The status row splits 3:2 between the last action (error color on failure) and the live context: selected objects, component counts by kind and the scene unit, updated on every tab. Both parts truncate with the full text on hover.

Every QWidget subclass that carries a QSS background sets `WA_StyledBackground`, otherwise Maya's grey shows through. Cards flow into columns: one per 400 px of width (`CARD_COLUMN_MIN`), up to 4, each column at most 560 px, the grid capped at 1600 px and centered; cards keep reading order and hug their content (vertical policy Maximum). The remaining tabs stack collapsible section cards (Qt arrow, click or Space) in a scroll area; each card holds its own two-column form with labels centered on the control height and one shared label width per page (controls start at the same x in every card), and the collapsed state persists per section. Fields grow at compact widths and cap on wide docks. The Measure result shows the rounded value directly on its copy button and confirms copying in the status row. All styling and sizing tokens live in `theme.py`. Use plain text actions, visible keyboard focus, and confirmations for destructive operations. No motion or decorative imagery. Verify via Qt geometry at nine sizes, contrast tests, and a Maya desktop smoke test.

Measure shows a live Size row (World/Local + copy button) refreshed 150 ms after the last selection, transform or mesh edit while the tab is open. Model Edges shows Bevel profile, Width (scene unit suffix), Segments and Depth; edits adjust the last bevel while its mesh is selected. The topology table has Issue, Severity and Count columns, fits all seven issue kinds without scrolling, colors severity with the `error`, `warning` and `muted` tokens, and selects components on click.

Bridge GoZ Send runs the topology check first (no separate Check button). History starts collapsed. Bridge exchange shows Format with a Triangulate checkbox on one row. Export and bake results go to the status row and a History list (six visible rows, newest first, folder on double-click) instead of a modal report; only blocking preflight errors open a report, and warnings ask once.

Clickable controls (buttons, combos, checkboxes, tabs, section headers) show the hand cursor; text fields keep the I-beam. Every control has hover, pressed or open, keyboard focus (accent outline) and disabled states in `theme.py`. XYZ rows use three spin boxes with a 64 px minimum each (`VECTOR_FIELD`). A row whose fields have a default ends with a reset arrow (Unreal style), visible only while a field differs; its width stays reserved so the row never jumps. Middle drag on a number field opens the value ladder (steps 100 to the field's last decimal, current step in the selected color with the live value). The wheel changes a number field or list only after a click focuses it; otherwise it scrolls the page.
