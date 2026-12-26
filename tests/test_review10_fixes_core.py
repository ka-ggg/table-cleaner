"""PR #26 第十轮复审：物化时机、编码/类型副本、报告前置预算、英文渲染与文档真实数字。"""

from __future__ import annotations

import ast
import csv
import io
import platform
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

import cleaning
import pandas as pd
import pytest
from cleaning import Limits, TableError
from cleaning.io import _csv_fields_exceed, _estimate_csv_shape

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = PROJECT_ROOT / "dify-plugin"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

pytest.importorskip("dify_plugin", reason="Dify plugin SDK requires Python >=3.12")
from tools import _adapter  # noqa: E402
from tools._adapter import PluginError, _json_size_within, _json_value_size  # noqa: E402

PLUGIN_LIMITS = _adapter.PLUGIN_LIMITS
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


class FakeFile:
    def __init__(self, filename: str, data: bytes) -> None:
        self.filename = filename
        self.extension = filename.rsplit(".", 1)[-1]
        self.mime_type = None
        self.url = "https://files.example.invalid/x"
        self.size = len(data)
        self.type = "document"
        self._blob = data

    @property
    def blob(self) -> bytes:
        return self._blob


def _pack(entries: list[tuple[str, bytes]]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return out.getvalue()


def _workbook(sheets: list[tuple[str, str, str]], wb_rels: bytes, extra: list[tuple[str, bytes]]) -> bytes:
    """sheets: (name, rid, content_type_suffix)"""
    sheet_xml = "".join(
        f'<sheet name="{name}" sheetId="{i}" r:id="{rid}"/>' for i, (name, rid, _) in enumerate(sheets, 1)
    ).encode()
    wb = (
        b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        b'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
        + sheet_xml
        + b"</sheets></workbook>"
    )
    return _pack(
        [
            ("[Content_Types].xml", CT),
            ("_rels/.rels", ROOT_RELS),
            ("xl/workbook.xml", wb),
            ("xl/_rels/workbook.xml.rels", wb_rels),
            ("xl/worksheets/sheet1.xml", SHEET_XML),
            *extra,
        ]
    )


def test_csv_field_guard_matches_csv_reader_for_stray_and_quoted_fields() -> None:
    samples = [
        'a,b\nx"y,z\n',
        'a,b\n"x,y",z\n',
        'a,b\n"x""y",z\n',
        'a,b\n"line1\nline2",z\n',
        'a,b\n x"y,z\n',
        'a,b\n"x"tail,z\n',
        'a,b\n"x, y",z\n',
        "a,b\r\n1,2\r\n",
    ]
    for sample in samples:
        expected = max(len(record) for record in csv.reader(io.StringIO(sample), delimiter=","))
        for limit in range(1, 6):
            assert _csv_fields_exceed(sample, ",", limit) is (expected > limit), (sample, limit, expected)


def test_csv_field_guard_delimiters_and_crlf() -> None:
    for delimiter in (",", ";", "\t", "|"):
        text = f'h1{delimiter}h2\r\n"a{delimiter}b"{delimiter}c\r\n'
        expected = max(len(record) for record in csv.reader(io.StringIO(text), delimiter=delimiter))
        assert expected == 2
        assert not _csv_fields_exceed(text, delimiter, 2)
        assert _csv_fields_exceed(text, delimiter, 1)


def test_csv_wide_row_with_stray_quote_rejected_before_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    # A stray quote in a field must not hide later delimiters from the streaming guard.
    data = b'a,b\nx"y,' + b"," * 500_000 + b"\n"
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("stray quote must not bypass guard"))
    started = time.monotonic()
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("stray.csv", data)
    assert excinfo.value.code == "limit_cols"
    assert excinfo.value.params["cols"] == cleaning.Limits.from_env().max_cols + 1
    assert time.monotonic() - started < 2
    estimate = _estimate_csv_shape(data, "utf-8-sig", ",", 1, cleaning.Limits.from_env())
    assert estimate == (0, cleaning.Limits.from_env().max_cols + 1)


def test_csv_quoted_escaped_multiline_parses_correctly() -> None:
    data = b'a,b\n"x,y","he said ""hi"""\n"line1\nline2",z\n'
    loaded = cleaning.load_table("quoted.csv", data)
    assert loaded.df.shape == (2, 2)
    assert list(loaded.df.columns) == ["a", "b"]
    assert loaded.df.iloc[0, 0] == "x,y"
    assert loaded.df.iloc[0, 1] == 'he said "hi"'
    assert loaded.df.iloc[1, 0] == "line1\nline2"
    assert loaded.df.iloc[1, 1] == "z"


