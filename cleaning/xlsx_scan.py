"""XLSX 的流式预检：解压体积、真实行列数、工作表名与选表。

这一层只碰 zip 包和 XML，不 import openpyxl / pandas，所以解析之前就能拒绝
压缩炸弹和超大表——不用先把几百 MB 塞进内存。
"""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from array import array
from io import BytesIO
from typing import NamedTuple

from .errors import Deadline, TableError
from .limits import (
    Limits,
    check_shape_limits,
    current_limits,
    current_max_aux_elements,
    current_max_aux_text_bytes,
    current_max_cell_chars,
    current_max_expanded_bytes,
    current_max_sheets,
    raise_shape_limit,
)

XLSX_ONE_SHEET_HINT = (
    "本次只读取这一张工作表，其他工作表不读取（也不限额）；请拆分这张表，或用 Excel 删减行列后再上传。"
)

_MERGE_RE = re.compile(rb'<mergeCell\b[^>]*\bref="([A-Z]+)(\d+):([A-Z]+)(\d+)"')
_REF_RE = re.compile(r"([A-Za-z]+)(\d+)")
_STREAM_CHUNK = 1 << 16
_MERGE_TAIL = 128  # 合并单元格标签不会超过这个长度，够跨块匹配
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


class SkippedSheet(NamedTuple):
    """被跳过的超限工作表：名称、中文原因与结构化错误 code/params。"""

    name: str
    reason: str
    code: str
    params: dict[str, object]


def _col_to_number(letters: str) -> int:
    """A->1, Z->26, AA->27。"""
    cols = 0
    for ch in letters:
        cols = cols * 26 + (ord(ch) - 64)
    return cols


def _cell_too_large(length: int, limit: int) -> TableError:
    return TableError(
        f"单元格内容太长（{length:,} 个字符，超过上限 {limit:,} 个字符）；请缩短该单元格后重试，不会静默截断内容。",
        code="cell_too_large",
        params={"length": length, "limit": limit},
    )


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _aux_too_large(part: str, kind: str, value: int, limit: int) -> TableError:
    return TableError(
        f"XLSX 辅助部件「{part}」超过预算（{kind} {value:,}，上限 {limit:,}）；请用 Excel 重新保存或拆分文件。",
        code="xlsx_aux_too_large",
        params={"part": part, "kind": kind, "value": value, "limit": limit},
    )


def _scan_aux_part(archive: zipfile.ZipFile, part: str, deadline: Deadline | None = None) -> None:
    """扫描 workbook/styles 等辅助部件：限制元素数、文本字节数与解压字节数。"""
    if part not in archive.namelist():
        return
    limit_bytes = current_max_aux_text_bytes()
    limit_elements = current_max_aux_elements()
    info = archive.getinfo(part)
    if info.file_size > limit_bytes:
        raise _aux_too_large(part, "bytes", info.file_size, limit_bytes)
    elements = 0
    text_bytes = 0
    events = 0
    try:
        with archive.open(part) as stream:
            for event, elem in ET.iterparse(stream, events=("start", "end")):
                if event == "start":
                    elements += 1
                    if elements > limit_elements:
                        raise _aux_too_large(part, "elements", elements, limit_elements)
                else:
                    if elem.text:
                        text_bytes += len(elem.text.encode("utf-8"))
                        if text_bytes > limit_bytes:
                            raise _aux_too_large(part, "text_bytes", text_bytes, limit_bytes)
                    elem.clear()
                events += 1
                if deadline is not None and events % 20000 == 0:
                    deadline.check("预检 XLSX")
    except ET.ParseError as exc:
        raise TableError(
            "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
            code="xlsx_corrupt",
        ) from exc


