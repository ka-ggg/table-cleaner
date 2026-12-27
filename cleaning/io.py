"""读取 CSV / XLSX：格式与大小校验、编码与分隔符识别、表头行、预检、表头规范化。"""

from __future__ import annotations

import csv
import math
import re
import zipfile
from collections.abc import Sequence
from datetime import date, datetime
from io import BytesIO, StringIO
from typing import Any

import pandas as pd

from .errors import Deadline, TableError
from .limits import Limits, check_shape_limits, current_limits, current_max_cell_chars, header_too_large
from .notices import Notice
from .texttable import normalize_text_table, prepare_pasted_table, resolve_delimiter
from .xlsx_scan import (
    _cell_too_large,
    check_xlsx_uncompressed_size,
    count_data_merges,
    prepare_xlsx_read,
    sanitize_xlsx_part,
)

ALLOWED_EXTS = (".csv", ".tsv", ".txt", ".xlsx")
# 支持的 CSV 分隔符（Excel 另存为「CSV UTF-8」永远是逗号，其他软件/导出工具常用另外三种）
CSV_DELIMITERS = {",": "逗号", ";": "分号", "\t": "制表符", "|": "竖线"}
# 合并单元格/空表头：pandas 会给缺失表头起 "Unnamed: 3" 这类名字，两种都当空表头处理
_UNNAMED_RE = re.compile(r"Unnamed: \d+")


class LoadedTable(tuple):
    """读取结果：保持旧 4 元组解包兼容，``notice_items`` 作为附加属性。"""

    _fields = ("df", "notes", "sheet_name", "sheet_names")
    __match_args__ = ("df", "notes", "sheet_name", "sheet_names")
    notice_items: tuple[Notice, ...]

    def __new__(
        cls,
        df: pd.DataFrame,
        notes: list[str],
        sheet_name: str | None = None,
        sheet_names: tuple[str, ...] = (),
        notice_items: tuple[Notice, ...] = (),
    ) -> "LoadedTable":
        self = super().__new__(cls, (df, notes, sheet_name, sheet_names))
        self.notice_items = tuple(notice_items)  # 与 notes 顺序对应的结构化说明
        return self

    def __getnewargs__(self) -> tuple[object, ...]:
        return (self[0], self[1], self[2], self[3])

    def _asdict(self) -> dict[str, object]:
        return {"df": self[0], "notes": self[1], "sheet_name": self[2], "sheet_names": self[3]}

    def _replace(self, **kwargs: object) -> "LoadedTable":
        values: dict[str, object] = {
            "df": self[0],
            "notes": self[1],
            "sheet_name": self[2],
            "sheet_names": self[3],
        }
        for key in kwargs:
            if key not in values:
                raise ValueError(f"Got unexpected field names: {key!r}")
        values.update(kwargs)
        return LoadedTable(
            values["df"],
            values["notes"],  # type: ignore[arg-type]
            values["sheet_name"],  # type: ignore[arg-type]
            values["sheet_names"],  # type: ignore[arg-type]
            notice_items=getattr(self, "notice_items", ()),
        )

    @classmethod
    def _make(cls, iterable: Any) -> "LoadedTable":
        return cls(*iterable)

    @property
    def df(self) -> pd.DataFrame:
        return self[0]

    @property
    def notes(self) -> list[str]:
        return self[1]

    @property
    def sheet_name(self) -> str | None:
        return self[2]

    @property
    def sheet_names(self) -> tuple[str, ...]:
        return self[3]


# ---------------------------------------------------------------- 入口


