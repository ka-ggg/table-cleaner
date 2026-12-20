"""PR #26 多棱镜审查阻塞项的回归测试（核心侧）。"""

from __future__ import annotations

import io
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning import CleanOptions, ColumnOps, TableError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = PROJECT_ROOT / "scripts" / "sync_dify_plugin_core.py"


def _csv(text: str) -> bytes:
    return text.encode("utf-8-sig")


def _xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, rows in sheets.items():
            frame = pd.DataFrame(rows[1:], columns=rows[0]) if rows else pd.DataFrame()
            frame.to_excel(writer, sheet_name=name, index=False)
    return buffer.getvalue()


def _xlsx_with_no_r_workbook() -> bytes:
    source = _xlsx({"S": [["a", "b"], ["1", "2"]]})
    entry = "xl/worksheets/sheet1.xml"
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        xml = archive.read(entry)
        others = [(item.filename, archive.read(item.filename)) for item in archive.infolist() if item.filename != entry]
    xml = re.sub(rb'(<c)\s+r="[A-Z]+\d+"', rb"\1", xml)
    row2 = re.search(rb'<row r="2"[^>]*>.*?</row>', xml, re.DOTALL)
    assert row2 is not None
    many_cells = b'<row r="2">' + b"<c><v>1</v></c>" * 5 + b"</row>"
    xml = xml[: row2.start()] + many_cells + xml[row2.end() :]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in others:
            target.writestr(name, data)
        target.writestr(entry, xml)
    return out.getvalue()


def test_header_only_files_require_allow_empty_and_work_when_allowed() -> None:
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("header.csv", _csv("a,b\n"))
    assert excinfo.value.code == "no_data_rows"

    loaded = cleaning.load_table("header.csv", _csv("a,b\n"), allow_empty=True)
    assert loaded.df.shape == (0, 2)
    assert list(loaded.df.columns) == ["a", "b"]

    xlsx = _xlsx({"Only": [["a", "b"]]})
    with pytest.raises(TableError):
        cleaning.load_table("header.xlsx", xlsx)
    loaded_xlsx = cleaning.load_table("header.xlsx", xlsx, allow_empty=True)
    assert loaded_xlsx.df.shape == (0, 2)

    result = cleaning.clean_bytes("header.csv", _csv("a,b\n"), CleanOptions(), allow_empty=True)
    assert result.rows_before == 0 and result.rows_after == 0
    inspected = cleaning.inspect_bytes("cleaned.csv", result.data, allow_empty=True)
    assert inspected.rows == 0 and inspected.columns == ("a", "b")


def test_drop_all_columns_raises_clear_error() -> None:
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes(
            "a.csv",
            _csv("a,b\n1,2\n"),
            CleanOptions(columns=ColumnOps(drop=("a", "b"))),
        )
    assert excinfo.value.code == "no_columns_after_clean"


def test_duplicate_rename_target_raises_clear_error() -> None:
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes(
            "a.csv",
            _csv("a,b\n1,2\n"),
            CleanOptions(columns=ColumnOps(rename=(("a", "x"), ("b", "x")))),
            export_format="xlsx",
        )
    error = excinfo.value
    assert error.code == "duplicate_rename_target"
    assert error.params["target"] == "x"
    assert set(error.params["columns"]) == {"a", "b"}


def test_removed_sample_drops_deleted_columns_and_maps_renames() -> None:
    data = _csv(
        "id,secret,amount,note\n"
        "A1,TOP_SECRET_DROP,10,x\n"
        "A1,TOP_SECRET_DROP,10,x\n"
        "A2,TOP_SECRET_DROP,20,x\n"
        "A3,TOP_SECRET_DROP,30,\n"
    )
    options = CleanOptions(
        drop_duplicates=True,
        drop_missing_in=("note",),
        columns=ColumnOps(drop=("secret",), rename=(("id", "ID"),), to_number=("amount",)),
    )
    result = cleaning.clean_bytes("a.csv", data, options, sample=5)
    assert result.removed_sample
    for item in result.removed_sample:
        assert "secret" not in item["values"]
        assert "ID" in item["values"]
        assert "TOP_SECRET_DROP" not in str(item)


