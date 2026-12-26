"""v2.5.1 止血回归：公网资源上限、P1 静默数据错位四件与 Phase 1 事实核对。

每个 P0/P1 都用可复跑的 PoC 断言，而不是只查「限额有数值」：
- 参差 CSV（P0-1）：宽行在 pandas 之前按 limit_cols 拒绝；首行多字段给中文报错，
  不静默吞列；引号内逗号、短行、多行表头保持正常。
- 批量总量 + maxUploadSize（P0-2）：批量项数/总字节上限，配置与侧栏硬顶一致。
- 侧栏硬顶（P0-3）：五项 max_value 有硬顶、超时有下限（部署默认 0 除外）。
- P1 四件：首行错位、转日期三连、批量内容指纹、XLSX 非字符串表头。
"""

from __future__ import annotations

import datetime as dt
import time
import tomllib
from io import BytesIO
from pathlib import Path

import cleaning
import pandas as pd
import pytest
from cleaning.errors import TableError

PROJECT_ROOT = Path(__file__).resolve().parent.parent

try:
    import streamlit  # noqa: F401
    from streamlit.testing import v1 as streamlit_testing
except ImportError as exc:  # pragma: no cover - 环境缺依赖时明确跳过界面部分
    missing = getattr(exc, "name", None) or str(exc)
    pytest.skip(
        f"界面测试需要 streamlit，但导入失败（{missing}）；先 pip install -r requirements-dev.txt 再跑。",
        allow_module_level=True,
    )

AppTest = streamlit_testing.AppTest

if not hasattr(streamlit_testing.element_tree, "FileUploader"):
    pytest.skip(
        "当前 Streamlit 的 AppTest 不支持 file_uploader，界面测试跳过。",
        allow_module_level=True,
    )

import app as app_module  # noqa: E402

from ui_selectors import _button, _by_label  # noqa: E402


def _csv(text: str) -> bytes:
    return text.encode("utf-8-sig")


@pytest.fixture(scope="module")
def app():
    def _new():
        at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
        assert not list(at.exception), list(at.exception)
        return at

    return _new


# ---------------------------------------------------------------- P0-1 参差 CSV


def test_ragged_csv_wide_row_still_rejected_before_pandas(monkeypatch: pytest.MonkeyPatch) -> None:
    """50 万字段 / 3.8MB 级宽行在 pandas 之前按 limit_cols 拒绝（#26 回流守卫 PoC）。"""
    data = b"a,b\n" + b"," * 500_000 + b"\n"
    assert len(data) < cleaning.MAX_UPLOAD_BYTES
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("wide row must not reach pandas"))
    started = time.monotonic()
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("宽行.csv", data)
    assert excinfo.value.code == "limit_cols"
    assert excinfo.value.params["cols"] == cleaning.Limits.from_env().max_cols + 1
    assert time.monotonic() - started < 5


def test_csv_first_row_with_extra_fields_is_rejected_not_shifted(monkeypatch: pytest.MonkeyPatch) -> None:
    """`a,b\n1,2,3` 以前会变成 a=2,b=3（首列被当索引吞掉）；现在必须中文报错。"""
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("ragged CSV must not reach pandas"))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("错位.csv", _csv("a,b\n1,2,3\n"))
    error = excinfo.value
    assert error.code == "csv_ragged_rows"
    assert error.params == {"row": 1, "cols": 3, "header_cols": 2}
    assert "表头有 2 列" in str(error) and "3 个字段" in str(error)


def test_csv_ragged_row_reports_row_and_trailing_comma() -> None:
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("第二行.csv", _csv("a,b\n1,2\n3,4,5\n"))
    assert excinfo.value.code == "csv_ragged_rows"
    assert excinfo.value.params["row"] == 2
    assert excinfo.value.params["cols"] == 3

    # 行尾多一个逗号也是多一列；以前会被静默吞掉
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("尾逗号.csv", _csv("a,b\n1,2,\n"))
    assert excinfo.value.code == "csv_ragged_rows"