def _read_shared_strings(archive: zipfile.ZipFile, deadline: Deadline | None = None) -> tuple[array, array]:
    """只记录每条共享字符串的字符数与 UTF-8 字节数（不保留文本内容）。

    未引用的共享字符串不在这里直接判超限：只有被选中工作表实际引用时才按
    单元格长度/引用展开字节预算处理。
    """
    chars = array("I")
    byte_lens = array("I")
    name = "xl/sharedStrings.xml"
    if name not in archive.namelist():
        return chars, byte_lens
    limit_elements = current_max_aux_elements()
    limit_bytes = current_max_aux_text_bytes()
    info = archive.getinfo(name)
    if info.file_size > limit_bytes:
        raise _aux_too_large(name, "bytes", info.file_size, limit_bytes)
    elements = 0
    text_bytes = 0
    try:
        with archive.open(name) as stream:
            si_chars = 0
            si_bytes = 0
            events = 0
            for event, elem in ET.iterparse(stream, events=("start", "end")):
                tag = _local(elem.tag)
                if event == "start":
                    elements += 1
                    if elements > limit_elements:
                        raise _aux_too_large(name, "elements", elements, limit_elements)
                    if tag == "si":
                        si_chars = 0
                        si_bytes = 0
                else:
                    if tag == "t":
                        text = elem.text or ""
                        byte_count = len(text.encode("utf-8"))
                        si_chars += len(text)
                        si_bytes += byte_count
                        text_bytes += byte_count
                        if text_bytes > limit_bytes:
                            raise _aux_too_large(name, "text_bytes", text_bytes, limit_bytes)
                    elif tag == "si":
                        chars.append(min(si_chars, 0xFFFFFFFF))
                        byte_lens.append(min(si_bytes, 0xFFFFFFFF))
                        elem.clear()
                events += 1
                if deadline is not None and events % 20000 == 0:
                    deadline.check("预检 XLSX")
    except ET.ParseError as exc:
        raise TableError(
            "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
            code="xlsx_corrupt",
        ) from exc
    return chars, byte_lens


def check_xlsx_uncompressed_size(data: bytes, limits: Limits | None = None) -> None:
    """XLSX 是压缩包：先看解压后的总大小，防止体积不大的压缩炸弹。"""
    lim = limits or current_limits()
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            total = sum(entry.file_size for entry in archive.infolist())
    except (zipfile.BadZipFile, OSError) as exc:
        raise TableError(
            "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
            code="xlsx_corrupt",
        ) from exc
    if total > lim.max_xlsx_uncompressed_bytes:
        total_mb = total / 1024 / 1024
        limit_mb = lim.max_xlsx_uncompressed_mb
        raise TableError(
            f"XLSX 解压后约 {total_mb:.0f} MB，超过上限 {limit_mb} MB；"
            "请拆分后再上传，也可以用环境变量 TABLE_CLEANER_MAX_XLSX_MB 调大上限。",
            code="xlsx_uncompressed_too_large",
            params={
                "total_bytes": total,
                "limit_bytes": lim.max_xlsx_uncompressed_bytes,
                "total_mb": total_mb,
                "limit_mb": limit_mb,
            },
        )