def load_table(
    filename: str,
    data: bytes,
    sheet: str | None = None,
    header_row: int = 1,
    timeout: float | None = None,
    limits: Limits | None = None,
    allow_empty: bool = False,
    deadline: Deadline | None = None,
    delimiter: str | None = None,
) -> LoadedTable:
    """按扩展名读取 CSV / TSV / TXT / XLSX。

    sheet 只在 XLSX 里有用：给表名就读这张，不给就自动取第一张有数据的表。
    header_row 是「表头在第几行」（从 1 开始），默认第 1 行。
    timeout 是协作式硬超时秒数（None = 不限），超时抛中文 TableError。
    delimiter 是文本表格的分隔符（auto/tab/pipe/spaces/comma/semicolon）；
    自动识别不对时可以手动指定；XLSX 不接受分隔符。
    """
    lim = limits or current_limits()
    name = (filename or "").lower()
    if not name.endswith(ALLOWED_EXTS):
        raise TableError(
            "只支持 .csv、.tsv、.txt 和 .xlsx 文件，请先用 Excel 另存为这些格式。",
            code="unsupported_file_type",
        )
    if not data:
        raise TableError("文件是空的（0 字节），请确认有没有选错文件。", code="empty_file")
    if len(data) > lim.max_upload_bytes:
        size_mb = len(data) / 1024 / 1024
        raise TableError(
            f"文件太大（{size_mb:.1f} MB），当前上限是 {lim.max_upload_mb} MB。"
            "请拆分成多个小文件再上传，也可以在左侧「高级设置」里临时调大上传上限。",
            code="file_too_large",
            params={"size_mb": size_mb, "limit_mb": lim.max_upload_mb},
        )
    if header_row < 1:
        raise TableError(
            "「表头在第几行」必须从第 1 行起算，请填 1 或更大的数字。",
            code="invalid_header_row",
            params={"header_row": header_row},
        )

    deadline = deadline if deadline is not None else Deadline(timeout)
    resolved_delimiter = resolve_delimiter(delimiter)
    if name.endswith(".csv"):
        loaded = _read_csv(data, header_row, deadline, lim, allow_empty=allow_empty, delimiter=resolved_delimiter)
    elif name.endswith((".txt", ".tsv")):
        loaded = _read_csv(
            data,
            header_row,
            deadline,
            lim,
            allow_empty=allow_empty,
            delimiter=resolved_delimiter,
            text_mode=True,
            default_delimiter="tab" if name.endswith(".tsv") else "comma",
        )
    else:
        if resolved_delimiter != "auto":
            raise TableError(
                "分隔符选择只适用于 CSV/TXT/TSV 文本文件；XLSX 请用「选择工作表」切换工作表。",
                code="invalid_delimiter",
                params={"delimiter": resolved_delimiter},
            )
        loaded = _read_xlsx(data, sheet, header_row, deadline, lim, allow_empty=allow_empty)
    deadline.check("读取")
    return loaded


def load_pasted_table(
    text: str,
    *,
    has_header: bool = True,
    delimiter: str | None = None,
    timeout: float | None = None,
    limits: Limits | None = None,
    allow_empty: bool = False,
    deadline: Deadline | None = None,
) -> LoadedTable:
    """读取剪贴板/粘贴文本；``has_header=False`` 时自动用 列1…列N 作表头。"""
    lim = limits or current_limits()
    data, prep_notices = prepare_pasted_table(text, has_header=has_header, delimiter=delimiter, limits=lim)
    if len(data) > lim.max_upload_bytes:
        size_mb = len(data) / 1024 / 1024
        raise TableError(
            f"粘贴内容太大（{size_mb:.1f} MB），当前上限是 {lim.max_upload_mb} MB；请分几次粘贴或上传文件。",
            code="file_too_large",
            params={"size_mb": size_mb, "limit_mb": lim.max_upload_mb},
        )
    dl = deadline if deadline is not None else Deadline(timeout)
    return _read_csv(
        data,
        1,
        dl,
        lim,
        allow_empty=allow_empty,
        extra_notices=prep_notices,
        canonical_delimiter=True,
    )


# ---------------------------------------------------------------- CSV


def _detect_delimiter(text: str) -> str:
    """猜 CSV 分隔符：交给 stdlib 的 csv.Sniffer，认不出或表头切不开就按逗号。

    只在「表头真能被这个分隔符切成多列」时才采用：单列文件的值里偶尔带分号，
    Sniffer 会误判成多列，这个检查能挡住（否则会把一列数据硬拆成两列）。
    """
    sample = text[:8192]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters="".join(CSV_DELIMITERS)).delimiter
        header = next(csv.reader(StringIO(sample), delimiter=delimiter))
    except (csv.Error, StopIteration):
        return ","
    return delimiter if len(header) > 1 else ","


def _csv_fields_exceed(text: str, delimiter: str, max_cols: int, deadline: Deadline | None = None) -> bool:
    """流式数字段，语义对齐 stdlib csv.reader（doublequote、引号只在字段起始生效）。

    - 引号仅在字段起始位置开启 quoted 字段；字段中间的杂散引号按字面字符处理；
    - quoted 字段里的 `""` 是转义引号，分隔符/换行不切字段；
    - 引号闭合后到分隔符前的字符属于同一字段；
    - 任意记录字段数超过 max_cols 立即返回 True（不物化整行、不进入 pandas）。
    """
    fields = 1
    quoted = False
    field_start = True
    index = 0
    length = len(text)
    next_deadline_check = _CSV_DEADLINE_CHARS
    while index < length:
        if deadline is not None and index >= next_deadline_check:
            deadline.check("预检 CSV 行列数")
            next_deadline_check = index + _CSV_DEADLINE_CHARS
        char = text[index]
        if quoted:
            if char == '"':
                if index + 1 < length and text[index + 1] == '"':
                    index += 2
                    continue
                quoted = False
            index += 1
            continue
        if char == '"' and field_start:
            quoted = True
            field_start = False
        elif char == delimiter:
            fields += 1
            if fields > max_cols:
                return True
            field_start = True
        elif char == "\n" or char == "\r":
            if char == "\r" and index + 1 < length and text[index + 1] == "\n":
                index += 1
            fields = 1
            field_start = True
        else:
            field_start = False
        index += 1
    return False


