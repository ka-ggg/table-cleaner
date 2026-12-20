"""PR #26 第九轮复审：流式字段/共享串放大/xmlns URI/图关系/三套预算文档回归。"""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning import Limits, TableError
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


def test_csv_empty_wide_row_guard_stops_early(monkeypatch: pytest.MonkeyPatch) -> None:
    data = b"a\n" + b"," * 500_000 + b"\n"
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("流式字段预检应拦截空宽行"))
    started = time.monotonic()
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("wide.csv", data)
    assert excinfo.value.code == "limit_cols"
    assert excinfo.value.params["cols"] == cleaning.Limits.from_env().max_cols + 1
    assert time.monotonic() - started < 2


def test_shared_string_amplification_over_upload_limit_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    # 20k cells x 600 chars = 12MB expansion > 10MB upload-aligned expansion budget
    shared = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + b"<si><t>"
        + b"x" * 600
        + b"</t></si>" * 1
        + b"</sst>"
    )
    # one long shared string referenced by 20k cells
    cols = 200
    rows = 100
    col_letters = []
    for c in range(cols):
        n = c + 1
        name = ""
        while n:
            n, rem = divmod(n - 1, 26)
            name = chr(65 + rem) + name
        col_letters.append(name)
    row_xml = []
    for r in range(1, rows + 1):
        row_xml.append(
            f'<row r="{r}">' + "".join(f'<c r="{col_letters[c]}{r}" t="s"><v>0</v></c>' for c in range(cols)) + "</row>"
        )
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        + "".join(row_xml).encode()
        + b"</sheetData></worksheet>"
    )
    ct = CT.replace(
        b"</Types>",
        b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
    )
    wb_rels = WB_RELS.replace(
        b"</Relationships>",
        b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>',
    )
    data = _minimal(ct=ct, wb_rels=wb_rels, sheet=sheet, extra=[("xl/sharedStrings.xml", shared)])
    monkeypatch.setattr(pd, "ExcelFile", lambda *a, **k: pytest.fail("放大预算应在进入 pandas 前拦截"))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("amp.xlsx", data, limits=PLUGIN_LIMITS, sheet="S")
    assert excinfo.value.code == "limit_expanded_bytes"


def test_xmlns_uri_and_tag_name_amplification_rejected() -> None:
    uri = b"http://example.invalid/" + b"a" * 10_000
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1"><v>1</v></c></row></sheetData>'
        b'<foo xmlns:x="' + uri + b'"/></worksheet>'
    )
    started = time.monotonic()
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("xmlns.xlsx", _minimal(sheet=sheet), limits=PLUGIN_LIMITS, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    assert time.monotonic() - started < 2

    long_name = b"n" * 200
    long_sheet = SHEET_XML.replace(b"</sheetData>", (b"<" + long_name + b" />") * 10 + b"</sheetData>")
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 500)
        with pytest.raises(TableError) as excinfo:
            cleaning.load_table("tagname.xlsx", _minimal(sheet=long_sheet), sheet="S")
        assert excinfo.value.code == "xlsx_aux_too_large"
    finally:
        monkeypatch.undo()


def test_chartsheet_drawing_chart_renamed_rels_are_ignored() -> None:
    from openpyxl.chart import BarChart

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["a"])
    sheet.append([1])
    chartsheet = workbook.create_chartsheet("ChartPage")
    chartsheet.add_chart(BarChart())
    buf = io.BytesIO()
    workbook.save(buf)
    raw_entries = []
    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as archive:
        for info in archive.infolist():
            content = archive.read(info.filename)
            if info.filename == "xl/chartsheets/_rels/sheet1.xml.rels":
                content = content.replace(b"relationships/drawing", b"relationships/customThing").replace(
                    b"/xl/drawings/drawing1.xml", b"/custom/big.bin"
                )
            raw_entries.append((info.filename, content))
    raw_entries.append(("custom/big.bin", b"<root>" + b"<a/>" * 100_000 + b"</root>"))
    data = _pack(raw_entries)
    loaded = cleaning.load_table("chart.xlsx", data, limits=PLUGIN_LIMITS)
    assert loaded.sheet_name == "Data"
    prepared = cleaning.xlsx_scan.prepare_xlsx_read(data, sheet="Data", limits=PLUGIN_LIMITS)
    names = set(zipfile.ZipFile(io.BytesIO(prepared.data)).namelist())
    assert not any("chart" in n or "drawing" in n for n in names)


def test_computed_all_empty_emits_warning() -> None:
    frame = pd.DataFrame({"a": ["x", "y"]})
    report = cleaning.clean_table(
        frame,
        cleaning.CleanOptions(columns=cleaning.ColumnOps(computed=(("b", "a + 1"),))),
    )
    assert "b" in report.df.columns
    assert any(note.code == "computed_all_empty" for note in report.notice_items)


def test_docs_three_budget_truths_soft_timeout_and_ctrlprops() -> None:
    readme = (PROJECT_ROOT / "dify-plugin" / "README.md").read_text()
    privacy = (PROJECT_ROOT / "dify-plugin" / "PRIVACY.md").read_text()
    zh = (PROJECT_ROOT / "dify-plugin" / "readme" / "README_zh_Hans.md").read_text()
    yaml = (PROJECT_ROOT / "dify-plugin" / "tools" / "inspect_table.yaml").read_text()
    api = (PROJECT_ROOT / "API.md").read_text()
    for text in (readme, privacy, zh, yaml, api):
        assert "ctrlProps" in text or "ctrlprops" in text.lower()
    for text in (readme, privacy, zh, yaml):
        assert "soft" in text.lower() or "软" in text
        assert "500,000" in text or "500000" in text or "500k" in text
        assert "160,000" in text or "160000" in text
    assert "Core defaults" in api or "核心默认" in api
    assert "Plugin overrides" in api or "插件覆盖" in api
