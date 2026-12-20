"""第六轮 Dify 插件参数边界/错误渲染守卫测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("dify_plugin", reason="Dify plugin SDK requires Python >=3.12")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = PROJECT_ROOT / "dify-plugin"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import cleaning  # noqa: E402
from tools import _adapter  # noqa: E402
from tools._adapter import (  # noqa: E402
    MAX_ERROR_CHARS,
    MAX_EXPRESSION_CHARS,
    MAX_HEADER_ROW,
    MAX_PARAM_CHARS,
    PluginError,
    _check_param_budget,
    _english_limit_reason,
    _ensure_report_budget,
    _EntryBudget,
    _parse_bool,
    _parse_column_list,
    _parse_header_row,
    _parse_pairs,
    _parse_select,
    _parse_sheet,
    _resolve_export_format,
    error_message,
)


def test_plugin_error_truncation_and_param_byte_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    exact = "x" * MAX_ERROR_CHARS
    assert PluginError(exact).message == exact
    over = "y" * (MAX_ERROR_CHARS + 1)
    err = PluginError(over)
    assert len(err.message) == MAX_ERROR_CHARS
    assert err.message.endswith("...")
    assert err.code == "invalid_parameter"

    exact_params = {"a": "x" * MAX_PARAM_CHARS}
    _check_param_budget(exact_params)
    with pytest.raises(PluginError) as excinfo:
        _check_param_budget({"a": "x" * (MAX_PARAM_CHARS + 1)})
    assert excinfo.value.code == "invalid_parameter"
    # UTF-8 bytes, not char count: 32001 * 2 bytes > 64000
    with pytest.raises(PluginError):
        _check_param_budget({"a": "é" * (MAX_PARAM_CHARS // 2 + 1)})
    # non-string values are ignored
    _check_param_budget({"a": 123, "b": None, "c": ["x" * 100]})
    monkeypatch.setattr(_adapter, "MAX_ERROR_CHARS", 10)
    assert PluginError("abcdefghijklm").message == "abcdefg..."


def test_report_budget_exact_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "报告"
    payload: dict[str, Any] = {"a": "值"}
    size = len(text.encode("utf-8")) + len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    monkeypatch.setattr(_adapter, "MAX_REPORT_BYTES", size)
    _ensure_report_budget(text, payload)
    monkeypatch.setattr(_adapter, "MAX_REPORT_BYTES", size - 1)
    with pytest.raises(PluginError) as excinfo:
        _ensure_report_budget(text, payload)
    assert excinfo.value.code == "report_too_large"
    monkeypatch.setattr(_adapter, "MAX_REPORT_BYTES", size + 1)
    _ensure_report_budget(text, payload)


def test_entry_budget_boundaries() -> None:
    budget = _EntryBudget()
    assert budget.limit == _adapter.MAX_RULE_ENTRIES
    for i in range(_adapter.MAX_RULE_ENTRIES):
        budget.consume(f"p{i}")
    assert budget.used == _adapter.MAX_RULE_ENTRIES
    with pytest.raises(PluginError):
        budget.consume("over")

    small = _EntryBudget(2)
    small.consume("a")
    small.consume("b")
    with pytest.raises(PluginError):
        small.consume("c")


def test_header_row_and_select_and_bool_and_sheet_parsers() -> None:
    assert _parse_header_row({}) == 1
    assert _parse_header_row({"header_row": None}) == 1
    assert _parse_header_row({"header_row": ""}) == 1
    assert _parse_header_row({"header_row": 2}) == 2
    assert _parse_header_row({"header_row": 2.0}) == 2
    assert _parse_header_row({"header_row": " 3 "}) == 3
    assert _parse_header_row({"header_row": "+4"}) == 4
    assert _parse_header_row({"header_row": MAX_HEADER_ROW}) == MAX_HEADER_ROW
    for bad in (True, False, 2.5, "2.5", "abc", 0, -1, "-2", "0", MAX_HEADER_ROW + 1, "10001", None.__class__):
        with pytest.raises(PluginError):
            _parse_header_row({"header_row": bad})

    assert _parse_select({}, "x", ("a", "b"), "a") == "a"
    assert _parse_select({"x": "  "}, "x", ("a", "b"), "a") == "a"
    assert _parse_select({"x": " B "}, "x", ("a", "b"), "a") == "b"
    with pytest.raises(PluginError):
        _parse_select({"x": "c"}, "x", ("a", "b"), "a")

    assert _parse_bool({}, "x") is False
    assert _parse_bool({}, "x", True) is True
    assert _parse_bool({"x": True}, "x") is True
    for value, expected in (
        ("true", True),
        ("1", True),
        ("YES", True),
        ("on", True),
        (" false ", False),
        ("0", False),
        ("no", False),
        ("OFF", False),
    ):
        assert _parse_bool({"x": value}, "x") is expected
    for bad in ("maybe", 2, [], {}):
        with pytest.raises(PluginError):
            _parse_bool({"x": bad}, "x")

    assert _parse_sheet({}, "a.xlsx") is None
    assert _parse_sheet({"sheet": None}, "a.xlsx") is None
    assert _parse_sheet({"sheet": "  "}, "a.xlsx") is None
    assert _parse_sheet({"sheet": " S "}, "a.xlsx") == "S"
    with pytest.raises(PluginError):
        _parse_sheet({"sheet": 1}, "a.xlsx")
    with pytest.raises(PluginError):
        _parse_sheet({"sheet": "S"}, "a.CSV")


def test_column_and_pair_parser_branches() -> None:
    with pytest.raises(PluginError):
        _parse_column_list({"cols": 1}, "cols", _EntryBudget())
    assert _parse_column_list({}, "cols", _EntryBudget()) == ()
    budget = _EntryBudget()
    names = _parse_column_list({"cols": "# comment\n\n a \na\nb\n"}, "cols", budget)
    assert names == ("a", "b")
    assert budget.used == 3

    with pytest.raises(PluginError):
        _parse_pairs({"pairs": 1}, "pairs", "a=b", computed=True, budget=_EntryBudget())
    assert _parse_pairs({}, "pairs", "a=b", computed=True, budget=_EntryBudget()) == ()
    pairs_budget = _EntryBudget()
    assert _parse_pairs({"pairs": "# c\n\n a ＝ b \nx=y=z\n"}, "pairs", "a=b", computed=True, budget=pairs_budget) == (
        ("a", "b"),
        ("x", "y=z"),
    )
    assert pairs_budget.used == 2
    with pytest.raises(PluginError):
        _parse_pairs({"pairs": "noequals"}, "pairs", "a=b", computed=True, budget=_EntryBudget())
    with pytest.raises(PluginError):
        _parse_pairs({"pairs": "=b"}, "pairs", "a=b", computed=True, budget=_EntryBudget())
    with pytest.raises(PluginError):
        _parse_pairs({"pairs": "a="}, "pairs", "a=b", computed=True, budget=_EntryBudget())
    long_expr = "a" * (MAX_EXPRESSION_CHARS + 1)
    with pytest.raises(PluginError):
        _parse_pairs({"pairs": f"x={long_expr}"}, "pairs", "a=b", computed=True, budget=_EntryBudget())
    ok_expr = "a" * MAX_EXPRESSION_CHARS
    assert (
        _parse_pairs({"pairs": f"x={ok_expr}"}, "pairs", "a=b", computed=True, budget=_EntryBudget())[0][1] == ok_expr
    )


def test_export_format_and_limit_reason_and_error_map(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _resolve_export_format({}, "a.XLSX") == "xlsx"
    assert _resolve_export_format({}, "a.csv") == "csv"
    assert _resolve_export_format({"export_format": "CSV"}, "a.xlsx") == "csv"
    assert _resolve_export_format({"export_format": "xlsx"}, "a.csv") == "xlsx"
    with pytest.raises(PluginError):
        _resolve_export_format({"export_format": "pdf"}, "a.csv")

    cases = {
        "limit_rows": {"rows": 1, "limit": 2},
        "limit_cols": {"cols": 1, "limit": 2},
        "limit_cells": {"cells": 1, "limit": 2},
        "cell_too_large": {"length": 1, "limit": 2},
        "limit_row_span": {"row": 1, "limit": 2},
        "limit_expanded_bytes": {"bytes": 1, "limit": 2},
        "header_too_large": {"length": 1, "limit": 2},
        "duplicate_cell_ref": {"row": 1, "col": 2},
        "invalid_column_ref": {"ref": "AAAA1"},
        "xlsx_aux_too_large": {"part": "x", "kind": "elements", "value": 1, "limit": 2},
    }
    for code, params in cases.items():
        reason = _english_limit_reason(code, params)
        assert reason and all(ord(ch) < 128 for ch in reason)
    assert _english_limit_reason("unknown", {}) is None

    for code, params in (
        ("duplicate_sheet_names", {"sheets": ["a", "A"]}),
        ("xlsx_aux_too_large", {"part": "x", "kind": "k", "value": 1, "limit": 2}),
        ("limit_sheets", {"sheets": 2, "limit": 1}),
        ("invalid_column_ref", {"ref": "AAAA1"}),
        ("duplicate_cell_ref", {"row": 1, "col": 2}),
        ("xlsx_unsupported_part", {"part": "p", "reason": "r"}),
        ("computed_result_too_large", {}),
        ("report_too_large", {}),
    ):
        text = error_message(cleaning.TableError("中文", code=code, params=params))
        assert text and all(ord(ch) < 128 for ch in text)
    notice = cleaning.Notice("xlsx_active_content_stripped", "中文", {"parts": ["xl/vbaProject.bin"]})
    warnings = _adapter.render_warnings((notice,))
    assert warnings and "stripped" in warnings[0].lower() and all(ord(ch) < 128 for ch in warnings[0])
    empty_notice = cleaning.Notice("computed_all_empty", "中文", {"name": "b"})
    empty_warnings = _adapter.render_warnings((empty_notice,))
    assert empty_warnings and "empty" in empty_warnings[0].lower()
    assert all(ord(ch) < 128 for ch in empty_warnings[0])
    fallback = error_message(cleaning.TableError("中文", code="unmapped_code", params={}))
    assert "unmapped_code" in fallback and all(ord(ch) < 128 for ch in fallback)
    for code in _adapter._ERROR_MESSAGES:
        text = error_message(cleaning.TableError("中文", code=code, params={}))
        assert text and all(ord(ch) < 128 for ch in text)
