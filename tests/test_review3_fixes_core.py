"""PR #26 第三轮复审核心回归测试（资源模型/CSV/辅助部件/计算列/边界）。"""

from __future__ import annotations

import io
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning import CleanOptions, ColumnOps, Limits, TableError
from cleaning.io import _estimate_csv_shape
from cleaning.transform import safe_eval
from openpyxl import Workbook

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = PROJECT_ROOT / "scripts" / "sync_dify_plugin_core.py"


def _csv(text: str) -> bytes:
    return text.encode("utf-8-sig")


def _xlsx_bytes(workbook: Workbook) -> bytes:
    buf = io.BytesIO()
    workbook.save(buf)
    return buf.getvalue()


def _mutate_xlsx(data: bytes, entry: str, mutate) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        items = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    found = False
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name, content in items:
            if name == entry:
                found = True
                target.writestr(name, mutate(content))
            else:
                target.writestr(name, content)
        if not found:
            target.writestr(entry, mutate(b""))
    return out.getvalue()


def test_csv_wide_row_is_rejected_before_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _csv("a\n" + ",".join([""] * 2000) + "\n")
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("预检应拦截宽行"))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("wide.csv", data)
    assert excinfo.value.code == "limit_cols"
    assert excinfo.value.params["cols"] > cleaning.Limits.from_env().max_cols

    estimate = _estimate_csv_shape(data, "utf-8-sig", ",", 1, cleaning.Limits.from_env())
    assert estimate is not None and estimate[1] == cleaning.Limits.from_env().max_cols + 1


def test_duplicate_sheet_names_rejected() -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Dup"
    sheet.append(["a"])
    sheet.append([1])
    second = workbook.create_sheet("Second")
    second.append(["b"])
    second.append([2])
    data = _xlsx_bytes(workbook)
    dup = _mutate_xlsx(data, "xl/workbook.xml", lambda xml: xml.replace(b'name="Second"', b'name="Dup"'))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("dup.xlsx", dup)
    assert excinfo.value.code == "duplicate_sheet_names"


def test_aux_parts_and_sheet_count_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "S"
    sheet.append(["a"])
    sheet.append([1])
    data = _xlsx_bytes(workbook)

    monkeypatch.setattr(cleaning, "MAX_AUX_ELEMENTS", 3)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("aux.xlsx", data)
    assert excinfo.value.code == "xlsx_aux_too_large"

    monkeypatch.setattr(cleaning, "MAX_AUX_ELEMENTS", 1_000_000)
    monkeypatch.setattr(cleaning, "MAX_MANIFEST_BYTES", 100)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("aux.xlsx", data)
    assert excinfo.value.code == "xlsx_aux_too_large"

    monkeypatch.setattr(cleaning, "MAX_MANIFEST_BYTES", 8 * 1024 * 1024)
    monkeypatch.setattr(cleaning, "MAX_SHEETS", 1)
    workbook2 = Workbook()
    workbook2.active.title = "A"
    workbook2.active.append(["a"])
    workbook2.active.append([1])
    workbook2.create_sheet("B").append(["b"])
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("many.xlsx", _xlsx_bytes(workbook2))
    assert excinfo.value.code == "limit_sheets"


def test_computed_digits_output_cells_and_export_budget_alignment(monkeypatch: pytest.MonkeyPatch) -> None:
    # 列参与的幂运算结果位数受限：超大结果作为可继续警告跳过
    df = cleaning.make_sample_df()
    report = cleaning.clean_table(
        df,
        CleanOptions(columns=ColumnOps(computed=(("huge", "10**100"),))),
    )
    assert "huge" not in report.df.columns
    assert any("位数" in note for note in report.notes)

    # 产出单元格总数在 clean_bytes 中也受限
    data = _csv("a,b\n1,2\n3,4\n")
    strict = Limits.from_env().with_overrides(max_cells=4)
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes(
            "a.csv",
            data,
            CleanOptions(columns=ColumnOps(computed=(("c", "a+b"),))),
            limits=strict,
        )
    assert excinfo.value.code == "limit_cells"

    # 计算列数值很大时，导出预算按实际字符串化长度计算
    monkeypatch.setattr(cleaning, "MAX_EXPORT_BYTES", 100)
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes(
            "a.csv",
            data,
            CleanOptions(columns=ColumnOps(computed=(("big", "9**90"),))),
            export_format="csv",
        )
    assert excinfo.value.code == "export_too_large"


def test_column_ref_letters_case_and_length_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    base = cleaning.to_xlsx_bytes(pd.DataFrame({"a": [1]}))
    sheet_entry = "xl/worksheets/sheet1.xml"
    monkeypatch.setattr(pd, "ExcelFile", lambda *a, **k: pytest.fail("预检应拦截"))

    long_letters = _mutate_xlsx(base, sheet_entry, lambda xml: xml.replace(b'r="A2"', b'r="AAAA2"'))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("longletters.xlsx", long_letters, sheet="Sheet1")
    assert excinfo.value.code == "invalid_column_ref"

    lower = _mutate_xlsx(base, sheet_entry, lambda xml: xml.replace(b'r="A2"', b'r="b2"'))
    monkeypatch.setattr(cleaning, "MAX_COLS", 1)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("lower.xlsx", lower, sheet="Sheet1")
    assert excinfo.value.code == "limit_cols"
    assert "列数" in str(excinfo.value)


