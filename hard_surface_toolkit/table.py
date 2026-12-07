"""Qt asset table with incremental Maya callbacks and lazy detail scans."""

from time import perf_counter

from maya import cmds
from maya.api import OpenMaya as om
from PySide6 import QtCore as Q, QtGui as G, QtWidgets as W

from . import assets
from .theme import COLUMN_MIN, COLUMN_WIDTHS, GAP, PAGE_PAD, ROW_HEIGHT, SMALL_GAP


COLUMNS = ("Asset", "Role", "Verts", "Edges", "Faces", "Tris", "UV shells",
           "Hard edges", "Soft edges", "Locked corners")
TOOLTIPS = {
    6: "UV shells in the current UV set.",
    7: "Edges marked hard by Maya, including borders with a hard flag.",
    8: "Edges marked smooth by Maya, including borders with a smooth flag.",
    9: "Face-vertex corners whose normal ID is locked. Shared IDs count once per corner."
}
DETAIL_START = 6
SLICE_SECONDS = 0.010
IDLE_INTERVAL_MS = 100
RESET_MIN_ROWS = 64     # row changes above max(this, rows / RESET_DIVISOR) reset the model at once
RESET_DIVISOR = 4
TOOLTIP_NAMES = 8


def release_callbacks(callbacks, node_callbacks):
    """Free Maya callbacks. Takes the containers, not the page, so it also runs from `destroyed`."""
    if callbacks:
        om.MMessage.removeCallbacks(callbacks)
        callbacks.clear()
    for ids in node_callbacks.values():
        om.MMessage.removeCallbacks(ids)
    node_callbacks.clear()
METRICS = ("Verts", "Edges", "Faces", "Tris", "UV shells", "Hard", "Soft", "Locked corners")


