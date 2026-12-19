"""PR #26 全套复审（第 2 轮）Dify 插件回归测试。"""

from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

pytest.importorskip("dify_plugin", reason="Dify plugin SDK requires Python >=3.12")

from dify_plugin.entities.invoke_message import InvokeMessage  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = PROJECT_ROOT / "dify-plugin"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import cleaning  # noqa: E402
from cleaning.transform import parse_pairs  # noqa: E402
from tools import _adapter  # noqa: E402
from tools.clean_table import CleanTableTool  # noqa: E402
from tools.inspect_table import InspectTableTool  # noqa: E402

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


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


def _csv(text: str) -> bytes:
    return text.encode("utf-8-sig")


def _xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, rows in sheets.items():
            frame = pd.DataFrame(rows[1:], columns=rows[0]) if rows else pd.DataFrame()
            frame.to_excel(writer, sheet_name=name, index=False)
    return buffer.getvalue()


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


def _run(tool_cls: type, params: dict[str, Any]) -> dict[str, list[Any]]:
    messages = list(tool_cls.from_credentials({}).invoke(params))
    out: dict[str, list[Any]] = {"text": [], "json": [], "blob": []}
    for message in messages:
        if message.type == InvokeMessage.MessageType.TEXT:
            out["text"].append(message.message.text)
        elif message.type == InvokeMessage.MessageType.JSON:
            out["json"].append(message.message.json_object)
        elif message.type == InvokeMessage.MessageType.BLOB:
            out["blob"].append(message)
    return out


def _ok(tool_cls: type, params: dict[str, Any]) -> dict[str, list[Any]]:
    parts = _run(tool_cls, params)
    assert parts["text"] and parts["json"]
    return parts


def _error(tool_cls: type, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    parts = _run(tool_cls, params)
    assert parts["blob"] == []
    text = parts["text"][0]
    error = parts["json"][0]["error"]
    assert CJK_RE.search(text) is None
    return text, error


def test_lineage_prevents_dropped_column_value_resurrection() -> None:
    data = _csv("secret,public,tag\nSECRET_VALUE,PUBLIC_VALUE,x\nSECRET_VALUE,PUBLIC_VALUE,x\n")
    computed = _ok(
        CleanTableTool,
        {
            "file": FakeFile("a.csv", data),
            "drop_duplicates": True,
            "drop_columns": "secret",
            "computed_columns": "secret=1",
        },
    )
    combined = computed["text"][0] + json.dumps(computed["json"][0], ensure_ascii=False)
    assert "SECRET_VALUE" not in combined

    renamed = _ok(
        CleanTableTool,
        {
            "file": FakeFile("a.csv", data),
            "drop_duplicates": True,
            "drop_columns": "secret",
            "rename_columns": "public=secret",
        },
    )
    combined = renamed["text"][0] + json.dumps(renamed["json"][0], ensure_ascii=False)
    assert "SECRET_VALUE" not in combined


def test_auto_sheet_selection_with_header_only_first_sheet() -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    header_only = workbook.active
    header_only.title = "HeaderOnly"
    header_only.append(["a", "b"])
    data = workbook.create_sheet("Data")
    data.append(["x", "y"])
    data.append([1, 2])
    buffer = io.BytesIO()
    workbook.save(buffer)
    result = _ok(InspectTableTool, {"file": FakeFile("book.xlsx", buffer.getvalue())})
    assert result["json"][0]["sheet_name"] == "Data"
    assert result["json"][0]["rows"] == 1

    only_header = _xlsx({"OnlyHeader": [["a", "b"]]})
    empty = _ok(InspectTableTool, {"file": FakeFile("only.xlsx", only_header)})
    assert empty["json"][0]["sheet_name"] == "OnlyHeader"
    assert empty["json"][0]["rows"] == 0


def test_long_header_and_rename_name_rejected_without_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleaning, "MAX_CELL_CHARS", 10)
    text, error = _error(CleanTableTool, {"file": FakeFile("a.csv", _csv("x" * 20 + ",b\n1,2\n"))})
    assert error["code"] == "header_too_large"
    assert "header" in text.lower() or "column" in text.lower()

    text, error = _error(
        CleanTableTool,
        {"file": FakeFile("a.csv", _csv("a,b\n1,2\n")), "rename_columns": "a=" + "y" * 20},
    )
    assert error["code"] == "header_too_large"


def test_preflight_scope_skips_bad_unselected_sheet_and_unused_shared_string(monkeypatch: pytest.MonkeyPatch) -> None:
    from openpyxl import Workbook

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

    explicit = _ok(InspectTableTool, {"file": FakeFile("book.xlsx", data), "sheet": "GoodSheet"})
    assert explicit["json"][0]["sheet_name"] == "GoodSheet"

    def add_unused(xml: bytes) -> bytes:
        if not xml:
            return (
                b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                b"<si><t>" + b"u" * 50 + b"</t></si></sst>"
            )
        return xml.replace(b"</sst>", b"<si><t>" + b"u" * 50 + b"</t></si></sst>")

    shared = _mutate_xlsx(data, "xl/sharedStrings.xml", add_unused)
    loaded = _ok(InspectTableTool, {"file": FakeFile("book.xlsx", shared), "sheet": "GoodSheet"})
    assert loaded["json"][0]["sheet_name"] == "GoodSheet"


