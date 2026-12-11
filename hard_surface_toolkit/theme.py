"""Shared Qt design tokens and component styles."""

from pathlib import Path
import re

ICONS = (Path(__file__).parent / "icons").as_posix()
ARROW = 12            # combo and spin arrow glyph
ICON = 16             # icon-only segment glyph
TARGET = 24           # smallest click target (WCAG 2.5.8)

GAP = 8
SMALL_GAP = GAP // 2
PAGE_PAD = GAP + SMALL_GAP   # every tab page: visible edge inset; Assets and Tools also use it as row spacing
SCROLLBAR = GAP              # vertical scroll bar width; card pages always reserve it on the right
BODY_PX = 13
SECONDARY_PX = 12
CONTROL = 28
PILL = CONTROL // 2    # full pill radius for controls and tabs
CARD_RADIUS = 14
CARD_PAD = 8
HEADER = 24            # section card title row
FIELD_RADIUS = 10      # tables and lists
INDICATOR = 16         # checkbox box
VECTOR_FIELD = 64      # minimum width of one XYZ spin box
RESET = 20             # width of the reset-to-default arrow at a row end
LADDER_ROW = 32        # height of one value ladder cell: step over its value in the secondary size
LADDER_PX = 8          # horizontal drag per ladder step change of the value
LADDER_STEPS = (100, 10, 1, 0.1, 0.01, 0.001)
LADDER_VALUE_ROOM = "00"  # spare digits the ladder width keeps beyond the starting value
LADDER_PAD = 6          # horizontal text inset of a ladder cell
TAB_INSET = 3          # track color ring around the selected tab thumb
TAB_HEIGHT = 34        # tab bar pill height, taller than controls so the page switch reads as primary navigation
TAB_PILL = TAB_HEIGHT // 2
TAB_PAD = 5            # tab label side inset; six tabs fit the 360 px dock
TOOL_ICON = 32         # Tools tab icon size (Maya shelf size)
TOOL_ICON_RANGE = (20, 64)
ROW_HEIGHT = 26
STRIP_STROKE = 2
STRIP_HALO = 4
MIN_WIDTH = 360
DOCK_WIDTH = 720
DOCK_HEIGHT = 520
CARD_COLUMN_MIN = 400   # dock width per card column; wider docks flow cards into more columns
CARD_MAX_WIDTH = 560    # one card column never grows past this; extra width centers the grid
CARD_COLUMNS_MAX = 4
PAGE_MAX_WIDTH = 1600   # card grid width cap on large screens; the rest centers it
COLUMN_MIN = 48
ISSUE_ROWS = 7     # topology table fits every issue kind without scrolling
COLUMN_WIDTHS = {
    "asset": 116,
    "role": 48,
    "verts": 50,
    "edges": 56,
    "faces": 56,
    "tris": 48,
    "updated": 70,
    "uv_shells": 74,
    "hard_edges": 82,
    "soft_edges": 82,
    "locked_corners": 118,
}

# Maya 2026's own Qt palette (read live from QApplication.palette(), decided 2026-12-07 on owner request): Window
# canvas, Midlight cards, Base fields, Button controls, Dark lines, Highlight blue for selection, focus and the
# primary action. Hover, pressed and primary steps are derived from those. Maya's selection text contrast is 3.9:1.
COLORS = {
    "canvas": "#444444",          # Window
    "surface": "#373737",         # Midlight
    "stripe": "#3C3C3C",
    "control": "#5D5D5D",         # Button
    "field": "#2B2B2B",           # Base: text and number fields, check boxes
    "hover": "#6E6E6E",
    "field_hover": "#323232",
    "pressed": "#2D2D2D",         # Mid
    "line": "#252525",            # Dark
    "text": "#EEEEEE",            # ButtonText
    "muted": "#BBBBBB",           # WindowText
    "disabled": "#808080",        # disabled WindowText
    "accent": "#5285A6",          # Highlight
    "selected": "#5285A6",
    "primary": "#5285A6",
    "primary_hover": "#6294B5",
    "primary_pressed": "#466F8C",
    "primary_text": "#FFFFFF",    # HighlightedText
    "tab_selected": "#5285A6",
    "tab_selected_text": "#FFFFFF",
    "error": "#FFB4A9",
    "warning": "#F2D58A",
    # Axis colors (Maya / Houdini convention X red, Y green, Z blue), lightened to read on dark fields.
    "axis_x": "#FF7B72",
    "axis_y": "#85D46F",
    "axis_z": "#6FB2FF",
    "axis_text": "#202020",       # text and glyphs on an axis-colored thumb
}
AXIS_COLORS = {axis: COLORS[f"axis_{axis.lower()}"] for axis in "XYZ"}

