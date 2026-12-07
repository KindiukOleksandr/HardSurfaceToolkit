"""Outliner-style asset tree with incremental Maya callbacks, hierarchy edits and lazy detail scans."""

from time import perf_counter

from maya import cmds
from maya.api import OpenMaya as om
from PySide6 import QtCore as Q, QtGui as G, QtWidgets as W

from . import assets
from .theme import COLORS, COLUMN_MIN, COLUMN_WIDTHS, GAP, PAGE_PAD, ROW_HEIGHT, SMALL_GAP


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
HEADER_KEY = "treeHeader"
EMPTY_SCENE = "No groups or polygon meshes in this scene"
SHORTCUTS = {"Rename": "F2", "Group": "Ctrl+G", "Ungroup": "Ctrl+Shift+G", "Duplicate": "Ctrl+D",
             "Hide or Show": "H", "Delete": "Del"}


def release_callbacks(callbacks, node_callbacks):
    """Free Maya callbacks. Takes the containers, not the page, so it also runs from `destroyed`."""
    if callbacks:
        om.MMessage.removeCallbacks(callbacks)
        callbacks.clear()
    for ids in node_callbacks.values():
        om.MMessage.removeCallbacks(ids)
    node_callbacks.clear()
METRICS = ("Verts", "Edges", "Faces", "Tris", "UV shells", "Hard", "Soft", "Locked corners")
# Built once: the view asks flags() for every row on each relayout and PySide6 enum "|" is slow.
ROW_FLAGS = (Q.Qt.ItemFlag.ItemIsEnabled | Q.Qt.ItemFlag.ItemIsSelectable
             | Q.Qt.ItemFlag.ItemIsDragEnabled | Q.Qt.ItemFlag.ItemIsDropEnabled)
NAME_FLAGS = ROW_FLAGS | Q.Qt.ItemFlag.ItemIsEditable


class Node:
    """One outliner row: a group (transform without shapes) or a mesh transform; extra mesh shapes are child nodes."""
    __slots__ = ("path", "name", "parent", "children", "asset", "total")

    def __init__(self, path, parent, asset=None):
        self.path, self.name, self.parent, self.children, self.asset, self.total = (
            path, path.rsplit("|", 1)[-1], parent, [], asset, None)

    def sums(self):
        """Statistics of this node and everything under it; None where any part is not scanned yet."""
        if self.total is None:
            parts = [self.asset.cells[2:]] if self.asset else []
            parts += [child.sums() for child in self.children]
            self.total = tuple(None if any(part[i] is None for part in parts) else sum(part[i] for part in parts)
                               for i in range(len(METRICS)))
        return self.total

    def cells(self):
        if self.asset:
            return (self.name, *self.asset.cells[1:])
        return (self.name, "", *self.sums())


