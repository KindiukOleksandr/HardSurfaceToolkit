"""Outliner-style asset tree with incremental Maya callbacks, hierarchy edits and lazy detail scans."""

from dataclasses import dataclass
from datetime import datetime
from time import perf_counter, time
import re

from maya import cmds
from maya.api import OpenMaya as om
from PySide6 import QtCore as Q, QtGui as G, QtWidgets as W

from . import assets, geometry
from .theme import COLORS, COLUMN_MIN, COLUMN_WIDTHS, GAP, PAGE_PAD, ROW_HEIGHT, SMALL_GAP


@dataclass(frozen=True)
class ColumnSpec:
    key: str
    title: str
    align: Q.Qt.AlignmentFlag
    default_visible: bool = True
    detail: bool = False
    metric_index: int | None = None
    tooltip: str = ""


COLUMN_SPECS = (
    ColumnSpec("asset", "Asset", Q.Qt.AlignmentFlag.AlignLeft),
    ColumnSpec("role", "Role", Q.Qt.AlignmentFlag.AlignCenter),
    ColumnSpec("verts", "Verts", Q.Qt.AlignmentFlag.AlignRight, metric_index=0),
    ColumnSpec("edges", "Edges", Q.Qt.AlignmentFlag.AlignRight, default_visible=False, metric_index=1),
    ColumnSpec("faces", "Faces", Q.Qt.AlignmentFlag.AlignRight, default_visible=False, metric_index=2),
    ColumnSpec("tris", "Tris", Q.Qt.AlignmentFlag.AlignRight, metric_index=3),
    ColumnSpec("updated", "Updated", Q.Qt.AlignmentFlag.AlignRight,
               tooltip="Last time this asset or group was created or modified (saved in scene metadata)."),
    ColumnSpec("uv_shells", "UV shells", Q.Qt.AlignmentFlag.AlignRight, default_visible=False, detail=True,
               metric_index=4, tooltip="UV shells in the current UV set."),
    ColumnSpec("hard_edges", "Hard edges", Q.Qt.AlignmentFlag.AlignRight, default_visible=False, detail=True,
               metric_index=5, tooltip="Edges marked hard by Maya, including borders with a hard flag."),
    ColumnSpec("soft_edges", "Soft edges", Q.Qt.AlignmentFlag.AlignRight, default_visible=False, detail=True,
               metric_index=6, tooltip="Edges marked smooth by Maya, including borders with a smooth flag."),
    ColumnSpec("locked_corners", "Locked corners", Q.Qt.AlignmentFlag.AlignRight, default_visible=False, detail=True,
               metric_index=7, tooltip="Face-vertex corners whose normal ID is locked. Shared IDs count once per corner."),
)
COLUMNS = tuple(spec.title for spec in COLUMN_SPECS)
COLUMN_INDEX = {spec.key: index for index, spec in enumerate(COLUMN_SPECS)}
ALL_METRICS = tuple(spec for spec in COLUMN_SPECS if spec.metric_index is not None)
BASIC_METRICS = tuple(spec for spec in ALL_METRICS if not spec.detail)
METRIC_SPAN = (min(index for index, spec in enumerate(COLUMN_SPECS) if spec.metric_index is not None),
               max(index for index, spec in enumerate(COLUMN_SPECS) if spec.metric_index is not None))
DEFAULT_HIDDEN_KEYS = frozenset(spec.key for spec in COLUMN_SPECS[1:] if not spec.default_visible)
LEGACY_COLUMN_KEYS = ("asset", "role", "verts", "edges", "faces", "tris",
                      "uv_shells", "hard_edges", "soft_edges", "locked_corners")
SLICE_SECONDS = 0.010
IDLE_INTERVAL_MS = 100
RESET_MIN_ROWS = 64     # row changes above max(this, rows / RESET_DIVISOR) reset the model at once
RESET_DIVISOR = 4
TOOLTIP_NAMES = 8
HEADER_KEY = "treeHeader"
HEADER_COLUMNS_KEY = "treeHeaderColumns"
TRANSFORM_ATTRS = ("translate", "rotate", "scale")
EMPTY_SCENE = "No groups or polygon meshes in this scene"
SHORTCUTS = {"Rename": "F2", "Group": "Ctrl+G", "Ungroup": "Ctrl+Shift+G", "Duplicate": "Ctrl+D",
             "Hide or Show": "H", "Delete": "Del"}
_UNSET = object()


def release_callbacks(callbacks, node_callbacks):
    """Free Maya callbacks. Takes the containers, not the page, so it also runs from `destroyed`."""
    if callbacks:
        om.MMessage.removeCallbacks(callbacks)
        callbacks.clear()
    for ids in node_callbacks.values():
        om.MMessage.removeCallbacks(ids)
    node_callbacks.clear()
