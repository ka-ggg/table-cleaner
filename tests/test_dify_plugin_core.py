"""M1 Dify 插件所需的核心最小扩展：sheet/sample 参数、结构化 notices 与稳定错误 code。"""

from __future__ import annotations

import io
import subprocess
import sys
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning import CleanOptions, ColumnOps, Limits, Notice, TableError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = PROJECT_ROOT / "scripts" / "sync_dify_plugin_core.py"


def _csv(text: str, encoding: str = "utf-8-sig") -> bytes:
    return text.encode(encoding)


def _xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, rows in sheets.items():
            frame = pd.DataFrame(rows[1:], columns=rows[0]) if rows else pd.DataFrame()
            frame.to_excel(writer, sheet_name=name, index=False)
    return buffer.getvalue()


def _code(notices: tuple[Notice, ...] | list[Notice]) -> list[str]:
    return [notice.code for notice in notices]


def test_public_exports_include_structured_types_and_maps() -> None:
    assert cleaning.Notice is Notice
    assert cleaning.ISSUE_KEYS[cleaning.SPACE_ISSUE] == "leading_trailing_spaces"
    assert cleaning.ISSUE_KEYS[cleaning.FORMULA_ISSUE] == "formula_like"
    assert cleaning.STEP_KEYS["删除完全重复的行"] == "drop_duplicates"
    assert cleaning.STEP_KEYS["按指定列去重"] == "dedupe_on_columns"
    assert cleaning.STEP_KEYS["删除指定列中有空值的行"] == "drop_missing_in_columns"
    for name in ("Notice", "STEP_KEYS", "ISSUE_KEYS"):
        assert name in cleaning.__all__


def test_table_error_keeps_legacy_constructor_and_exposes_code_params() -> None:
    legacy = TableError("旧文案")
    assert str(legacy) == "旧文案"
    assert legacy.code == "error"
    assert legacy.params == {}

    coded = TableError("新文案", code="limit_rows", params={"rows": 5, "limit": 3})
    assert str(coded) == "新文案"
    assert coded.code == "limit_rows"
    assert coded.params == {"rows": 5, "limit": 3}


def test_load_table_error_codes_cover_core_failures() -> None:
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("a.txt", b"x")
    assert excinfo.value.code == "unsupported_file_type"

    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("a.csv", b"")
    assert excinfo.value.code == "empty_file"

    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("a.xlsx", b"not a zip")
    assert excinfo.value.code == "xlsx_corrupt"

    xlsx = _xlsx({"Only": [["a"], ["1"]]})
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("a.xlsx", xlsx, sheet="Missing")
    assert excinfo.value.code == "sheet_not_found"
    assert excinfo.value.params["sheet"] == "Missing"
    assert excinfo.value.params["available"] == ["Only"]

    lim = Limits.from_env().with_overrides(max_rows=1)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("a.csv", _csv("a\n1\n2\n"), limits=lim)
    assert excinfo.value.code == "limit_rows"
    assert excinfo.value.params["rows"] == 2
    assert excinfo.value.params["limit"] == 1

    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes("a.csv", _csv("a\n1\n"), CleanOptions(), export_format="pdf")
    assert excinfo.value.code == "invalid_export_format"
    assert excinfo.value.params["export_format"] == "pdf"


def test_deadline_error_has_timeout_code() -> None:
    deadline = cleaning.Deadline(0.000001)
    deadline.started -= 1
    with pytest.raises(TableError) as excinfo:
        deadline.check("读取 CSV")
    assert excinfo.value.code == "timeout"
    assert excinfo.value.params["seconds"] == pytest.approx(0.000001)


def test_inspect_bytes_supports_sheet_and_exposes_load_notices() -> None:
    data = _xlsx(
        {
            "First": [["a"], ["1"]],
            "Second": [["x", "y"], ["1", "2"], ["1", "2"]],
        }
    )
    default = cleaning.inspect_bytes("book.xlsx", data)
    assert default.sheet_name == "First"
    assert default.columns == ("a",)
    assert "xlsx_single_sheet" in _code(default.load_notice_items)

    second = cleaning.inspect_bytes("book.xlsx", data, sheet="Second")
    assert second.sheet_name == "Second"
    assert second.columns == ("x", "y")
    assert second.rows == 2
    assert second.duplicate_rows == 1
    assert any(n.code == "xlsx_single_sheet" and n.params["read"] == "Second" for n in second.load_notice_items)
    assert isinstance(second.load_notes, tuple)
    assert all(isinstance(note, str) for note in second.load_notes)