# GNOME Adwaita symbolic icons (icons/adwaita, GNOME adwaita-icon-theme, LGPL-3 / CC-BY-SA-3) recolored per token.
_ADWAITA = (Path(ICONS) / "adwaita").as_posix()
_GLYPHS = {"chevron_down.svg": "pan-down", "chevron_up.svg": "pan-up", "reset.svg": "edit-undo"}
# Justify min / center / max: paragraph justify left / center / right; *_on for the selected thumb.
_JUSTIFY = {"Min": "format-justify-left", "Center": "format-justify-center", "Max": "format-justify-right"}
_GLYPHS.update({f"justify_{name.lower()}.svg": source for name, source in _JUSTIFY.items()})
_SELECTED_GLYPHS = {f"justify_{name.lower()}_on.svg": source for name, source in _JUSTIFY.items()}
# GNOME Adwaita Sans (GNOME adwaita-fonts, OFL-1.1), variable weight; Maya's own font stays the fallback.
FONT_FILE = (Path(__file__).parent / "fonts" / "AdwaitaSans-Regular.ttf").as_posix()
FONT_FAMILY = "Adwaita Sans"


def justify_icon(value, on=False):
    return f"{ICONS}/justify_{value.lower()}{'_on' if on else ''}.svg"


def _write_icons():
    """Glyphs follow the muted token (selected ones the axis thumb text token); files are rewritten only on a color change."""
    glyphs = [(name, source, COLORS["muted"]) for name, source in _GLYPHS.items()]
    glyphs += [(name, source, COLORS["axis_text"]) for name, source in _SELECTED_GLYPHS.items()]
    for name, source, color in glyphs:
        target = Path(ICONS) / name
        try:
            svg = re.sub(r'fill="#[0-9a-fA-F]+"', f'fill="{color}"',
                         (Path(_ADWAITA) / f"{source}-symbolic.svg").read_text(encoding="utf-8"))
            if not target.is_file() or target.read_text(encoding="utf-8") != svg:
                target.write_text(svg, encoding="utf-8")
        except OSError:
            pass  # read-only install: the shipped glyphs stay


def _load_font():
    """Registers Adwaita Sans with Qt once; returns the family to use, or None to keep the host font.
    Maya's QFontDatabase.families() omits application fonts, so trust the registration result instead."""
    global _font_family
    if _font_family is None:
        from PySide6 import QtGui
        families = QtGui.QFontDatabase.applicationFontFamilies(QtGui.QFontDatabase.addApplicationFont(FONT_FILE))
        _font_family = FONT_FAMILY if FONT_FAMILY in families else ""
    return _font_family or None


_font_family = None