class AssetModel(Q.QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []

    def rowCount(self, parent=Q.QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=Q.QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def data(self, index, role=Q.Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        value = row.cells[index.column()]
        if role == Q.Qt.ItemDataRole.DisplayRole:
            return f"{value:,}" if isinstance(value, int) else value if value is not None else "–"
        if role == Q.Qt.ItemDataRole.UserRole:
            return -1 if value is None else value
        if role == Q.Qt.ItemDataRole.ToolTipRole:
            return row.path if index.column() == 0 else TOOLTIPS.get(index.column())
        if role == Q.Qt.ItemDataRole.TextAlignmentRole:
            alignment = (Q.Qt.AlignmentFlag.AlignRight if index.column() >= 2
                         else Q.Qt.AlignmentFlag.AlignCenter if index.column() == 1
                         else Q.Qt.AlignmentFlag.AlignLeft)
            return alignment | Q.Qt.AlignmentFlag.AlignVCenter
        return None

    def headerData(self, section, orientation, role=Q.Qt.ItemDataRole.DisplayRole):
        if orientation == Q.Qt.Orientation.Horizontal:
            if role == Q.Qt.ItemDataRole.DisplayRole:
                return COLUMNS[section]
            if role == Q.Qt.ItemDataRole.ToolTipRole:
                return TOOLTIPS.get(section)
            if role == Q.Qt.ItemDataRole.TextAlignmentRole:
                return Q.Qt.AlignmentFlag.AlignLeft | Q.Qt.AlignmentFlag.AlignVCenter
        return None


class AssetFilter(Q.QSortFilterProxyModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.query = ""
        self.role = "All roles"
        self.setSortRole(Q.Qt.ItemDataRole.UserRole)
        self.setSortCaseSensitivity(Q.Qt.CaseSensitivity.CaseInsensitive)

    def filterAcceptsRow(self, source_row, parent):
        item = self.sourceModel().rows[source_row]
        return ((self.role == "All roles" or self.role == item.role)
                and self.query in item.path.casefold())


class ElidedLabel(W.QLabel):
    """One-line label that ends with an ellipsis instead of wrapping or clipping; the tooltip carries the rest."""

    def minimumSizeHint(self):
        return Q.QSize(0, super().minimumSizeHint().height())

    def sizeHint(self):
        return Q.QSize(0, super().sizeHint().height())

    def paintEvent(self, event):
        painter = G.QPainter(self)
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Q.Qt.TextElideMode.ElideRight, rect.width())
        self.style().drawItemText(painter, rect, int(self.alignment()), self.palette(), self.isEnabled(), text,
                                  self.foregroundRole())


class AssetsPage(W.QWidget):
    context_changed = Q.Signal(str)
    geometry_changed = Q.Signal()

    def __init__(self, settings, menu_factory, action_factory, parent=None):
        super().__init__(parent)
        self.setObjectName("hstAssets")
        self.setAttribute(Q.Qt.WidgetAttribute.WA_StyledBackground)  # paint the QSS canvas, not Maya's grey
        self.settings = settings
        self.menu_factory = menu_factory
        self.model = AssetModel(self)
        self.proxy = AssetFilter(self)
        self.proxy.setSourceModel(self.model)
        self.table = W.QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.setAccessibleName("Scene meshes")
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Q.Qt.SortOrder.AscendingOrder)
        self.table.setContextMenuPolicy(Q.Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context)

        self.search = W.QLineEdit(placeholderText="Search assets")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Search assets")
        self.roles = W.QComboBox()
        self.roles.setAccessibleName("Filter by asset role")
        self.roles.addItems(["All roles", *assets.ROLES])
        self.roles.setCurrentText(settings.value("roleFilter", "All roles"))
        self.search.textChanged.connect(self._filter)
        self.roles.currentTextChanged.connect(self._filter)
        self.view_button = W.QPushButton("View")
        self.view_menu = W.QMenu(self.view_button)
        detail = G.QAction("Scan Details", self)
        self.view_menu.addAction(detail)
        detail.setCheckable(True)
        detail.setToolTip("Read UV shells, smoothing flags and locked face-vertex corners.")
        self.detail_check = detail
        detail.setChecked(settings.value("details", False, type=bool))
        detail.toggled.connect(self._detail)
        self.view_menu.addAction("Refresh Statistics", self.refresh)
        columns = W.QMenu("Columns", self.view_menu)
        self.view_menu.addMenu(columns)
        self.view_button.setMenu(self.view_menu)
        self.view_button.setProperty("menuButton", True)
        for column, label in enumerate(COLUMNS[1:], 1):
            entry = columns.addAction(label)
            entry.setCheckable(True)
            entry.toggled.connect(lambda value, index=column: self._column(index, value))
        self.column_menu = columns
        hidden = set(settings.value("hiddenColumns", "3,4,6,7,8,9").split(","))
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(COLUMN_MIN)
        state = settings.value("tableHeaderV2")
        for column, width in enumerate(COLUMN_WIDTHS):
            self.table.setColumnWidth(column, width)
        if isinstance(state, Q.QByteArray):
            header.restoreState(state)
            self.table.sortByColumn(header.sortIndicatorSection(), header.sortIndicatorOrder())
        header.setHighlightSections(False)  # after restoreState, which brings it back; selected rows bolded every header
        for column, entry in enumerate(columns.actions(), 1):
            blocker = Q.QSignalBlocker(entry)
            entry.setChecked(str(column) not in hidden)
            del blocker
            self.table.setColumnHidden(column, not entry.isChecked())
        header.sectionResized.connect(self._save_header)
        header.sortIndicatorChanged.connect(self._save_header)

        tools = W.QHBoxLayout()
        tools.setSpacing(GAP)
        tools.addWidget(self.search, 1)
        tools.addWidget(self.roles)
        tools.addWidget(self.view_button)
        actions = W.QHBoxLayout()
        actions.setSpacing(GAP)
        self.quick_actions = [action_factory(name) for name in ("Smart Unlock", "Frame", "Toggle Isolate")]
        for button in self.quick_actions:
            actions.addWidget(button)
        actions.addStretch()
        self.actions_button = W.QPushButton("More")
        self.actions_button.setAccessibleName("More mesh actions")
        self.action_menu = menu_factory(self.actions_button, False)
        self.actions_button.setMenu(self.action_menu)
        self.actions_button.setProperty("menuButton", True)
        actions.addWidget(self.actions_button)
        self.quick_actions.append(self.actions_button)
        for button in self.quick_actions:
            button.setEnabled(False)
        self.empty = W.QLabel("No polygon meshes in this scene")
        self.empty.setObjectName("hstSecondary")
        self.empty.setAlignment(Q.Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        table_area = W.QWidget()
        self.table_stack = W.QStackedLayout(table_area)
        self.table_stack.addWidget(self.table)
        self.table_stack.addWidget(self.empty)

        self.summary = summary = W.QFormLayout()
        summary.setContentsMargins(0, 0, 0, 0)
        summary.setHorizontalSpacing(GAP)
        summary.setVerticalSpacing(SMALL_GAP)
        # Maya's style defaults to ExpandingFieldsGrow, which left the elided values at their 0 px size hint.
        summary.setFieldGrowthPolicy(W.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        summary.setLabelAlignment(Q.Qt.AlignmentFlag.AlignLeft | Q.Qt.AlignmentFlag.AlignVCenter)
        self.totals = {}
        for label in ("Selection", "Details", "Scene"):
            value = ElidedLabel()
            value.setObjectName("hstSecondary")
            value.setTextFormat(Q.Qt.TextFormat.PlainText)
            value.setAlignment(Q.Qt.AlignmentFlag.AlignLeft | Q.Qt.AlignmentFlag.AlignVCenter)
            summary.addRow(W.QLabel(label, objectName="hstSecondary"), value)
            self.totals[label] = value
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(PAGE_PAD, PAGE_PAD, PAGE_PAD, PAGE_PAD)
        layout.setSpacing(PAGE_PAD)
        layout.addLayout(tools)
        layout.addLayout(actions)
        layout.addWidget(table_area, 1)
        layout.addLayout(summary)

        self.callbacks = []
        self.node_callbacks = {}
        self.keys_by_path = {}
        self.path_by_node = {}
        self.dirty = set()
        self.role_dirty = set()
        self.scene_reset = False
        self.pending = {}
        self.structure_dirty = True
        self.selection_dirty = True
        self.syncing = False
        self.selection_paths = set()
        self.rows_by_path = {}
        self.errors = {}
        self.timer = Q.QTimer(self, interval=IDLE_INTERVAL_MS)
        self.timer.timeout.connect(self._tick)
        self.table.selectionModel().selectionChanged.connect(self._table_selected)
        self.destroyed.connect(lambda *_, c=self.callbacks, n=self.node_callbacks: release_callbacks(c, n))
        self._filter()

    def start(self):
        if self.callbacks:
            return
        self.callbacks.extend([
            om.MEventMessage.addEventCallback("SelectionChanged", self._selection_changed),
            om.MDGMessage.addNodeAddedCallback(self._structure_changed, "mesh"),
            om.MDGMessage.addNodeRemovedCallback(self._structure_changed, "mesh"),
            om.MDagMessage.addAllDagChangesCallback(self._structure_changed),
            om.MSceneMessage.addCallback(om.MSceneMessage.kAfterNew, self._scene_changed),
            om.MSceneMessage.addCallback(om.MSceneMessage.kAfterOpen, self._scene_changed),
            om.MEventMessage.addEventCallback("Undo", self._undo_redo),
            om.MEventMessage.addEventCallback("Redo", self._undo_redo),
            om.MEventMessage.addEventCallback("linearUnitChanged", self._selection_changed),
        ])
        self.refresh()
        self.timer.start()

    def shutdown(self, *_):
        self.timer.stop()
        release_callbacks(self.callbacks, self.node_callbacks)
        self.keys_by_path.clear()

    def refresh(self):
        self._structure_changed()
        self.pending.update(dict.fromkeys(self.rows_by_path))

    def _structure_changed(self, *_):
        self.structure_dirty = True
        self.selection_dirty = True

    def _scene_changed(self, *_):
        self.structure_dirty = True
        self.selection_dirty = True
        self.scene_reset = True

    def _undo_redo(self, *_):
        self._structure_changed()

    def _selection_changed(self, *_):
        self.selection_dirty = True

    def _mesh_dirty(self, node, plug, key):
        attribute = plug.partialName(useLongNames=True, includeNodeName=False)
        if attribute == "intermediateObject":
            self._structure_changed()
        if attribute.startswith(("inMesh", "outMesh", "worldMesh", "pnts", "uvSet",
                                 "currentUVSet", "vertexNormalMethod", "cachedInMesh",
                                 "normals", "edge", "face", "vrts")):
            self.dirty.add(key)

    def _role_changed(self, message, plug, other, key):
        if (message & (om.MNodeMessage.kAttributeSet | om.MNodeMessage.kAttributeAdded
                       | om.MNodeMessage.kAttributeRemoved)):
            if plug.partialName(useLongNames=True, includeNodeName=False) == assets.ROLE_ATTR:
                self.role_dirty.add(key)

    def _watch(self, added, removed):
        """Track callbacks per DAG node from the added/removed paths only."""
        for path in removed:
            self.keys_by_path.pop(path, None)
        nodes = {}
        for path in added:
            item = assets.dag(path)
            chain = []
            while item.length():
                node = item.node()
                key = om.MObjectHandle(node).hashCode()
                nodes[key] = node
                chain.append(key)
                item.pop()
            self.keys_by_path[path] = chain
        needed = set().union(*self.keys_by_path.values())
        self.path_by_node = {}
        for path, chain in self.keys_by_path.items():
            self.path_by_node.setdefault(chain[0], []).append(path)
        for key in self.node_callbacks.keys() - needed:
            om.MMessage.removeCallbacks(self.node_callbacks.pop(key))
        for key in nodes.keys() - self.node_callbacks.keys():
            node = nodes[key]
            callbacks = [om.MNodeMessage.addNameChangedCallback(node, self._structure_changed)]
            if key in self.path_by_node:
                callbacks.append(om.MNodeMessage.addNodeDirtyPlugCallback(node, self._mesh_dirty, key))
                callbacks.append(om.MNodeMessage.addAttributeChangedCallback(node, self._role_changed, key))
            self.node_callbacks[key] = callbacks

    def _asset(self, path):
        return assets.Asset(path, path.rsplit("|", 2)[-2], assets.role(path))

    def _rebuild(self):
        """Apply DAG changes as row inserts/removals; a large change resets the model once."""
        if self.scene_reset:
            self.scene_reset = False
            release_callbacks((), self.node_callbacks)  # node hash codes can be reused by the new scene
            self.keys_by_path.clear()
            self.rows_by_path = {}
            self.model.beginResetModel()
            self.model.rows = []
            self.model.endResetModel()
        paths = set(assets.shape_paths())
        old = self.rows_by_path
        removed = [path for path in old if path not in paths]
        added = sorted(paths - old.keys())
        if not removed and not added:
            return
        self.syncing = True
        try:
            if len(removed) + len(added) > max(RESET_MIN_ROWS, len(self.model.rows) // RESET_DIVISOR):
                self.model.beginResetModel()
                self.model.rows = [row for row in self.model.rows if row.path in paths]
                self.model.rows.extend(self._asset(path) for path in added)
                self.model.endResetModel()
            else:
                for index in sorted((old[path] for path in removed), reverse=True):
                    self.model.beginRemoveRows(Q.QModelIndex(), index, index)
                    del self.model.rows[index]
                    self.model.endRemoveRows()
                if added:
                    start = len(self.model.rows)
                    self.model.beginInsertRows(Q.QModelIndex(), start, start + len(added) - 1)
                    self.model.rows.extend(self._asset(path) for path in added)
                    self.model.endInsertRows()
        finally:
            self.syncing = False
        self.rows_by_path = {row.path: index for index, row in enumerate(self.model.rows)}
        self.pending.update(dict.fromkeys(added))
        self.errors = {path: error for path, error in self.errors.items() if path in self.rows_by_path}
        self.selection_dirty = True
        self._watch(added, removed)

    def _update_roles(self):
        keys, self.role_dirty = self.role_dirty, set()
        self.syncing = True
        try:
            for key in keys:
                for path in self.path_by_node.get(key, ()):
                    index = self.rows_by_path.get(path)
                    if index is not None:
                        self.model.rows[index].role = assets.role(path)
                        cell = self.model.index(index, 1)
                        self.model.dataChanged.emit(cell, cell)
        finally:
            self.syncing = False
        self.selection_dirty = True

    def _tick(self):
        host = self.parentWidget() or self  # keeps the status context live on other tabs
        if not host.isVisible():
            return
        if not (self.structure_dirty or self.selection_dirty or self.dirty or self.pending or self.role_dirty):
            return
        try:
            if self.structure_dirty:
                self.structure_dirty = False
                self._rebuild()
            if self.role_dirty:
                self._update_roles()
            dirty, self.dirty = self.dirty, set()
            if dirty:
                self.geometry_changed.emit()
            for key in dirty:
                self.pending.update(dict.fromkeys(self.path_by_node.get(key, ())))
            if self.selection_dirty:
                self.selection_dirty = False
                self._maya_selected()
            until = perf_counter() + SLICE_SECONDS
            while self.pending and perf_counter() < until:
                path = next(iter(self.pending))
                self.pending.pop(path)
                if path in self.rows_by_path:
                    self._scan(path)
            self._totals()
        except (RuntimeError, TypeError, ValueError) as error:
            self.totals["Scene"].setText("Refresh failed")
            self.totals["Scene"].setToolTip(str(error))

    def _scan(self, path):
        index = self.rows_by_path[path]
        row = self.model.rows[index]
        try:
            row.basic = assets.basic(path)
            row.detail = assets.details(path) if self.detail_check.isChecked() else (None,) * 4
            self.errors.pop(path, None)
        except RuntimeError as error:
            row.detail = (None,) * 4
            self.errors[path] = str(error)
        self.model.dataChanged.emit(self.model.index(index, 2),
                                    self.model.index(index, len(COLUMNS) - 1))

    def selected(self):
        return [self.model.rows[self.proxy.mapToSource(index).row()].path
                for index in self.table.selectionModel().selectedRows()]

    def _table_selected(self, *_):
        if self.syncing:
            return
        paths = self.selected()
        if paths:
            cmds.select(paths, replace=True)
        else:
            cmds.select(clear=True)
        self.selection_dirty = True

    def _maya_selected(self):
        self.selection_paths = set(assets.selection())
        self._details()
        objects, counts = assets.selection_context()
        parts = [f"{objects:,} objects"] if objects else []
        parts += [f"{count:,} {label}" for label, count in counts.items() if count]
        unit = cmds.currentUnit(query=True, linear=True)
        self.context_changed.emit("  ·  ".join([*(parts or ["No selection"]), unit]))
        model = self.table.selectionModel()
        self.syncing = True
        try:
            selected = Q.QItemSelection()
            for path in self.selection_paths:
                index = self.rows_by_path.get(path)
                if index is None:
                    continue
                cell = self.proxy.mapFromSource(self.model.index(index, 0))
                if cell.isValid():
                    selected.select(cell, cell)
            model.select(selected, Q.QItemSelectionModel.SelectionFlag.ClearAndSelect
                         | Q.QItemSelectionModel.SelectionFlag.Rows)
        finally:
            self.syncing = False

    def _details(self):
        label = self.totals["Details"]
        paths = sorted(self.selection_paths)
        if not paths:
            label.setText("–")
            label.setToolTip("Select meshes to see roles and export checks.")
            return
        roles = {}
        for path in paths:
            index = self.rows_by_path.get(path)
            name = self.model.rows[index].role if index is not None else assets.role(path)
            roles[name] = roles.get(name, 0) + 1
        found = assets.flags(paths)
        issues = [(text, found[key]) for key, text in assets.FLAG_LABELS if found[key]]
        label.setText("  ·  ".join([*(f"{role} {count:,}" for role, count in roles.items()),
                                    *(f"{len(items):,} {text}" for text, items in issues)] or ["Ready"]))
        tooltip = [f"{text}: " + ", ".join(path.rsplit("|", 2)[-2] for path in items[:TOOLTIP_NAMES])
                   + (f" and {len(items) - TOOLTIP_NAMES:,} more" if len(items) > TOOLTIP_NAMES else "")
                   for text, items in issues]
        label.setToolTip("\n".join(tooltip) or "No history, instances, references or unfrozen transforms.")

    def _totals(self):
        groups = (("Selection", [self.model.rows[self.rows_by_path[path]]
                                 for path in self.selection_paths & self.rows_by_path.keys()]),
                  ("Scene", self.model.rows))
        metrics = len(METRICS) if self.detail_check.isChecked() else DETAIL_START - 2
        for button in self.quick_actions:
            button.setEnabled(bool(self.selection_paths))
        empty = self.proxy.rowCount() == 0
        self.empty.setText("No matching assets" if self.model.rows else "No polygon meshes in this scene")
        self.table_stack.setCurrentWidget(self.empty if empty else self.table)
        for label, rows in groups:
            values = []
            for offset, name in enumerate(METRICS[:metrics], 2):
                numbers = [row.cells[offset] for row in rows]
                values.append("–" if any(item is None for item in numbers) else f"{sum(numbers):,}")
            count = f"{len(rows):,} mesh" + ("" if len(rows) == 1 else "es")
            compact = "  ·  ".join((count, f"{values[0]} verts", f"{values[3]} tris"))
            tooltip = [count, *(f"{name}: {value}" for name, value in zip(METRICS, values))]
            if label == "Scene" and self.pending:
                compact += f"  ·  Scanning {len(self.pending):,}"
            if label == "Scene" and self.errors:
                compact += f"  ·  {len(self.errors)} unavailable"
                tooltip.extend(f"{path}: {error}" for path, error in self.errors.items())
            self.totals[label].setText(compact)
            self.totals[label].setToolTip("\n".join(tooltip))

    def _filter(self, *_):
        self.syncing = True
        try:
            self.proxy.query = self.search.text().strip().casefold()
            self.proxy.role = self.roles.currentText()
            self.proxy.invalidate()
        finally:
            self.syncing = False
        self.settings.setValue("roleFilter", self.proxy.role)
        self.selection_dirty = True

    def _detail(self, value):
        self.settings.setValue("details", value)
        if value and all(self.table.isColumnHidden(index) for index in range(DETAIL_START, len(COLUMNS))):
            for entry in self.column_menu.actions()[DETAIL_START - 1:]:
                entry.setChecked(True)
        self.refresh()

    def _column(self, index, value):
        self.table.setColumnHidden(index, not value)
        self.settings.setValue("hiddenColumns", ",".join(str(col) for col in range(1, len(COLUMNS))
                                                        if self.table.isColumnHidden(col)))
        self._save_header()

    def _save_header(self, *_):
        self.settings.setValue("tableHeaderV2", self.table.horizontalHeader().saveState())

    def _context(self, pos):
        index = self.table.indexAt(pos)
        if not index.isValid():
            return
        if not self.table.selectionModel().isRowSelected(index.row(), Q.QModelIndex()):
            self.table.selectRow(index.row())
        menu = self.menu_factory(self)
        menu.exec(self.table.viewport().mapToGlobal(pos))
        menu.deleteLater()
