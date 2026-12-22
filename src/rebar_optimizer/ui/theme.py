"""Colours, fonts and the stylesheet, in one place (6.3)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPalette
from PySide6.QtWidgets import QApplication

FONT_FAMILIES = ["Segoe UI", "Leelawadee UI", "Tahoma"]
"""Segoe UI first; Leelawadee UI covers Thai glyphs on Windows."""
FONT_POINT_SIZE = 10
RESOURCES = Path(__file__).resolve().parent / "resources"


@dataclass(frozen=True)
class Theme:
    dark: bool
    window: str
    surface: str
    surface_alt: str
    text: str
    text_muted: str
    border: str
    indicator: str
    """Outline of unchecked radio buttons and checkboxes (must stand out from surface)."""
    accent: str
    accent_text: str
    danger: str
    danger_surface: str
    warning_surface: str
    warning_text: str
    success: str


LIGHT = Theme(
    dark=False,
    window="#f4f5f7",
    surface="#ffffff",
    surface_alt="#eef0f3",
    text="#1f2328",
    text_muted="#5c6370",
    border="#d0d4da",
    indicator="#8a919c",
    accent="#1f6feb",
    accent_text="#ffffff",
    danger="#c62828",
    danger_surface="#fdecea",
    warning_surface="#fff4e5",
    warning_text="#8a4b00",
    success="#2e7d32",
)

DARK = Theme(
    dark=True,
    window="#1e1f22",
    surface="#2b2d31",
    surface_alt="#33363b",
    text="#e6e7e9",
    text_muted="#a3a8b0",
    border="#44484f",
    indicator="#9aa0a8",
    accent="#4c8dff",
    accent_text="#0b1220",
    danger="#f58a8a",
    danger_surface="#3a2224",
    warning_surface="#3a2e1a",
    warning_text="#ffcc80",
    success="#6fcf73",
)


def system_prefers_dark() -> bool:
    hints = QGuiApplication.styleHints()
    return hints.colorScheme() == Qt.ColorScheme.Dark


def current_theme() -> Theme:
    return DARK if system_prefers_dark() else LIGHT


def resolve_theme(choice: str) -> Theme:
    """The saved choice (``"light"`` / ``"dark"`` / anything else = follow Windows)."""
    return {"light": LIGHT, "dark": DARK}.get(choice) or current_theme()


def app_font() -> QFont:
    font = QFont()
    font.setFamilies(FONT_FAMILIES)
    font.setPointSize(FONT_POINT_SIZE)
    return font


def stylesheet(theme: Theme) -> str:
    t = theme
    check_icon = (RESOURCES / "check.svg").as_posix()  # QSS url() needs forward slashes
    return f"""
