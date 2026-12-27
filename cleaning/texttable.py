"""纯文本表格识别：TXT / TSV / 粘贴文本（剪贴板）与伪表格还原。

支持的分隔方式：Tab、竖线 ``|``（含 Markdown 表格外层竖线与 ``---`` 对齐行）、多个空格
（两个及以上空白；单元格内单空格保留）、逗号、分号。自动识别不对时可由用户显式指定。

安全边界（与 S0a 公网资源上限一致）：在任何解析前先按 UTF-8 字节数比对上传上限；
解析按行/按记录早停，超过行/列/单元格/单格字符上限立即抛中文 ``TableError``，
不把整段文本先物化成一个补齐矩阵；粘贴与 TXT 归一化同样保留空行占位，使「表头在第几行」
与原文本/CSV 语义一致。所有解析都在内存中完成，不落盘。
"""

from __future__ import annotations

import csv
import re
from collections import Counter
from io import StringIO

from .errors import TableError
from .limits import (
    Limits,
    check_shape_limits,
    current_limits,
    current_max_cell_chars,
    raise_shape_limit,
)
from .notices import Notice

DELIMITER_LABELS: dict[str, str] = {
    "auto": "自动识别",
    "tab": "Tab（制表符）",
    "pipe": "竖线 |",
    "spaces": "多个空格",
    "comma": "逗号",
    "semicolon": "分号",
}
DELIMITER_CODES = tuple(DELIMITER_LABELS)
_DELIMITER_CHARS = {"tab": "\t", "pipe": "|", "comma": ",", "semicolon": ";"}
_SPACES_SPLIT_RE = re.compile(r"\s{2,}")
_PREFERENCE = {"tab": 5, "pipe": 4, "spaces": 3, "comma": 2, "semicolon": 1}
_MARKDOWN_SEPARATOR_RE = re.compile(r"^(?=.*\|)\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
_PIPE_PLACEHOLDER = "\x00"


def resolve_delimiter(delimiter: str | None) -> str:
    """把 None / 各种别名规整成稳定 code；不认识的给出中文错误。"""
    if delimiter is None:
        return "auto"
    raw_original = str(delimiter)
    if raw_original == "\t":
        return "tab"
    if raw_original == " " or raw_original.strip() == "":
        return "spaces" if raw_original else "auto"
    raw = raw_original.strip()
    aliases = {
        "auto": "auto",
        "自动识别": "auto",
        "tab": "tab",
        "制表符": "tab",
        "|": "pipe",
        "pipe": "pipe",
        "竖线": "pipe",
        "spaces": "spaces",
        "多空格": "spaces",
        "多个空格": "spaces",
        ",": "comma",
        "comma": "comma",
        "逗号": "comma",
        ";": "semicolon",
        "semicolon": "semicolon",
        "分号": "semicolon",
    }
    code = aliases.get(raw) or aliases.get(raw.lower())
    if code is None:
        raise TableError(
            f"分隔符「{raw}」不认识；可用：自动识别、Tab、竖线、多个空格、逗号、分号。",
            code="invalid_delimiter",
            params={"delimiter": raw},
        )
    return code


def _is_blank_line(line: str) -> bool:
    """只把空格/Tab（含 CR/LF）行当空行；全角空格等算内容（与 S0a CSV 口径一致）。"""
    return not line.strip(" \t\r\n")


def _is_markdown_separator(line: str) -> bool:
    return bool(_MARKDOWN_SEPARATOR_RE.match(line))


def _split_pipe_line(line: str) -> list[str]:
    stripped = line.strip()
    if (
        stripped.startswith("|")
        and stripped.endswith("|")
        and not stripped.endswith("\\|")
        and stripped.count("|") >= 2
    ):
        stripped = stripped[1:-1]
    protected = stripped.replace("\\|", _PIPE_PLACEHOLDER)
    try:
        fields = next(csv.reader([protected], delimiter="|", strict=True, skipinitialspace=True))
    except StopIteration:  # pragma: no cover - 空串已由调用方过滤
        return []
    except csv.Error:
        raise TableError(
            "竖线分隔文本的引号没有闭合或格式有误，请检查该行引号是否成对。",
            code="text_parse_error",
        ) from None
    return [field.replace(_PIPE_PLACEHOLDER, "|").strip() for field in fields]


def _split_line(line: str, code: str) -> list[str] | None:
    """检测用：按分隔符 code 切一行；对齐行返回 None；引号错误返回 None。"""
    if _is_markdown_separator(line):
        return None
    try:
        if code == "pipe":
            return _split_pipe_line(line)
        if code == "spaces":
            return _SPACES_SPLIT_RE.split(line.strip(" \t"))
        return next(csv.reader([line], delimiter=_DELIMITER_CHARS[code], strict=True))
    except (csv.Error, TableError):
        return None


def _detect_code(text: str, *, default: str) -> str:
    """用众数宽度 + 多行一致性识别分隔符；带 Markdown 对齐行的竖线表强优先 pipe。"""
    lines = [line for line in text.splitlines() if not _is_blank_line(line)][:50]
    if not lines:
        return default
    has_markdown_separator = any(_is_markdown_separator(line) for line in lines)
    best_code = default
    best_score = (0.0, 0, 0, 0)
    scores: dict[str, tuple[float, int, int]] = {}
    pipe_modal = None
    for code in ("tab", "pipe", "spaces", "comma", "semicolon"):
        widths: list[int] = []
        for line in lines:
            fields = _split_line(line, code)
            if fields is None:
                continue
            widths.append(len(fields))
        if not widths:
            continue
        counts = Counter(widths)
        modal_width, modal_count = max(counts.items(), key=lambda item: (item[1], item[0]))
        if code == "pipe":
            pipe_modal = (modal_width, modal_count)
        if modal_width < 2:
            continue
        ratio = modal_count / len(widths)
        scores[code] = (ratio, modal_count, modal_width)
        score = (ratio, modal_count, modal_width, _PREFERENCE[code])
        if score > best_score:
            best_score = score
            best_code = code
    if has_markdown_separator and pipe_modal is not None and pipe_modal[1] >= 2:
        return "pipe"
    # 默认分隔符（.txt 逗号 / .tsv Tab / 粘贴逗号）能稳定切出多列时优先默认，
    # 避免值里带竖线的普通 CSV 文本被误判成 pipe。
    if default in scores:
        ratio, modal_count, modal_width = scores[default]
        if modal_width >= 2 and modal_count >= 2 and ratio >= 0.8:
            return default
    return best_code


def _rows_to_text(rows: list[list[str]], delimiter: str) -> str:
    buffer = StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\n")
    writer.writerows(rows)
    return buffer.getvalue()


def _cell_too_large(where: str, length: int, limit: int) -> TableError:
    return TableError(
        f"{where}有单元格长度 {length:,} 字符，超过单格上限 {limit:,} 字符；请拆分或缩短该单元格后再试。",
        code="cell_too_large",
        params={"where": where, "chars": length, "limit": limit},
    )


def _row_limit_error(lim: Limits, source: str) -> TableError:
    return TableError(
        f"{source}的行数超过上限 {lim.max_rows:,} 行；请拆分后再上传或粘贴。",
        code="limit_rows",
        params={"rows": lim.max_rows + 1, "limit": lim.max_rows},
    )


def normalize_text_table(
    text: str,
    delimiter: str | None = None,
    *,
    default: str = "comma",
    limits: Limits | None = None,
    max_lines: int | None = None,
) -> tuple[str, str, str, list[Notice]]:
    """把文本规整成可用单个字符分隔的 UTF-8 文本（逐行写入，不先物化整个矩阵）。

    返回（规整后的文本, 实际分隔符字符, 分隔符标签, 说明列表）。
    - ``pipe``：去掉每行外层竖线、跳过 Markdown 对齐行（用空行占位以保留表头行号）、
      支持 Markdown 转义竖线 ``\\|``、字段去首尾空白；
    - ``spaces``：按两个及以上空白切列，统一用 Tab 连接（单个空格保留在单元格内）；
    - 其余分隔符：不改原文；空行与全角空格等语义与原文本一致。
    """
    lim = limits or current_limits()
    if text.startswith("\ufeff"):
        text = text[1:]
    code = resolve_delimiter(delimiter)
    notices: list[Notice] = []
    if code == "auto":
        code = _detect_code(text, default=default)
    label = DELIMITER_LABELS[code]
    manual = resolve_delimiter(delimiter) != "auto"
    max_cell = current_max_cell_chars()
    if code == "pipe":
        # 记录级解析：支持引号内换行、带空格的引号字段、GFM 转义竖线 \| 与成对外层竖线；
        # 空行与 Markdown 对齐行写空行占位，保留行号语义。
        buffer = StringIO()
        writer = csv.writer(buffer, delimiter="|", lineterminator="\n")
        protected = text.replace("\\|", _PIPE_PLACEHOLDER)
        skipped = 0
        record_count = 0
        try:
            for fields in csv.reader(StringIO(protected), delimiter="|", strict=True, skipinitialspace=True):
                record_count += 1
                if max_lines is not None and record_count > max_lines:
                    raise _row_limit_error(lim, "文本内容")
                if not fields or all(field.strip() == "" for field in fields):
                    writer.writerow([])
                    continue
                if len(fields) >= 2 and fields[0].strip() == "" and fields[-1].strip() == "":
                    fields = fields[1:-1]
                fields = [field.replace(_PIPE_PLACEHOLDER, "|").strip() for field in fields]
                if fields and all(re.fullmatch(r":?-{3,}:?", field) for field in fields):
                    skipped += 1
                    writer.writerow([])
                    continue
                if len(fields) > lim.max_cols:
                    raise_shape_limit(0, len(fields), "文本内容", limits=lim)
                for cell in fields:
                    if len(cell) > max_cell:
                        raise _cell_too_large("文本内容", len(cell), max_cell)
                writer.writerow(fields)
        except TableError:
            raise
        except csv.Error as exc:
            message = str(exc).lower()
            if "field larger" in message or "field_size_limit" in message:
                raise _cell_too_large("文本内容", max_cell + 1, max_cell) from None
            raise TableError(
                "竖线分隔文本的引号没有闭合或格式有误，请检查该行引号是否成对。",
                code="text_parse_error",
            ) from None
        normalized = buffer.getvalue()
        char = "|"
        if skipped:
            notices.append(
                Notice(
                    "markdown_table_separator_skipped",
                    f"识别到 {skipped} 行 Markdown 表格对齐行（---），已跳过，不当作数据。",
                    {"count": skipped},
                )
            )
    elif code == "spaces":
        buffer = StringIO()
        writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
        line_count = 0
        for raw_line in StringIO(text):
            line = raw_line.rstrip("\r\n")
            line_count += 1
            if max_lines is not None and line_count > max_lines:
                raise _row_limit_error(lim, "文本内容")
            if _is_blank_line(line):
                writer.writerow([])
                continue
            row = _SPACES_SPLIT_RE.split(line.strip(" \t"))
            if len(row) > lim.max_cols:
                raise_shape_limit(0, len(row), "文本内容", limits=lim)
            for cell in row:
                if len(cell) > max_cell:
                    raise _cell_too_large("文本内容", len(cell), max_cell)
            writer.writerow(row)
        normalized = buffer.getvalue()
        char = "\t"
    else:
        normalized = text
        char = _DELIMITER_CHARS[code]
    if manual:
        notices.append(
            Notice(
                "text_delimiter_manual",
                f"已按你选的分隔符「{label}」解析文本表格；如果分列不对，请改选其他分隔符。",
                {"delimiter": code, "delimiter_name": label},
            )
        )
    else:
        notices.append(
            Notice(
                "text_delimiter",
                f"已按「{label}」解析文本表格；如果分列不对，可在上方手动改分隔符。",
                {"delimiter": code, "delimiter_name": label},
            )
        )
    return normalized, char, label, notices


def _paste_row_error(index: int, cols: int, header_cols: int) -> TableError:
    return TableError(
        f"粘贴内容的行列数不一致：表头有 {header_cols} 列，但第 {index} 条数据有 {cols} 列。"
        "继续读取会错位或补齐空列，已停止；请检查分隔符是否选对，或补齐/删减该行后再粘贴。",
        code="csv_ragged_rows",
        params={"row": index, "cols": cols, "header_cols": header_cols},
    )


def prepare_pasted_table(
    text: str,
    *,
    has_header: bool = True,
    delimiter: str | None = None,
    limits: Limits | None = None,
) -> tuple[bytes, tuple[Notice, ...]]:
    """把剪贴板/粘贴文本转成标准逗号 CSV 字节；无表头时自动补 列1…列N。

    解析前先按 UTF-8 字节数比对上传上限；逐行早停行/列/单元格/单格上限；行宽不一致
    明确报 ``csv_ragged_rows``，不做无界补齐；严格引号解析，未闭合引号给中文提示。
    """
    lim = limits or current_limits()
    if text.startswith("\ufeff"):
        text = text[1:]
    if not text or _is_blank_line(text):
        raise TableError("粘贴内容是空的，请先从 Excel/WPS 复制一块表格区域再粘贴。", code="paste_empty")
    encoded_size = len(text.encode("utf-8"))
    if encoded_size > lim.max_upload_bytes:
        size_mb = encoded_size / 1024 / 1024
        raise TableError(
            f"粘贴内容太大（{size_mb:.1f} MB），当前上限是 {lim.max_upload_mb} MB；请分几次粘贴或上传文件。",
            code="file_too_large",
            params={"size_mb": size_mb, "limit_mb": lim.max_upload_mb},
        )
    code = resolve_delimiter(delimiter)
    if code == "auto":
        code = _detect_code(text, default="comma")
    normalized, char, _label, notices = normalize_text_table(
        text,
        code,
        limits=lim,
        max_lines=lim.max_rows + 2,
    )
    max_cell = current_max_cell_chars()
    rows: list[list[str]] = []
    try:
        reader = csv.reader(StringIO(normalized), delimiter=char, strict=True)
        blank_rows = 0
        for row in reader:
            if all(cell.strip(" \t") == "" for cell in row):
                blank_rows += 1
                if blank_rows > lim.max_rows + 200:
                    raise _row_limit_error(lim, "粘贴内容")
                continue
            if len(row) > lim.max_cols:
                raise_shape_limit(0, len(row), "粘贴内容", limits=lim)
            for cell in row:
                if len(cell) > max_cell:
                    raise _cell_too_large("粘贴内容", len(cell), max_cell)
            rows.append(row)
            if len(rows) > lim.max_rows + 1:
                raise_shape_limit(lim.max_rows + 1, len(row), "粘贴内容", limits=lim)
    except TableError:
        raise
    except csv.Error as exc:
        message = str(exc).lower()
        if "field larger" in message or "field_size_limit" in message:
            raise _cell_too_large("粘贴内容", max_cell + 1, max_cell) from None
        raise TableError(
            "粘贴文本的引号没有闭合或格式有误，请检查引号是否成对；也可以换一个分隔符再试。",
            code="text_parse_error",
        ) from None
    if not rows:
        raise TableError("粘贴内容里没有可解析的表格行。", code="paste_empty")
    if has_header:
        width = len(rows[0])
        data_rows = rows[1:]
        for index, row in enumerate(data_rows, 1):
            if len(row) != width:
                raise _paste_row_error(index, len(row), width)
    else:
        width = len(rows[0])
        for index, row in enumerate(rows[1:], 1):
            if len(row) != width:
                raise _paste_row_error(index, len(row), width)
        rows.insert(0, [f"列{i}" for i in range(1, width + 1)])
        data_rows = rows[1:]
        notices.append(
            Notice(
                "paste_generated_header",
                f"粘贴内容按无表头处理，已自动生成列名（列1…列{width}）；如需改列名可在第 4 步重命名。",
                {"columns": width},
            )
        )
    check_shape_limits(len(data_rows), width, "粘贴内容", limits=lim)
    data = _rows_to_text(rows, ",").encode("utf-8")
    if len(data) > lim.max_upload_bytes:
        size_mb = len(data) / 1024 / 1024
        raise TableError(
            f"粘贴内容规整后太大（{size_mb:.1f} MB），当前上限是 {lim.max_upload_mb} MB；请分几次粘贴或上传文件。",
            code="file_too_large",
            params={"size_mb": size_mb, "limit_mb": lim.max_upload_mb},
        )
    notices.insert(
        0,
        Notice(
            "paste_import",
            "已读取粘贴文本（从 Excel/WPS 复制）；内容会发送到当前 Streamlit 云端页面服务，"
            "只在内存中处理、不落盘；机密数据请本地运行。",
            {"has_header": has_header},
        ),
    )
    return data, tuple(notices)