def _scan_xlsx_sheet_stats(
    stream,
    source: str,
    hint: str = "",
    limits: Limits | None = None,
    header_rows: int = 1,
    deadline: Deadline | None = None,
    shared: tuple[array, array] | None = None,
) -> tuple[int, int, int]:
    """流式扫工作表 XML：真实行数/列号、行号跨度、元素总数、单格长度与引用展开字节。

    - 列号：有 ``r`` 属性按引用，无 ``r`` 属性按同行顺序位置累计（OOXML 缺省语义）。
    - 行号跨度：稀疏行号（如 ``A10000000``）按最大行号限制，防 openpyxl 分配巨型行表。
    - 元素总数：每个 ``<c>`` 元素都计数（含同坐标重复），防同坐标元素绕过行列限额。
    - 单格长度：内联文本/公式/值逐格累计；共享字符串只在校验引用时取长度。
    - 引用展开字节：逐格文本字节（共享字符串按引用展开）累计预算。
    返回（行标签数，最大列号）；行标签数含表头。
    """
    lim = limits or current_limits()
    limit_chars = current_max_cell_chars()
    expanded_limit = current_max_expanded_bytes()
    shared_chars, shared_bytes = shared if shared is not None else (array("I"), array("I"))
    rows = 0
    cols = 1
    row_cells = 0
    row_max = 0
    row_limit = lim.max_rows + header_rows
    max_row_seen = 0
    elements = 0
    expanded = 0
    cell_type = ""
    cell_chars = 0
    cell_bytes = 0
    events = 0
    row_seen_cols: set[int] = set()
    row_has_content = False
    data_content_rows = 0
    seen_row_numbers: set[int] = set()

    def track_row_text(text_value: str) -> int:
        nonlocal max_row_seen
        digits = text_value.strip()
        if not digits.isdigit() or len(digits) > 7:
            raise TableError(
                f"{source}的行号引用「{text_value[:20]}」超过上限（最多 {row_limit:,} 行）；"
                "请删除空白行或拆分后再上传。",
                code="limit_row_span",
                params={"row": row_limit + 1, "limit": row_limit},
            )
        row_number = int(digits)
        if row_number > max_row_seen:
            max_row_seen = row_number
        return row_number

    try:
        for event, elem in ET.iterparse(stream, events=("start", "end")):
            tag = _local(elem.tag)
            if event == "start":
                if tag == "row":
                    rows += 1
                    row_cells = 0
                    row_max = 0
                    row_seen_cols = set()
                    row_has_content = False
                    row_ref = elem.get("r")
                    if row_ref:
                        row_number = track_row_text(row_ref)
                        if row_number in seen_row_numbers:
                            raise TableError(
                                f"{source}里重复出现第 {row_number} 行；请用 Excel 重新保存后再上传。",
                                code="duplicate_cell_ref",
                                params={"row": row_number, "col": 0},
                            )
                        seen_row_numbers.add(row_number)
                elif tag == "c":
                    elements += 1
                    if elements > lim.max_cells:
                        raise TableError(
                            f"{source}的单元格元素数量 {elements:,} 超过上限 {lim.max_cells:,} 个；请拆分后再上传。",
                            code="limit_cells",
                            params={
                                "rows": max(rows - header_rows, 0),
                                "cols": cols,
                                "cells": elements,
                                "limit": lim.max_cells,
                            },
                        )
                    ref = elem.get("r")
                    if ref is not None:
                        match = _REF_RE.fullmatch(ref.strip())
                        if not match:
                            raise TableError(
                                f"{source}里出现非法单元格引用「{ref[:16]}」；请用 Excel 重新保存后再上传。",
                                code="xlsx_corrupt",
                            )
                        letters = match.group(1)
                        if len(letters) > 3:
                            raise TableError(
                                f"{source}里出现超过 3 个字母的列引用「{ref[:16]}」；Excel 列名最多 3 个字母。",
                                code="invalid_column_ref",
                                params={"ref": ref[:16], "limit_letters": 3},
                            )
                        row_cells = _col_to_number(letters.upper())
                        track_row_text(match.group(2))
                    else:
                        row_cells += 1
                    if row_cells in row_seen_cols:
                        raise TableError(
                            f"{source}里有重复的单元格坐标（第 {rows} 行第 {row_cells} 列多次出现）；"
                            "请用 Excel 重新保存后再上传。",
                            code="duplicate_cell_ref",
                            params={"row": rows, "col": row_cells},
                        )
                    row_seen_cols.add(row_cells)
                    if row_cells > row_max:
                        row_max = row_cells
                    if row_max > cols:
                        cols = row_max
                        if cols > lim.max_cols:
                            raise_shape_limit(max(rows - header_rows, 0), cols, source, hint, lim)
                    cell_type = elem.get("t") or ""
                    cell_chars = 0
                    cell_bytes = 0
            else:
                if tag in ("t", "f"):
                    text = elem.text or ""
                    cell_chars += len(text)
                    cell_bytes += len(text.encode("utf-8"))
                    if cell_chars > limit_chars:
                        raise _cell_too_large(cell_chars, limit_chars)
                elif tag == "v":
                    text = elem.text or ""
                    if cell_type == "s":
                        if shared_chars:
                            try:
                                index = int(text.strip())
                            except ValueError as exc:
                                raise TableError(
                                    "XLSX 无法打开：共享字符串引用无效，文件可能已损坏。",
                                    code="xlsx_corrupt",
                                ) from exc
                            if index < 0 or index >= len(shared_chars):
                                raise TableError(
                                    "XLSX 无法打开：共享字符串引用无效，文件可能已损坏。",
                                    code="xlsx_corrupt",
                                )
                            cell_chars = int(shared_chars[index])
                            if cell_chars > limit_chars:
                                raise _cell_too_large(cell_chars, limit_chars)
                            cell_bytes += int(shared_bytes[index])
                    else:
                        cell_chars += len(text)
                        cell_bytes += len(text.encode("utf-8"))
                        if cell_chars > limit_chars:
                            raise _cell_too_large(cell_chars, limit_chars)
                elif tag == "c":
                    if cell_chars > 0:
                        row_has_content = True
                    expanded += cell_bytes
                    if expanded > expanded_limit:
                        raise TableError(
                            f"{source}的单元格文本展开后约 {expanded:,} 字节，超过上限 "
                            f"{expanded_limit:,} 字节（共享字符串引用放大）；请拆分后再上传。",
                            code="limit_expanded_bytes",
                            params={"bytes": expanded, "limit": expanded_limit},
                        )
                    elem.clear()
                elif tag == "row":
                    if row_has_content and rows > header_rows:
                        data_content_rows += 1
                    elem.clear()
            events += 1
            if deadline is not None and events % 20000 == 0:
                deadline.check("预检 XLSX")
    except ET.ParseError as exc:
        raise TableError(
            "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
            code="xlsx_corrupt",
        ) from exc
    # 行数超限在扫完后再报：错误文案里的行数与旧版逐块统计口径一致（真实总行数）
    if rows - header_rows > lim.max_rows:
        raise_shape_limit(max(rows - header_rows, 0), cols, source, hint, lim)
    # 行号跨度（稀疏行号）在行数未超限时才单独拒绝，避免改变超行文件的既有提示口径
    if max_row_seen > row_limit:
        raise TableError(
            f"{source}的行号跨度 {max_row_seen:,} 超过上限（最多 {row_limit:,} 行）；请删除空白行或拆分后再上传。",
            code="limit_row_span",
            params={"row": max_row_seen, "limit": row_limit},
        )
    return max(rows, 0), cols, data_content_rows


