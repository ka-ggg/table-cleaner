"""PR #26 多棱镜审查阻塞项的回归测试（Dify 插件侧，红队 PoC 沉淀）。"""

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
from tools import _adapter  # noqa: E402
from tools.clean_table import CleanTableTool  # noqa: E402
from tools.inspect_table import InspectTableTool  # noqa: E402

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class FakeFile:
    def __init__(self, filename: str, data: bytes, *, size: int | None = None, fail_blob: bool = False) -> None:
        self.filename = filename
        self.extension = filename.rsplit(".", 1)[-1] if "." in filename else ""
        self.mime_type = None
        self.url = f"https://files.example.invalid/{filename}"
        self.size = len(data) if size is None else size
        self.type = "document"
        self._blob = data
        self.fail_blob = fail_blob

    @property
    def blob(self) -> bytes:
        if self.fail_blob:
            raise AssertionError("blob must not be downloaded before size pre-check")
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


def _xlsx_no_r() -> bytes:
    source = _xlsx({"S": [["a", "b"], ["1", "2"]]})
    entry = "xl/worksheets/sheet1.xml"
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        xml = archive.read(entry)
        others = [(item.filename, archive.read(item.filename)) for item in archive.infolist() if item.filename != entry]
    xml = re.sub(rb'(<c)\s+r="[A-Z]+\d+"', rb"\1", xml)
    row2 = re.search(rb'<row r="2"[^>]*>.*?</row>', xml, re.DOTALL)
    assert row2 is not None
    many_cells = b'<row r="2">' + b"<c><v>1</v></c>" * 5 + b"</row>"
    xml = xml[: row2.start()] + many_cells + xml[row2.end() :]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in others:
            target.writestr(name, data)
        target.writestr(entry, xml)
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
    assert text.startswith("Error: ")
    assert CJK_RE.search(text + json.dumps(error, ensure_ascii=False)) is None
    return text, error


def test_column_list_does_not_strip_fullwidth_equals() -> None:
    data = _csv("a＝b,ab,x\n1,2,3\n")
    dropped = _ok(CleanTableTool, {"file": FakeFile("a.csv", data), "drop_columns": "a＝b"})
    cleaned = pd.read_csv(io.BytesIO(dropped["blob"][0].message.blob), dtype=str, keep_default_na=False)
    assert list(cleaned.columns) == ["ab", "x"]
    assert dropped["json"][0]["warnings"] == []

    missing = _ok(CleanTableTool, {"file": FakeFile("a.csv", data), "drop_columns": "ab＝x"})
    cleaned_missing = pd.read_csv(io.BytesIO(missing["blob"][0].message.blob), dtype=str, keep_default_na=False)
    assert list(cleaned_missing.columns) == ["a＝b", "ab", "x"]
    assert any("not found" in warning for warning in missing["json"][0]["warnings"])


def test_duplicate_rename_target_returns_english_error_no_blob() -> None:
    data = _csv("a,b\n1,2\n")
    text, error = _error(
        CleanTableTool,
        {
            "file": FakeFile("a.csv", data),
            "rename_columns": "a=x\nb=x",
            "export_format": "xlsx",
        },
    )
    assert error["code"] == "duplicate_rename_target"
    assert "x" in text and "duplicate" in text.lower()


def test_removed_sample_and_warnings_do_not_leak_values() -> None:
    data = _csv(
        "id,secret,amount,note\n"
        "A1,TOP_SECRET_DROP,10,x\n"
        "A1,TOP_SECRET_DROP,10,x\n"
        "A2,TOP_SECRET_DROP,BAD_CELL_SECRET,x\n"
        "A3,TOP_SECRET_DROP,30,\n"
    )
    parts = _ok(
        CleanTableTool,
        {
            "file": FakeFile("a.csv", data),
            "drop_duplicates": True,
            "drop_missing_in_columns": "note",
            "drop_columns": "secret",
            "to_number_columns": "amount",
        },
    )
    payload = parts["json"][0]
    text = parts["text"][0]
    combined = text + json.dumps(payload, ensure_ascii=False)
    assert "TOP_SECRET_DROP" not in combined
    assert "BAD_CELL_SECRET" not in combined
    assert all("secret" not in item["values"] for item in payload["removed_sample"])
    assert any("could not be converted to numbers" in warning for warning in payload["warnings"])
    cleaned_blob = parts["blob"][0].message.blob.decode("utf-8-sig")
    assert "TOP_SECRET_DROP" not in cleaned_blob
    assert "BAD_CELL_SECRET" in cleaned_blob  # 转换失败保留原文的是数据本身，不是警告


