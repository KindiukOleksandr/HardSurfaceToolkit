"""Shared Qt design tokens and component styles."""

from pathlib import Path

ICONS = (Path(__file__).parent / "icons").as_posix()
ARROW = 12            # combo and spin arrow glyph
ICON = 16             # icon-only segment glyph
TARGET = 24           # smallest click target (WCAG 2.5.8)

GAP = 8
SMALL_GAP = GAP // 2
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
LADDER_ROW = 24        # height of one value ladder step; vertical drag of this much picks the next step
LADDER_PX = 8          # horizontal drag per ladder step change of the value
LADDER_STEPS = (100, 10, 1, 0.1, 0.01, 0.001)
TAB_INSET = 3          # track color ring around the selected tab thumb
ROW_HEIGHT = 26
MIN_WIDTH = 360
DOCK_WIDTH = 720
DOCK_HEIGHT = 520
CARD_COLUMN_MIN = 400   # dock width per card column; wider docks flow cards into more columns
CARD_MAX_WIDTH = 560    # one card column never grows past this; extra width centers the grid
CARD_COLUMNS_MAX = 4
PAGE_MAX_WIDTH = 1600   # card grid width cap on large screens; the rest centers it
STATUS_STRETCH = 3   # last action : selection context width ratio in the status row
CONTEXT_STRETCH = 2
COLUMN_MIN = 48
ISSUE_ROWS = 7     # topology table fits every issue kind without scrolling
COLUMN_WIDTHS = (164, 54, 56, 56, 56, 56, 74, 82, 82, 118)

# Cool neutrals tinted toward the reference's blue-violet; one periwinkle accent carries focus, selection and
# the primary action. Hover and pressed steps are wide enough to read at a glance.
COLORS = {
    "canvas": "#111216",
    "surface": "#1B1D24",
    "stripe": "#21242C",
    "control": "#272A34",
    "hover": "#363B52",
    "pressed": "#444B70",
    "line": "#363A47",
    "text": "#EDEFF5",
    "muted": "#B3B8C7",
    "disabled": "#8A8FA1",
    "accent": "#AEB8FF",
    "selected": "#3B4380",
    "primary": "#B4BEFF",
    "primary_hover": "#CAD1FF",
    "primary_pressed": "#9AA6F5",
    "primary_text": "#14152A",
    "tab_selected": "#E4E7FF",
    "tab_selected_text": "#14152A",
    "error": "#FFB4A9",
    "warning": "#F2D58A",
}

_GLYPHS = {"chevron_down.svg": "M7 10l5 5 5-5", "chevron_up.svg": "M7 14l5-5 5 5",
           "reset.svg": "M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8M3 3v5h5"}
# Justify glyphs: guide line at the bounds min, center or max with the box against it; *_on for the selected thumb.
_JUSTIFY = {"Min": "M5 4v16M9 8h10v8H9z", "Center": "M12 4v16M7 8h10v8H7z", "Max": "M19 4v16M5 8h10v8H5z"}
_GLYPHS.update({f"justify_{name.lower()}.svg": path for name, path in _JUSTIFY.items()})
_SELECTED_GLYPHS = {f"justify_{name.lower()}_on.svg": path for name, path in _JUSTIFY.items()}


def justify_icon(value, on=False):
    return f"{ICONS}/justify_{value.lower()}{'_on' if on else ''}.svg"


def _write_icons():
    """Glyphs follow the muted token (selected ones the thumb text token); files are rewritten only on a color change."""
    glyphs = [(name, path, COLORS["muted"]) for name, path in _GLYPHS.items()]
    glyphs += [(name, path, COLORS["tab_selected_text"]) for name, path in _SELECTED_GLYPHS.items()]
    for name, path, color in glyphs:
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{}" stroke-width="2.5" '
               'stroke-linecap="round" stroke-linejoin="round"><path d="{}"/></svg>\n').format(color, path)
        target = Path(ICONS) / name
        try:
            if not target.is_file() or target.read_text(encoding="utf-8") != svg:
                target.write_text(svg, encoding="utf-8")
        except OSError:
            pass  # read-only install: the shipped glyphs stay