def scan_xlsx_sheet(
    stream,
    source: str,
    hint: str = "",
    limits: Limits | None = None,
    header_rows: int = 1,
    deadline: Deadline | None = None,
    shared: tuple[array, array] | None = None,
):
    """公开包装：返回（行标签数，最大列号）；详细内容行信息在内部使用。"""
    rows, cols, _ = _scan_xlsx_sheet_stats(stream, source, hint, limits, header_rows, deadline, shared)
    return rows, cols


def count_data_merges(archive: zipfile.ZipFile, part: str, header_rows: int = 1) -> int:
    """数「压在数据行上」的合并单元格区域个数（只扫 XML，不开 openpyxl）。

    合并区域只有左上角单元格有值，其余格子 pandas 读出来是空的——用户勾「删除指定列中
    有空值的行」时，这些行会被当空值行删掉。表头行及以上的合并（标题、合并表头）
    不算，因为那部分本来就说明过了。读不了就返回 0，不因为提示功能让文件打不开。
    """
    count = 0
    try:
        with archive.open(part) as stream:
            tail = b""
            while True:
                chunk = stream.read(_STREAM_CHUNK)
                if not chunk:
                    break
                window = tail + chunk
                for match in _MERGE_RE.finditer(window):
                    # 只数「整条标签在上一块里还没数完」的，避免跨块重复计数
                    if match.end() > len(tail) and int(match.group(4)) > header_rows:
                        count += 1
                tail = window[-_MERGE_TAIL:]
    except (KeyError, OSError):
        return 0
    return count


