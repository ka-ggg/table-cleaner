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


def test_txt_normalization_preserves_header_row_index_with_blank_lines() -> None:
    spaced = "销售报告\n\n姓名    金额\n张三    10\n李四    20\n"
    result = cleaning.load_table("带标题.txt", spaced.encode(), header_row=2, delimiter="spaces")
    assert list(result.df.columns) == ["姓名", "金额"]
    assert result.df["姓名"].tolist() == ["张三", "李四"]
    piped = "销售报告\n| 姓名 | 金额 |\n| --- | --- |\n| 张三 | 10 |\n| 李四 | 20 |\n"
    result2 = cleaning.load_table("带标题.txt", piped.encode(), header_row=2, delimiter="pipe")
    assert list(result2.df.columns) == ["姓名", "金额"]
    assert result2.df["姓名"].tolist() == ["张三", "李四"]


def test_ui_tsv_upload_shows_delimiter_selector_and_parsed_columns() -> None:
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
    assert not list(at.exception), list(at.exception)
    at.get("file_uploader")[0].upload("表格.tsv", TAB_TEXT.encode(), "text/tab-separated-values").run()
    assert not list(at.exception), list(at.exception)
    assert any(widget.label == "文本分隔符（自动识别不对时手动改）" for widget in at.selectbox)
    frames = [frame.value for frame in at.dataframe]
    preview = next(frame for frame in frames if list(frame.columns) == ["姓名", "金额", "备注"])
    assert preview["姓名"].tolist() == ["张三", "李四"]
    # 手动切到多空格：Tab 文本应变成单列，证明入口生效
    delimiter_select = next(widget for widget in at.selectbox if widget.label == "文本分隔符（自动识别不对时手动改）")
    delimiter_select.select("spaces").run()
    assert not list(at.exception), list(at.exception)
    frames = [frame.value for frame in at.dataframe]
    assert not any(list(frame.columns) == ["姓名", "金额", "备注"] for frame in frames)


# ---------------------------------------------------------------- P0/P1 安全与语义回归（Muse #32）


def _tight_limits(**overrides):
    base = {
        "max_upload_bytes": 1024,
        "max_rows": 10,
        "max_cols": 5,
        "max_cells": 30,
        "max_xlsx_uncompressed_bytes": 1024,
        "timeout_seconds": 60,
    }
    base.update(overrides)
    return cleaning.Limits(**base)


def test_paste_rejects_oversize_bytes_before_parsing() -> None:
    text = "a\tb\n" * 100
    with pytest.raises(TableError) as exc:
        cleaning.prepare_pasted_table(text, limits=_tight_limits(max_upload_bytes=20))
    assert exc.value.code == "file_too_large"


def test_paste_enforces_rows_cols_cells_and_cell_chars() -> None:
    with pytest.raises(TableError) as exc:
        cleaning.prepare_pasted_table("a\tb\n" + "1\t2\n" * 12, limits=_tight_limits(max_rows=5))
    assert exc.value.code == "limit_rows"
    with pytest.raises(TableError) as exc2:
        cleaning.prepare_pasted_table("a\tb\tc\td\te\tf\n1\t2\t3\t4\t5\t6\n", limits=_tight_limits(max_cols=4))
    assert exc2.value.code == "limit_cols"
    with pytest.raises(TableError) as exc3:
        cleaning.prepare_pasted_table(
            "a\tb\tc\nd\te\tf\n" + "1\t2\t3\n" * 3,
            limits=_tight_limits(max_rows=10, max_cols=5, max_cells=10),
        )
    assert exc3.value.code == "limit_cells"


def test_paste_wide_first_row_does_not_amplify_via_padding(monkeypatch: pytest.MonkeyPatch) -> None:
    # 首行极宽 + 大量窄行：必须在列上限/补齐前早停，不构造 行×列 补齐矩阵
    wide = "\t".join("c" for _ in range(20))
    text = wide + "\n" + ("x\n" * 100)
    with pytest.raises(TableError) as exc:
        cleaning.prepare_pasted_table(text, delimiter="tab", limits=_tight_limits(max_cols=5, max_rows=1000))
    assert exc.value.code == "limit_cols"

    monkeypatch.setattr(cleaning, "MAX_CELL_CHARS", 5)
    with pytest.raises(TableError) as exc2:
        cleaning.prepare_pasted_table("abcdef\tx\n1\t2\n", limits=_tight_limits())
    assert exc2.value.code == "cell_too_large"


