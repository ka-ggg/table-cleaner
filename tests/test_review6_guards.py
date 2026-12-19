"""第六轮补充行为守卫测试：边界/异常路径/未覆盖分支（配合变异清零）。"""

from __future__ import annotations

import io
import zipfile

import cleaning
import pytest
from cleaning import Limits, TableError
from cleaning.xlsx_scan import _iter_xml, _SafeStream, _scaled_xml_budgets
from openpyxl import Workbook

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


def _minimal(
    *,
    ct: bytes = CT,
    root_rels: bytes = ROOT_RELS,
    wb: bytes = WB_XML,
    wb_rels: bytes = WB_RELS,
    sheet: bytes = SHEET_XML,
    extra: list[tuple[str, bytes]] | None = None,
) -> bytes:
    entries = [
        ("[Content_Types].xml", ct),
        ("_rels/.rels", root_rels),
        ("xl/workbook.xml", wb),
        ("xl/_rels/workbook.xml.rels", wb_rels),
        ("xl/worksheets/sheet1.xml", sheet),
    ]
    entries.extend(extra or [])
    return _pack(entries)


def _normal_workbook() -> bytes:
    wb = Workbook()
    sheet = wb.active
    sheet.title = "S"
    sheet.append(["a"])
    sheet.append([1])
    buf = io.BytesIO()
    wb.save(buf)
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