def test_csv_ragged_check_uses_real_header_row_and_ignores_title_row() -> None:
    """表头在第 2 行时，第 1 行标题即使更宽也不算参差；数据行比表头宽才报错。"""
    loaded = cleaning.load_table("标题.csv", _csv("标题,很长,的一行\na,b\n1,2\n"), header_row=2)
    assert loaded.df.shape == (1, 2)
    assert list(loaded.df.columns) == ["a", "b"]

    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("标题.csv", _csv("标题\na,b\n1,2,3\n"), header_row=2)
    assert excinfo.value.code == "csv_ragged_rows"
    assert excinfo.value.params == {"row": 1, "cols": 3, "header_cols": 2}


def test_csv_ragged_row_with_field_over_csv_size_limit_still_rejected(monkeypatch) -> None:
    """L3-1：字段超过 csv.field_size_limit（默认 131072）时不能绕过参差预检被 pandas 静默丢列。"""
    data = b"a,b\n1,2," + b"y" * 200_000 + b"\n"
    monkeypatch.setattr(pd, "read_csv", lambda *a, **k: pytest.fail("ragged CSV must not reach pandas"))
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("长字段.csv", data)
    assert excinfo.value.code == "csv_ragged_rows"
    assert excinfo.value.params == {"row": 1, "cols": 3, "header_cols": 2}


def test_csv_long_field_with_matching_width_reaches_cell_length_guard() -> None:
    """字段超过 csv 默认字段上限但列数一致：应走到单格长度校验，不被误报参差也不静默丢内容。"""
    long_value = "y" * 200_000
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("长字段.csv", _csv(f"a,b\n1,{long_value}\n"))
    assert excinfo.value.code == "cell_too_large"
    assert excinfo.value.params["length"] == 200_000


def test_csv_blank_and_whitespace_lines_before_header_follow_pandas() -> None:
    """L3-2：开头空行/纯空白行与 pandas skip_blank_lines 一致，不误报参差。"""
    for leading in ("\n", " \n", "\t \n", "\n\n  \n"):
        loaded = cleaning.load_table("空行.csv", _csv(leading + "a,b\n1,2\n"))
        assert loaded.df.shape == (1, 2), (leading, loaded.df)
        assert list(loaded.df.columns) == ["a", "b"]

    # 空行夹在标题行与表头之间：表头在第 2 个非空行
    loaded = cleaning.load_table("标题空行.csv", _csv("标题\n\na,b\n1,2\n"), header_row=2)
    assert loaded.df.shape == (1, 2)
    assert list(loaded.df.columns) == ["a", "b"]

    # 数据行里的空行被跳过；表头行 2 取数据行时与基线一样报无数据行
    loaded = cleaning.load_table("数据空行.csv", _csv("a,b\n1,2\n\n3,4\n"))
    assert loaded.df.shape == (2, 2)
    assert loaded.df["a"].tolist() == ["1", "3"]

    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("表头第二行.csv", _csv("\na,b\n1,2\n"), header_row=2)
    assert excinfo.value.code == "no_data_rows"

    # 空白行不占数据行号：skipped 后第一条数据就是 row=1
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("空白后参差.csv", _csv("a,b\n   \n1,2,3\n"))
    assert excinfo.value.code == "csv_ragged_rows"
    assert excinfo.value.params == {"row": 1, "cols": 3, "header_cols": 2}


@pytest.mark.parametrize("blank_char", ["\u3000", "\xa0", "\x0b", "\x0c", "\u2028"])
def test_csv_non_pandas_whitespace_first_line_is_not_blank(blank_char: str) -> None:
    """Muse P1：pandas skip_blank_lines 只认空格/Tab；全角空格等行会被当成表头。

    扫描器若把它们当空白跳过，会放行随后字段更多的行，pandas 只发 ParserWarning
    静默截断（丢列）。修法：空白判定只认 ' ' 与 '\\t'，与 pandas 对齐 → 报 csv_ragged_rows。
    """
    data = _csv(f"{blank_char}\na,b\n1,2\n")
    with pytest.raises(TableError) as excinfo:
        cleaning.load_table("非空白首行.csv", data)
    assert excinfo.value.code == "csv_ragged_rows"
    assert excinfo.value.params == {"row": 1, "cols": 2, "header_cols": 1}

    # 表头在第 2 行时与 pandas 一致：第一行是 1 列表头、第二行是 2 列表头
    loaded = cleaning.load_table("非空白首行.csv", data, header_row=2)
    assert loaded.df.shape == (1, 2)
    assert list(loaded.df.columns) == ["a", "b"]