def stylesheet():
    _write_icons()
    c = COLORS
    return f"""
    QWidget {{
        color: {c['text']}; font-size: {BODY_PX}px;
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
        min-height: {CONTROL - 2 * TAB_INSET}px; padding: 0 {GAP}px; margin: {GAP}px 0 {SMALL_GAP}px;
        background: {c['surface']}; color: {c['muted']}; border: {TAB_INSET}px solid {c['surface']}; border-radius: 0;
    }}
    QTabBar::tab:first {{ border-top-left-radius: {PILL}px; border-bottom-left-radius: {PILL}px; }}
    QTabBar::tab:last {{ border-top-right-radius: {PILL}px; border-bottom-right-radius: {PILL}px; }}
    QTabBar::tab:selected {{ background: {c['tab_selected']}; color: {c['tab_selected_text']}; font-weight: 600;
        border-radius: {PILL}px; }}
    QTabBar::tab:hover:!selected {{ color: {c['text']}; background: {c['hover']}; border-radius: {PILL}px; }}
    QTabBar::tab:selected:focus {{ border-color: {c['accent']}; }}
    QTabBar QToolButton {{ background: {c['canvas']}; border: 0; }}
    QPushButton, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        min-height: {CONTROL}px; border: 1px solid transparent;
        padding: 0 {GAP + SMALL_GAP}px; border-radius: {PILL}px;
        background: {c['control']};
    }}
    QFrame#hstCard QPushButton, QFrame#hstCard QLineEdit, QFrame#hstCard QComboBox,
    QFrame#hstCard QSpinBox, QFrame#hstCard QDoubleSpinBox {{ background: {c['control']}; }}
    QComboBox, QSpinBox, QDoubleSpinBox {{ padding-right: {GAP * 3}px; }}
    QDoubleSpinBox#hstVector {{ padding: 0 {GAP}px; }}
    QFrame#hstCard QFrame#hstSegment {{ background: {c['control']}; border-radius: {PILL}px; }}
    QFrame#hstCard QFrame#hstSegment QPushButton {{ min-height: {CONTROL - 2 * TAB_INSET}px; padding: 0 {GAP}px;
        background: transparent; color: {c['muted']}; border: 1px solid transparent; border-radius: {PILL - TAB_INSET}px; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:hover:!checked {{ background: {c['hover']}; color: {c['text']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:checked {{ background: {c['tab_selected']};
        color: {c['tab_selected_text']}; font-weight: 600; }}
    QFrame#hstCard QFrame#hstSegment QPushButton[iconOnly="true"] {{ padding: 0; min-height: {TARGET - 2}px; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:focus {{ border-color: {c['accent']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:disabled {{ color: {c['disabled']}; }}
    QFrame#hstCard QFrame#hstSegment QPushButton:checked:disabled {{ background: {c['hover']}; color: {c['muted']}; }}
    QToolButton#hstReset {{ border: 0; background: transparent; border-radius: {RESET // 2}px; }}
    QToolButton#hstReset:hover {{ background: {c['hover']}; }}
    QToolButton#hstReset:pressed {{ background: {c['pressed']}; }}
    QFrame#hstLadder {{ background: {c['surface']}; border: 1px solid {c['line']}; border-radius: {GAP}px; }}
    QLabel#hstLadderStep {{ color: {c['muted']}; padding: 0 {GAP + SMALL_GAP}px; border-radius: {GAP}px; }}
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
    QPushButton:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover {{ background: {c['hover']}; }}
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
        background: {c['control']}; border: 1px solid {c['line']}; }}
    QCheckBox::indicator:hover {{ border-color: {c['muted']}; }}
    QCheckBox::indicator:checked {{ background: {c['accent']}; border-color: {c['accent']}; }}
    QCheckBox::indicator:checked:hover {{ background: {c['primary']}; border-color: {c['primary']}; }}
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
    QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {c['accent']}; }}
    QTableView, QListView {{
        background: {c['surface']}; alternate-background-color: {c['stripe']};
        selection-background-color: {c['selected']}; selection-color: {c['text']};
        border: 0; border-radius: {FIELD_RADIUS}px; outline: 0;
    }}
    QFrame#hstCard QTableView, QFrame#hstCard QListView {{ background: {c['canvas']}; }}
    QTableView:focus, QListView:focus {{ border: 1px solid {c['accent']}; }}
    QTableView::item, QHeaderView::section {{ padding: 0 {SMALL_GAP}px; }}
    QTableView::item:hover, QListView::item:hover {{ background: {c['hover']}; }}
    QTableView::item:selected, QListView::item:selected {{ background: {c['selected']}; }}
    QHeaderView {{ background: transparent; }}
    QHeaderView::section {{
        background: transparent; color: {c['muted']}; min-height: {ROW_HEIGHT}px;
        border: 0; border-bottom: 1px solid {c['line']};
    }}
    QHeaderView::section:hover {{ color: {c['text']}; }}
    QTableCornerButton::section {{ background: transparent; border: 0; }}
    QScrollBar:vertical {{ background: transparent; width: {GAP}px; margin: {SMALL_GAP}px 0; }}
    QScrollBar:horizontal {{ background: transparent; height: {GAP}px; margin: 0 {SMALL_GAP}px; }}
    QScrollBar::handle {{ background: {c['pressed']}; border-radius: {SMALL_GAP}px; min-height: {CONTROL}px; min-width: {CONTROL}px; }}
    QScrollBar::handle:hover {{ background: {c['muted']}; }}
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
    QLabel#hstSecondary, QLineEdit#hstStatus, QLabel#hstContext {{
        color: {c['muted']}; font-size: {SECONDARY_PX}px;
    }}
    QLineEdit#hstStatus {{ background: {c['canvas']}; border: 0; border-radius: 0; padding: 0 {GAP + SMALL_GAP}px; }}
    QLabel#hstContext {{ background: {c['canvas']}; padding: 0 {GAP + SMALL_GAP}px; min-height: {CONTROL}px; }}
    QLineEdit#hstStatus[failed="true"] {{ color: {c['error']}; }}
    QPushButton#hstResult {{ font-weight: 600; text-align: left; }}
    """
