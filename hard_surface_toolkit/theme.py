"""Shared Qt design tokens and component styles."""

GAP = 8
SMALL_GAP = GAP // 2
BODY_PX = 13
SECONDARY_PX = 12
CONTROL = 28
ROW_HEIGHT = CONTROL
MIN_WIDTH = 360
DOCK_WIDTH = 720
DOCK_HEIGHT = 520
FORM_MAX_WIDTH = 720
STATUS_STRETCH = 3   # last action : selection context width ratio in the status row
CONTEXT_STRETCH = 2
COLUMN_MIN = 48
ISSUE_ROWS = 7     # topology table fits every issue kind without scrolling
COLUMN_WIDTHS = (164, 54, 56, 56, 56, 56, 74, 82, 82, 118)

COLORS = {
    "canvas": "#23262A",
    "surface": "#2A2E33",
    "stripe": "#2E3338",
    "hover": "#363D45",
    "pressed": "#414953",
    "line": "#464D55",
    "text": "#F1F3F5",
    "muted": "#C0C7CF",
    "disabled": "#A0A8B1",
    "accent": "#A4C7F7",
    "selected": "#334E72",
    "primary": "#A4C7F7",
    "primary_hover": "#BCD6FC",
    "primary_pressed": "#8FB4E8",
    "primary_text": "#182B44",
    "error": "#FFB7AB",
    "warning": "#F5D68A",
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
    QTabWidget::pane {{ border: 0; background: {c['canvas']}; }}
    QTabBar::tab {{
        min-height: {CONTROL}px; padding: 0 {GAP * 2}px;
        background: {c['canvas']}; color: {c['muted']};
        border-bottom: 2px solid {c['line']};
    }}
    QTabBar::tab:selected {{ color: {c['text']}; background: {c['surface']};
        border-bottom-color: {c['accent']}; }}
    QTabBar::tab:hover {{ background: {c['hover']}; }}
    QTabBar::tab:focus {{ border-bottom-color: {c['accent']}; }}
    QPushButton, QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        min-height: {CONTROL - 2}px; border: 1px solid {c['line']};
        padding: 0 {GAP}px; border-radius: {SMALL_GAP}px;
        background: {c['surface']};
    }}
    QComboBox, QSpinBox, QDoubleSpinBox {{ padding-right: {GAP * 2}px; }}
    QComboBox QAbstractItemView {{ background: {c['surface']};
        selection-background-color: {c['selected']}; }}
    QPushButton:hover, QComboBox:hover {{ background: {c['hover']}; }}
    QPushButton:pressed, QPushButton:checked {{ background: {c['pressed']}; }}
    QPushButton:focus, QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTableView:focus {{
        border-color: {c['accent']};
    }}
    QPushButton:disabled {{ color: {c['disabled']}; background: {c['canvas']}; }}
    QPushButton#hstPrimary {{ background: {c['primary']}; color: {c['primary_text']};
        border-color: {c['primary']}; font-weight: 600; }}
    QPushButton#hstPrimary:hover {{ background: {c['primary_hover']}; }}
    QPushButton#hstPrimary:pressed {{ background: {c['primary_pressed']}; }}
    QPushButton#hstPrimary:focus {{ border-color: {c['text']}; }}
    QPushButton#hstPrimary:disabled {{ background: {c['canvas']}; color: {c['disabled']};
        border-color: {c['line']}; }}
    QTableView {{
        background: {c['surface']}; alternate-background-color: {c['stripe']};
        selection-background-color: {c['selected']}; selection-color: {c['text']};
        border: 1px solid {c['line']}; outline: 0;
    }}
    QTableView::item, QHeaderView::section {{ padding: 0 {SMALL_GAP}px; }}
    QHeaderView::section {{
        background: {c['canvas']}; color: {c['muted']}; min-height: {CONTROL}px;
        border: 0; border-bottom: 1px solid {c['line']};
    }}
    QHeaderView::section:hover {{ background: {c['hover']}; }}
    QMenu {{ background: {c['surface']}; border: 1px solid {c['line']}; padding: {SMALL_GAP}px; }}
    QMenu::item {{ padding: {SMALL_GAP}px {GAP * 3}px; }}
    QMenu::item:selected {{ background: {c['selected']}; }}
    QToolButton#hstSection {{ color: {c['text']}; font-weight: 600; border: 0; background: transparent;
        min-height: {CONTROL}px; margin-top: {SMALL_GAP}px; padding: 0 {SMALL_GAP}px 0 0; }}
    QToolButton#hstSection:hover {{ background: {c['hover']}; }}
    QToolButton#hstSection:focus {{ color: {c['accent']}; }}
    QLabel#hstSecondary, QLineEdit#hstStatus, QLabel#hstContext {{
        color: {c['muted']}; font-size: {SECONDARY_PX}px;
    }}
    QLineEdit#hstStatus {{
        background: {c['canvas']}; border: 0;
        border-top: 1px solid {c['line']}; border-radius: 0;
    }}
    QLabel#hstContext {{ background: {c['canvas']}; border-top: 1px solid {c['line']};
        padding: 0 {GAP}px; min-height: {CONTROL - 2}px; }}
    QLineEdit#hstStatus[failed="true"] {{ color: {c['error']}; }}
    QPushButton#hstResult {{ font-weight: 600; text-align: left; }}
    """