# CSV 流式扫描按字符数检查超时的间隔（单条超长记录也不会让 deadline 失效）
_CSV_DEADLINE_CHARS = 1 << 20


def _iter_csv_record_field_counts(text: str, delimiter: str, deadline: Deadline | None = None):
    """逐条产出 CSV 记录的字段数：不物化字段，不受 ``csv.field_size_limit`` 限制。

    每扫描 ``_CSV_DEADLINE_CHARS`` 个字符调用一次 ``deadline.check``，所以即使文件
    只有一条超长记录（没有换行）也能在侧栏设定超时后中断，而不是整条记录扫完才查。

    语义对齐 stdlib ``csv.reader`` 的默认方言（doublequote、引号只在字段起始生效），
    并像 pandas ``skip_blank_lines=True`` 一样**只把空格/Tab 行当作空白行**跳过
    （全角空格 ``\\u3000``、``\\xa0``、``\\x0b``、``\\x0c``、``\\u2028`` 等不算空白，
    否则扫描器跳过它们、pandas 却当表头，数据行多出的字段会被静默截断）；引号内的
    换行不结束记录。只产出字段数，所以单个字段超长（>131072 字符，csv 模块会直接
    raise csv.Error）不会让参差预检被跳过，也不会占一份字段列表内存。
    """
    fields = 1
    quoted = False
    field_start = True
    record_has_content = False
    index = 0
    length = len(text)
    next_deadline_check = _CSV_DEADLINE_CHARS
    while index < length:
        if deadline is not None and index >= next_deadline_check:
            deadline.check("预检 CSV 行列数")
            next_deadline_check = index + _CSV_DEADLINE_CHARS
        char = text[index]
        if quoted:
            if char == '"':
                if index + 1 < length and text[index + 1] == '"':
                    index += 2
                    continue
                quoted = False
            index += 1
            continue
        if char == '"' and field_start:
            quoted = True
            field_start = False
            record_has_content = True
        elif char == delimiter:
            fields += 1
            field_start = True
            record_has_content = True
        elif char == "\n" or char == "\r":
            if char == "\r" and index + 1 < length and text[index + 1] == "\n":
                index += 1
            if record_has_content:
                yield fields
            fields = 1
            field_start = True
            record_has_content = False
        else:
            # 必须与 pandas skip_blank_lines 的空白判定一致：只把 ' ' 与 '\t' 行当空白；
            # 用 str.isspace() 会把全角空格/不换行空格/垂直制表等也跳过，pandas 却把这些
            # 行当表头，后续宽行被静默截断丢列（Muse 复审 P1，2026-12-26）。
            if char not in (" ", "\t"):
                record_has_content = True
            field_start = False
        index += 1
    if record_has_content:
        yield fields


def _scan_csv_shape(
    data: bytes,
    encoding: str,
    delimiter: str,
    header_row: int,
    limits: Limits,
    deadline: Deadline | None = None,
    *,
    text: str | None = None,
    strict_width: bool = False,
) -> tuple[int, int, tuple[int, int, int] | None] | None:
    """一次流式扫描得到（数据行数, 最大列数, 参差信息或 None）；样本不足返回 None。

    与 pandas 一样跳过空行/纯空白行后再定位表头（第 header_row 个非空记录）；
    参差信息是第一条字段数 > 表头列数的数据行 ``(第几条数据, 字段数, 表头列数)``。
    超过行数上限就早停，不必读完整个文件；字段数超过 max_cols 由
    ``_csv_fields_exceed`` 早停并以 ``(0, max_cols+1)`` 返回，交给形状限额报错。
    """
    if text is None:
        text = data.decode(encoding, errors="ignore")
    if _csv_fields_exceed(text, delimiter, limits.max_cols, deadline):
        return 0, limits.max_cols + 1, None  # 宽行早停：不创建字段列表，也不进入 pandas
    total = 0
    max_cols = 1
    header_cols: int | None = None
    data_row = 0
    ragged: tuple[int, int, int] | None = None
    stop_after = limits.max_rows + header_row
    for index, fields in enumerate(_iter_csv_record_field_counts(text, delimiter, deadline), 1):
        if deadline is not None and index % 20000 == 0:
            deadline.check("预检 CSV 行列数")
        total += 1
        if fields > max_cols:
            max_cols = fields
        if header_cols is None:
            if total == header_row:
                header_cols = max(fields, 1)
            continue
        data_row += 1
        if ragged is None and (fields > header_cols or (strict_width and fields != header_cols)):
            ragged = (data_row, fields, header_cols)
        if total > stop_after:
            break  # 早停：已足够判定行数超限
    if header_cols is None:
        return None  # 文件比 header_row 还短：交给 pandas 报表头行过大/空文件
    return max(total - header_row, 0), max_cols, ragged