def stylesheet():
    _write_icons()
    family = _load_font()
    font = f'font-family: "{family}";' if family else ""
    c = COLORS
    return f"""
    QWidget {{
        color: {c['text']}; font-size: {BODY_PX}px; {font}
    }}
    QWidget#hardSurfaceToolkitContent,
    QWidget#hstAssets,
    QWidget#hstForm,
    QScrollArea#hstFormPage,
    QScrollArea#hstFormPage > QWidget > QWidget {{ background: {c['canvas']}; }}
    QFrame#hstCard {{ background: {c['surface']}; border-radius: {CARD_RADIUS}px; }}
    QFrame#hstCard QWidget {{ background: transparent; }}
    QTabWidget::pane {{ border: 0; background: {c['canvas']}; }}
    QTabWidget::tab-bar {{ alignment: center; }}
    QTabBar {{ background: {c['canvas']}; }}
    QTabBar::tab {{
        min-height: {TAB_HEIGHT - 2}px; padding: 0 {TAB_PAD}px; margin: {GAP}px 1px {SMALL_GAP}px;
        background: transparent; color: {c['muted']}; border: 1px solid transparent; border-radius: {TAB_PILL}px;
    }}  /* separate pills on the canvas; Qt drops the radius when background-clip is padding, so no inset border */
    QTabBar::tab:selected {{ background: {c['tab_selected']}; color: {c['tab_selected_text']}; }}  /* no weight change: a bolder label widens its tab and shifts the bar */
    QTabBar::tab:hover:!selected {{ color: {c['text']}; background: {c['hover']}; }}
    QTabBar::tab:selected:focus {{ border-color: {c['accent']}; }}
    QTabBar QToolButton {{ background: {c['canvas']}; border: 0; }}
    QPushButton, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        min-height: {CONTROL}px; border: 1px solid transparent;
        padding: 0 {GAP + SMALL_GAP}px; border-radius: {PILL}px;
        background: {c['control']};
    }}
    QFrame#hstCard QPushButton, QFrame#hstCard QLineEdit, QFrame#hstCard QComboBox,
    QFrame#hstCard QSpinBox, QFrame#hstCard QDoubleSpinBox {{ background: {c['control']}; }}
    QLineEdit, QSpinBox, QDoubleSpinBox, QFrame#hstCard QLineEdit, QFrame#hstCard QSpinBox,
    QFrame#hstCard QDoubleSpinBox {{ background: {c['field']}; }}
    QComboBox, QSpinBox, QDoubleSpinBox {{ padding-right: {GAP * 3}px; }}
    QSpinBox#hstVector, QDoubleSpinBox#hstVector {{ padding: 0 {GAP}px; }}
    QSlider#hstStripReduction::groove:horizontal {{ height: {GAP}px; background: {c['field']}; border-radius: {GAP // 2}px; }}
    QSlider#hstStripReduction::sub-page:horizontal {{ background: {c['accent']}; border-radius: {GAP // 2}px; }}
    QSlider#hstStripReduction::handle:horizontal {{ background: {c['text']}; border: 1px solid {c['line']};
        width: {INDICATOR}px; margin: -{(INDICATOR - GAP) // 2}px 0; border-radius: {INDICATOR // 2}px; }}
    QSlider#hstStripReduction::handle:horizontal:hover, QSlider#hstStripReduction::handle:horizontal:focus {{
        border-color: {c['accent']}; }}
    QFrame#hstCard QFrame#hstSegment {{ background: {c['control']}; border-radius: {PILL}px; }}
    QFrame#hstCard QFrame#hstSegment QPushButton {{ min-height: {CONTROL - 2 * TAB_INSET}px; padding: 0 {GAP}px;
        background: transparent; color: {c['text']}; border: 1px solid transparent; border-radius: {PILL - TAB_INSET}px; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:hover:!checked {{ background: {c['hover']}; color: {c['text']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:checked {{ background: {c['tab_selected']};
        color: {c['tab_selected_text']}; font-weight: 600; }}
    QFrame#hstCard QFrame#hstSegment QPushButton[iconOnly="true"] {{ padding: 0; min-height: {TARGET - 2}px; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:focus {{ border-color: {c['accent']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton[axis="X"]:checked {{ background: {c['axis_x']}; color: {c['axis_text']}; }}
    QSpinBox#hstVector[axis="X"], QDoubleSpinBox#hstVector[axis="X"] {{ color: {c['axis_x']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton[axis="Y"]:checked {{ background: {c['axis_y']}; color: {c['axis_text']}; }}
    QSpinBox#hstVector[axis="Y"], QDoubleSpinBox#hstVector[axis="Y"] {{ color: {c['axis_y']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton[axis="Z"]:checked {{ background: {c['axis_z']}; color: {c['axis_text']}; }}
    QSpinBox#hstVector[axis="Z"], QDoubleSpinBox#hstVector[axis="Z"] {{ color: {c['axis_z']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:disabled {{ color: {c['disabled']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:checked:disabled {{ background: {c['hover']}; color: {c['muted']}; }}
    QToolButton#hstReset {{ border: 0; background: transparent; border-radius: {RESET // 2}px; }}
    QToolButton#hstReset:hover {{ background: {c['hover']}; }}
    QToolButton#hstReset:pressed {{ background: {c['pressed']}; }}
    QFrame#hstLadder {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: {GAP}px; }}
    QLabel#hstLadderStep {{ color: {c['muted']}; padding: 0 {LADDER_PAD}px; border-radius: {GAP}px; }}
    QLabel#hstLadderStep[current="true"] {{ color: {c['text']}; background: {c['selected']}; font-weight: 600; }}
    QComboBox::drop-down {{ border: 0; width: {GAP * 3}px; }}
    QComboBox::down-arrow, QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
        image: url({ICONS}/chevron_down.svg); width: {ARROW}px; height: {ARROW}px; }}
    QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({ICONS}/chevron_up.svg); width: {ARROW}px; height: {ARROW}px; }}
    QSpinBox::up-button, QSpinBox::down-button,
    QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ border: 0; width: {GAP * 2}px; background: transparent;
        margin-right: {GAP}px; }}
    QSpinBox::up-button, QDoubleSpinBox::up-button {{ subcontrol-position: top right; margin-top: {SMALL_GAP}px; }}
    QSpinBox::down-button, QDoubleSpinBox::down-button {{ subcontrol-position: bottom right; margin-bottom: {SMALL_GAP}px; }}
    QPushButton::menu-indicator {{ image: url({ICONS}/chevron_down.svg); width: {ARROW}px; height: {ARROW}px;
        subcontrol-origin: padding; subcontrol-position: center right; right: {GAP}px; }}
    QPushButton[menuButton="true"] {{ padding-right: {GAP * 3}px; }}
    QFrame#hstCard QLabel {{ min-height: {CONTROL}px; color: {c['muted']}; }}
    QComboBox QAbstractItemView {{ background: {c['surface']}; border: 1px solid {c['line']};
        selection-background-color: {c['selected']}; outline: 0; padding: {SMALL_GAP}px; }}
    QPushButton:hover, QComboBox:hover {{ background: {c['hover']}; }}
    QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover {{ background: {c['field_hover']}; }}
    QFrame#hstCard QPushButton:hover, QFrame#hstCard QComboBox:hover {{ background: {c['hover']}; }}
    QPushButton:pressed, QPushButton:checked {{ background: {c['pressed']}; }}
    QPushButton:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
        border-color: {c['accent']};
    }}
    QPushButton:disabled, QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
        color: {c['disabled']}; background: {c['surface']}; }}
    QComboBox:on {{ border-color: {c['accent']}; }}
    QPushButton#hstPrimary, QFrame#hstCard QPushButton#hstPrimary {{ background: {c['primary']};
        color: {c['primary_text']}; font-weight: 600; }}
    QPushButton#hstPrimary:hover, QFrame#hstCard QPushButton#hstPrimary:hover {{ background: {c['primary_hover']}; }}
    QPushButton#hstPrimary:pressed {{ background: {c['primary_pressed']}; }}
    QPushButton#hstPrimary:focus {{ border-color: {c['accent']}; }}
    QPushButton#hstPrimary:disabled {{ background: {c['surface']}; color: {c['disabled']}; }}
    QCheckBox {{ spacing: {GAP}px; min-height: {CONTROL}px; }}
    QCheckBox::indicator {{ width: {INDICATOR}px; height: {INDICATOR}px; border-radius: {INDICATOR // 3}px;
        background: {c['field']}; border: 1px solid {c['line']}; }}
    QCheckBox::indicator:hover {{ border-color: {c['muted']}; }}
    QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; }}
    QCheckBox::indicator:indeterminate {{ background: {c['warning']}; border-color: {c['warning']}; }}
    QSpinBox[mixed="true"], QDoubleSpinBox[mixed="true"], QComboBox[mixed="true"],
    QFrame#hstCard QFrame#hstSegment[mixed="true"] {{ border: 1px solid {c['warning']}; }}
    QCheckBox::indicator:checked:hover {{ background: {c['primary_hover']}; border-color: {c['primary_hover']}; }}
    QCheckBox:disabled {{ color: {c['disabled']}; }}
    QCheckBox::indicator:disabled {{ background: {c['surface']}; border-color: {c['surface']}; }}
    QCheckBox:focus {{ color: {c['accent']}; }}
    QDialog, QMessageBox, QInputDialog {{ background: {c['canvas']}; }}
    QMessageBox QLabel {{ color: {c['text']}; }}
    QDialogButtonBox QPushButton {{ min-width: {CONTROL * 3}px; }}
    QDialog QPushButton:default {{ background: {c['primary']}; color: {c['primary_text']}; font-weight: 600; }}
    QDialog QPushButton:default:hover {{ background: {c['primary_hover']}; }}
    QPlainTextEdit, QTextEdit {{ background: {c['surface']}; color: {c['text']}; border: 1px solid transparent;
        border-radius: {FIELD_RADIUS}px; padding: {SMALL_GAP}px {GAP}px; selection-background-color: {c['selected']}; }}
    QTableView, QTreeView, QListView {{
        background: {c['surface']}; alternate-background-color: {c['stripe']};
        selection-background-color: {c['selected']}; selection-color: {c['text']};
        border: 1px solid transparent; border-radius: {FIELD_RADIUS}px; outline: 0;
    }}
    QFrame#hstCard QTableView, QFrame#hstCard QTreeView, QFrame#hstCard QListView {{ background: {c['canvas']}; }}
    /* large blocks (tables, lists, text areas) show no focus outline: the selection marks them (decided 2026-12-07) */
    QWidget#hstToolsPage {{ background: {c['canvas']}; }}
    QListView#hstTools::item, QListView#hstToolStrip::item {{ border-radius: {SMALL_GAP}px; }}
    QListView#hstToolStrip {{ background: {c['canvas']}; border: 0; border-right: 1px solid {c['line']}; border-radius: 0; }}
    QHeaderView::section {{ padding: 0 {GAP}px; }}
    QTableView::item, QTreeView::item {{ padding: 0 {GAP - 3}px; background: transparent; }}  /* +3 px Qt text margin = header inset; a background makes Qt apply the padding to every row, not only selected ones */
    QTableView::item:hover, QTreeView::item:hover, QListView::item:hover {{ background: {c['hover']}; }}
    QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {{ background: {c['selected']}; }}
    QHeaderView {{ background: transparent; }}
    QHeaderView::section {{
        background: transparent; color: {c['muted']}; min-height: {ROW_HEIGHT}px;
        border: 0; border-bottom: 1px solid {c['line']};
    }}
    QHeaderView::section:hover {{ color: {c['text']}; }}
    QTableCornerButton::section {{ background: transparent; border: 0; }}
    QScrollBar:vertical {{ background: transparent; width: {SCROLLBAR}px; margin: {SMALL_GAP}px 0; }}
    QScrollBar:horizontal {{ background: transparent; height: {GAP}px; margin: 0 {SMALL_GAP}px; }}
    QScrollBar::handle {{ background: {c['pressed']}; border-radius: {SMALL_GAP}px; min-height: {CONTROL}px; min-width: {CONTROL}px; }}
    QScrollBar::handle:hover {{ background: {c['muted']}; }}
    QScrollBar::handle:disabled {{ background: transparent; }}
    QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{
        width: 0; height: 0; background: transparent; }}
    QMenu {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: {FIELD_RADIUS}px;
        padding: {SMALL_GAP}px; }}
    QMenu::item {{ padding: {SMALL_GAP + 2}px {GAP * 3}px; border-radius: {SMALL_GAP * 2}px; }}
    QMenu::item:selected {{ background: {c['hover']}; }}
    QMenu::separator {{ height: 1px; background: {c['line']}; margin: {SMALL_GAP}px {GAP}px; }}
    QToolTip {{ background: {c['surface']}; color: {c['text']}; border: 1px solid {c['line']};
        border-radius: {SMALL_GAP * 2}px; padding: {SMALL_GAP}px {GAP}px; }}
    QToolButton#hstSection {{ color: {c['text']}; font-weight: 600; border: 0; background: transparent;
        min-height: {HEADER}px; padding: 0 {SMALL_GAP}px 0 0; border-radius: {GAP}px; }}
    QToolButton#hstSection:hover {{ color: {c['accent']}; }}
    QToolButton#hstSection:focus {{ color: {c['accent']}; }}
    QLabel#hstSecondary {{
        color: {c['muted']}; font-size: {SECONDARY_PX}px;
    }}
    QLineEdit#hstStatus, QLabel#hstContext {{ font-size: {BODY_PX}px; }}
    QLineEdit#hstStatus {{ background: {c['canvas']}; border: 0; border-radius: 0;
        padding: 0 {GAP + SMALL_GAP}px; min-height: {TARGET}px; }}
    QLabel#hstContext {{ background: {c['canvas']}; padding: 0 {GAP + SMALL_GAP}px; min-height: {TARGET}px; }}
    QLineEdit#hstStatus[failed="true"] {{ color: {c['error']}; }}
    QPushButton#hstResult {{ font-weight: 600; text-align: left; }}
    QPushButton#hstResult QLabel {{ color: {c['text']}; font-weight: 600; background: transparent; min-height: 0; }}
    QPushButton#hstResult:disabled QLabel {{ color: {c['disabled']}; }}
    """
