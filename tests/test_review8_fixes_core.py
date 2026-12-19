"""PR #26 第八轮复审：净化 zip 架构、命名部件剥离、大文本 RSS 与文档口径。"""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning import Limits, TableError
from cleaning.xlsx_scan import prepare_xlsx_read
from openpyxl import Workbook

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_LIMITS = Limits.from_env().with_overrides(
    max_upload_bytes=10 * 1024 * 1024,
    max_rows=10_000,
    max_cols=200,
    max_cells=20_000,
    max_xlsx_uncompressed_bytes=16 * 1024 * 1024,
    timeout_seconds=30,
)
CT = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    b'<Default Extension="xml" ContentType="application/xml"/>'
    b'<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    b'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    b"</Types>"
)
ROOT_RELS = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    b"</Relationships>"
)
WB_XML = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    b'<sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>'
)
WB_RELS = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
    b"</Relationships>"
)
SHEET_XML = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
    b'<row r="1"><c r="A1" t="inlineStr"><is><t>a</t></is></c></row>'
    b'<row r="2"><c r="A2"><v>1</v></c></row>'
    b"</sheetData></worksheet>"
)


def _pack(entries: list[tuple[str, bytes]]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return out.getvalue()


def _minimal(extra: list[tuple[str, bytes]] | None = None, **overrides: bytes) -> bytes:
    parts = {
        "[Content_Types].xml": overrides.get("ct", CT),
        "_rels/.rels": overrides.get("root_rels", ROOT_RELS),
        "xl/workbook.xml": overrides.get("wb", WB_XML),
        "xl/_rels/workbook.xml.rels": overrides.get("wb_rels", WB_RELS),
        "xl/worksheets/sheet1.xml": overrides.get("sheet", SHEET_XML),
    }
    return _pack(list(parts.items()) + (extra or []))


def test_sanitized_zip_contains_only_whitelist_and_selected_sheet() -> None:
    workbook = Workbook()
    first = workbook.active
    first.title = "Data & 1"
    first.append(["a", "b"])
    first.append([1, "x"])
    first.merge_cells("A3:B3")
    first["A1"].value = "=1+1"
    second = workbook.create_sheet("Other")
    second.append(["c"])
    second.append([2])
    buf = io.BytesIO()
    workbook.save(buf)
    prepared = prepare_xlsx_read(buf.getvalue(), sheet="Data & 1", limits=PLUGIN_LIMITS)
    names = set(zipfile.ZipFile(io.BytesIO(prepared.data)).namelist())
    assert names <= {
        "[Content_Types].xml",
        "_rels/.rels",
        "xl/workbook.xml",
        "xl/_rels/workbook.xml.rels",
        "xl/worksheets/sheet1.xml",
        "xl/styles.xml",
    }
    assert "xl/worksheets/sheet1.xml" in names
    with zipfile.ZipFile(io.BytesIO(prepared.data)) as archive:
        workbook_xml = archive.read("xl/workbook.xml")
        sheet_xml = archive.read("xl/worksheets/sheet1.xml")
    assert b"Data &amp; 1" in workbook_xml and b"Other" not in workbook_xml
    assert b"mergeCell" in sheet_xml
    assert b"<f" not in sheet_xml  # 公式剥离，只留缓存值/值
    assert b":is" in sheet_xml or b"<is" in sheet_xml


def test_large_unread_named_parts_are_stripped_fast() -> None:
    bomb = b"<root>" + b"<a/>" * 120_000 + b"</root>"
    entity = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE cp:coreProperties [<!ENTITY x "boom">]>'
        b'<cp:coreProperties xmlns:cp="urn:cp"><cp:x>&x;</cp:x></cp:coreProperties>'
    )
    data = _minimal(
        extra=[
            ("docProps/core.xml", entity),
            ("docProps/custom.xml", bomb),
            ("xl/chartsheets/sheet1.xml", bomb),
            ("xl/drawings/drawing1.xml", bomb),
            ("xl/charts/chart1.xml", bomb),
        ]
    )
    started = time.monotonic()
    loaded = cleaning.load_table("named.xlsx", data, limits=PLUGIN_LIMITS, sheet="S")
    assert loaded.df.shape == (1, 1)
    assert time.monotonic() - started < 5