def _estimate_csv_shape(
    data: bytes,
    encoding: str,
    delimiter: str = ",",
    header_row: int = 1,
    limits: Limits | None = None,
    deadline: Deadline | None = None,
    *,
    text: str | None = None,
) -> tuple[int, int] | None:
    """解析前估算 CSV 的行列数（行数已扣掉表头上面的空行与标题行）。

    用不物化字段的流式计数器（``_iter_csv_record_field_counts``），所以引号内的
    换行算同一个单元格，也不是 csv 模块字段长度上限的牺牲品。
    """
    lim = limits or current_limits()
    scan = _scan_csv_shape(data, encoding, delimiter, header_row, lim, deadline, text=text)
    if scan is None:
        return None
    return scan[0], scan[1]


def _utf8_size(text: str, chunk: int = 1 << 20) -> int:
    """分段统计 UTF-8 字节数：避免为 10MB 级 GBK 放大文本再生成一份完整 UTF-8 bytes 峰值。"""
    if len(text) <= chunk:
        return len(text.encode("utf-8"))
    total = 0
    for start in range(0, len(text), chunk):
        total += len(text[start : start + chunk].encode("utf-8"))
    return total


def _csv_header_too_large(header_row: int) -> TableError:
    return TableError(
        f"CSV 里找不到第 {header_row} 行可作表头（文件可能比这更短）；请把「表头在第几行」改小，或确认选对了文件。",
        code="csv_header_too_large",
        params={"header_row": header_row},
    )