def test_csv_quoted_commas_and_short_rows_are_still_valid() -> None:
    loaded = cleaning.load_table("引号.csv", _csv('a,b\n"1,2",3\n"x\ny",z\n'))
    assert loaded.df.shape == (2, 2)
    assert loaded.df.iloc[0, 0] == "1,2"
    assert loaded.df.iloc[1, 0] == "x\ny"

    short = cleaning.load_table("短行.csv", _csv("a,b\n1\n2,3\n"))
    assert short.df.shape == (2, 2)
    assert short.df.iloc[0, 0] == "1"
    assert pd.isna(short.df.iloc[0, 1])
    assert short.df.iloc[1].tolist() == ["2", "3"]


# ---------------------------------------------------------------- P0-2/P0-3 限额


def test_streamlit_max_upload_size_is_set_to_hard_cap() -> None:
    config = tomllib.loads((PROJECT_ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
    assert config["server"]["maxUploadSize"] == app_module.HARD_MAX_UPLOAD_MB


def test_batch_limit_error_counts_jobs_and_total_bytes() -> None:
    assert app_module._batch_limit_error(app_module.BATCH_MAX_JOBS, app_module.BATCH_MAX_TOTAL_BYTES) is None
    too_many = app_module._batch_limit_error(app_module.BATCH_MAX_JOBS + 1, 1)
    assert too_many and f"最多处理 {app_module.BATCH_MAX_JOBS} 项" in too_many
    too_big = app_module._batch_limit_error(1, app_module.BATCH_MAX_TOTAL_BYTES + 1)
    assert too_big and "总大小" in too_big


def test_sidebar_limit_inputs_have_hard_caps(app) -> None:
    # 冻结规格值写死断言：防止把 app.py 常量改大后测试仍与常量自比而静默放行（L5-1）
    assert app_module.HARD_MAX_UPLOAD_MB == 20
    assert app_module.HARD_MAX_ROWS == 1_000_000
    assert app_module.HARD_MAX_COLS == 2_000
    assert app_module.HARD_MAX_CELLS == 4_000_000
    assert app_module.HARD_MAX_XLSX_MB == 400
    assert app_module.HARD_MAX_TIMEOUT_SECONDS == 300
    assert app_module.BATCH_MAX_JOBS == 20
    assert app_module.BATCH_MAX_TOTAL_BYTES == 30 * 1024 * 1024

    at = app()
    inputs = {widget.label: widget for widget in at.number_input}
    assert inputs["上传文件上限（MB）"].max == 20
    assert inputs["单表行数上限"].max == 1_000_000
    assert inputs["单表列数上限"].max == 2_000
    assert inputs["单元格总数上限"].max == 4_000_000
    assert inputs["XLSX 解压后上限（MB）"].max == 400
    timeout = inputs["处理超时（秒）"]
    assert timeout.min == 1
    assert timeout.max == 300


def test_timeout_label_only_advertises_zero_when_deployment_allows_it() -> None:
    """L2-3：默认部署下限是 1 秒，标签不能写「0 = 不限」；只有部署默认 0 时才允许。"""
    assert app_module._timeout_label(60) == "处理超时（秒）"
    assert app_module._timeout_label(0) == "处理超时（秒，0 = 不限）"


def test_sidebar_caps_follow_larger_deployment_defaults() -> None:
    """L2-2：env 默认值高于硬顶时，控件上限和说明文字都以 env 为准。"""
    defaults = cleaning.Limits(
        max_upload_bytes=50 * 1024 * 1024,
        max_rows=2_000_000,
        max_cols=3_000,
        max_cells=5_000_000,
        max_xlsx_uncompressed_bytes=500 * 1024 * 1024,
        timeout_seconds=500,
    )
    assert app_module._sidebar_caps(defaults) == (50, 2_000_000, 3_000, 5_000_000, 500, 500)


def test_sidebar_hard_cap_respects_larger_deployment_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """部署方 env 把默认值设得比硬顶大时，控件不能因 value > max_value 打红，说明也同步。"""
    monkeypatch.setattr(cleaning, "MAX_ROWS", app_module.HARD_MAX_ROWS * 2)
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
    assert not list(at.exception), list(at.exception)
    widget = _by_label(at.number_input, "单表行数上限")
    assert widget.value == app_module.HARD_MAX_ROWS * 2
    assert widget.max == app_module.HARD_MAX_ROWS * 2
    captions = [str(caption.value) for caption in at.caption]
    assert any("行 ≤2,000,000" in text for text in captions), captions
    assert any("上传 ≤20 MB" in text for text in captions), captions


def test_batch_over_job_cap_is_rejected_before_processing(app) -> None:
    at = app()
    at.get("file_uploader")[0].upload("主.csv", _csv("a\n1\n"), "text/csv").run()
    _by_label(at.toggle, "开启批量").set_value(True).run()
    too_many = [(f"f{index}.csv", _csv("a\n1\n"), "text/csv") for index in range(app_module.BATCH_MAX_JOBS)]
    _by_label(at.get("file_uploader"), "一次上传多个").set_value(too_many).run()
    assert not list(at.exception)
    errors = [str(error.value) for error in at.error]
    assert any(f"最多处理 {app_module.BATCH_MAX_JOBS} 项" in text for text in errors), errors
    assert not any(button.label == "生成批量 ZIP" for button in at.get("button"))


# ---------------------------------------------------------------- P1-4 首行错位已由前端覆盖，这里补报告口径


def test_ragged_csv_error_survives_clean_bytes_api() -> None:
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_bytes("错位.csv", _csv("a,b\n1,2,3\n"), cleaning.CleanOptions())
    assert excinfo.value.code == "csv_ragged_rows"
    # 错误信息里不能把原生英文堆栈或索引错位后的值（2,3）泄露出来
    assert "2,3" not in str(excinfo.value)


# ---------------------------------------------------------------- P1-5 转日期三连


@pytest.mark.parametrize("text", ["-5", "00123", "13:00"])
def test_date_conversion_keeps_non_date_text_and_counts_failure(text: str) -> None:
    converted, failed = cleaning.convert_to_date(pd.Series([text]))
    assert failed == 1
    assert converted.tolist() == [text]


def test_date_conversion_does_not_crash_on_negative_year() -> None:
    converted, failed = cleaning.convert_to_date(pd.Series(["-5", "2024-05-01"]))
    assert failed == 1
    assert converted.iloc[0] == "-5"
    assert converted.iloc[1] == dt.date(2024, 5, 1)


def test_date_conversion_valid_formats_still_work() -> None:
    dates = pd.Series(["2024-05-01", "2024/5/2"])
    converted, failed = cleaning.convert_to_date(dates)
    assert failed == 0
    assert converted.tolist() == [dt.date(2024, 5, 1), dt.date(2024, 5, 2)]

    with_time = pd.Series(["2024-05-01 13:00", "2024-05-02T10:00:00"])
    converted, failed = cleaning.convert_to_date(with_time)
    assert failed == 0
    assert converted.tolist() == [
        pd.Timestamp("2024-05-01 13:00:00"),
        pd.Timestamp("2024-05-02 10:00:00"),
    ]


def test_date_conversion_keeps_unparseable_chinese_date_and_counts_it() -> None:
    """pandas 当前不认中文年月日；保持既有行为（保留原文并计入失败），不静默变错。"""
    converted, failed = cleaning.convert_to_date(pd.Series(["2024年5月1日"]))
    assert failed == 1
    assert converted.tolist() == ["2024年5月1日"]


@pytest.mark.parametrize("text", ["2024.05.01", "2024.5.1", "20240501"])
def test_date_conversion_accepts_dot_and_compact_full_dates(text: str) -> None:
    """L1-2：基线能转换的完整年月日写法（点号/紧凑 8 位）不能被新守卫误拒。"""
    converted, failed = cleaning.convert_to_date(pd.Series([text]))
    assert failed == 0
    assert converted.iloc[0] == dt.date(2024, 5, 1)


@pytest.mark.parametrize("text", ["12345678", "00010101", "20241340", "2024-13-40"])
def test_date_conversion_still_keeps_bad_numeric_and_dates(text: str) -> None:
    converted, failed = cleaning.convert_to_date(pd.Series([text]))
    assert failed == 1
    assert converted.tolist() == [text]


def test_date_conversion_report_lists_kept_values() -> None:
    report = cleaning.clean_table(
        pd.DataFrame({"日期": ["00123", "-5", "13:00", "2024-05-01"], "金额": [1, 2, 3, 4]}),
        cleaning.CleanOptions(columns=cleaning.ColumnOps(to_date=("日期",))),
    )
    text = "；".join(report.notes)
    assert "转日期时有 3 个单元格没转成功" in text
    assert "00123" in text and "-5" in text  # 提示里最多列 2 个例子，够定位即可
    assert report.df["日期"].iloc[3] == dt.date(2024, 5, 1)

    single = cleaning.clean_table(
        pd.DataFrame({"日期": ["13:00"]}),
        cleaning.CleanOptions(columns=cleaning.ColumnOps(to_date=("日期",))),
    )
    assert any("13:00" in note and "没转成功" in note for note in single.notes)


# ---------------------------------------------------------------- P1-6 批量内容指纹


def test_batch_signature_changes_when_same_name_and_size_content_changes() -> None:
    options = cleaning.CleanOptions()
    first = app_module.batch_signature(
        [cleaning.BatchJob("同名.csv", None, b"a,b\n1,2\n")], options, "CSV", "quote", "text"
    )
    second = app_module.batch_signature(
        [cleaning.BatchJob("同名.csv", None, b"a,b\n3,4\n")], options, "CSV", "quote", "text"
    )
    same = app_module.batch_signature(
        [cleaning.BatchJob("同名.csv", None, b"a,b\n1,2\n")], options, "CSV", "quote", "text"
    )
    assert first == same
    assert first != second


def test_batch_old_zip_invalidated_when_same_size_content_swapped(app) -> None:
    at = app()
    at.get("file_uploader")[0].upload("主.csv", _csv("a\n1\n"), "text/csv").run()
    _by_label(at.toggle, "开启批量").set_value(True).run()
    batch_uploader = _by_label(at.get("file_uploader"), "一次上传多个")
    batch_uploader.set_value([("同.csv", _csv("a,b\n1,2\n"), "text/csv")]).run()
    _by_label(at.button, "生成批量 ZIP").click().run()
    assert "批量_结果" in at.session_state

    batch_uploader.set_value([("同.csv", _csv("a,b\n3,4\n"), "text/csv")]).run()
    assert not list(at.exception)
    assert "批量_结果" not in at.session_state


# ---------------------------------------------------------------- P1-7 XLSX 非字符串表头


def test_xlsx_numeric_and_date_headers_become_usable_strings() -> None:
    frame = pd.DataFrame([[1, "x"], [2, "y"]], columns=[123, pd.Timestamp("2024-05-01")])
    loaded = cleaning.load_table("表头.xlsx", cleaning.to_xlsx_bytes(frame))
    assert [str(column) for column in loaded.df.columns] == ["123", "2024-05-01"]
    assert all(isinstance(column, str) for column in loaded.df.columns)

    report = cleaning.clean_table(
        loaded.df,
        cleaning.CleanOptions(columns=cleaning.ColumnOps(rename=(("123", "编号"),), to_number=("2024-05-01",))),
    )
    assert list(report.df.columns) == ["编号", "2024-05-01"]
    assert not any("不存在" in note for note in report.notes), report.notes


def test_xlsx_integer_valued_float_header_renders_without_dot_zero() -> None:
    """L3-4：表头行同时含整数和小数时，pandas 把整数表头提升成 2024.0；应还原成可见的 2024。"""
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.append([2024, 1.5])
    sheet.append([1, 2])
    buffer = BytesIO()
    workbook.save(buffer)
    loaded = cleaning.load_table("混合数字表头.xlsx", buffer.getvalue())
    assert list(loaded.df.columns) == ["2024", "1.5"]

    report = cleaning.clean_table(
        loaded.df,
        cleaning.CleanOptions(columns=cleaning.ColumnOps(rename=(("2024", "年份"),))),
    )
    assert list(report.df.columns) == ["年份", "1.5"]
    assert not any("不存在" in note for note in report.notes), report.notes


def test_xlsx_numeric_header_with_leading_text_keeps_string_type() -> None:
    frame = pd.DataFrame([[1, "x"]], columns=[123, "说明"])
    loaded = cleaning.load_table("表头.xlsx", cleaning.to_xlsx_bytes(frame))
    assert list(loaded.df.columns) == ["123", "说明"]
    assert isinstance(loaded.df.columns[0], str)


# ---------------------------------------------------------------- PR #28 salvage


def test_export_completion_card_appears_only_after_generating_files(app) -> None:
    at = app()
    at.get("file_uploader")[0].upload("订单.csv", _csv("订单号,金额\nA1,10\n"), "text/csv").run()
    before = [str(markdown.value) for markdown in at.markdown]
    assert not any("utm_medium=done" in text for text in before)

    _button(at, "生成下载文件").click().run()
    after = [str(markdown.value) for markdown in at.markdown]
    done_links = [text for text in after if "utm_medium=done" in text]
    assert done_links, after
    assert "table-split-merge" in done_links[0]


def test_export_completion_card_absent_when_both_formats_fail(app, monkeypatch) -> None:
    """CSV/XLSX 都失败时没有可下载文件，不能显示「完成态」导流卡（L5-2）。"""
    at = app()
    at.get("file_uploader")[0].upload("订单.csv", _csv("订单号,金额\nA1,10\n"), "text/csv").run()

    def boom(*_args: object, **_kwargs: object) -> bytes:
        raise cleaning.TableError("导出失败（测试注入）", code="export_failed")

    monkeypatch.setattr(cleaning, "to_csv_bytes", boom)
    monkeypatch.setattr(cleaning, "to_xlsx_bytes", boom)
    _button(at, "生成下载文件").click().run()
    assert not list(at.exception)
    exports = at.session_state["exports"]
    assert exports["csv"] is None and exports["xlsx"] is None
    assert not any("utm_medium=done" in str(markdown.value) for markdown in at.markdown), [
        str(markdown.value) for markdown in at.markdown
    ]


# ---------------------------------------------------------------- 文档与账本


def test_readme_documents_hard_caps_and_batch_limits() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    for needle in (
        "侧栏硬顶",
        "20 MB",
        "1,000,000 行",
        "2,000 列",
        "4,000,000 个",
        "400 MB",
        "300 秒",
        "批量",
        "30 MB",
        "20 项",
        "maxUploadSize",
    ):
        assert needle in readme, f"README 缺少 v2.5.1 限额口径：{needle}"


def test_analytics_doc_reflects_enabled_goatcounter() -> None:
    analytics = (PROJECT_ROOT / "ANALYTICS.md").read_text(encoding="utf-8")
    assert "GoatCounter" in analytics
    assert "未启用" not in analytics
    assert "已启用" in analytics
    # L6-2：统计只在落地页；落地页 → Streamlit Demo 的 UTM 当前无法被 GoatCounter 观测
    assert "无法归因" in analytics
    assert "归因口径（已埋好" not in analytics


# ---------------------------------------------------------------- S0b 安全债回归（app/UI 层）


def test_batch_signature_hashes_shared_data_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    data = b"a\n1\n"
    jobs = [
        cleaning.BatchJob("多表.xlsx", "表1", data),
        cleaning.BatchJob("多表.xlsx", "表2", data),
        cleaning.BatchJob("另一.csv", None, b"b\n2\n"),
    ]
    calls = []
    original = app_module.hashlib.sha256

    def counting_sha256(payload: bytes):
        calls.append(len(payload))
        return original(payload)

    monkeypatch.setattr(app_module.hashlib, "sha256", counting_sha256)
    first = app_module.batch_signature(jobs, cleaning.CleanOptions(), "CSV", "quote", "text")
    assert len(calls) == 2  # 共用 bytes 的两个工作表只哈希一次
    second = app_module.batch_signature(jobs, cleaning.CleanOptions(), "CSV", "quote", "text")
    assert first == second


def test_batch_total_bytes_excludes_unused_main_file() -> None:
    class FakeUpload:
        def __init__(self, size: int) -> None:
            self.size = size

    main = b"x" * 100
    assert app_module._batch_total_bytes(main, 0, [FakeUpload(10)]) == 10
    assert app_module._batch_total_bytes(main, 1, [FakeUpload(10)]) == 110
    assert app_module._batch_total_bytes(None, 0, []) == 0


def test_ineffective_rules_report_missing_dedupe_and_drop_columns() -> None:
    options = cleaning.CleanOptions(dedupe_on=("gone",), drop_missing_in=("gone2",))
    issues = app_module.collect_ineffective_rules(
        options,
        ["a"],
        [],
        [],
        [],
        is_drop_missing_checked=True,
        is_dedupe_checked=True,
    )
    joined = "；".join(issues)
    assert "gone" in joined and "gone2" in joined, issues


def test_export_timeout_discards_partial_downloads(app, monkeypatch: pytest.MonkeyPatch) -> None:
    class ExpiredDeadline:
        expired = True

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def check(self, _what: str = "处理") -> None:
            pass

    monkeypatch.setattr(cleaning, "Deadline", ExpiredDeadline)
    at = app()
    at.get("file_uploader")[0].upload("订单.csv", _csv("订单号,金额\nA1,10\n"), "text/csv").run()
    _button(at, "生成下载文件").click().run()
    assert not list(at.exception)
    exports = at.session_state["exports"]
    assert exports["csv"] is None and exports["xlsx"] is None
    assert "超时" in exports["csv_error"]
    assert not any(button.label in {"下载 CSV", "下载 XLSX"} for button in at.get("download_button"))
    assert any("按超时处理" in str(error.value) for error in at.error)


def test_markdown_metacharacters_in_column_names_are_escaped(app) -> None:
    hostile = "![track](https://example.com/pixel.png)"
    at = app()
    at.get("file_uploader")[0].upload("列名.csv", _csv(f"{hostile},金额\nA1,10\n"), "text/csv").run()
    assert not list(at.exception)
    rendered = [str(caption.value) for caption in at.caption]
    rendered += [str(markdown.value) for markdown in at.markdown]
    rendered += [str(info.value) for info in at.info]
    assert not any("![track](https://example.com/pixel.png)" in text for text in rendered), rendered
    assert any("\\!\\[track\\]" in text for text in rendered), rendered


def test_app_privacy_caption_mentions_cloud_demo_and_local() -> None:
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
    assert not list(at.exception), list(at.exception)
    captions = [str(caption.value) for caption in at.caption]
    assert any("Streamlit 云端" in text and "不落盘" in text and "机密" in text for text in captions), captions


def test_env_upload_cap_above_hard_cap_warns_max_upload_size(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleaning, "MAX_UPLOAD_BYTES", 50 * 1024 * 1024)
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
    assert not list(at.exception), list(at.exception)
    widget = _by_label(at.number_input, "上传文件上限（MB）")
    assert widget.max == 50
    captions = [str(caption.value) for caption in at.caption]
    assert any("maxUploadSize" in text for text in captions), captions


def test_bare_url_in_column_name_is_not_left_as_gfm_autolink(app) -> None:
    at = app()
    at.get("file_uploader")[0].upload("URL列名.csv", _csv("www.evil.example,金额\nA1,10\n"), "text/csv").run()
    assert not list(at.exception)
    rendered = [str(caption.value) for caption in at.caption]
    rendered += [str(markdown.value) for markdown in at.markdown]
    assert not any("www.evil.example" in text for text in rendered), rendered
    assert any("www\\.evil\\.example" in text for text in rendered), rendered