def test_inspect_bytes_emits_structured_warnings_for_encoding_and_headers() -> None:
    gbk = cleaning.inspect_bytes("gbk.csv", _csv("名称,值\n甲,1\n", encoding="gbk"))
    codes = _code(gbk.load_notice_items)
    assert "csv_encoding_fallback" in codes
    assert any("GB18030" in note for note in gbk.load_notes)

    blank = cleaning.inspect_bytes("blank.csv", _csv("a,,a\n1,2,3\n"))
    blank_notices = {notice.code: notice for notice in blank.load_notice_items}
    assert "headers_auto_named" in blank_notices
    assert blank_notices["headers_auto_named"].params["names"] == [f"列{2}"]
    assert blank.columns == ("a", "列2", "a.1")

    from cleaning.io import _normalize_headers_detailed

    out, header_notices = _normalize_headers_detailed(pd.DataFrame([[1, 2]], columns=["a", "a"]))
    assert list(out.columns) == ["a", "a_2"]
    assert [n.code for n in header_notices] == ["headers_deduplicated"]
    assert header_notices[0].params["renamed"] == [{"from": "a", "to": "a_2"}]


def test_xlsx_merged_cells_and_header_row_notices_are_structured() -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["title"])
    sheet.append(["a", "b"])
    sheet.append([1, 2])
    sheet.merge_cells("A3:B3")
    buffer = io.BytesIO()
    workbook.save(buffer)

    result = cleaning.inspect_bytes("merged.xlsx", buffer.getvalue(), header_row=2)
    notices = {notice.code: notice for notice in result.load_notice_items}
    assert notices["header_row_ignored"].params["header_row"] == 2
    assert notices["xlsx_merged_cells"].params["count"] == 1
    assert result.sheet_name == "Data"


def test_clean_bytes_supports_sheet_and_sample_and_returns_structured_fields() -> None:
    data = _xlsx(
        {
            "First": [["a"], ["9"]],
            "Second": [["x", "y"], ["1", "2"], ["1", "2"], ["1", "3"], ["1", "2"]],
        }
    )
    options = CleanOptions(
        drop_duplicates=True,
        columns=ColumnOps(rename=(("x", "X"), ("missing", "M")), drop=("missing",)),
    )
    result = cleaning.clean_bytes(
        "book.xlsx",
        data,
        options,
        sheet="Second",
        export_format="xlsx",
        sample=1,
    )
    assert result.sheet_name == "Second"
    assert result.export_format == "xlsx"
    assert result.rows_before == 4
    assert result.rows_after == 2
    assert result.step_items == (("drop_duplicates", 2),)
    assert _code(result.load_notice_items) == ["xlsx_single_sheet"]
    assert _code(result.notice_items) == ["column_missing_drop", "column_missing_rename"]
    assert len(result.removed_sample) == 1
    removed = result.removed_sample[0]
    assert removed["reason"] == "drop_duplicates"
    assert removed["row_number"] == 2
    assert removed["values"] == {"X": "1", "y": "2"}
    assert isinstance(result.notes, tuple)
    assert "# 清洗报告" in result.report_text


def test_clean_bytes_defaults_stay_backward_compatible() -> None:
    data = _csv("a,b\n1,2\n")
    result = cleaning.clean_bytes("plain.csv", data, CleanOptions())
    assert result.source == "plain.csv"
    assert result.filename.startswith("清洗后_")
    assert result.rows_before == 1 and result.rows_after == 1
    assert result.steps == {}
    assert result.step_items == ()
    assert result.notice_items == ()
    assert result.load_notice_items == ()
    assert result.removed_sample == ()
    assert result.sheet_name is None
    assert result.report_text.startswith("# 清洗报告")


