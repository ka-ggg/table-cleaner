"""PR #26 第六轮复审：合法部件放行、压缩/编码/深度/属性洪泛守卫与 RSS 校准。"""

from __future__ import annotations

import io
import platform
import subprocess
import sys
import zipfile
from pathlib import Path

import cleaning
import pytest
from cleaning import TableError
from openpyxl import Workbook

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _workbook() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "S"
    sheet.append(["a"])
    sheet.append([1])
    buf = io.BytesIO()
    workbook.save(buf)
    return buf.getvalue()


def _entries(data: bytes) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return [(info.filename, archive.read(info.filename)) for info in archive.infolist()]


def _rebuild(data: bytes, mutate=None, extra=None, compression=zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression) as target:
        for name, content in _entries(data):
            target.writestr(name, mutate(name, content) if mutate else content)
        for name, content in (extra or {}).items():
            target.writestr(name, content)
    return out.getvalue()


def test_external_hyperlinks_and_unread_unknown_parts_are_allowed() -> None:
    rels = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
        b'Target="https://example.invalid/" TargetMode="External"/>'
        b'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/x.bin"/>'
        b"</Relationships>"
    )
    custom_rels = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" Type="urn:example:richData" Target="https://example.invalid/rich" TargetMode="External"/>'
        b"</Relationships>"
    )
    extra = {
        "xl/worksheets/_rels/sheet1.xml.rels": rels,
        "xl/drawings/x.bin": b"not xml",
        "customXml/item1.xml": b"<root/>",
        "customXml/_rels/item1.xml.rels": custom_rels,
    }
    data = _rebuild(_workbook(), extra=extra)
    loaded = cleaning.load_table("legit.xlsx", data, sheet="S")
    assert loaded.df.shape == (1, 1)


def test_non_deflate_compression_and_utf16_and_dtd_are_rejected() -> None:
    base = _workbook()
    compressed = _rebuild(base, compression=zipfile.ZIP_LZMA)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("lzma.xlsx", compressed)
    assert excinfo.value.code == "xlsx_unsupported_part"

    utf16 = _rebuild(
        base,
        mutate=lambda name, content: (
            content.decode("utf-8").replace('encoding="UTF-8"', 'encoding="UTF-16"').encode("utf-16")
            if name == "xl/worksheets/sheet1.xml"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("utf16.xlsx", utf16, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    dtd = _rebuild(
        base,
        mutate=lambda name, content: (
            b'<!DOCTYPE x [<!ENTITY a "b">]>' + content if name == "xl/worksheets/sheet1.xml" else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("dtd.xlsx", dtd, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"


def test_depth_and_single_element_attribute_flood_rejected_before_tree() -> None:
    base = _workbook()
    nested = b"<a>" * 100 + b"</a>" * 100
    deep = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b"</worksheet>", nested + b"</worksheet>")
            if name == "xl/worksheets/sheet1.xml"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("deep.xlsx", deep, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"

    flood = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b"</worksheet>", b'<foo attr="' + b"x" * 200_000 + b'"/></worksheet>')
            if name == "xl/worksheets/sheet1.xml"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("flood.xlsx", flood, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"


def test_unused_shared_strings_do_not_aggregate_into_selected_budget() -> None:
    base = _workbook()
    shared = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="120000" uniqueCount="120000">'
        + b"<si><t>x</t></si>" * 120_000
        + b"</sst>"
    )
    ct = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(
                b"</Types>",
                b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/></Types>',
            )
            if name == "[Content_Types].xml"
            else content
        ),
        extra={"xl/sharedStrings.xml": shared},
    )
    rels = _rebuild(
        ct,
        mutate=lambda name, content: (
            content.replace(
                b"</Relationships>",
                b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/></Relationships>',
            )
            if name == "xl/_rels/workbook.xml.rels"
            else content
        ),
    )
    loaded = cleaning.load_table("unused_sst.xlsx", rels, sheet="S")
    assert loaded.df.shape == (1, 1)


@pytest.mark.skipif(platform.system() != "Linux", reason="RSS calibration uses Linux VmHWM KB")
def test_plugin_legal_max_rss_is_under_256mb() -> None:
    script = r"""
import io, zipfile, cleaning
from cleaning import CleanOptions, Limits
lim = Limits.from_env().with_overrides(max_upload_bytes=10*1024*1024, max_rows=10000, max_cols=200, max_cells=20000, max_xlsx_uncompressed_bytes=16*1024*1024, timeout_seconds=30)
rows, cols = 100, 200
cells = rows * cols
shared_entries = []
for i in range(cells):
    s = "x" * 516 + f"{i:04d}"
    shared_entries.append(f'<si><t xml:space="preserve">{s}</t></si>')
shared = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' + "".join(shared_entries) + '</sst>').encode()
col_letters = []
for c in range(cols):
    n = c + 1
    name = ""
    while n:
        n, rem = divmod(n - 1, 26)
        name = chr(65 + rem) + name
    col_letters.append(name)
rows_xml = []
idx = 0
for r in range(1, rows + 1):
    cells_xml = []
    for c in range(cols):
        cells_xml.append(f'<c r="{col_letters[c]}{r}" t="s"><v>{idx}</v></c>')
        idx += 1
    rows_xml.append(f'<row r="{r}">' + "".join(cells_xml) + "</row>")
sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
         '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
         + "".join(rows_xml) + '</sheetData></worksheet>').encode()
ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
      '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
      '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
      '<Default Extension="xml" ContentType="application/xml"/>'
      '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
      '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
      '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
      '</Types>').encode()
root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
             '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
             '</Relationships>').encode()
wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
      '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
      '<sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>').encode()
wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
           '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
           '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
           '</Relationships>').encode()
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("[Content_Types].xml", ct)
    z.writestr("_rels/.rels", root_rels)
    z.writestr("xl/workbook.xml", wb)
    z.writestr("xl/_rels/workbook.xml.rels", wb_rels)
    z.writestr("xl/worksheets/sheet1.xml", sheet)
    z.writestr("xl/sharedStrings.xml", shared)
data = buf.getvalue()
assert 10 * 1024 * 1024 < len(shared) + len(sheet) < 16 * 1024 * 1024
r = cleaning.clean_bytes("top.xlsx", data, CleanOptions(), limits=lim)
assert len(r.data) > 10_000_000
hwm = next(line for line in open("/proc/self/status") if line.startswith("VmHWM:"))
print(int(hwm.split()[1]))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=90,
        check=True,
    )
    rss_kb = int(result.stdout.strip().splitlines()[-1])
    assert rss_kb < 256 * 1024
