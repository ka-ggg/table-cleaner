"""PR #26 第五轮复审：流式清单/重复语义/rels 校验/分层预算回归。"""

from __future__ import annotations

import io
import zipfile

import cleaning
import pytest
from cleaning import Limits, TableError
from cleaning.xlsx_scan import _scaled_xml_budgets
from openpyxl import Workbook

PLUGIN_LIMITS = Limits.from_env().with_overrides(
    max_upload_bytes=10 * 1024 * 1024,
    max_rows=10_000,
    max_cols=200,
    max_cells=20_000,
    max_xlsx_uncompressed_bytes=16 * 1024 * 1024,
    timeout_seconds=30,
)


def _workbook() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "S"
    sheet.append(["a"])
    sheet.append([1])
    buf = io.BytesIO()
    workbook.save(buf)
    return buf.getvalue()


def _mutate(data: bytes, entry: str, mutate) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        items = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name, content in items:
            target.writestr(name, mutate(content) if name == entry else content)
    return out.getvalue()


def _add(data: bytes, entry: str, content: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        items = [(info.filename, archive.read(info.filename)) for info in archive.infolist()]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name, value in items:
            target.writestr(name, value)
        target.writestr(entry, content)
    return out.getvalue()


def test_manifest_stream_guards_entities_duplicates_and_size() -> None:
    base = _workbook()
    doctype = _mutate(
        base,
        "xl/worksheets/sheet1.xml",
        lambda xml: b'<!DOCTYPE foo [<!ENTITY x "y">]>\n' + xml,
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("doctype.xlsx", doctype, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    def duplicate_override(xml: bytes) -> bytes:
        start = xml.find(b"<Override")
        end = xml.find(b"/>", start) + 2
        return xml.replace(b"</Types>", xml[start:end] + b"</Types>")

    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("dupct.xlsx", _mutate(base, "[Content_Types].xml", duplicate_override))
    assert excinfo.value.code == "xlsx_unsupported_part"

    def duplicate_rel(xml: bytes) -> bytes:
        start = xml.find(b"<Relationship")
        end = xml.find(b"/>", start) + 2
        return xml.replace(b"</Relationships>", xml[start:end] + b"</Relationships>")

    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("duprel.xlsx", _mutate(base, "xl/_rels/workbook.xml.rels", duplicate_rel))
    assert excinfo.value.code == "xlsx_unsupported_part"

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(cleaning, "MAX_MANIFEST_BYTES", 100)
        with pytest.raises(TableError) as excinfo:
            cleaning.load_table("bigct.xlsx", base)
        assert excinfo.value.code == "xlsx_aux_too_large"
    finally:
        monkeypatch.undo()


def test_relationship_type_and_unread_drawing_parts_policy() -> None:
    base = _workbook()
    bad_type = _mutate(
        base,
        "xl/_rels/workbook.xml.rels",
        lambda xml: xml.replace(b"relationships/worksheet", b"relationships/customThing"),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("badtype.xlsx", bad_type)
    assert excinfo.value.code == "xlsx_unsupported_part"

    rels = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" Target="https://example.invalid/" TargetMode="External"/>'
        b'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing" Target="../drawings/x.bin"/>'
        b"</Relationships>"
    )
    with_drawing = _add(_add(base, "xl/worksheets/_rels/sheet1.xml.rels", rels), "xl/drawings/x.bin", b"x")
    loaded = cleaning.load_table("drawbin.xlsx", with_drawing, sheet="S")
    assert loaded.df.shape == (1, 1)


def test_budgets_scale_with_limits_and_selected_sheet_counts_attributes(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin_elements, plugin_attrs, plugin_text, plugin_aux = _scaled_xml_budgets(PLUGIN_LIMITS)
    core_elements, core_attrs, core_text, _ = _scaled_xml_budgets(Limits.from_env())
    assert plugin_elements < core_elements
    assert plugin_attrs < core_attrs
    assert plugin_aux >= 100_000
    assert plugin_text <= Limits.from_env().max_upload_bytes * 2
    assert core_elements >= Limits.from_env().max_cells * 3

    base = _workbook()
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 120)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("attrbytes.xlsx", base)
    assert excinfo.value.code == "xlsx_aux_too_large"