def test_zip_entry_path_duplicates_methods_and_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _normal_workbook()
    stored = _rebuild(base, compression=zipfile.ZIP_STORED)
    assert cleaning.load_table("stored.xlsx", stored, sheet="S").df.shape == (1, 1)

    bzip2 = _rebuild(base, compression=zipfile.ZIP_BZIP2)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("bzip2.xlsx", bzip2)
    assert excinfo.value.code == "xlsx_unsupported_part"

    for bad_name in ("/abs.xml", "xl\\bad.xml", "xl/../evil.xml"):
        data = _pack(_entries(base) + [(bad_name, b"<x/>")])
        with pytest.raises(TableError) as excinfo:
            cleaning.load_table("badpath.xlsx", data)
        assert excinfo.value.code == "xlsx_unsupported_part"

    dup = _pack(_entries(base) + [("xl/workbook.xml", WB_XML)])
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("dupentry.xlsx", dup)
    assert excinfo.value.code == "xlsx_unsupported_part"

    count = len(_entries(base))
    monkeypatch.setattr(cleaning, "MAX_ZIP_ENTRIES", count)
    assert cleaning.load_table("exact.xlsx", base, sheet="S").df.shape == (1, 1)
    monkeypatch.setattr(cleaning, "MAX_ZIP_ENTRIES", count - 1)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("over.xlsx", base, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_ZIP_ENTRIES", 256)

    actual = sum(len(content) for _, content in _entries(base))
    tiny = Limits.from_env().with_overrides(max_xlsx_uncompressed_bytes=actual - 1)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("uncompressed.xlsx", base, limits=tiny, sheet="S")
    assert excinfo.value.code in ("xlsx_aux_too_large", "xlsx_uncompressed_too_large")


def test_path_relocation_branches_for_styles_shared_theme_rels_and_sheet_ids() -> None:
    base = _normal_workbook()

    def replace_ct(old: bytes, new: bytes) -> bytes:
        return _rebuild(
            base,
            mutate=lambda name, content: content.replace(old, new) if name == "[Content_Types].xml" else content,
        )

    for old, new in (
        (b"/xl/sharedStrings.xml", b"/custom/shared.xml"),
        (b"/xl/styles.xml", b"/custom/styles.xml"),
        (b"/xl/theme/theme1.xml", b"/custom/theme.xml"),
    ):
        # only test when the original override exists in this workbook; otherwise inject one
        ct = dict(_entries(base))["[Content_Types].xml"]
        if old in ct:
            broken = replace_ct(old, new)
        else:
            ctype = {
                b"/xl/sharedStrings.xml": b"application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml",
                b"/xl/styles.xml": b"application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml",
                b"/xl/theme/theme1.xml": b"application/vnd.openxmlformats-officedocument.theme+xml",
            }[old]
            override = b'<Override PartName="' + new + b'" ContentType="' + ctype + b'"/>'
            broken = _rebuild(
                base,
                mutate=lambda name, content, override=override: (
                    content.replace(b"</Types>", override + b"</Types>") if name == "[Content_Types].xml" else content
                ),
            )
        with pytest.raises(TableError) as excinfo:
            cleaning.load_table("reloc.xlsx", broken, sheet="S")
        assert excinfo.value.code == "xlsx_unsupported_part"

    root_reloc = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b'Target="xl/workbook.xml"', b'Target="custom/workbook.xml"')
            if name == "_rels/.rels"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("rootrel.xlsx", root_reloc, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    ext_root = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(
                b'Target="xl/workbook.xml"', b'Target="https://example.invalid/workbook" TargetMode="External"'
            )
            if name == "_rels/.rels"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("rootrelext.xlsx", ext_root, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    # styles/sharedStrings/theme canonical rel targets
    sheet_rel_broken = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b"worksheets/sheet1.xml", b"custom/sheet1.xml")
            if name == "xl/_rels/workbook.xml.rels"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("wbrel.xlsx", sheet_rel_broken, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    bad_rid = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b'r:id="rId1"', b'r:id="rId404"') if name == "xl/workbook.xml" else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("rid.xlsx", bad_rid, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    wrong_rid = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b"/worksheet", b"/styles") if name == "xl/_rels/workbook.xml.rels" else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("wrongrid.xlsx", wrong_rid, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"


def test_encoding_declarations_bom_and_nul_bytes() -> None:
    base = _minimal()
    for replacement in (b'encoding="UTF-16"', b"encoding='GBK'", b"encoding='utf16'"):
        data = _rebuild(
            base,
            mutate=lambda name, content, replacement=replacement: (
                content.replace(b'encoding="UTF-8"', replacement) if name == "xl/worksheets/sheet1.xml" else content
            ),
        )
        with pytest.raises(TableError) as excinfo:
            cleaning.load_table("enc.xlsx", data, sheet="S")
        assert excinfo.value.code == "xlsx_unsupported_part"

    single_quote = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b'encoding="UTF-8"', b"encoding='UTF-8'") if name == "xl/worksheets/sheet1.xml" else content
        ),
    )
    assert cleaning.load_table("singlequote.xlsx", single_quote, sheet="S").df.shape == (1, 1)

    utf8_bom = _rebuild(
        base,
        mutate=lambda name, content: b"\xef\xbb\xbf" + content if name == "xl/worksheets/sheet1.xml" else content,
    )
    assert cleaning.load_table("bom.xlsx", utf8_bom, sheet="S").df.shape == (1, 1)

    nul = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b"</worksheet>", b"<!--" + b"x" * 2000 + b"--><foo>\x00</foo></worksheet>")
            if name == "xl/worksheets/sheet1.xml"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("nul.xlsx", nul, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"


def test_package_budget_branches_with_minimal_workbook(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _minimal()
    assert cleaning.load_table("min.xlsx", base, sheet="S").df.shape == (1, 1)

    # total elements branch
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 3)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("el.xlsx", base, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 8_000_000)

    # total attributes branch
    monkeypatch.setattr(cleaning, "MAX_XML_ATTRIBUTES", 1)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("at.xlsx", base, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_XML_ATTRIBUTES", 16_000_000)

    # per-part aux elements branch
    monkeypatch.setattr(cleaning, "MAX_AUX_ELEMENTS", 2)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("auxel.xlsx", base, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_AUX_ELEMENTS", 100_000)

    # attribute key/value byte branch (small values so quote guard cannot be the trigger)
    long_name = b"k" * 500
    wb_long_attr = WB_XML.replace(b"<workbook ", b"<workbook " + long_name + b'="1" ')
    attr_text = _minimal(wb=wb_long_attr)
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 300)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("attrtext.xlsx", attr_text, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 32 * 1024 * 1024)

    # text content branch (attrs under budget, text over)
    wb_text = WB_XML.replace(b"</workbook>", b"<foo>" + b"t" * 2000 + b"</foo></workbook>")
    text_data = _minimal(wb=wb_text)
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 1000)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("bodytext.xlsx", text_data, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"


def test_manifest_cap_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _minimal()
    ct_len = len(CT)
    monkeypatch.setattr(cleaning, "MAX_MANIFEST_BYTES", ct_len - 1)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("ctcap.xlsx", base, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_MANIFEST_BYTES", ct_len)
    assert cleaning.load_table("ctok.xlsx", base, sheet="S").df.shape == (1, 1)


def test_selected_sheet_element_attribute_text_and_depth_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _minimal()
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 5)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("sheetel.xlsx", base, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 8_000_000)

    monkeypatch.setattr(cleaning, "MAX_XML_ATTRIBUTES", 2)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("sheetattr.xlsx", base, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_XML_ATTRIBUTES", 16_000_000)

    long_attr = b"a" * 1000 + b'="1"'
    sheet = SHEET_XML.replace(
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ' + long_attr + b">",
    )
    text_data = _minimal(sheet=sheet)
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 500)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("sheettext.xlsx", text_data, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 32 * 1024 * 1024)

    nested = b"<a>" * 70 + b"</a>" * 70
    deep_sheet = SHEET_XML.replace(b"</worksheet>", nested + b"</worksheet>")
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("deep2.xlsx", _minimal(sheet=deep_sheet), sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"

    ok_nested = b"<a>" * 60 + b"</a>" * 60
    ok_sheet = SHEET_XML.replace(b"</worksheet>", ok_nested + b"</worksheet>")
    loaded = cleaning.load_table("deepok.xlsx", _minimal(sheet=ok_sheet), sheet="S")
    assert loaded.df.shape == (1, 1)


def test_safe_stream_boundaries_and_split_dtd_and_quotes() -> None:
    class Chunks:
        def __init__(self, data: bytes, size: int = 8) -> None:
            self.data = data
            self.size = size
            self.pos = 0

        def read(self, n: int = -1) -> bytes:
            if n < 0 or n > self.size:
                n = self.size
            chunk = self.data[self.pos : self.pos + n]
            self.pos += len(chunk)
            return chunk

        def close(self) -> None:
            pass

    def drain(stream: _SafeStream) -> bytes:
        chunks = []
        while True:
            piece = stream.read()
            if not piece:
                break
            chunks.append(piece)
        return b"".join(chunks)

    # exact max_bytes passes, one byte more fails
    safe = _SafeStream(Chunks(b"abcd"), "p", max_bytes=4, max_tag_bytes=None)
    assert drain(safe) == b"abcd"
    safe = _SafeStream(Chunks(b"abcde"), "p", max_bytes=4, max_tag_bytes=None)
    with pytest.raises(TableError):
        drain(safe)

    # DTD/ENTITY split across stream chunks
    for payload in (b"x<!doctype a>y", b"x<!entity a 'b'>y"):
        with pytest.raises(TableError) as excinfo:
            stream = _SafeStream(Chunks(payload, 4), "p", max_tag_bytes=None)
            while stream.read():
                pass
        assert excinfo.value.code == "xlsx_unsupported_part"

    # tag byte limit counts quoted values and resets after '>'
    exact_tag = b'<a b="' + b"x" * (65536 - 8) + b'">'
    assert len(exact_tag) == 65536
    drain(_SafeStream(Chunks(exact_tag), "p", max_tag_bytes=65536))
    over_tag = exact_tag[:-1] + b"x>"
    with pytest.raises(TableError):
        drain(_SafeStream(Chunks(over_tag), "p", max_tag_bytes=65536))
    two_tags = b"<a>" + b"x" * 40000 + b"</a><b>" + b"y" * 40000 + b"</b>"
    drain(_SafeStream(Chunks(two_tags, 1024), "p", max_tag_bytes=65536))

    # single and double quotes both work; aggregate quote byte budget
    quoted = b"<a x=\"12345\" y='12345'></a>"
    drain(_SafeStream(Chunks(quoted), "p", max_tag_bytes=None, max_quote_bytes=12))
    with pytest.raises(TableError):
        drain(_SafeStream(Chunks(quoted), "p", max_tag_bytes=None, max_quote_bytes=11))

    # NUL in text state rejects
    with pytest.raises(TableError) as excinfo:
        drain(_SafeStream(Chunks(b"abc\x00def"), "p", max_tag_bytes=None))
    assert excinfo.value.code == "xlsx_unsupported_part"


def test_iter_xml_depth_exact_boundary() -> None:
    def xml_depth(n: int) -> bytes:
        return b"<root>" + b"<a>" * n + b"</a>" * n + b"</root>"

    ok = xml_depth(63)  # root depth 1 + 63 = 64
    with zipfile.ZipFile(io.BytesIO(_pack([("x.xml", ok)]))) as archive:
        assert _iter_xml(archive, "x.xml", None, None) == 64

    too_deep = xml_depth(64)  # root depth 1 + 64 = 65
    with zipfile.ZipFile(io.BytesIO(_pack([("x.xml", too_deep)]))) as archive:
        with pytest.raises(TableError) as excinfo:
            _iter_xml(archive, "x.xml", None, None)
        assert excinfo.value.code == "xlsx_aux_too_large"


def test_scaled_budget_boundaries_are_exact() -> None:
    lim = Limits.from_env().with_overrides(max_cells=10, max_rows=10, max_upload_bytes=1000)
    elements, attrs, text, aux = _scaled_xml_budgets(lim)
    assert elements == min(cleaning.MAX_XML_ELEMENTS, max(10_000, 10 * 3 + 10 + 5000))
    assert attrs == min(cleaning.MAX_XML_ATTRIBUTES, max(20_000, 10 * 4 + 10 * 2 + 10000))
    assert text == min(cleaning.MAX_XML_TEXT_BYTES, max(2 * 1024 * 1024, 2000))
    assert aux == min(cleaning.MAX_AUX_ELEMENTS, max(2000, 10 * 6 + 5000))


def test_budget_error_isolation_between_package_and_selected_sheet(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _minimal()
    # package element budget branch must fire with part=package while selected sheet budget differs
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 2)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("pkgel.xlsx", base, sheet="S")
    assert excinfo.value.params.get("part") == "package"
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 5)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("sheetel2.xlsx", base, sheet="S")
    assert excinfo.value.params.get("part") != "package"
    monkeypatch.setattr(cleaning, "MAX_XML_ELEMENTS", 8_000_000)

    monkeypatch.setattr(cleaning, "MAX_XML_ATTRIBUTES", 1)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("pkgattr.xlsx", base, sheet="S")
    assert excinfo.value.params.get("part") == "package"
    monkeypatch.setattr(cleaning, "MAX_XML_ATTRIBUTES", 3)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("sheetattr2.xlsx", base, sheet="S")
    assert excinfo.value.params.get("part") != "package"
    monkeypatch.setattr(cleaning, "MAX_XML_ATTRIBUTES", 16_000_000)

    monkeypatch.setattr(cleaning, "MAX_AUX_ELEMENTS", 2)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("aux2.xlsx", base, sheet="S")
    assert excinfo.value.params.get("part") == "xl/workbook.xml"
    monkeypatch.setattr(cleaning, "MAX_AUX_ELEMENTS", 100_000)


def test_package_text_branches_are_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    # attribute key/value text branch
    long_name = b"k" * 500
    wb_attr = _minimal(wb=WB_XML.replace(b"<workbook ", b"<workbook " + long_name + b'="1" '))
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 300)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("pkgattrtext.xlsx", wb_attr, sheet="S")
    assert excinfo.value.params.get("part") == "package"
    assert excinfo.value.params.get("kind") == "text_bytes"
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 32 * 1024 * 1024)

    # body text branch
    wb_text = _minimal(wb=WB_XML.replace(b"</workbook>", b"<foo>" + b"t" * 2000 + b"</foo></workbook>"))
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 1000)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("pkgbodytext.xlsx", wb_text, sheet="S")
    assert excinfo.value.params.get("part") == "package"
    assert excinfo.value.params.get("kind") == "text_bytes"
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 32 * 1024 * 1024)


