"""PR #26 第三轮复审 Dify 插件回归测试。"""

from __future__ import annotations

import io
import re
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("dify_plugin", reason="Dify plugin SDK requires Python >=3.12")

from dify_plugin.entities.invoke_message import InvokeMessage  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = PROJECT_ROOT / "dify-plugin"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import cleaning  # noqa: E402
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


def _xlsx_bytes(workbook) -> bytes:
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


def test_csv_wide_row_and_param_report_budgets(monkeypatch: pytest.MonkeyPatch) -> None:
    wide = _csv("a\n" + ",".join([""] * 2000) + "\n")
    text, error = _error(InspectTableTool, {"file": FakeFile("wide.csv", wide)})
    assert error["code"] == "limit_cols"

    huge_param = "\n".join(f"c{i}=a+1" for i in range(500))
    huge_text = huge_param + "\n" + "x" * (_adapter.MAX_PARAM_CHARS + 100)
    text, error = _error(CleanTableTool, {"file": FakeFile("a.csv", _csv("a\n1\n")), "rename_columns": huge_text})
    assert error["code"] == "invalid_parameter"
    assert any(word in text.lower() for word in ("parameter", "too large", "limit"))

    monkeypatch.setattr(_adapter, "MAX_REPORT_BYTES", 50)
    text, error = _error(InspectTableTool, {"file": FakeFile("a.csv", _csv("a,b\n1,2\n"))})
    assert error["code"] == "report_too_large"


def test_computed_digits_and_output_cell_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    parts = _ok(
        CleanTableTool,
        {"file": FakeFile("a.csv", _csv("a\n1\n")), "computed_columns": "huge=10**100"},
    )
    assert any("digits" in warning.lower() for warning in parts["json"][0]["warnings"])
    assert parts["blob"]

    monkeypatch.setattr(_adapter, "PLUGIN_LIMITS", _adapter.PLUGIN_LIMITS.with_overrides(max_cells=2))
    text, error = _error(
        CleanTableTool,
        {"file": FakeFile("a.csv", _csv("a,b\n1,2\n")), "computed_columns": "c=a+b"},
    )
    assert error["code"] == "limit_cells"


def test_duplicate_sheet_names_aux_limits_and_duplicate_cell_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Dup"
    sheet.append(["a"])
    sheet.append([1])
    second = workbook.create_sheet("Second")
    second.append(["b"])
    second.append([2])
    raw = _xlsx_bytes(workbook)
    dup = _mutate_xlsx(raw, "xl/workbook.xml", lambda xml: xml.replace(b'name="Second"', b'name="Dup"'))
    text, error = _error(InspectTableTool, {"file": FakeFile("dup.xlsx", dup)})
    assert error["code"] == "duplicate_sheet_names"

    monkeypatch.setattr(cleaning, "MAX_AUX_ELEMENTS", 3)
    text, error = _error(InspectTableTool, {"file": FakeFile("aux.xlsx", raw)})
    assert error["code"] == "xlsx_aux_too_large"

    monkeypatch.setattr(cleaning, "MAX_AUX_ELEMENTS", 1_000_000)
    base = _xlsx_bytes(_simple_workbook())
    dup_cell = _mutate_xlsx(
        base,
        "xl/worksheets/sheet1.xml",
        lambda xml: xml.replace(b"</row>", b'<c r="B2"><v>1</v></c><c r="B2"><v>2</v></c></row>', 1),
    )
    text, error = _error(InspectTableTool, {"file": FakeFile("dupcell.xlsx", dup_cell), "sheet": "S"})
    assert error["code"] == "duplicate_cell_ref"


def _simple_workbook():
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "S"
    sheet.append(["a"])
    sheet.append([1])
    return workbook


def test_plugin_default_limits_are_asserted() -> None:
    limits = _adapter.PLUGIN_LIMITS
    assert limits.max_upload_bytes == 10 * 1024 * 1024
    assert limits.max_rows == 100_000
    assert limits.max_cols == 1_000
    assert limits.max_cells == 1_000_000
    assert limits.max_xlsx_uncompressed_bytes == 100 * 1024 * 1024
    assert limits.timeout_seconds == 30
    assert _adapter.MAX_RULE_ENTRIES == 500
    assert _adapter.MAX_HEADER_ROW == 10_000
    assert _adapter.MAX_REPORT_BYTES > 0
    assert _adapter.MAX_PARAM_CHARS > 0
