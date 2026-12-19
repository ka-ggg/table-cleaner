"""PR #26 第七轮复审：全部件预算/清单与共享串预算/ActiveX 策略/RSS 顶格校准。"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning import Limits, TableError
from cleaning.xlsx_scan import _SafeStream

PROJECT_ROOT = Path(__file__).resolve().parent.parent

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
PLUGIN_LIMITS = Limits.from_env().with_overrides(
    max_upload_bytes=10 * 1024 * 1024,
    max_rows=10_000,
    max_cols=200,
    max_cells=20_000,
    max_xlsx_uncompressed_bytes=16 * 1024 * 1024,
    timeout_seconds=30,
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


def _entries(data: bytes) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return [(info.filename, archive.read(info.filename)) for info in archive.infolist()]


def _bomb(elements: int = 80_000) -> bytes:
    return b"<root>" + b"<a/>" * elements + b"</root>"


def test_named_xml_parts_are_scanned_by_package_budget() -> None:
    for part in (
        "docProps/core.xml",
        "docProps/custom.xml",
        "xl/chartsheets/sheet1.xml",
        "xl/drawings/drawing1.xml",
        "xl/charts/chart1.xml",
    ):
        data = _minimal(extra=[(part, _bomb())])
        with pytest.raises(TableError) as excinfo:
            cleaning.load_table("named.xlsx", data, limits=PLUGIN_LIMITS, sheet="S")
        assert excinfo.value.code == "xlsx_aux_too_large"
        assert excinfo.value.params.get("part") == "package"


def test_manifest_and_shared_strings_have_element_budgets() -> None:
    overrides = b"".join(
        b'<Override PartName="/x' + str(i).encode() + b'" ContentType="application/xml"/>' for i in range(100_005)
    )
    big_ct = CT.replace(b"</Types>", overrides + b"</Types>")
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("bigct.xlsx", _minimal(ct=big_ct), limits=PLUGIN_LIMITS, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"

    shared = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + b"<si><t>x</t></si>" * 200_000
        + b"</sst>"
    )
    ct = CT.replace(
        b"</Types>",
        b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
    )
    wb_rels = WB_RELS.replace(
        b"</Relationships>",
        b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>',
    )
    shared_data = _minimal(ct=ct, wb_rels=wb_rels, extra=[("xl/sharedStrings.xml", shared)])
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("bigsst.xlsx", shared_data, limits=PLUGIN_LIMITS, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"


def test_active_content_is_rejected_with_documented_error_code() -> None:
    base = _minimal()
    for name in (
        "xl/vbaProject.bin",
        "xl/activeX/activeX1.xml",
        "xl/embeddings/oleObject1.bin",
        "xl/ctrlProps/ctrlProp1.xml",
    ):
        data = _pack(_entries(base) + [(name, b"x")])
        with pytest.raises(TableError) as excinfo:
            cleaning.load_table("active.xlsx", data)
        assert excinfo.value.code == "xlsx_active_content"

    macro_ct = CT.replace(
        b"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
        b"application/vnd.ms-excel.sheet.macroEnabled.main+xml",
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("macro.xlsx", _minimal(ct=macro_ct))
    assert excinfo.value.code == "xlsx_active_content"


def test_unselected_worksheet_content_is_only_package_level() -> None:
    huge_sheet = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + b"<a/>" * 80_000
        + b"</worksheet>"
    )
    ct = CT.replace(
        b"</Types>",
        b'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
    )
    wb = WB_XML.replace(
        b"</sheets>",
        b'<sheet name="Huge" sheetId="2" r:id="rId2"/></sheets>',
    )
    wb_rels = WB_RELS.replace(
        b"</Relationships>",
        b'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>',
    )
    data = _minimal(ct=ct, wb=wb, wb_rels=wb_rels, extra=[("xl/worksheets/sheet2.xml", huge_sheet)])
    loaded = cleaning.load_table("uns.xlsx", data, limits=PLUGIN_LIMITS, sheet="S")
    assert loaded.df.shape == (1, 1)


def test_zwsp_idempotent_and_quote_bytes_excludes_delimiters() -> None:
    frame = pd.DataFrame({"a": ["=1+1", "@cmd"]})
    once = cleaning.shield_csv_formulas(frame, "zwsp")
    twice = cleaning.shield_csv_formulas(once, "zwsp")
    assert once["a"].tolist() == ["\u200b=1+1", "\u200b@cmd"]
    assert twice["a"].tolist() == once["a"].tolist()
    quote_once = cleaning.shield_csv_formulas(frame, "quote")
    quote_twice = cleaning.shield_csv_formulas(quote_once, "quote")
    assert quote_twice["a"].tolist() == quote_once["a"].tolist()

    quoted = b"<a x=\"12345\" y='12345'></a>"
    stream = _SafeStream(io.BytesIO(quoted), "p", max_tag_bytes=None, max_quote_bytes=10)
    while stream.read():
        pass
    with pytest.raises(TableError):
        stream = _SafeStream(io.BytesIO(quoted), "p", max_tag_bytes=None, max_quote_bytes=9)
        while stream.read():
            pass


def test_manifest_env_legacy_and_defaults() -> None:
    assert cleaning.MAX_MANIFEST_ELEMENTS == 100_000
    assert cleaning.MAX_SHARED_STRINGS_ELEMENTS == 500_000
    env = dict(os.environ)
    env["TABLE_CLEANER_MAX_MANIFEST_KB"] = "1024"
    result = subprocess.run(
        [sys.executable, "-c", "import cleaning.limits as l; print(l.MAX_MANIFEST_BYTES)"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert int(result.stdout.strip()) == 1024 * 1024