def test_selected_sheet_text_branch_is_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    long_attr = b"a" * 1000 + b'="1"'
    sheet = SHEET_XML.replace(
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ' + long_attr + b">",
    )
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 500)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("sheettext2.xlsx", _minimal(sheet=sheet), sheet="S")
    assert excinfo.value.params.get("part") != "package"
    assert excinfo.value.params.get("kind") == "text_bytes"
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 32 * 1024 * 1024)


def test_styles_and_theme_are_part_of_package_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    styles_xml = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        b"<foo " + b"s" * 1000 + b'="1"/></styleSheet>'
    )
    ct = CT.replace(
        b"</Types>",
        b'<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>',
    )
    wb_rels = WB_RELS.replace(
        b"</Relationships>",
        b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
    )
    data = _minimal(ct=ct, wb_rels=wb_rels, extra=[("xl/styles.xml", styles_xml)])
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 500)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("stylesbomb.xlsx", data, sheet="S")
    assert excinfo.value.params.get("part") == "package"
    assert excinfo.value.params.get("kind") == "text_bytes"
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 32 * 1024 * 1024)

    theme_xml = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="T">'
        b"<a:foo " + b"t" * 1000 + b'="1"/></a:theme>'
    )
    ct_theme = CT.replace(
        b"</Types>",
        b'<Override PartName="/xl/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/></Types>',
    )
    wb_rels_theme = WB_RELS.replace(
        b"</Relationships>",
        b'<Relationship Id="rId98" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/></Relationships>',
    )
    theme_data = _minimal(ct=ct_theme, wb_rels=wb_rels_theme, extra=[("xl/theme/theme1.xml", theme_xml)])
    monkeypatch.setattr(cleaning, "MAX_XML_TEXT_BYTES", 500)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("themebomb.xlsx", theme_data, sheet="S")
    assert excinfo.value.params.get("part") == "package"
    assert excinfo.value.params.get("kind") == "text_bytes"


