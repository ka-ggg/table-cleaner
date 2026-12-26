"""M1 Dify 插件适配层测试：两工具、参数校验、英文报告、错误与打包内容。

不依赖 Dify 运行时：用伪造的 File 对象直接调用 Tool 子类，输入是虚构 CSV/XLSX 字节。
"""

from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

pytest.importorskip("dify_plugin", reason="Dify plugin SDK requires Python >=3.12")

import yaml  # noqa: E402
from dify_plugin.entities.invoke_message import InvokeMessage  # noqa: E402
from dify_plugin.file.file import File  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_DIR = PROJECT_ROOT / "dify-plugin"
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from provider.table_cleaner import TableCleanerProvider  # noqa: E402
from tools import _adapter  # noqa: E402
from tools.clean_table import CleanTableTool  # noqa: E402
from tools.inspect_table import InspectTableTool  # noqa: E402

CJK_RE = re.compile(r"[\u4e00-\u9fff]")


class FakeFile:
    """最小 File 替身：只提供适配层用到的字段，blob 不触网。"""

    def __init__(self, filename: str, data: bytes, mime_type: str | None = None) -> None:
        self.filename = filename
        self.extension = filename.rsplit(".", 1)[-1] if "." in filename else ""
        self.mime_type = mime_type
        self.url = f"https://files.example.invalid/{filename}"
        self.size = len(data)
        self.type = "document"
        self._blob = data

    @property
    def blob(self) -> bytes:
        return self._blob


def _csv(text: str, encoding: str = "utf-8-sig") -> bytes:
    return text.encode(encoding)


def _xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, rows in sheets.items():
            frame = pd.DataFrame(rows[1:], columns=rows[0]) if rows else pd.DataFrame()
            frame.to_excel(writer, sheet_name=name, index=False)
    return buffer.getvalue()


def _merged_xlsx() -> bytes:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Data"
    sheet.append(["a", "b"])
    sheet.append([1, 2])
    sheet.merge_cells("A2:B2")
    sheet.append([3, 4])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _messages(tool_cls: type, params: dict[str, Any]) -> list[Any]:
    tool = tool_cls.from_credentials({})
    return list(tool.invoke(params))


def _by_type(messages: list[Any]) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {"text": [], "json": [], "blob": [], "other": []}
    for message in messages:
        if message.type == InvokeMessage.MessageType.TEXT:
            out["text"].append(message.message.text)
        elif message.type == InvokeMessage.MessageType.JSON:
            out["json"].append(message.message.json_object)
        elif message.type == InvokeMessage.MessageType.BLOB:
            out["blob"].append(message)
        else:
            out["other"].append(message)
    return out


def _run_ok(tool_cls: type, params: dict[str, Any]) -> dict[str, list[Any]]:
    parts = _by_type(_messages(tool_cls, params))
    assert parts["text"], "工具应返回英文文本报告"
    assert parts["json"], "工具应返回结构化 JSON"
    assert not parts["other"], "不应返回其他消息类型"
    return parts