def test_clean_bytes_emits_stable_warning_codes_for_row_and_column_rules() -> None:
    data = _csv("a,b,c,d\n1,1000,2024-05-01,x\n2,oops,bad-date,y\n2,20,2024-05-03,z\n")
    options = CleanOptions(
        drop_duplicates=True,
        dedupe_on=("missing_a",),
        drop_missing_in=("missing_b",),
        columns=ColumnOps(
            drop=("missing_drop",),
            to_number=("b",),
            to_date=("c",),
            rename=(("a", "A"), ("b", "a"), ("missing_rename", "N")),
            computed=(
                ("dup", "b*2"),
                ("dup", "b*3"),
                ("bad", "missing_col*2"),
                ("ratio", "b/0"),
                ("broken", "1/0"),
            ),
            order=("missing_order",),
        ),
    )
    result = cleaning.clean_bytes("warn.csv", data, options)
    by_code = {notice.code: notice for notice in result.notice_items if notice.code != "computed_failed"}
    assert "column_missing_dedupe" in by_code
    assert by_code["column_missing_dedupe"].params["columns"] == ["missing_a"]
    assert "column_missing_drop_missing" in by_code
    assert by_code["column_missing_drop_missing"].params["columns"] == ["missing_b"]
    assert by_code["column_missing_drop"].params["columns"] == ["missing_drop"]
    assert by_code["column_missing_rename"].params["column"] == "missing_rename"
    assert by_code["rename_conflict"].params == {"old": "b", "new": "a"}
    assert by_code["column_missing_order"].params["columns"] == ["missing_order"]
    conversions = [notice for notice in result.notice_items if notice.code == "conversion_failed"]
    assert {n.params["target"] for n in conversions} == {"number", "date"}
    assert all(n.params["failed"] == 1 for n in conversions)
    assert "computed_skipped_duplicate_name" in by_code
    assert by_code["computed_skipped_duplicate_name"].params["name"] == "dup"
    assert any(
        notice.code == "computed_failed" and notice.params["error_code"] == "computed_unknown_column"
        for notice in result.notice_items
    )
    assert any(
        notice.code == "computed_failed" and notice.params["error_code"] == "computed_evaluation_error"
        for notice in result.notice_items
    )
    assert by_code["computed_infinite_values"].params == {"name": "ratio", "count": 2}
    assert result.rows_after == 3
    assert any("没转成功" in note for note in result.notes)


def test_polars_engine_constructors_still_work_with_new_clean_report_fields() -> None:
    report = cleaning.clean_report(pd.DataFrame({"a": [1, 1]}), drop_duplicates=True, sample=5)
    assert report.step_items == (("drop_duplicates", 1),)
    assert report.notice_items == ()


def test_sync_script_copies_runtime_files_only_and_checks_consistency(tmp_path: Path) -> None:
    assert SYNC_SCRIPT.is_file(), "缺少核心同步脚本 scripts/sync_dify_plugin_core.py"
    dest = tmp_path / "cleaning"
    sync = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--source", str(PROJECT_ROOT / "cleaning"), "--dest", str(dest)],
        capture_output=True,
        text=True,
    )
    assert sync.returncode == 0, sync.stdout + sync.stderr

    source_files = {
        path.relative_to(PROJECT_ROOT / "cleaning").as_posix()
        for path in (PROJECT_ROOT / "cleaning").rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and (path.suffix == ".py" or path.suffix == ".json")
    }
    dest_files = {path.relative_to(dest).as_posix() for path in dest.rglob("*") if path.is_file()}
    assert dest_files == source_files - {"engine/polars_engine.py"}
    assert all(not name.startswith("test_") for name in dest_files)
    assert "schema/pipeline-v1.json" in dest_files
    assert "engine/polars_engine.py" not in dest_files
    for relative in dest_files:
        if relative.endswith(".py"):
            text = (dest / relative).read_text(encoding="utf-8")
            for forbidden in (
                "import streamlit",
                "from streamlit",
                "import PIL",
                "from PIL",
                "import polars",
                "from polars",
            ):
                assert forbidden not in text, f"{relative} contains forbidden dependency: {forbidden}"

    check = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--check", "--source", str(PROJECT_ROOT / "cleaning"), "--dest", str(dest)],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stdout + check.stderr

    (dest / "stale_extra.py").write_text("x = 1\n", encoding="utf-8")
    stale = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--check", "--source", str(PROJECT_ROOT / "cleaning"), "--dest", str(dest)],
        capture_output=True,
        text=True,
    )
    assert stale.returncode != 0

    (dest / "stale_extra.py").unlink()
    target = dest / "errors.py"
    target.write_text(target.read_text(encoding="utf-8") + "\n# drift\n", encoding="utf-8")
    drift = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--check", "--source", str(PROJECT_ROOT / "cleaning"), "--dest", str(dest)],
        capture_output=True,
        text=True,
    )
    assert drift.returncode != 0