def test_workbook_relationship_canonical_branches_and_sheet_id_variants() -> None:
    base = _normal_workbook()
    rels = dict(_entries(base))["xl/_rels/workbook.xml.rels"]
    for old, new in (
        (b"styles.xml", b"custom/styles.xml"),
        (b"theme/theme1.xml", b"theme/custom.xml"),
        (b"sharedStrings.xml", b"custom/shared.xml"),
    ):
        if old in rels:
            broken = _rebuild(
                base,
                mutate=lambda name, content, old=old, new=new: (
                    content.replace(old, new) if name == "xl/_rels/workbook.xml.rels" else content
                ),
            )
            with pytest.raises(TableError) as excinfo:
                cleaning.load_table("wbrel2.xlsx", broken, sheet="S")
            assert excinfo.value.code == "xlsx_unsupported_part"

    # worksheet rel target marked External
    ext = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(
                b'Target="/xl/worksheets/sheet1.xml"',
                b'Target="/xl/worksheets/sheet1.xml" TargetMode="External"',
            )
            if name == "xl/_rels/workbook.xml.rels"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("wbextext.xlsx", ext, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    # sheet r:id missing entirely
    no_rid = _rebuild(
        base,
        mutate=lambda name, content: content.replace(b' r:id="rId1"', b"") if name == "xl/workbook.xml" else content,
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("norid.xlsx", no_rid, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    # sheet r:id points to a valid non-worksheet relationship (styles)
    wrong_suffix = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b'r:id="rId1"', b'r:id="rId99"')
            if name == "xl/workbook.xml"
            else content.replace(
                b"</Relationships>",
                b'<Relationship Id="rId99" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>',
            )
            if name == "xl/_rels/workbook.xml.rels"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("wrongsuffix.xlsx", wrong_suffix, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    # root officeDocument relationship missing -> workbook still exists but no sheets? collect allows no officeDocument;
    # ensure workbook sheet r:id wrong suffix branch covered above; missing workbook entry test:
    missing_wb = _pack([(n, c) for n, c in _entries(base) if n != "xl/workbook.xml"])
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("nowb.xlsx", missing_wb)
    assert excinfo.value.code == "xlsx_corrupt"


def test_encrypted_flag_and_nul_in_tag_and_quoted_tag_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _minimal()
    # flip the encrypted bit in the local + central headers of one entry; preflight checks flag_bits
    raw = bytearray(base)
    wb_name = b"xl/workbook.xml"
    # local file header signature PK\x03\x04 -> flag at offset 6
    local = raw.find(b"PK\x03\x04")
    central = raw.find(b"PK\x01\x02")
    assert local >= 0 and central >= 0
    # patch flag bits for all entries is unnecessary; patch first local header + matching central header flag bits
    raw[local + 6] |= 0x1
    raw[central + 8] |= 0x1
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("encflag.xlsx", bytes(raw))
    assert excinfo.value.code == "xlsx_unsupported_part"

    # NUL in the first 1024 bytes inside an attribute value (before state machine)
    nul_attr = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b"<workbook ", b'<workbook x="a\x00b" ') if name == "xl/workbook.xml" else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("nulattr.xlsx", nul_attr, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    # tag over limit because a quoted attribute value itself is too long
    over_quote_tag = b'<a b="' + b"q" * 65536 + b'">'
    with pytest.raises(TableError) as excinfo:
        drain_stream = _SafeStream(io.BytesIO(over_quote_tag), "p", max_tag_bytes=65536)
        while drain_stream.read():
            pass
    assert excinfo.value.code == "xlsx_aux_too_large"


def test_whitespace_only_inline_row_not_selected_and_shared_strings_rich_text() -> None:
    workbook = Workbook()
    first = workbook.active
    first.title = "Whitespace"
    first.append(["a"])
    first.append(["   "])
    second = workbook.create_sheet("Data")
    second.append(["b"])
    second.append([1])
    buf = io.BytesIO()
    workbook.save(buf)
    loaded = cleaning.load_table("ws.xlsx", buf.getvalue(), allow_empty=True)
    assert loaded.sheet_name == "Data"

    shared = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="2" uniqueCount="2">'
        b"<si><r><t>ab</t></r><r><t>  </t></r></si>"
        b"<si><t> </t></si>"
        b"</sst>"
    )
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
        b'<row r="2"><c r="A2" t="s"><v>1</v></c></row>'
        b"</sheetData></worksheet>"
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
    loaded_sst = cleaning.load_table("rich.xlsx", data, sheet="S")
    assert list(loaded_sst.df.columns) == ["ab"]
    assert loaded_sst.df.iloc[0, 0] == " "

    # multiple <t> runs in one <si> accumulate into the cell length budget
    long_runs = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="1" uniqueCount="1">'
        b"<si><r><t>" + b"a" * 20000 + b"</t></r><r><t>" + b"b" * 20000 + b"</t></r></si></sst>"
    )
    long_sheet = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>'
    )
    long_data = _minimal(ct=ct, wb_rels=wb_rels, sheet=long_sheet, extra=[("xl/sharedStrings.xml", long_runs)])
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("longruns.xlsx", long_data, sheet="S")
    assert excinfo.value.code == "cell_too_large"

    deep_shared_xml = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + b"<a>" * 70
        + b"</a>" * 70
        + b"</sst>"
    )
    deep_shared = _minimal(ct=ct, wb_rels=wb_rels, sheet=sheet, extra=[("xl/sharedStrings.xml", deep_shared_xml)])
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("deepshared.xlsx", deep_shared, sheet="S")
    assert excinfo.value.code == "xlsx_aux_too_large"

    bad_sst = shared.replace(b"</sst>", b"<si><t>broken</si></sst>")
    bad_data = _minimal(ct=ct, wb_rels=wb_rels, sheet=sheet, extra=[("xl/sharedStrings.xml", bad_sst)])
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("badsst.xlsx", bad_data, sheet="S")
    assert excinfo.value.code == "xlsx_corrupt"

    bad_index_sheet = sheet.replace(b"<v>0</v>", b"<v>99</v>")
    bad_index = _minimal(ct=ct, wb_rels=wb_rels, sheet=bad_index_sheet, extra=[("xl/sharedStrings.xml", shared)])
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("badidx.xlsx", bad_index, sheet="S")
    assert excinfo.value.code == "xlsx_corrupt"


