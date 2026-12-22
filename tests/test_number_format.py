"""Thousands separators on everything shown, never on text that is parsed again."""

from __future__ import annotations

import openpyxl

from rebar_optimizer.domain.errors import Issue, IssueCode
from rebar_optimizer.domain.settings import parse_stock_lengths_m
from rebar_optimizer.i18n import th
from rebar_optimizer.io.writer import _fit_columns
from rebar_optimizer.ui.main_window import format_stock_text
from rebar_optimizer.ui.theme import LIGHT, stylesheet


def test_metres_and_counts_have_thousands_separators() -> None:
    assert th.format_metres(9_648_000) == "9,648.000"
    assert th.format_metres_short(9_648_000) == "9,648"
    assert th.format_metres_short(1_000_500) == "1,000.5"
    assert th.format_bar_count("DB12", 100_000, 12_000, False) == (
        "Size DB12 จำนวน 100,000 เส้น เหล็ก 12 เมตร"
    )
    assert th.format_cuts([("1", 3500, 1200)]) == "No.1=3.500 x 1,200"
    issue = Issue.warning(IssueCode.DUP_NO_MERGED, size="DB12", no="1", quantity=12_000, rows=[2])
    assert "12,000 ชิ้น" in th.format_issue(issue)


def test_stock_field_text_still_parses_back() -> None:
    lengths = (1_000_000, 12_000)
    assert format_stock_text(lengths) == "1000, 12"
    assert parse_stock_lengths_m(format_stock_text(lengths)) == lengths


def test_column_fits_float_after_an_equal_int() -> None:
    sheet = openpyxl.Workbook().active
    for row in (("a", "b"), (1_000_000, 1_000_000.0)):
        sheet.append(row)
    _fit_columns(sheet)
    assert sheet.column_dimensions["B"].width >= len("1,000,000.000")


def test_stylesheet_keeps_scrollbar_and_invalid_focus() -> None:
    css = stylesheet(LIGHT)
    assert "> QWidget > QWidget" not in css  # also matched the banner's scrollbar
    assert 'QLineEdit[invalid="true"]:focus' in css
