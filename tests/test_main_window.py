from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

import openpyxl
import pytest
from PySide6.QtCore import QThread, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from benchmarks.generate import PRESETS, make_pieces, write_xlsx
from rebar_optimizer.domain.errors import Issue, IssueCode, OutputWriteError
from rebar_optimizer.domain.settings import StockMode
from rebar_optimizer.i18n.th import GUI_TEXT, SHEET_NAMES
from rebar_optimizer.io.template import write_template
from rebar_optimizer.ui import main_window
from rebar_optimizer.ui import worker as worker_module
from rebar_optimizer.ui.main_window import MainWindow, check_stock_text, format_stock_text
from rebar_optimizer.ui.worker import PlanWorker, ReadWorker, SaveWorker, start_worker
from tests.conftest import MakeXlsx

pytestmark = pytest.mark.gui


@pytest.fixture
def window(qtbot: QtBot) -> MainWindow:
    win = MainWindow()
    qtbot.addWidget(win)
    win.show()
    return win


def compute(qtbot: QtBot, win: MainWindow, timeout_ms: int = 30_000) -> None:
    assert win.compute_button.isEnabled()
    win.compute_button.click()
    qtbot.waitUntil(lambda: not win.is_running(), timeout=timeout_ms)


# --- stock field ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "lengths", "error_fragment"),
    [
        ("10, 12", (10000, 12000), None),
        ("12,10,12", (12000, 10000), None),
        ("10.5", (10500,), None),
        ("", None, "อย่างน้อย 1 ค่า"),
        ("10, abc", None, '"abc" ไม่ใช่ตัวเลข'),
        ("0", None, "ต้องมากกว่า 0"),
    ],
)
def test_check_stock_text(
    text: str, lengths: tuple[int, ...] | None, error_fragment: str | None
) -> None:
    parsed, errors = check_stock_text(text)
    assert parsed == lengths
    if error_fragment is None:
        assert errors == []
    else:
        assert any(error_fragment in e for e in errors)


def test_format_stock_text() -> None:
    assert format_stock_text((12000, 10000, 10500)) == "12, 10, 10.5"


def test_live_validation_marks_field_and_blocks_compute(window: MainWindow, tmp_path: Path) -> None:
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    window.stock_edit.setText("10, x")
    assert window.stock_edit.property("invalid") is True
    assert window.stock_error.isVisible()
    assert '"x"' in window.stock_error.text()
    assert not window.compute_button.isEnabled()
    window.stock_edit.setText("10, 12")
    assert window.stock_edit.property("invalid") is False
    assert not window.stock_error.isVisible()
    assert window.compute_button.isEnabled()


def test_duplicates_removed_when_editing_finishes(window: MainWindow) -> None:
    window.stock_edit.setText("12,10,12")
    window.stock_edit.editingFinished.emit()
    assert window.stock_edit.text() == "12, 10"


def test_compute_needs_a_file(window: MainWindow) -> None:
    window.stock_edit.setText("10, 12")
    assert not window.compute_button.isEnabled()


def test_kerf_spin_follows_checkbox(window: MainWindow) -> None:
    window.kerf_check.setChecked(False)
    assert not window.kerf_spin.isEnabled()
    window.kerf_check.setChecked(True)
    assert window.kerf_spin.isEnabled()
    assert window.kerf_spin.value() == 3


def test_current_settings_mapping(window: MainWindow) -> None:
    window.stock_edit.setText("12, 10")
    window.single_radio.setChecked(True)
    window.kerf_spin.setValue(5)
    window.kerf_check.setChecked(False)
    window.time_limit_spin.setValue(12)
    settings = window.current_settings()
    assert settings.stock_lengths_mm == (12000, 10000)
    assert settings.stock_mode is StockMode.SINGLE
    assert settings.kerf_mm == 0  # unticked -> 0 through the same code path (D3)
    assert settings.time_limit_s == 12
    window.kerf_check.setChecked(True)
    assert window.current_settings().kerf_mm == 5


# --- computing ------------------------------------------------------------------------