def test_root_relation_external_mode_rejected_and_chartsheet_sheet_relation_allowed() -> None:
    from openpyxl.chart import BarChart

    base = _minimal()
    ext_root = _rebuild(
        base,
        mutate=lambda name, content: (
            content.replace(b'Target="xl/workbook.xml"', b'Target="xl/workbook.xml" TargetMode="External"')
            if name == "_rels/.rels"
            else content
        ),
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("rootextexact.xlsx", ext_root, sheet="S")
    assert excinfo.value.code == "xlsx_unsupported_part"

    workbook = Workbook()
    data_sheet = workbook.active
    data_sheet.title = "DataSheet"
    data_sheet.append(["a"])
    data_sheet.append([1])
    chartsheet = workbook.create_chartsheet("ChartPage")
    chartsheet.add_chart(BarChart())
    buf = io.BytesIO()
    workbook.save(buf)
    loaded = cleaning.load_table("chart.xlsx", buf.getvalue())
    assert loaded.sheet_name == "DataSheet"


def test_scan_part_loads_shared_strings_when_called_without_shared_cache() -> None:
    shared = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="2" uniqueCount="2">'
        b"<si><t>a</t></si><si><t>1</t></si></sst>"
    )
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
        b'<row r="2"><c r="A2" t="s"><v>1</v></c></row>'
        b"</sheetData></worksheet>"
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
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        rows, cols = cleaning.xlsx_scan.scan_part(
            archive,
            "xl/worksheets/sheet1.xml",
            "S",
            1,
            Limits.from_env(),
        )
    assert (rows, cols) == (2, 1)


