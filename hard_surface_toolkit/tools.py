"""Tools tab: a copy of Maya shelf buttons as a reorderable icon grid. Click runs a button's command, double click its
double-click command, drag reorders, a shelf button dragged in from Maya's shelf is copied, Delete or the context
menu removes, the menu adds buttons from any loaded shelf,
the slider scales the icons. Entries are copies kept in the toolkit preferences; Maya shelves are never changed."""

import __main__
import json
import os
from pathlib import Path

from maya import cmds, mel
from maya import OpenMayaUI as omui
from shiboken6 import getCppPointer
from PySide6 import QtCore as Q, QtGui as G, QtWidgets as W

from . import geometry
from .theme import COLORS, GAP, PAGE_PAD, TOOL_ICON, TOOL_ICON_RANGE

FIRST_SHELF = "Custom"                     # imported on the first run
_FIELDS = {"label": "label", "image": "image", "overlay": "imageOverlayLabel", "command": "command",
           "source": "sourceType", "double": "doubleClickCommand"}
_ROLE = Q.Qt.ItemDataRole.UserRole


def shelves():
    """Shelf names in Maya's shelf bar; empty without the Maya UI (mayapy)."""
    try:
        top = mel.eval("global string $gShelfTopLevel; $hstShelfTop = $gShelfTopLevel")
        return cmds.shelfTabLayout(top, query=True, childArray=True) or []
    except RuntimeError:
        return []


def shelf_buttons(shelf):
    """Copies of a shelf's buttons (separators and other controls skipped)."""
    entries = []
    for button in cmds.shelfLayout(shelf, query=True, childArray=True) or []:
        if cmds.objectTypeUI(button) == "shelfButton":
            entries.append(button_entry(button))
    return entries


def shelf_button_of(widget):
    """Maya shelfButton path of a widget or one of its parents (a drag source), else None."""
    while widget is not None:
        name = omui.MQtUtil.fullName(int(getCppPointer(widget)[0]))
        try:
            if name and cmds.objectTypeUI(name) == "shelfButton":
                return name
        except RuntimeError:
            pass
        widget = widget.parentWidget()
    return None


def button_entry(button):
    return {key: cmds.shelfButton(button, query=True, **{flag: True}) or "" for key, flag in _FIELDS.items()}


_BAKE_TOOLS = ("combine", "polyunite", "boolean", "polycboolop", "polyboolop")


def _bake_selected_patterns():
    """Auto-bake any selected live Copy/Wrap groups before Combine/Boolean so hidden Deform templates are
    removed and only the visible deformed/wrapped meshes are merged."""
    picked = cmds.ls(selection=True, objectsOnly=True, long=True) or []
    groups = list(dict.fromkeys(g for p in picked for g in (geometry.copy_group([p]),) if g))
    if not groups:
        return
    final = []
    for p in picked:
        g = geometry.copy_group([p])
        if g is None:
            final.append(p)
        elif g in groups:
            groups.remove(g)
            geometry.bake_copies(g)
            if cmds.objExists(g):
                final.extend(cmds.listRelatives(g, children=True, fullPath=True, type="transform") or [])
            else:
                final.extend(cmds.ls(selection=True, long=True) or [])
    if final:
        cmds.select(list(dict.fromkeys(final)), replace=True)


def run(entry, double=False):
    """Runs a copied button like the shelf: MEL through mel.eval, Python in Maya's __main__ namespace."""
    code = entry.get("double" if double else "command") or ""
    if not code:
        return None
    tag = f"{entry.get('label') or ''} {code}".casefold()
    if any(token in tag for token in _BAKE_TOOLS):
        _bake_selected_patterns()
    if entry.get("source") == "python":
        exec(compile(code, entry.get("label") or "shelf button", "exec"), __main__.__dict__)
    else:
        mel.eval(code)
    return f"Ran {entry.get('label') or 'tool'}"


