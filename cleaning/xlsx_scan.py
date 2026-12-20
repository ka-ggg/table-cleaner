"""XLSX 的流式预检：解压体积、真实行列数、工作表名与选表。

这一层只碰 zip 包和 XML，不 import openpyxl / pandas，所以解析之前就能拒绝
压缩炸弹和超大表——不用先把几百 MB 塞进内存。
"""

from __future__ import annotations

import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile
from io import BytesIO
from typing import Any, Generator, NamedTuple, cast

from .errors import Deadline, TableError
from .limits import (
    Limits,
    check_shape_limits,
    current_limits,
    current_max_aux_elements,
    current_max_cell_chars,
    current_max_expanded_bytes,
    current_max_manifest_bytes,
    current_max_manifest_elements,
    current_max_shared_string_elements,
    current_max_sheets,
    current_max_xml_attributes,
    current_max_xml_elements,
    current_max_xml_text_bytes,
    current_max_zip_entries,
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


def _unsupported_part(part: str, reason: str) -> TableError:
    return TableError(
        f"XLSX 部件「{part}」不在标准位置或不受支持（{reason}）；请用 Excel 重新保存后再上传。",
        code="xlsx_unsupported_part",
        params={"part": part, "reason": reason},
    )


def _resolve_rel(base_dir: str, target: str) -> str:
    if target.startswith("/"):
        return posixpath.normpath(target.lstrip("/"))
    return posixpath.normpath(posixpath.join(base_dir, target))


class _SafeStream:
    """流式 XML 守卫：UTF-8 编码、DTD/实体、单标签/属性字节上限与解压字节上限。"""

    def __init__(
        self,
        inner,
        part: str,
        max_bytes: int | None = None,
        *,
        max_tag_bytes: int | None = 4_096,
        max_quote_bytes: int | None = None,
    ) -> None:
        self.inner = inner
        self.part = part
        self.max_bytes = max_bytes
        self.max_tag_bytes = max_tag_bytes
        self.max_quote_bytes = max_quote_bytes
        self.total = 0
        self.tail = b""
        self.checked_encoding = False
        self.state = 0  # 0 text, 1 tag, 2 single quote, 3 double quote
        self.quote = 0
        self.tag_bytes = 0
        self.quote_bytes = 0

    def _check_encoding(self, data: bytes) -> None:
        self.checked_encoding = True
        if data.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in data[:1024]:
            raise TableError(
                f"XLSX 部件「{self.part}」不是 UTF-8 编码的 XML，已拒绝解析。",
                code="xlsx_unsupported_part",
                params={"part": self.part, "reason": "non-UTF-8 XML encoding"},
            )
        head = data[:1024]
        match = re.search(rb"encoding\s*=\s*['\"]([^'\"]+)['\"]", head, re.IGNORECASE)
        if match and match.group(1).lower() not in (b"utf-8", b"utf8"):
            raise TableError(
                f"XLSX 部件「{self.part}」声明了非 UTF-8 编码，已拒绝解析。",
                code="xlsx_unsupported_part",
                params={"part": self.part, "reason": "non-UTF-8 declared encoding"},
            )

    def read(self, size: int = -1) -> bytes:
        data = self.inner.read(size)
        if not data:
            return data
        if not self.checked_encoding:
            self._check_encoding(data)
        self.total += len(data)
        if self.max_bytes is not None and self.total > self.max_bytes:
            raise _aux_too_large(self.part, "bytes", self.total, self.max_bytes)
        probe = (self.tail + data).lower()
        if b"<!doctype" in probe or b"<!entity" in probe:
            raise TableError(
                f"XLSX 部件「{self.part}」包含 XML 实体声明，已拒绝解析。",
                code="xlsx_unsupported_part",
                params={"part": self.part, "reason": "DTD/entity declaration"},
            )
        self.tail = probe[-16:]
        if self.max_tag_bytes is not None or self.max_quote_bytes is not None:
            for byte in data:
                if self.state == 0:
                    if byte == 60:  # <
                        self.state = 1
                        self.tag_bytes += 1
                        if self.max_tag_bytes is not None and self.tag_bytes > self.max_tag_bytes:
                            raise _aux_too_large(self.part, "tag_bytes", self.tag_bytes, self.max_tag_bytes)
                    elif byte == 0:
                        raise TableError(
                            f"XLSX 部件「{self.part}」包含 NUL 字节，已拒绝解析。",
                            code="xlsx_unsupported_part",
                            params={"part": self.part, "reason": "NUL byte"},
                        )
                elif self.state == 1:
                    self.tag_bytes += 1
                    if self.max_tag_bytes is not None and self.tag_bytes > self.max_tag_bytes:
                        raise _aux_too_large(self.part, "tag_bytes", self.tag_bytes, self.max_tag_bytes)
                    if byte in (39, 34):
                        self.quote = byte
                        self.state = 2 if byte == 39 else 3
                    elif byte == 62:  # >
                        self.state = 0
                        self.tag_bytes = 0
                else:
                    self.tag_bytes += 1
                    if self.max_tag_bytes is not None and self.tag_bytes > self.max_tag_bytes:
                        raise _aux_too_large(self.part, "tag_bytes", self.tag_bytes, self.max_tag_bytes)
                    if byte == self.quote:
                        self.state = 1
                    else:
                        self.quote_bytes += 1
                        if self.max_quote_bytes is not None and self.quote_bytes > self.max_quote_bytes:
                            raise _aux_too_large(self.part, "quote_bytes", self.quote_bytes, self.max_quote_bytes)
        return data

    def close(self) -> None:
        self.inner.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _scaled_xml_budgets(lim: Limits) -> tuple[int, int, int, int]:
    """按 Limits 分层计算聚合/单表 XML 预算（与 256MB 运行时校准）。"""
    elements = min(
        current_max_xml_elements(),
        max(10_000, lim.max_cells * 3 + lim.max_rows + 5_000),
    )
    attrs = min(
        current_max_xml_attributes(),
        max(20_000, lim.max_cells * 4 + lim.max_rows * 2 + 10_000),
    )
    text_bytes = min(
        current_max_xml_text_bytes(),
        max(2 * 1024 * 1024, min(lim.max_upload_bytes * 2, current_max_xml_text_bytes())),
    )
    aux_elements = min(current_max_aux_elements(), max(2_000, lim.max_cells * 6 + 5_000))
    return elements, attrs, text_bytes, aux_elements


class _XmlBudget:
    """聚合 XML 预算：元素/属性/属性值字节/正文与尾文本，start 事件即计数。"""

    def __init__(
        self,
        max_elements: int,
        max_attrs: int,
        max_text: int,
        *,
        aux_elements: int | None = None,
    ) -> None:
        self.max_elements = max_elements
        self.max_attrs = max_attrs
        self.max_text = max_text
        self.aux_elements = aux_elements
        self.elements = 0
        self.attrs = 0
        self.text = 0
        self.part_elements: dict[str, int] = {}

    def _add_text(self, count: int) -> None:
        self.text += count
        if self.text > self.max_text:
            raise _aux_too_large("package", "text_bytes", self.text, self.max_text)

    def start(self, part: str, elem) -> None:
        self.elements += 1
        self.attrs += len(elem.attrib)
        if self.elements > self.max_elements:
            raise _aux_too_large("package", "elements", self.elements, self.max_elements)
        if self.attrs > self.max_attrs:
            raise _aux_too_large("package", "attributes", self.attrs, self.max_attrs)
        if self.aux_elements is not None:
            count = self.part_elements.get(part, 0) + 1
            self.part_elements[part] = count
            if count > self.aux_elements:
                raise _aux_too_large(part, "elements", count, self.aux_elements)
        attr_bytes = sum(
            len(str(key).encode("utf-8")) + len(str(value).encode("utf-8")) for key, value in elem.attrib.items()
        )
        if attr_bytes:
            self._add_text(attr_bytes)

    def end(self, part: str, elem) -> None:
        text = elem.text or ""
        tail = elem.tail or ""
        if text or tail:
            self._add_text(len(text.encode("utf-8")) + len(tail.encode("utf-8")))


def _iter_xml(
    archive: zipfile.ZipFile,
    part: str,
    max_bytes: int | None,
    deadline: Deadline | None,
    callback=None,
    *,
    start_callback=None,
    max_depth: int = 64,
    max_tag_bytes: int | None = 4_096,
    max_quote_bytes: int | None = None,
    budget: _XmlBudget | None = None,
):
    """流式 iterparse：start 计数/深度上限、UTF-8/DTD/标签字节守卫、周期 root.clear()。"""
    try:
        inner = archive.open(part)
    except KeyError as exc:
        raise TableError(f"XLSX 缺少部件「{part}」。", code="xlsx_corrupt") from exc
    with _SafeStream(inner, part, max_bytes, max_tag_bytes=max_tag_bytes, max_quote_bytes=max_quote_bytes) as safe:
        root = None
        depth = 0
        events = 0
        try:
            for event, elem in ET.iterparse(safe, events=("start", "end")):
                if event == "start":
                    if root is None:
                        root = elem
                    depth += 1
                    if depth > max_depth:
                        raise _aux_too_large(part, "xml_depth", depth, max_depth)
                    if budget is not None:
                        budget.start(part, elem)
                    if start_callback is not None:
                        start_callback(elem)
                else:
                    depth -= 1
                    if budget is not None:
                        budget.end(part, elem)
                    if callback is not None:
                        callback(elem)
                    elem.clear()
                    events += 1
                    if root is not None and (events & 1023) == 0:
                        root.clear()
                    if deadline is not None and events % 20000 == 0:
                        deadline.check("预检 XLSX")
        except ET.ParseError as exc:
            raise TableError(
                "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
                code="xlsx_corrupt",
            ) from exc
    return events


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


class _SharedStringsProvider:
    """按需流式解析 sharedStrings：未引用的字符串不读取；请求到哪条解析到哪条。"""

    def __init__(self, archive: zipfile.ZipFile, lim: Limits, deadline: Deadline | None = None) -> None:
        self.archive = archive
        self.lim = lim
        self.deadline = deadline
        self.name = "xl/sharedStrings.xml"
        self.exists = self.name in archive.namelist()
        self.max_elements = min(current_max_shared_string_elements(), max(100_000, lim.max_cells * 8))
        self.max_text = min(_scaled_xml_budgets(lim)[2], lim.max_upload_bytes)
        self.entries: list[tuple[str, int, int, bool]] = []
        self._gen: Generator[tuple[str, int, int, bool], None, None] | None = None
        self._exhausted = False
        self._elements = 0
        self._text_bytes = 0

    def _iter_entries(self):
        if not self.exists:
            return
        root = None
        depth = 0
        events = 0
        si_texts: list[str] = []
        si_bytes = 0
        si_non_space = False
        with _SafeStream(
            archive_stream := self.archive.open(self.name), self.name, None, max_quote_bytes=self.max_text
        ) as stream:
            try:
                for event, elem in ET.iterparse(stream, events=("start", "end")):
                    tag = _local(elem.tag)
                    if event == "start":
                        if root is None:
                            root = elem
                        depth += 1
                        self._elements += 1
                        if depth > 64:
                            raise _aux_too_large(self.name, "xml_depth", depth, 64)
                        if self._elements > self.max_elements:
                            raise _aux_too_large(self.name, "elements", self._elements, self.max_elements)
                        if tag == "si":
                            si_texts = []
                            si_bytes = 0
                            si_non_space = False
                    else:
                        depth -= 1
                        if tag == "t":
                            text = elem.text or ""
                            byte_count = len(text.encode("utf-8"))
                            si_texts.append(text)
                            si_bytes += byte_count
                            self._text_bytes += byte_count
                            if self._text_bytes > self.max_text:
                                raise _aux_too_large(self.name, "text_bytes", self._text_bytes, self.max_text)
                            if text.strip():
                                si_non_space = True
                        elif tag == "si":
                            text = "".join(si_texts)
                            yield (text, len(text), si_bytes, si_non_space)
                            elem.clear()
                        events += 1
                        if root is not None and (events & 1023) == 0:
                            root.clear()
                        if self.deadline is not None and events % 20000 == 0:
                            self.deadline.check("预检 XLSX")
            except ET.ParseError as exc:
                raise TableError(
                    "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
                    code="xlsx_corrupt",
                ) from exc
        del archive_stream

    def lookup(self, index: int) -> tuple[str, int, int, bool]:
        if index < 0:
            raise TableError("XLSX 无法打开：共享字符串引用无效，文件可能已损坏。", code="xlsx_corrupt")
        if self._gen is None and not self._exhausted:
            if not self.exists:
                self._exhausted = True
            else:
                self._gen = self._iter_entries()
        if not self._exhausted:
            gen = self._gen
            assert gen is not None
            while len(self.entries) <= index:
                try:
                    self.entries.append(next(gen))
                except StopIteration:
                    self._exhausted = True
                    break
        if index >= len(self.entries):
            raise TableError("XLSX 无法打开：共享字符串引用无效，文件可能已损坏。", code="xlsx_corrupt")
        return self.entries[index]

    def close(self) -> None:
        if self._gen is not None:
            self._gen.close()
            self._gen = None


def _lookup_shared(shared: object, index: int) -> tuple[int, int, bool]:
    if isinstance(shared, _SharedStringsProvider):
        _, chars, bytes_, non_space = shared.lookup(index)
        return chars, bytes_, non_space
    shared_any = cast(Any, shared)
    shared_chars, shared_bytes, shared_non_space = shared_any
    if index < 0 or index >= len(shared_chars):
        raise TableError("XLSX 无法打开：共享字符串引用无效，文件可能已损坏。", code="xlsx_corrupt")
    return int(shared_chars[index]), int(shared_bytes[index]), bool(shared_non_space[index])


def _scan_xlsx_sheet_stats(
    stream,
    source: str,
    hint: str = "",
    limits: Limits | None = None,
    header_rows: int = 1,
    deadline: Deadline | None = None,
    shared: object | None = None,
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
    expanded_limit = min(current_max_expanded_bytes(), lim.max_upload_bytes)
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
    cell_non_space = False
    data_content_rows = 0
    seen_row_numbers: set[int] = set()
    current_row_number = 0
    sheet_elements = 0
    sheet_attributes = 0
    max_xml_elements, max_xml_attributes, max_xml_text, _ = _scaled_xml_budgets(lim)
    sheet_text_bytes = 0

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

    root = None
    depth = 0
    try:
        for event, elem in ET.iterparse(stream, events=("start", "end")):
            tag = _local(elem.tag)
            if event == "start":
                depth += 1
                if depth > 64:
                    raise _aux_too_large(source, "xml_depth", depth, 64)
                if root is None:
                    root = elem
                sheet_elements += 1
                sheet_attributes += len(elem.attrib)
                sheet_text_bytes += len(tag.encode("utf-8")) + sum(
                    len(str(k).encode("utf-8")) + len(str(v).encode("utf-8")) for k, v in elem.attrib.items()
                )
                if sheet_elements > max_xml_elements:
                    raise _aux_too_large(source, "elements", sheet_elements, max_xml_elements)
                if sheet_attributes > max_xml_attributes:
                    raise _aux_too_large(source, "attributes", sheet_attributes, max_xml_attributes)
                if sheet_text_bytes > max_xml_text:
                    raise _aux_too_large(source, "text_bytes", sheet_text_bytes, max_xml_text)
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
                        current_row_number = row_number
                    else:
                        current_row_number = rows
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
                        ref_row = track_row_text(match.group(2))
                        if ref_row != current_row_number:
                            raise TableError(
                                f"{source}里单元格引用行号与所在行不一致（第 {ref_row} 行引用出现在第 {current_row_number} 行）；"
                                "请用 Excel 重新保存后再上传。",
                                code="duplicate_cell_ref",
                                params={"row": ref_row, "col": row_cells},
                            )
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
                    cell_non_space = False
            else:
                if tag in ("t", "f"):
                    text = elem.text or ""
                    cell_chars += len(text)
                    cell_bytes += len(text.encode("utf-8"))
                    if text.strip():
                        cell_non_space = True
                    if cell_chars > limit_chars:
                        raise _cell_too_large(cell_chars, limit_chars)
                elif tag == "v":
                    text = elem.text or ""
                    if cell_type == "s":
                        try:
                            index = int(text.strip())
                        except ValueError as exc:
                            raise TableError(
                                "XLSX 无法打开：共享字符串引用无效，文件可能已损坏。",
                                code="xlsx_corrupt",
                            ) from exc
                        cell_chars, shared_byte_count, shared_non_space = _lookup_shared(shared, index)
                        if cell_chars > limit_chars:
                            raise _cell_too_large(cell_chars, limit_chars)
                        cell_bytes += shared_byte_count
                        if shared_non_space:
                            cell_non_space = True
                    else:
                        cell_chars += len(text)
                        cell_bytes += len(text.encode("utf-8"))
                        if text.strip():
                            cell_non_space = True
                        if cell_chars > limit_chars:
                            raise _cell_too_large(cell_chars, limit_chars)
                elif tag == "c":
                    if cell_non_space:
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
            if event == "end":
                depth -= 1
            events += 1
            if root is not None and (events & 1023) == 0:
                root.clear()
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
    shared: object | None = None,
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
    shared: object | None = None,
) -> tuple[int, int, int]:
    lim = limits or current_limits()
    source = f"这份 XLSX 的工作表「{label}」（{part.rsplit('/', 1)[-1]}，文件共 {total} 个工作表）"
    own_shared = shared is None
    if shared is None:
        shared = _SharedStringsProvider(archive, lim, deadline)
    _, _, max_text, _ = _scaled_xml_budgets(lim)
    with _SafeStream(archive.open(part), part, lim.max_xlsx_uncompressed_bytes, max_quote_bytes=max_text) as stream:
        rows, cols, content_rows = _scan_xlsx_sheet_stats(
            stream, source, XLSX_ONE_SHEET_HINT, lim, header_rows, deadline, shared
        )
    if own_shared and isinstance(shared, _SharedStringsProvider):
        shared.close()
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
    shared: object | None = None,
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
    """公开旧接口包装：内部走净化 zip 预检流程。"""
    prepared = prepare_xlsx_read(
        data,
        sheet,
        limits,
        header_rows=header_rows,
        allow_empty=allow_empty,
        deadline=deadline,
    )
    return prepared.labels, prepared.parts, prepared.index, prepared.skipped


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


# ---------------------------------------------------------------- 净化 zip 管线


class SanitizedWorkbook:
    """预检 + 选中工作表后的净化结果：只含白名单部件的 zip 字节。"""

    def __init__(
        self,
        labels: tuple[str, ...],
        parts: tuple[str, ...],
        index: int,
        skipped: tuple[SkippedSheet, ...],
        data: bytes,
        stripped_active: tuple[str, ...],
    ) -> None:
        self.labels = labels
        self.parts = parts
        self.index = index
        self.skipped = skipped
        self.data = data
        self.stripped_active = stripped_active


def _qname(base_tag: str, local: str) -> str:
    if base_tag.startswith("{") and "}" in base_tag:
        return base_tag[: base_tag.index("}") + 1] + local
    return local


def _xml_attr(value: object) -> str:
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _sanitize_sheet_element(raw: bytes, provider: _SharedStringsProvider, name: str) -> ET.Element:
    """只保留 sheetData 单元格值与 mergeCells；共享串展开为 inlineStr，公式/富文本/绘图剥离。

    处理过的原始 row/cell 立即 clear 并从树里摘除，避免「原树 + 新树 + 序列化字节」三份
    同时常驻；新树随后由 ``_build_sanitized_zip`` 流式写进 zip，不再先物化整份 XML bytes。
    """
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise TableError(
            "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
            code="xlsx_corrupt",
        ) from exc
    new_root = ET.Element(root.tag)
    for child in list(root):
        root.remove(child)
        lname = _local(child.tag)
        if lname == "sheetData":
            new_data = ET.SubElement(new_root, child.tag)
            for row in list(child):
                child.remove(row)
                if _local(row.tag) != "row":
                    row.clear()
                    continue
                new_row = ET.SubElement(new_data, row.tag)
                if row.get("r"):
                    new_row.set("r", row.get("r") or "")
                for cell in list(row):
                    row.remove(cell)
                    if _local(cell.tag) != "c":
                        cell.clear()
                        continue
                    new_cell = ET.SubElement(new_row, cell.tag)
                    ref = cell.get("r")
                    if ref:
                        new_cell.set("r", ref)
                    style = cell.get("s")
                    if style is not None:
                        new_cell.set("s", style)
                    ctype = cell.get("t") or ""
                    v_elem = next((ch for ch in cell if _local(ch.tag) == "v"), None)
                    v_text = (v_elem.text or "") if v_elem is not None else ""
                    if ctype == "s":
                        try:
                            idx = int(v_text.strip())
                        except ValueError as exc:
                            raise TableError(
                                "XLSX 无法打开：共享字符串引用无效，文件可能已损坏。",
                                code="xlsx_corrupt",
                            ) from exc
                        text = provider.lookup(idx)[0]
                        new_cell.set("t", "inlineStr")
                        is_el = ET.SubElement(new_cell, _qname(cell.tag, "is"))
                        t_el = ET.SubElement(is_el, _qname(cell.tag, "t"))
                        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                        t_el.text = text
                    elif ctype == "inlineStr":
                        is_elem = next((ch for ch in cell if _local(ch.tag) == "is"), None)
                        text = "".join(
                            (t.text or "")
                            for t in (is_elem.iter() if is_elem is not None else [])
                            if _local(t.tag) == "t"
                        )
                        new_cell.set("t", "inlineStr")
                        is_el = ET.SubElement(new_cell, _qname(cell.tag, "is"))
                        t_el = ET.SubElement(is_el, _qname(cell.tag, "t"))
                        t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                        t_el.text = text
                    else:
                        if ctype:
                            new_cell.set("t", ctype)
                        if v_elem is not None:
                            new_v = ET.SubElement(new_cell, _qname(cell.tag, "v"))
                            new_v.text = v_text
                    cell.clear()
                row.clear()
            child.clear()
        elif lname == "mergeCells":
            new_merges = ET.SubElement(new_root, child.tag)
            count = 0
            for merge in list(child):
                child.remove(merge)
                if _local(merge.tag) == "mergeCell":
                    ref = merge.get("ref")
                    if ref:
                        item = ET.SubElement(new_merges, merge.tag)
                        item.set("ref", ref)
                        count += 1
                merge.clear()
            new_merges.set("count", str(count))
            child.clear()
        child.clear()
    del name
    if new_root.tag.startswith("{") and "}" in new_root.tag:
        ET.register_namespace("", new_root.tag[1 : new_root.tag.index("}")])
    return new_root


def _sanitize_sheet_xml(raw: bytes, provider: _SharedStringsProvider, name: str) -> bytes:
    return ET.tostring(_sanitize_sheet_element(raw, provider, name), encoding="utf-8", xml_declaration=True)


def _build_sanitized_zip(
    sheet: bytes | ET.Element,
    sheet_name: str,
    date_1904: bool,
    styles_bytes: bytes | None,
) -> bytes:
    ct = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        + (
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            if styles_bytes is not None
            else ""
        )
        + "</Types>"
    ).encode("utf-8")
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    ).encode("utf-8")
    wb_props = '<workbookPr date1904="1"/>' if date_1904 else ""
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        + wb_props
        + f'<sheets><sheet name="{_xml_attr(sheet_name)}" sheetId="1" r:id="rId1"/></sheets></workbook>'
    ).encode("utf-8")
    rel_items = [
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
    ]
    if styles_bytes is not None:
        rel_items.append(
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(rel_items)
        + "</Relationships>"
    ).encode("utf-8")
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", ct)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        if isinstance(sheet, ET.Element):
            with archive.open("xl/worksheets/sheet1.xml", "w") as entry:
                ET.ElementTree(sheet).write(entry, encoding="utf-8", xml_declaration=True)
        else:
            archive.writestr("xl/worksheets/sheet1.xml", sheet)
        if styles_bytes is not None:
            archive.writestr("xl/styles.xml", styles_bytes)
    return out.getvalue()