METRICS = tuple(spec.title.replace(" edges", "") for spec in ALL_METRICS)
# Built once: the view asks flags() for every row on each relayout and PySide6 enum "|" is slow.
ROW_FLAGS = (Q.Qt.ItemFlag.ItemIsEnabled | Q.Qt.ItemFlag.ItemIsSelectable
             | Q.Qt.ItemFlag.ItemIsDragEnabled | Q.Qt.ItemFlag.ItemIsDropEnabled)
NAME_FLAGS = ROW_FLAGS | Q.Qt.ItemFlag.ItemIsEditable


_NATURAL_RE = re.compile(r"(\d+)")


def _natural_key(text):
    return tuple((0, int(part)) if part.isdigit() else (1, part.casefold()) for part in _NATURAL_RE.split(text))


def _format_updated(timestamp, now=None):
    if timestamp is None or timestamp <= 0:
        return "–"
    stamp = datetime.fromtimestamp(timestamp)
    current = datetime.fromtimestamp(time() if now is None else now)
    if stamp.date() == current.date():
        return stamp.strftime("%H:%M")
    if stamp.year == current.year:
        return stamp.strftime("%m-%d %H:%M")
    return stamp.strftime("%Y-%m-%d")


def _updated_tooltip(timestamp, fallback):
    if timestamp is None or timestamp <= 0:
        return fallback
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S")


def _parse_hidden_columns(raw):
    if raw is None:
        return set(DEFAULT_HIDDEN_KEYS)
    tokens = [token.strip() for token in str(raw).split(",") if token.strip()]
    if not tokens:
        return set()
    if all(token.isdigit() for token in tokens):
        return {LEGACY_COLUMN_KEYS[int(token)] for token in tokens if 0 <= int(token) < len(LEGACY_COLUMN_KEYS)}
    valid = {spec.key for spec in COLUMN_SPECS[1:]}
    return {token for token in tokens if token in valid}


class Node:
    """One outliner row: a group (transform without shapes) or a mesh transform; extra mesh shapes are child nodes."""
    __slots__ = ("path", "name", "parent", "children", "asset", "total", "kind", "vis", "uuid", "updated", "max_updated")

    def __init__(self, path, parent, asset=None, kind="", vis=True, uuid="", updated=None):
        self.path, self.name, self.parent, self.children, self.asset, self.total, self.kind, self.vis = (
            path, path.rsplit("|", 1)[-1], parent, [], asset, None, kind, vis)
        self.uuid, self.updated, self.max_updated = uuid, updated, _UNSET

    def effective_visible(self):
        node = self
        while node and node.path:
            if not node.vis:
                return False
            node = node.parent
        return True

    def has_mesh(self):
        if self.asset is not None:
            return True
        return any(child.has_mesh() for child in self.children)

    def sums(self):
        """Statistics of this node and everything under it; None where any part is not scanned yet."""
        if self.total is None:
            parts = [tuple(self.asset.metric(i) for i in range(len(ALL_METRICS)))] if self.asset else []
            parts += [child.sums() for child in self.children]
            self.total = tuple(None if any(part[i] is None for part in parts) else sum(part[i] for part in parts)
                               for i in range(len(ALL_METRICS)))
        return self.total

    def latest_updated(self):
        """Newest modification timestamp of this node or any descendant."""
        if self.max_updated is _UNSET:
            candidates = []
            if self.updated is not None:
                candidates.append(self.updated)
            if self.asset is not None and self.asset.updated is not None:
                candidates.append(self.asset.updated)
            for child in self.children:
                child_ts = child.latest_updated()
                if child_ts is not None:
                    candidates.append(child_ts)
            self.max_updated = max(candidates) if candidates else None
        return self.max_updated

    def cell_value(self, spec):
        if spec.key == "asset":
            return self.name
        if spec.key == "role":
            return self.asset.role if self.asset else self.kind
        if spec.key == "updated":
            return self.latest_updated()
        if spec.metric_index is not None:
            return self.asset.metric(spec.metric_index) if self.asset else self.sums()[spec.metric_index]
        return None

    def cells(self):
        return tuple(self.cell_value(spec) for spec in COLUMN_SPECS)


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
        spec = COLUMN_SPECS[column]
        if role == Q.Qt.ItemDataRole.SizeHintRole:
            return Q.QSize(0, ROW_HEIGHT)
        if role == Q.Qt.ItemDataRole.ForegroundRole:
            if not node.effective_visible():
                return G.QColor(COLORS["disabled"])  # like the Outliner's hidden objects
            if spec.key == "role" and node.asset is None and node.kind:
                return G.QColor(COLORS["muted"])
            return None
        if role == Q.Qt.ItemDataRole.EditRole and spec.key == "asset":
            return node.name
        value = node.cell_value(spec)
        if role == Q.Qt.ItemDataRole.DisplayRole:
            if spec.key == "updated":
                return _format_updated(value)
            return f"{value:,}" if isinstance(value, int) else value if value is not None else "–"
        if role == Q.Qt.ItemDataRole.UserRole:
            if spec.key == "updated":
                return -1.0 if value is None else float(value)
            return -1 if value is None else value
        if role == Q.Qt.ItemDataRole.ToolTipRole:
            if spec.key == "asset":
                return node.path
            if spec.key == "updated":
                return _updated_tooltip(value, spec.tooltip)
            return spec.tooltip or None
        if role == Q.Qt.ItemDataRole.TextAlignmentRole:
            return spec.align | Q.Qt.AlignmentFlag.AlignVCenter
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
            spec = COLUMN_SPECS[section]
            if role == Q.Qt.ItemDataRole.DisplayRole:
                return spec.title
            if role == Q.Qt.ItemDataRole.ToolTipRole:
                return spec.tooltip or None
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
        self.hide_empty = True
        self.setRecursiveFilteringEnabled(True)  # a group stays while anything inside it matches
        self.setSortRole(Q.Qt.ItemDataRole.UserRole)
        self.setSortCaseSensitivity(Q.Qt.CaseSensitivity.CaseInsensitive)

    def filterAcceptsRow(self, source_row, parent):
        node = self.sourceModel().node(parent).children[source_row]
        if self.hide_empty and node.asset is None and not node.has_mesh():
            return False
        if self.role != "All roles" and (node.asset is None or node.asset.role != self.role):
            return False
        return self.query in node.path.casefold()

    def lessThan(self, left, right):
        spec = COLUMN_SPECS[left.column()]
        if spec.key == "asset":
            return _natural_key(left.internalPointer().name) < _natural_key(right.internalPointer().name)
        if spec.key == "updated":
            left_val = left.internalPointer().latest_updated()
            right_val = right.internalPointer().latest_updated()
            left_num = -1.0 if left_val is None else float(left_val)
            right_num = -1.0 if right_val is None else float(right_val)
            if left_num != right_num:
                return left_num < right_num
            return _natural_key(left.internalPointer().name) < _natural_key(right.internalPointer().name)
        return super().lessThan(left, right)