def _read_csv(
    data: bytes,
    header_row: int,
    deadline: Deadline,
    limits: Limits,
    allow_empty: bool = False,
    *,
    delimiter: str | None = None,
    text_mode: bool = False,
    default_delimiter: str = "comma",
    extra_notices: Sequence[Notice] = (),
    canonical_delimiter: bool = False,
) -> LoadedTable:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise TableError(
            "文件是 UTF-16 编码，当前不支持；请用记事本/Excel 另存为 UTF-8 或「CSV UTF-8」后再上传。",
            code="csv_binary",
        )
    if b"\x00" in data:
        raise TableError(
            "文件里有二进制内容或使用了不支持的编码（如 UTF-16），无法按文本读取；"
            "请用 Excel/记事本另存为「CSV UTF-8」后重试。",
            code="csv_binary",
        )
    notices: list[Notice] = list(extra_notices)
    original_encoding = "utf-8-sig"
    try:
        text = data.decode("utf-8-sig")
        encoding = "utf-8-sig"
    except UnicodeDecodeError:
        try:
            text = data.decode("gb18030")
        except UnicodeDecodeError:
            raise TableError(
                "CSV 编码无法识别，请用 Excel 另存为「CSV UTF-8」后重试。",
                code="csv_encoding_unrecognized",
            ) from None
        encoding = "gb18030"
        original_encoding = "gb18030"
    # GBK/GB18030 解码成 UTF-8 会放大（最多约 1.5 倍）；解码文本与副本链统一按上传上限计预算。
    decoded_bytes = _utf8_size(text)
    if decoded_bytes > limits.max_upload_bytes:
        raise TableError(
            f"CSV 解码后的文本有 {decoded_bytes:,} 字节（UTF-8），超过预算上限 {limits.max_upload_bytes:,} 字节"
            "（GBK/GB18030 编码放大计入预算）；请拆分文件后再上传。",
            code="limit_decoded_bytes",
            params={"bytes": decoded_bytes, "limit": limits.max_upload_bytes},
        )
    resolved_delimiter = resolve_delimiter(delimiter)
    delimiter_label: str | None = None
    explicit_delimiter = False
    if canonical_delimiter:
        explicit_delimiter = True
        delimiter = ","
        delimiter_label = "逗号"
    elif text_mode or resolved_delimiter != "auto":
        explicit_delimiter = True
        normalized, char, delimiter_label, norm_notices = normalize_text_table(
            text,
            resolved_delimiter if resolved_delimiter != "auto" else "auto",
            default=default_delimiter,
            limits=limits,
            max_lines=limits.max_rows + header_row + 2,
        )
        notices.extend(norm_notices)
        delimiter = char
        if normalized != text:
            text = normalized
            data = text.encode("utf-8")
            encoding = "utf-8"
            decoded_bytes = _utf8_size(text)
            if decoded_bytes > limits.max_upload_bytes:
                raise TableError(
                    f"文本规整后有 {decoded_bytes:,} 字节（UTF-8），超过预算上限 {limits.max_upload_bytes:,} 字节；"
                    "请拆分文件后再上传。",
                    code="limit_decoded_bytes",
                    params={"bytes": decoded_bytes, "limit": limits.max_upload_bytes},
                )
    else:
        delimiter = _detect_delimiter(text)
    # 一次流式扫描同时做形状预检与参差检查；超限/参差都不进入 pandas
    scan = _scan_csv_shape(
        data,
        encoding,
        delimiter,
        header_row,
        limits,
        deadline,
        text=text,
        strict_width=text_mode,
    )
    if scan is not None:
        rows, cols, ragged = scan
        check_shape_limits(rows, cols, "文件", limits=limits)
        if ragged is not None:
            data_row, field_count, header_cols = ragged
            if field_count > header_cols:
                tail = (
                    "继续读取会把数据错位或丢掉多出的列，已停止。请检查该行是否有漏写的引号或多余的分隔符；"
                    "如果本来就该多一列，请先补上表头再上传；如果文件开头有标题行，请把表头行改成真正的表头所在行。"
                )
            else:
                tail = (
                    "继续读取会把列错位或按空值补齐，已停止。请检查该行是否有漏写的分隔符/引号；"
                    "如果文件开头有标题行，请把表头行改成真正的表头所在行。"
                )
            raise TableError(
                f"CSV 的行列数不一致：表头有 {header_cols} 列，但第 {data_row} 条数据有 {field_count} 个字段。{tail}",
                code="csv_ragged_rows",
                params={"row": data_row, "cols": field_count, "header_cols": header_cols},
            )
    deadline.check("读取 CSV")
    if original_encoding == "gb18030":
        notices.append(
            Notice(
                "csv_encoding_fallback",
                "文件不是 UTF-8 编码，已按 GB18030（兼容 GBK）读取；"
                "如果看到乱码，请用 Excel 另存为「CSV UTF-8」再上传。",
            )
        )
    # 预检完成后释放解码文本：交给 pandas 直接从原始字节按同一编码解码，
    # 不再同时保留 text + StringIO 副本 + 解析中间结果，也避免 pandas 3 字符串 dtype 的额外副本。
    text = ""
    scan = None
    try:
        df = pd.read_csv(
            BytesIO(data),
            sep=delimiter,
            dtype=object,  # 按原文读取：保留 00123 这类编号，0 不会被当成空
            keep_default_na=False,  # "NA"、"null" 这类文字不当缺失值
            header=header_row - 1,
            encoding=encoding,
            # 首列永远是数据列；配合上面的参差预检，绝不让 pandas 把首列偷当成索引。
            index_col=False,
        )
    except pd.errors.EmptyDataError:
        if header_row > 1:
            raise _csv_header_too_large(header_row) from None
        raise TableError("CSV 里没有任何数据（文件为空，或只有空白字符）。", code="csv_empty") from None
    except pd.errors.ParserError as exc:
        if "Passed header=" in str(exc):  # 表头行比文件还靠下
            raise _csv_header_too_large(header_row) from None
        raise TableError(
            f"CSV 格式无法解析，请检查是否用{CSV_DELIMITERS[delimiter]}分隔、引号是否成对。",
            code="csv_parse_error",
            params={"delimiter": delimiter},
        ) from exc
    if header_row > 1:
        notices.append(
            Notice(
                "header_row_ignored",
                f"已把第 {header_row} 行作为表头，上面 {header_row - 1} 行已忽略；"
                "如果数据行被少吃掉了，请把「表头在第几行」调小。",
                {"header_row": header_row, "ignored_rows": header_row - 1},
            )
        )
    if not explicit_delimiter and delimiter != ",":
        name = CSV_DELIMITERS[delimiter]
        notices.append(
            Notice(
                "csv_delimiter",
                f"文件是{name}分隔的（不是逗号），已自动按{name}解析；"
                "如果分列不对，请用 Excel 另存为「CSV UTF-8（逗号分隔）」再上传，或手动选择分隔符。",
                {"delimiter": delimiter, "delimiter_name": name},
            )
        )
    df = _require_data(df, "文件", limits, allow_empty=allow_empty)  # 解析后再确认一次实际行列/单元格
    df = _blank_to_na(df)
    _check_cell_lengths(df)
    if df.shape[1] == 1:
        notices.append(
            Notice(
                "csv_single_column",
                "这个文本只解析出一列：没有识别到逗号、分号、制表符、竖线或多个空格分隔符。"
                "如果内容本来应该分列，请在上方手动选择分隔符，或确认原文件格式。",
            )
        )
    df, header_notices = _normalize_headers_detailed(df)
    notices.extend(header_notices)
    return LoadedTable(df=df, notes=[item.message for item in notices], notice_items=tuple(notices))