def _run_error(tool_cls: type, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    parts = _by_type(_messages(tool_cls, params))
    assert parts["blob"] == [], "失败路径不得返回半成品文件"
    assert len(parts["text"]) == 1 and len(parts["json"]) == 1
    text = parts["text"][0]
    payload = parts["json"][0]
    assert text.startswith("Error: ")
    assert "error" in payload
    assert CJK_RE.search(text) is None, f"英文错误泄露中文：{text}"
    assert CJK_RE.search(json.dumps(payload, ensure_ascii=False)) is None
    return text, payload["error"]


# ---------------------------------------------------------------- 结构 / 文案 / 打包


def test_manifest_and_provider_yaml_are_loadable_and_consistent() -> None:
    manifest = yaml.safe_load((PLUGIN_DIR / "manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["version"] == "0.1.0"
    assert manifest["type"] == "plugin"
    assert re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", manifest["author"])
    assert manifest["name"] == "table_cleaner"
    assert manifest["label"]["en_US"] == "Table Cleaner"
    assert "zh_Hans" in manifest["label"]
    assert manifest["icon"] in ("icon.svg", "_assets/icon.svg")
    assert (PLUGIN_DIR / "_assets" / "icon.svg").is_file()
    assert manifest["resource"]["memory"] == 268435456
    permission = manifest["resource"]["permission"]
    assert permission["tool"]["enabled"] is True
    for name in ("model", "endpoint", "app", "storage"):
        assert permission[name]["enabled"] is False
    assert manifest["plugins"]["tools"] == ["provider/table_cleaner.yaml"]
    runner = manifest["meta"]["runner"]
    assert runner == {"language": "python", "version": "3.12", "entrypoint": "main"}
    assert set(manifest["meta"]["arch"]) == {"amd64", "arm64"}
    assert manifest["privacy"] == "PRIVACY.md"
    assert manifest["repo"] == "https://github.com/ka-ggg/table-cleaner"
    assert manifest["tags"] and set(manifest["tags"]) <= {"productivity", "business"}
    assert (PLUGIN_DIR / "PRIVACY.md").is_file()
    assert (PLUGIN_DIR / "README.md").is_file()
    assert (PLUGIN_DIR / "readme" / "README_zh_Hans.md").is_file()

    provider = yaml.safe_load((PLUGIN_DIR / "provider" / "table_cleaner.yaml").read_text(encoding="utf-8"))
    assert provider["identity"]["name"] == "table_cleaner"
    assert provider["identity"]["author"] == manifest["author"]
    assert provider["extra"]["python"]["source"] == "provider/table_cleaner.py"
    assert provider["tools"] == ["tools/inspect_table.yaml", "tools/clean_table.yaml"]
    assert "credentials_for_provider" not in provider

    provider_cls = TableCleanerProvider
    assert provider_cls()._validate_credentials({}) is None


def test_tool_yaml_declares_expected_parameters_in_english() -> None:
    inspect_yaml = yaml.safe_load((PLUGIN_DIR / "tools" / "inspect_table.yaml").read_text(encoding="utf-8"))
    inspect_names = [param["name"] for param in inspect_yaml["parameters"]]
    assert inspect_names == ["file", "sheet", "header_row"]
    assert inspect_yaml["parameters"][0]["type"] == "file"
    assert inspect_yaml["parameters"][0]["required"] is True
    assert inspect_yaml["parameters"][2]["default"] == 1
    assert inspect_yaml["extra"]["python"]["source"] == "tools/inspect_table.py"

    clean_yaml = yaml.safe_load((PLUGIN_DIR / "tools" / "clean_table.yaml").read_text(encoding="utf-8"))
    clean_params = {param["name"]: param for param in clean_yaml["parameters"]}
    expected = {
        "file",
        "sheet",
        "header_row",
        "drop_duplicates",
        "dedupe_on_columns",
        "drop_missing_in_columns",
        "drop_columns",
        "to_number_columns",
        "to_date_columns",
        "rename_columns",
        "computed_columns",
        "order_columns",
        "export_format",
        "formula_mode",
        "number_mode",
    }
    assert set(clean_params) == expected
    assert clean_params["file"]["type"] == "file"
    assert clean_params["drop_duplicates"]["type"] == "boolean"
    assert clean_params["drop_duplicates"]["default"] is False
    assert clean_params["export_format"]["type"] == "select"
    assert clean_params["export_format"]["default"] == "auto"
    assert [o["value"] for o in clean_params["export_format"]["options"]] == ["auto", "csv", "xlsx"]
    assert clean_params["formula_mode"]["default"] == "quote"
    assert [o["value"] for o in clean_params["formula_mode"]["options"]] == ["quote", "zwsp"]
    assert clean_params["number_mode"]["default"] == "text"
    assert [o["value"] for o in clean_params["number_mode"]["options"]] == ["text", "number"]
    assert clean_yaml["extra"]["python"]["source"] == "tools/clean_table.py"

    for doc in (inspect_yaml, clean_yaml):
        assert doc["description"]["human"]["en_US"]
        assert doc["description"]["llm"]
        assert CJK_RE.search(doc["description"]["human"]["en_US"]) is None
        assert CJK_RE.search(doc["description"]["llm"]) is None
        for param in doc["parameters"]:
            assert param["form"] == "llm"
            assert param["label"]["en_US"]
            assert param["human_description"]["en_US"]
            assert param["llm_description"]
            for field in ("label", "human_description"):
                assert CJK_RE.search(param[field]["en_US"]) is None, param["name"]
            assert CJK_RE.search(param["llm_description"]) is None, param["name"]
        for option in [o for p in doc["parameters"] for o in p.get("options", [])]:
            assert CJK_RE.search(option["label"]["en_US"]) is None


def test_english_main_copy_has_no_chinese_outside_localization() -> None:
    manifest = yaml.safe_load((PLUGIN_DIR / "manifest.yaml").read_text(encoding="utf-8"))
    assert CJK_RE.search(manifest["description"]["en_US"]) is None
    assert CJK_RE.search(manifest["label"]["en_US"]) is None
    provider = yaml.safe_load((PLUGIN_DIR / "provider" / "table_cleaner.yaml").read_text(encoding="utf-8"))
    assert CJK_RE.search(provider["identity"]["description"]["en_US"]) is None
    assert CJK_RE.search(provider["identity"]["label"]["en_US"]) is None

    for pattern in ("*.py", "*.md"):
        for path in sorted(PLUGIN_DIR.rglob(pattern)):
            if "__pycache__" in path.parts or path.name == "README_zh_Hans.md":
                continue
            text = path.read_text(encoding="utf-8")
            assert CJK_RE.search(text) is None, f"英文主文案含中文：{path.relative_to(PLUGIN_DIR)}"
    zh_readme = (PLUGIN_DIR / "readme" / "README_zh_Hans.md").read_text(encoding="utf-8")
    assert CJK_RE.search(zh_readme) is not None


def test_requirements_keep_only_runtime_dependencies() -> None:
    lines = [
        line.strip()
        for line in (PLUGIN_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert len(lines) == 3
    joined = " ".join(lines)
    assert re.search(r"^dify_plugin>=0\.11\.2,<0\.12$", lines[0])
    assert re.search(r"^pandas>=2\.2,<4$", lines[1])
    assert re.search(r"^openpyxl>=3\.1\.5,<4$", lines[2])
    for forbidden in ("streamlit", "pillow", "polars", "duckdb", "xlrd", "git+", "http"):
        assert forbidden not in joined.lower()
    assert (PLUGIN_DIR / "main.py").is_file()
    source = (PLUGIN_DIR / "main.py").read_text(encoding="utf-8")
    assert "DifyPluginEnv" in source and "Plugin" in source


def test_plugin_source_directories_do_not_contain_dev_or_generated_cruft() -> None:
    files = {
        path.relative_to(PLUGIN_DIR).as_posix()
        for path in PLUGIN_DIR.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    }
    assert "tests" not in files
    assert all(not name.startswith("tests/") for name in files)
    assert all("/.venv/" not in f"/{name}" for name in files)
    assert "app.py" not in files and "samples" not in files
    # cleaning/ 是构建期同步产物，不入库；由 scripts/sync_dify_plugin_core.py 生成
    assert all(not name.startswith("cleaning/") for name in files)
    for required in (
        "manifest.yaml",
        "main.py",
        "provider/table_cleaner.yaml",
        "provider/table_cleaner.py",
        "tools/inspect_table.yaml",
        "tools/inspect_table.py",
        "tools/clean_table.yaml",
        "tools/clean_table.py",
        "requirements.txt",
        "README.md",
        "readme/README_zh_Hans.md",
        "PRIVACY.md",
        "_assets/icon.svg",
    ):
        assert required in files


# ---------------------------------------------------------------- inspect_table


def test_inspect_table_csv_reports_quality_in_english() -> None:
    data = _csv("order_id,note,amount\nA1,=1+1,10\nA1,=1+1,10\n A2 , padded ,20\nA3,,30\n")
    parts = _run_ok(InspectTableTool, {"file": FakeFile("orders.csv", data)})
    assert len(parts["text"]) == 1 and len(parts["json"]) == 1
    assert parts["blob"] == []
    text = parts["text"][0]
    payload = parts["json"][0]
    assert "Table Inspection Report" in text
    report_json = json.dumps(payload, ensure_ascii=False)
    assert CJK_RE.search(text) is None
    assert CJK_RE.search(report_json) is None

    assert payload["rows"] == 4
    assert payload["cols"] == 3
    assert payload["columns"] == ["order_id", "note", "amount"]
    assert payload["missing"] == {"order_id": 0, "note": 1, "amount": 0}
    assert payload["duplicate_rows"] == 1
    assert payload["suspicious"]["note"]["formula_like"] == 2
    assert payload["suspicious"]["order_id"]["leading_trailing_spaces"] == 1
    assert payload["suspicious"]["note"]["leading_trailing_spaces"] == 1
    assert payload["sheet_name"] is None
    assert payload["warnings"] == []
    assert "Duplicate" in text
    assert "Missing" in text
    assert "Warnings" in text


def test_inspect_table_xlsx_selects_sheet_and_reports_warnings() -> None:
    data = _xlsx(
        {
            "First": [["a"], ["1"]],
            "Second": [["x", "y"], ["1", "2"], ["1", "2"]],
        }
    )
    parts = _run_ok(InspectTableTool, {"file": FakeFile("book.xlsx", data), "sheet": "Second"})
    payload = parts["json"][0]
    assert payload["sheet_name"] == "Second"
    assert payload["columns"] == ["x", "y"]
    assert payload["rows"] == 2
    assert any("only" in w and "Second" in w for w in payload["warnings"])
    assert "Second" in parts["text"][0]

    default = _run_ok(InspectTableTool, {"file": FakeFile("book.xlsx", data)})
    assert default["json"][0]["sheet_name"] == "First"


def test_inspect_table_reports_gbk_merged_cells_and_header_warnings() -> None:
    gbk = _run_ok(InspectTableTool, {"file": FakeFile("gbk.csv", _csv("名称,值\n甲,1\n", encoding="gbk"))})
    gbk_warnings = gbk["json"][0]["warnings"]
    assert any("GB18030" in warning or "GBK" in warning for warning in gbk_warnings)
    assert gbk["json"][0]["rows"] == 1
    assert gbk["json"][0]["columns"] == ["名称", "值"]

    merged = _run_ok(InspectTableTool, {"file": FakeFile("merged.xlsx", _merged_xlsx())})
    merged_warnings = merged["json"][0]["warnings"]
    assert any("merged" in warning.lower() for warning in merged_warnings)

    blanks = _run_ok(InspectTableTool, {"file": FakeFile("blank.csv", _csv("a,,a\n1,2,3\n"))})
    blanks_warnings = blanks["json"][0]["warnings"]
    assert any("auto-named" in warning for warning in blanks_warnings)
    assert blanks["json"][0]["columns"] == ["a", "列2", "a.1"]


def test_inspect_table_header_row_and_csv_sheet_validation() -> None:
    data = _csv("junk\nname,amount\nA,1\n")
    parts = _run_ok(InspectTableTool, {"file": FakeFile("h.csv", data), "header_row": 2})
    assert parts["json"][0]["columns"] == ["name", "amount"]
    assert parts["json"][0]["warnings"]

    text, error = _run_error(InspectTableTool, {"file": FakeFile("h.csv", _csv("a\n1\n")), "header_row": 0})
    assert "header_row" in text
    assert error["code"] == "invalid_parameter"

    text, error = _run_error(InspectTableTool, {"file": FakeFile("h.csv", _csv("a\n1\n")), "sheet": "Sheet1"})
    assert "sheet" in text.lower() and "csv" in text.lower()
    assert error["code"] == "invalid_parameter"


def test_inspect_table_error_paths_return_english_and_no_blob() -> None:
    cases: list[tuple[dict[str, Any], str]] = [
        ({"file": FakeFile("not.txt", b"a,b\n1,2\n")}, "unsupported_file_type"),
        ({"file": FakeFile("empty.csv", b"")}, "empty_file"),
        ({"file": FakeFile("broken.xlsx", b"not a zip")}, "xlsx_corrupt"),
        ({"file": FakeFile("book.xlsx", _xlsx({"Only": [["a"], ["1"]]})), "sheet": "Missing"}, "sheet_not_found"),
        ({}, "invalid_parameter"),
        ({"file": FakeFile("bad.csv", b"a\n1\n"), "unexpected": "x"}, "invalid_parameter"),
    ]
    for params, code in cases:
        text, error = _run_error(InspectTableTool, params)
        assert error["code"] == code, (params, text)
        assert "Traceback" not in text
        assert "/home/" not in text and "C:\\" not in text


def test_inspect_table_respects_plugin_row_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_adapter, "PLUGIN_LIMITS", _adapter.PLUGIN_LIMITS.with_overrides(max_rows=2))
    text, error = _run_error(
        InspectTableTool,
        {"file": FakeFile("rows.csv", _csv("a\n1\n2\n3\n"))},
    )
    assert error["code"] == "limit_rows"
    assert "limit" in text.lower() and "2" in text


def test_error_formatter_never_leaks_chinese_for_core_timeout() -> None:
    message = _adapter.error_message(_adapter.TableError("读取超时", code="timeout", params={"seconds": 30}))
    assert "30" in message and "timed out" in message.lower()
    assert CJK_RE.search(message) is None
    generic = _adapter.error_message(_adapter.TableError("未知中文错误"))
    assert CJK_RE.search(generic) is None
    assert "failed" in generic.lower()


# ---------------------------------------------------------------- clean_table


def test_clean_table_csv_end_to_end_outputs_file_and_english_report() -> None:
    data = _csv(
        "order_id,amount,date,note\n"
        'A1,"1,000",2024-05-01,keep\n'
        'A1,"1,000",2024-05-01,keep\n'
        "A1,50,2024-05-02,first\n"
        "A2,bad,not-a-date,=1+1\n"
        "A3,20,2024-05-03,\n"
        "A4,30,2024-05-04,ok\n"
    )
    params = {
        "file": FakeFile("Orders Data.csv", data),
        "drop_duplicates": True,
        "dedupe_on_columns": "order_id",
        "drop_missing_in_columns": "note",
        "drop_columns": "date",
        "to_number_columns": "amount",
        "rename_columns": "order_id=Order ID\nnote=Note",
        "computed_columns": "double_amount=amount*2\nbad_col=missing*2",
        "order_columns": "Order ID\ndouble_amount",
        "export_format": "csv",
        "formula_mode": "quote",
    }
    parts = _run_ok(CleanTableTool, params)
    assert len(parts["blob"]) == 1
    assert len(parts["text"]) == 1 and len(parts["json"]) == 1
    blob = parts["blob"][0]
    payload = parts["json"][0]
    text = parts["text"][0]
    assert CJK_RE.search(text) is None
    assert CJK_RE.search(json.dumps(payload, ensure_ascii=False)) is None

    filename = payload["filename"]
    assert re.fullmatch(r"cleaned_Orders_Data_\d{8}T\d{6}Z\.csv", filename)
    assert blob.meta["mime_type"] == "text/csv"
    assert blob.meta["file_name"] == filename
    content = blob.message.blob
    assert content.startswith(b"\xef\xbb\xbf")

    cleaned = pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False)
    assert list(cleaned.columns) == ["Order ID", "double_amount", "amount", "Note"]
    assert cleaned["Order ID"].tolist() == ["A1", "A2", "A4"]
    assert cleaned["double_amount"].tolist() == ["2000", "", "60"]
    assert "'=1+1" in cleaned["Note"].tolist()

    assert payload["rows_before"] == 6
    assert payload["rows_after"] == 3
    assert payload["sheet_name"] is None
    assert payload["export_format"] == "csv"
    assert payload["steps"][0] == {"key": "drop_duplicates", "removed": 1}
    step_map = {step["key"]: step["removed"] for step in payload["steps"]}
    assert step_map["dedupe_on_columns"] == 1
    assert step_map["drop_missing_in_columns"] == 1
    assert any("could not be converted to numbers" in w for w in payload["warnings"])
    assert any("not created" in w and "double_amount" not in w for w in payload["warnings"])
    assert len(payload["removed_sample"]) <= 5
    assert all({"row_number", "reason", "values"} <= set(item) for item in payload["removed_sample"])
    assert payload["removed_sample"][0]["reason"] == "drop_duplicates"
    assert payload["removed_sample"][0]["row_number"] == 2
    assert "Cleaning Report" in text
    assert "Formula protection" in text and "quote" in text


def test_clean_table_exports_xlsx_and_auto_detects_format() -> None:
    data = _xlsx({"Sheet1": [["code", "value"], ["00123", "1"], ["00123", "1"], ["00456", "2"]]})
    params = {"file": FakeFile("book.xlsx", data), "drop_duplicates": True}
    parts = _run_ok(CleanTableTool, params)
    blob = parts["blob"][0]
    payload = parts["json"][0]
    assert payload["export_format"] == "xlsx"
    assert payload["sheet_name"] == "Sheet1"
    assert blob.meta["mime_type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert re.fullmatch(r"cleaned_book_\d{8}T\d{6}Z\.xlsx", payload["filename"])
    assert blob.meta["file_name"] == payload["filename"]

    from openpyxl import load_workbook

    workbook = load_workbook(io.BytesIO(blob.message.blob))
    sheet = workbook.active
    assert sheet.cell(row=2, column=1).value == "00123"

    csv_export = _run_ok(
        CleanTableTool,
        {"file": FakeFile("book.xlsx", data), "export_format": "csv"},
    )
    csv_blob = csv_export["blob"][0]
    assert csv_blob.meta["mime_type"] == "text/csv"
    assert csv_export["json"][0]["export_format"] == "csv"
    exported = pd.read_csv(io.BytesIO(csv_blob.message.blob), dtype=str, keep_default_na=False)
    assert exported["code"].tolist() == ["00123", "00123", "00456"]

    number_export = _run_ok(
        CleanTableTool,
        {"file": FakeFile("book.xlsx", data), "export_format": "xlsx", "number_mode": "number"},
    )
    workbook = load_workbook(io.BytesIO(number_export["blob"][0].message.blob))
    assert workbook.active.cell(row=2, column=1).value == 123


def test_clean_table_formula_modes_and_zwsp() -> None:
    data = _csv("a,b\n=1+1,x\n")
    quote = _run_ok(CleanTableTool, {"file": FakeFile("f.csv", data), "formula_mode": "quote"})
    assert "'=1+1" in quote["blob"][0].message.blob.decode("utf-8-sig")

    zwsp = _run_ok(CleanTableTool, {"file": FakeFile("f.csv", data), "formula_mode": "zwsp"})
    assert "\u200b=1+1" in zwsp["blob"][0].message.blob.decode("utf-8-sig")

    off_text, off_error = _run_error(CleanTableTool, {"file": FakeFile("f.csv", data), "formula_mode": "off"})
    assert off_error["code"] == "invalid_parameter" and "formula_mode" in off_text


def test_clean_table_removed_sample_is_capped_at_five_rows() -> None:
    rows = "\n".join("same,1" for _ in range(11))
    data = _csv(f"id,value\n{rows}\n")
    parts = _run_ok(CleanTableTool, {"file": FakeFile("dup.csv", data), "drop_duplicates": True})
    payload = parts["json"][0]
    assert payload["rows_before"] == 11
    assert payload["rows_after"] == 1
    assert len(payload["removed_sample"]) == 5
    assert [item["row_number"] for item in payload["removed_sample"]] == [2, 3, 4, 5, 6]


def test_clean_table_validation_errors_are_english_and_identify_parameter() -> None:
    csv_file = FakeFile("a.csv", _csv("a,b\n1,2\n"))
    cases = [
        ({"file": csv_file, "export_format": "pdf"}, "export_format"),
        ({"file": csv_file, "formula_mode": "maybe"}, "formula_mode"),
        ({"file": csv_file, "number_mode": "maybe"}, "number_mode"),
        ({"file": csv_file, "header_row": 0}, "header_row"),
        ({"file": csv_file, "rename_columns": "a\nb=c"}, "rename_columns"),
        ({"file": csv_file, "computed_columns": "x"}, "computed_columns"),
        ({"file": csv_file, "computed_columns": "x=" + "a+" * 101 + "1"}, "computed_columns"),
        ({"file": csv_file, "drop_duplicates": "maybe"}, "drop_duplicates"),
        ({"file": csv_file, "sheet": "S1"}, "sheet"),
        ({"file": csv_file, "unknown_rule": "x"}, "unknown_rule"),
        ({}, "file"),
    ]
    for params, keyword in cases:
        text, error = _run_error(CleanTableTool, params)
        assert error["code"] == "invalid_parameter", (params, text)
        assert keyword in text, (params, text)


def test_clean_table_failure_returns_no_file(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _csv("a,b\n1,2\n3,4\n")
    monkeypatch.setattr(_adapter, "PLUGIN_LIMITS", _adapter.PLUGIN_LIMITS.with_overrides(max_rows=1))
    text, error = _run_error(CleanTableTool, {"file": FakeFile("a.csv", data), "drop_duplicates": True})
    assert error["code"] == "limit_rows"
    assert "limit" in text.lower()


def test_clean_table_reading_file_blob_failure_is_english(monkeypatch: pytest.MonkeyPatch) -> None:
    class BrokenFile(FakeFile):
        @property
        def blob(self) -> bytes:
            raise ValueError("Invalid file URL 'bad': no scheme")

    text, error = _run_error(CleanTableTool, {"file": BrokenFile("a.csv", b"")})
    assert error["code"] == "file_read_failed"
    assert "file" in text.lower()
    assert "Invalid file URL" not in text


def test_real_sdk_file_can_be_constructed_for_contract() -> None:
    real = File(
        url="https://files.example.invalid/orders.csv",
        mime_type="text/csv",
        filename="orders.csv",
        extension="csv",
        size=10,
        type="document",
    )
    assert real.filename == "orders.csv"
    assert isinstance(real, FakeFile) is False