class AssetModel(Q.QAbstractItemModel):
    MIME = "application/x-hst-dag-paths"

    def __init__(self, parent, rename, drop):
        super().__init__(parent)
        self.root = Node("", None)
        self.rename, self.drop = rename, drop

    def node(self, index):
        return index.internalPointer() if index.isValid() else self.root

    def index_of(self, node, column=0):
        if node is self.root:
            return Q.QModelIndex()
        return self.createIndex(node.parent.children.index(node), column, node)

    def index(self, row, column, parent=Q.QModelIndex()):
        children = self.node(parent).children
        return self.createIndex(row, column, children[row]) if 0 <= row < len(children) else Q.QModelIndex()

    def parent(self, index):
        return self.index_of(index.internalPointer().parent) if index.isValid() else Q.QModelIndex()

    def rowCount(self, parent=Q.QModelIndex()):
        return 0 if parent.column() > 0 else len(self.node(parent).children)

    def columnCount(self, parent=Q.QModelIndex()):
        return len(COLUMNS)

    def data(self, index, role=Q.Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        node, column = index.internalPointer(), index.column()
        if role == Q.Qt.ItemDataRole.SizeHintRole:
            return Q.QSize(0, ROW_HEIGHT)
        if role == Q.Qt.ItemDataRole.ForegroundRole:
            return None if visible(node.path) else G.QColor(COLORS["disabled"])  # like the Outliner's hidden objects
        if role == Q.Qt.ItemDataRole.EditRole and column == 0:
            return node.name
        value = node.cells()[column]
        if role == Q.Qt.ItemDataRole.DisplayRole:
            return f"{value:,}" if isinstance(value, int) else value if value is not None else "–"
        if role == Q.Qt.ItemDataRole.UserRole:
            return -1 if value is None else value
        if role == Q.Qt.ItemDataRole.ToolTipRole:
            return node.path if column == 0 else TOOLTIPS.get(column)
        if role == Q.Qt.ItemDataRole.TextAlignmentRole:
            alignment = (Q.Qt.AlignmentFlag.AlignRight if column >= 2
                         else Q.Qt.AlignmentFlag.AlignCenter if column == 1
                         else Q.Qt.AlignmentFlag.AlignLeft)
            return alignment | Q.Qt.AlignmentFlag.AlignVCenter
        return None

    def setData(self, index, value, role=Q.Qt.ItemDataRole.EditRole):
        if index.isValid() and index.column() == 0 and role == Q.Qt.ItemDataRole.EditRole:
            self.rename(index.internalPointer(), str(value))
        return False  # the DAG callback rebuilds the row under its new path

    def flags(self, index):
        if not index.isValid():
            return Q.Qt.ItemFlag.ItemIsDropEnabled  # dropping on empty space parents to the world
        return NAME_FLAGS if index.column() == 0 else ROW_FLAGS

    def headerData(self, section, orientation, role=Q.Qt.ItemDataRole.DisplayRole):
        if orientation == Q.Qt.Orientation.Horizontal:
            if role == Q.Qt.ItemDataRole.DisplayRole:
                return COLUMNS[section]
            if role == Q.Qt.ItemDataRole.ToolTipRole:
                return TOOLTIPS.get(section)
            if role == Q.Qt.ItemDataRole.TextAlignmentRole:
                return Q.Qt.AlignmentFlag.AlignLeft | Q.Qt.AlignmentFlag.AlignVCenter
        return None

    def mimeTypes(self):
        return [self.MIME]

    def mimeData(self, indexes):
        data = Q.QMimeData()
        paths = dict.fromkeys(index.internalPointer().path for index in indexes if index.isValid())
        data.setData(self.MIME, "\n".join(paths).encode())
        return data

    def supportedDropActions(self):
        return Q.Qt.DropAction.MoveAction

    def dropMimeData(self, data, action, row, column, parent):
        if not data.hasFormat(self.MIME):
            return False
        self.drop(bytes(data.data(self.MIME)).decode().split("\n"), self.node(parent).path)
        return False  # Maya owns the move; the view must not remove the dragged rows itself


def visible(path):
    try:
        return cmds.getAttr(path + ".visibility")
    except (RuntimeError, ValueError):
        return True


class AssetFilter(Q.QSortFilterProxyModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.query = ""
        self.role = "All roles"
        self.setRecursiveFilteringEnabled(True)  # a group stays while anything inside it matches
        self.setSortRole(Q.Qt.ItemDataRole.UserRole)
        self.setSortCaseSensitivity(Q.Qt.CaseSensitivity.CaseInsensitive)

    def filterAcceptsRow(self, source_row, parent):
        node = self.sourceModel().node(parent).children[source_row]
        if self.role != "All roles" and (node.asset is None or node.asset.role != self.role):
            return False
        return self.query in node.path.casefold()


class AssetTree(W.QTreeView):
    """Tree that keeps its editing keys from Maya's hotkeys while it has focus."""

    def __init__(self, keys):
        super().__init__()
        self.keys = keys  # QKeySequence text -> callable

    def _handler(self, event):
        return self.keys.get(G.QKeySequence(event.keyCombination()).toString())

    def event(self, event):
        if event.type() == Q.QEvent.Type.ShortcutOverride and self.state() != self.State.EditingState \
                and self._handler(event):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        handler = None if self.state() == self.State.EditingState else self._handler(event)
        if handler:
            handler()
        else:
            super().keyPressEvent(event)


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

    def __init__(self, settings, menu_factory, action_factory, runner, parent=None):
        super().__init__(parent)
        self.setObjectName("hstAssets")
        self.setAttribute(Q.Qt.WidgetAttribute.WA_StyledBackground)  # paint the QSS canvas, not Maya's grey
        self.settings = settings
        self.menu_factory = menu_factory
        self.runner = runner
        self.model = AssetModel(self, self.rename, lambda paths, target: self.runner(lambda: self.reparent(paths, target)))
        self.proxy = AssetFilter(self)
        self.proxy.setSourceModel(self.model)
        self.edits = {"Group": self.group, "Ungroup": self.ungroup, "Duplicate": self.duplicate,
                      "Hide or Show": self.toggle_visibility, "Delete": self.delete}
        keys = {G.QKeySequence(SHORTCUTS[name]).toString(): (lambda fn=fn: self.runner(fn))
                for name, fn in self.edits.items()}  # F2 renames through the view's own edit trigger
        self.tree = tree = AssetTree(keys)
        tree.setModel(self.proxy)
        tree.setSelectionBehavior(W.QAbstractItemView.SelectionBehavior.SelectRows)
        tree.setSelectionMode(W.QAbstractItemView.SelectionMode.ExtendedSelection)
        tree.setAlternatingRowColors(True)
        tree.setUniformRowHeights(True)
        tree.setAllColumnsShowFocus(True)
        tree.setExpandsOnDoubleClick(False)  # double-click renames, like the Outliner
        tree.setEditTriggers(W.QAbstractItemView.EditTrigger.DoubleClicked | W.QAbstractItemView.EditTrigger.EditKeyPressed)
        tree.setDragDropMode(W.QAbstractItemView.DragDropMode.DragDrop)
        tree.setDefaultDropAction(Q.Qt.DropAction.MoveAction)
        tree.setAccessibleName("Scene hierarchy")
        tree.header().setStretchLastSection(False)
        tree.setSortingEnabled(True)
        tree.sortByColumn(0, Q.Qt.SortOrder.AscendingOrder)
        tree.setContextMenuPolicy(Q.Qt.ContextMenuPolicy.CustomContextMenu)
        tree.customContextMenuRequested.connect(self._context)
        self.expanded = set()  # node paths, kept across model resets
        tree.expanded.connect(lambda index: self.expanded.add(self._node(index).path))
        tree.collapsed.connect(lambda index: self.expanded.discard(self._node(index).path))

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
        header = self.tree.header()
        header.setMinimumSectionSize(COLUMN_MIN)
        state = settings.value(HEADER_KEY)
        for column, width in enumerate(COLUMN_WIDTHS):
            self.tree.setColumnWidth(column, width)
        if isinstance(state, Q.QByteArray):
            header.restoreState(state)
            self.tree.sortByColumn(header.sortIndicatorSection(), header.sortIndicatorOrder())
        header.setHighlightSections(False)  # after restoreState, which brings it back; selected rows bolded every header
        for column, entry in enumerate(columns.actions(), 1):
            blocker = Q.QSignalBlocker(entry)
            entry.setChecked(str(column) not in hidden)
            del blocker
            self.tree.setColumnHidden(column, not entry.isChecked())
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
        self.empty = W.QLabel(EMPTY_SCENE)
        self.empty.setObjectName("hstSecondary")
        self.empty.setAlignment(Q.Qt.AlignmentFlag.AlignCenter)
        self.empty.setWordWrap(True)
        table_area = W.QWidget()
        self.table_stack = W.QStackedLayout(table_area)
        self.table_stack.addWidget(self.tree)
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
        self.picked = []  # Maya object selection last mirrored into the tree
        self.nodes = {}     # DAG path -> Node
        self.by_shape = {}  # mesh shape path -> its Node
        self.errors = {}
        self.timer = Q.QTimer(self, interval=IDLE_INTERVAL_MS)
        self.timer.timeout.connect(self._tick)
        self.tree.selectionModel().selectionChanged.connect(self._table_selected)
        self.destroyed.connect(lambda *_, c=self.callbacks, n=self.node_callbacks: release_callbacks(c, n))
        self._filter()

    def start(self):
        if self.callbacks:
            return
        self.callbacks.extend([
            om.MEventMessage.addEventCallback("SelectionChanged", self._selection_changed),
            om.MDGMessage.addNodeAddedCallback(self._structure_changed, "dagNode"),
            om.MDGMessage.addNodeRemovedCallback(self._structure_changed, "dagNode"),
            om.MDagMessage.addAllDagChangesCallback(self._structure_changed),
            om.MNodeMessage.addNameChangedCallback(om.MObject(), self._structure_changed),  # null node: every rename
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
        self.pending.update(dict.fromkeys(self.by_shape))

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
        """Geometry and role callbacks per mesh shape node; renames and reparenting come from scene-wide callbacks."""
        for path in removed:
            self.keys_by_path.pop(path, None)
        nodes = {}
        for path in added:
            node = assets.dag(path).node()
            key = om.MObjectHandle(node).hashCode()
            nodes[key] = node
            self.keys_by_path[path] = key
        self.path_by_node = {}
        for path, key in self.keys_by_path.items():
            self.path_by_node.setdefault(key, []).append(path)  # instances share one shape node
        for key in self.node_callbacks.keys() - self.path_by_node.keys():
            om.MMessage.removeCallbacks(self.node_callbacks.pop(key))
        for key in nodes.keys() - self.node_callbacks.keys():
            self.node_callbacks[key] = [
                om.MNodeMessage.addNodeDirtyPlugCallback(nodes[key], self._mesh_dirty, key),
                om.MNodeMessage.addAttributeChangedCallback(nodes[key], self._role_changed, key)]

    @staticmethod
    def _scene():
        """{path: (parent path, mesh shape path or None)} for groups, mesh transforms and extra mesh shapes.
        Groups are transforms without shapes; cameras, lights, curves and joints stay out, their meshes move up."""
        shapes = assets.shape_paths()
        has_shape = {path.rsplit("|", 1)[0] for path in cmds.ls(shapes=True, long=True, allPaths=True) or []}
        found = {path: None for path in cmds.ls(exactType="transform", long=True) or [] if path not in has_shape}
        for shape in shapes:
            transform = shape.rsplit("|", 1)[0]
            if transform not in found:
                found[transform] = shape
            else:
                found[shape] = shape  # a second mesh shape under one transform
        scene = {}
        for path, shape in found.items():
            parent = shape.rsplit("|", 1)[0] if shape == path else path.rsplit("|", 1)[0]
            while parent and parent not in found:
                parent = parent.rsplit("|", 1)[0]
            scene[path] = (parent, shape)
        return scene

    def _add(self, path, parent, shape, assets_by_shape):
        node = Node(path, self.nodes.get(parent, self.model.root))
        if shape:
            node.asset = assets_by_shape.get(shape) or assets.Asset(shape, node.name, assets.role(shape))
            self.by_shape[shape] = node
        self.nodes[path] = node
        return node

    def _drop(self, node):
        """Forget a node and its subtree (the model rows are removed by the caller)."""
        stack = [node]
        while stack:
            item = stack.pop()
            stack.extend(item.children)
            self.nodes.pop(item.path, None)
            if item.asset and self.by_shape.get(item.asset.path) is item:
                del self.by_shape[item.asset.path]

    def _rebuild(self):
        """Apply DAG changes as row removals/inserts; a large change resets the model once."""
        if self.scene_reset:
            self.scene_reset = False
            release_callbacks((), self.node_callbacks)  # node hash codes can be reused by the new scene
            self.keys_by_path.clear()
            self.model.beginResetModel()
            self.model.root.children = []
            self.nodes, self.by_shape = {}, {}
            self.model.endResetModel()
        scene = self._scene()
        old_shapes = dict(self.by_shape)
        assets_by_shape = {shape: node.asset for shape, node in old_shapes.items()}
        stale = {path for path, node in self.nodes.items()
                 if scene.get(path) != (node.parent.path, node.asset.path if node.asset else None)}
        added = scene.keys() - self.nodes.keys()
        if not stale and not added:
            return
        self.syncing = True
        try:
            if len(stale) + len(added) > max(RESET_MIN_ROWS, len(self.nodes) // RESET_DIVISOR):
                self.model.beginResetModel()
                self.model.root.children = []
                self.nodes, self.by_shape = {}, {}
                for path in sorted(scene, key=lambda item: item.count("|")):
                    node = self._add(path, *scene[path], assets_by_shape)
                    node.parent.children.append(node)
                self.model.endResetModel()
                for path in self.expanded & self.nodes.keys():
                    self.tree.expand(self.proxy.mapFromSource(self.model.index_of(self.nodes[path])))
            else:
                for path in stale:
                    node = self.nodes.get(path)
                    if node is None or node.parent.path in stale:
                        continue  # gone with a removed ancestor
                    row = node.parent.children.index(node)
                    self.model.beginRemoveRows(self.model.index_of(node.parent), row, row)
                    del node.parent.children[row]
                    self.model.endRemoveRows()
                    self._drop(node)
                for path in sorted(scene.keys() - self.nodes.keys(), key=lambda item: item.count("|")):
                    node = self._add(path, *scene[path], assets_by_shape)
                    row = len(node.parent.children)
                    self.model.beginInsertRows(self.model.index_of(node.parent), row, row)
                    node.parent.children.append(node)
                    self.model.endInsertRows()
        finally:
            self.syncing = False
        for node in self.nodes.values():
            node.total = None  # group sums follow the new hierarchy
        self.tree.viewport().update()
        new_shapes = [shape for shape in self.by_shape if shape not in old_shapes]
        self.pending.update(dict.fromkeys(shape for shape in new_shapes if self.by_shape[shape].asset.basic[0] is None))
        self.errors = {path: error for path, error in self.errors.items() if path in self.by_shape}
        self.selection_dirty = True
        self._watch(new_shapes, [shape for shape in old_shapes if shape not in self.by_shape])

    def _changed(self, node, first, last):
        """Repaint a node's cells and the sums of every group above it."""
        while node is not self.model.root:
            node.total = None
            self.model.dataChanged.emit(self.model.index_of(node, first), self.model.index_of(node, last))
            node, first, last = node.parent, 2, len(COLUMNS) - 1

    def _update_roles(self):
        keys, self.role_dirty = self.role_dirty, set()
        self.syncing = True
        try:
            for key in keys:
                for path in self.path_by_node.get(key, ()):
                    node = self.by_shape.get(path)
                    if node is not None:
                        node.asset.role = assets.role(path)
                        self._changed(node, 1, 1)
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
                if path in self.by_shape:
                    self._scan(path)
            self._totals()
        except (RuntimeError, TypeError, ValueError) as error:
            self.totals["Scene"].setText("Refresh failed")
            self.totals["Scene"].setToolTip(str(error))

    def _scan(self, path):
        node = self.by_shape[path]
        row = node.asset
        try:
            row.basic = assets.basic(path)
            row.detail = assets.details(path) if self.detail_check.isChecked() else (None,) * 4
            self.errors.pop(path, None)
        except RuntimeError as error:
            row.detail = (None,) * 4
            self.errors[path] = str(error)
        self._changed(node, 2, len(COLUMNS) - 1)

    def _node(self, index):
        return self.model.node(self.proxy.mapToSource(index))

    def selected(self):
        """DAG paths of the selected rows, groups included."""
        return [self._node(index).path for index in self.tree.selectionModel().selectedRows()]

    def _top(self):
        """Selected paths without those already inside another selected node."""
        paths = self.selected()
        chosen = set(paths)
        top = [path for path in paths if not any(path[:i] in chosen for i in range(1, len(path)) if path[i] == "|")]
        if not top:
            raise ValueError("Select groups or meshes in the Assets tree first.")
        assets.ensure_local(top, "This edit")
        return top

    def rename(self, node, name):
        name = name.strip()
        if not name or name == node.name:
            return

        def operation():
            assets.ensure_local([node.path], "Rename")
            with assets.undo("Rename"):
                result = cmds.rename(node.path, name)
            return f"Renamed {node.name} to {result.rsplit('|', 1)[-1]}"
        self.runner(operation)

    def delete(self):
        top = self._top()
        with assets.undo("Delete"):
            cmds.delete(top)
        return f"Deleted {len(top):,} items with their contents. Undo to restore."

    def group(self):
        top = self._top()
        with assets.undo("Group"):
            result = cmds.group(top)
        return f"Grouped {len(top):,} items into {result}"

    def ungroup(self):
        groups = [path for path in self._top() if self.nodes[path].asset is None]
        if not groups:
            raise ValueError("Select a group to ungroup.")
        with assets.undo("Ungroup"):
            cmds.ungroup(groups)
        return f"Ungrouped {len(groups):,} groups"

    def duplicate(self):
        top = self._top()
        with assets.undo("Duplicate"):
            result = cmds.duplicate(top, returnRootsOnly=True)
        return f"Duplicated {len(result):,} items"

    def toggle_visibility(self):
        top = self._top()
        show = not any(visible(path) for path in top)
        with assets.undo("Hide or Show"):
            for path in top:
                cmds.setAttr(path + ".visibility", show)
        self.tree.viewport().update()
        return f"{'Showed' if show else 'Hid'} {len(top):,} items"

    def reparent(self, paths, target):
        """Parent dragged nodes under target, or to the world for an empty target."""
        chosen = set(paths)
        paths = [path for path in paths if path in self.nodes
                 and not any(path[:i] in chosen for i in range(1, len(path)) if path[i] == "|")
                 and path.rsplit("|", 1)[0] != target]
        if not paths:
            return None
        assets.ensure_local(paths, "Reparent")
        with assets.undo("Reparent"):
            if target:
                cmds.parent(paths, target)
            else:
                cmds.parent(paths, world=True)
        return f"Moved {len(paths):,} items to {target.rsplit('|', 1)[-1] if target else 'the world'}"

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
        model = self.tree.selectionModel()
        self.syncing = True
        try:
            selected = Q.QItemSelection()
            first = None
            picked = cmds.ls(selection=True, objectsOnly=True, long=True) or []
            scroll, self.picked = picked != self.picked, picked  # scrollTo relayouts the whole tree: only on a new pick
            for path in picked:
                node = self.nodes.get(path) or self.by_shape.get(path)
                if node is None:
                    continue
                cell = self.proxy.mapFromSource(self.model.index_of(node))
                if not cell.isValid():
                    continue
                selected.select(cell, cell)
                first = first or cell
                parent = cell.parent()
                while parent.isValid() and not self.tree.isExpanded(parent):  # reveal a viewport pick
                    self.tree.expand(parent)
                    parent = parent.parent()
            model.select(selected, Q.QItemSelectionModel.SelectionFlag.ClearAndSelect
                         | Q.QItemSelectionModel.SelectionFlag.Rows)
            if first is not None and scroll:
                self.tree.scrollTo(first)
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
            node = self.by_shape.get(path)
            name = node.asset.role if node is not None else assets.role(path)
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
        groups = (("Selection", [self.by_shape[path].asset for path in self.selection_paths & self.by_shape.keys()]),
                  ("Scene", [node.asset for node in self.by_shape.values()]))
        metrics = len(METRICS) if self.detail_check.isChecked() else DETAIL_START - 2
        for button in self.quick_actions:
            button.setEnabled(bool(self.selection_paths))
        empty = self.proxy.rowCount() == 0
        self.empty.setText("No matching assets" if self.nodes else EMPTY_SCENE)
        self.table_stack.setCurrentWidget(self.empty if empty else self.tree)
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
        if self.proxy.query or self.proxy.role != "All roles":
            self.tree.expandAll()  # show what matched inside groups
        self.settings.setValue("roleFilter", self.proxy.role)
        self.selection_dirty = True

    def _detail(self, value):
        self.settings.setValue("details", value)
        if value and all(self.tree.isColumnHidden(index) for index in range(DETAIL_START, len(COLUMNS))):
            for entry in self.column_menu.actions()[DETAIL_START - 1:]:
                entry.setChecked(True)
        self.refresh()

    def _column(self, index, value):
        self.tree.setColumnHidden(index, not value)
        self.settings.setValue("hiddenColumns", ",".join(str(col) for col in range(1, len(COLUMNS))
                                                        if self.tree.isColumnHidden(col)))
        self._save_header()

    def _save_header(self, *_):
        self.settings.setValue(HEADER_KEY, self.tree.header().saveState())

    def _context(self, pos):
        index = self.tree.indexAt(pos)
        if index.isValid() and not self.tree.selectionModel().isRowSelected(index.row(), index.parent()):
            self.tree.setCurrentIndex(index)
            self.tree.selectionModel().select(index, Q.QItemSelectionModel.SelectionFlag.ClearAndSelect
                                              | Q.QItemSelectionModel.SelectionFlag.Rows)
        menu = self.menu_factory(self) if index.isValid() else W.QMenu(self)
        first = menu.actions()[0] if menu.actions() else None
        if index.isValid():
            rename = G.QAction("Rename", menu, shortcut=G.QKeySequence(SHORTCUTS["Rename"]))
            rename.triggered.connect(lambda: self.tree.edit(index.siblingAtColumn(0)))
            menu.insertAction(first, rename)
            for name, operation in self.edits.items():
                action = G.QAction(name, menu, shortcut=G.QKeySequence(SHORTCUTS[name]))
                action.triggered.connect(lambda checked=False, fn=operation: self.runner(fn))
                menu.insertAction(first, action)
            menu.insertSeparator(first)
        menu.insertAction(first, G.QAction("Expand All", menu, triggered=self.tree.expandAll))
        menu.insertAction(first, G.QAction("Collapse All", menu, triggered=self.tree.collapseAll))
        if first is not None:
            menu.insertSeparator(first)
        menu.exec(self.tree.viewport().mapToGlobal(pos))
        menu.deleteLater()