# ---------------------------------------------------------------- XLSX


def _read_xlsx(
    data: bytes,
    sheet: str | None,
    header_row: int,
    deadline: Deadline,
    limits: Limits,
    allow_empty: bool = False,
) -> LoadedTable:
    notices: list[Notice] = []
    try:
        check_xlsx_uncompressed_size(data, limits)
        deadline.check("预检 XLSX")
        prepared = prepare_xlsx_read(
            data, sheet, limits, header_rows=header_row, allow_empty=allow_empty, deadline=deadline
        )
        labels, parts, index, skipped = prepared.labels, prepared.parts, prepared.index, prepared.skipped
        if not labels:
            raise TableError(
                "XLSX 无法打开：文件里没有可读取的工作表，请用 Excel 另存为 .xlsx 后重试。",
                code="xlsx_no_sheets",
            )
        sanitized = prepared.data
        book = pd.ExcelFile(BytesIO(sanitized), engine="openpyxl")
        merged = 0
        while True:
            chosen = labels[index]  # 净化 zip 只含这一张工作表；名字按原工作簿表名
            if chosen not in book.sheet_names:  # 包结构异常时 pandas 看不到这张表
                raise TableError(
                    f"XLSX 无法打开：找不到要读取的工作表「{chosen}」，请用 Excel 另存后重试。",
                    code="xlsx_sheet_unavailable",
                    params={"sheet": chosen},
                )
            deadline.check(f"读取工作表「{chosen}」")
            # keep_default_na=False：单元格里写的 "NA" 是文字，不能当成空值；
            # dtype=object：先原样收下，否则像 "00123" 这种文本单元格会被推断成数字、前导零丢掉。
            try:
                df = book.parse(
                    chosen,
                    keep_default_na=False,
                    header=header_row - 1,
                    dtype=object,
                )
            except pd.errors.EmptyDataError:
                raise _xlsx_header_too_large(chosen, header_row) from None
            df = _restore_value_types(df)
            if sheet is not None or (df.shape[1] > 0 and (df.shape[0] > 0 or allow_empty)):
                break  # 显式指定的表就是它，空表也交给 _require_data 报错
            # 空表回退：为下一张表重新生成净化 zip（仍只读取白名单部件）
            index += 1
            if index >= len(labels):
                raise TableError(
                    "工作簿里没有数据行（所有工作表都为空，或只有表头）。",
                    code="xlsx_all_sheets_empty",
                    params={"header_row": header_row},
                )
            sanitized = sanitize_xlsx_part(data, parts[index], labels[index], limits, deadline)
            book = pd.ExcelFile(BytesIO(sanitized), engine="openpyxl")
        with zipfile.ZipFile(BytesIO(sanitized)) as sanitized_archive:
            merged = count_data_merges(sanitized_archive, "xl/worksheets/sheet1.xml", header_row)
        if prepared.stripped_active:
            notices.append(
                Notice(
                    "xlsx_active_content_stripped",
                    "文件里的 VBA 宏、ActiveX 或嵌入 OLE 部件已在读取前剥离，不会被执行。",
                    {"parts": list(prepared.stripped_active)},
                )
            )
        df = _require_data(df, f"工作表「{chosen}」", limits, allow_empty=allow_empty)  # 上限检查
        df = _blank_to_na(df)
        _check_cell_lengths(df)
        df, header_notes = _normalize_headers_detailed(df)
        if header_row > 1:
            header_notes.insert(
                0,
                Notice(
                    "header_row_ignored",
                    f"已把第 {header_row} 行作为表头，上面 {header_row - 1} 行已忽略；"
                    "如果数据行被少吃掉了，请把「表头在第几行」调小。",
                    {"header_row": header_row, "ignored_rows": header_row - 1},
                ),
            )
    except TableError:
        raise
    except Exception as exc:  # 损坏文件的异常类型很杂，统一转成用户能看懂的话
        raise TableError(
            "XLSX 无法打开：文件可能已损坏，或者其实是改了扩展名的其他文件。",
            code="xlsx_corrupt",
        ) from exc

    if merged:
        notices.append(
            Notice(
                "xlsx_merged_cells",
                f"这张工作表里有 {merged} 处合并单元格压在数据行上：合并区域只有左上角有值，"
                "其余格子读出来是空的。用第 3 步「删除指定列中有空值的行」时请留意，"
                "别把这类行当成空值行删掉。",
                {"count": merged},
            )
        )
    if skipped:
        detail = "；".join(f"「{item.name}」{item.reason}" for item in skipped)
        notices.append(
            Notice(
                "xlsx_sheets_skipped_limit",
                f"这些工作表超出单表上限，已跳过：{detail}。",
                {
                    "sheets": [
                        {"name": item.name, "reason_code": item.code, "reason_params": item.params} for item in skipped
                    ]
                },
            )
        )
    if len(labels) > 1:
        if sheet is None and index:
            skipped_names = "、".join(f"「{name}」" for name in labels[:index])
            notices.append(
                Notice(
                    "xlsx_empty_sheets_skipped",
                    f"前面的工作表{skipped_names}没有数据，已读取「{chosen}」。",
                    {"sheets": list(labels[:index]), "read": chosen},
                )
            )
        notices.append(
            Notice(
                "xlsx_single_sheet",
                f"该文件有 {len(labels)} 个工作表，本次只读取「{chosen}」；其他表不读取。",
                {"count": len(labels), "read": chosen},
            )
        )
    notices.extend(header_notes)
    return LoadedTable(
        df=df,
        notes=[item.message for item in notices],
        sheet_name=chosen,
        sheet_names=labels,
        notice_items=tuple(notices),
    )