def test_unreferenced_880k_shared_strings_are_not_parsed() -> None:
    shared = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + b"<si><t>x</t></si>" * 880_000
        + b"</sst>"
    )
    data = _minimal(extra=[("xl/sharedStrings.xml", shared)])
    started = time.monotonic()
    loaded = cleaning.load_table("sst.xlsx", data, limits=PLUGIN_LIMITS, sheet="S")
    assert loaded.df.shape == (1, 1)
    assert time.monotonic() - started < 10


def test_active_content_is_stripped_from_sanitized_zip() -> None:
    base = _minimal()
    data = _pack(
        zipfile.ZipFile(io.BytesIO(base)).infolist()
        and [
            (name, zipfile.ZipFile(io.BytesIO(base)).read(name))
            for name in zipfile.ZipFile(io.BytesIO(base)).namelist()
        ]
        + [
            ("xl/vbaProject.bin", b"vba"),
            ("xl/activeX/activeX1.xml", b"<ax/>"),
            ("xl/embeddings/oleObject1.bin", b"ole"),
            ("xl/ctrlProps/ctrlProp1.xml", b"<cp/>"),
        ]
    )
    prepared = prepare_xlsx_read(data, sheet="S", limits=PLUGIN_LIMITS)
    assert len(prepared.stripped_active) == 4
    names = set(zipfile.ZipFile(io.BytesIO(prepared.data)).namelist())
    assert not any("vba" in name.lower() or "activex" in name.lower() or "embeddings" in name.lower() for name in names)


def test_preload_budget_rejects_before_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pd, "ExcelFile", lambda *a, **k: pytest.fail("预算拦截应早于 pandas/openpyxl"))
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 5)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("over.xlsx", _minimal(), sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"


def test_docs_limits_and_active_policy_align_with_code() -> None:
    readme = (PROJECT_ROOT / "dify-plugin" / "README.md").read_text()
    privacy = (PROJECT_ROOT / "dify-plugin" / "PRIVACY.md").read_text()
    zh = (PROJECT_ROOT / "dify-plugin" / "readme" / "README_zh_Hans.md").read_text()
    yaml = (PROJECT_ROOT / "dify-plugin" / "tools" / "inspect_table.yaml").read_text()
    assert "report output <= 512 KB" in readme
    assert "report output up to 512 KB" in privacy
    assert "报告输出 ≤ 512 KB" in zh
    assert "report output <= 512 KB" in yaml
    assert "VBA" in readme and "ActiveX" in readme
    assert "VBA" in privacy and "ActiveX" in privacy
    assert "VBA" in zh and "ActiveX" in zh
    assert "xlsx_active_content" in readme


def test_manifest_element_budget_rejects_before_loading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleaning, "MAX_MANIFEST_ELEMENTS", 5)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("manifest.xlsx", _minimal(), sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"


def test_named_legal_parts_load_without_parsing_them() -> None:
    from openpyxl.chart import BarChart, Reference
    from openpyxl.comments import Comment

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["a", "b"])
    sheet.append([1, "x"])
    sheet["A2"].comment = Comment("note", "author")
    sheet["A2"].hyperlink = "https://example.invalid/"
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=1, min_row=1, max_row=2), titles_from_data=True)
    sheet.add_chart(chart, "D2")
    second = workbook.create_sheet("Other")
    second.append(["c"])
    second.append([2])
    buf = io.BytesIO()
    workbook.save(buf)
    loaded = cleaning.load_table("legal_named.xlsx", buf.getvalue(), limits=PLUGIN_LIMITS)
    assert loaded.sheet_name == "Data"
    assert loaded.df.shape == (1, 2)
    assert "a" in loaded.df.columns and "b" in loaded.df.columns