def xlsx_sheet_names(archive: zipfile.ZipFile) -> dict[str, str]:
    """工作表 XML 路径 → 用户在 Excel 里看到的工作表名。"""
    try:
        rels_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        workbook_root = ET.fromstring(archive.read("xl/workbook.xml"))
    except (KeyError, ET.ParseError):
        return {}

    targets: dict[str, str] = {}
    for rel in rels_root.iter():
        if not rel.tag.endswith(("}Relationship", "Relationship")):
            continue
        rid, target = rel.get("Id"), rel.get("Target")
        if not (rid and target) or rel.get("TargetMode") == "External":
            continue
        if target.startswith("/"):
            targets[rid] = posixpath.normpath(target.lstrip("/"))
        else:
            targets[rid] = posixpath.normpath(posixpath.join("xl", target))

    names: dict[str, str] = {}
    for element in workbook_root.iter():
        if not element.tag.endswith(("}sheet", "sheet")):
            continue
        sheet_name = element.get("name")
        rid = element.get(_REL_ID) or next(
            (v for k, v in element.attrib.items() if k.rsplit("}", 1)[-1] == "id" and v), None
        )
        part = targets.get(rid) if rid else None
        if sheet_name is not None and part:
            names[part] = sheet_name
    return names


def _scan_part_stats(
    archive: zipfile.ZipFile,
    part: str,
    label: str,
    total: int,
    limits: Limits | None = None,
    header_rows: int = 1,
    deadline: Deadline | None = None,
    shared: tuple[array, array] | None = None,
) -> tuple[int, int, int]:
    lim = limits or current_limits()
    source = f"这份 XLSX 的工作表「{label}」（{part.rsplit('/', 1)[-1]}，文件共 {total} 个工作表）"
    if shared is None:
        shared = _read_shared_strings(archive, deadline)
    with archive.open(part) as stream:  # 只读需要的字节，不整个读进内存
        rows, cols, content_rows = _scan_xlsx_sheet_stats(
            stream, source, XLSX_ONE_SHEET_HINT, lim, header_rows, deadline, shared
        )
    data_rows = max(rows - header_rows, 0)
    check_shape_limits(data_rows, cols, source, XLSX_ONE_SHEET_HINT, lim)
    return rows, cols, content_rows


def scan_part(
    archive: zipfile.ZipFile,
    part: str,
    label: str,
    total: int,
    limits: Limits | None = None,
    header_rows: int = 1,
    deadline: Deadline | None = None,
    shared: tuple[array, array] | None = None,
) -> tuple[int, int]:
    """扫一张工作表并做行列/单元格/资源限额（预检与「跳过空白表」共用同一段逻辑）。"""
    rows, cols, _ = _scan_part_stats(archive, part, label, total, limits, header_rows, deadline, shared)
    return rows, cols


def limit_reason(exc: TableError) -> str:
    """把超限长提示压成一句短的，用来写「这张表被跳过」的说明。"""
    text = str(exc).split("；")[0].rstrip("。")
    if "）的" in text:
        return text.split("）的", 1)[1]
    return text