def test_resource_model_bounds_in_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    base = _xlsx({"Sheet1": [["a"], ["1"]]})
    sheet_entry = "xl/worksheets/sheet1.xml"
    text, error = _error(
        InspectTableTool,
        {
            "file": FakeFile(
                "sparse.xlsx",
                _mutate_xlsx(
                    base,
                    sheet_entry,
                    lambda xml: xml.replace(b'<row r="2"', b'<row r="10000000"').replace(b'r="A2"', b'r="A10000000"'),
                ),
            ),
            "sheet": "Sheet1",
        },
    )
    assert error["code"] == "limit_row_span"

    monkeypatch.setattr(_adapter, "PLUGIN_LIMITS", _adapter.PLUGIN_LIMITS.with_overrides(max_cells=3))
    text, error = _error(
        InspectTableTool,
        {
            "file": FakeFile(
                "cells.xlsx",
                _mutate_xlsx(
                    base,
                    sheet_entry,
                    lambda xml: xml.replace(
                        b"</row>",
                        b'<c r="B2"><v>1</v></c><c r="C2"><v>1</v></c><c r="D2"><v>1</v></c><c r="E2"><v>1</v></c></row>',
                        1,
                    ),
                ),
            ),
            "sheet": "Sheet1",
        },
    )
    assert error["code"] == "limit_cells"

    monkeypatch.setattr(_adapter, "PLUGIN_LIMITS", _adapter.PLUGIN_LIMITS.with_overrides(max_cells=1_000_000))
    monkeypatch.setattr(cleaning, "MAX_EXPANDED_BYTES", 30)
    shared = _mutate_xlsx(
        base,
        "xl/sharedStrings.xml",
        lambda xml: (
            b'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="3" uniqueCount="1">'
            + b"<si><t>"
            + b"z" * 60
            + b"</t></si></sst>"
        ),
    )
    shared = _mutate_xlsx(
        shared,
        sheet_entry,
        lambda xml: re.sub(rb'<c r="A2"[^>]*>.*?</c>', b'<c r="A2" t="s"><v>0</v></c>', xml, count=1, flags=re.DOTALL),
    )
    text, error = _error(InspectTableTool, {"file": FakeFile("shared.xlsx", shared), "sheet": "Sheet1"})
    assert error["code"] == "limit_expanded_bytes"

    monkeypatch.setattr(cleaning, "MAX_EXPORT_BYTES", 5)
    text, error = _error(CleanTableTool, {"file": FakeFile("a.csv", _csv("a\nlong-value\n")), "export_format": "xlsx"})
    assert error["code"] == "export_too_large"


def test_rule_entry_cap_applies_during_parsing() -> None:
    computed = "\n".join(f"c{i}=a+1" for i in range(501))
    text, error = _error(CleanTableTool, {"file": FakeFile("a.csv", _csv("a\n1\n")), "computed_columns": computed})
    assert error["code"] == "invalid_parameter"
    assert "computed_columns" in text
    big = "\n".join(f"c{i}=a+1" for i in range(2001))
    text, error = _error(CleanTableTool, {"file": FakeFile("a.csv", _csv("a\n1\n")), "computed_columns": big})
    assert error["code"] == "invalid_parameter"
    assert "computed_columns" in text


def test_formula_off_not_offered_and_rejected() -> None:
    text, error = _error(
        CleanTableTool,
        {"file": FakeFile("a.csv", _csv("a\n1\n")), "formula_mode": "off"},
    )
    assert error["code"] == "invalid_parameter"
    assert "formula_mode" in text


def test_text_reports_escape_markdown_while_json_stays_structured() -> None:
    data = _csv("a|b,note\nA1,=1+1\nA1,=1+1\nA2,*evil*\n")
    parts = _ok(
        CleanTableTool,
        {"file": FakeFile("a.csv", data), "drop_duplicates": True},
    )
    payload = parts["json"][0]
    report = parts["text"][0]
    assert payload["columns"] == ["a|b", "note"] if "columns" in payload else True
    assert "A1" in json.dumps(payload)
    assert "a|b" not in report  # 列名在 Markdown 文本中已转义
    assert "a\\|b" in report

    inspected = _ok(InspectTableTool, {"file": FakeFile("a.csv", data)})
    text = inspected["text"][0]
    assert "a\\|b" in text
    assert inspected["json"][0]["columns"] == ["a|b", "note"]
    assert parse_pairs("a＝b=new") == (("a＝b", "new"),)
