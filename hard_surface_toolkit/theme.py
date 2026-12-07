"""Shared Qt design tokens and component styles."""

from pathlib import Path

ICONS = (Path(__file__).parent / "icons").as_posix()
ARROW = 12            # combo and spin arrow glyph

GAP = 8
SMALL_GAP = GAP // 2
BODY_PX = 13
SECONDARY_PX = 12
CONTROL = 32
PILL = CONTROL // 2    # full pill radius for controls and tabs
CARD_RADIUS = 16
CARD_PAD = 12
FIELD_RADIUS = 10      # tables and lists
INDICATOR = 16         # checkbox box
VECTOR_FIELD = 64      # minimum width of one XYZ spin box
TAB_INSET = 3          # track color ring around the selected tab thumb
ROW_HEIGHT = 28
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

COLORS = {
    "canvas": "#131418",
    "surface": "#1E2025",
    "stripe": "#24262C",
    "control": "#2B2E35",
    "hover": "#363A42",
    "pressed": "#41454F",
    "line": "#3A3E47",
    "text": "#ECEEF2",
    "muted": "#B6BAC4",
    "disabled": "#8E939D",
    "accent": "#AEB6FF",
    "selected": "#353B68",
    "primary": "#ECEEF2",
    "primary_hover": "#FFFFFF",
    "primary_pressed": "#D4D7DE",
    "primary_text": "#15161A",
    "tab_selected": "#ECEEF2",
    "tab_selected_text": "#15161A",
    "error": "#FFB4A9",
    "warning": "#F2D58A",
}


def stylesheet():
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
    QTabBar::tab:hover:!selected {{ color: {c['text']}; }}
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
    QFrame#hstCard QLabel {{ min-height: {CONTROL}px; }}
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
        min-height: {CONTROL}px; padding: 0 {SMALL_GAP}px 0 0; border-radius: {GAP}px; }}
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
