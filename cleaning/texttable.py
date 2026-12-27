"""纯文本表格识别：TXT / TSV / 粘贴文本（剪贴板）与伪表格还原。

支持的分隔方式：

- Tab（Excel / WPS 复制表格的默认分隔符）
- 竖线 ``|``（含 Markdown 表格的外层竖线与 ``---`` 分隔行）
- 多个空格（两个及以上空白；单空格保留在单元格文本里）
- 逗号、分号

自动识别失败或误判时，用户可以显式指定分隔符（``auto`` / ``tab`` / ``pipe`` /
``spaces`` / ``comma`` / ``semicolon``）。所有解析都在内存中完成，不落盘。
"""

from __future__ import annotations

import csv
import re
from io import StringIO

from .errors import TableError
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
_MARKDOWN_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")
_SPACES_SPLIT_RE = re.compile(r"\s{2,}")
_PREFERENCE = {"tab": 5, "pipe": 4, "spaces": 3, "comma": 2, "semicolon": 1}


def resolve_delimiter(delimiter: str | None) -> str:
    """把 None / 各种别名规整成稳定 code；不认识的给出中文错误。"""
    if delimiter is None:
        return "auto"
    raw = str(delimiter).strip()
    if raw in ("", "auto", "自动识别"):
        return "auto"
    aliases = {
        "\t": "tab",
        "tab": "tab",
        "制表符": "tab",
        "|": "pipe",
        "pipe": "pipe",
        "竖线": "pipe",
        " ": "spaces",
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


def _split_pipe_line(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
        stripped = stripped[1:-1]
    reader = csv.reader([stripped], delimiter="|")
    try:
        fields = next(reader)
    except StopIteration:  # pragma: no cover - 空行已在调用方过滤
        return []
    return [field.strip() for field in fields]


def _split_line(line: str, code: str) -> list[str] | None:
    """按分隔符 code 切一行；Markdown 表格分隔行返回 None（应跳过）。"""
    if _MARKDOWN_SEPARATOR_RE.match(line):
        return None
    if code == "pipe":
        return _split_pipe_line(line)
    if code == "spaces":
        return _SPACES_SPLIT_RE.split(line.strip())
    char = _DELIMITER_CHARS[code]
    try:
        return next(csv.reader([line], delimiter=char))
    except csv.Error:
        return None


def _detect_code(text: str, *, default: str) -> str:
    """按「列数一致性 + 列数 > 1 + 行数」挑一个最像的分隔符；都切不开返回 default。"""
    lines = [line for line in text.splitlines() if line.strip()][:50]
    if not lines:
        return default
    best_code = default
    best_score = (0.0, 0, 0, 0)
    for code in ("tab", "pipe", "spaces", "comma", "semicolon"):
        parsed: list[list[str]] = []
        for line in lines:
            fields = _split_line(line, code)
            if fields is None:
                continue
            parsed.append(fields)
        if not parsed:
            continue
        cols = len(parsed[0])
        if cols < 2:
            continue
        consistent = sum(1 for fields in parsed if len(fields) == cols) / len(parsed)
        score = (consistent, min(len(parsed), 20), cols, _PREFERENCE[code])
        if score > best_score:
            best_score = score
            best_code = code
    return best_code


def _rows_to_text(rows: list[list[str]], delimiter: str) -> str:
    buffer = StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\n")
    writer.writerows(rows)
    return buffer.getvalue()


def normalize_text_table(
    text: str, delimiter: str | None = None, *, default: str = "comma"
) -> tuple[str, str, str, list[Notice]]:
    """把文本规整成可用单个字符分隔的 UTF-8 文本。

    返回（规整后的文本, 实际分隔符字符, 分隔符 code 对应标签, 说明列表）。
    - ``pipe``：去掉每行外层竖线、跳过 Markdown 对齐行，字段去首尾空白；
    - ``spaces``：按两个及以上空白切列，统一用 Tab 连接（单元格内的单个空格保留）；
    - 其余分隔符：不改原文。
    """
    code = resolve_delimiter(delimiter)
    notices: list[Notice] = []
    if code == "auto":
        code = _detect_code(text, default=default)
    label = DELIMITER_LABELS[code]
    manual = resolve_delimiter(delimiter) != "auto"
    if code == "spaces":
        rows: list[list[str]] = []
        for line in text.splitlines():
            if not line.strip():
                continue
            rows.append(_SPACES_SPLIT_RE.split(line.strip()))
        normalized = _rows_to_text(rows, "\t") if rows else ""
        char = "\t"
    elif code == "pipe":
        rows = []
        skipped = 0
        for line in text.splitlines():
            if not line.strip():
                continue
            if _MARKDOWN_SEPARATOR_RE.match(line):
                skipped += 1
                continue
            rows.append(_split_pipe_line(line))
        normalized = _rows_to_text(rows, "|") if rows else ""
        char = "|"
        if skipped:
            notices.append(
                Notice(
                    "markdown_table_separator_skipped",
                    f"识别到 {skipped} 行 Markdown 表格对齐行（---），已跳过，不当作数据。",
                    {"count": skipped},
                )
            )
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


def prepare_pasted_table(
    text: str, *, has_header: bool = True, delimiter: str | None = None
) -> tuple[bytes, tuple[Notice, ...]]:
    """把剪贴板/粘贴文本转成标准逗号 CSV 字节；无表头时自动补 列1…列N。"""
    if not text or not text.strip():
        raise TableError("粘贴内容是空的，请先从 Excel/WPS 复制一块表格区域再粘贴。", code="paste_empty")
    code = resolve_delimiter(delimiter)
    normalized, char, label, notices = normalize_text_table(text, code)
    rows: list[list[str]] = []
    try:
        for row in csv.reader(StringIO(normalized), delimiter=char):
            rows.append(row)
    except csv.Error as exc:
        raise TableError(
            f"粘贴文本无法按「{label}」解析，请检查引号是否成对，或换一个分隔符。",
            code="text_parse_error",
        ) from exc
    while rows and not any(cell.strip() for cell in rows[-1]):
        rows.pop()
    if not rows:
        raise TableError("粘贴内容里没有可解析的表格行。", code="paste_empty")
    width = max((len(row) for row in rows), default=0)
    if width < 1:
        raise TableError("粘贴内容里没有列。", code="paste_empty")
    notices.insert(
        0,
        Notice(
            "paste_import",
            "已读取粘贴文本（从 Excel/WPS 复制）；数据在本次会话内存中处理，不保存到磁盘。",
            {"has_header": has_header},
        ),
    )
    if not has_header:
        header = [f"列{i}" for i in range(1, width + 1)]
        rows.insert(0, header)
        notices.append(
            Notice(
                "paste_generated_header",
                f"粘贴内容按无表头处理，已自动生成列名（列1…列{width}）；如需改列名可在第 4 步重命名。",
                {"columns": width},
            )
        )
    rows = [row + [""] * (width - len(row)) if row else [""] * width for row in rows]
    data = _rows_to_text(rows, ",").encode("utf-8")
    return data, tuple(notices)