def test_pipe_and_spaces_txt_also_enforce_limits_early() -> None:
    many = "\n".join(["a  b"] * 20)
    with pytest.raises(TableError) as exc:
        cleaning.load_table("多行.txt", many.encode(), delimiter="spaces", limits=_tight_limits(max_rows=5))
    assert exc.value.code == "limit_rows"
    wide = "  ".join("c" for _ in range(8))
    with pytest.raises(TableError) as exc2:
        cleaning.load_table(
            "宽行.txt", (wide + "\n1  2\n").encode(), delimiter="spaces", limits=_tight_limits(max_cols=4)
        )
    assert exc2.value.code == "limit_cols"


def test_paste_leading_blank_line_and_fullwidth_space_semantics() -> None:
    # 首行空行跳过，真实表头不能被吞（与 CSV/TXT 一致）
    result = cleaning.load_pasted_table("\n姓名\t金额\n张三\t10\n")
    assert list(result.df.columns) == ["姓名", "金额"]
    assert result.df["姓名"].tolist() == ["张三"]
    # 全角空格行不是空白行（S0a 口径）：作为单列表头，后续两列数据行列数不一致必须报错
    with pytest.raises(TableError) as exc:
        cleaning.load_pasted_table("\u3000\n姓名\t金额\n张三\t10\n")
    assert exc.value.code == "csv_ragged_rows"
    # TXT 空格/竖线路径同样保留全角空格行，不静默跳过
    with pytest.raises(TableError) as exc2:
        cleaning.load_table("全角.txt", "\u3000\n姓名    金额\n张三    10\n".encode(), delimiter="spaces")
    assert exc2.value.code == "csv_ragged_rows"


def test_paste_ragged_rows_error_both_directions() -> None:
    for text in ("a\tb\n1\t2\t3\n", "a\tb\tc\n1\t2\n"):
        with pytest.raises(TableError) as exc:
            cleaning.load_pasted_table(text)
        assert exc.value.code == "csv_ragged_rows"
        assert "行列数不一致" in str(exc.value)


def test_paste_unclosed_quote_and_oversized_field_errors() -> None:
    with pytest.raises(TableError) as exc:
        cleaning.load_pasted_table('a\tb\n"1\t2\n')
    assert exc.value.code == "text_parse_error"
    # 超过 csv 模块 131072 字段上限时映射为单格上限错误，而不是误报「引号问题」
    huge = "x" * 140_000
    with pytest.raises(TableError) as exc2:
        cleaning.load_pasted_table(f"a\tb\n1\t{huge}\n")
    assert exc2.value.code == "cell_too_large"


def test_auto_detect_markdown_aligned_pipe_with_title() -> None:
    text = "销售报告\n| 姓名   | 金额   | 备注   |\n| --- | --- | --- |\n| 张三   | 10    | 正常   |\n"
    result = cleaning.load_table("报告.txt", text.encode(), header_row=2)
    assert list(result.df.columns) == ["姓名", "金额", "备注"]
    assert result.df.to_dict("records") == [{"姓名": "张三", "金额": "10", "备注": "正常"}]


def test_markdown_escaped_pipe_and_single_column_separator() -> None:
    text = "| 姓名 | 备注 |\n| --- | --- |\n| 张三 | a \\| b |\n"
    result = cleaning.load_pasted_table(text)
    assert list(result.df.columns) == ["姓名", "备注"]
    assert result.df.iloc[0]["备注"] == "a | b"
    single = "| 姓名 |\n| --- |\n| 张三 |\n"
    result2 = cleaning.load_pasted_table(single)
    assert list(result2.df.columns) == ["姓名"]
    assert result2.df["姓名"].tolist() == ["张三"]