def _read_bounded(archive: zipfile.ZipFile, part: str, lim: Limits, max_quote: int) -> bytes:
    chunks: list[bytes] = []
    with _SafeStream(archive.open(part), part, lim.max_xlsx_uncompressed_bytes, max_quote_bytes=max_quote) as stream:
        while True:
            piece = stream.read(65536)
            if not piece:
                break
            chunks.append(piece)
    return b"".join(chunks)


def prepare_xlsx_read(
    data: bytes,
    sheet: str | None = None,
    limits: Limits | None = None,
    header_rows: int = 1,
    allow_empty: bool = False,
    deadline: Deadline | None = None,
) -> SanitizedWorkbook:
    """预检并生成只含白名单部件的净化 zip（仅 workbook/选中表/styles 等读取集）。"""
    lim = limits or current_limits()
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            infos = archive.infolist()
            limit_zip = current_max_zip_entries()
            if len(infos) > limit_zip:
                raise _aux_too_large("zip", "entries", len(infos), limit_zip)
            names: list[str] = []
            seen_names: set[str] = set()
            stripped: list[str] = []
            for info in infos:
                name = info.filename
                if name in seen_names:
                    raise _unsupported_part(name, "duplicate zip entry")
                if name.startswith("/") or "\\" in name or ".." in name.split("/"):
                    raise _unsupported_part(name, "unsafe path")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise _unsupported_part(name, "compression must be STORED or DEFLATE")
                if info.flag_bits & 0x1:
                    raise _unsupported_part(name, "encrypted zip entry")
                low_name = name.casefold()
                if (
                    "vbaproject" in low_name
                    or low_name.startswith("xl/activex/")
                    or low_name.startswith("xl/embeddings/")
                    or low_name.startswith("xl/ctrlprops/")
                    or low_name.startswith("xl/macrosheets/")
                    or low_name.startswith("xl/dialogsheets/")
                ):
                    stripped.append(name)
                seen_names.add(name)
                names.append(name)
            if "xl/workbook.xml" not in seen_names:
                raise TableError("XLSX 无法打开：找不到工作簿部件 xl/workbook.xml。", code="xlsx_corrupt")
            manifest_cap = min(current_max_manifest_bytes(), lim.max_xlsx_uncompressed_bytes)
            manifest_elements = current_max_manifest_elements()
            manifest_budget = _XmlBudget(manifest_elements, manifest_elements * 4, current_max_manifest_bytes() * 4)
            root_rels_name = "_rels/.rels"
            wb_rels_name = "xl/_rels/workbook.xml.rels"
            root_rels: list[tuple[str, str, str, str]] = []
            workbook_rels: dict[str, tuple[str, str, str]] = {}
            for rels_name in [n for n in names if n in (root_rels_name, wb_rels_name)]:
                if rels_name == root_rels_name:
                    base = ""
                elif rels_name == wb_rels_name:
                    base = "xl"
                else:
                    folder, _ = posixpath.split(rels_name)
                    base = posixpath.dirname(folder) if posixpath.basename(folder) == "_rels" else ""
                seen_ids: set[str] = set()

                def collect_rel(elem, rels_name=rels_name, base=base, seen_ids=seen_ids) -> None:
                    if _local(elem.tag) != "Relationship":
                        return
                    rid = elem.get("Id") or ""
                    if not rid or rid in seen_ids:
                        raise _unsupported_part(rels_name, "duplicate or empty relationship Id")
                    seen_ids.add(rid)
                    if rels_name not in (root_rels_name, wb_rels_name):
                        return
                    suffix = (elem.get("Type") or "").rsplit("/", 1)[-1]
                    target = elem.get("Target") or ""
                    mode = elem.get("TargetMode") or ""
                    resolved = _resolve_rel(base, target)
                    if rels_name == root_rels_name:
                        root_rels.append((rid, suffix, resolved, mode))
                    else:
                        workbook_rels[rid] = (suffix, resolved, mode)

                _iter_xml(archive, rels_name, manifest_cap, deadline, collect_rel, budget=manifest_budget)

            for _, suffix, resolved, mode in root_rels:
                if suffix == "officeDocument" and (mode == "External" or resolved != "xl/workbook.xml"):
                    raise _unsupported_part(resolved, "workbook relationship must target xl/workbook.xml")
            styles_part = None
            for rid, (suffix, resolved, mode) in workbook_rels.items():
                if suffix in ("worksheet", "chartsheet"):
                    pattern = r"xl/worksheets/[^/]+\.xml" if suffix == "worksheet" else r"xl/chartsheets/[^/]+\.xml"
                    if mode == "External" or not re.fullmatch(pattern, resolved) or resolved not in seen_names:
                        raise _unsupported_part(resolved, f"{suffix} target must be canonical")
                elif suffix in ("macrosheet", "dialogsheet"):
                    folder_name = "macrosheets" if suffix == "macrosheet" else "dialogsheets"
                    if (
                        mode == "External"
                        or not re.fullmatch(rf"xl/{folder_name}/[^/]+\.xml", resolved)
                        or resolved not in seen_names
                    ):
                        raise _unsupported_part(resolved, f"{suffix} target must be canonical")
                    if resolved not in stripped:
                        stripped.append(resolved)
                elif suffix in ("styles", "sharedStrings", "theme"):
                    pattern = {
                        "styles": r"xl/styles\.xml",
                        "sharedStrings": r"xl/sharedStrings\.xml",
                        "theme": r"xl/theme/theme\d+\.xml",
                    }[suffix]
                    if mode == "External" or not re.fullmatch(pattern, resolved) or resolved not in seen_names:
                        raise _unsupported_part(resolved, f"{suffix} target must be canonical")
                    if suffix == "styles":
                        styles_part = resolved

            sheets: list[tuple[str, str]] = []
            date_1904 = False

            def collect_workbook(elem) -> None:
                nonlocal date_1904
                tag = _local(elem.tag)
                if tag == "workbookPr" and str(elem.get("date1904") or "").lower() in ("1", "true"):
                    date_1904 = True
                if tag == "sheet":
                    sname = elem.get("name")
                    rid = ""
                    for key, value in elem.attrib.items():
                        if key.endswith("}id") or key == "r:id":
                            rid = value
                            break
                    if not sname or not rid or rid not in workbook_rels:
                        raise _unsupported_part("xl/workbook.xml", "sheet r:id missing from workbook relationships")
                    suffix, target, mode = workbook_rels[rid]
                    if suffix in ("macrosheet", "dialogsheet"):
                        return
                    if suffix not in ("worksheet", "chartsheet"):
                        raise _unsupported_part("xl/workbook.xml", f"sheet r:id points to {suffix} relationship")
                    if suffix == "worksheet" and mode != "External":
                        sheets.append((sname, target))

            _iter_xml(archive, "xl/workbook.xml", manifest_cap, deadline, collect_workbook, budget=manifest_budget)
            if not sheets:
                return SanitizedWorkbook((), (), 0, (), b"", tuple(stripped))
            parts = [target for _, target in sheets]
            labels = tuple(name for name, _ in sheets)
            if len(parts) > current_max_sheets():
                raise TableError(
                    f"工作簿里有 {len(parts)} 个工作表，超过上限 {current_max_sheets()} 个；请拆分或用 Excel 删掉用不到的表格。",
                    code="limit_sheets",
                    params={"sheets": len(parts), "limit": current_max_sheets()},
                )
            folded: dict[str, list[str]] = {}
            for name in labels:
                folded.setdefault(name.casefold(), []).append(name)
            duplicate_names = sorted(name for names in folded.values() if len(names) > 1 for name in names)
            if duplicate_names:
                raise TableError(
                    f"工作簿里有重复的工作表名：{'、'.join(duplicate_names[:5])}；请改成唯一名称后重试。",
                    code="duplicate_sheet_names",
                    params={"sheets": duplicate_names[:5]},
                )
            if styles_part is not None:
                max_elements, max_attrs, max_text, aux_elements = _scaled_xml_budgets(lim)
                style_budget = _XmlBudget(max_elements, max_attrs, max_text, aux_elements=aux_elements)
                _iter_xml(
                    archive,
                    styles_part,
                    lim.max_xlsx_uncompressed_bytes,
                    deadline,
                    budget=style_budget,
                    max_quote_bytes=max_text,
                )
            provider = _SharedStringsProvider(archive, lim, deadline)
            try:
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
                selected_index: int | None = None
                max_rows_seen = 0
                for index in targets:
                    try:
                        rows, _, content_rows = _scan_part_stats(
                            archive, parts[index], labels[index], total, lim, header_rows, deadline, provider
                        )
                        max_rows_seen = max(max_rows_seen, rows)
                    except TableError as exc:
                        if sheet is not None:
                            raise
                        skipped.append(SkippedSheet(labels[index], limit_reason(exc), exc.code, dict(exc.params)))
                        continue
                    if sheet is not None or content_rows > 0:
                        selected_index = index
                        break
                    if allow_empty and rows >= header_rows and fallback_index is None:
                        fallback_index = index
                if selected_index is None:
                    selected_index = fallback_index
                if selected_index is None:
                    if skipped:
                        detail = "；".join(f"「{item.name}」{item.reason}" for item in skipped)
                        if len(skipped) == total:
                            message = (
                                f"这个文件的每张工作表都超过了单表上限：{detail}。"
                                "请拆分文件，或先用 Excel 删掉用不到的表再上传。"
                            )
                        else:
                            message = (
                                f"自动选表没有找到有数据行的工作表：{detail}；"
                                "其余工作表只有表头或为空。请调整「表头在第几行」、拆分文件或删掉用不到的表。"
                            )
                        raise TableError(
                            message,
                            code="all_sheets_over_limit",
                            params={
                                "sheets": [
                                    {"name": item.name, "reason_code": item.code, "reason_params": item.params}
                                    for item in skipped
                                ]
                            },
                        )
                    if max_rows_seen > 0 and max_rows_seen < header_rows and sheet is None:
                        first = labels[0]
                        raise TableError(
                            f"工作表「{first}」里找不到第 {header_rows} 行可作表头（这张表可能比这更短）；"
                            "请把「表头在第几行」改小，或换一张有数据的表。",
                            code="xlsx_header_too_large",
                            params={"sheet": first, "header_row": header_rows},
                        )
                    raise TableError(
                        "工作簿里没有数据行（所有工作表都为空，或只有表头）。",
                        code="xlsx_all_sheets_empty",
                        params={"header_row": header_rows},
                    )
                _, _, max_text, _ = _scaled_xml_budgets(lim)
                raw_sheet = _read_bounded(archive, parts[selected_index], lim, max_text)
                sheet_element = _sanitize_sheet_element(raw_sheet, provider, parts[selected_index])
                raw_sheet = b""
                provider.close()
                provider.entries.clear()  # 新树已持有字符串引用，释放缓存里的 tuple/列表开销
                styles_bytes = None
                if styles_part is not None:
                    styles_bytes = _read_bounded(archive, styles_part, lim, max_text)
                sanitized = _build_sanitized_zip(sheet_element, labels[selected_index], date_1904, styles_bytes)
                return SanitizedWorkbook(
                    labels,
                    tuple(parts),
                    selected_index,
                    tuple(skipped),
                    sanitized,
                    tuple(stripped),
                )
            finally:
                provider.close()
    except TableError:
        raise
    except Exception as exc:
        raise TableError(
            "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
            code="xlsx_corrupt",
        ) from exc


def sanitize_xlsx_part(
    data: bytes,
    part: str,
    label: str,
    limits: Limits | None = None,
    deadline: Deadline | None = None,
) -> bytes:
    """按需为另一张表重建净化 zip（空表回退循环使用）。"""
    lim = limits or current_limits()
    with zipfile.ZipFile(BytesIO(data)) as archive:
        provider = _SharedStringsProvider(archive, lim, deadline)
        try:
            _scan_part_stats(archive, part, label, 1, lim, 1, deadline, provider)
            _, _, max_text, _ = _scaled_xml_budgets(lim)
            raw_sheet = _read_bounded(archive, part, lim, max_text)
            sheet_element = _sanitize_sheet_element(raw_sheet, provider, part)
            raw_sheet = b""
            provider.close()
            provider.entries.clear()
            styles_bytes = (
                _read_bounded(archive, "xl/styles.xml", lim, max_text)
                if "xl/styles.xml" in archive.namelist()
                else None
            )
            return _build_sanitized_zip(sheet_element, label, False, styles_bytes)
        finally:
            provider.close()
