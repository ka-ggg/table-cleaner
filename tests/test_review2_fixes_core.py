"""PR #26 全套复审（第 2 轮）核心回归测试。"""

from __future__ import annotations

import io
import pickle
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning import CleanOptions, ColumnOps, TableError
from cleaning.transform import parse_names, parse_pairs
from openpyxl import Workbook

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SYNC_SCRIPT = PROJECT_ROOT / "scripts" / "sync_dify_plugin_core.py"


def _csv(text: str) -> bytes:
    return text.encode("utf-8-sig")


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


def test_removed_sample_uses_column_lineage_for_drop_and_rename() -> None:
    data = _csv("secret,public,tag\nSECRET_VALUE,PUBLIC_VALUE,x\nSECRET_VALUE,PUBLIC_VALUE,x\nOTHER_SECRET,PUBLIC2,y\n")
    dropped_then_computed = cleaning.clean_bytes(
        "a.csv",
        data,
        CleanOptions(
            drop_duplicates=True,
            columns=ColumnOps(drop=("secret",), computed=(("secret", "1"),)),
        ),
        sample=5,
    )
    assert "SECRET_VALUE" not in str(dropped_then_computed.removed_sample)
    assert "OTHER_SECRET" not in str(dropped_then_computed.removed_sample)

    renamed = cleaning.clean_bytes(
        "a.csv",
        data,
        CleanOptions(
            drop_duplicates=True,
            columns=ColumnOps(drop=("secret",), rename=(("public", "secret"),)),
        ),
        sample=5,
    )
    assert "SECRET_VALUE" not in str(renamed.removed_sample)
    assert "OTHER_SECRET" not in str(renamed.removed_sample)
    # 存活的 public 列改名成 secret，其原值本身就在输出里，允许保留在样例
    assert renamed.removed_sample[0]["values"]["secret"] == "PUBLIC_VALUE"


def test_auto_sheet_selection_prefers_data_sheet_over_header_only() -> None:
    buffer = io.BytesIO()
    workbook = Workbook()
    header_only = workbook.active
    header_only.title = "HeaderOnly"
    header_only.append(["a", "b"])
    data_sheet = workbook.create_sheet("Data")
    data_sheet.append(["x", "y"])
    data_sheet.append([1, 2])
    workbook.save(buffer)

    loaded = cleaning.load_table("book.xlsx", buffer.getvalue(), allow_empty=True)
    assert loaded.sheet_name == "Data"
    assert loaded.df.shape == (1, 2)

    only_header = Workbook()
    sheet = only_header.active
    sheet.title = "OnlyHeader"
    sheet.append(["a", "b"])
    out = io.BytesIO()
    only_header.save(out)
    empty = cleaning.load_table("only.xlsx", out.getvalue(), allow_empty=True)
    assert empty.sheet_name == "OnlyHeader"
    assert empty.df.shape == (0, 2)


def test_long_headers_are_rejected_not_truncated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleaning, "MAX_CELL_CHARS", 10)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("long-header.csv", _csv("x" * 20 + ",b\n1,2\n"))
    assert excinfo.value.code == "header_too_large"

    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes(
            "a.csv",
            _csv("a,b\n1,2\n"),
            CleanOptions(columns=ColumnOps(rename=(("a", "y" * 20),))),
            export_format="xlsx",
        )
    assert excinfo.value.code == "header_too_large"

    with pytest.raises(TableError) as excinfo:
        cleaning.to_xlsx_bytes(pd.DataFrame({"z" * 20: [1]}))
    assert excinfo.value.code == "header_too_large"


def test_sheet_preflight_is_scoped_and_unused_shared_string_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleaning, "MAX_CELL_CHARS", 10)
    workbook = Workbook()
    bad = workbook.active
    bad.title = "BadSheet"
    bad.append(["a"])
    bad.append(["x" * 20])
    good = workbook.create_sheet("GoodSheet")
    good.append(["c"])
    good.append([1])
    buffer = io.BytesIO()
    workbook.save(buffer)
    data = buffer.getvalue()

    explicit = cleaning.load_table("book.xlsx", data, sheet="GoodSheet")
    assert explicit.df.shape == (1, 1)
    default = cleaning.load_table("book.xlsx", data)
    assert default.sheet_name == "GoodSheet"
    assert any("BadSheet" in note and "跳过" in note for note in default.notes)

    # 未引用的 sharedString 超长不应让正常表打不开
    def add_unused(xml: bytes) -> bytes:
        if not xml:
            return (
                b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b"<si><t>" + b"u" * 50 + b"</t></si></sst>"
            )
        return xml.replace(b"</sst>", b"<si><t>" + b"u" * 50 + b"</t></si></sst>")

    shared = _mutate_xlsx(data, "xl/sharedStrings.xml", add_unused)
    loaded = cleaning.load_table("book.xlsx", shared, sheet="GoodSheet")
    assert loaded.df.shape == (1, 1)