def _image_path(image):
    """Shelf image to a Qt path: an existing file, a file on Maya's icon path, else a Maya resource."""
    if not image or Path(image).is_file():
        return image
    for folder in os.environ.get("XBMLANGPATH", "").split(os.pathsep):
        candidate = Path(folder.replace("%B", "")) / image
        if candidate.is_file():
            return candidate.as_posix()
    return f":/{image}"


def icon(entry, size):
    """Shelf look: the image with its overlay label on a band at the bottom."""
    pixmap = G.QIcon(_image_path(entry.get("image"))).pixmap(size, size)
    if not pixmap.isNull() and pixmap.width() != size:  # Maya shelf images are 32 px; QIcon never upscales
        pixmap = pixmap.scaled(size, size, Q.Qt.AspectRatioMode.KeepAspectRatio, Q.Qt.TransformationMode.SmoothTransformation)
    if pixmap.isNull():
        pixmap = G.QPixmap(size, size)
        pixmap.fill(G.QColor(COLORS["control"]))
    overlay = entry.get("overlay") or ("" if entry.get("image") else entry.get("label", "")[:3])
    if overlay:
        painter = G.QPainter(pixmap)
        font = painter.font()
        font.setPixelSize(max(8, size // 3))
        font.setBold(True)
        painter.setFont(font)
        band = Q.QRect(0, size - font.pixelSize() - 2, size, font.pixelSize() + 2)
        painter.fillRect(band, G.QColor(COLORS["line"]))
        painter.setPen(G.QColor(COLORS["text"]))
        painter.drawText(band, Q.Qt.AlignmentFlag.AlignCenter, overlay)
        painter.end()
    return G.QIcon(pixmap)


class _CenteredIcon(W.QStyledItemDelegate):
    """Draws the item state (hover, selection) over the whole cell and the icon centered in it; list views place
    icons at the left of their cell, which left uneven gaps."""

    def paint(self, painter, option, index):
        view = option.widget
        state = W.QStyleOptionViewItem(option)
        self.initStyleOption(state, index)
        state.icon = G.QIcon()
        state.features &= ~W.QStyleOptionViewItem.ViewItemFeature.HasDecoration
        view.style().drawControl(W.QStyle.ControlElement.CE_ItemViewItem, state, painter, view)
        size = view.iconSize()
        target = Q.QRect(Q.QPoint(0, 0), size)
        target.moveCenter(option.rect.center())
        index.data(Q.Qt.ItemDataRole.DecorationRole).paint(painter, target)

    def sizeHint(self, option, index):
        return option.widget.gridSize()  # the item fills its whole cell, so the icon centers in the cell


def _even_cells(view, columns_for):
    """Grid cells that fill the width evenly: columns_for(width, size) decides how many fit; the pixels left over
    after integer cells split between the left and right viewport margins."""
    size = view.iconSize().width()
    margins = view.viewportMargins()
    width = view.viewport().width() + margins.left() + margins.right()
    columns = max(1, columns_for(width, size))
    cell = (width - 1) // columns
    spare = width - columns * cell - 1  # keep 1 px inside: QListView wraps a row that reaches the edge exactly
    view.setViewportMargins(spare // 2, 0, spare - spare // 2, 0)
    view.setGridSize(Q.QSize(cell, size + GAP))


class _Grid(W.QListWidget):
    """Wrapping icon flow; drag reorders items (order saved after each drop); a Maya shelf button dragged in is
    copied at the drop position."""
    changed = Q.Signal()
    dropped = Q.Signal(dict, int)

    def __init__(self):
        super().__init__(objectName="hstTools")
        self.setFlow(W.QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(W.QListView.ResizeMode.Adjust)
        self.setDragDropMode(W.QAbstractItemView.DragDropMode.DragDrop)  # InternalMove would refuse shelf drags
        self.setDefaultDropAction(Q.Qt.DropAction.MoveAction)
        self.setSelectionMode(W.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setAccessibleName("Tools")
        self.setItemDelegate(_CenteredIcon(self))
        # A wrapping list with an as-needed bar reserves its width inside every row, which made the side gaps uneven;
        # the wheel still scrolls.
        self.setVerticalScrollBarPolicy(Q.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(W.QAbstractItemView.ScrollMode.ScrollPerPixel)

    def fit(self):
        _even_cells(self, lambda width, size: width // (size + GAP))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def _external(self, event):
        return event.source() is not self and shelf_button_of(event.source()) is not None

    def dragEnterEvent(self, event):
        if self._external(event):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if self._external(event):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if self._external(event):
            target = self.indexAt(event.position().toPoint())
            self.dropped.emit(button_entry(shelf_button_of(event.source())), target.row() if target.isValid() else self.count())
            event.acceptProposedAction()
            return
        super().dropEvent(event)
        self.changed.emit()


class _Strip(W.QListView):
    """Docked quick-access column beside the tabs: the same tools in one scrolling column, click to run."""

    def __init__(self, model):
        super().__init__(objectName="hstToolStrip")
        self.setModel(model)
        self.setFlow(W.QListView.Flow.TopToBottom)
        self.setWrapping(False)
        self.setEditTriggers(W.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setDragEnabled(False)
        self.setHorizontalScrollBarPolicy(Q.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(W.QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setAccessibleName("Docked tools")
        self.setItemDelegate(_CenteredIcon(self))

    def fit(self):
        _even_cells(self, lambda width, size: 1)  # one column as wide as the viewport: equal side gaps

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


class ToolsPage(W.QWidget):
    """settings: toolkit QSettings; runner: Toolkit._run, which reports results and errors in the status bar."""

    def __init__(self, settings, runner):
        super().__init__(objectName="hstToolsPage")
        self.setAttribute(Q.Qt.WidgetAttribute.WA_StyledBackground)
        self.settings, self.runner = settings, runner
        self.grid = _Grid()
        self.size = W.QSlider(Q.Qt.Orientation.Horizontal)
        self.size.setRange(*TOOL_ICON_RANGE)
        self.size.setValue(settings.value("tools/iconSize", TOOL_ICON, type=int))
        self.size.setAccessibleName("Icon size")
        self.size.setToolTip("Icon size")
        self.add = W.QPushButton("Add")
        self.add.setToolTip("Add a button from a Maya shelf.")
        self.add.setProperty("menuButton", True)
        self.add.setMenu(W.QMenu(self.add, aboutToShow=self._fill_add_menu))
        self.dock = W.QPushButton("Dock to side", checkable=True)
        self.dock.setToolTip("Show these tools as a scrolling column beside every tab.")
        self.strip = _Strip(self.grid.model())  # Toolkit places it beside the tabs
        top = W.QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(GAP)
        label = W.QLabel("Icon size")
        label.setBuddy(self.size)
        top.addWidget(label)
        top.addWidget(self.size, 1)
        top.addWidget(self.dock)
        top.addWidget(self.add)
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(PAGE_PAD, PAGE_PAD, PAGE_PAD, PAGE_PAD)
        layout.setSpacing(PAGE_PAD)
        layout.addLayout(top)
        layout.addWidget(self.grid, 1)

        self.grid.itemClicked.connect(lambda item: self.runner(lambda: run(item.data(_ROLE))))
        self.grid.itemDoubleClicked.connect(lambda item: self.runner(lambda: run(item.data(_ROLE), double=True)))
        self.grid.changed.connect(self._save)
        self.grid.dropped.connect(lambda entry, row: self.runner(lambda: self.add_entries([entry], row)))
        self.grid.setContextMenuPolicy(Q.Qt.ContextMenuPolicy.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._context)
        delete = G.QShortcut(G.QKeySequence(G.QKeySequence.StandardKey.Delete), self.grid)
        delete.setContext(Q.Qt.ShortcutContext.WidgetShortcut)
        delete.activated.connect(lambda: self.runner(self.remove_selected))
        self.size.valueChanged.connect(self._resize)
        self.strip.clicked.connect(lambda index: self.runner(lambda: run(index.data(_ROLE))))
        self.strip.doubleClicked.connect(lambda index: self.runner(lambda: run(index.data(_ROLE), double=True)))
        self.strip.setContextMenuPolicy(Q.Qt.ContextMenuPolicy.CustomContextMenu)
        self.strip.customContextMenuRequested.connect(
            lambda point: W.QMenu(self.strip).exec([W.QAction("Undock", self.strip, triggered=lambda: self.dock.setChecked(False))],
                                                   self.strip.viewport().mapToGlobal(point)))
        self.dock.toggled.connect(self._docked)

        stored = settings.value("tools/items")
        entries = json.loads(stored) if stored else (shelf_buttons(FIRST_SHELF) if FIRST_SHELF in shelves() else [])
        for entry in entries:
            self._append(entry)
        self._resize(self.size.value())
        self.dock.setChecked(settings.value("tools/docked", False, type=bool))
        self._docked(self.dock.isChecked())
        if not stored and entries:
            self._save()

    def entries(self):
        return [self.grid.item(row).data(_ROLE) for row in range(self.grid.count())]

    def _append(self, entry, row=None):
        item = W.QListWidgetItem()
        item.setData(_ROLE, entry)
        item.setToolTip(entry.get("label") or entry.get("command", "")[:60])
        item.setData(Q.Qt.ItemDataRole.AccessibleTextRole, entry.get("label") or "Tool")
        item.setIcon(icon(entry, TOOL_ICON_RANGE[1]))  # drawn once at the largest size; the view scales it down
        self.grid.insertItem(self.grid.count() if row is None else row, item)

    def add_entries(self, entries, row=None):
        for offset, entry in enumerate(entries):
            self._append(entry, None if row is None else row + offset)
        self._save()
        return f"Added {len(entries)} tool{'s' * (len(entries) != 1)}"

    def remove_selected(self):
        rows = sorted((self.grid.row(item) for item in self.grid.selectedItems()), reverse=True)
        for row in rows:
            self.grid.takeItem(row)
        self._save()
        return f"Removed {len(rows)} tool{'s' * (len(rows) != 1)}"

    def _save(self):
        self.settings.setValue("tools/items", json.dumps(self.entries()))

    def _resize(self, size):
        self.grid.setIconSize(Q.QSize(size, size))
        self.strip.setIconSize(Q.QSize(size, size))
        self.strip.setFixedWidth(size + 2 * GAP + 1)  # GAP each side (the 8 px scroll bar takes one when shown), 1 px edge
        self.grid.fit()
        self.strip.fit()
        self.settings.setValue("tools/iconSize", size)

    def _docked(self, docked):
        self.strip.setVisible(docked)
        self.settings.setValue("tools/docked", docked)

    def _context(self, point):
        menu = W.QMenu(self)
        if self.grid.itemAt(point) is not None:
            menu.addAction("Remove", lambda: self.runner(self.remove_selected))
            menu.addSeparator()
        self._fill_add_menu(menu.addMenu("Add from shelf"))
        menu.exec(self.grid.viewport().mapToGlobal(point))

    def _fill_add_menu(self, menu=None):
        menu = menu or self.add.menu()
        menu.clear()
        names = shelves()
        if not names:
            menu.addAction("No Maya shelves found").setEnabled(False)
        for shelf in names:
            buttons = shelf_buttons(shelf)
            submenu = menu.addMenu(shelf if buttons else f"{shelf} (open this shelf in Maya once to load it)")
            submenu.setEnabled(bool(buttons))  # Maya fills a shelf only when its tab is first shown
            if buttons:
                submenu.addAction("All buttons", lambda b=buttons: self.runner(lambda: self.add_entries(b)))
                submenu.addSeparator()
            for entry in buttons:
                submenu.addAction(icon(entry, TOOL_ICON), entry["label"] or entry["command"][:40],
                                  lambda e=entry: self.runner(lambda: self.add_entries([e])))