EYE_HIT = 24  # clickable visibility-eye strip on the right edge of the Asset column


def _eye_rect(rect):
    return Q.QRect(rect.right() - EYE_HIT + 1, rect.top(), EYE_HIT, rect.height())


class _EyeDelegate(W.QStyledItemDelegate):
    """Paints full-width selection background, elided Asset name, and a right-aligned Blender-style visibility eye."""

    def paint(self, painter, option, index):
        opt = W.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.state &= ~W.QStyle.StateFlag.State_HasFocus
        style = opt.widget.style() if opt.widget else W.QApplication.style()
        text, opt.text = opt.text, ""
        style.drawControl(W.QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        text_rect = style.subElementRect(W.QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        text_rect.setRight(min(text_rect.right(), option.rect.right() - EYE_HIT))
        if text_rect.width() > 0:
            elided = opt.fontMetrics.elidedText(text, Q.Qt.TextElideMode.ElideRight, text_rect.width())
            role = (G.QPalette.ColorRole.HighlightedText if (opt.state & W.QStyle.StateFlag.State_Selected)
                    else G.QPalette.ColorRole.Text)
            style.drawItemText(painter, text_rect, int(opt.displayAlignment), opt.palette, True, elided, role)
        model = index.model()
        src = model.mapToSource(index) if hasattr(model, "mapToSource") else index
        node = src.internalPointer()
        if not node:
            return
        own_vis, eff_vis = node.vis, node.effective_visible()
        selected = bool(opt.state & W.QStyle.StateFlag.State_Selected)
        color = G.QColor(COLORS["text"] if (eff_vis and selected) else COLORS["muted"] if eff_vis else COLORS["disabled"])
        box = _eye_rect(option.rect)
        cx, cy = box.center().x() + 0.5, box.center().y() + 0.5
        painter.save()
        painter.setRenderHint(G.QPainter.RenderHint.Antialiasing)
        pen = G.QPen(color, 1.35)
        pen.setCapStyle(Q.Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Q.Qt.BrushStyle.NoBrush)
        path = G.QPainterPath()
        path.moveTo(cx - 6.0, cy)
        path.quadTo(cx, cy - 4.5, cx + 6.0, cy)
        path.quadTo(cx, cy + 4.5, cx - 6.0, cy)
        painter.drawPath(path)
        if own_vis:
            painter.setBrush(color)
            painter.setPen(Q.Qt.PenStyle.NoPen)
            painter.drawEllipse(Q.QPointF(cx, cy), 2.1, 2.1)
        else:
            painter.drawLine(Q.QPointF(cx - 5.2, cy + 4.2), Q.QPointF(cx + 5.2, cy - 4.2))
        painter.restore()


class AssetTree(W.QTreeView):
    """Tree that keeps its editing keys from Maya's hotkeys and supports Blender-style eye drag-painting."""

    def __init__(self, keys, on_eye=None):
        super().__init__()
        self.keys = keys  # QKeySequence text -> callable
        self.on_eye = on_eye
        self._eye_drag = None  # target bool while dragging across eye icons
        self._eye_chunk = False
        self._eye_seen = set()
        self.setMouseTracking(True)

    def _end_eye_drag(self):
        if self._eye_chunk:
            self._eye_chunk = False
            cmds.undoInfo(closeChunk=True)
        self._eye_drag = None
        self._eye_seen.clear()

    def _in_eye(self, pos):
        index = self.indexAt(pos)
        return index if (self.on_eye and index.isValid() and index.column() == 0
                         and _eye_rect(self.visualRect(index)).contains(pos)) else None

    def mousePressEvent(self, event):
        if event.button() == Q.Qt.MouseButton.LeftButton:
            hit = self._in_eye(event.position().toPoint())
            if hit is not None:
                if cmds.undoInfo(query=True, state=True):
                    cmds.undoInfo(openChunk=True, chunkName="Hard-Surface Toolkit: Hide or Show")
                    self._eye_chunk = True
                self._eye_seen = set()
                try:
                    self._eye_drag = self.on_eye(hit, None, self._eye_seen)
                except Exception:
                    self._end_eye_drag()
                    raise
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if self._eye_drag is not None:
            index = self.indexAt(pos)
            if index.isValid():
                try:
                    self.on_eye(index.siblingAtColumn(0), self._eye_drag, self._eye_seen)
                except Exception:
                    self._end_eye_drag()
                    raise
            event.accept()
            return
        self.viewport().setCursor(Q.Qt.CursorShape.PointingHandCursor if self._in_eye(pos) is not None
                                  else Q.Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._eye_drag is not None:
            self._end_eye_drag()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def focusOutEvent(self, event):
        self._end_eye_drag()
        super().focusOutEvent(event)

    def hideEvent(self, event):
        self._end_eye_drag()
        super().hideEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Q.Qt.MouseButton.LeftButton and self._in_eye(event.position().toPoint()) is not None:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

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
        self.tree = tree = AssetTree(keys, on_eye=self._eye_paint)
        tree.setItemDelegateForColumn(0, _EyeDelegate(tree))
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
        hide_empty = G.QAction("Hide Empty Groups", self)
        hide_empty.setCheckable(True)
        hide_empty.setChecked(settings.value("hideEmptyGroups", True, type=bool))
        hide_empty.setToolTip("Hide empty transform groups with 0 meshes (such as leftover Maya Combine/Boolean nodes).")
        hide_empty.toggled.connect(self._hide_empty)
        self.hide_empty_check = hide_empty
        self.proxy.hide_empty = hide_empty.isChecked()
        self.view_menu.addAction(hide_empty)
        self.view_menu.addAction("Clean Empty Groups", lambda: self.runner(self.clean_empty))
        self.view_menu.addAction("Refresh Statistics", self.refresh)
        columns = W.QMenu("Columns", self.view_menu)
        self.view_menu.addMenu(columns)
        self.view_button.setMenu(self.view_menu)
        self.view_button.setProperty("menuButton", True)
        for column, spec in enumerate(COLUMN_SPECS[1:], 1):
            entry = columns.addAction(spec.title)
            entry.setCheckable(True)
            entry.toggled.connect(lambda value, index=column: self._column(index, value))
        self.column_menu = columns
        hidden = _parse_hidden_columns(settings.value("hiddenColumns"))
        header = self.tree.header()
        header.setMinimumSectionSize(COLUMN_MIN)
        state = settings.value(HEADER_KEY)
        for column, spec in enumerate(COLUMN_SPECS):
            self.tree.setColumnWidth(column, COLUMN_WIDTHS.get(spec.key, COLUMN_MIN))
        schema_sig = ",".join(spec.key for spec in COLUMN_SPECS)
        if isinstance(state, Q.QByteArray) and settings.value(HEADER_COLUMNS_KEY) == schema_sig:
            header.restoreState(state)
            self.tree.sortByColumn(header.sortIndicatorSection(), header.sortIndicatorOrder())
        header.setHighlightSections(False)  # after restoreState, which brings it back; selected rows bolded every header
        for column, entry in enumerate(columns.actions(), 1):
            spec = COLUMN_SPECS[column]
            blocker = Q.QSignalBlocker(entry)
            show_col = (spec.key not in hidden) and (not spec.detail or detail.isChecked())
            entry.setChecked(show_col)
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
        self.removed_shapes = set()
        self.dirty = set()
        self.transform_dirty = set()
        self.role_dirty = set()
        self.scene_reset = False
        self._initialized = False
        self.updated_by_uuid = {}
        self.pending = {}
        self.structure_dirty = True
        self.selection_dirty = True
        self.syncing = False
        self.selection_paths = set()
        self.picked = []  # Maya object selection last mirrored into the tree
        self.nodes = {}     # DAG path -> Node
        self.by_shape = {}  # mesh shape path -> its Node
        self.scene_metric_totals = None
        self.errors = {}
        self.timer = Q.QTimer(self, interval=IDLE_INTERVAL_MS)
        self.timer.timeout.connect(self._tick)
        self.tree.selectionModel().selectionChanged.connect(self._table_selected)
        self.destroyed.connect(lambda *_, c=self.callbacks, n=self.node_callbacks: release_callbacks(c, n))
        self._filter()

    def start(self):
        if self.callbacks:
            return
        self.updated_by_uuid = assets.load_updated_times()
        self._initialized = False
        self.callbacks.extend([
            om.MEventMessage.addEventCallback("SelectionChanged", self._selection_changed),
            om.MDGMessage.addNodeAddedCallback(self._structure_changed, "dagNode"),
            om.MDGMessage.addNodeRemovedCallback(self._node_removed, "dagNode"),
            om.MDagMessage.addAllDagChangesCallback(self._structure_changed),
            om.MNodeMessage.addNameChangedCallback(om.MObject(), self._structure_changed),  # null node: every rename
            om.MSceneMessage.addCallback(om.MSceneMessage.kAfterNew, self._scene_changed),
            om.MSceneMessage.addCallback(om.MSceneMessage.kAfterOpen, self._scene_changed),
            om.MSceneMessage.addCallback(om.MSceneMessage.kBeforeSave, self._before_save),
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

    def _node_removed(self, node, *_):
        key = om.MObjectHandle(node).hashCode()
        self.removed_shapes.update(self.path_by_node.get(key, ()))
        self._structure_changed()

    def _scene_changed(self, *_):
        self.structure_dirty = True
        self.selection_dirty = True
        self.scene_reset = True
        self._initialized = False
        self.updated_by_uuid = assets.load_updated_times()

    def _before_save(self, *_):
        active = {}
        for node in self.nodes.values():
            if not node.uuid:
                continue
            ts = node.updated if node.updated is not None else (node.asset.updated if node.asset else None)
            if ts is not None:
                active[node.uuid] = ts
        assets.save_updated_times(active)

    def _undo_redo(self, *_):
        self._structure_changed()

    def _selection_changed(self, *_):
        if not getattr(self, "_promoting", False):
            self._promoting = True
            try:
                geometry.promote_copy_selection()
            finally:
                self._promoting = False
        self.selection_dirty = True

    def _mesh_dirty(self, node, plug, key):
        attribute = plug.partialName(useLongNames=True, includeNodeName=False)
        if attribute == assets.ROLE_ATTR:
            self.role_dirty.add(key)
        elif attribute == "intermediateObject":
            self._structure_changed()
        if attribute.startswith(("inMesh", "outMesh", "worldMesh", "pnts", "uvSet",
                                 "currentUVSet", "vertexNormalMethod", "cachedInMesh",
                                 "normals", "edge", "face", "vrts")):
            self.dirty.add(key)

    def _role_attribute_changed(self, message, plug, key):
        if plug.partialName(useLongNames=True, includeNodeName=False) == assets.ROLE_ATTR:
            self.role_dirty.add(key)

    def _transform_changed(self, message, plug, other, key):
        if message & om.MNodeMessage.kAttributeSet:
            attribute = plug.partialName(useLongNames=True, includeNodeName=False)
            if attribute.startswith(TRANSFORM_ATTRS):
                self.transform_dirty.add(key)

    def _watch(self, added, removed):
        """Geometry, transform and role callbacks per mesh shape node; renames and reparenting come from scene-wide callbacks."""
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
            callbacks = [
                om.MNodeMessage.addNodeDirtyPlugCallback(nodes[key], self._mesh_dirty, key),
                # A general attribute callback also fires for every vertex written by a live preview.
                om.MNodeMessage.addAttributeAddedOrRemovedCallback(nodes[key], self._role_attribute_changed, key),
            ]
            seen_transforms = set()
            for path in self.path_by_node.get(key, ()):
                parent = path.rsplit("|", 1)[0]
                if parent and parent not in seen_transforms:
                    seen_transforms.add(parent)
                    try:
                        callbacks.append(om.MNodeMessage.addAttributeChangedCallback(
                            assets.dag(parent).node(), self._transform_changed, key))
                    except RuntimeError:
                        pass
            self.node_callbacks[key] = callbacks

    @staticmethod
    def _scene():
        """{path: (parent path, mesh shape path or None)} for groups, mesh transforms and extra mesh shapes.
        Groups are transforms without shapes; cameras, lights, curves and joints stay out, their meshes move up."""
        shapes = assets.shape_paths()
        has_shape = {path.rsplit("|", 1)[0] for path in cmds.ls(shapes=True, long=True, allPaths=True) or []}
        found = {path: None for path in cmds.ls(exactType="transform", long=True) or [] if path not in has_shape}
        mesh_transforms = {shape.rsplit("|", 1)[0] for shape in shapes}
        for shape in shapes:
            transform = shape.rsplit("|", 1)[0]
            if transform not in found:
                found[transform] = shape
            else:
                found[shape] = shape  # a second mesh shape under one transform
        # Drop empty transforms left under a mesh by Maya Combine/Separate/Boolean history
        children_of = {path.rsplit("|", 1)[0] for path in found}
        for path in sorted(list(found), key=len, reverse=True):
            if found[path] is None and path not in children_of:
                parent = path.rsplit("|", 1)[0]
                if parent in mesh_transforms:
                    del found[path]
        scene = {}
        for path, shape in found.items():
            parent = shape.rsplit("|", 1)[0] if shape == path else path.rsplit("|", 1)[0]
            while parent and parent not in found:
                parent = parent.rsplit("|", 1)[0]
            scene[path] = (parent, shape)
        return scene

    def _add(self, path, parent, shape, assets_by_shape, patterns=(), hidden=(), uuids=None, stamp=None):
        kind = "" if shape else ("Pattern" if path in patterns else "Group")
        node_uuid = uuids.get(path, "") if uuids else ""
        if stamp is not None:
            updated = stamp
            if node_uuid:
                self.updated_by_uuid[node_uuid] = stamp
        else:
            updated = self.updated_by_uuid.get(node_uuid) if node_uuid else None
        node = Node(path, self.nodes.get(parent, self.model.root), kind=kind, vis=path not in hidden,
                    uuid=node_uuid, updated=updated)
        if shape:
            existing = assets_by_shape.get(shape)
            if existing is not None:
                node.asset = existing
                if updated is not None:
                    node.asset.updated = updated
            else:
                node.asset = assets.Asset(shape, node.name, assets.role(shape), updated=updated)
            self.by_shape[shape] = node
        self.nodes[path] = node
        return node

    def _sync_visibility(self, hidden=None, patterns=None):
        if hidden is None:
            hidden = set(cmds.ls(invisible=True, long=True) or ())
        if patterns is None:
            patterns = set(cmds.ls(f"*.{geometry.COPY_RECIPE}", objectsOnly=True, long=True) or ())
        changed = False
        for path, node in self.nodes.items():
            v = path not in hidden
            if node.vis != v:
                node.vis = v
                changed = True
            if node.asset is None:
                kind = "Pattern" if path in patterns else "Group"
                if node.kind != kind:
                    node.kind = kind
                    changed = True
        if changed:
            self.tree.viewport().update()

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
            self.scene_metric_totals = None
            release_callbacks((), self.node_callbacks)  # node hash codes can be reused by the new scene
            self.keys_by_path.clear()
            self.model.beginResetModel()
            self.model.root.children = []
            self.nodes, self.by_shape = {}, {}
            self.model.endResetModel()
        scene = self._scene()
        old_shapes = dict(self.by_shape)
        removed, self.removed_shapes = self.removed_shapes, set()
        assets_by_shape = {shape: node.asset for shape, node in old_shapes.items() if shape not in removed}
        stale = {path for path, node in self.nodes.items()
                 if scene.get(path) != (node.parent.path, node.asset.path if node.asset else None)
                 or (node.asset is not None and node.asset.path in removed)}
        added = scene.keys() - self.nodes.keys()
        if not stale and not added:
            self._initialized = True
            return
        self.scene_metric_totals = None
        self.syncing = True
        hidden = set(cmds.ls(invisible=True, long=True) or ())
        patterns = set(cmds.ls(f"*.{geometry.COPY_RECIPE}", objectsOnly=True, long=True) or ())
        full_reset = len(stale) + len(added) > max(RESET_MIN_ROWS, len(self.nodes) // RESET_DIVISOR)
        now = time() if self._initialized else None
        try:
            if full_reset:
                uuids = assets.node_uuids(scene.keys())
                self.model.beginResetModel()
                self.model.root.children = []
                self.nodes, self.by_shape = {}, {}
                for path in sorted(scene, key=lambda item: item.count("|")):
                    stamp = now if (now is not None and path in added) else None
                    node = self._add(path, *scene[path], assets_by_shape, patterns, hidden, uuids, stamp)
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
                to_insert = sorted(scene.keys() - self.nodes.keys(), key=lambda item: item.count("|"))
                uuids = assets.node_uuids(to_insert)
                for path in to_insert:
                    node = self._add(path, *scene[path], assets_by_shape, patterns, hidden, uuids, now)
                    row = len(node.parent.children)
                    self.model.beginInsertRows(self.model.index_of(node.parent), row, row)
                    node.parent.children.append(node)
                    self.model.endInsertRows()
        finally:
            self.syncing = False
        self._initialized = True
        for node in self.nodes.values():
            node.total = None  # group sums follow the new hierarchy
            node.max_updated = _UNSET
        self.tree.viewport().update()
        new_shapes = [shape for shape in self.by_shape if shape not in old_shapes or shape in removed]
        self.pending.update(dict.fromkeys(shape for shape in new_shapes if self.by_shape[shape].asset.basic[0] is None))
        self.errors = {path: error for path, error in self.errors.items() if path in self.by_shape}
        self.selection_dirty = True
        self._watch(new_shapes, [shape for shape in old_shapes if shape not in self.by_shape or shape in removed])
        return hidden, patterns

    def _changed(self, node, first, last):
        """Repaint a node's cells and the sums/timestamps of every group above it."""
        updated_col = COLUMN_INDEX["updated"]
        while node is not self.model.root:
            if first == updated_col and last == updated_col:
                node.max_updated = _UNSET
            else:
                node.total = None
            self.model.dataChanged.emit(self.model.index_of(node, first), self.model.index_of(node, last))
            if first == updated_col and last == updated_col:
                node = node.parent
            else:
                node, first, last = node.parent, METRIC_SPAN[0], METRIC_SPAN[1]

    def _stamp(self, node, timestamp=None, changed=None):
        ts = time() if timestamp is None else float(timestamp)
        node.updated = ts
        if node.asset is not None:
            node.asset.updated = ts
        if node.uuid:
            self.updated_by_uuid[node.uuid] = ts
        updated_col = COLUMN_INDEX["updated"]
        if changed is None:
            self._changed(node, updated_col, updated_col)
        else:
            while node is not self.model.root and node not in changed:
                node.max_updated = _UNSET
                changed.add(node)
                node = node.parent

    def _emit_updated_rows(self, changed):
        column = COLUMN_INDEX["updated"]
        by_parent = {}
        for node in changed:
            by_parent.setdefault(node.parent, []).append(node)
        for parent, nodes in by_parent.items():
            rows = sorted(parent.children.index(node) for node in nodes)
            first = last = rows[0]
            for row in rows[1:] + [None]:
                if row == last + 1:
                    last = row
                    continue
                self.model.dataChanged.emit(self.model.createIndex(first, column, parent.children[first]),
                                            self.model.createIndex(last, column, parent.children[last]))
                first = last = row

    def _update_roles(self):
        keys, self.role_dirty = self.role_dirty, set()
        role_col = COLUMN_INDEX["role"]
        now = time()
        self.syncing = True
        try:
            for key in keys:
                for path in self.path_by_node.get(key, ()):
                    node = self.by_shape.get(path)
                    if node is not None:
                        node.asset.role = assets.role(path)
                        self._changed(node, role_col, role_col)
                        self._stamp(node, now)
        finally:
            self.syncing = False
        self.selection_dirty = True

    def _tick(self):
        host = self.parentWidget() or self  # keeps the status context live on other tabs
        if not host.isVisible():
            return
        if not (self.structure_dirty or self.selection_dirty or self.dirty
                or self.transform_dirty or self.pending or self.role_dirty):
            return
        try:
            rebuilt = None
            if self.structure_dirty:
                self.structure_dirty = False
                rebuilt = self._rebuild()
            if self.role_dirty:
                self._update_roles()
            dirty, self.dirty = self.dirty, set()
            transform_dirty, self.transform_dirty = self.transform_dirty, set()
            if dirty:
                self.geometry_changed.emit()
            if dirty or transform_dirty:
                now = time()
                changed = set()
                for key in dirty | transform_dirty:
                    for path in self.path_by_node.get(key, ()):
                        node = self.by_shape.get(path)
                        if node is not None:
                            self._stamp(node, now, changed)
                self._emit_updated_rows(changed)
            for key in dirty:
                self.pending.update(dict.fromkeys(self.path_by_node.get(key, ())))
            if self.selection_dirty:
                self.selection_dirty = False
                self._sync_visibility(*(rebuilt if rebuilt is not None else (None, None)))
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
        previous = row.basic, row.detail
        try:
            row.basic = assets.basic(path)
            row.detail = assets.details(path) if self.detail_check.isChecked() else (None,) * 4
            self.errors.pop(path, None)
        except RuntimeError as error:
            row.detail = (None,) * 4
            self.errors[path] = str(error)
        if (row.basic, row.detail) != previous:
            self.scene_metric_totals = None
            self._changed(node, METRIC_SPAN[0], METRIC_SPAN[1])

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

    def _eye_paint(self, index, target, seen):
        node = self._node(index)
        if not node or not node.path or node.path in seen:
            return target
        show = (not node.vis) if target is None else target
        seen.add(node.path)
        attr = node.path + ".visibility"
        if node.vis != show and cmds.objExists(node.path) and cmds.getAttr(attr, settable=True):
            cmds.setAttr(attr, show)
            node.vis = show
            self.tree.viewport().update()
        return show

    def toggle_visibility(self):
        top = self._top()
        show = not any(visible(path) for path in top)
        with assets.undo("Hide or Show"):
            for path in top:
                cmds.setAttr(path + ".visibility", show)
                if path in self.nodes:
                    self.nodes[path].vis = show
        self.tree.viewport().update()
        return f"{'Showed' if show else 'Hid'} {len(top):,} items"

    def clean_empty(self):
        empty = [path for path, node in self.nodes.items()
                 if node.asset is None and not node.has_mesh()
                 and not (node.parent and node.parent.path and not node.parent.has_mesh() and node.parent.asset is None)]
        if not empty:
            return "No empty groups found."
        assets.ensure_local(empty, "Clean empty groups")
        with assets.undo("Clean empty groups"):
            cmds.delete(empty)
        return f"Removed {len(empty):,} empty groups. Undo to restore."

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
        picked = cmds.ls(selection=True, objectsOnly=True, long=True) or []
        names = list(dict.fromkeys(
            (p.rsplit("|", 1)[0] if cmds.nodeType(p) != "transform" and "|" in p[1:] else p).rsplit("|", 1)[-1]
            for p in picked))
        count_labels = {"objects": "object", "vertices": "vertex", "edges": "edge", "faces": "face", "UVs": "UV"}
        parts = [f"{count:,} {count_labels[label] if count == 1 else label}"
                 for label, count in {"objects": objects, **counts}.items() if count]
        unit = cmds.currentUnit(query=True, linear=True)
        context = [", ".join(parts) or "No selection", unit]
        if names:
            context.append(", ".join(names[:2]) if len(names) <= 2 else f"{names[0]} +{len(names) - 1}")
        self.context_changed.emit("  ·  ".join(context))
        model = self.tree.selectionModel()
        self.syncing = True
        try:
            selected = Q.QItemSelection()
            first = None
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
        active_metrics = ALL_METRICS if self.detail_check.isChecked() else BASIC_METRICS
        def metrics(rows):
            values = []
            for spec in active_metrics:
                numbers = [row.metric(spec.metric_index) for row in rows]
                values.append("–" if any(item is None for item in numbers) else f"{sum(numbers):,}")
            return values

        rows = [self.by_shape[path].asset for path in self.selection_paths & self.by_shape.keys()]
        if self.scene_metric_totals is None or self.scene_metric_totals[0] != active_metrics:
            scene = [node.asset for node in self.by_shape.values()]
            self.scene_metric_totals = active_metrics, len(scene), metrics(scene)
        _, scene_count, scene_values = self.scene_metric_totals
        for button in self.quick_actions:
            button.setEnabled(bool(self.selection_paths))
        empty = self.proxy.rowCount() == 0
        self.empty.setText("No matching assets" if self.nodes else EMPTY_SCENE)
        self.table_stack.setCurrentWidget(self.empty if empty else self.tree)
        for label, size, values in (("Selection", len(rows), metrics(rows)), ("Scene", scene_count, scene_values)):
            count = f"{size:,} mesh" + ("" if size == 1 else "es")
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

    def _hide_empty(self, value):
        self.settings.setValue("hideEmptyGroups", value)
        self.proxy.hide_empty = value
        self.syncing = True
        try:
            self.proxy.invalidateFilter()
        finally:
            self.syncing = False
        self.selection_dirty = True

    def _detail(self, value):
        self.settings.setValue("details", value)
        for index, entry in enumerate(self.column_menu.actions(), 1):
            if COLUMN_SPECS[index].detail:
                entry.setChecked(value)
        self.refresh()

    def _column(self, index, value):
        self.tree.setColumnHidden(index, not value)
        self.settings.setValue("hiddenColumns", ",".join(
            spec.key for col, spec in enumerate(COLUMN_SPECS[1:], 1) if self.tree.isColumnHidden(col)))
        self._save_header()

    def _save_header(self, *_):
        self.settings.setValue(HEADER_KEY, self.tree.header().saveState())
        self.settings.setValue(HEADER_COLUMNS_KEY, ",".join(spec.key for spec in COLUMN_SPECS))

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