def test_preflight_row_span_cell_elements_and_shared_string_expansion(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pd, "ExcelFile", lambda *a, **k: pytest.fail("预检应拦截，不应进入解析"))
    base = cleaning.to_xlsx_bytes(pd.DataFrame({"a": ["1"]}))
    sheet_entry = "xl/worksheets/sheet1.xml"

    def sparse_row(xml: bytes) -> bytes:
        return xml.replace(b'<row r="2"', b'<row r="10000000"').replace(b'r="A2"', b'r="A10000000"')

    monkeypatch.setattr(cleaning, "MAX_ROWS", 10)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("sparse.xlsx", _mutate_xlsx(base, sheet_entry, sparse_row), sheet="Sheet1")
    assert excinfo.value.code == "limit_row_span"

    monkeypatch.setattr(cleaning, "MAX_ROWS", 500_000)
    monkeypatch.setattr(cleaning, "MAX_CELLS", 3)

    def duplicated_cells(xml: bytes) -> bytes:
        extra = b"".join(f'<c r="{col}1"><v>1</v></c>'.encode() for col in ("B", "C", "D", "E"))
        return xml.replace(b"</row>", extra + b"</row>", 1)

    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("cells.xlsx", _mutate_xlsx(base, sheet_entry, duplicated_cells), sheet="Sheet1")
    assert excinfo.value.code == "limit_cells"

    monkeypatch.setattr(cleaning, "MAX_CELLS", 1_000_000)
    monkeypatch.setattr(cleaning, "MAX_EXPANDED_BYTES", 30)
    shared_xlsx = _mutate_xlsx(
        base,
        "xl/sharedStrings.xml",
        lambda xml: (
            b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="3" uniqueCount="1">'
            + b"<si><t>"
            + b"z" * 60
            + b"</t></si></sst>"
        ),
    )
    shared_xlsx = _mutate_xlsx(
        shared_xlsx,
        sheet_entry,
        lambda xml: re.sub(
            rb'<c r="A2"[^>]*>.*?</c>',
            b'<c r="A2" t="s"><v>0</v></c>',
            xml,
            count=1,
            flags=re.DOTALL,
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("shared.xlsx", shared_xlsx, sheet="Sheet1")
    assert excinfo.value.code == "limit_expanded_bytes"


def test_export_budget_blocks_oversized_export(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleaning, "MAX_EXPORT_BYTES", 5)
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes("a.csv", _csv("a\nlong-value\n"), CleanOptions(), export_format="csv")
    assert excinfo.value.code == "export_too_large"
    with pytest.raises(TableError) as excinfo:
        cleaning.to_xlsx_bytes(pd.DataFrame({"a": ["long-value"]}))
    assert excinfo.value.code == "export_too_large"


def test_parse_names_and_pairs_keep_fullwidth_equals_in_names() -> None:
    assert parse_names("a＝b\nab\n") == ("a＝b", "ab")
    assert parse_pairs("a＝b=new\nplain＝target") == (("a＝b", "new"), ("plain", "target"))


def test_sync_script_rejects_dest_inside_source_and_symlink_parent(tmp_path: Path) -> None:
    source = tmp_path / "cleaning"
    source.mkdir()
    (source / "x.py").write_text("x = 1\n", encoding="utf-8")
    inside = source / "nested" / "cleaning"
    result = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--source", str(source), "--dest", str(inside)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert not inside.exists()

    real_parent = tmp_path / "real_parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link_parent"
    link_parent.symlink_to(real_parent, target_is_directory=True)
    via_link = link_parent / "cleaning"
    linked = subprocess.run(
        [sys.executable, str(SYNC_SCRIPT), "--source", str(source), "--dest", str(via_link)],
        capture_output=True,
        text=True,
    )
    assert linked.returncode != 0
    assert not (real_parent / "cleaning").exists()


def test_loaded_table_and_clean_report_keep_namedtuple_interface() -> None:
    loaded = cleaning.load_table("a.csv", _csv("a,b\n1,2\n"))
    assert loaded._fields == ("df", "notes", "sheet_name", "sheet_names")
    assert loaded._asdict()["sheet_name"] is None
    replaced = loaded._replace(sheet_name="X")
    assert replaced.sheet_name == "X" and hasattr(replaced, "notice_items")
    assert pickle.loads(pickle.dumps(loaded)).notes == []

    report = cleaning.clean_report(cleaning.make_sample_df(), drop_duplicates=True, sample=2)
    assert report._fields == ("df", "steps", "removed", "notes")
    assert report._asdict()["steps"] == {"删除完全重复的行": 1}
    assert report._replace(notes=("x",)).notes == ("x",)
    assert report.step_items == (("drop_duplicates", 1),)