QWidget {{ color: {t.text}; }}
QMainWindow, QDialog {{ background: {t.window}; }}
QGroupBox {{
    background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px;
    margin-top: 26px; padding: 4px; font-weight: 600;
}}
QGroupBox#untitled {{ margin-top: 0; }}
QGroupBox::title {{
    subcontrol-origin: margin; left: 0; top: 0; padding: 2px 0; color: {t.text};
}}
QLineEdit, QPlainTextEdit, QTableWidget, QListWidget {{
    background: {t.surface}; border: 1px solid {t.border};
    border-radius: 6px; padding: 4px 6px;
    selection-background-color: {t.accent}; selection-color: {t.accent_text};
}}
/* Fields need a 3:1 outline (WCAG 1.4.11); the plain border token is decorative. */
QLineEdit {{ border-color: {t.indicator}; placeholder-text-color: {t.text_muted}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTableWidget:focus, QListWidget:focus {{
    border-color: {t.accent};
}}
QLineEdit[invalid="true"] {{ border: 1px solid {t.danger}; background: {t.danger_surface}; }}
QLineEdit[invalid="true"]:focus {{ border: 2px solid {t.danger}; padding: 3px 5px; }}
QLabel#fieldError {{ color: {t.danger}; }}
/* Fusion outlines indicators with a darker shade of the window colour, which
   vanishes on a dark window: draw them explicitly in both themes. */
QRadioButton::indicator, QCheckBox::indicator {{
    width: 14px; height: 14px; border: 1px solid {t.indicator}; background: {t.surface};
}}
QRadioButton::indicator {{ border-radius: 8px; }}
QCheckBox::indicator {{ border-radius: 3px; }}
QRadioButton::indicator:hover, QCheckBox::indicator:hover {{ border-color: {t.accent}; }}
QRadioButton::indicator:checked {{
    border-color: {t.accent};
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
        stop:0 {t.accent}, stop:0.45 {t.accent}, stop:0.55 {t.surface}, stop:1 {t.surface});
}}
QCheckBox::indicator:checked {{
    border-color: {t.accent}; background: {t.accent}; image: url("{check_icon}");
}}
QSpinBox:disabled, QDoubleSpinBox:disabled, QLineEdit:disabled {{ color: {t.text_muted}; }}
QRadioButton::indicator:disabled, QCheckBox::indicator:disabled {{
    border-color: {t.border}; background: {t.surface_alt};
}}
/* A locked form must still show what was chosen. */
QRadioButton::indicator:checked:disabled {{
    background: qradialgradient(cx:0.5, cy:0.5, radius:0.5, fx:0.5, fy:0.5,
        stop:0 {t.indicator}, stop:0.45 {t.indicator},
        stop:0.55 {t.surface_alt}, stop:1 {t.surface_alt});
}}
QCheckBox::indicator:checked:disabled {{ background: {t.indicator}; }}
QRadioButton::indicator:focus, QCheckBox::indicator:focus {{
    width: 12px; height: 12px; border: 2px solid {t.accent};
}}
QLabel#muted {{ color: {t.text_muted}; }}
QPushButton {{
    background: {t.surface_alt}; border: 1px solid {t.border};
    border-radius: 6px; padding: 6px 14px;
}}
QPushButton:hover {{ border-color: {t.accent}; }}
QPushButton:focus {{ border: 2px solid {t.accent}; padding: 5px 13px; }}
QPushButton:disabled {{ color: {t.text_muted}; }}
QPushButton#quiet {{ background: transparent; border-color: transparent; color: {t.text_muted}; }}
QPushButton#quiet:hover, QPushButton#quiet:focus {{ border-color: {t.accent}; }}
QPushButton#primary {{
    background: {t.accent}; color: {t.accent_text}; font-weight: 600;
    border: 1px solid {t.accent};
}}
QPushButton#primary:hover {{ border-color: {t.text}; }}
QPushButton#primary:focus {{ border: 2px solid {t.text}; }}
QPushButton#primary:disabled {{
    background: {t.border}; border-color: {t.border}; color: {t.text_muted};
}}
QPushButton#danger {{ color: {t.danger}; border-color: {t.danger}; }}
QPushButton#danger:disabled {{ color: {t.text_muted}; border-color: {t.border}; }}
QToolButton#sectionHeader {{
    background: transparent; border: 1px solid transparent; border-radius: 6px;
    padding: 5px 4px; font-weight: 600;
}}
QToolButton#sectionHeader:hover {{ background: {t.surface_alt}; }}
QToolButton#sectionHeader:focus {{ border-color: {t.accent}; }}
QProgressBar {{
    background: {t.surface_alt}; border: none; border-radius: 4px; max-height: 8px;
}}
QProgressBar::chunk {{ background: {t.accent}; border-radius: 4px; }}
QFrame#warningBanner {{
    background: {t.warning_surface}; border: 1px solid {t.warning_text}; border-radius: 8px;
}}
QScrollArea#bannerScroll, QScrollArea#bannerScroll QWidget#qt_scrollarea_viewport,
QScrollArea#bannerScroll QLabel {{
    background: transparent;
}}
/* Keyboard users scroll these areas, so their focus must show. */
QScrollArea#bannerScroll, QTabWidget QScrollArea {{ border: 1px solid transparent; }}
QScrollArea#bannerScroll:focus, QTabWidget QScrollArea:focus {{ border-color: {t.accent}; }}
QFrame#warningBanner QLabel {{ color: {t.warning_text}; }}
QFrame#summaryCard {{ background: {t.surface}; border: 1px solid {t.border}; border-radius: 8px; }}
QLabel#metricValue {{ font-size: 15pt; font-weight: 600; }}
QWidget#toast {{ background: {t.text}; border-radius: 8px; }}
QWidget#toast QLabel {{ color: {t.window}; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{
    padding: 6px 14px; color: {t.text_muted}; background: transparent;
    border: none; border-bottom: 2px solid transparent;
}}
QTabBar::tab:hover {{ color: {t.text}; }}
QTabBar::tab:selected {{ color: {t.text}; font-weight: 600; border-bottom-color: {t.accent}; }}
QTabBar::tab:selected:focus {{ background: {t.surface_alt}; }}
QLabel#metricLabel {{ color: {t.text_muted}; }}
QHeaderView::section {{
    background: {t.surface_alt}; border: none;
    border-bottom: 1px solid {t.border}; padding: 4px 6px;
}}
"""


def apply_theme(app: QApplication, theme: Theme | None = None) -> Theme:
    """Fusion style, our font, palette and stylesheet. Returns the theme used."""
    theme = theme or current_theme()
    app.setStyle("Fusion")
    app.setFont(app_font())
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(theme.window))
    palette.setColor(QPalette.ColorRole.Base, QColor(theme.surface))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(theme.surface_alt))
    palette.setColor(QPalette.ColorRole.Text, QColor(theme.text))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(theme.text))
    palette.setColor(QPalette.ColorRole.Button, QColor(theme.surface_alt))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(theme.text))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(theme.accent))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(theme.accent_text))
    app.setPalette(palette)
    app.setStyleSheet(stylesheet(theme))
    return theme
