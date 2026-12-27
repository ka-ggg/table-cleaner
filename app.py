"""表格清洗小工具 —— Streamlit 界面（v2.5.0，手机优先）。

界面只负责展示和收集选择，清洗规则全部在 ``cleaning`` 包里，方便单独测试。
新增的批量、模板、进阶列操作都复用同一份 ``CleanOptions``，页面和测试走同一条路。
"""

from __future__ import annotations

import hashlib
import re
import time
import unicodedata
from datetime import datetime
from typing import NamedTuple

import cleaning
import pandas as pd
import streamlit as st
from cleaning import (
    DUPLICATE_RULE,
    MISSING_RULE,
    CleanOptions,
    ColumnOps,
    LoadedTable,
    TableError,
    find_missing,
    find_suspicious,
    load_table,
    make_sample_df,
    summarize,
    to_csv_bytes,
    to_xlsx_bytes,
)

APP_VERSION = cleaning.__version__
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
JSON_MIME = "application/json"

# 解析缓存只处理 ≤ 8 MB 的上传：更大的文件在会话里再复制一份 DataFrame 不划算。
# 8 MB 是规划 fixture（50k×12，约 4–6 MB）仍能从缓存受益、又不会让会话内存翻倍的折中值。
# 超过阈值仍会算文件指纹（导出失效要用），只是不走 st.cache_data。
PARSE_CACHE_MAX_BYTES = 8 * 1024 * 1024
# 计算反馈阈值（规划 5.2）：超过 2 万行时 spinner 里带上行数×列数，让等待有依据。
FEEDBACK_SPINNER_MAX_ROWS = 20_000

# v2.5.1 公网止血（backlog P0-2/P0-3）：侧栏允许按会话调整限额，但每一项都有硬顶，
# 避免访客把共享进程的上限调到任意大或把超时设成 0（不限）。部署方用环境变量
# 把默认值设得比硬顶大时，以部署默认值为上限（合法值不能被 max_value 卡住）。
HARD_MAX_UPLOAD_MB = 20
HARD_MAX_ROWS = 1_000_000
HARD_MAX_COLS = 2_000
HARD_MAX_CELLS = 4_000_000
HARD_MAX_XLSX_MB = 400
HARD_MAX_TIMEOUT_SECONDS = 300
# 批量一次的总量硬顶：20 项、总字节 30 MB。校验发生在 getvalue() 拷贝之前，
# 与 .streamlit/config.toml 的 server.maxUploadSize = 20 一起挡住批量场景的共享进程风险。
BATCH_MAX_JOBS = 20
BATCH_MAX_TOTAL_BYTES = 30 * 1024 * 1024


class ScenarioPreset(NamedTuple):
    """一个场景预设：场景名 + 关键列同义词 + 建议动作（规划 5.4）。"""

    scene: str
    keywords: tuple[tuple[str, tuple[str, ...]], ...]
    suggestion: str


class ScenarioHint(NamedTuple):
    """匹配到的场景提示；只用于渲染一行文字，不携带任何控件状态。"""

    scene: str
    matched: tuple[str, ...]
    suggestion: str

    def text(self) -> str:
        joined = "、".join(self.matched)
        return f"识别到类似「{self.scene}」：命中{joined}；常见处理是{self.suggestion}（仅提示，不会自动勾选）。"


# 列名同义词表来自规划 5.4：命中 ≥2 个关键列才提示，最多显示 2 条。
SCENARIO_PRESETS: tuple[ScenarioPreset, ...] = (
    ScenarioPreset(
        scene="电商订单",
        keywords=(
            ("订单号", ("订单号", "订单编号", "单号")),
            ("金额", ("金额", "实付金额", "付款金额")),
            ("收货人", ("收货人", "客户", "买家")),
            ("收货地址", ("收货地址", "地址")),
            ("下单时间", ("下单时间", "支付时间")),
            ("商品", ("商品", "数量")),
        ),
        suggestion="按订单号去重、金额转数字",
    ),
    ScenarioPreset(
        scene="快递对账",
        keywords=(
            ("运单号", ("运单号", "快递单号", "物流单号")),
            ("寄件时间", ("寄件时间", "发货时间")),
            ("重量", ("重量",)),
            ("运费", ("运费", "快递费")),
            ("目的地", ("目的地", "收件地址")),
            ("签收状态", ("签收状态",)),
        ),
        suggestion="按运单号去重、运费转数字",
    ),
    ScenarioPreset(
        scene="库存",
        keywords=(
            ("SKU", ("SKU", "商品编码", "货号")),
            ("仓库", ("仓库", "仓位")),
            ("库存", ("库存", "库存数量", "可用库存")),
            ("安全库存", ("安全库存",)),
            ("更新时间", ("更新时间", "盘点时间")),
        ),
        suggestion="按 SKU 去重、库存转数字",
    ),
)

# 匹配前去掉列名末尾的单位/说明括号，例如「金额（元）」「重量(kg)」。
_PAREN_SUFFIX = re.compile(r"\s*\([^()]{0,12}\)\s*$")

# ---------------------------------------------------------------- 未生效规则
# 5.6：只认 cleaning/transform.py 里固定的几条「配置没作用到东西」说明。
# 匹配集中在这里，避免把“工作表跳过”“转换失败留原文”等无关说明算成未生效。
_REPORT_DROP_MISSING = re.compile(r"^要删除的列不存在，已忽略：(.+?)。$")
_REPORT_ORDER_MISSING = re.compile(r"^要调整顺序的列不存在，已忽略：(.+?)。$")
_REPORT_TO_NUMBER_MISSING = re.compile(r"^要转数字的列「(.+?)」不存在，已忽略。$")
_REPORT_TO_DATE_MISSING = re.compile(r"^要转日期的列「(.+?)」不存在，已忽略。$")
_REPORT_RENAME_MISSING = re.compile(r"^要重命名的列「(.+?)」不存在，已忽略。$")
_REPORT_RENAME_COLLISION = re.compile(r"^列名「(.+?)」已经存在，没有把「(.+?)」改成它。$")
_COMPUTED_UNUSABLE = ("没有生成", "和已有列重名，已跳过")
# Markdown 转义：列名/模板名/数据值可能含 ![x](...) 或 HTML，直接拼进 st.markdown/caption
# 会被当成图片/链接/HTML 渲染；裸 URL 也会被 GFM autolink 变成可点击链接（追踪面）。
# 转义 . : / 以打断 URL 自动链接（CommonMark 反斜杠转义渲染结果仍是原字符）。
_MD_ESCAPE_RE = re.compile(r"([\\`*_\[\]()<>!.\:/])")


def _md(value: object) -> str:
    return _MD_ESCAPE_RE.sub(r"\\\1", str(value))


# 预览面板只多算用户选中的列；前 5 个值、每个值最多显示 24 个字符。
_PREVIEW_SAMPLE_SIZE = 5
_PREVIEW_MAX_CHARS = 24


def _normalize_column_name(column: object) -> str:
    """列名归一化：全角转半角、大小写不敏感、去空白、去末尾括号后缀。"""
    text = unicodedata.normalize("NFKC", str(column)).casefold()
    while True:
        stripped = _PAREN_SUFFIX.sub("", text)
        if stripped == text:
            break
        text = stripped
    text = re.sub(r"\s+", "", text)
    return text.strip("_-·:：")


def match_scenario_hints(columns: list[str]) -> list[ScenarioHint]:
    """按列名匹配场景预设；纯函数，只读列名、不写任何控件状态。"""
    normalized = {_normalize_column_name(column) for column in columns}
    hints: list[ScenarioHint] = []
    for preset in SCENARIO_PRESETS:
        matched = tuple(
            label
            for label, synonyms in preset.keywords
            if any(_normalize_column_name(synonym) in normalized for synonym in synonyms)
        )
        if len(matched) >= 2:
            hints.append(ScenarioHint(preset.scene, matched, preset.suggestion))
    hints.sort(key=lambda hint: len(hint.matched), reverse=True)
    return hints[:2]


st.set_page_config(page_title="表格清洗小工具", page_icon="🧹", layout="centered")

