# Hard Surface Toolkit UI

Compact Maya utility with a dark palette, neutral surfaces and a muted blue accent for selection and the primary action. Qt retains its keyboard behavior, combo arrows and scrollbars. Keep Assets first and group related operations within each tab.

| Token | Value |
| --- | --- |
| Gap | 8 px |
| Body / secondary | 13 / 12 px |
| Control / table row | 28 px |
| Initial dock | 720 × 520 px |
| Minimum content width | 360 px |
| Status : context width | 3 : 2 |

Assets keeps search and display options on the first row, with Smart Unlock, Frame, Isolate and More on the second. Name and count columns have individual default widths. Numeric cells align right. Selection, Details and Scene each have a labeled metric row with extended counts on hover. Details lists roles and export checks (referenced, instanced, with history, not frozen) with object names on hover. The status row splits 3:2 between the last action (error color on failure) and the live context: selected objects, component counts by kind and the scene unit, updated on every tab. Both parts truncate with the full text on hover.

The remaining tabs use collapsible section headings (Qt arrow, click or Space) in a scrollable two-column form; the collapsed state persists per section. Fields grow at compact widths and cap on wide docks. The Measure result shows the rounded value directly on its copy button and confirms copying in the status row. All styling and sizing tokens live in `theme.py`. Use plain text actions, visible keyboard focus, and confirmations for destructive operations. No motion or decorative imagery. Verify via Qt geometry at nine sizes, contrast tests, and a Maya desktop smoke test.

Measure shows a live Size row (World/Local + copy button) refreshed 150 ms after the last selection, transform or mesh edit while the tab is open. Model shows Bevel profile, Width (scene unit suffix), Segments and Depth as one form; edits adjust the last bevel while its mesh is selected. The topology table has Issue, Severity and Count columns, fits all seven issue kinds without scrolling, colors severity with the `error`, `warning` and `muted` tokens, and selects components on click.

Bridge exchange shows Format with a Triangulate checkbox on one row. Export and bake results go to the status row and a History list (six visible rows, newest first, folder on double-click) instead of a modal report; only blocking preflight errors open a report, and warnings ask once.