def test_auto_selection_ignores_blank_rows_and_duplicate_cell_rejected() -> None:
    workbook = Workbook()
    blank = workbook.active
    blank.title = "HeaderAndBlank"
    blank.append(["a"])
    blank.append([None])
    blank.append([None])
    data = workbook.create_sheet("Data")
    data.append(["x"])
    data.append([1])
    raw = _xlsx_bytes(workbook)
    loaded = cleaning.load_table("blank.xlsx", raw, allow_empty=True)
    assert loaded.sheet_name == "Data"
    assert loaded.df.shape == (1, 1)

    dup_workbook = Workbook()
    sheet = dup_workbook.active
    sheet.title = "S"
    sheet.append(["a"])
    sheet.append([1])
    raw_dup = _xlsx_bytes(dup_workbook)
    dup_cell = _mutate_xlsx(
        raw_dup,
        "xl/worksheets/sheet1.xml",
        lambda xml: xml.replace(b"</row>", b'<c r="B2"><v>1</v></c><c r="B2"><v>2</v></c></row>', 1),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("dupcell.xlsx", dup_cell, sheet="S")
    assert excinfo.value.code == "duplicate_cell_ref"


def test_inspect_timeout_is_checked_at_end(monkeypatch: pytest.MonkeyPatch) -> None:
    original = cleaning.service.find_suspicious

    def slow(df):
        time.sleep(0.25)
        return original(df)

    monkeypatch.setattr(cleaning.service, "find_suspicious", slow)
    with pytest.raises(TableError) as excinfo:
        cleaning.inspect_bytes("a.csv", _csv("a\n1\n"), timeout=0.1)
    assert excinfo.value.code == "timeout"


def test_to_csv_bytes_with_duplicate_column_names_does_not_typeerror() -> None:
    frame = pd.DataFrame([["=1+1", 2]], columns=["a", "a"])
    content = cleaning.to_csv_bytes(frame, neutralize_formulas="quote")
    assert content.decode("utf-8-sig").splitlines()[0] == "a,a"
    assert "'=1+1" in content.decode("utf-8-sig")


def test_formula_charset_handles_vertical_tab_ideographic_space_and_nul() -> None:
    for value in ("\v=1+1", "\f@cmd", "\u3000=1+1", "\x00+cmd"):
        assert cleaning._looks_like_formula(value), repr(value)
    frame = pd.DataFrame({"a": ["\v=1+1", "\u3000@cmd"]})
    shielded = cleaning.shield_csv_formulas(frame, "quote")
    assert shielded["a"].tolist() == ["'\v=1+1", "'\u3000@cmd"]


def test_looks_like_formula_long_leading_prefix_is_linear() -> None:
    """回归：32767 字符前缀下旧实现逐字符切片是 O(n²)（200 次约 3.4s），改索引扫描后应远低于 1s。"""
    long_formula = " " * 32_765 + "=1"
    started = time.perf_counter()
    for _ in range(200):
        assert cleaning._looks_like_formula(long_formula)
    assert time.perf_counter() - started < 1.0
    # 空白/不可见/控制字符交替前缀仍与旧逐字符口径一致
    assert cleaning._looks_like_formula("\u200b \t\u3000=1+1")
    assert cleaning._looks_like_formula(" \x00+cmd")
    assert not cleaning._looks_like_formula("\u200b \t-5")
    assert not cleaning._looks_like_formula("\u200b \x00")


def test_computed_alias_does_not_collide_with_real_column_names() -> None:
    frame = pd.DataFrame({"_列0": [10], "金额": [2]})
    result = safe_eval("[金额] + _列0", frame)
    assert result.tolist() == [12]
    result2 = safe_eval("[金额] * [金额]", frame)
    assert result2.tolist() == [4]


def test_duplicate_rename_source_warns_and_keeps_first() -> None:
    result = cleaning.clean_bytes(
        "a.csv",
        _csv("a,b\n1,2\n"),
        CleanOptions(columns=ColumnOps(rename=(("a", "x"), ("a", "y")))),
    )
    row_columns = cleaning.load_table("out.csv", result.data).df.columns
    assert list(row_columns) == ["x", "b"]
    notices = [m for m in result.notice_items if m.code == "rename_duplicate_source"]
    assert notices and notices[0].params["old"] == "a"


def test_sync_script_rejects_symlink_source(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    (real / "x.py").write_text("x = 1\n", encoding="utf-8")
    link = tmp_path / "src_link"
    link.symlink_to(real, target_is_directory=True)
    dest = tmp_path / "cleaning"
    result = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--source", str(link), "--dest", str(dest)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert not dest.exists()


def test_new_default_limits_are_asserted() -> None:
    limits = cleaning.Limits.from_env()
    assert limits.max_upload_bytes == 10 * 1024 * 1024
    assert limits.max_rows == 500_000
    assert limits.max_cols == 1_000
    assert limits.max_cells == 2_000_000
    assert limits.max_xlsx_uncompressed_bytes == 200 * 1024 * 1024
    assert limits.timeout_seconds == 60
    assert cleaning.MAX_CELL_CHARS == 32_767
    assert cleaning.MAX_EXPANDED_BYTES == 32 * 1024 * 1024
    assert cleaning.MAX_EXPORT_BYTES == 50 * 1024 * 1024
    assert cleaning.MAX_SHEETS == 256
    assert cleaning.MAX_AUX_ELEMENTS == 100_000
    assert cleaning.MAX_AUX_TEXT_BYTES == 16 * 1024 * 1024
    assert _estimate_csv_shape(_csv("a\n1\n"), "utf-8-sig", ",", 1, limits) == (1, 1)