def _xlsx_header_too_large(sheet: str, header_row: int) -> TableError:
    return TableError(
        f"工作表「{sheet}」里找不到第 {header_row} 行可作表头（这张表可能比这更短）；"
        "请把「表头在第几行」改小，或换一张有数据的表。",
        code="xlsx_header_too_large",
        params={"sheet": sheet, "header_row": header_row},
    )


def _restore_value_types(df: pd.DataFrame) -> pd.DataFrame:
    """把「本来就是数字/日期」的列还原成正常 dtype，文本单元格保持文本。

    XLSX 用 dtype=object 读，是为了不让 pandas 把文本形式的编号（"00123"）推断成数字、
    悄悄吃掉前导零；但数字/日期列如果一直是 object，计算列和导出的 dtype 判断会跟着变。
    这里只在「整列的值本来就是数字/日期对象（不是字符串）」时还原：
    文本列不动，所以 "00123" 仍是 "00123"。
    """
    out = None
    for column in df.columns:
        series = df[column]
        if series.dtype != object:
            continue
        values = series.dropna()
        # 空文本单元格（keep_default_na=False 读出来是 ""）不算有效值，别让它把日期列判成 mixed
        values = values[values.astype("string") != ""]
        if values.empty:
            continue
        kind = pd.api.types.infer_dtype(values, skipna=True)
        converted = None
        # 只还原「整列本来就是数字」的列；混着文本的列（mixed-integer 等）保持原样，
        # 否则像 "001" 和 2 混在一起的列里，字符串 "001" 又会被转成 1。
        if kind in ("integer", "floating", "decimal", "mixed-integer-float"):
            converted = pd.to_numeric(series, errors="coerce")
        elif kind in ("datetime", "date"):
            converted = pd.to_datetime(series, errors="coerce")
        if converted is None:
            continue
        if out is None:
            out = df.copy()
        out[column] = converted
    return df if out is None else out