def test_conversion_notice_does_not_expose_original_values() -> None:
    result = cleaning.clean_bytes(
        "a.csv",
        _csv("amount\nBAD_CELL_VALUE\n10\n"),
        CleanOptions(columns=ColumnOps(to_number=("amount",))),
    )
    notices = [n for n in result.notice_items if n.code == "conversion_failed"]
    assert notices
    assert "BAD_CELL_VALUE" not in str(notices[0].params)
    assert "BAD_CELL_VALUE" in result.notes[0]  # 中文原文保持兼容


def test_xlsx_preflight_counts_cells_without_r_attribute(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _xlsx_with_no_r_workbook()
    monkeypatch.setattr(cleaning, "MAX_COLS", 2)
    monkeypatch.setattr(pd, "ExcelFile", lambda *a, **k: pytest.fail("预检应拦截，不应进入解析"))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("no-r.xlsx", data)
    assert excinfo.value.code == "all_sheets_over_limit"
    assert "列数" in str(excinfo.value)


def test_cell_length_limit_rejects_xlsx_csv_and_xlsx_export(monkeypatch: pytest.MonkeyPatch) -> None:
    xlsx = _xlsx({"S": [["a"], ["x" * 20]]})
    monkeypatch.setattr(cleaning, "MAX_CELL_CHARS", 10)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("long-cell.xlsx", xlsx, sheet="S")
    assert excinfo.value.code == "cell_too_large"
    assert excinfo.value.params["limit"] == 10

    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("long-cell.csv", _csv("a\n" + "x" * 20 + "\n"))
    assert excinfo.value.code == "cell_too_large"

    with pytest.raises(TableError) as excinfo:
        cleaning.to_xlsx_bytes(pd.DataFrame({"a": ["x" * 20]}))
    assert excinfo.value.code == "cell_too_large"


def test_clean_bytes_uses_single_total_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[cleaning.Deadline] = []
    original = cleaning.Deadline

    def tracking_deadline(seconds: float | None = None) -> cleaning.Deadline:
        item = original(seconds)
        created.append(item)
        return item

    monkeypatch.setattr(cleaning.service, "Deadline", tracking_deadline)
    cleaning.clean_bytes("a.csv", _csv("a\n1\n"), CleanOptions(), timeout=5)
    assert len(created) == 1


def test_clean_bytes_timeout_code_is_total_timeout() -> None:
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes("a.csv", _csv("a\n1\n"), CleanOptions(), timeout=1e-9)
    assert excinfo.value.code == "timeout"


def test_namedtuple_unpacking_stays_compatible() -> None:
    loaded = cleaning.load_table("a.csv", _csv("a,b\n1,2\n"))
    df, notes, sheet_name, sheet_names = loaded
    assert df.shape == (1, 2) and notes == [] and sheet_name is None and sheet_names == ()
    assert loaded.notice_items == ()
    assert len(loaded) == 4

    report = cleaning.clean_report(cleaning.make_sample_df(), drop_duplicates=True)
    frame, steps, removed, report_notes = report
    assert len(frame) > 0 and steps == {"删除完全重复的行": 1} and len(removed) == 0 and report_notes == ()
    assert report.step_items == (("drop_duplicates", 1),)
    assert len(report) == 4


def test_sync_script_refuses_unsafe_destination(tmp_path: Path) -> None:
    keep = tmp_path / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--dest", str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert keep.read_text(encoding="utf-8") == "keep"

    target = tmp_path / "real"
    target.mkdir()
    (target / "x.py").write_text("x = 1\n", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    linked = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--dest", str(link)],
        capture_output=True,
        text=True,
    )
    assert linked.returncode != 0
    assert (target / "x.py").is_file()