def test_gbk_decoded_utf8_budget_rejects_before_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    header = ",".join(f"c{i}" for i in range(200))
    cell = "汉" * 240  # 9.6 MB GBK -> ~14.4 MB UTF-8, above the 10 MB decoded budget
    body = "\n".join(",".join([cell] * 200) for _ in range(100))
    data = (header + "\n" + body + "\n").encode("gb18030")
    assert len(data) < PLUGIN_LIMITS.max_upload_bytes < len(data.decode("gb18030").encode("utf-8"))
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("decoded budget must block before pandas"))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("gbk.csv", data, limits=PLUGIN_LIMITS)
    assert excinfo.value.code == "limit_decoded_bytes"
    assert excinfo.value.params["limit"] == PLUGIN_LIMITS.max_upload_bytes


@pytest.mark.skipif(platform.system() != "Linux", reason="RSS calibration uses Linux VmHWM KB")
def test_gbk_type_conversion_worst_copy_chain_rss_under_256mb() -> None:
    script = r"""
import cleaning
from cleaning import Limits, CleanOptions, ColumnOps
lim = Limits.from_env().with_overrides(max_upload_bytes=10*1024*1024, max_rows=10000, max_cols=200, max_cells=20000, max_xlsx_uncompressed_bytes=16*1024*1024, timeout_seconds=30)
cell = "汉" * 166
cols = 200
header = ",".join(f"c{i}" for i in range(cols))
body = "\n".join(",".join([cell] * cols) for _ in range(100))
data = (header + "\n" + body + "\n").encode("gb18030")
decoded = len(data.decode("gb18030").encode("utf-8"))
assert decoded <= lim.max_upload_bytes, decoded
r = cleaning.clean_bytes(
    "gbk.csv", data,
    CleanOptions(columns=ColumnOps(to_number=tuple(f"c{i}" for i in range(cols)))),
    limits=lim,
)
assert len(r.data) > 9_000_000
print(next(line for line in open("/proc/self/status") if line.startswith("VmHWM:")))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=90,
        check=True,
    )
    rss_kb = int(result.stdout.strip().splitlines()[-1].split()[1])
    assert rss_kb < 256 * 1024


def test_report_json_size_estimator_matches_json_dumps() -> None:
    import json

    payloads: list[Any] = [
        {"a": "值"},
        {"columns": ["一", 'q"x', "a\\b", "\x01\x1f\n\t"]},
        {"n": 123, "f": 1.25, "t": True, "f2": False, "none": None, "list": [1, "x", {"z": "行"}]},
        {"warnings": ["警告一", "warning 2"]},
    ]
    for payload in payloads:
        expected = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        assert _json_value_size(payload, 10**9) == expected
        assert _json_size_within(payload, expected)
        assert not _json_size_within(payload, expected - 1)


def test_report_budget_precheck_rejects_control_chars_without_dumps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_adapter.json, "dumps", lambda *a, **k: pytest.fail("must estimate before json.dumps"))
    huge = {"columns": ["\x01" * 100_000]}
    started = time.monotonic()
    with pytest.raises(PluginError) as excinfo:
        _adapter._ensure_json_budget(huge)
    assert excinfo.value.code == "report_too_large"
    assert time.monotonic() - started < 1
    # exact small boundary still works without dumps
    small = {"a": "值"}
    _adapter._ensure_json_budget(small)


def test_plugin_inspect_control_header_report_rejected_before_render(monkeypatch: pytest.MonkeyPatch) -> None:
    columns = ["\x01" * 500] * 200
    data = (",".join(columns) + "\n" + ",".join(["1"] * 200) + "\n").encode("utf-8-sig")
    monkeypatch.setattr(_adapter.json, "dumps", lambda *a, **k: pytest.fail("control header must be prechecked"))
    monkeypatch.setattr(
        _adapter,
        "render_inspect_report",
        lambda *a, **k: pytest.fail("report precheck must happen before rendering"),
    )
    started = time.monotonic()
    with pytest.raises(PluginError) as excinfo:
        _adapter.inspect_table({"file": FakeFile("ctrl.csv", data)})
    assert excinfo.value.code == "report_too_large"
    assert time.monotonic() - started < 5  # 负载高时 2 秒曾偶发超时（L5 在干净 HEAD 复现）


def test_all_core_notice_codes_have_explicit_english_renderers() -> None:
    codes: set[str] = set()
    for path in (PROJECT_ROOT / "cleaning").glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Notice":
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    codes.add(node.args[0].value)
    assert codes
    for code in sorted(codes):
        rendered = _adapter._render_notice(cleaning.Notice(code, "中文", {}))
        assert rendered != f"Warning ({code}).", f"missing explicit renderer for {code}"
        assert all(ord(ch) < 128 for ch in rendered), (code, rendered)


def test_three_missing_notice_renderers_include_meaningful_detail() -> None:
    cases = [
        ("computed_all_empty", {"name": "b"}, ("computed column", "empty")),
        ("rename_duplicate_source", {"old": "a", "new": "b"}, ("rename", "ignored")),
        ("xlsx_active_content_stripped", {"parts": ["xl/vbaProject.bin"]}, ("stripped", "vbaProject")),
    ]
    for code, params, needles in cases:
        text = _adapter._render_notice(cleaning.Notice(code, "中文", params))
        assert all(ord(ch) < 128 for ch in text)
        lowered = text.lower()
        for needle in needles:
            assert needle.lower() in lowered, (code, text)


def test_xlsx_illegal_character_is_caught_and_rendered() -> None:
    frame = pd.DataFrame({"a": ["ok", "bad\x01value"]})
    with pytest.raises(TableError) as excinfo:
        cleaning.to_xlsx_bytes(frame)
    assert excinfo.value.code == "xlsx_illegal_character"
    english = _adapter.error_message(excinfo.value)
    assert "control" in english.lower() and all(ord(ch) < 128 for ch in english)


def test_auto_select_mixed_over_limit_and_header_only_message() -> None:
    from openpyxl import Workbook

    wb = Workbook()
    header_only = wb.active
    header_only.title = "HeaderOnly"
    header_only.append(["only header"])
    wide = wb.create_sheet("TooWide")
    wide.append([f"c{i}" for i in range(210)])
    wide.append(["1"] * 210)
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("mixed.xlsx", buf.getvalue(), limits=PLUGIN_LIMITS)
    assert excinfo.value.code == "all_sheets_over_limit"
    message = str(excinfo.value)
    assert "其余工作表只有表头或为空" in message
    assert "每张工作表都超过" not in message


def test_header_whitespace_trim_warns_distinctly_from_duplicates() -> None:
    loaded = cleaning.load_table("trim.csv", b" a ,b\n1,2\n")
    assert list(loaded.df.columns) == ["a", "b"]
    codes = [item.code for item in loaded.notice_items]
    assert "headers_trimmed" in codes
    assert "headers_deduplicated" not in codes
    notice = next(item for item in loaded.notice_items if item.code == "headers_trimmed")
    text = _adapter._render_notice(notice)
    assert "whitespace" in text.lower() and all(ord(ch) < 128 for ch in text)


def test_macro_sheet_is_stripped_with_warning() -> None:
    macrosheet = b'<?xml version="1.0" encoding="UTF-8"?><macrosheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>'
    rels = WB_RELS.replace(
        b"</Relationships>",
        b'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/macrosheet" Target="macrosheets/sheet1.xml"/></Relationships>',
    )
    data = _workbook(
        [("S", "rId1", "worksheet"), ("Macro", "rId2", "macrosheet")],
        rels,
        [("xl/macrosheets/sheet1.xml", macrosheet)],
    )
    loaded = cleaning.load_table("macro.xlsx", data, limits=PLUGIN_LIMITS)
    assert loaded.sheet_name == "S"
    notice = next(item for item in loaded.notice_items if item.code == "xlsx_active_content_stripped")
    assert "xl/macrosheets/sheet1.xml" in notice.params["parts"]
    assert "macro" in _adapter._render_notice(notice).lower()


def test_docs_quote_real_style_and_worksheet_caps_from_code() -> None:
    from cleaning.limits import current_max_aux_elements
    from cleaning.xlsx_scan import _scaled_xml_budgets

    core_elements, core_attrs, core_text, _ = _scaled_xml_budgets(Limits.from_env())
    core_styles = min(core_elements, current_max_aux_elements())
    plugin_elements, plugin_attrs, plugin_text, _ = _scaled_xml_budgets(PLUGIN_LIMITS)
    plugin_styles = min(plugin_elements, current_max_aux_elements())
    assert core_elements == Limits.from_env().max_cells * 3 + Limits.from_env().max_rows + 5_000
    assert core_styles == min(core_elements, current_max_aux_elements())
    assert plugin_elements == PLUGIN_LIMITS.max_cells * 3 + PLUGIN_LIMITS.max_rows + 5_000
    assert plugin_styles == min(plugin_elements, current_max_aux_elements())
    readme = (PROJECT_ROOT / "dify-plugin" / "README.md").read_text()
    privacy = (PROJECT_ROOT / "dify-plugin" / "PRIVACY.md").read_text()
    zh = (PROJECT_ROOT / "dify-plugin" / "readme" / "README_zh_Hans.md").read_text()
    api = (PROJECT_ROOT / "API.md").read_text()
    yaml_text = (PROJECT_ROOT / "dify-plugin" / "tools" / "inspect_table.yaml").read_text()

    def norm(text: str) -> str:
        return " ".join(text.split())

    readme_n = norm(readme)
    privacy_n = norm(privacy)
    zh_n = norm(zh)
    api_n = norm(api)
    assert (
        f"selected worksheet {core_elements:,} elements / {core_attrs:,} attributes / 20 MB text; "
        f"styles {core_styles:,} elements"
    ) in readme_n
    assert (
        f"selected worksheet {plugin_elements:,} elements / {plugin_attrs:,} attributes / 20 MB text; "
        f"styles {plugin_styles:,} elements"
    ) in readme_n
    assert f"selected worksheet {core_elements:,} elements / {core_attrs:,} attributes" in privacy_n
    assert f"styles {core_styles:,} elements" in privacy_n
    assert f"selected worksheet {plugin_elements:,} elements / {plugin_attrs:,} attributes" in privacy_n
    assert f"styles {plugin_styles:,} elements" in privacy_n
    assert f"选中工作表 {core_elements:,} 元素" in zh_n and f"styles {core_styles:,} 元素" in zh_n
    assert f"选中工作表 {core_elements:,} 元素" in api_n and f"styles {core_styles:,} 元素" in api_n
    assert f"styles {plugin_styles:,} 元素" in zh_n and f"styles {plugin_styles:,} 元素" in api_n
    assert f"selected worksheet <= {plugin_elements} elements" in yaml_text
    assert "styles <= 75000 elements (min(75000, auxiliary cap 100000))" in yaml_text
    for stale in ("6,500,000", "9,000,000", "6500000 elements / 9000000"):
        assert stale not in readme and stale not in privacy and stale not in zh and stale not in api
    assert "styles 6,505,000" not in readme and "选中表/styles 6,505,000" not in zh


def test_docs_new_budgets_and_soft_timeout_match_code() -> None:
    for name in ("README.md", "PRIVACY.md"):
        text = (PROJECT_ROOT / "dify-plugin" / name).read_text()
        assert "limit_decoded_bytes" not in text or "decoded" in text.lower()
        assert "upload limit" in text.lower()
        assert "cooperative soft" in text.lower()
        assert "ctrlProps" in text
    yaml_text = (PROJECT_ROOT / "dify-plugin" / "tools" / "inspect_table.yaml").read_text()
    assert "decoded UTF-8 text <= upload limit" in yaml_text
    assert "ctrlProps" in yaml_text
    changelog = (PROJECT_ROOT / "CHANGELOG.md").read_text()
    assert "`limit_decoded_bytes`" in changelog and "xlsx_illegal_character" in changelog
    assert "`headers_trimmed`" in changelog


def test_changelog_dead_code_claim_matches_removed_symbols() -> None:
    source = (PROJECT_ROOT / "cleaning" / "xlsx_scan.py").read_text()
    assert "_scan_aux_part" not in source
    assert "tag_len" not in source
    changelog = (PROJECT_ROOT / "CHANGELOG.md").read_text()
    assert "真正删除死代码 `_scan_aux_part` 与 `_SafeStream.tag_len`" in changelog
    api = (PROJECT_ROOT / "API.md").read_text()
    assert "`limit_decoded_bytes`" in api and "`xlsx_illegal_character`" in api


def test_csv_header_wide_streaming_guard_rejects_before_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    data = b"a,b,x" + b"," * 500_000 + b"\n1,2\n"
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("wide header must stop before pandas"))
    started = time.monotonic()
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("wide_header.csv", data)
    assert excinfo.value.code == "limit_cols"
    assert excinfo.value.params["cols"] == cleaning.Limits.from_env().max_cols + 1
    assert time.monotonic() - started < 2


def test_plugin_clean_rename_duplicate_warning_is_rendered_in_tool_output() -> None:
    data = b"a,b\n1,2\n"
    output = _adapter.clean_table(
        {
            "file": FakeFile("rename.csv", data),
            "rename_columns": "a=x\na=y",
        }
    )
    warnings = output.payload["warnings"]
    assert any("appears more than once" in warning for warning in warnings)
    assert all(all(ord(ch) < 128 for ch in warning) for warning in warnings)
    assert "appears more than once" in output.text