def test_successful_run_shows_results_and_saves(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    window.stock_edit.setText("10, 12")
    compute(qtbot, window)
    assert window.status_label.text() == GUI_TEXT["status_done"]
    log = window.log_view.toPlainText()
    for stage in ("จัดแผนเบื้องต้น", "ปรับแผนให้ใช้เศษ", "สรุปผล"):
        assert stage in log
    assert window.size_table.rowCount() == 3
    counts = [window.bar_counts_list.item(i).text() for i in range(window.bar_counts_list.count())]
    assert counts and all(t.startswith("Size ") and t.endswith("เมตร") for t in counts)
    window.copy_bar_counts()
    assert QGuiApplication.clipboard().text() == "\n".join(counts)
    assert window.metric_values["total_stock"].text().endswith("ม.")
    assert window.metric_values["total_weight"].text().endswith("kg")
    assert not window.unplaced_banner.isVisible()
    assert window.save_button.isEnabled()
    assert window.progress_bar.value() == window.progress_bar.maximum()

    out = tmp_path / "plan.xlsx"
    assert window.save_result(out, wait=True)
    assert out.is_file()
    assert openpyxl.load_workbook(out).sheetnames == list(SHEET_NAMES.values())
    assert window.open_file_button.isVisible()
    assert window.status_label.text() == GUI_TEXT["status_saved"]


def answer_oversize(
    window: MainWindow, monkeypatch: pytest.MonkeyPatch, go_on: bool
) -> list[tuple[list[str], int]]:
    """Replace the blocking warning dialog; record what it would have shown."""
    asked: list[tuple[list[str], int]] = []

    def confirm(oversized: list[object], longest: int) -> bool:
        asked.append(([p.no for p in oversized], longest))
        return go_on

    monkeypatch.setattr(window, "_confirm_oversize", confirm)
    return asked


def test_unplaced_banner(
    qtbot: QtBot, window: MainWindow, make_xlsx: MakeXlsx, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = answer_oversize(window, monkeypatch, go_on=True)
    window.choose_input(make_xlsx([["DB12", 1, 13.0, 2], ["DB12", 2, 3.0, 1]]))
    window.stock_edit.setText("12")
    compute(qtbot, window)
    assert asked == [(["1"], 12000)]
    assert window.unplaced_banner.isVisible()
    assert "No 1" in window.unplaced_label.text()
    assert "2 ชิ้น" in window.unplaced_label.text()


def test_reader_error_keeps_every_field(
    qtbot: QtBot, window: MainWindow, make_xlsx: MakeXlsx
) -> None:
    path = make_xlsx([["DB12", 1, "x", 1], ["DB12", 2, 1.0, 0]])
    window.choose_input(path)
    window.stock_edit.setText("9, 12")
    window.single_radio.setChecked(True)
    window.kerf_check.setChecked(True)
    window.kerf_spin.setValue(7)
    compute(qtbot, window)

    dialog = window.issues_dialog
    assert dialog is not None and dialog.isVisible()
    text = dialog.text.toPlainText()
    assert "แถว 2:" in text and "แถว 3:" in text
    assert window.input_edit.text() == str(path)
    assert window.stock_edit.text() == "9, 12"
    assert window.single_radio.isChecked()
    assert window.kerf_check.isChecked() and window.kerf_spin.value() == 7
    assert window.compute_button.isEnabled()


def test_unexpected_error_shows_log_message(
    qtbot: QtBot, window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_: object, **__: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("rebar_optimizer.services.planner.plan", boom)
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, window)
    assert window.issues_dialog is not None
    assert "RuntimeError: boom" in window.issues_dialog.text.toPlainText()
    assert window.status_label.text() == GUI_TEXT["status_failed"]


def test_cancel(
    qtbot: QtBot, window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Column generation alone solves this size at once; skip it to reach CP-SAT.
    monkeypatch.setattr("rebar_optimizer.services.planner.solve_colgen", lambda *_, **__: None)
    path = tmp_path / "hard.xlsx"
    write_xlsx([p for p in make_pieces(PRESETS["medium"], seed=2) if p.size == "RB9"], path)
    window.choose_input(path)
    window.time_limit_spin.setValue(60)
    window.compute_button.click()
    assert window.is_running()
    assert window.cancel_button.isVisible()
    assert not window.stock_edit.isEnabled()  # form locked while computing
    qtbot.wait(1500)
    # A long step shows which stage runs and how long it has taken so far.
    assert "—" in window.status_label.text()
    window._status_since -= 10  # pretend the current stage started 10 s ago
    window._tick_status()
    assert window.status_label.text().endswith("วินาที")
    window.cancel_button.click()
    qtbot.waitUntil(lambda: not window.is_running(), timeout=5_000)
    assert window.status_label.text() == GUI_TEXT["status_cancelled"]
    window._tick_status()  # a late tick must not overwrite the final status
    qtbot.wait(1200)
    assert window.status_label.text() == GUI_TEXT["status_cancelled"]
    assert not window.save_button.isEnabled()
    assert window.stock_edit.isEnabled()


# --- saving and remembering ------------------------------------------------------------


def test_locked_output_can_be_saved_again_without_recomputing(
    qtbot: QtBot, window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, window)
    plan_before = window._outcome

    real_replace = os.replace

    def locked(*_: object) -> None:
        raise PermissionError("open in Excel")

    monkeypatch.setattr(os, "replace", locked)
    out = tmp_path / "plan.xlsx"
    assert not window.save_result(out, wait=True)
    assert window.issues_dialog is not None
    assert "กรุณาปิดไฟล์ plan.xlsx" in window.issues_dialog.text.toPlainText()

    monkeypatch.setattr(os, "replace", real_replace)
    assert window.save_result(out, wait=True)
    assert window._outcome is plan_before
    assert out.is_file()


def test_last_values_are_remembered(qtbot: QtBot, tmp_path: Path) -> None:
    first = MainWindow()
    qtbot.addWidget(first)
    first.stock_edit.setText("6, 9, 12")
    first.single_radio.setChecked(True)
    first.kerf_check.setChecked(True)
    first.kerf_spin.setValue(4)
    first.time_limit_spin.setValue(20)
    first.animations_check.setChecked(False)
    first.close()

    second = MainWindow()
    qtbot.addWidget(second)
    assert second.stock_edit.text() == "6, 9, 12"
    assert second.single_radio.isChecked()
    assert second.kerf_check.isChecked() and second.kerf_spin.value() == 4
    assert second.time_limit_spin.value() == 20
    assert not second.animations_check.isChecked()


def test_clear_only_on_request(window: MainWindow, tmp_path: Path) -> None:
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    window.stock_edit.setText("6, 9")
    window.clear_button.click()
    assert window.input_edit.text() == ""
    assert window.stock_edit.text() == "10, 12"
    assert window.mixed_radio.isChecked()
    assert not window.kerf_check.isChecked()


def test_template_button_fills_the_input(window: MainWindow, tmp_path: Path) -> None:
    target = tmp_path / "template.xlsx"
    window.create_template(target)
    assert target.is_file()
    assert window.input_edit.text() == str(target)


# --- stale results (never save a result for another input) ------------------------------


def test_result_is_cleared_on_new_file_failed_run_and_clear(
    qtbot: QtBot, window: MainWindow, tmp_path: Path, make_xlsx: MakeXlsx
) -> None:
    template = write_template(tmp_path / "t.xlsx")
    bad = make_xlsx([["DB12", 1, "x", 1]])

    def computed() -> None:
        window.choose_input(template)
        compute(qtbot, window)
        assert window.save_button.isEnabled()
        assert window.summary_card.isVisible()
        assert "t.xlsx" in window.source_label.text()

    computed()
    window.choose_input(template)  # same file again: result kept
    assert window.save_button.isEnabled()
    window.choose_input(bad)
    assert not window.save_button.isEnabled()
    assert not window.summary_card.isVisible() and window.empty_label.isVisible()

    computed()
    window.choose_input(bad)
    compute(qtbot, window)  # fails in the reader
    assert not window.save_button.isEnabled()
    assert window.save_result(tmp_path / "never.xlsx") is False
    assert not (tmp_path / "never.xlsx").exists()

    computed()
    window.clear_form()
    assert not window.save_button.isEnabled()


def test_size_table_shows_every_size_without_scrolling(
    qtbot: QtBot, window: MainWindow, make_xlsx: MakeXlsx
) -> None:
    sizes = ["DB10", "DB12", "DB16", "DB20", "DB25", "RB9"]
    window.choose_input(make_xlsx([[s, i + 1, 3.0, 2] for i, s in enumerate(sizes)]))
    compute(qtbot, window)
    assert window.size_table.rowCount() == 6
    qtbot.waitUntil(lambda: window.size_table.verticalScrollBar().maximum() == 0, timeout=2000)
    count_bar = window.bar_counts_list.verticalScrollBar()
    assert count_bar.maximum() == 0


def test_saving_runs_in_the_background(
    qtbot: QtBot, window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A large result takes minutes to write; the window must stay usable meanwhile."""
    import threading

    window.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, window)
    release = threading.Event()
    real_write = __import__("rebar_optimizer.ui.worker", fromlist=["write_plan"]).write_plan

    def slow_write(*args: object, **kwargs: object) -> Path:
        release.wait(10)
        return real_write(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("rebar_optimizer.ui.worker.write_plan", slow_write)
    out = tmp_path / "slow.xlsx"
    assert window.save_result(out)  # returns at once
    assert window.is_saving()
    assert not window.save_button.isEnabled()
    assert not window.compute_button.isEnabled()
    assert window.status_label.text().startswith(GUI_TEXT["status_saving"])
    qtbot.wait(50)  # the GUI thread keeps processing events
    release.set()
    qtbot.waitUntil(lambda: not window.is_saving(), timeout=10_000)
    assert out.is_file()
    assert window.save_button.isEnabled() and window.compute_button.isEnabled()
    assert window.status_label.text() == GUI_TEXT["status_saved"]


def test_oversize_warning_stop_keeps_form_and_computes_nothing(
    qtbot: QtBot, window: MainWindow, make_xlsx: MakeXlsx, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = answer_oversize(window, monkeypatch, go_on=False)
    window.choose_input(
        make_xlsx([["DB12", 1, 13.0, 2], ["DB16", 2, 12.5, 1], ["DB12", 3, 3.0, 1]])
    )
    window.stock_edit.setText("10, 12")
    compute(qtbot, window)
    assert asked == [(["1", "2"], 12000)]
    assert window.status_label.text() == GUI_TEXT["status_stopped_oversize"]
    assert window._outcome is None
    assert not window.save_button.isEnabled()
    assert window.compute_button.isEnabled()
    assert window.stock_edit.text() == "10, 12"  # nothing cleared
    # Longer stock -> no question at all.
    asked.clear()
    window.stock_edit.setText("10, 14")
    compute(qtbot, window)
    assert asked == []
    assert window._outcome is not None and not window._outcome.plan.unplaced


def test_oversize_continue_reads_the_file_only_once(
    qtbot: QtBot, window: MainWindow, make_xlsx: MakeXlsx, monkeypatch: pytest.MonkeyPatch
) -> None:
    import rebar_optimizer.ui.worker as worker_module

    answer_oversize(window, monkeypatch, go_on=True)
    reads: list[object] = []
    real_read = worker_module.read_pieces

    def counting_read(path: object) -> object:
        reads.append(path)
        return real_read(path)  # type: ignore[arg-type]

    monkeypatch.setattr(worker_module, "read_pieces", counting_read)
    window.choose_input(make_xlsx([["DB12", 1, 13.0, 2], ["DB12", 2, 3.0, 1]]))
    window.stock_edit.setText("12")
    compute(qtbot, window)
    assert len(reads) == 1
    assert window._outcome is not None
    assert [u.no for u in window._outcome.plan.unplaced] == ["1"]
    assert "คำนวณต่อ" in window.log_view.toPlainText()


def test_oversize_dialog_defaults_to_stop(
    qtbot: QtBot, window: MainWindow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real dialog: Esc / Enter must not start a plan with unplaced pieces."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QMessageBox

    from rebar_optimizer.domain.models import Piece

    seen: list[str] = []

    def press_enter() -> None:
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        seen.append(box.text())
        seen.append(box.informativeText())
        box.defaultButton().click()

    QTimer.singleShot(200, press_enter)
    pieces = [Piece("DB12", str(i), 13000 + i, 1, (i + 2,)) for i in range(12)]
    assert window._confirm_oversize(pieces, 12000) is False
    assert "12 รายการ (12 ชิ้น)" in seen[0] and "12.000 ม." in seen[0]
    assert "อย่างน้อย 13.011 ม." in seen[1]
    assert "… และอีก 2 รายการ" in seen[1]


def test_theme_toggle_recolours_everything_and_is_remembered(qtbot: QtBot, tmp_path: Path) -> None:
    first = MainWindow()
    qtbot.addWidget(first)
    first.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, first)
    preview = first.previews[0]
    start = first.theme
    before = preview.colors()

    first.theme_button.click()
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    assert first.theme.dark is not start.dark
    assert first.theme.window in app.styleSheet()
    assert preview.colors() != before  # recoloured in place, same widget
    assert (
        first.theme_button.text()
        == GUI_TEXT["theme_to_light" if first.theme.dark else "theme_to_dark"]
    )
    chosen = first.theme
    first.close()

    second = MainWindow()
    qtbot.addWidget(second)
    assert second.theme is chosen


def test_pdf_cutting_sheet_is_saved_in_the_background(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    assert not window.pdf_button.isEnabled()
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, window)
    assert window.pdf_button.isEnabled()
    window.paper_combo.setCurrentText("A3")
    out = tmp_path / "sheet.pdf"
    assert window.save_pdf(out, wait=True)
    assert out.read_bytes().startswith(b"%PDF")
    assert window.status_label.text() == GUI_TEXT["status_saved"]
    assert window.collect_user_settings().pdf_paper == "A3"


def size_status(window: MainWindow) -> list[list[str]]:
    table = window.size_status_table
    return [
        [table.item(row, column).text() for column in range(table.columnCount())]
        for row in range(table.rowCount())
    ]


def test_eco_is_the_default_and_plans_one_size_at_a_time(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    assert window.mode_combo.currentData() == "eco"
    assert window.current_settings().size_workers == 1
    assert not window.size_status_table.isVisible()
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, window)
    rows = size_status(window)
    assert [row[0] for row in rows] == ["DB12", "DB16", "RB9"]
    assert all(row[1] == GUI_TEXT["size_done"] and row[2] == "1" for row in rows)
    assert all(row[3].endswith("วิ") for row in rows)
    assert window.size_status_table.isVisible()


def test_parallel_mode_shows_each_size_and_gives_the_same_totals(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, window)
    sequential = window.metric_values["total_stock"].text()

    window.mode_combo.setCurrentIndex(window.mode_combo.findData("balanced"))
    window.workers_spin.setValue(2)
    assert "2 Size" in window.resources_hint.text()
    assert window.current_settings().size_workers == 2
    compute(qtbot, window)
    assert window.status_label.text() == GUI_TEXT["status_done"]
    assert window.metric_values["total_stock"].text() == sequential
    rows = size_status(window)
    assert all(row[1] == GUI_TEXT["size_done"] for row in rows)
    assert {row[2] for row in rows} == {"1", "2"}
    assert window.progress_bar.value() == window.progress_bar.maximum()

    saved = window.collect_user_settings()
    assert (saved.performance_mode, saved.size_workers) == ("balanced", 2)


def test_cancel_in_parallel_mode_marks_the_sizes(
    qtbot: QtBot, window: MainWindow, tmp_path: Path
) -> None:
    path = tmp_path / "large.xlsx"
    write_xlsx(make_pieces(PRESETS["wide"]), path)
    window.choose_input(path)
    window.workers_spin.setValue(2)
    window.compute_button.click()
    qtbot.waitUntil(
        lambda: any(row[2] for row in size_status(window)), timeout=30_000
    )  # a size has started
    window.cancel_button.click()
    qtbot.waitUntil(lambda: not window.is_running(), timeout=30_000)
    assert window.status_label.text() == GUI_TEXT["status_cancelled"]
    states = {row[1] for row in size_status(window)}
    assert GUI_TEXT["size_cancelled"] in states
    assert GUI_TEXT["size_queued"] not in states


@pytest.mark.parametrize("stop", ["cancel_computation", "close"])
def test_stop_right_after_reading_does_not_start_planning(
    qtbot: QtBot, window: MainWindow, make_xlsx: MakeXlsx, stop: str
) -> None:
    window.choose_input(make_xlsx([["DB12", "1", 2.5, 10]]))
    window.start_computation()
    assert window.wait_for_worker()  # reading is done, its signals are still queued
    getattr(window, stop)()
    QApplication.processEvents()
    started_planning = window.is_running()
    qtbot.waitUntil(lambda: not window.is_running())
    assert not started_planning
    assert window.status_label.text() == GUI_TEXT["status_cancelled"]


def test_form_unlocks_when_the_thread_ends_before_start_worker_returns(
    qtbot: QtBot, window: MainWindow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def slow_start(
        worker: PlanWorker | ReadWorker | SaveWorker, on_thread_finished: Callable[[], None]
    ) -> QThread:
        thread = start_worker(worker, on_thread_finished)
        assert thread.wait(5_000)
        return thread

    monkeypatch.setattr(main_window, "start_worker", slow_start)
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, window)
    assert window.save_result(tmp_path / "plan.xlsx")
    qtbot.waitUntil(lambda: not window.is_saving())
    assert window.compute_button.isEnabled()


@pytest.mark.parametrize("error", ["invalid", "crash"])
def test_no_error_dialog_after_the_window_is_closed(
    qtbot: QtBot,
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: str,
) -> None:
    path = tmp_path / "bad.xlsx"
    path.write_text("not an Excel file")
    if error == "crash":

        def boom(_path: Path) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr("rebar_optimizer.ui.worker.read_pieces", boom)
    window.choose_input(path)
    window.start_computation()
    assert window.wait_for_worker()  # the error is reported but still queued
    window.close()
    qtbot.waitUntil(lambda: not window.is_running())
    assert window.status_label.text() == GUI_TEXT["status_failed"]
    assert window.issues_dialog is None


def close_and_run(window: MainWindow, release: threading.Event) -> tuple[bool, bool, int]:
    """Close the busy window inside a real ``app.exec()``, then let the worker finish.

    Returns (hidden at once, still busy then, exit code: 0 = the program ended by itself).
    """
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    state: list[bool] = []

    def close() -> None:
        started = time.monotonic()
        window.close()
        state.append(not window.isVisible() and time.monotonic() - started < 2)
        state.append(window.is_busy())
        QTimer.singleShot(200, release.set)

    QTimer.singleShot(0, close)
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(lambda: app.exit(1))
    timeout.start(10_000)
    code = app.exec()
    timeout.stop()
    return state[0], state[1], code


def test_close_while_reading_quits_after_the_thread_ends(
    window: MainWindow, make_xlsx: MakeXlsx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading cannot stop midway: the window must not wait for it, nor destroy its thread."""
    release = threading.Event()
    read = worker_module.read_pieces

    def slow_read(path: Path) -> object:
        release.wait(15)
        return read(path)

    monkeypatch.setattr(worker_module, "read_pieces", slow_read)
    window.choose_input(make_xlsx([["DB12", "1", 2.5, 10]]))
    window.start_computation()
    assert close_and_run(window, release) == (True, True, 0)
    assert not window.is_busy()


@pytest.mark.parametrize("error", [None, "failed", "crashed"])
def test_close_while_saving_finishes_the_file_and_quits(
    qtbot: QtBot,
    window: MainWindow,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: str | None,
) -> None:
    window.choose_input(write_template(tmp_path / "t.xlsx"))
    compute(qtbot, window)
    release = threading.Event()
    write = worker_module.write_plan
    out = tmp_path / "plan.xlsx"

    def slow_write(*args: object) -> object:
        release.wait(15)
        if error == "failed":
            raise OutputWriteError([Issue.error(IssueCode.OUTPUT_LOCKED, name="plan.xlsx")])
        if error == "crashed":
            raise RuntimeError("boom")
        return write(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(worker_module, "write_plan", slow_write)
    shown: list[bool] = []

    def close_error_box() -> None:
        # By now the save thread has ended: the open box alone keeps the program running.
        dialog = window.issues_dialog
        if dialog is not None and dialog.isVisible() and not window.is_busy():
            shown.append(True)
            dialog.reject()

    poll = QTimer()
    poll.timeout.connect(close_error_box)
    poll.start(100)
    assert window.save_result(out)
    assert close_and_run(window, release) == (True, True, 0)
    poll.stop()
    assert shown == ([True] if error else [])
    assert out.exists() == (error is None)