def _pick_xlsx_sheet_structured(
    data: bytes,
    sheet: str | None = None,
    limits: Limits | None = None,
    header_rows: int = 1,
    allow_empty: bool = False,
    deadline: Deadline | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], int, tuple[SkippedSheet, ...]]:
    """同 ``pick_xlsx_sheet``，但被跳过的工作表带结构化错误 code/params。"""
    lim = limits or current_limits()
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            shared = _read_shared_strings(archive, deadline)
            _scan_aux_part(archive, "xl/workbook.xml", deadline)
            _scan_aux_part(archive, "xl/styles.xml", deadline)
            names = xlsx_sheet_names(archive)
            present = set(archive.namelist())
            parts = [n for n in names if n.startswith("xl/worksheets/") and n in present] or sorted(
                n for n in present if n.startswith("xl/worksheets/") and "/_rels/" not in n and n.endswith(".xml")
            )
            if not parts:
                return (), (), 0, ()
            max_sheets = current_max_sheets()
            if len(parts) > max_sheets:
                raise TableError(
                    f"工作簿里有 {len(parts)} 个工作表，超过上限 {max_sheets} 个；请拆分或用 Excel 删掉用不到的表格。",
                    code="limit_sheets",
                    params={"sheets": len(parts), "limit": max_sheets},
                )
            labels = tuple(names.get(part) or f"第 {index} 个工作表" for index, part in enumerate(parts, 1))
            duplicate_names = sorted({name for name in labels if labels.count(name) > 1})
            if duplicate_names:
                raise TableError(
                    f"工作簿里有重复的工作表名：{'、'.join(duplicate_names[:5])}；请改成唯一名称后重试。",
                    code="duplicate_sheet_names",
                    params={"sheets": duplicate_names[:5]},
                )
            total = len(parts)
            if sheet is not None:
                if sheet not in labels:
                    raise TableError(
                        f"工作簿里没有名为「{sheet}」的工作表，可选：{'、'.join(labels)}。",
                        code="sheet_not_found",
                        params={"sheet": sheet, "available": list(labels)},
                    )
                targets: range | list[int] = [labels.index(sheet)]
            else:
                targets = range(total)
            skipped: list[SkippedSheet] = []
            fallback_index: int | None = None
            for index in targets:
                try:
                    rows, _, content_rows = _scan_part_stats(
                        archive, parts[index], labels[index], total, lim, header_rows, deadline, shared
                    )
                except TableError as exc:
                    if sheet is not None:
                        raise  # 用户点名要的表，任何超限/坏数据必须照实报错
                    skipped.append(SkippedSheet(labels[index], limit_reason(exc), exc.code, dict(exc.params)))
                    continue
                if sheet is not None:
                    return labels, tuple(parts), index, tuple(skipped)
                if content_rows > 0:
                    return labels, tuple(parts), index, tuple(skipped)
                # 只有表头/空白行的表先记住，继续找有内容行的工作表；找不到才回退它
                if allow_empty and rows >= header_rows and fallback_index is None:
                    fallback_index = index
            if fallback_index is not None:
                return labels, tuple(parts), fallback_index, tuple(skipped)
            if skipped:
                detail = "；".join(f"「{item.name}」{item.reason}" for item in skipped)
                raise TableError(
                    f"这个文件的每张工作表都超过了单表上限：{detail}。请拆分文件，或先用 Excel 删掉用不到的表再上传。",
                    code="all_sheets_over_limit",
                    params={
                        "sheets": [
                            {"name": item.name, "reason_code": item.code, "reason_params": item.params}
                            for item in skipped
                        ]
                    },
                )
            hint = (
                f"当前「表头在第几行」是第 {header_rows} 行，如果表头没这么靠下，把它调小再试。"
                if header_rows > 1
                else ""
            )
            raise TableError(
                "工作簿里没有数据行（所有工作表都为空，或只有表头）。" + hint,
                code="xlsx_all_sheets_empty",
                params={"header_row": header_rows},
            )
    except zipfile.BadZipFile:
        return (), (), 0, ()


def pick_xlsx_sheet(
    data: bytes,
    sheet: str | None = None,
    limits: Limits | None = None,
    header_rows: int = 1,
    allow_empty: bool = False,
    deadline: Deadline | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], int, tuple[tuple[str, str], ...]]:
    """流式扫工作表，挑出起始解析位置并做限额检查（公开包装，返回旧 4 字段结构）。"""
    labels, parts, index, skipped = _pick_xlsx_sheet_structured(
        data, sheet, limits, header_rows, allow_empty=allow_empty, deadline=deadline
    )
    return labels, parts, index, tuple((item.name, item.reason) for item in skipped)
