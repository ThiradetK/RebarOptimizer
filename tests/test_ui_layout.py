"""The window stays usable at small sizes and the theme meets contrast minimums."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QScrollArea, QWidget
from pytestqt.qtbot import QtBot

from rebar_optimizer.i18n.th import GUI_TEXT
from rebar_optimizer.ui.main_window import MainWindow
from rebar_optimizer.ui.theme import DARK, LIGHT, Theme
from tests.conftest import MakeXlsx

pytestmark = pytest.mark.gui


def contrast(a: str, b: str) -> float:
    def luminance(color: str) -> float:
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("theme", [LIGHT, DARK])
def test_text_and_field_outlines_have_enough_contrast(theme: Theme) -> None:
    text_pairs = [
        (theme.text, theme.surface),
        (theme.text_muted, theme.window),
        (theme.text_muted, theme.surface_alt),
        (theme.accent_text, theme.accent),
        (theme.danger, theme.surface_alt),
        (theme.warning_text, theme.warning_surface),
    ]
    assert all(contrast(fg, bg) >= 4.5 for fg, bg in text_pairs)
    assert contrast(theme.indicator, theme.surface) >= 3.0


def test_actions_stay_outside_the_scrolling_form(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(settings_path=tmp_path / "s.json")
    qtbot.addWidget(window)
    window.advanced_section.set_expanded(True, animate=False)
    window.log_section.set_expanded(True, animate=False)
    window.resize(1000, 480)
    window.show()
    assert window.form_scroll.isAncestorOf(window.stock_edit)
    for widget in (window.compute_button, window.progress_bar, window.status_label):
        assert not window.form_scroll.isAncestorOf(widget)
        assert widget.visibleRegion().boundingRect() == widget.rect()


def test_many_unplaced_pieces_do_not_stretch_the_window(
    qtbot: QtBot, tmp_path: Path, make_xlsx: MakeXlsx, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(MainWindow, "_confirm_oversize", lambda *_: True)
    window = MainWindow(settings_path=tmp_path / "s.json")
    qtbot.addWidget(window)
    window.show()
    rows = [["DB12", 1, 3.0, 2]] + [["DB12", i, 13.0, 1] for i in range(2, 102)]
    window.choose_input(make_xlsx(rows))
    window.compute_button.click()
    assert window.empty_label.text() == GUI_TEXT["results_computing"]
    qtbot.waitUntil(lambda: not window.is_running(), timeout=30_000)
    assert window.empty_label.text() == GUI_TEXT["results_empty"]
    assert "No 101 " in window.unplaced_label.text()  # every piece is still listed
    assert window.minimumSizeHint().height() <= 760
    assert isinstance(window.unplaced_scroll, QScrollArea)


def test_no_warnings_takes_one_line(qtbot: QtBot, tmp_path: Path, make_xlsx: MakeXlsx) -> None:
    window = MainWindow(settings_path=tmp_path / "s.json")
    qtbot.addWidget(window)
    window.show()
    window.choose_input(make_xlsx([["DB12", 1, 3.0, 2]]))
    window.compute_button.click()
    qtbot.waitUntil(lambda: not window.is_running(), timeout=30_000)
    assert window.warnings_title.text() == GUI_TEXT["warnings_none"]
    assert not window.warnings_list.isVisible()


def test_fields_are_labelled_for_screen_readers(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(settings_path=tmp_path / "s.json")
    qtbot.addWidget(window)
    buddies = {label.buddy() for label in window.findChildren(QLabel)}
    for field in (
        window.stock_edit,
        window.time_limit_spin,
        window.mode_combo,
        window.workers_spin,
    ):
        assert field in buddies
    for field in (window.input_edit, window.kerf_spin, window.paper_combo, window.preview_tabs):
        assert field.accessibleName()


def test_tab_is_not_trapped_in_the_read_only_tables(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(settings_path=tmp_path / "s.json")
    qtbot.addWidget(window)
    assert not window.size_status_table.tabKeyNavigation()
    assert not window.size_table.tabKeyNavigation()


def test_form_scrolls_to_the_focused_field(qtbot: QtBot, tmp_path: Path) -> None:
    window = MainWindow(settings_path=tmp_path / "s.json")
    qtbot.addWidget(window)
    window.advanced_section.set_expanded(True, animate=False)
    window.resize(1000, 480)
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    window.clear_button.setFocus()  # outside the scrolling form
    bar = window.form_scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    bar.setValue(bar.maximum())
    assert window.input_edit.visibleRegion().isEmpty()
    window.input_edit.setFocus(Qt.FocusReason.TabFocusReason)
    assert window.input_edit.visibleRegion().boundingRect().height() == window.input_edit.height()
    window.deleteLater()  # focus moving during teardown must not raise
    with qtbot.capture_exceptions() as errors:
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    assert not errors


@pytest.mark.parametrize("other", [QWidget, QLineEdit])  # without and with a focused widget
def test_reactivating_the_window_keeps_the_scroll_position(
    qtbot: QtBot, tmp_path: Path, other: type[QWidget]
) -> None:
    window = MainWindow(settings_path=tmp_path / "s.json")
    qtbot.addWidget(window)
    window.advanced_section.set_expanded(True, animate=False)
    window.resize(1000, 480)
    window.show()
    window.activateWindow()
    qtbot.waitUntil(window.isActiveWindow)
    window.input_edit.setFocus()
    bar = window.form_scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    bar.setValue(bar.maximum())
    away = other()
    qtbot.addWidget(away)
    away.show()
    away.activateWindow()
    away.setFocus()
    qtbot.waitUntil(away.isActiveWindow)
    window.activateWindow()
    qtbot.waitUntil(window.input_edit.hasFocus)
    assert bar.value() == bar.maximum()