# 手机上收窄留白、放大一点字号；只改样式，不引入组件库
st.markdown(
    """
    <style>
    .block-container {max-width: 720px; padding: 1.2rem 0.9rem 2rem;}
    h1 {font-size: 1.55rem;}
    h2 {font-size: 1.2rem; margin-top: 1.4rem;}
    div[data-testid="stMetricValue"] {font-size: 1.4rem;}
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------- 小工具


def _sidebar_caps(defaults: cleaning.Limits) -> tuple[int, int, int, int, int, int]:
    """侧栏每项实际允许的上限：硬顶与部署默认值取大（部署 env 更高时以 env 为准）。"""
    return (
        max(HARD_MAX_UPLOAD_MB, int(defaults.max_upload_mb)),
        max(HARD_MAX_ROWS, int(defaults.max_rows)),
        max(HARD_MAX_COLS, int(defaults.max_cols)),
        max(HARD_MAX_CELLS, int(defaults.max_cells)),
        max(HARD_MAX_XLSX_MB, int(defaults.max_xlsx_uncompressed_mb)),
        max(HARD_MAX_TIMEOUT_SECONDS, int(defaults.timeout_seconds)),
    )


def _timeout_label(default_timeout: int) -> str:
    """只有部署默认不限时（0）时控件才允许填 0，标签不能对默认部署承诺 0=不限。"""
    return "处理超时（秒，0 = 不限）" if default_timeout == 0 else "处理超时（秒）"


def sidebar_settings() -> tuple[cleaning.Limits, float | None]:
    """左侧高级设置：按会话临时覆盖上限和超时（不写全局，避免影响别人的会话）。"""
    defaults = cleaning.current_limits()
    upload_cap, rows_cap, cols_cap, cells_cap, xlsx_cap, timeout_cap = _sidebar_caps(defaults)
    with st.sidebar:
        st.subheader("高级设置")
        with st.expander("资源上限与处理超时", expanded=False):
            upload_mb = st.number_input(
                "上传文件上限（MB）",
                min_value=1,
                max_value=upload_cap,
                value=int(defaults.max_upload_mb),
                step=1,
                key="上限_上传MB",
            )
            max_rows = st.number_input(
                "单表行数上限",
                min_value=1,
                max_value=rows_cap,
                value=int(defaults.max_rows),
                step=10_000,
                key="上限_行数",
            )
            max_cols = st.number_input(
                "单表列数上限",
                min_value=1,
                max_value=cols_cap,
                value=int(defaults.max_cols),
                step=100,
                key="上限_列数",
            )
            max_cells = st.number_input(
                "单元格总数上限",
                min_value=1,
                max_value=cells_cap,
                value=int(defaults.max_cells),
                step=100_000,
                key="上限_单元格",
            )
            xlsx_mb = st.number_input(
                "XLSX 解压后上限（MB）",
                min_value=1,
                max_value=xlsx_cap,
                value=int(defaults.max_xlsx_uncompressed_mb),
                step=10,
                key="上限_XLSX_MB",
            )
            default_timeout = int(defaults.timeout_seconds)
            timeout = st.number_input(
                _timeout_label(default_timeout),
                # 部署默认本来就不限时（0）才允许 0；否则访客最低只能设 1 秒，不能关掉超时
                min_value=0 if default_timeout == 0 else 1,
                max_value=timeout_cap,
                value=default_timeout,
                step=10,
                key="上限_超时",
            )
        st.caption(
            f"侧栏硬顶：上传 ≤{upload_cap} MB、行 ≤{rows_cap:,}、列 ≤{cols_cap:,}、"
            f"单元格 ≤{cells_cap:,}、XLSX 解压 ≤{xlsx_cap} MB、"
            f"超时 ≤{timeout_cap} 秒"
            + ("（部署默认 0 不限时除外）。" if default_timeout == 0 else "。")
            + (
                f"注意：env 上传上限 {upload_cap} MB 高于默认硬顶 {HARD_MAX_UPLOAD_MB} MB 时，"
                "需同步调大 .streamlit/config.toml 的 server.maxUploadSize。"
                if upload_cap > HARD_MAX_UPLOAD_MB
                else ""
            )
            + "只影响本次会话。部署时可用环境变量 "
            "`TABLE_CLEANER_MAX_UPLOAD_MB`、`TABLE_CLEANER_MAX_ROWS`、"
            "`TABLE_CLEANER_MAX_COLS`、`TABLE_CLEANER_MAX_CELLS`、"
            "`TABLE_CLEANER_MAX_XLSX_MB`、`TABLE_CLEANER_TIMEOUT_SECONDS` 改默认值（见 README）。"
        )
        st.caption(
            f"当前：单文件 {int(upload_mb)} MB · {int(max_rows):,} 行 · {int(max_cols):,} 列 · "
            f"{int(max_cells):,} 单元格 · XLSX 解压 {int(xlsx_mb)} MB · "
            f"超时 {'不限' if not timeout else f'{int(timeout)} 秒'}"
        )
    limits = defaults._replace(
        max_upload_bytes=int(upload_mb) * 1024 * 1024,
        max_rows=int(max_rows),
        max_cols=int(max_cols),
        max_cells=int(max_cells),
        max_xlsx_uncompressed_bytes=int(xlsx_mb) * 1024 * 1024,
    )
    return limits, (float(timeout) if timeout else None)


def _sanitize_multiselect(key: str, options: list[str]) -> None:
    """清掉会话里已经不在当前列中的选中项（换文件/换表/套用模板后可能残留）。"""
    current = st.session_state.get(key)
    if not current:
        return
    kept = [value for value in current if value in options]
    if kept != list(current):
        st.session_state[key] = kept


def apply_pending_template() -> list[str]:
    """把「待套用模板」写进控件状态；必须在本轮任何控件创建之前调用。

    Streamlit 不允许控件创建之后再改它的 session_state，所以按钮里只放一个
    「待套用」标记 + st.rerun()，真正的赋值留到下一轮开头做。
    """
    pending = st.session_state.pop("_待应用模板", None)
    if not pending:
        return []
    columns = list(st.session_state.get("_当前列", []))
    rules, notes = cleaning.filter_for_columns(pending, columns)
    st.session_state.update(
        {
            "表头行": int(rules["表头行"]),
            "规则_删除重复行": bool(rules["删除完全重复的行"]),
            "规则_按列去重": bool(rules["按列去重"]),
            "规则_去重列": list(rules["按列去重"]),
            "规则_删除空值行": bool(rules["删除空值行"]),
            "规则_空值列": list(rules["删除空值行"]),
            "规则_列重命名": cleaning.rules_to_rename_text(rules),
            "规则_删除列": list(rules["删除列"]),
            "规则_列顺序": "\n".join(rules["列顺序"]),
            "规则_转数字": list(rules["转数字"]),
            "规则_转日期": list(rules["转日期"]),
            "规则_计算列": cleaning.rules_to_computed_text(rules),
        }
    )
    st.session_state["_模板提示"] = notes
    return notes


def read_column_ops() -> tuple[ColumnOps, list[str]]:
    """读第 4 步的控件；文字格式写错时收集成提示，不让整页崩掉。"""
    problems: list[str] = []

    def pairs(key: str, example: str) -> tuple[tuple[str, str], ...]:
        try:
            return cleaning.parse_pairs(st.session_state.get(key, ""), example)
        except TableError as exc:
            problems.append(str(exc))
            return ()

    ops = ColumnOps(
        rename=pairs("规则_列重命名", "旧列名=新列名"),
        drop=tuple(st.session_state.get("规则_删除列", [])),
        order=cleaning.parse_names(st.session_state.get("规则_列顺序", "")),
        to_number=tuple(st.session_state.get("规则_转数字", [])),
        to_date=tuple(st.session_state.get("规则_转日期", [])),
        computed=pairs("规则_计算列", "新列名=表达式"),
    )
    return ops, problems


def _split_note_names(text: str) -> list[str]:
    """把「A、B」这种列名清单拆开；列名里极少带顿号，按它拆够用。"""
    return [name for name in (part.strip() for part in text.split("、")) if name]


def collect_ineffective_rules(
    options: CleanOptions,
    columns: list[str] | tuple[str, ...],
    problems: list[str] | tuple[str, ...],
    report_notes: list[str] | tuple[str, ...],
    template_notes: list[str] | tuple[str, ...],
    *,
    is_drop_missing_checked: bool = False,
    is_dedupe_checked: bool = False,
) -> list[str]:
    """收集「配置层面没有作用对象/被跳过」的规则（规划 5.6 / G-10）。

    ``options`` 只保留真正会执行的配置，所以「勾了但没选列」需要调用方把控件
    状态传进来（两个关键字参数）。像「转数字有 1 个格子失败留原文」「工作表
    被跳过」这类说明不算未生效，不会被收进来。
    """
    issues: list[str] = []
    if is_drop_missing_checked and not options.drop_missing_in:
        issues.append("已勾选「删除指定列中有空值的行」，但没有选择列")
    if is_dedupe_checked and not options.dedupe_on:
        issues.append("已勾选「按指定列去重」，但没有选择列")

    existing = {str(column) for column in columns}
    if is_dedupe_checked:
        missing_dedupe = [str(name) for name in options.dedupe_on if str(name) not in existing]
        if missing_dedupe:
            issues.append("按列去重里的列不存在，已忽略：" + "、".join(missing_dedupe))
    if is_drop_missing_checked:
        missing_drop = [str(name) for name in options.drop_missing_in if str(name) not in existing]
        if missing_drop:
            issues.append("要删除空值行的列不存在，已忽略：" + "、".join(missing_drop))
    # 「列顺序」不在这里直接比对：它用的是改名/计算后的新列名，拿原始列名比会误报。
    # 其余四类用的都是原始（或删列后）列名，先按配置查一遍，再由 report.notes 补上
    # “先删了列、后面又转换/改名”这类只有真正执行时才暴露的跳过。
    missing: dict[str, list[str]] = {
        "删列": [name for name in options.columns.drop if str(name) not in existing],
        "列顺序": [],
        "转数字": [name for name in options.columns.to_number if str(name) not in existing],
        "转日期": [name for name in options.columns.to_date if str(name) not in existing],
        "重命名": [old for old, _ in options.columns.rename if str(old) not in existing],
    }
    # report.notes 是清洗真正执行后的说明：它还能发现“先删了列、后面又改名”的跳过。
    for note in report_notes:
        text = str(note)
        if match := _REPORT_DROP_MISSING.match(text):
            missing["删列"].extend(_split_note_names(match.group(1)))
        elif match := _REPORT_ORDER_MISSING.match(text):
            missing["列顺序"].extend(_split_note_names(match.group(1)))
        elif match := _REPORT_TO_NUMBER_MISSING.match(text):
            missing["转数字"].append(match.group(1))
        elif match := _REPORT_TO_DATE_MISSING.match(text):
            missing["转日期"].append(match.group(1))
        elif match := _REPORT_RENAME_MISSING.match(text):
            missing["重命名"].append(match.group(1))
        elif match := _REPORT_RENAME_COLLISION.match(text):
            issues.append(f"重命名「{match.group(2)}」没有生效：列名「{match.group(1)}」已经存在")
        elif text.startswith("计算列「") and any(flag in text for flag in _COMPUTED_UNUSABLE):
            issues.append(text.rstrip("。"))
        elif text.startswith("计算列里有空列名，已跳过"):
            issues.append(text.rstrip("。"))

    for label, names in missing.items():
        unique = list(dict.fromkeys(names))
        if unique:
            issues.append(f"{label}规则引用了不存在的列：{'、'.join(unique)}")

    for problem in problems:
        issues.append(f"进阶设置文本格式有误，相关规则本次没有生效：{problem}")

    for note in template_notes:
        text = str(note).strip().rstrip("。")
        if text:
            issues.append(text)

    return list(dict.fromkeys(issue for issue in issues if issue))


def rules_from_state(ops: ColumnOps) -> dict:
    """把当前控件状态整理成模板字典（保存模板时用，和套用模板的键一一对应）。"""
    return {
        "表头行": int(st.session_state.get("表头行", 1)),
        "删除完全重复的行": bool(st.session_state.get("规则_删除重复行", False)),
        "按列去重": list(st.session_state.get("规则_去重列", [])) if st.session_state.get("规则_按列去重") else [],
        "删除空值行": list(st.session_state.get("规则_空值列", [])) if st.session_state.get("规则_删除空值行") else [],
        "列重命名": [list(pair) for pair in ops.rename],
        "删除列": list(ops.drop),
        "列顺序": list(ops.order),
        "转数字": list(ops.to_number),
        "转日期": list(ops.to_date),
        "计算列": [list(pair) for pair in ops.computed],
    }


# ---------------------------------------------------------------- 读取文件


@st.cache_data(scope="session", max_entries=2, show_spinner=False)
def _parse_cached(
    filename: str,
    digest: str,
    _data: bytes,
    header_row: int,
    sheet: str | None,
    limits: cleaning.Limits,
    timeout: float | None,
    delimiter: str = "auto",
) -> LoadedTable:
    """解析缓存：同一会话里反复 rerun 不再重复读同一个文件。

    ``_data`` 以下划线开头，Streamlit 不会对它做哈希（4–10 MB 的字节每次重算
    sha256 是纯浪费）；``digest`` 已经代表内容，内容一变必 miss。
    键里还有 header_row / sheet / limits / timeout：换表头、换工作表、改上限或
    超时都必须重新解析。``max_entries=2`` 只留当前表和上一张表，防止来回换表
    时解析结果无限堆积。
    """
    return load_table(
        filename,
        _data,
        sheet=sheet,
        header_row=header_row,
        timeout=timeout,
        limits=limits,
        delimiter=delimiter,
    )


def _parse_upload(
    filename: str,
    digest: str,
    data: bytes,
    header_row: int,
    sheet: str | None,
    limits: cleaning.Limits,
    timeout: float | None,
    delimiter: str = "auto",
) -> LoadedTable:
    """≤ 8 MB 走解析缓存；更大的文件直接读，避免会话里多份大 DataFrame 叠加。"""
    if len(data) > PARSE_CACHE_MAX_BYTES:
        return load_table(
            filename,
            data,
            sheet=sheet,
            header_row=header_row,
            timeout=timeout,
            limits=limits,
            delimiter=delimiter,
        )
    return _parse_cached(filename, digest, data, header_row, sheet, limits, timeout, delimiter)


def _file_digest(upload: object, data: bytes) -> str:
    """对上传字节算 sha256；按 (file_id, size) 记住，避免每次 rerun 重算一遍。

    ``file_id`` 是 Streamlit 给每个上传文件的稳定标识；拿不到时（旧版本/特殊
    运行环境）退回每轮重算——10 MB 只要几十毫秒，不影响正确性。
    """
    file_id = getattr(upload, "file_id", None)
    cached = st.session_state.get("_文件指纹")
    if file_id is not None and cached and cached.get("file_id") == file_id and cached.get("size") == len(data):
        return str(cached["digest"])
    digest = hashlib.sha256(data).hexdigest()
    st.session_state["_文件指纹"] = {"file_id": file_id, "size": len(data), "digest": digest}
    return digest


def _checks_for(
    df: pd.DataFrame,
    digest: str,
    header_row: int,
    sheet: str | None,
) -> dict[str, object]:
    """检查结果只依赖数据本身，按 (文件, 表头行, 工作表) 缓存一个槽位。

    规划里写的是「按 digest 缓存」；实际换表头行或换工作表后同一份文件的
    DataFrame 会变，所以键里补上 header_row 和 sheet，避免把上一张表的空值/
    重复行数量显示到这一张表上。
    """
    key = (digest, header_row, sheet)
    cached = st.session_state.get("_检查缓存")
    if cached is not None and cached.get("key") == key:
        return cached
    cached = {
        "key": key,
        "stats": summarize(df),
        "missing": find_missing(df),
        "suspicious": find_suspicious(df),
    }
    st.session_state["_检查缓存"] = cached
    return cached


def _reset_source_caches(digest: str, header_row: int, sheet: str | None) -> None:
    """换文件/换表/换表头时清掉旧数据槽，防止拿旧结果。

    解析缓存由 st.cache_data 自己按 digest 隔离（session 作用域、最多 2 条）；
    session_state 里的检查/流水线各只有一个槽位，这里显式作废。
    """
    key = (digest, header_row, sheet)
    if st.session_state.get("_当前源") != key:
        st.session_state.pop("_检查缓存", None)
        st.session_state.pop("_流水线缓存", None)
        st.session_state.pop("_转换预览", None)
        st.session_state["_当前源"] = key


def _compute_wait_text(rows: int, cols: int) -> str:
    """清洗未命中时的 spinner 文案：小表短句，大表带行列数（规划 5.2）。"""
    if rows > FEEDBACK_SPINNER_MAX_ROWS:
        return f"正在重新计算…（{rows:,} 行 × {cols:,} 列）"
    return "正在重新计算…"


LIMIT_HINT = "可在左侧「高级设置」里临时调大上限（只影响本次会话）。"


def _show_read_error(message: str, exc: TableError) -> None:
    """读取失败的中文提示：命中上限时顺带指出「高级设置」入口（不改 cleaning 文案）。"""
    st.error(_md(message))
    if "上限" in str(exc):
        st.info(LIMIT_HINT)


def get_source(limits: cleaning.Limits, timeout: float | None) -> tuple[str, bytes | None, LoadedTable, str] | None:
    """读取上传文件或样例数据；出错时展示原因并返回 None。"""
    # 不限制选择器类型：让 .txt/.xls 也能选中，由 load_table 给中文提示，
    # 否则只会看到组件自带的英文报错。
    upload = st.file_uploader(f"上传 CSV、TSV、TXT 或 XLSX 文件（最大 {limits.max_upload_mb} MB）", key="主文件")
    if upload is not None and upload.name.lower().endswith(".xlsx"):
        delimiter_code = "auto"
    else:
        delimiter_code = st.selectbox(
            "文本分隔符（自动识别不对时手动改）",
            options=list(cleaning.DELIMITER_CODES),
            format_func=lambda code: cleaning.DELIMITER_LABELS[code],
            key="文本分隔符",
        )
        st.caption("手动分隔符只影响 CSV/TXT/TSV 与粘贴文本；XLSX 不使用分隔符。")
    st.caption(
        f"当前上限：单文件 {limits.max_upload_mb} MB · {limits.max_rows:,} 行 · "
        f"{limits.max_cols:,} 列 · {limits.max_cells:,} 单元格 · "
        f"XLSX 解压后 {limits.max_xlsx_uncompressed_mb} MB。"
        "可在左侧「高级设置」临时调大（只影响本次会话）。"
    )
    st.caption(
        "在线试用（demo）运行在 Streamlit 云端：上传的文件会经过云端服务器，只在内存中处理、不落盘；"
        "机密数据请克隆到本地运行（步骤见 README「本地运行」）。"
    )
    use_demo = st.toggle("没有文件？用虚构样例数据演示", value=False, key="样例开关")
    # 不传 value：初始值由 session_state 决定（模板可以预设），避免 Streamlit 警告
    header_row = st.number_input(
        "表头在第几行（默认第 1 行）",
        min_value=1,
        max_value=200,
        step=1,
        key="表头行",
    )
    if header_row > 1:
        st.caption(
            f"第 {header_row} 行作为列名，上面 {header_row - 1} 行会被忽略；"
            "合并单元格造成的空列名会自动命名为「列3」这类名字。"
        )
    with st.expander("没有文件？粘贴表格文本（从 Excel / WPS 复制区域）", expanded=False):
        paste_text = st.text_area(
            "粘贴表格文本",
            key="粘贴数据",
            height=120,
            max_chars=int(limits.max_upload_bytes),
        )
        paste_header_mode = st.radio(
            "粘贴内容的表头",
            options=["含表头（第一行作列名）", "无表头（自动生成 列1…列N）"],
            index=0,
            key="粘贴表头模式",
        )
        paste_has_header = paste_header_mode.startswith("含表头")
        st.caption(
            "从 Excel/WPS 选中一块区域复制后粘贴即可；含表头时第一行作为列名，"
            "无表头时自动生成列1…列N。有上传文件时优先使用上传文件。"
            "粘贴内容与上传文件一样会发送到 Streamlit 云端当前页面服务，只在内存中处理、不落盘；"
            "机密数据请本地运行（步骤见 README「本地运行」）。"
        )

    if upload is not None:
        name = upload.name
        data = upload.getvalue()
        base_digest = _file_digest(upload, data)
        load_delimiter = "auto" if name.lower().endswith(".xlsx") else delimiter_code
        digest = (
            base_digest
            if load_delimiter == "auto"
            else hashlib.sha256(f"{base_digest}|{load_delimiter}".encode()).hexdigest()
        )
        try:
            # 大文件在手机上最容易「感觉卡住」，这里明确告诉用户正在干什么
            with st.spinner("正在读取并预检文件…（大文件需要几秒）"):
                loaded = _parse_upload(
                    name,
                    digest,
                    data,
                    int(header_row),
                    None,
                    limits,
                    timeout,
                    load_delimiter,
                )
            default = loaded  # 换表失败时退回它，保证页面不会只剩一句报错
            # 多工作表：先按默认表读一次拿到表名清单，用户换表后按所选表重读一次。
            # 解析结果走 session 级缓存（最多留 2 张表），来回换表不用重复解析；
            # 换文件时 digest 跟着内容变，缓存键自然隔离。选择器的 key 跟着文件名变，
            # 换文件时回到默认值。
            if len(loaded.sheet_names) > 1:
                names = list(loaded.sheet_names)
                current = loaded.sheet_name if loaded.sheet_name in names else names[0]
                chosen = st.selectbox(
                    "选择要读取的工作表",
                    names,
                    index=names.index(current),
                    key=f"选择工作表_{name}",
                )
                if chosen != current:
                    try:
                        with st.spinner(f"正在读取工作表「{_md(chosen)}」…"):
                            loaded = _parse_upload(
                                name,
                                digest,
                                data,
                                int(header_row),
                                chosen,
                                limits,
                                timeout,
                                load_delimiter,
                            )
                    except TableError as exc:
                        # 换到的表超限/读不了时不能把页面变成「只剩一句报错」：
                        # 退回默认表并说清楚，用户还能继续换别的表。
                        _show_read_error(f"工作表「{chosen}」读不了：{exc}", exc)
                        loaded = default
                        loaded.notes.append(
                            f"当前显示的是「{loaded.sheet_name}」；可以换一张表，或把这张表拆分后再上传。"
                        )
            return name, data, loaded, digest
        except TableError as exc:
            _show_read_error(f"无法读取文件：{exc}", exc)
            return None
        except Exception:
            # 兜底：内存不足等意外情况也不要直接把 traceback 甩给用户
            st.error("读取失败：文件可能过大或格式异常，请换个小文件或拆分后再试。")
            return None
    if paste_text.strip():
        try:
            prepared_data, prep_notices = cleaning.prepare_pasted_table(
                paste_text,
                has_header=bool(paste_has_header),
                delimiter=delimiter_code,
                limits=limits,
            )
            digest = hashlib.sha256(prepared_data + f"|{bool(paste_has_header)}|{delimiter_code}".encode()).hexdigest()
            with st.spinner("正在读取粘贴文本…"):
                loaded = load_table(
                    "粘贴数据.csv",
                    prepared_data,
                    header_row=1,
                    timeout=timeout,
                    limits=limits,
                    delimiter="comma",
                )
            # 粘贴文本已经规整成标准逗号 CSV；过滤内部强制逗号产生的「手动分隔符」提示，
            # 只保留粘贴来源与真实识别/手动选择的分隔符说明。
            filtered = tuple(item for item in loaded.notice_items if item.code != "text_delimiter_manual")
            combined_notices = tuple(prep_notices) + filtered
            loaded = LoadedTable(
                loaded.df,
                [item.message for item in combined_notices],
                loaded.sheet_name,
                loaded.sheet_names,
                notice_items=combined_notices,
            )
            return "粘贴数据.csv", prepared_data, loaded, digest
        except TableError as exc:
            _show_read_error(f"无法读取粘贴内容：{exc}", exc)
            return None
        except Exception:
            st.error("读取粘贴内容失败：请检查粘贴文本是否完整，或改用上传文件。")
            return None
    if use_demo:
        return (
            "样例数据",
            None,
            LoadedTable(make_sample_df(), ["这是虚构样例数据，不含真实个人信息。"]),
            "demo",
        )
    st.info("请先上传文件、粘贴表格文本，或打开上面的「样例数据」开关。")
    return None


def render_recent_template_entry(columns: list[str]) -> None:
    """第 1 步概览之后的「套用最近模板」入口（规划 5.3）。

    只还原规则并触发下一轮重算；不自动生成下载。列名对不上时先提示，
    真正的过滤仍交给 ``apply_pending_template`` 使用的 ``filter_for_columns``。
    """
    recent = st.session_state.get("_最近模板")
    if not recent:
        return
    name = str(recent.get("名称", "最近模板"))
    rules = recent.get("规则") or {}
    _, notes = cleaning.filter_for_columns(rules, columns)
    with st.container(border=True):
        st.markdown("**套用最近模板**")
        st.write(f"模板：**{_md(name)}**")
        st.caption(f"规则摘要：{_md(cleaning.summarize_rules(rules))}")
        if notes:
            st.caption("模板里有当前文件没有的列；套用时这些规则会被跳过，并在页面上提示。")
        st.caption("只还原规则；不会自动生成下载，请在下方第 5 步确认对比。")
        if st.button(f"一键套用「{_md(name)}」", key="一键套用最近模板"):
            st.session_state["_待应用模板"] = rules
            st.rerun()


def show_checks(stats: dict[str, int], missing: pd.Series, suspicious: dict[str, dict[str, int]]) -> None:
    """展示空值、重复行、可疑数据三类检查结果（值由 main 统一取缓存）。"""
    missing_rows = [{"列名": str(col), "空值数量": int(count)} for col, count in missing.items() if count > 0]
    if missing_rows:
        st.write("各列空值数量")
        st.dataframe(pd.DataFrame(missing_rows), width="stretch", hide_index=True)
    else:
        st.success("没有发现空白单元格。")

    st.write(f"完全重复的行：**{stats['完全重复行']}** 行")
    st.caption(DUPLICATE_RULE)

    if suspicious:
        rows = [
            {"列名": col, "问题": issue, "单元格数": count}
            for col, issues in suspicious.items()
            for issue, count in issues.items()
        ]
        st.write("可疑格式（只提示，不自动修改）")
        st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
        st.caption(
            "只是格式提示，需要你人工确认；工具不会自动改这些单元格。"
            "导出的 CSV 默认已开启公式防护，导出的 XLSX 也按文本写入；"
            "防护不能覆盖所有软件和宏场景，来源不明的文件请先核对内容再打开。"
        )
    else:
        st.success("没有发现首尾空格或公式开头的可疑内容。")


# ---------------------------------------------------------------- 各步骤界面


def show_row_rules(columns: list[str]) -> None:
    """第 3 步：行清洗选项（默认都不做）；顶部只显示场景提示，不勾选任何规则。"""
    st.subheader("3. 选择清洗操作（默认都不执行）")
    for hint in match_scenario_hints(columns):
        st.caption(hint.text())
    st.checkbox("删除完全重复的行", key="规则_删除重复行")
    drop_na = st.checkbox("删除指定列中有空值的行", key="规则_删除空值行")
    target_cols = st.multiselect("选择要检查空值的列", options=columns, disabled=not drop_na, key="规则_空值列")
    if drop_na and not target_cols:
        st.warning("已勾选删除空值行，但还没有选择列，这一步暂时不会删除任何行。")

    dedupe = st.checkbox("按指定列去重（保留第一次出现的行）", key="规则_按列去重")
    dedupe_cols = st.multiselect("选择去重用的列", options=columns, disabled=not dedupe, key="规则_去重列")
    if dedupe and not dedupe_cols:
        st.warning("已勾选按列去重，但还没有选择列，这一步暂时不会去重。")


def _preview_text(value: object) -> str:
    """预览里的单元格文本：压成一行，超长截断，避免把整段文本塞进页面。"""
    text = re.sub(r"\s+", " ", str(value)).strip()
    if len(text) > _PREVIEW_MAX_CHARS:
        return text[:_PREVIEW_MAX_CHARS] + "…"
    return text


def _conversion_preview_info(df: pd.DataFrame, column: str, kind: str, digest: str) -> dict[str, object]:
    """算一列的转换预览：前 5 个非空值 + 整列会保留原文的数量。

    结果按 ``(digest, 列名, 类型)`` 缓存在 session_state；只读副本，不写回 df。
    预览和真实清洗都调 ``cleaning.convert_to_number`` / ``convert_to_date``，
    保证两处口径一致。
    """
    key = (digest, column, kind)
    cache = st.session_state.get("_转换预览")
    if cache is not None and key in cache:
        return cache[key]

    series = df[column].copy()
    if kind == "number":
        converted, failed = cleaning.convert_to_number(series)
    else:
        converted, failed = cleaning.convert_to_date(series)

    cleaned = series.astype("string").str.strip()
    non_empty = cleaned.notna() & cleaned.str.len().gt(0)
    rows: list[dict[str, str]] = []
    convertible = 0
    for index in series.index[non_empty][:_PREVIEW_SAMPLE_SIZE]:
        after = converted.loc[index]
        if isinstance(after, str):
            shown = "保留原文"
        else:
            shown = _preview_text(after)
            convertible += 1
        rows.append({"原值": _preview_text(series.loc[index]), "转换后": shown})

    info: dict[str, object] = {
        "kind": kind,
        "column": column,
        "rows": rows,
        "sample_count": len(rows),
        "convertible": convertible,
        "failed": int(failed),
        "non_empty": int(non_empty.sum()),
    }
    cache = st.session_state.setdefault("_转换预览", {})
    cache[key] = info
    return info


def _preview_caption(info: dict[str, object]) -> str:
    """一行说明：`转数字「金额」：前 5 个中 4 个可转换；整列 1 个值将保留原文。`"""
    label = "转数字" if info["kind"] == "number" else "转日期"
    non_empty = int(info["non_empty"])
    failed = int(info["failed"])
    if non_empty == 0:
        return f"{label}「{info['column']}」：该列没有非空值。"
    sample = f"前 {info['sample_count']} 个中 {info['convertible']} 个可转换"
    if failed:
        total = f"整列 {failed} 个值将保留原文"
        if failed == non_empty:
            total += "（整列保留原文）"
    else:
        total = "整列没有值会保留原文"
    return f"{label}「{info['column']}」：{sample}；{total}。"


def render_conversion_preview(df: pd.DataFrame, ops: ColumnOps, digest: str) -> None:
    """在转数字/转日期选择器下方渲染预览；没有选中任何列时不显示。"""
    if not (ops.to_number or ops.to_date):
        return
    with st.expander("转换预览（只预览，不改结果）", expanded=False):
        for kind, columns, label in (
            ("number", ops.to_number, "转数字"),
            ("date", ops.to_date, "转日期"),
        ):
            for column in columns:
                if column not in df.columns:
                    continue
                info = _conversion_preview_info(df, column, kind, digest)
                st.markdown(f"**{label}「{_md(column)}」**")
                st.caption(_md(_preview_caption(info)))
                if info["rows"]:
                    st.dataframe(
                        pd.DataFrame(info["rows"]),
                        width="stretch",
                        hide_index=True,
                    )


def show_column_rules(df: pd.DataFrame, digest: str) -> None:
    """第 4 步：进阶列操作（全部可选、默认关闭）。"""
    columns = [str(column) for column in df.columns]
    st.subheader("4. 进阶列操作（全部可选，默认关闭）")
    with st.expander("展开设置：改名 / 删列 / 调顺序 / 类型转换 / 计算列", expanded=False):
        st.caption("应用顺序：删列 → 类型转换（用原列名）→ 重命名 → 计算列 → 列顺序（后两步用新列名）。")
        st.text_area(
            "列重命名（每行一个：旧列名=新列名）",
            placeholder="金额=总金额\n备注=说明",
            height=100,
            key="规则_列重命名",
        )
        st.multiselect("删除这些列", options=columns, key="规则_删除列")
        st.text_area(
            "把哪些列排到最前面（每行一个列名，留空=保持原顺序）",
            height=80,
            key="规则_列顺序",
        )
        to_number = st.multiselect("转成数字的列（转不了保留原文并提示）", options=columns, key="规则_转数字")
        to_date = st.multiselect("转成日期的列（转不了保留原文并提示）", options=columns, key="规则_转日期")
        render_conversion_preview(
            df,
            ColumnOps(to_number=tuple(to_number), to_date=tuple(to_date)),
            digest,
        )
        st.text_area(
            "计算列（每行一个：新列名=表达式）",
            placeholder="总额=单价*数量\n含税=round(总额*1.13, 2)",
            height=100,
            key="规则_计算列",
        )
        st.caption(
            "计算表达式只支持列名、数字、`+ - * / // % **`、括号和 `round()`/`abs()`；"
            "不会执行任何代码。列名写错、除以 0、文本参与计算都会提示并跳过这一列。"
        )


def show_comparison(
    df: pd.DataFrame,
    options: CleanOptions,
    timeout: float | None,
    digest: str,
    sheet: str | None,
    stats: dict[str, int],
) -> cleaning.CleanReport | None:
    """第 5 步：算清洗结果并展示前后对比；超时/失败时给中文提示并停止。

    流水线缓存是 session_state 单槽：缓存键包含文件指纹、表头行、工作表、
    完整规则、样例开关与超时。键没变就直接复用上一次的 CleanReport，不再
    调用 ``clean_table``；键一变（改规则/文件/表/表头）就重新算。
    """
    st.subheader("5. 清洗前后对比")
    # 样例开关不再是控件：删行 >0 时用提示条里的按钮打开，规则随之进入缓存键重算。
    show_removed = bool(st.session_state.get("规则_样例", False))
    sample = 5 if show_removed else 0
    key = (digest, options.header_row, sheet, options, sample, timeout)
    cached = st.session_state.get("_流水线缓存")
    if cached is not None and cached.get("key") == key:
        report = cached["report"]
        stats_after = cached["stats_after"]
        st.caption("已复用本次会话的计算结果（规则未变）。")
    else:
        rows, cols = len(df), len(df.columns)
        started = time.perf_counter()
        report = _compute_comparison(df, options, sample, timeout)
        elapsed = time.perf_counter() - started
        stats_after = summarize(report.df)
        st.session_state["_流水线缓存"] = {
            "key": key,
            "report": report,
            "stats_after": stats_after,
            "elapsed": elapsed,
        }
        st.caption(f"计算完成：{rows:,} 行 × {cols:,} 列，用时 {elapsed:.1f} 秒。")

    for note in report.notes:
        st.warning(_md(note))
    total_deleted = sum(report.steps.values())
    if total_deleted > 0:
        st.warning(f"本次共删 {total_deleted:,} 行。")
        if not show_removed and st.button("查看被删样例（前 5 行）", key="查看被删样例"):
            st.session_state["规则_样例"] = True
            st.rerun()
    cleaned = report.df
    st.dataframe(
        pd.DataFrame({"清洗前": stats, "清洗后": stats_after}),
        width="stretch",
    )
    if report.steps:
        st.write("每一步删掉多少行")
        st.dataframe(
            pd.DataFrame([{"步骤": label, "删掉行数": n} for label, n in report.steps.items()]),
            width="stretch",
            hide_index=True,
        )
        st.caption("列变换不删行，所以不在这张表里；转换失败的单元格会有上面的提示。")
        if show_removed:
            removed_view = cleaning.removed_sample_frame(report.removed, df.columns, options.columns)
            if len(removed_view):
                st.write("被删掉的行（最多 5 行，含删除原因）")
                st.dataframe(removed_view, width="stretch", hide_index=True)
                st.caption(
                    "只做样例展示：原始行号已重置，同一行可能先因重复被判、也可能因空值被判，"
                    "「删除原因」写的是它实际被删在哪一步；列名按最终列名展示，已删除的列不会出现在样例里。"
                )
            else:
                st.info("没有删掉任何行，所以没有样例。")
    if not cleaned.equals(df):
        st.write("清洗后预览（前 10 行）")
        st.dataframe(cleaned.head(10), width="stretch", hide_index=True)
    else:
        st.info("当前没有实际删除任何行，也没有改列。CSV 若开启防公式，危险开头的文本会加前缀；关闭后与原数据一致。")
    return report


def _compute_comparison(
    df: pd.DataFrame,
    options: CleanOptions,
    sample: int,
    timeout: float | None,
) -> cleaning.CleanReport:
    """真正调用 clean_table 的未命中路径：小表用 spinner，大表保留分块进度条。"""
    rows, cols = len(df), len(df.columns)
    if rows > cleaning.CHUNK_THRESHOLD_ROWS:
        bar = st.progress(0.0, text="正在分块清洗…")

        def on_progress(done: int, total: int) -> None:
            if total:
                bar.progress(min(done / total, 1.0), text=f"正在分块清洗… {done:,}/{total:,} 行")

        try:
            report = cleaning.clean_table(
                df,
                options,
                sample=sample,
                progress=on_progress,
                deadline=cleaning.Deadline(timeout),
            )
        except TableError as exc:
            bar.empty()
            _show_compute_error(exc)
            st.stop()
        bar.empty()
        return report

    with st.spinner(_compute_wait_text(rows, cols)):
        try:
            return cleaning.clean_table(
                df,
                options,
                sample=sample,
                deadline=cleaning.Deadline(timeout),
            )
        except TableError as exc:
            _show_compute_error(exc)
            st.stop()
    raise AssertionError("unreachable")  # pragma: no cover - st.stop() 已经终止


def _show_compute_error(exc: TableError) -> None:
    """清洗失败时的中文提示；不生成任何下载。"""
    st.error(f"清洗没有完成：{_md(exc)}")
    st.info(
        "本次没有生成任何下载文件。可以把文件拆小、少勾几张工作表，或在左侧「高级设置 → 处理超时」里调大秒数后再试。"
    )


@st.fragment
def show_export(
    name: str,
    digest: str,
    loaded: LoadedTable,
    cleaned: pd.DataFrame,
    options: CleanOptions,
    timeout: float | None,
    *,
    problems: list[str] | None = None,
    report_notes: tuple[str, ...] = (),
    template_notes: list[str] | None = None,
    is_drop_missing_checked: bool = False,
    is_dedupe_checked: bool = False,
) -> None:
    """第 6 步：导出选项 + 生成下载（带时间戳文件名，不覆盖原文件）。

    整个导出区是一个 ``st.fragment``：点「生成下载文件」、切换防护/编号模式只
    重跑这一块，不重跑上传/检查/清洗。规则、文件或表头变化仍会整页 rerun，
    签名（含源文件 digest 和文件名）不一致时旧 ``exports`` 立即失效。
    """
    st.subheader("6. 生成并下载清洗结果")
    # 未生效规则只提示、不阻塞：这里的 warning 在 fragment 重跑后仍会保留。
    ineffective = collect_ineffective_rules(
        options,
        [str(column) for column in loaded.df.columns],
        problems or [],
        report_notes,
        template_notes or [],
        is_drop_missing_checked=is_drop_missing_checked,
        is_dedupe_checked=is_dedupe_checked,
    )
    if ineffective:
        st.warning(
            "以下规则本次没有生效：" + "；".join(_md(issue) for issue in ineffective) + "；导出的结果不会包含它们。"
        )
    st.caption(
        "下载不会覆盖你上传的原文件；文件在 Streamlit 云端服务的内存中处理、不落盘（机密数据请本地运行）。"
        "数据多时生成要几秒，所以点按钮才生成，避免每改一次选项都卡一下。"
    )
    formula_mode = st.radio(
        "导出 CSV 时的公式防护",
        options=list(cleaning.FORMULA_MODES),
        format_func=lambda mode: cleaning.FORMULA_MODE_LABELS[mode],
        key="导出_防护模式",
    )
    st.caption(
        "单引号兼容性最好但可能被看见；零宽空格看不见，但用文本工具搜索/比较会受影响；"
        "关闭则完全按原样导出（风险自负）。纯数字（如 -5）在任何模式下都不加前缀。"
        "XLSX 不需要这个开关：`=` 开头的文字一律按文本写入。"
    )
    number_mode = st.radio(
        "导出 XLSX 时编号类字段怎么处理",
        options=list(cleaning.NUMBER_MODES),
        format_func=lambda mode: cleaning.NUMBER_MODE_LABELS[mode],
        key="导出_编号模式",
    )
    st.caption("CSV 导出不受这个开关影响（CSV 没有类型，编号始终原样写出）。")

    # 用清洗结果的内容做签名：选项没变就复用已生成的文件，避免重复生成；
    # 选项一变（数据/防护模式/列变换/编号模式变了）就丢弃旧文件，防止下载到上一次的结果。
    # 源文件 digest 与文件名也进签名：同名不同内容、同内容不同文件名都不会残留旧下载名。
    row_hashes = pd.util.hash_pandas_object(cleaned, index=True).to_numpy()
    content_digest = hashlib.sha256(row_hashes.tobytes()).hexdigest()
    signature = (
        name,
        digest,
        len(cleaned),
        tuple(str(col) for col in cleaned.columns),
        tuple(str(dtype) for dtype in cleaned.dtypes),
        loaded.sheet_name,  # 换工作表后旧导出必须失效
        repr(options),
        formula_mode,
        number_mode,
        content_digest,
    )
    exports = st.session_state.get("exports")
    if exports is not None and exports["signature"] != signature:
        st.session_state.pop("exports")
        exports = None

    if st.button("生成下载文件", key="生成下载"):
        with st.spinner("正在生成下载文件…（大表 XLSX 可能较慢）"):
            deadline = cleaning.Deadline(timeout)
            try:
                deadline.check("生成 XLSX")
                xlsx_bytes = to_xlsx_bytes(cleaned, number_mode=number_mode)
                xlsx_error = None
            except TableError as exc:
                xlsx_bytes, xlsx_error = None, str(exc)
            except Exception:
                xlsx_bytes, xlsx_error = None, ("生成 XLSX 失败，请改用 CSV 下载；数据里可能有 Excel 不支持的格式。")
            try:
                deadline.check("生成 CSV")
                csv_bytes = to_csv_bytes(cleaned, neutralize_formulas=formula_mode)
                csv_error = None
            except TableError as exc:
                csv_bytes, csv_error = None, str(exc)
            if timeout and deadline.expired:
                # 与 README 一致：超时视为本次导出失败，不提供下载、不产出半成品
                timeout_msg = (
                    f"这次生成已经超过设定的 {timeout:g} 秒，按超时处理：不提供未完成的下载文件。"
                    "请把文件拆小、少勾工作表，或在左侧「高级设置」调大「处理超时」后重试。"
                )
                st.session_state["exports"] = {
                    "signature": signature,
                    "csv": None,
                    "csv_name": cleaning.timestamped_name(name, "csv"),
                    "csv_error": timeout_msg,
                    "xlsx": None,
                    "xlsx_name": cleaning.timestamped_name(name, "xlsx"),
                    "xlsx_error": timeout_msg,
                }
                st.error(timeout_msg)
            else:
                st.session_state["exports"] = {
                    "signature": signature,
                    "csv": csv_bytes,
                    "csv_name": cleaning.timestamped_name(name, "csv"),
                    "csv_error": csv_error,
                    "xlsx": xlsx_bytes,
                    "xlsx_name": cleaning.timestamped_name(name, "xlsx"),
                    "xlsx_error": xlsx_error,
                }
        exports = st.session_state["exports"]

    if exports is not None:
        csv_col, xlsx_col = st.columns(2)
        if exports["csv"] is not None:
            csv_col.download_button(
                "下载 CSV",
                data=exports["csv"],
                file_name=exports["csv_name"],
                mime="text/csv",
                width="stretch",
            )
        else:
            csv_col.warning(exports["csv_error"])
        if exports["xlsx"] is not None:
            xlsx_col.download_button(
                "下载 XLSX",
                data=exports["xlsx"],
                file_name=exports["xlsx_name"],
                mime=XLSX_MIME,
                width="stretch",
            )
        else:
            xlsx_col.warning(exports["xlsx_error"])
        st.caption(
            "文件名带原文件名和时间戳，连续导出不会互相覆盖。"
            f"（CSV：{cleaning.FORMULA_MODE_LABELS[formula_mode]}；"
            f"XLSX：{cleaning.NUMBER_MODE_LABELS[number_mode]}）"
        )
        if exports["csv"] is not None or exports["xlsx"] is not None:
            st.markdown(
                "下载后还要按班级/部门拆分，或把多张表合并？试试同系列的"
                "[表格拆分/合并](https://ka-ggg.github.io/table-split-merge/"
                "?utm_source=table-cleaner&utm_medium=done)，"
                "文件在浏览器本地处理，不上传。"
            )
    else:
        st.info("先点「生成下载文件」，再选择格式下载。")


def _upload_size(item: object) -> int:
    """上传文件字节数：优先用 Streamlit 的 size，避免为了量大小提前 getvalue() 复制一份。"""
    size = getattr(item, "size", None)
    if isinstance(size, int):
        return size
    getter = getattr(item, "getvalue", None)
    if callable(getter):
        value = getter()
        return len(value) if isinstance(value, (bytes, bytearray)) else 0
    return 0


def _batch_total_bytes(data: bytes | None, base_jobs: int, batch_file_list: list[object]) -> int:
    """批量总量字节数：只统计实际会参与处理的主文件；取消勾选全部工作表且没在使用
    主文件时，不应因主文件大小误拒（Muse 复审 P2-2）。"""
    main_bytes = len(data) if data is not None and base_jobs > 0 else 0
    return main_bytes + sum(_upload_size(item) for item in batch_file_list)


def _batch_limit_error(job_count: int, total_bytes: int) -> str | None:
    """批量总量硬顶：超限给中文原因并返回 None 之前就停止，不进入逐项处理。"""
    if job_count > BATCH_MAX_JOBS:
        return f"批量一次最多处理 {BATCH_MAX_JOBS} 项（现在 {job_count} 项）；请分几批处理，或减少勾选的工作表/文件。"
    if total_bytes > BATCH_MAX_TOTAL_BYTES:
        limit_mb = BATCH_MAX_TOTAL_BYTES // (1024 * 1024)
        return (
            f"批量上传的总大小不能超过 {limit_mb} MB"
            f"（现在 {total_bytes / 1024 / 1024:.1f} MB）；请分几批处理，或先把文件拆小。"
        )
    return None


def batch_signature(
    jobs: list[cleaning.BatchJob],
    options: CleanOptions,
    fmt_label: str,
    formula_mode: str | None,
    number_mode: str | None,
) -> tuple[object, ...]:
    """批量结果签名：文件名 + 工作表 + 字节数 + 内容 sha256 + 选项。

    只记名字和大小会被「同名同大小换内容」骗过：旧 ZIP 不失效，还能下载上一批数据。
    内容哈希让签名随字节变化；选项变化仍按原逻辑失效。
    """
    # 多工作表 job 共用同一个 bytes 对象：按 id(data) 缓存摘要，避免 20 表 × 20 MB 每轮重哈希
    digests: dict[int, str] = {}
    entries = []
    for job in jobs:
        key = id(job.data)
        digest = digests.get(key)
        if digest is None:
            digest = hashlib.sha256(job.data).hexdigest()
            digests[key] = digest
        entries.append((job.source, job.sheet, len(job.data), digest, job.delimiter, job.header_row))
    return (tuple(entries), repr(options), fmt_label, formula_mode, number_mode)


def show_batch(
    name: str,
    data: bytes | None,
    loaded: LoadedTable,
    options: CleanOptions,
    limits: cleaning.Limits,
    timeout: float | None,
    *,
    delimiter: str = "auto",
    source_is_paste: bool = False,
) -> None:
    """第 7 步：多张工作表 / 多个文件 → 各自清洗 → 一个 ZIP。"""
    st.subheader("7. 批量处理（多张工作表 / 多个文件）")
    on = st.toggle(
        "开启批量：把多张表或多个文件分别清洗后打成一个 ZIP 下载",
        key="批量_开关",
    )
    if not on:
        st.caption("不开也不影响上面的单个文件流程；需要一次处理多张表/多个文件时再打开。")
        return

    fmt_label = st.radio("批量文件格式", ["CSV", "XLSX"], index=0, horizontal=True, key="批量_格式")

    sheet_names = list(loaded.sheet_names)
    multi_sheet = len(sheet_names) > 1 and data is not None
    chosen_sheets: list[str] = []
    if multi_sheet:
        chosen_sheets = st.multiselect(
            "一起处理当前文件的这些工作表（各生成一个文件）",
            options=sheet_names,
            default=sheet_names,
            key=f"批量_工作表_{name}",
        )
    batch_files = st.file_uploader(
        "一次上传多个 CSV/TSV/TXT/XLSX（可多选；每个文件取第一张有数据的表）",
        accept_multiple_files=True,
        key="批量_文件",
    )
    batch_file_list = list(batch_files or [])
    # 在 getvalue() 把每个文件复制进内存之前先量总量：项数与总字节都有硬顶
    base_jobs = len(chosen_sheets) if multi_sheet else (1 if data is not None else 0)
    total_bytes = _batch_total_bytes(data, base_jobs, batch_file_list)
    limit_error = _batch_limit_error(base_jobs + len(batch_file_list), total_bytes)
    if limit_error:
        st.error(limit_error)
        return

    jobs: list[cleaning.BatchJob] = []
    base_delimiter = "comma" if source_is_paste else ("auto" if name.lower().endswith(".xlsx") else delimiter)
    base_header_row = 1 if source_is_paste else None
    if multi_sheet:
        jobs.extend(
            cleaning.BatchJob(name, sheet, data, delimiter=base_delimiter, header_row=base_header_row)
            for sheet in chosen_sheets
        )
    elif data is not None:
        jobs.append(cleaning.BatchJob(name, None, data, delimiter=base_delimiter, header_row=base_header_row))
    for item in batch_file_list:
        job_delimiter = "auto" if item.name.lower().endswith(".xlsx") else delimiter
        jobs.append(cleaning.BatchJob(item.name, None, item.getvalue(), delimiter=job_delimiter))
    st.caption(
        "同一个 XLSX 里的多张表请用上面的工作表多选；这里按「每个文件一个结果」处理，"
        "所以一个多表 XLSX 只会取第一张有数据的表。"
    )
    if not jobs:
        st.info("还没有可处理的内容：勾选上面的工作表，或一次上传多个文件。")
        return

    signature = batch_signature(
        jobs,
        options,
        fmt_label,
        st.session_state.get("导出_防护模式"),
        st.session_state.get("导出_编号模式"),
    )
    stored = st.session_state.get("批量_结果")
    if stored is not None and stored["signature"] != signature:
        st.session_state.pop("批量_结果")
        stored = None

    st.caption(f"待处理 {len(jobs)} 项；每项都用上面第 3、4 步当前的规则。")
    if st.button("生成批量 ZIP", key="批量_生成"):
        bar = st.progress(0.0, text="正在批量处理…")

        def on_progress(done: int, total: int) -> None:
            bar.progress(min(done / total, 1.0), text=f"已处理 {done}/{total} 项…")

        with st.spinner("正在逐项清洗并打包…"):
            report = cleaning.run_batch(
                jobs,
                options,
                export_format=fmt_label.lower(),
                number_mode=st.session_state.get("导出_编号模式", "text"),
                formula_mode=st.session_state.get("导出_防护模式", "quote"),
                timeout=timeout,
                limits=limits,
                progress=on_progress,
            )
        bar.empty()
        st.session_state["批量_结果"] = {
            "signature": signature,
            "report": report,
            "name": cleaning.timestamped_name(f"批量{len(jobs)}项", "zip", prefix="清洗结果"),
        }

    stored = st.session_state.get("批量_结果")
    if stored is None:
        st.info("点「生成批量 ZIP」后，这里会出现下载按钮和每项的处理情况。")
        return
    report = stored["report"]
    rows = [
        {
            "来源": item.display,
            "清洗前行数": item.rows_before,
            "清洗后行数": item.rows_after,
            "结果": item.error or "已打包",
        }
        for item in report.items
    ]
    st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True)
    for item in report.items:
        for note in item.notes:
            st.caption(f"{_md(item.display)}：{_md(note)}")
    if report.zip_bytes is not None:
        st.download_button(
            "下载批量 ZIP",
            data=report.zip_bytes,
            file_name=stored["name"],
            mime="application/zip",
            width="stretch",
        )
        st.caption(f"成功打包 {report.exported} 个文件；失败项的原因见上表。")
    else:
        st.error(
            "这一批没有任何一项成功：请看上面的原因。可以单独上传其中一张表试试，"
            "或按提示调整「表头在第几行」/拆分文件。"
        )


def show_templates(columns: list[str], ops: ColumnOps, problems: list[str]) -> None:
    """第 8 步：清洗规则模板（纯 session_state + 可下载 JSON，不依赖服务器）。"""
    st.subheader("8. 清洗规则模板（可选）")
    st.caption(
        "把当前这套规则存成 JSON 文件：下次上传同类表格，套用模板就能一键还原勾选、"
        "列名和计算列。模板只存规则、不含数据，也不会离开这台服务器。"
    )
    saved: dict[str, dict] = st.session_state.setdefault("规则模板", {})

    uploaded = st.file_uploader("上传之前保存的模板（.json）", type=["json"], key="模板_上传")
    if uploaded is not None:
        token = f"{uploaded.name}:{uploaded.size}"
        if st.session_state.get("_模板已读") != token:
            try:
                info = cleaning.load_template(uploaded.getvalue())
            except TableError as exc:
                st.error(f"模板读不了：{_md(exc)}")
            else:
                st.session_state["_最近模板"] = {
                    "名称": info.name or uploaded.name.rsplit(".", 1)[0] or "上传的模板",
                    "规则": info.rules,
                }
                st.session_state["_待应用模板"] = info.rules
                st.session_state["_模板已读"] = token
                st.rerun()

    tpl_name = st.text_input("模板名称", value="我的清洗规则", key="模板_名称")
    if st.button("保存当前规则为模板", key="模板_保存"):
        if problems:
            st.error("进阶设置有格式问题，先把下面这些改好再保存：" + "；".join(_md(problem) for problem in problems))
        else:
            try:
                template = cleaning.build_template(rules_from_state(ops), name=tpl_name)
            except TableError as exc:
                st.error(f"这套规则存不下来：{_md(exc)}")
            else:
                saved[template["名称"]] = template
                st.session_state["_最近模板"] = {"名称": template["名称"], "规则": template["规则"]}
                st.success(f"已保存模板「{_md(template['名称'])}」；下面可以「下载」存到手机或「套用」。")

    if not saved:
        st.info("还没有保存过模板。勾好规则后点「保存当前规则为模板」。")
        return
    for template_name, template in list(saved.items()):
        title_col, apply_col, download_col = st.columns([2, 1, 1])
        title_col.markdown(f"**{_md(template_name)}**")
        title_col.caption(_md(cleaning.summarize_rules(template["规则"])))
        if apply_col.button("套用", key=f"模板_套用_{template_name}"):
            st.session_state["_最近模板"] = {"名称": template_name, "规则": template["规则"]}
            st.session_state["_待应用模板"] = template["规则"]
            st.rerun()
        download_col.download_button(
            "下载",
            data=cleaning.dumps(template),
            file_name=f"清洗模板_{template_name}_{datetime.now():%Y%m%d}.json",
            mime=JSON_MIME,
            key=f"模板_下载_{template_name}",
        )


# ---------------------------------------------------------------- 主流程


def main() -> None:
    st.title("表格清洗小工具")
    st.caption(f"v{APP_VERSION} · 上传 → 检查 → 勾选清洗操作 → 生成并下载。原始文件不会被修改。")
    st.caption("工具只能帮你发现常见问题，不保证所有数据都正确，导出前请自己核对。")

    apply_pending_template()
    limits, timeout = sidebar_settings()

    source = get_source(limits, timeout)
    if source is None:
        return
    name, data, loaded, digest = source
    df = loaded.df
    columns = [str(column) for column in df.columns]
    st.session_state["_当前列"] = columns
    header_row = int(st.session_state.get("表头行", 1))
    # 换文件/换表/换表头后，旧数据的检查与清洗结果必须立刻作废，不能先显示旧数字。
    _reset_source_caches(digest, header_row, loaded.sheet_name)
    checks = _checks_for(df, digest, header_row, loaded.sheet_name)

    template_notes = st.session_state.pop("_模板提示", [])
    for note in template_notes:
        st.info(_md(note))
    for note in loaded.notes:
        st.info(_md(note))

    st.subheader("1. 文件概览")
    stats = checks["stats"]
    left, right = st.columns(2)
    left.metric("行数", stats["行数"])
    right.metric("列数", stats["列数"])
    st.caption("列名：" + " ｜ ".join(_md(column) for column in columns))
    st.write("数据预览（前 10 行）")
    st.dataframe(df.head(10), width="stretch", hide_index=True)

    render_recent_template_entry(columns)

    st.subheader("2. 检查结果")
    st.caption(MISSING_RULE)
    show_checks(stats, checks["missing"], checks["suspicious"])

    for key in ("规则_空值列", "规则_去重列", "规则_删除列", "规则_转数字", "规则_转日期"):
        _sanitize_multiselect(key, columns)
    show_row_rules(columns)
    show_column_rules(df, digest)

    ops, problems = read_column_ops()
    for problem in problems:
        st.error(f"进阶设置有格式问题：{_md(problem)}")
    options = CleanOptions(
        header_row=header_row,
        drop_duplicates=bool(st.session_state.get("规则_删除重复行", False)),
        dedupe_on=tuple(st.session_state.get("规则_去重列", [])) if st.session_state.get("规则_按列去重") else (),
        drop_missing_in=tuple(st.session_state.get("规则_空值列", []))
        if st.session_state.get("规则_删除空值行")
        else (),
        columns=ops,
    )

    report = show_comparison(df, options, timeout, digest, loaded.sheet_name, stats)
    if report is None:
        return
    cleaned = report.df

    show_export(
        name,
        digest,
        loaded,
        cleaned,
        options,
        timeout,
        problems=problems,
        report_notes=report.notes,
        template_notes=template_notes,
        is_drop_missing_checked=bool(st.session_state.get("规则_删除空值行", False)),
        is_dedupe_checked=bool(st.session_state.get("规则_按列去重", False)),
    )
    raw_delimiter = str(st.session_state.get("文本分隔符", "auto"))
    source_is_paste = name == "粘贴数据.csv"
    if source_is_paste:
        batch_delimiter = "comma"
    elif name.lower().endswith(".xlsx"):
        batch_delimiter = "auto"
    else:
        batch_delimiter = raw_delimiter
    show_batch(
        name,
        data,
        loaded,
        options,
        limits,
        timeout,
        delimiter=batch_delimiter,
        source_is_paste=source_is_paste,
    )
    show_templates(columns, ops, problems)

    with st.expander("使用说明与判定规则"):
        st.markdown(
            f"""
- **重复行**：{DUPLICATE_RULE}
- **缺失值**：{MISSING_RULE}
- **可疑数据**：只提示首尾空格和疑似公式/注入开头（`= @ + -`、前置空白/BOM/零宽字符），不会自动修改。
- **表头行**：可选第 N 行作表头（默认第 1 行）；合并单元格造成的空列名自动命名成「列3」，可在第 4 步改名。
- **CSV 按文本读取**：保留 `00123` 这类编号；XLSX 里以**文本**保存的编号也原样保留（v2.0.1）。
  导出的 XLSX 默认也按文本写入，需要计算时可在第 6 步选「尝试转数字」。
- **XLSX 多工作表**：文件有多张表时，页面顶部会出现「选择要读取的工作表」，换表会重新读取选中的那张；
  只有一张表时不显示选择器。其他工作表不解析，行列/单元格上限也只对选中的这张表生效。
  要**一次处理多张表**，用第 7 步的批量处理，选多张表后下载一个 ZIP。
- **批量上传多个文件**：第 7 步可一次选多个 CSV/TSV/TXT/XLSX，每个文件各自清洗，打成一个 ZIP（分隔符用上方的文本分隔符选择）。
- **输入格式**：上传 CSV/TSV/TXT/XLSX，或在「粘贴表格文本」里粘贴 Excel/WPS 复制的区域（含表头/无表头）；
  TXT/TSV 支持 Tab、竖线（含 Markdown 表格对齐行）、多个空格、逗号、分号，自动识别不对时可在上方手动选分隔符。
- **规则模板**：第 8 步把当前规则存成 JSON 下载；下次上传同类表格时上传模板即可一键还原。
  模板只存规则，不存数据。带标题行的 CSV 若默认表头行 1 行列数不一致会先报错、页面停在文件概览前，
  此时模板上传控件不渲染：请先手动把「表头在第几行」改到真正表头行，再上传/套用模板。
- **按列去重**：第 3 步可勾选「按指定列去重」，再选具体列（如订单号），同列值相同的行只保留第一次出现的行。
  它可以和「删除完全重复的行」同时开：顺序是先删完全重复的行、再按列去重、最后删空值行。
- **进阶列操作**（第 4 步，全部可选）：改名、删列、把指定列排前面、文本转数字/日期（失败保留原文并提示）、
  计算列（如 `总额=单价*数量`，只允许四则运算和 `round()/abs()`，不会执行任意代码）。
- **转数字的精度边界**：超过 15 位有效数字的长编号（订单号、身份证号、条码）会保持文本，
  不会被改成另一个数字；需要时请用文本形式保存这类编号。
- **转日期的时区**：同一列里带时区和不带时区混写时，整列保留原文并提示（不猜时区、不改日期）；
  同一时区的日期按当地时间的日期处理，时区标记不保留（Excel 不支持时区）。
- **转日期的识别范围**：只认封闭白名单 `YYYY-M-D`、`YYYY/M/D`、`YYYY.M.D`、`YYYYMMDD`（可带时间或时区，
  如 `2024-05-01 13:00`、`2024-05-02T10:00:00+08:00`）；负数、短编号（`00123`、`-5`）、纯时间（`13:00`）、
  `05/01/2024`、两位年、`2024-05` 和中文年月日（当前 pandas 不解析）都不会被猜成日期，保留原文并计入「没转成功」提示。
- **合并单元格**：数据区里的合并单元格会在页面上提示——合并区域只有左上角有值，
  勾「删除指定列中有空值的行」时请留意，别把这类行当空值行删掉。
- **公式**：XLSX 里的公式读取的是 Excel 缓存的计算结果，导出为数值；没有缓存结果的公式会显示为空。
  导出的 XLSX 中 `=` 开头的文字会按文本写入，不会被 Excel 当公式执行。
- **CSV 的分隔符**：自动识别逗号、分号、制表符、竖线；页面加载时会说明这次按哪种分隔符解析。
- **CSV 公式防护**：三种模式（英文单引号 / 零宽空格 / 关闭），默认单引号；在第 6 步可切换。
- **防护的边界**：无法覆盖所有电子表格版本和宏场景；来源不明的文件仍需先核对内容再打开。
- **资源限制**：当前生效的是单文件 {limits.max_upload_mb} MB、行数 {limits.max_rows:,}、列数
  {limits.max_cols:,}、单元格 {limits.max_cells:,} 个；XLSX 解压后 {limits.max_xlsx_uncompressed_mb} MB；
  单次处理超时 {int(limits.timeout_seconds)} 秒。可在左侧「高级设置」里在上限硬顶内临时调大上传上限、行数、
  列数、单元格总数、XLSX 解压上限和超时（硬顶：上传 {HARD_MAX_UPLOAD_MB} MB、行 {HARD_MAX_ROWS:,}、列
  {HARD_MAX_COLS:,}、单元格 {HARD_MAX_CELLS:,}、XLSX 解压 {HARD_MAX_XLSX_MB} MB、超时 {HARD_MAX_TIMEOUT_SECONDS} 秒），
  只影响本次会话，不改默认值；批量一次最多 20 项、总大小 30 MB。
  导出超过设定超时会按超时处理：整批失败、不提供未完成的下载文件。
  超过 10 万行默认分块清洗并显示进度。
- **测试**：自动化测试覆盖主要流程，但工具只做通用格式检查，不保证业务数据完全正确——
  重要数据请导出前人工核对。
"""
        )

    st.caption(
        f"版本 {APP_VERSION}。样例数据全部虚构。上传内容仅在本次运行的内存中处理；"
        "页面会话结束后释放，不写入磁盘或数据库。"
    )


if __name__ == "__main__":
    main()
