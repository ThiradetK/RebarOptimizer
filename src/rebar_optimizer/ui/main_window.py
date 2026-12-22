"""Main window: form on the left, results on the right (6.3).

Flow: fill in -> Compute (background thread) -> review results -> Save Excel.
Saving never recomputes, so a locked output file can simply be saved again.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast

from PySide6.QtCore import (
    QByteArray,
    QCoreApplication,
    QEventLoop,
    QMimeData,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Slot,
)
from PySide6.QtGui import (
    QCloseEvent,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from rebar_optimizer.domain.errors import (
    InputValidationError,
    Issue,
    OutputWriteError,
    PlanningFailed,
    SettingsError,
)
from rebar_optimizer.domain.models import CuttingPlan, Piece
from rebar_optimizer.domain.settings import (
    KERF_MAX_MM,
    KERF_MIN_MM,
    OptimizerSettings,
    PerformanceMode,
    Resources,
    StockMode,
    parse_stock_lengths_m,
    plan_resources,
)
from rebar_optimizer.i18n import th
from rebar_optimizer.i18n.th import GUI_TEXT, format_metres, format_metres_short
from rebar_optimizer.io.reader import SUPPORTED_SUFFIXES, ReadResult
from rebar_optimizer.io.template import write_template
from rebar_optimizer.io.writer import WriteSource
from rebar_optimizer.services import planner
from rebar_optimizer.services.cancel import ProgressEvent, ProgressKind, Stage
from rebar_optimizer.services.summary import bar_counts, plan_totals, summarize_size
from rebar_optimizer.ui import animations, user_settings
from rebar_optimizer.ui.pdf_export import write_pdf
from rebar_optimizer.ui.theme import DARK, LIGHT, Theme, apply_theme, resolve_theme
from rebar_optimizer.ui.user_settings import PDF_PAPERS, UserSettings
from rebar_optimizer.ui.widgets.collapsible import CollapsibleSection
from rebar_optimizer.ui.widgets.plan_preview import PlanPreview, PreviewData, prepare_preview
from rebar_optimizer.ui.widgets.toast import Toast
from rebar_optimizer.ui.worker import (
    PlanOutcome,
    PlanWorker,
    ReadWorker,
    SaveWorker,
    start_worker,
)

logger = logging.getLogger(__name__)

PROGRESS_MAX = 1000
STATUS_ELAPSED_AFTER_S = 2
OVERSIZE_LIST_LIMIT = 10
"""Oversize pieces listed by name in the warning; the rest are counted."""
"""Append the seconds spent on a step once it has taken this long."""
TIME_LIMIT_RANGE_S = (1.0, 3600.0)


def check_stock_text(text: str) -> tuple[tuple[int, ...] | None, list[str]]:
    """Parse and validate the stock field: ``(lengths_mm or None, Thai errors)``."""
    try:
        lengths = parse_stock_lengths_m(text)
        OptimizerSettings(stock_lengths_mm=lengths).validate()
    except SettingsError as exc:
        return None, [th.format_issue(issue) for issue in exc.issues]
    return lengths, []


MAX_VISIBLE_SIZE_ROWS = 8
MAX_VISIBLE_COUNT_ROWS = 8
MAX_VISIBLE_WARNING_ROWS = 4
MAX_VISIBLE_UNPLACED_LINES = 4
PREVIEW_MIN_HEIGHT = 150
TABLE_ROW_HEIGHT = 26
TABLE_SIDE_PADDING = 16
"""Left and right padding plus frame of a table (see the stylesheet)."""


SIZE_STATUS_ROWS = 6
"""Rows of the per-size status table shown without scrolling."""


@dataclass
class _SizeStatus:
    """One row of the per-size status table."""

    state: str = "queued"
    """``queued`` / ``running`` / ``done`` / ``failed`` / ``cancelled``."""
    started: float = 0.0
    seconds: float = 0.0


def fit_table_height(table: QTableWidget, max_rows: int) -> None:
    """Show every row up to ``max_rows``; scroll beyond that."""
    rows = max(1, min(table.rowCount(), max_rows))
    row_height = table.verticalHeader().defaultSectionSize()
    if table.rowCount():
        row_height = table.rowHeight(0)
    height = table.horizontalHeader().height() + rows * row_height + 2 * table.frameWidth()
    table.setFixedHeight(height + 2)


def polish_table(table: QTableWidget, right_from: int) -> None:
    """Quiet table: no grid, compact rows, headers aligned like the cells below them."""
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setTabKeyNavigation(False)  # read-only: Tab must leave, not walk the cells
    table.verticalHeader().setDefaultSectionSize(TABLE_ROW_HEIGHT)
    for column in range(table.columnCount()):
        side = Qt.AlignmentFlag.AlignRight if column >= right_from else Qt.AlignmentFlag.AlignLeft
        item = table.horizontalHeaderItem(column)
        assert item is not None  # the headers are set before this is called
        item.setTextAlignment(side | Qt.AlignmentFlag.AlignVCenter)


def fit_table_width(table: QTableWidget, max_rows: int) -> None:
    """Never narrower than its columns, so headers and numbers are not cut off."""
    header = table.horizontalHeader()
    columns = range(table.columnCount())
    width = sum(max(header.sectionSizeHint(c), table.sizeHintForColumn(c)) for c in columns)
    if table.rowCount() > max_rows:
        width += table.verticalScrollBar().sizeHint().width()
    table.setMinimumWidth(width + TABLE_SIDE_PADDING)


def field_label(text_key: str, field: QWidget) -> QLabel:
    """A label tied to its field, so screen readers announce it."""
    label = QLabel(GUI_TEXT[text_key])
    label.setBuddy(field)
    return label


def fit_list_height(widget: QListWidget, max_rows: int) -> None:
    """Size a list to its items (word-wrapped ones included) up to ``max_rows`` lines."""
    widget.doItemsLayout()
    heights = [widget.sizeHintForRow(i) for i in range(widget.count())]
    line = max(heights[:1] or [widget.fontMetrics().height() + 4])
    content = sum(heights) if heights else line
    widget.setFixedHeight(min(content, line * max_rows) + 2 * widget.frameWidth() + 4)


def result_source_text(outcome: PlanOutcome, computed_at: datetime) -> str:
    """Which input and settings the shown result belongs to."""
    settings = outcome.plan.settings
    return GUI_TEXT["result_source"].format(
        name=outcome.source.path.name,
        stocks=", ".join(map(format_metres_short, sorted(settings.stock_lengths_mm))),
        mode=th.STOCK_MODE_LABELS[settings.stock_mode],
        kerf=settings.kerf_mm,
        time=computed_at.strftime("%H:%M"),
    )


def format_stock_text(lengths_mm: Sequence[int]) -> str:
    """``(10000, 12500)`` -> ``"10, 12.5"`` (duplicates already removed by the parser).

    The result goes back into the stock field, where a comma separates lengths:
    never add thousands separators here.
    """
    return ", ".join(f"{length / 1000:g}" for length in lengths_mm)


class IssuesDialog(QDialog):
    """Scrollable, copyable list of problems. Opened non-blocking (``open()``)."""

    def __init__(self, parent: QWidget, title: str, header: str, lines: Sequence[str]) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(640, 360)
        layout = QVBoxLayout(self)
        header_label = QLabel(header)
        header_label.setWordWrap(True)
        layout.addWidget(header_label)
        self.text = QPlainTextEdit("\n".join(lines))
        self.text.setReadOnly(True)
        layout.addWidget(self.text)
        buttons = QDialogButtonBox()
        copy = buttons.addButton(GUI_TEXT["copy"], QDialogButtonBox.ButtonRole.ActionRole)
        copy.clicked.connect(self._copy)
        close = buttons.addButton(GUI_TEXT["close"], QDialogButtonBox.ButtonRole.RejectRole)
        close.clicked.connect(self.reject)
        layout.addWidget(buttons)

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.text.toPlainText())


class MainWindow(QMainWindow):
    def __init__(
        self,
        settings_path: Path | None = None,
        log_path: Path | None = None,
        theme: Theme | None = None,
    ) -> None:
        """``theme``: force a theme (tests); otherwise the saved choice is used."""
        super().__init__()
        self.previews: list[PlanPreview] = []
        self._settings_path = settings_path
        self._log_path = log_path
        self._user = user_settings.load(settings_path)
        self._theme = theme or resolve_theme(self._user.theme)
        self._apply_app_theme()
        self._outcome: PlanOutcome | None = None
        self._worker: PlanWorker | ReadWorker | None = None
        self._thread: QThread | None = None
        self._last_saved: Path | None = None
        self.issues_dialog: IssuesDialog | None = None
        self._pending_source: ReadResult | None = None
        self._pending_settings: OptimizerSettings | None = None
        self._save_worker: SaveWorker | None = None
        self._save_thread: QThread | None = None
        self._save_succeeded = False
        self._status_base = ""
        self._status_since = 0.0
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self._tick_status)

        self.setWindowTitle(GUI_TEXT["window_title"])
        self.resize(1200, 760)
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self._build_form())
        self.splitter.addWidget(self._build_results())
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([400, 800])
        self.setCentralWidget(self.splitter)

        self.toast = Toast(self)
        self.setAcceptDrops(True)
        self._install_shortcuts()
        cast(QApplication, QApplication.instance()).focusChanged.connect(self._reveal_focus)

        self._apply_user_settings()
        self._on_stock_changed(self.stock_edit.text())
        self._show_results(None)

    def _install_shortcuts(self) -> None:
        bindings = [
            ("Ctrl+O", self._shortcut_open),
            ("Ctrl+Return", self.start_computation),
            ("Ctrl+Enter", self.start_computation),
            ("Ctrl+S", self._shortcut_save),
            ("Esc", self.cancel_computation),
        ]
        self.shortcuts: dict[str, QShortcut] = {}
        for sequence, slot in bindings:
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(slot)
            self.shortcuts[sequence] = shortcut

    @Slot(QWidget, QWidget)
    def _reveal_focus(self, old: QWidget | None, now: QWidget | None) -> None:
        """Scroll the form to the focused field: Qt does not when Tab wraps into it."""
        # Not on a mouse press: scrolling would move the widget from under the pointer.
        if now is None or QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            return
        # Nor when focus comes back from elsewhere (alt-tab, a closed dialog): it did not move here.
        if old is None or not self.isAncestorOf(old):
            return
        panel = self.form_scroll.widget()
        if panel is not None and panel.isAncestorOf(now):
            self.form_scroll.ensureWidgetVisible(now)

    def _shortcut_open(self) -> None:
        if not self.is_busy():
            self.choose_input()

    def _shortcut_save(self) -> None:
        if self.save_button.isEnabled():
            self.save_result()

    # --- drag and drop -------------------------------------------------------------------

    @staticmethod
    def dropped_excel_path(mime: QMimeData) -> Path | None:
        """The single local .xlsx/.xlsm file being dragged, if that is what it is."""
        urls = [u for u in mime.urls() if u.isLocalFile()]
        if len(urls) != 1:
            return None
        path = Path(urls[0].toLocalFile())
        return path if path.suffix.lower() in SUPPORTED_SUFFIXES else None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802 - Qt override
        if not self.is_busy() and self.dropped_excel_path(event.mimeData()) is not None:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802 - Qt override
        path = self.dropped_excel_path(event.mimeData())
        if path is None or self.is_busy():
            self.toast.show_message(GUI_TEXT["drop_not_xlsx"])
            event.ignore()
            return
        self.choose_input(path)
        self.toast.show_message(GUI_TEXT["file_dropped"].format(name=path.name))
        event.acceptProposedAction()

    # --- layout --------------------------------------------------------------------

    def _build_form(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 8, 6, 8)
        layout.setSpacing(8)

        input_group = QGroupBox(GUI_TEXT["input_group"])
        input_layout = QVBoxLayout(input_group)
        self.input_edit = QLineEdit()
        self.input_edit.setPlaceholderText(GUI_TEXT["input_placeholder"])
        self.input_edit.setAccessibleName(GUI_TEXT["input_group"])
        self.input_edit.textChanged.connect(self._update_actions)
        input_layout.addWidget(self.input_edit)
        row = QHBoxLayout()
        self.browse_button = QPushButton(GUI_TEXT["browse"])
        self.browse_button.clicked.connect(lambda: self.choose_input())
        self.template_button = QPushButton(GUI_TEXT["make_template"])
        self.template_button.clicked.connect(lambda: self.create_template())
        row.addWidget(self.browse_button)
        row.addWidget(self.template_button)
        row.addStretch()
        input_layout.addLayout(row)
        layout.addWidget(input_group)

        stock_group = QGroupBox(GUI_TEXT["stock_group"])
        stock_layout = QVBoxLayout(stock_group)
        self.stock_edit = QLineEdit()
        stock_layout.addWidget(field_label("stock_label", self.stock_edit))
        self.stock_edit.setPlaceholderText(GUI_TEXT["stock_placeholder"])
        self.stock_edit.textChanged.connect(self._on_stock_changed)
        self.stock_edit.editingFinished.connect(self._normalize_stock_text)
        stock_layout.addWidget(self.stock_edit)
        self.stock_error = QLabel()
        self.stock_error.setObjectName("fieldError")
        self.stock_error.setWordWrap(True)
        stock_layout.addWidget(self.stock_error)
        self.mixed_radio = QRadioButton(GUI_TEXT["mode_mixed"])
        self.single_radio = QRadioButton(GUI_TEXT["mode_single"])
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.mixed_radio)
        self.mode_group.addButton(self.single_radio)
        stock_layout.addWidget(self.mixed_radio)
        stock_layout.addWidget(self.single_radio)
        kerf_row = QHBoxLayout()
        self.kerf_check = QCheckBox(GUI_TEXT["kerf_check"])
        self.kerf_spin = QSpinBox()
        self.kerf_spin.setRange(KERF_MIN_MM, KERF_MAX_MM)
        self.kerf_spin.setAccessibleName(GUI_TEXT["kerf_check"])
        self.kerf_spin.setSuffix(GUI_TEXT["kerf_suffix"])
        self.kerf_check.toggled.connect(self.kerf_spin.setEnabled)
        kerf_row.addWidget(self.kerf_check)
        kerf_row.addWidget(self.kerf_spin)
        kerf_row.addStretch()
        stock_layout.addLayout(kerf_row)
        layout.addWidget(stock_group)

        self.advanced_box = QGroupBox()
        self.advanced_box.setObjectName("untitled")
        advanced_layout = QGridLayout(self.advanced_box)
        self.time_limit_spin = QDoubleSpinBox()
        advanced_layout.addWidget(field_label("time_limit_label", self.time_limit_spin), 0, 0)
        self.time_limit_spin.setRange(*TIME_LIMIT_RANGE_S)
        self.time_limit_spin.setDecimals(0)
        self.time_limit_spin.setSuffix(GUI_TEXT["time_limit_suffix"])
        advanced_layout.addWidget(self.time_limit_spin, 0, 1)
        self.mode_combo = QComboBox()
        advanced_layout.addWidget(field_label("mode_label", self.mode_combo), 1, 0)
        for mode in PerformanceMode:
            self.mode_combo.addItem(th.MODE_LABELS[mode], mode.value)
        # The labels are long: let the box shrink instead of widening the whole panel.
        self.mode_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.mode_combo.setMinimumContentsLength(10)
        self.mode_combo.currentIndexChanged.connect(self._update_resources_hint)
        advanced_layout.addWidget(self.mode_combo, 1, 1)
        self.workers_spin = QSpinBox()
        advanced_layout.addWidget(field_label("workers_label", self.workers_spin), 2, 0)
        self.workers_spin.setRange(0, os.cpu_count() or 1)
        self.workers_spin.setSpecialValueText(GUI_TEXT["workers_auto"])  # shown for 0
        self.workers_spin.valueChanged.connect(self._update_resources_hint)
        advanced_layout.addWidget(self.workers_spin, 2, 1)
        self.resources_hint = QLabel()
        self.resources_hint.setObjectName("muted")
        self.resources_hint.setWordWrap(True)
        advanced_layout.addWidget(self.resources_hint, 3, 0, 1, 2)
        self.animations_check = QCheckBox(GUI_TEXT["animations"])
        self.animations_check.toggled.connect(animations.set_user_enabled)
        advanced_layout.addWidget(self.animations_check, 4, 0, 1, 2)
        self.advanced_section = CollapsibleSection(GUI_TEXT["advanced"], self.advanced_box)
        layout.addWidget(self.advanced_section)

        # Fixed below the scrolling form, so the actions and progress never scroll away.
        footer = QVBoxLayout()
        footer.setContentsMargins(12, 0, 6, 12)
        footer.setSpacing(8)
        buttons = QHBoxLayout()
        self.compute_button = QPushButton(GUI_TEXT["compute"])
        self.compute_button.setObjectName("primary")
        self.compute_button.clicked.connect(self.start_computation)
        self.cancel_button = QPushButton(GUI_TEXT["cancel"])
        self.cancel_button.setObjectName("danger")
        self.cancel_button.clicked.connect(self.cancel_computation)
        self.clear_button = QPushButton(GUI_TEXT["clear"])
        self.clear_button.clicked.connect(self.clear_form)
        buttons.addWidget(self.compute_button, 1)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.clear_button)
        footer.addLayout(buttons)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, PROGRESS_MAX)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setAccessibleName(GUI_TEXT["log_toggle"])
        footer.addWidget(self.progress_bar)
        self.status_label = QLabel(GUI_TEXT["status_ready"])
        self.status_label.setObjectName("muted")
        self.status_label.setWordWrap(True)
        footer.addWidget(self.status_label)
        self._size_status: list[_SizeStatus] = []
        self.size_status_table = QTableWidget(0, len(th.GUI_SIZE_STATUS_HEADERS))
        self.size_status_table.setHorizontalHeaderLabels(list(th.GUI_SIZE_STATUS_HEADERS))
        self.size_status_table.verticalHeader().setVisible(False)
        self.size_status_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.size_status_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        header = self.size_status_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        polish_table(self.size_status_table, right_from=2)
        self.size_status_table.setVisible(False)
        layout.addWidget(self.size_status_table)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(500)
        self.log_view.setMinimumHeight(120)
        self.log_section = CollapsibleSection(GUI_TEXT["log_toggle"], self.log_view)
        layout.addWidget(self.log_section)
        layout.addStretch()

        self.form_scroll = QScrollArea()
        self.form_scroll.setWidgetResizable(True)
        self.form_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_scroll.setWidget(panel)
        # Not a tab stop of its own: tabbing through the fields already scrolls it.
        self.form_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        side = QWidget()
        side.setMinimumWidth(340)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(0, 0, 0, 0)
        side_layout.addWidget(self.form_scroll, 1)
        side_layout.addLayout(footer)
        return side

    def _build_results(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(6, 8, 12, 12)
        layout.setSpacing(8)

        self.source_label = QLabel()
        self.source_label.setObjectName("muted")
        self.source_label.setWordWrap(True)
        self.source_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.theme_button = QPushButton()
        self.theme_button.setObjectName("quiet")
        self.theme_button.setToolTip(GUI_TEXT["theme_tooltip"])
        self.theme_button.clicked.connect(self.toggle_theme)
        self._update_theme_button()
        header = QHBoxLayout()
        header.addWidget(self.source_label, 1)
        header.addWidget(self.theme_button, 0, Qt.AlignmentFlag.AlignRight)
        layout.addLayout(header)

        self.empty_label = QLabel(GUI_TEXT["results_empty"])
        self.empty_label.setObjectName("muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.empty_label, 1)

        self.unplaced_banner = QFrame()
        self.unplaced_banner.setObjectName("warningBanner")
        banner_layout = QVBoxLayout(self.unplaced_banner)
        self.unplaced_label = QLabel()
        self.unplaced_label.setWordWrap(True)
        self.unplaced_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # Hundreds of unplaced pieces must not push the plan and save buttons away.
        self.unplaced_scroll = QScrollArea()
        self.unplaced_scroll.setObjectName("bannerScroll")
        self.unplaced_scroll.setWidgetResizable(True)
        self.unplaced_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.unplaced_scroll.setWidget(self.unplaced_label)
        banner_layout.setContentsMargins(10, 6, 10, 6)
        banner_layout.addWidget(self.unplaced_scroll)
        layout.addWidget(self.unplaced_banner)

        self.summary_card = QFrame()
        self.summary_card.setObjectName("summaryCard")
        metrics = QGridLayout(self.summary_card)
        metrics.setHorizontalSpacing(12)
        self.metric_values: dict[str, QLabel] = {}
        keys = [
            "total_stock",
            "total_weight",
            "total_reusable",
            "total_waste",
            "utilization",
            "worst_status",
        ]
        for column, key in enumerate(keys):
            label = QLabel(GUI_TEXT[key])
            label.setObjectName("metricLabel")
            value = QLabel("—")
            value.setObjectName("metricValue")
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            metrics.addWidget(label, 0, column)
            metrics.addWidget(value, 1, column)
            metrics.setColumnStretch(column, 1)
            self.metric_values[key] = value
        layout.addWidget(self.summary_card)

        self.size_table = QTableWidget(0, len(th.GUI_SIZE_TABLE_HEADERS))
        self.size_table.setHorizontalHeaderLabels(list(th.GUI_SIZE_TABLE_HEADERS))
        self.size_table.verticalHeader().setVisible(False)
        self.size_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        size_header = self.size_table.horizontalHeader()
        size_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        size_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.size_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        polish_table(self.size_table, right_from=1)

        counts_header = QHBoxLayout()
        self.bar_counts_title = QLabel(th.BAR_COUNT_TITLE)
        self.bar_counts_title.setObjectName("metricLabel")
        self.bar_counts_title.setWordWrap(True)
        self.copy_counts_button = QPushButton(GUI_TEXT["copy"])
        self.copy_counts_button.clicked.connect(self.copy_bar_counts)
        counts_header.addWidget(self.bar_counts_title, 1)
        counts_header.addWidget(self.copy_counts_button)
        self.bar_counts_list = QListWidget()
        self.bar_counts_list.setAccessibleName(th.BAR_COUNT_TITLE)
        counts = QVBoxLayout()
        counts.setSpacing(4)
        counts.addLayout(counts_header)
        counts.addWidget(self.bar_counts_list)
        counts.addStretch()
        # Side by side: the cutting plan below gets the height a second stacked list took.
        tables = QHBoxLayout()
        tables.setSpacing(8)
        tables.addWidget(self.size_table, 3, Qt.AlignmentFlag.AlignTop)
        tables.addLayout(counts, 2)
        layout.addLayout(tables)

        self.preview_tabs = QTabWidget()
        self.preview_tabs.setDocumentMode(True)
        self.preview_tabs.tabBar().setDrawBase(False)
        self.preview_tabs.setAccessibleName(GUI_TEXT["preview_title"])
        self.preview_tabs.setMinimumHeight(PREVIEW_MIN_HEIGHT)
        layout.addWidget(self.preview_tabs, 1)

        self.warnings_title = QLabel(GUI_TEXT["warnings_title"])
        self.warnings_title.setObjectName("metricLabel")
        layout.addWidget(self.warnings_title)
        self.warnings_list = QListWidget()
        self.warnings_list.setWordWrap(True)
        self.warnings_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        layout.addWidget(self.warnings_list)

        save_row = QHBoxLayout()
        self.save_button = QPushButton(GUI_TEXT["save"])
        self.save_button.setObjectName("primary")
        self.save_button.clicked.connect(lambda: self.save_result())
        self.open_file_button = QPushButton(GUI_TEXT["open_file"])
        self.open_file_button.clicked.connect(self._open_saved_file)
        self.open_folder_button = QPushButton(GUI_TEXT["open_folder"])
        self.open_folder_button.clicked.connect(self._open_saved_folder)
        self.saved_label = QLabel()
        self.saved_label.setObjectName("muted")
        self.saved_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.pdf_button = QPushButton(GUI_TEXT["save_pdf"])
        self.pdf_button.clicked.connect(lambda: self.save_pdf())
        self.paper_combo = QComboBox()
        self.paper_combo.addItems(list(PDF_PAPERS))
        self.paper_combo.setToolTip(GUI_TEXT["paper_tooltip"])
        self.paper_combo.setAccessibleName(GUI_TEXT["paper_tooltip"])
        save_row.addWidget(self.save_button)
        save_row.addSpacing(8)
        save_row.addWidget(self.pdf_button)
        save_row.addWidget(self.paper_combo)
        save_row.addSpacing(8)
        save_row.addWidget(self.open_file_button)
        save_row.addWidget(self.open_folder_button)
        save_row.addWidget(self.saved_label, 1)
        layout.addLayout(save_row)
        return panel

    # --- theme ------------------------------------------------------------------------

    @property
    def theme(self) -> Theme:
        return self._theme

    def _apply_app_theme(self) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_theme(app, self._theme)

    def toggle_theme(self) -> None:
        """Switch light <-> dark at once; the choice is remembered from then on."""
        self._theme = LIGHT if self._theme.dark else DARK
        self._user.theme = "dark" if self._theme.dark else "light"
        self._apply_app_theme()
        for preview in self.previews:
            preview.set_theme(self._theme)
        self._update_theme_button()

    def _update_theme_button(self) -> None:
        self.theme_button.setText(
            GUI_TEXT["theme_to_light" if self._theme.dark else "theme_to_dark"]
        )

    # --- user settings --------------------------------------------------------------

    def _apply_user_settings(self) -> None:
        u = self._user
        self.stock_edit.setText(u.stock_text)
        (self.single_radio if u.stock_mode == StockMode.SINGLE else self.mixed_radio).setChecked(
            True
        )
        self.kerf_check.setChecked(u.kerf_enabled)
        self.kerf_spin.setValue(u.kerf_mm)
        self.kerf_spin.setEnabled(u.kerf_enabled)
        self.time_limit_spin.setValue(u.time_limit_s)
        self.animations_check.setChecked(u.animations)
        animations.set_user_enabled(u.animations)
        self.paper_combo.setCurrentText(u.pdf_paper)
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(u.performance_mode)))
        self.workers_spin.setValue(u.size_workers)
        self._update_resources_hint()
        self.advanced_section.set_expanded(u.advanced_open, animate=False)
        if u.window_geometry:
            self.restoreGeometry(QByteArray.fromBase64(u.window_geometry.encode("ascii")))
        if u.splitter_state:
            self.splitter.restoreState(QByteArray.fromBase64(u.splitter_state.encode("ascii")))

    def collect_user_settings(self) -> UserSettings:
        u = self._user
        u.stock_text = self.stock_edit.text()
        u.stock_mode = (
            StockMode.SINGLE if self.single_radio.isChecked() else StockMode.MIXED
        ).value
        u.kerf_enabled = self.kerf_check.isChecked()
        u.kerf_mm = self.kerf_spin.value()
        u.time_limit_s = self.time_limit_spin.value()
        u.animations = self.animations_check.isChecked()
        u.pdf_paper = self.paper_combo.currentText()
        u.performance_mode = self.mode_combo.currentData()
        u.size_workers = self.workers_spin.value()
        u.advanced_open = self.advanced_section.is_expanded()
        u.window_geometry = bytes(self.saveGeometry().toBase64().data()).decode("ascii")
        u.splitter_state = bytes(self.splitter.saveState().toBase64().data()).decode("ascii")
        return u

    def save_user_settings(self) -> None:
        user_settings.save(self.collect_user_settings(), self._settings_path)

    # --- form behaviour ----------------------------------------------------------------

    def _on_stock_changed(self, text: str) -> None:
        lengths, errors = check_stock_text(text)
        self.stock_edit.setProperty("invalid", lengths is None)
        self.stock_edit.style().unpolish(self.stock_edit)
        self.stock_edit.style().polish(self.stock_edit)
        self.stock_error.setText("\n".join(errors))
        self.stock_error.setVisible(bool(errors))
        self._update_actions()

    def _normalize_stock_text(self) -> None:
        lengths, _ = check_stock_text(self.stock_edit.text())
        if lengths is not None:
            normalized = format_stock_text(lengths)
            if normalized != self.stock_edit.text():
                self.stock_edit.setText(normalized)

    def is_running(self) -> bool:
        return self._worker is not None

    def is_saving(self) -> bool:
        return self._save_worker is not None

    def is_busy(self) -> bool:
        """Computing or saving: the form and result actions are locked."""
        return self.is_running() or self.is_saving()

    def form_is_valid(self) -> bool:
        lengths, _ = check_stock_text(self.stock_edit.text())
        return lengths is not None and bool(self.input_edit.text().strip())

    def _update_actions(self) -> None:
        running = self.is_busy()
        self.compute_button.setEnabled(not running and self.form_is_valid())
        self.cancel_button.setVisible(self.is_running())
        self.empty_label.setText(
            GUI_TEXT["results_computing" if self.is_running() else "results_empty"]
        )
        for widget in (
            self.input_edit,
            self.browse_button,
            self.template_button,
            self.stock_edit,
            self.mixed_radio,
            self.single_radio,
            self.kerf_check,
            self.advanced_box,
            self.clear_button,
        ):
            widget.setEnabled(not running)
        self.kerf_spin.setEnabled(not running and self.kerf_check.isChecked())
        has_result = self._outcome is not None
        for control in (self.save_button, self.pdf_button, self.paper_combo):
            control.setEnabled(has_result and not running)
        self.open_file_button.setVisible(self._last_saved is not None)
        self.open_folder_button.setVisible(self._last_saved is not None)

    def current_settings(self) -> OptimizerSettings:
        lengths = parse_stock_lengths_m(self.stock_edit.text())
        resources = self._resources()
        return OptimizerSettings(
            stock_lengths_mm=lengths,
            stock_mode=StockMode.SINGLE if self.single_radio.isChecked() else StockMode.MIXED,
            kerf_mm=self.kerf_spin.value() if self.kerf_check.isChecked() else 0,
            time_limit_s=self.time_limit_spin.value(),
            size_workers=resources.size_workers,
            num_workers=resources.num_workers,
        )

    def _resources(self) -> Resources:
        """The mode decides how many sizes run side by side unless a count is typed."""
        mode = PerformanceMode(self.mode_combo.currentData())
        return plan_resources(mode, size_workers=self.workers_spin.value() or None)

    def _update_resources_hint(self) -> None:
        workers = self._resources().size_workers
        key = "resources_many" if workers > 1 else "resources_one"
        self.resources_hint.setText(GUI_TEXT[key].format(workers=workers, cpus=os.cpu_count() or 1))

    def clear_results(self) -> None:
        """Forget the shown result so it can never be saved for another input."""
        self._outcome = None
        self._last_saved = None
        self.saved_label.clear()
        self._show_results(None)

    def clear_form(self) -> None:
        """Reset the form to defaults; only ever triggered by the user."""
        self.clear_results()
        self.input_edit.clear()
        self._user = UserSettings(
            window_geometry=self._user.window_geometry,
            splitter_state=self._user.splitter_state,
            last_input_dir=self._user.last_input_dir,
            last_output_dir=self._user.last_output_dir,
        )
        self._apply_user_settings()

    # --- file choosers ------------------------------------------------------------------

    def choose_input(self, path: Path | None = None) -> None:
        if path is None:
            name, _ = QFileDialog.getOpenFileName(
                self,
                GUI_TEXT["dialog_open_title"],
                self._user.last_input_dir,
                GUI_TEXT["xlsx_filter"],
            )
            if not name:
                return
            path = Path(name)
        if str(path) != self.input_edit.text().strip():
            self.clear_results()
        self.input_edit.setText(str(path))
        self._user.last_input_dir = str(path.parent)

    def create_template(self, path: Path | None = None) -> None:
        if path is None:
            start = Path(self._user.last_input_dir or Path.home()) / GUI_TEXT["default_template"]
            name, _ = QFileDialog.getSaveFileName(
                self, GUI_TEXT["dialog_template_title"], str(start), GUI_TEXT["xlsx_filter"]
            )
            if not name:
                return
            path = Path(name)
        try:
            written = write_template(path)
        except OutputWriteError as exc:
            self._show_issues(GUI_TEXT["error_output_header"], exc.issues)
            return
        self.choose_input(written)
        self.status_label.setText(GUI_TEXT["template_saved"].format(path=written))

    # --- computation ---------------------------------------------------------------------

    def start_computation(self) -> None:
        if self.is_busy() or not self.form_is_valid():
            return
        try:
            settings = self.current_settings()
            settings.validate()
        except SettingsError as exc:
            self._show_issues(GUI_TEXT["error_settings_header"], exc.issues)
            return
        path = Path(self.input_edit.text().strip())
        self.save_user_settings()
        # A new run replaces the old result even if it fails or is cancelled.
        self.clear_results()
        self.log_view.clear()
        self._log(GUI_TEXT["log_started"].format(path=path))
        animations.animate_progress(self.progress_bar, 0)
        self.status_label.setText(GUI_TEXT["status_reading"])

        # Step 1: read (in the background). Planning starts from what was read,
        # once _on_thread_finished has checked for pieces longer than the stock.
        reader = ReadWorker(path)
        reader.read.connect(self._on_read)
        reader.input_invalid.connect(self._on_input_invalid)
        reader.cancelled.connect(self._on_cancelled)
        reader.crashed.connect(self._on_crashed)
        self._pending_settings = settings
        self._start_worker(reader)
        self._status_base = GUI_TEXT["status_reading"]
        self._status_since = time.monotonic()
        self._status_timer.start()

    def _start_worker(self, worker: PlanWorker | ReadWorker) -> None:
        self._worker = worker
        self._update_actions()
        self._thread = start_worker(worker, self._on_thread_finished)

    def _on_read(self, source: ReadResult) -> None:
        self._pending_source = source

    def _start_planning(self, source: ReadResult, settings: OptimizerSettings) -> None:
        """Step 2: plan, unless pieces are longer than every stock length and the
        user prefers to change the lengths first."""
        oversized = planner.oversized_pieces(source.pieces, settings.stock_lengths_mm)
        if oversized:
            pieces = sum(p.quantity for p in oversized)
            self._log(GUI_TEXT["log_oversize"].format(rows=len(oversized), pieces=pieces))
            if not self._confirm_oversize(oversized, max(settings.stock_lengths_mm)):
                self._log(GUI_TEXT["log_oversize_stop"])
                self._stop_status_ticks()
                animations.animate_progress(self.progress_bar, 0)
                self.status_label.setText(GUI_TEXT["status_stopped_oversize"])
                # After the dialog closes Qt restores the previous focus; focus the
                # stock field once that has happened so typing replaces the lengths.
                QTimer.singleShot(0, self._focus_stock_field)
                return
            self._log(GUI_TEXT["log_oversize_continue"])
        self._reset_size_status(list(dict.fromkeys(p.size for p in source.pieces)))
        worker = PlanWorker(Path(self.input_edit.text().strip()), settings, source=source)
        worker.progress.connect(self._on_progress)
        worker.succeeded.connect(self._on_succeeded)
        worker.input_invalid.connect(self._on_input_invalid)
        worker.cancelled.connect(self._on_cancelled)
        worker.crashed.connect(self._on_crashed)
        self._start_worker(worker)
        self._status_timer.start()

    def _focus_stock_field(self) -> None:
        self.activateWindow()
        self.stock_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.stock_edit.selectAll()

    def _confirm_oversize(self, oversized: Sequence[Piece], longest_stock_mm: int) -> bool:
        """Ask whether to plan anyway; ``True`` = continue. Stop is the default."""
        items = [
            GUI_TEXT["oversize_item"].format(
                size=p.size, no=p.no, length_m=format_metres(p.length_mm), quantity=p.quantity
            )
            for p in oversized[:OVERSIZE_LIST_LIMIT]
        ]
        if len(oversized) > OVERSIZE_LIST_LIMIT:
            items.append(
                GUI_TEXT["oversize_more"].format(count=len(oversized) - OVERSIZE_LIST_LIMIT)
            )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(GUI_TEXT["oversize_title"])
        box.setText(
            GUI_TEXT["oversize_text"].format(
                rows=len(oversized),
                pieces=sum(p.quantity for p in oversized),
                longest_m=format_metres(longest_stock_mm),
            )
        )
        box.setInformativeText(
            GUI_TEXT["oversize_info"].format(
                needed_m=format_metres(max(p.length_mm for p in oversized)),
                items="\n".join(items),
            )
        )
        go_on = box.addButton(GUI_TEXT["oversize_continue"], QMessageBox.ButtonRole.AcceptRole)
        stop = box.addButton(GUI_TEXT["oversize_stop"], QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(stop)
        box.setEscapeButton(stop)
        box.exec()
        return box.clickedButton() is go_on

    def cancel_computation(self) -> None:
        if self._worker is not None:
            self._worker.cancel()
            self._pending_settings = None  # a read already queued must not start planning
            self._set_running_status(GUI_TEXT["status_cancelling"])
            self.cancel_button.setEnabled(False)

    def wait_for_worker(self, timeout_ms: int = 10_000) -> bool:
        """Block until the worker thread ends (used in tests)."""
        thread = self._thread
        return thread is None or thread.wait(timeout_ms)

    def _on_progress(self, event: ProgressEvent) -> None:
        animations.animate_progress(self.progress_bar, round(event.fraction * PROGRESS_MAX))
        params = {"size": event.size, "index": event.index + 1, "total": event.total}
        status = ""
        if event.kind is ProgressKind.SIZE_STARTED:
            status = GUI_TEXT["status_size"].format(**params)
            self._log(GUI_TEXT["log_size_started"].format(**params))
        elif event.kind is ProgressKind.STAGE and event.stage is not None:
            stage = th.STAGE_LABELS[event.stage]
            step = th.stage_step_text(event.step, event.steps)
            status = GUI_TEXT["status_stage"].format(stage=stage, step=step, **params)
            self._log(GUI_TEXT["log_stage"].format(size=event.size, stage=stage, step=step))
        elif event.kind is ProgressKind.SIZE_FAILED:
            self._log(GUI_TEXT["log_size_failed"].format(size=event.size, reason=event.message))
        else:
            self._log(GUI_TEXT["log_size_finished"].format(**params))
        self._update_size_status(event)
        if event.overall is not None:
            # Sizes overlap: one size's stage would flicker, so show the counts
            # (the table has each size's own stage and time).
            states = [row.state for row in self._size_status]
            text = GUI_TEXT["status_parallel"].format(
                done=states.count("done") + states.count("failed"),
                total=len(states),
                running=states.count("running"),
                queued=states.count("queued"),
            )
            if text != self._status_base:
                self._status_base = text
                self.status_label.setText(text)
        elif status:
            self._set_running_status(status)

    # --- per-size status table -----------------------------------------------------------

    def _reset_size_status(self, sizes: Sequence[str]) -> None:
        """One queued row per size; shown from the start of planning."""
        table = self.size_status_table
        self._size_status = [_SizeStatus() for _ in sizes]
        table.setRowCount(len(sizes))
        for row, size in enumerate(sizes):
            for column, text in enumerate((size, GUI_TEXT["size_queued"], "", "")):
                item = QTableWidgetItem(text)
                if column >= 2:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                table.setItem(row, column, item)
        fit_table_height(table, SIZE_STATUS_ROWS)
        table.setVisible(bool(sizes))
        # With the advanced section open the table starts below the fold.
        QTimer.singleShot(0, lambda: self.form_scroll.ensureWidgetVisible(table))

    def _status_item(self, row: int, column: int) -> QTableWidgetItem:
        item = self.size_status_table.item(row, column)
        assert item is not None  # every cell is filled by _reset_size_status
        return item

    def _update_size_status(self, event: ProgressEvent) -> None:
        if event.index >= len(self._size_status):
            return
        row = self._size_status[event.index]
        now = time.monotonic()
        if event.kind is ProgressKind.SIZE_STARTED:
            row.state, row.started = "running", now
            text = th.STAGE_LABELS[Stage.GREEDY]
            self._status_item(event.index, 2).setText(str(event.worker + 1))
        elif event.kind is ProgressKind.STAGE and event.stage is not None:
            text = th.STAGE_LABELS[event.stage] + th.stage_step_text(event.step, event.steps)
        elif event.kind is ProgressKind.SIZE_FAILED:
            row.state, text = "failed", GUI_TEXT["size_failed"]
            self._status_item(event.index, 1).setToolTip(event.message)
        else:
            row.state, text = "done", GUI_TEXT["size_done"]
        row.seconds = now - row.started
        self._status_item(event.index, 1).setText(text)
        self._show_size_seconds(event.index)

    def _show_size_seconds(self, index: int) -> None:
        seconds = round(self._size_status[index].seconds)
        self._status_item(index, 3).setText(GUI_TEXT["size_seconds"].format(seconds=seconds))

    def _tick_size_status(self) -> None:
        now = time.monotonic()
        for index, row in enumerate(self._size_status):
            if row.state == "running":
                row.seconds = now - row.started
                self._show_size_seconds(index)

    def _mark_sizes_cancelled(self) -> None:
        for index, row in enumerate(self._size_status):
            if row.state in {"queued", "running"}:
                row.state = "cancelled"
                self._status_item(index, 1).setText(GUI_TEXT["size_cancelled"])

    def _set_running_status(self, text: str) -> None:
        """Show ``text``; the tick timer appends the seconds spent on it."""
        self._status_base = text
        self._status_since = time.monotonic()
        animations.set_text_faded(self.status_label, text)

    def _stop_status_ticks(self) -> None:
        """The run has an outcome: the final status text must not be overwritten."""
        self._status_timer.stop()
        self._status_base = ""

    def _tick_status(self) -> None:
        if not self.is_busy() or not self._status_base:
            return
        self._tick_size_status()
        seconds = int(time.monotonic() - self._status_since)
        if seconds >= STATUS_ELAPSED_AFTER_S:
            self.status_label.setText(
                self._status_base + GUI_TEXT["elapsed"].format(seconds=seconds)
            )

    def _on_succeeded(self, outcome: PlanOutcome) -> None:
        self._stop_status_ticks()
        self._outcome = outcome
        self._last_saved = None
        self.saved_label.clear()
        animations.animate_progress(self.progress_bar, PROGRESS_MAX)
        animations.set_text_faded(self.status_label, GUI_TEXT["status_done"])
        self._show_results(outcome)

    def _on_input_invalid(self, exc: InputValidationError | SettingsError | PlanningFailed) -> None:
        self._stop_status_ticks()
        self.status_label.setText(GUI_TEXT["status_failed"])
        if not self.isVisible():
            return  # reported after the window was closed
        if isinstance(exc, PlanningFailed):
            key = "error_sizes_header"
        elif isinstance(exc, InputValidationError):
            key = "error_input_header"
        else:
            key = "error_settings_header"
        self._show_issues(GUI_TEXT[key], exc.issues)

    def _on_cancelled(self) -> None:
        self._stop_status_ticks()
        self._mark_sizes_cancelled()
        animations.animate_progress(self.progress_bar, 0)
        animations.set_text_faded(self.status_label, GUI_TEXT["status_cancelled"])

    def _on_crashed(self, message: str) -> None:
        self._stop_status_ticks()
        self.status_label.setText(GUI_TEXT["status_failed"])
        self._log(message)
        if not self.isVisible():
            return  # reported after the window was closed
        text = GUI_TEXT["unexpected"].format(log_path=self._log_path or "-")
        self._open_dialog(IssuesDialog(self, GUI_TEXT["unexpected_title"], text, [message]))

    def _on_thread_finished(self) -> None:
        # Only now is it safe to drop the last references to the thread and worker.
        self._worker = None
        self._thread = None
        source, settings = self._pending_source, self._pending_settings
        self._pending_source = None
        self._pending_settings = None
        if source is not None and settings is not None:
            self._start_planning(source, settings)  # reading done: on to step 2
            if self._worker is not None:
                return
        elif source is not None:
            self._on_cancelled()  # stopped after the reader had already reported
        self._stop_status_ticks()
        self.cancel_button.setEnabled(True)
        self._update_actions()
        self._quit_if_closed()

    # --- results -----------------------------------------------------------------------

    def _show_results(self, outcome: PlanOutcome | None) -> None:
        has = outcome is not None
        self.empty_label.setVisible(not has)
        result_widgets = (
            self.source_label,
            self.summary_card,
            self.size_table,
            self.bar_counts_title,
            self.copy_counts_button,
            self.bar_counts_list,
            self.preview_tabs,
            self.warnings_title,
            self.warnings_list,
        )
        for widget in result_widgets:
            if has:
                animations.fade_in(widget)
            else:
                widget.setVisible(False)
        if outcome is not None and outcome.plan.unplaced:
            animations.fade_in(self.unplaced_banner)
        else:
            self.unplaced_banner.setVisible(False)
        self._update_actions()
        if outcome is None:
            return
        plan = outcome.plan
        self.source_label.setText(result_source_text(outcome, datetime.now()))
        totals = plan_totals(plan)
        values = self.metric_values
        stock_text = GUI_TEXT["metres"].format(value=format_metres(totals.stock_mm))
        if totals.inventory_mm:
            stock_text += "\n" + GUI_TEXT["from_inventory"].format(
                value=format_metres(totals.inventory_mm)
            )
        values["total_stock"].setText(stock_text)
        values["total_weight"].setText(
            GUI_TEXT["kg"].format(value=totals.weight_kg)
            if totals.weight_kg is not None
            else GUI_TEXT["weight_unknown"]
        )
        values["total_reusable"].setText(
            GUI_TEXT["metres"].format(value=format_metres(totals.reusable_mm))
        )
        values["total_waste"].setText(
            GUI_TEXT["metres"].format(value=format_metres(totals.waste_mm))
        )
        values["utilization"].setText(GUI_TEXT["percent"].format(value=totals.utilization * 100))
        worst = plan.worst_status
        values["worst_status"].setText(str(worst) if worst else "—")
        values["worst_status"].setToolTip(th.STATUS_LABELS[worst] if worst else "")

        if plan.unplaced:
            items = [
                GUI_TEXT["unplaced_item"].format(
                    size=u.size, no=u.no, length_m=format_metres(u.length_mm), quantity=u.quantity
                )
                for u in plan.unplaced
            ]
            count = sum(u.quantity for u in plan.unplaced)
            self.unplaced_label.setText(
                GUI_TEXT["unplaced_banner"].format(count=count) + "\n" + "\n".join(items)
            )
            lines = min(len(items) + 1, MAX_VISIBLE_UNPLACED_LINES)
            line_height = self.unplaced_label.fontMetrics().lineSpacing()
            self.unplaced_scroll.setFixedHeight(lines * line_height + 4)

        self.size_table.setRowCount(len(plan.sizes))
        for row, size_plan in enumerate(plan.sizes):
            summary = summarize_size(size_plan)
            gap = size_plan.gap
            cells = [
                size_plan.size,
                f"{summary.bar_count:,}",
                format_metres(summary.stock_mm),
                GUI_TEXT["percent"].format(value=summary.utilization * 100)
                if summary.stock_mm
                else "—",
                str(size_plan.status) if size_plan.groups else "—",
                GUI_TEXT["percent"].format(value=gap * 100)
                if gap is not None and size_plan.groups
                else "—",
            ]
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if column:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                if column == 4 and size_plan.groups:
                    item.setToolTip(th.STATUS_LABELS[size_plan.status])
                self.size_table.setItem(row, column, item)
        fit_table_height(self.size_table, MAX_VISIBLE_SIZE_ROWS)
        fit_table_width(self.size_table, MAX_VISIBLE_SIZE_ROWS)

        self.bar_counts_list.clear()
        self.bar_counts_list.addItems(
            [
                th.format_bar_count(c.size, c.count, c.stock_length_mm, c.inventory)
                for c in bar_counts(plan)
            ]
            or [th.NONE_TEXT]
        )
        fit_list_height(self.bar_counts_list, MAX_VISIBLE_COUNT_ROWS)
        beside = self.size_table.maximumHeight() - self.copy_counts_button.sizeHint().height() - 4
        self.bar_counts_list.setFixedHeight(max(self.bar_counts_list.maximumHeight(), beside))

        self._show_previews(plan, outcome.previews)

        self.warnings_list.clear()
        messages = [th.format_issue(i) for i in (*outcome.source.warnings, *plan.issues)]
        self.warnings_list.addItems(messages)
        self.warnings_title.setText(GUI_TEXT["warnings_title" if messages else "warnings_none"])
        self.warnings_list.setVisible(bool(messages))
        fit_list_height(self.warnings_list, MAX_VISIBLE_WARNING_ROWS)

    def copy_bar_counts(self) -> None:
        """Copy the per-size, per-length lines, e.g. to paste into an order."""
        lines = [self.bar_counts_list.item(i).text() for i in range(self.bar_counts_list.count())]
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.toast.show_message(GUI_TEXT["copied"])

    def _show_previews(self, plan: CuttingPlan, prepared: Sequence[PreviewData] = ()) -> None:
        self.preview_tabs.clear()
        self.previews = []
        stocks = [g.bar.stock_length_mm for sp in plan.sizes for g in sp.groups]
        longest = max(stocks, default=1)
        if len(prepared) != len(plan.sizes):
            prepared = [prepare_preview(sp) for sp in plan.sizes]
        for size_plan, data in zip(plan.sizes, prepared, strict=True):
            preview = PlanPreview(self._theme)
            preview.set_plan(size_plan, max_stock_mm=longest, prepared=data)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidget(preview)
            self.preview_tabs.addTab(scroll, size_plan.size)
            self.previews.append(preview)

    # --- saving -------------------------------------------------------------------------

    def default_output_path(self) -> Path:
        folder = Path(self._user.last_output_dir or self._user.last_input_dir or Path.home())
        stamp = datetime.now().strftime("%Y%m%d_%H%M")
        return folder / GUI_TEXT["default_output"].format(stamp=stamp)

    def save_result(self, path: Path | None = None, *, wait: bool = False) -> bool:
        """Save the current result in the background (never recomputes).

        Returns whether saving started; with ``wait=True`` it blocks (running the
        event loop) until done and returns whether the file was written.
        """
        if self._outcome is None or self.is_busy():
            return False
        path = path or self._ask_save_path(
            "dialog_save_title", self.default_output_path(), "xlsx_filter"
        )
        if path is None:
            return False
        source = self._outcome.source
        worker = SaveWorker.excel(
            path,
            self._outcome.plan,
            WriteSource(
                source.pieces,
                source.table,
                source.path,
                source.warnings,
                inventory=source.inventory,
                inventory_sheet=source.inventory_sheet,
            ),
        )
        return self._start_save(worker, GUI_TEXT["status_saving"], wait)

    def save_pdf(self, path: Path | None = None, *, wait: bool = False) -> bool:
        """Save the cutting sheet PDF in the background (same rules as ``save_result``)."""
        outcome = self._outcome
        if outcome is None or self.is_busy():
            return False
        default = self.default_output_path().with_name(
            GUI_TEXT["default_pdf"].format(stamp=datetime.now().strftime("%Y%m%d_%H%M"))
        )
        path = path or self._ask_save_path("dialog_save_pdf_title", default, "pdf_filter")
        if path is None:
            return False
        paper = self.paper_combo.currentText()
        header = self.source_label.text()

        def write() -> Path:
            previews = outcome.previews or tuple(prepare_preview(sp) for sp in outcome.plan.sizes)
            return write_pdf(path, outcome.plan, previews, header, paper)

        return self._start_save(SaveWorker(write), GUI_TEXT["status_saving_pdf"], wait)

    def _ask_save_path(self, title_key: str, default: Path, filter_key: str) -> Path | None:
        name, _ = QFileDialog.getSaveFileName(
            self, GUI_TEXT[title_key], str(default), GUI_TEXT[filter_key]
        )
        return Path(name) if name else None

    def _start_save(self, worker: SaveWorker, status: str, wait: bool) -> bool:
        worker.saved.connect(self._on_saved)
        worker.failed.connect(self._on_save_failed)
        worker.crashed.connect(self._on_save_crashed)
        self._save_worker = worker
        self._save_succeeded = False
        self.progress_bar.setRange(0, 0)  # busy: writers report no progress
        self._set_running_status(status)
        self._status_timer.start()
        self._update_actions()
        self._save_thread = start_worker(worker, self._on_save_thread_finished)
        if not wait:
            return True
        loop = QEventLoop()
        self._save_thread.finished.connect(loop.quit)
        if self._save_thread is not None and self._save_thread.isRunning():
            loop.exec()
        QCoreApplication.processEvents()  # deliver _on_save_thread_finished
        return self._save_succeeded

    def _end_save_status(self, text: str) -> None:
        self._stop_status_ticks()
        self.progress_bar.setRange(0, PROGRESS_MAX)
        self.progress_bar.setValue(PROGRESS_MAX)
        self.status_label.setText(text)

    def _on_saved(self, written: Path) -> None:
        self._save_succeeded = True
        self._end_save_status(GUI_TEXT["status_saved"])
        self._last_saved = written
        self._user.last_output_dir = str(written.parent)
        self.saved_label.setText(GUI_TEXT["saved"].format(path=written.name))
        self.saved_label.setToolTip(str(written))
        self.toast.show_message(GUI_TEXT["saved"].format(path=written.name))

    def _on_save_failed(self, exc: OutputWriteError) -> None:
        self._end_save_status(GUI_TEXT["status_save_failed"])
        self._show_issues(GUI_TEXT["error_output_header"], exc.issues)

    def _on_save_crashed(self, message: str) -> None:
        self._end_save_status(GUI_TEXT["status_save_failed"])
        self._log(message)
        text = GUI_TEXT["unexpected"].format(log_path=self._log_path or "-")
        self._open_dialog(IssuesDialog(self, GUI_TEXT["unexpected_title"], text, [message]))

    def _on_save_thread_finished(self) -> None:
        # As with computing: drop the references only once the thread has ended.
        self._save_worker = None
        self._save_thread = None
        self._update_actions()
        self._quit_if_closed()

    def _open_saved_file(self) -> None:
        if self._last_saved is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_saved)))

    def _open_saved_folder(self) -> None:
        if self._last_saved is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._last_saved.parent)))

    # --- helpers --------------------------------------------------------------------------

    def _log(self, line: str) -> None:
        self.log_view.appendPlainText(f"{datetime.now():%H:%M:%S}  {line}")

    def _show_issues(self, header: str, issues: Sequence[Issue]) -> None:
        self._open_dialog(
            IssuesDialog(self, GUI_TEXT["error_title"], header, th.format_issues(issues))
        )

    def _open_dialog(self, dialog: IssuesDialog) -> None:
        if self.issues_dialog is not None:
            self.issues_dialog.close()
        self.issues_dialog = dialog
        dialog.finished.connect(self._quit_if_closed)
        dialog.open()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt override
        self.save_user_settings()
        if not self.is_busy():
            super().closeEvent(event)
            return
        # Destroying a running QThread aborts the process, and neither reading nor saving
        # can stop midway: hide now, _quit_if_closed ends the program after the thread.
        self.cancel_computation()
        event.ignore()
        self.hide()

    def _quit_if_closed(self) -> None:
        """End the program once a window closed while busy has nothing left to do or show."""
        dialog_open = self.issues_dialog is not None and self.issues_dialog.isVisible()
        if not (self.isVisible() or self.is_busy() or dialog_open):
            QCoreApplication.quit()
