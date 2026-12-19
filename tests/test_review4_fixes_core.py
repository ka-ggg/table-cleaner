"""PR #26 第四轮复审：部件清单对齐与聚合预算/计算列边界回归。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning import CleanOptions, ColumnOps, Limits, TableError
from cleaning.transform import safe_eval
from openpyxl import Workbook

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _csv(text: str) -> bytes:
    return text.encode("utf-8-sig")


def _xlsx_bytes(workbook: Workbook) -> bytes:
    buf = io.BytesIO()
    workbook.save(buf)
    return buf.getvalue()


def _mutate_xlsx(data: bytes, entry: str, mutate) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        items = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name, content in items:
            target.writestr(name, mutate(content) if name == entry else content)
    return out.getvalue()


def _workbook() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "S"
    sheet.append(["a"])
    sheet.append([1])
    second = workbook.create_sheet("Data")
    second.append(["b"])
    second.append([2])
    return _xlsx_bytes(workbook)


def test_relocated_worksheet_or_workbook_part_is_rejected() -> None:
    data = _workbook()
    relocated = _mutate_xlsx(
        data,
        "[Content_Types].xml",
        lambda xml: xml.replace(b"/xl/worksheets/sheet1.xml", b"/custom/sheet1.xml"),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("reloc.xlsx", relocated)
    assert excinfo.value.code == "xlsx_unsupported_part"

    moved = _mutate_xlsx(
        data,
        "[Content_Types].xml",
        lambda xml: xml.replace(b"/xl/workbook.xml", b"/custom/workbook.xml"),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("reloc2.xlsx", moved)
    assert excinfo.value.code == "xlsx_unsupported_part"


def test_aggregate_xml_budget_and_aux_parts_cover_all_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _workbook()
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 10)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("agg.xlsx", data)
    assert excinfo.value.code == "xlsx_aux_too_large"

    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 500_000)
    monkeypatch.setattr(cleaning, "MAX_ZIP_ENTRIES", 3)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("entries.xlsx", data)
    assert excinfo.value.code == "xlsx_aux_too_large"


def test_cross_row_duplicate_coordinate_and_casefold_sheet_names(monkeypatch: pytest.MonkeyPatch) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Dup"
    sheet.append(["a"])
    sheet.append([1])
    second = workbook.create_sheet("Other")
    second.append(["b"])
    second.append([2])
    raw = _mutate_xlsx(
        _xlsx_bytes(workbook), "xl/workbook.xml", lambda xml: xml.replace(b'name="Other"', b'name="DUP"', 1)
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("dupcase.xlsx", raw)
    assert excinfo.value.code == "duplicate_sheet_names"

    base = _workbook()
    moved = _mutate_xlsx(base, "xl/worksheets/sheet1.xml", lambda xml: xml.replace(b'r="A2"', b'r="A1"'))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("xrow.xlsx", moved, sheet="S")
    assert excinfo.value.code == "duplicate_cell_ref"


def test_computed_intermediate_width_and_incremental_shape_limits() -> None:
    with pytest.raises(TableError) as excinfo:
        safe_eval("10**1000 * 10**1000", pd.DataFrame({"a": [1]}))
    assert excinfo.value.code == "computed_result_too_large"

    data = _csv("a,b\n1,2\n")
    strict = Limits.from_env().with_overrides(max_cells=3)
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes(
            "a.csv",
            data,
            CleanOptions(columns=ColumnOps(computed=(("c", "a+b"), ("d", "a*b")))),
            limits=strict,
        )
    assert excinfo.value.code == "limit_cells"


def test_removed_sample_values_are_truncated_and_new_defaults_exact() -> None:
    result = cleaning.clean_bytes(
        "a.csv",
        _csv("a,tag\n" + "1," + "x" * 300 + "\n" + "1," + "x" * 300 + "\n"),
        CleanOptions(dedupe_on=("a",)),
        sample=5,
    )
    assert len(result.removed_sample) == 1
    tag = result.removed_sample[0]["values"]["tag"]
    assert isinstance(tag, str) and len(tag) <= 203 and tag.endswith("...")

    assert cleaning.MAX_ZIP_ENTRIES == 256
    assert cleaning.MAX_XML_ELEMENTS == 8_000_000
    assert cleaning.MAX_XML_ATTRIBUTES == 16_000_000
    assert cleaning.MAX_XML_TEXT_BYTES == 32 * 1024 * 1024
    assert cleaning.MAX_AUX_ELEMENTS == 100_000
    assert cleaning.MAX_AUX_TEXT_BYTES == 16 * 1024 * 1024
    assert cleaning.MAX_MANIFEST_BYTES == 8 * 1024 * 1024
    assert cleaning.MAX_SHEETS == 256
