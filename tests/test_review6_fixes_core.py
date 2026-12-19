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


@pytest.mark.skipif(platform.system() != "Linux", reason="RSS calibration uses Linux ru_maxrss KB")
def test_plugin_legal_max_rss_is_under_256mb(tmp_path: Path) -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "S"
    sheet.append([f"c{i}" for i in range(100)])
    for r in range(199):
        sheet.append([f"r{r}c{c}" for c in range(100)])
    path = tmp_path / "max.xlsx"
    workbook.save(path)
    script = (
        "import sys, cleaning\n"
        "from cleaning import Limits\n"
        "lim = Limits.from_env().with_overrides(max_upload_bytes=10*1024*1024, max_rows=10000, max_cols=200, max_cells=20000, max_xlsx_uncompressed_bytes=16*1024*1024, timeout_seconds=30)\n"
        "data = open(sys.argv[1], 'rb').read()\n"
        "r = cleaning.load_table('max.xlsx', data, limits=lim)\n"
        "assert r.df.shape == (199, 100)\n"
        "hwm = next(line for line in open('/proc/self/status') if line.startswith('VmHWM:'))\n"
        "print(int(hwm.split()[1]))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    rss_kb = int(result.stdout.strip().splitlines()[-1])
    assert rss_kb < 256 * 1024