def test_xlsx_preflight_blocks_no_r_cells_and_large_cells(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_adapter, "PLUGIN_LIMITS", _adapter.PLUGIN_LIMITS.with_overrides(max_cols=2))
    text, error = _error(InspectTableTool, {"file": FakeFile("no-r.xlsx", _xlsx_no_r())})
    assert error["code"] in {"limit_cols", "all_sheets_over_limit"}
    assert "column" in text.lower()

    monkeypatch.setattr(cleaning, "MAX_CELL_CHARS", 10)
    long_xlsx = _xlsx({"S": [["a"], ["x" * 20]]})
    text, error = _error(InspectTableTool, {"file": FakeFile("long.xlsx", long_xlsx), "sheet": "S"})
    assert error["code"] == "cell_too_large"

    text, error = _error(
        CleanTableTool, {"file": FakeFile("long.csv", _csv("a\n" + "x" * 20 + "\n")), "export_format": "xlsx"}
    )
    assert error["code"] == "cell_too_large"


def test_drop_all_columns_error_and_zero_row_clean_to_inspect_roundtrip() -> None:
    text, error = _error(
        CleanTableTool,
        {"file": FakeFile("a.csv", _csv("a,b\n1,2\n")), "drop_columns": "a\nb"},
    )
    assert error["code"] == "no_columns_after_clean"
    assert "column" in text.lower()

    zero = _ok(
        CleanTableTool,
        {"file": FakeFile("a.csv", _csv("a,b\n1,\n2,\n")), "drop_missing_in_columns": "b"},
    )
    assert zero["json"][0]["rows_after"] == 0
    assert any("header" in warning.lower() or "no data" in warning.lower() for warning in zero["json"][0]["warnings"])
    blob = zero["blob"][0].message.blob
    inspected = _ok(InspectTableTool, {"file": FakeFile("cleaned.csv", blob)})
    assert inspected["json"][0]["rows"] == 0
    assert inspected["json"][0]["cols"] == 2

    xlsx_zero = _ok(
        CleanTableTool,
        {"file": FakeFile("a.xlsx", _xlsx({"S": [["a", "b"], ["1", ""]]})), "drop_missing_in_columns": "b"},
    )
    assert xlsx_zero["json"][0]["rows_after"] == 0
    xlsx_inspected = _ok(InspectTableTool, {"file": FakeFile("cleaned.xlsx", xlsx_zero["blob"][0].message.blob)})
    assert xlsx_inspected["json"][0]["rows"] == 0
    assert xlsx_inspected["json"][0]["cols"] == 2


def test_size_precheck_happens_before_blob_download() -> None:
    oversized = FakeFile("big.csv", b"", size=10 * 1024 * 1024 + 1, fail_blob=True)
    text, error = _error(InspectTableTool, {"file": oversized})
    assert error["code"] == "file_too_large"
    assert "10" in text


def test_header_row_upper_bound_and_rule_entry_limit() -> None:
    data = _csv("a\n1\n")
    text, error = _error(InspectTableTool, {"file": FakeFile("a.csv", data), "header_row": 10**9})
    assert error["code"] == "invalid_parameter"
    assert "header_row" in text

    computed = "\n".join(f"c{i}=a+1" for i in range(501))
    text, error = _error(
        CleanTableTool,
        {"file": FakeFile("a.csv", data), "computed_columns": computed},
    )
    assert error["code"] == "invalid_parameter"
    assert "computed_columns" in text or "rule" in text.lower()


def test_total_timeout_returns_english_timeout_without_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_adapter, "PLUGIN_LIMITS", _adapter.PLUGIN_LIMITS.with_overrides(timeout_seconds=1e-9))
    text, error = _error(CleanTableTool, {"file": FakeFile("a.csv", _csv("a\n1\n"))})
    assert error["code"] == "timeout"
    assert "timed out" in text.lower()
