"""v2.5.1 S0b 安全债回归（核心层，不依赖 Streamlit）。

覆盖：计算列复数/收尾原生异常、批量保留读取警告、行规则缺失列说明进入 notes、
CSV 流式扫描按字符数检查超时、XLSX 数字/字符串同名表头去重、隐私口径文档。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import cleaning
import cleaning.io as cleaning_io
import pandas as pd
import pytest
from cleaning import CleanOptions, ColumnOps, TableError
from openpyxl import Workbook

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_computed_complex_result_does_not_raise_native_exception() -> None:
    report = cleaning.clean_table(
        pd.DataFrame({"a": [1]}),
        CleanOptions(columns=ColumnOps(computed=(("b", "(-1)**0.5"),))),
    )
    assert "b" not in report.df.columns
    assert any("计算列「b」没有生成" in note for note in report.notes), report.notes


def test_computed_text_arithmetic_becomes_empty_notice_not_native_error() -> None:
    """文本列参与算术不抛原生异常：结果留空并给中文提示。"""
    report = cleaning.clean_table(
        pd.DataFrame({"a": ["x"]}),
        CleanOptions(columns=ColumnOps(computed=(("b", "a*2"),))),
    )
    assert report.df["b"].isna().all()
    assert any("计算列「b」" in note and ("为空" in note or "没有生成" in note) for note in report.notes), report.notes


def test_batch_preserves_load_notices() -> None:
    data = "编号,金额\nA1,10\n".encode("gb18030")
    report = cleaning.run_batch([cleaning.BatchJob("gbk.csv", None, data)], CleanOptions())
    notes = report.items[0].notes
    assert any("GB18030" in note or "GBK" in note for note in notes), notes


def test_missing_dedupe_and_drop_columns_reach_report_notes() -> None:
    report = cleaning.clean_table(
        pd.DataFrame({"a": ["x", "x", "y"]}),
        CleanOptions(dedupe_on=("missing_dedupe",), drop_missing_in=("missing_drop",)),
    )
    joined = "；".join(report.notes)
    assert "要按列去重的列不存在，已忽略：missing_dedupe" in joined
    assert "要删除空值行的列不存在，已忽略：missing_drop" in joined
    codes = [item.code for item in report.notice_items]
    assert "column_missing_dedupe" in codes and "column_missing_drop_missing" in codes

    result = cleaning.clean_bytes("x.csv", b"a\nx\nx\n", CleanOptions(dedupe_on=("missing_dedupe",)))
    assert any("missing_dedupe" in note for note in result.notes)
    assert "## 处理提示" in result.report_text
    assert "## 列变换提示" not in result.report_text


def test_csv_scanner_checks_deadline_by_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    """单条超长记录（没有换行）也必须周期性检查超时（Muse P2-3）。"""
    monkeypatch.setattr(cleaning_io, "_CSV_DEADLINE_CHARS", 8)
    calls: list[str] = []

    class StopDeadline:
        def check(self, what: str = "处理") -> None:
            calls.append(what)
            if len(calls) >= 2:
                raise TableError("预检超时（测试注入）", code="timeout")

    with pytest.raises(TableError) as excinfo:
        list(cleaning_io._iter_csv_record_field_counts("a" * 100, ",", StopDeadline()))
    assert excinfo.value.code == "timeout"
    assert len(calls) >= 2


def test_xlsx_numeric_and_string_same_header_collision_is_deduped_and_usable() -> None:
    workbook = Workbook()
    sheet = workbook.active
    sheet.append([2024, "2024", "备注"])
    sheet.append([1, 2, 3])
    buffer = BytesIO()
    workbook.save(buffer)
    loaded = cleaning.load_table("同名表头.xlsx", buffer.getvalue())
    assert list(loaded.df.columns) == ["2024", "2024_2", "备注"]

    report = cleaning.clean_table(
        loaded.df,
        CleanOptions(columns=ColumnOps(rename=(("2024", "年份"),))),
    )
    assert list(report.df.columns) == ["年份", "2024_2", "备注"]
    assert not any("不存在" in note for note in report.notes), report.notes


def test_privacy_wording_in_landing_readme_and_app_mentions_cloud_and_local() -> None:
    landing = (PROJECT_ROOT / "docs" / "index.html").read_text(encoding="utf-8")
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    app_source = (PROJECT_ROOT / "app.py").read_text(encoding="utf-8")
    for label, text in (("landing", landing), ("README", readme), ("app.py", app_source)):
        assert "Streamlit" in text, f"{label} 缺少 Streamlit 云端说明"
    for needle in ("Streamlit 云端", "不落盘", "本地运行"):
        assert needle in landing, f"落地页隐私口径缺少：{needle}"
    for needle in ("Streamlit", "不落盘", "本地"):
        assert needle in readme, f"README 隐私口径缺少：{needle}"
    # demo 定位为试用 / 机密数据本地跑
    assert "试用" in landing or "试用" in readme
    assert "机密" in landing or "敏感" in landing
    # app 内同样要有在线 demo 上传经云端、内存处理、机密本地的提示
    assert "Streamlit 云端" in app_source and "不落盘" in app_source and "机密" in app_source


def test_hosting_assessment_and_disposition_docs_exist() -> None:
    assessment = PROJECT_ROOT / "docs" / "HOSTING_ASSESSMENT.md"
    disposition = PROJECT_ROOT / "docs" / "S0B_DISPOSITION.md"
    assert assessment.is_file() and len(assessment.read_text(encoding="utf-8")) > 300
    text = disposition.read_text(encoding="utf-8") if disposition.is_file() else ""
    assert text and "S0b" in text
    # 剩余 P1 逐条有去向（修复/已修/书面处置+到期日），不静默丢弃
    for key in ("删列泄漏", "XLSX", "Markdown", "导出超时", "文档漂移", "全角公式", "待核查"):
        assert key in text, f"S0B_DISPOSITION.md 缺少条目：{key}"


def test_readme_current_counts_match_reality_and_no_stale_claims() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    # 顶部当前口径不能继续写旧总数 674；历史章节可保留但需标明历史
    top = readme[:2500]
    assert "674" not in top, "README 顶部仍写旧测试总数 674"
    assert "数据经 Streamlit 云端" in readme or "Streamlit Community Cloud" in readme
    # 在线 demo 与「未提供在线 Demo」不能并存（含加粗/旧限制表写法/历史章节纯文本）
    assert "未提供在线 Demo" not in readme
    assert "在线 Demo、手机真机人工验收与 P2 只读计划预览仍不在本版交付范围内" not in readme
    assert "没有可用的托管环境" not in readme
    assert "图片批量加水印" in readme
    assert "Streamlit Community Cloud" in readme
    assert "910" in top


def test_removed_sample_frame_hides_dropped_columns_and_maps_renamed() -> None:
    df = pd.DataFrame({"a": ["x", "x"], "secret": ["s1", "s1"], "金额": ["1", "1"]})
    options = CleanOptions(
        drop_duplicates=True,
        columns=ColumnOps(rename=(("金额", "总金额"),), drop=("secret",)),
    )
    report = cleaning.clean_table(df, options, sample=5)
    # 底层 CleanReport.removed 仍保留原始列（金标/兼容），但界面用的视图不能泄漏已删列
    frame = cleaning.removed_sample_frame(report.removed, df.columns, options.columns)
    assert "secret" not in frame.columns
    assert "金额" not in frame.columns and "总金额" in frame.columns
    assert frame["总金额"].tolist() == ["1"]
    assert frame["删除原因"].tolist() == ["删除完全重复的行"]


def test_template_deep_nesting_raises_chinese_error() -> None:
    deep = "[" * 20000 + "0" + "]" * 20000
    with pytest.raises(TableError) as excinfo:
        cleaning.load_template(('{"规则": ' + deep + "}").encode())
    assert excinfo.value.code == "template_too_deep"
    assert "嵌套" in str(excinfo.value)


def test_computed_columns_respect_cell_limit_incrementally(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cleaning, "MAX_CELLS", 5)
    monkeypatch.setattr(cleaning, "MAX_ROWS", 1000)
    monkeypatch.setattr(cleaning, "MAX_COLS", 1000)
    df = pd.DataFrame({"a": ["1", "2", "3"]})
    with pytest.raises(TableError) as excinfo:
        cleaning.clean_table(
            df,
            CleanOptions(
                columns=ColumnOps(computed=(("b", "a+1"), ("c", "a+2"))),
            ),
        )
    assert excinfo.value.code == "limit_cells"


def test_csv_fields_exceed_checks_deadline_by_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    """Muse P2-3 / L6-1：宽行预检第一遍也不能整段无超时检查。"""
    monkeypatch.setattr(cleaning_io, "_CSV_DEADLINE_CHARS", 8)
    calls: list[str] = []

    class StopDeadline:
        def check(self, what: str = "处理") -> None:
            calls.append(what)
            if len(calls) >= 2:
                raise TableError("预检超时（测试注入）", code="timeout")

    with pytest.raises(TableError) as excinfo:
        cleaning_io._csv_fields_exceed("a" * 100, ",", 10, StopDeadline())
    assert excinfo.value.code == "timeout"
    assert len(calls) >= 2


def test_removed_sample_frame_empty_also_drops_deleted_columns() -> None:
    df = pd.DataFrame({"secret": ["s"], "金额": [1]})
    options = CleanOptions(columns=ColumnOps(drop=("secret",), rename=(("金额", "总金额"),)))
    report = cleaning.clean_table(df, options, sample=5)
    assert report.removed.empty and list(report.removed.columns) == ["secret", "金额", "删除原因"]
    frame = cleaning.removed_sample_frame(report.removed, df.columns, options.columns)
    assert list(frame.columns) == ["总金额", "删除原因"]
    assert frame.empty


def test_polars_engine_missing_row_rule_columns_keep_notices() -> None:
    pytest.importorskip("polars")
    df = pd.DataFrame({"a": [1, 1, 2]})
    # 无列变换 + 带列变换两条路径：列变换的 notes 不能覆盖行规则的缺失列说明
    for ops in (ColumnOps(), ColumnOps(rename=(("a", "b"),))):
        options = CleanOptions(dedupe_on=("missing",), drop_missing_in=("missing2",), columns=ops)
        pandas_report = cleaning.clean_table(df, options)
        polars_report = cleaning.clean_table(df, options, engine="polars")
        assert polars_report.df.columns.tolist() == pandas_report.df.columns.tolist()
        assert polars_report.notes == pandas_report.notes
        assert [item.code for item in polars_report.notice_items] == [item.code for item in pandas_report.notice_items]
        assert "missing" in "；".join(polars_report.notes)
        assert "missing2" in "；".join(polars_report.notes)


@pytest.mark.parametrize("text", ["2024-05/01", "2024.05-01", "2024/05.01"])
def test_date_whitelist_rejects_mixed_separators(text: str) -> None:
    converted, failed = cleaning.convert_to_date(pd.Series([text]))
    assert failed == 1
    assert converted.tolist() == [text]


def test_current_user_docs_do_not_claim_demo_is_unavailable() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    guide = (PROJECT_ROOT / "USER_GUIDE.md").read_text(encoding="utf-8")
    for label, text in (("README", readme), ("USER_GUIDE", guide)):
        assert "在线 Demo 本版未提供" not in text, label
        assert "未提供在线 Demo" not in text, label
    assert "Streamlit Community Cloud" in guide