def _normalize_headers(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    """把列名统一成字符串，并补上合并单元格造成的空表头。

    Excel 里合并单元格拆开后，被合并掉的格子读出来是空的（pandas 会给
    「Unnamed: 3」这类名字），这种列没法在下拉框里选，必须给个能叫的名字。
    规则：空白/Unnamed 列 → 「列N」（N 是列序号），重名 → 后面加「_2」「_3」。
    """
    out, notices = _normalize_headers_detailed(df)
    return out, [item.message for item in notices]


def _header_text(column: object) -> str:
    """把表头单元格统一成字符串：数字/日期表头也要变成用户能手写和应用列名。

    Excel 的数字表头会读成 int，日期表头会读成 datetime/Timestamp；直接 str()
    在数字上没问题，但日期会变成「2024-05-01 00:00:00」。整日的日期统一成
    YYYY-MM-DD，和 CSV 里常见的日期表头保持一致；空值给空串，交给后面命名「列N」。
    """
    if column is None:
        return ""
    try:
        if bool(pd.isna(column)):
            return ""
    except (TypeError, ValueError):
        pass  # 非标量（极少见）交给 str()
    if isinstance(column, datetime):
        if (
            column.tzinfo is None
            and column.hour == 0
            and column.minute == 0
            and column.second == 0
            and column.microsecond == 0
        ):
            return column.strftime("%Y-%m-%d")
        if column.tzinfo is None:
            return column.strftime("%Y-%m-%d %H:%M:%S")
        return column.isoformat()
    if isinstance(column, date):
        return column.isoformat()
    if isinstance(column, float) and math.isfinite(column) and column.is_integer() and abs(column) < 10**15:
        # 表头行同时含整数和小数时 pandas 会把整行提升成 float（2024 变成 2024.0）；
        # 还原成 Excel 里看到的整数文本，按可见列名写的规则才能命中。
        return str(int(column))
    return str(column)


def _normalize_headers_detailed(df: pd.DataFrame) -> tuple[pd.DataFrame, list[Notice]]:
    """同 ``_normalize_headers``，但返回带稳定 code/params 的 ``Notice`` 列表。"""
    notices: list[Notice] = []
    auto_named: list[str] = []
    seen: set[str] = set()
    columns: list[str] = []
    trimmed: list[dict[str, str]] = []
    duplicated = False
    for position, column in enumerate(df.columns, 1):
        raw = _header_text(column)
        text = raw.strip()
        auto = not text or _UNNAMED_RE.fullmatch(text)
        if auto:
            text = f"列{position}"
            auto_named.append(text)
        elif raw != text:
            trimmed.append({"from": raw, "to": text})
        base = text
        suffix = 2
        while text in seen:
            text = f"{base}_{suffix}"
            suffix += 1
            duplicated = True
        seen.add(text)
        columns.append(text)
    renamed_pairs = [
        {"from": _header_text(old), "to": new} for old, new in zip(df.columns, columns) if _header_text(old) != new
    ]
    if auto_named:
        notices.append(
            Notice(
                "headers_auto_named",
                f"表头里有 {len(auto_named)} 个空白列名（合并单元格常见），"
                f"已自动命名为「{'、'.join(auto_named[:5])}」"
                + ("等" if len(auto_named) > 5 else "")
                + "；可以在第 4 步「列重命名」里改名。",
                {"count": len(auto_named), "names": auto_named, "renamed": renamed_pairs},
            )
        )
    if trimmed:
        notices.append(
            Notice(
                "headers_trimmed",
                f"有 {len(trimmed)} 个表头首尾带空白，已去掉；需要的话可在「列重命名」里改。",
                {"count": len(trimmed), "renamed": trimmed},
            )
        )
    if duplicated and not auto_named:
        notices.append(
            Notice(
                "headers_deduplicated",
                "有重复的列名，已自动加序号区分（如「金额_2」）；需要的话可在「列重命名」里改。",
                {"renamed": renamed_pairs},
            )
        )
    # 必须和真实列标签比：原来拿 str(column) 和自己比，数字/日期表头会被判「没变化」
    # 而原样返回，后续按字符串列名操作就静默失效（XLSX 数字/日期表头缺口）。
    if columns == list(df.columns):
        return df, notices
    out = df.copy()
    out.columns = columns
    return out, notices


def _blank_to_na(df: pd.DataFrame) -> pd.DataFrame:
    """统一缺失值表示：空文本也换成 NA，避免空文本和 NaN 两种写法混进统计/导出。

    用 mask 而不是 replace：pandas 2.2 的 replace 会触发「静默向下转型」的
    FutureWarning（未来版本行为会变），这里只做「等于空文本的格子换成 NA」，语义更窄也更稳。
    """
    return df.mask(df.eq(""), pd.NA)


def _check_cell_lengths(df: pd.DataFrame) -> None:
    """解析后再兜底检查单格文本长度（预检已挡 XLSX；CSV 与公式结果靠这里）。"""
    limit = current_max_cell_chars()
    for name in df.columns:
        if len(str(name)) > limit:
            raise header_too_large(len(str(name)), limit)
    for column in df.columns:
        series = df[column]
        if not (pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series)):
            continue
        values = series.dropna()
        if values.empty:
            continue
        lengths = values.map(lambda value: len(value) if isinstance(value, str) else len(str(value)))
        max_len = int(lengths.max())
        if max_len > limit:
            error = _cell_too_large(max_len, limit)
            error.params["column"] = str(column)
            raise error


def _require_data(
    df: pd.DataFrame, source: str, limits: Limits | None = None, allow_empty: bool = False
) -> pd.DataFrame:
    rows, cols = df.shape
    if cols == 0:
        raise TableError(f"{source}里没有可用的列。", code="no_columns")
    if rows == 0 and not allow_empty:
        raise TableError(f"{source}里没有数据行（只有表头，或内容为空）。", code="no_data_rows")
    check_shape_limits(rows, cols, source, limits=limits)
    return df
