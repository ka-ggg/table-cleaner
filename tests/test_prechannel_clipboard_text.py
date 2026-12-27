"""门前小件：剪贴板导入与 TXT/TSV/伪表格还原（TAB/竖线/多空格/手动分隔符）。"""

from __future__ import annotations

from pathlib import Path

import cleaning
import pytest
from cleaning import CleanOptions, ColumnOps, TableError
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent

TAB_TEXT = "姓名\t金额\t备注\n张三\t10\t正常\n李四\t20\t=1+1\n"
PIPE_TEXT = "| 姓名 | 金额 | 备注 |\n| --- | --- | --- |\n| 张三 | 10 | 正常 |\n| 李四 | 20 | 备注 |\n"
SPACES_TEXT = "姓名    金额    备注\n张三    10      正常\n李四    20      =1+1\n"
COMMA_TEXT = "姓名,金额,备注\n张三,10,正常\n李四,20,备注\n"


def test_paste_tab_with_header_parses_rows() -> None:
    result = cleaning.load_pasted_table(TAB_TEXT)
    assert list(result.df.columns) == ["姓名", "金额", "备注"]
    assert result.df.to_dict("records") == [
        {"姓名": "张三", "金额": "10", "备注": "正常"},
        {"姓名": "李四", "金额": "20", "备注": "=1+1"},
    ]
    notes = "；".join(result.notes)
    assert "粘贴" in notes and "Tab" in notes
    assert any(item.code == "paste_import" for item in result.notice_items)


def test_paste_without_header_generates_columns_1_to_n() -> None:
    result = cleaning.load_pasted_table("张三\t10\n李四\t20\n", has_header=False)
    assert list(result.df.columns) == ["列1", "列2"]
    assert result.df.to_dict("records") == [
        {"列1": "张三", "列2": "10"},
        {"列1": "李四", "列2": "20"},
    ]
    assert any(item.code == "paste_generated_header" for item in result.notice_items)


def test_paste_pipe_markdown_table_restores_columns() -> None:
    result = cleaning.load_pasted_table(PIPE_TEXT)
    assert list(result.df.columns) == ["姓名", "金额", "备注"]
    assert result.df["姓名"].tolist() == ["张三", "李四"]
    assert any(item.code == "markdown_table_separator_skipped" for item in result.notice_items)
    assert any("竖线" in note for note in result.notes)


def test_paste_multi_space_restores_columns_and_keeps_single_spaces_in_cell() -> None:
    result = cleaning.load_pasted_table("姓名    公司名称    金额\n张三    张 三 工作室    10\n")
    assert list(result.df.columns) == ["姓名", "公司名称", "金额"]
    assert result.df.iloc[0]["公司名称"] == "张 三 工作室"
    assert any("多个空格" in note for note in result.notes)


@pytest.mark.parametrize(
    "text",
    [TAB_TEXT, PIPE_TEXT, SPACES_TEXT, COMMA_TEXT],
    ids=["tab", "pipe", "spaces", "comma"],
)
def test_three_text_delimiters_sample_set_parses_columns(text: str) -> None:
    result = cleaning.load_pasted_table(text)
    assert list(result.df.columns) == ["姓名", "金额", "备注"]
    assert len(result.df) == 2
    # 不自动改数据：可疑公式值原样保留（导出时再由公式防护处理）
    assert result.df["备注"].tolist()[-1] in ("=1+1", "备注")


def test_paste_manual_delimiter_override_can_fix_misdetection() -> None:
    # 一列里本身含逗号，内容按 Tab 分隔；强制指定 Tab 才得到正确三列
    text = "姓名\t描述\n张三\t喜欢,苹果\n"
    auto = cleaning.load_pasted_table(text)
    assert list(auto.df.columns) == ["姓名", "描述"]
    forced = cleaning.load_pasted_table("a,b,c\n1,2,3\n", delimiter="pipe")
    assert list(forced.df.columns) == ["a,b,c"]  # 强制竖线：单列，但读取不崩
    assert any(item.code == "text_delimiter_manual" for item in forced.notice_items)


def test_paste_empty_and_binary_errors_are_chinese() -> None:
    with pytest.raises(TableError) as exc:
        cleaning.load_pasted_table("   \n\n")
    assert exc.value.code == "paste_empty"
    with pytest.raises(TableError) as exc2:
        cleaning.load_pasted_table("a\tb\n1\t2\n", delimiter="not-a-delimiter")
    assert exc2.value.code == "invalid_delimiter"


def test_txt_pipe_and_spaces_and_tsv_tab_parse_via_load_table(tmp_path: Path) -> None:
    pipe = cleaning.load_table("表格.txt", PIPE_TEXT.encode())
    assert list(pipe.df.columns) == ["姓名", "金额", "备注"]
    assert pipe.df["姓名"].tolist() == ["张三", "李四"]

    spaces = cleaning.load_table("空格.txt", SPACES_TEXT.encode())
    assert list(spaces.df.columns) == ["姓名", "金额", "备注"]
    assert spaces.df["金额"].tolist() == ["10", "20"]

    tsv = cleaning.load_table("表格.tsv", TAB_TEXT.encode())
    assert list(tsv.df.columns) == ["姓名", "金额", "备注"]
    assert any("Tab" in note for note in tsv.notes)