def test_shared_string_whitespace_only_row_is_not_content_and_auto_selected() -> None:
    shared = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">'
        b'<si><t>a</t></si><si><t xml:space="preserve">   </t></si>'
        b"<si><t>b</t></si><si><t>1</t></si></sst>"
    )
    sheet1 = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
        b'<row r="2"><c r="A2" t="s"><v>1</v></c></row>'
        b"</sheetData></worksheet>"
    )
    sheet2 = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="s"><v>2</v></c></row>'
        b'<row r="2"><c r="A2" t="s"><v>3</v></c></row>'
        b"</sheetData></worksheet>"
    )
    wb = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        b'<sheets><sheet name="Whitespace" sheetId="1" r:id="rId1"/>'
        b'<sheet name="Data" sheetId="2" r:id="rId2"/></sheets></workbook>'
    )
    wb_rels = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        b'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        b'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        b'<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        b"</Relationships>"
    )
    ct = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        b'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        b'<Default Extension="xml" ContentType="application/xml"/>'
        b'<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        b'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        b'<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        b'<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        b"</Types>"
    )
    data = _pack(
        [
            ("[Content_Types].xml", ct),
            ("_rels/.rels", ROOT_RELS),
            ("xl/workbook.xml", wb),
            ("xl/_rels/workbook.xml.rels", wb_rels),
            ("xl/worksheets/sheet1.xml", sheet1),
            ("xl/worksheets/sheet2.xml", sheet2),
            ("xl/sharedStrings.xml", shared),
        ]
    )
    loaded = cleaning.load_table("sharedws.xlsx", data, allow_empty=True)
    assert loaded.sheet_name == "Data"
    assert loaded.df.shape == (1, 1)


def test_shared_string_cell_without_shared_strings_part_is_corrupt() -> None:
    sheet = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        b'<row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>'
    )
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("missing_shared.xlsx", _minimal(sheet=sheet), sheet="S")
    assert excinfo.value.code == "xlsx_corrupt"