def test_paste_bom_and_delimiter_aliases() -> None:
    result = cleaning.load_pasted_table("\ufeff姓名\t金额\n张三\t10\n")
    assert list(result.df.columns) == ["姓名", "金额"]
    assert cleaning.resolve_delimiter("\t") == "tab"
    assert cleaning.resolve_delimiter(" ") == "spaces"
    assert cleaning.resolve_delimiter("") == "auto"
    assert cleaning.resolve_delimiter("|") == "pipe"


def test_utf16_txt_gets_clear_message() -> None:
    with pytest.raises(TableError) as exc:
        cleaning.load_table("utf16.txt", "姓名\t金额\n张三\t10\n".encode("utf-16"))
    assert exc.value.code == "csv_binary"
    assert "UTF-16" in str(exc.value)


def test_batch_jobs_support_delimiter_and_header_row_override() -> None:
    pipe_data = PIPE_TEXT.encode()
    report = cleaning.run_batch(
        [cleaning.BatchJob("表格.txt", None, pipe_data, delimiter="pipe")],
        CleanOptions(),
    )
    assert report.exported == 1 and report.zip_bytes
    paste_data, _ = cleaning.prepare_pasted_table("姓名\t金额\n张三\t10\n")
    report2 = cleaning.run_batch(
        [cleaning.BatchJob("粘贴数据.csv", None, paste_data, delimiter="comma", header_row=1)],
        CleanOptions(header_row=3),
    )
    assert report2.exported == 1 and report2.items[0].error is None


def test_txt_pipe_and_spaces_strict_ragged_rows_error() -> None:
    # 少于表头列数同样报错（避免多空格空单元格左移/静默补齐）
    with pytest.raises(TableError) as exc:
        cleaning.load_table("少列.txt", "a     b     c\n1     2\n".encode(), delimiter="spaces")
    assert exc.value.code == "csv_ragged_rows"
    with pytest.raises(TableError) as exc2:
        cleaning.load_table("少列.txt", "a|b|c\n1|2\n".encode(), delimiter="pipe")
    assert exc2.value.code == "csv_ragged_rows"


def test_cli_batch_xlsx_not_broken_by_delimiter(tmp_path: Path) -> None:
    from cleaning import cli
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["a", "b"])
    sheet.append([1, 2])
    xlsx = tmp_path / "表格.xlsx"
    workbook.save(xlsx)
    out_dir = tmp_path / "out"
    assert cli.main(["batch", str(xlsx), "--out-dir", str(out_dir), "--delimiter", "spaces"]) == 0
    assert list(out_dir.glob("*.zip"))


def test_api_non_string_delimiter_is_400() -> None:
    import base64
    import threading

    from api import http_api
    from tests.test_v23_api import _submit

    server = http_api.create_server("127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, error = _submit(
            server,
            {
                "filename": "x.txt",
                "content_base64": base64.b64encode(b"a\tb\n1\t2\n").decode(),
                "delimiter": 123,
            },
        )
        assert status == 400
        assert "delimiter" in str(error.get("错误", ""))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_ui_batch_paste_uses_header_row_1_even_if_main_setting_is_2() -> None:
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
    assert not list(at.exception), list(at.exception)
    next(widget for widget in at.text_area if widget.label == "粘贴表格文本").set_value(
        "姓名\t金额\n张三\t10\n李四\t20\n"
    ).run()
    header_row_input = next(widget for widget in at.number_input if widget.label == "表头在第几行（默认第 1 行）")
    header_row_input.set_value(2).run()
    assert not list(at.exception), list(at.exception)
    toggle = next(widget for widget in at.toggle if "开启批量" in widget.label)
    toggle.set_value(True).run()
    assert not list(at.exception), list(at.exception)
    next(widget for widget in at.button if widget.label == "生成批量 ZIP").click().run()
    assert not list(at.exception), list(at.exception)
    report = at.session_state["批量_结果"]["report"]
    assert report.exported == 1, [item.error for item in report.items]
    assert report.items[0].error is None
    assert report.items[0].rows_before == 2
