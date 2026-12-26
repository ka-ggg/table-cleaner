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
    timeout = inputs["处理超时（秒，0 = 不限）"]
    assert timeout.min == 1
    assert timeout.max == 300


def test_sidebar_hard_cap_respects_larger_deployment_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """部署方 env 把默认值设得比硬顶大时，控件不能因 value > max_value 打红。"""
    monkeypatch.setattr(cleaning, "MAX_ROWS", app_module.HARD_MAX_ROWS * 2)
    at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=180).run()
    assert not list(at.exception), list(at.exception)
    widget = _by_label(at.number_input, "单表行数上限")
    assert widget.value == app_module.HARD_MAX_ROWS * 2
    assert widget.max == app_module.HARD_MAX_ROWS * 2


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