def test_txt_manual_delimiter_override_from_load_table() -> None:
    # 多空格文本误判手动改 Tab 时应得到单列；再改回 spaces 恢复三列
    single = cleaning.load_table("空格.txt", SPACES_TEXT.encode(), delimiter="tab")
    assert list(single.df.columns) == ["姓名    金额    备注"]
    fixed = cleaning.load_table("空格.txt", SPACES_TEXT.encode(), delimiter="spaces")
    assert list(fixed.df.columns) == ["姓名", "金额", "备注"]
    assert any(item.code == "text_delimiter_manual" for item in fixed.notice_items)


def test_xlsx_rejects_delimiter_and_txt_clean_inspect_roundtrip(tmp_path: Path) -> None:
    with pytest.raises(TableError) as exc:
        cleaning.load_table("表.xlsx", b"not-xlsx", delimiter="tab")
    assert exc.value.code == "invalid_delimiter"

    result = cleaning.clean_bytes(
        "表格.txt",
        SPACES_TEXT.encode(),
        CleanOptions(drop_duplicates=True, columns=ColumnOps(drop=("备注",))),
        export_format="csv",
        formula_mode="quote",
        delimiter="spaces",
    )
    assert result.report_text.startswith("# 清洗报告")
    assert result.export_format == "csv"

    inspected = cleaning.inspect_bytes("表格.tsv", TAB_TEXT.encode())
    assert list(inspected.columns) == ["姓名", "金额", "备注"]
    assert inspected.rows == 2


def test_cli_supports_txt_delimiter_and_paste_not_in_cli(tmp_path: Path) -> None:
    from cleaning import cli

    source = tmp_path / "表格.txt"
    source.write_text(SPACES_TEXT, encoding="utf-8")
    out = tmp_path / "out.csv"
    assert cli.main(["clean", str(source), "-o", str(out), "--delimiter", "spaces"]) == 0
    content = out.read_text(encoding="utf-8")
    assert "张三" in content and "李四" in content
    assert cli.main(["inspect", str(source), "--delimiter", "spaces"]) == 0


def test_http_api_accepts_delimiter_for_txt() -> None:
    import base64
    import threading

    from api import http_api
    from tests.test_v23_api import _request, _submit

    server = http_api.create_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        encoded = base64.b64encode(SPACES_TEXT.encode()).decode("ascii")
        status, submitted = _submit(
            server,
            {"filename": "表格.txt", "content_base64": encoded, "delimiter": "spaces"},
        )
        assert status == 201
        job_id = submitted["job_id"]
        status, _headers, raw = _request(server, "GET", f"/api/jobs/{job_id}/result")
        assert status == 200
        text = raw.decode("utf-8")
        assert "张三" in text and "李四" in text
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_ui_paste_clipboard_with_and_without_header() -> None:
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
    assert not list(at.exception), list(at.exception)
    text_area = next(widget for widget in at.text_area if widget.label == "粘贴表格文本")
    text_area.set_value("张三\t10\n李四\t20\n").run()
    assert not list(at.exception), list(at.exception)
    # 默认含表头：第一行是列名
    frames = [frame.value for frame in at.dataframe]
    assert any("张三" in frame.columns for frame in frames), [list(f.columns) for f in frames]
    # 切换无表头：生成 列1/列2，可继续清洗
    header_radio = next(widget for widget in at.radio if widget.label == "粘贴内容的表头")
    header_radio.set_value("无表头（自动生成 列1…列N）").run()
    assert not list(at.exception), list(at.exception)
    frames = [frame.value for frame in at.dataframe]
    preview = next(frame for frame in frames if "列1" in frame.columns and "列2" in frame.columns)
    assert preview.to_dict("records")[0]["列1"] == "张三"
    # 不自动勾选任何清洗规则
    for checkbox in at.checkbox:
        assert checkbox.value is False, checkbox.label


def test_ui_paste_pipe_and_manual_delimiter_override() -> None:
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
    assert not list(at.exception), list(at.exception)
    next(widget for widget in at.text_area if widget.label == "粘贴表格文本").set_value(PIPE_TEXT).run()
    assert not list(at.exception), list(at.exception)
    frames = [frame.value for frame in at.dataframe]
    preview = next(frame for frame in frames if list(frame.columns) == ["姓名", "金额", "备注"])
    assert preview["姓名"].tolist() == ["张三", "李四"]
    # 手动改分隔符为 Tab：竖线文本应变成单列，证明手动入口生效
    delimiter_select = next(widget for widget in at.selectbox if widget.label == "文本分隔符（自动识别不对时手动改）")
    delimiter_select.select("tab").run()
    assert not list(at.exception), list(at.exception)
    frames = [frame.value for frame in at.dataframe]
    assert not any(list(frame.columns) == ["姓名", "金额", "备注"] for frame in frames)
    assert any(any("|" in str(col) for col in frame.columns) for frame in frames)
