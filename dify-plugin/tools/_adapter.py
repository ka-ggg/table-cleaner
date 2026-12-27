"""Dify adapter: parameter parsing/validation, English reports/errors, and output shaping.

Calls only the ``cleaning`` public API and never duplicates core cleaning logic. All English
copy is rendered from stable codes (``TableError.code`` and ``Notice.code``), not by parsing
free-text messages.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from cleaning import (
    ISSUE_KEYS,
    CleanOptions,
    ColumnOps,
    Notice,
    TableError,
    clean_bytes,
    current_limits,
    inspect_bytes,
)

_MB = 1024 * 1024
PLUGIN_LIMITS = current_limits().with_overrides(
    max_upload_bytes=10 * _MB,
    max_rows=10_000,
    max_cols=200,
    max_cells=20_000,
    max_xlsx_uncompressed_bytes=16 * _MB,
    timeout_seconds=30,
)
SAMPLE_LIMIT = 5
MAX_EXPRESSION_CHARS = 200
MAX_HEADER_ROW = 10_000
MAX_RULE_ENTRIES = 500
MAX_PARAM_CHARS = 64_000
MAX_REPORT_BYTES = 512 * 1024
MAX_ERROR_CHARS = 2_000

INSPECT_PARAMS = frozenset({"file", "sheet", "header_row"})
CLEAN_PARAMS = frozenset(
    {
        "file",
        "sheet",
        "header_row",
        "drop_duplicates",
        "dedupe_on_columns",
        "drop_missing_in_columns",
        "drop_columns",
        "to_number_columns",
        "to_date_columns",
        "rename_columns",
        "computed_columns",
        "order_columns",
        "export_format",
        "formula_mode",
        "number_mode",
    }
)

MIME_TYPES = {
    "csv": "text/csv",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_DELIMITER_NAMES = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}


class _EntryBudget:
    """Entry budget: consume per parsed entry and reject oversized input before O(n^2) parsing."""

    def __init__(self, limit: int = MAX_RULE_ENTRIES) -> None:
        self.limit = limit
        self.used = 0

    def consume(self, name: str) -> None:
        self.used += 1
        if self.used > self.limit:
            raise PluginError(
                f"Too many rule entries across rule parameters: {self.used} (limit {self.limit}); "
                f"parameter `{name}` exceeded the limit. Reduce the number of rule lines / computed columns."
            )


class PluginError(Exception):
    """User-facing English parameter/processing error with a stable code."""

    def __init__(self, message: str, *, code: str = "invalid_parameter") -> None:
        if len(message) > MAX_ERROR_CHARS:
            message = message[: MAX_ERROR_CHARS - 3] + "..."
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass(frozen=True)
class CleanOutput:
    """Complete output of one successful clean_table call."""

    text: str
    payload: dict[str, Any]
    blob: bytes
    mime_type: str
    filename: str


# ---------------------------------------------------------------- Parameter parsing


def _check_param_budget(parameters: dict[str, Any]) -> None:
    total = sum(len(value.encode("utf-8")) for value in parameters.values() if isinstance(value, str))
    if total > MAX_PARAM_CHARS:
        raise PluginError(
            f"Parameter input is too large ({total:,} bytes; limit {MAX_PARAM_CHARS:,} bytes). "
            "Reduce rule lines or shorten column lists."
        )


class _JsonSizeExceeded(Exception):
    pass


def _json_string_size(value: str, limit: int) -> int:
    """Estimate JSON UTF-8 bytes (ensure_ascii=False); raise as soon as limit is exceeded without materializing."""
    total = 2
    if total > limit:
        raise _JsonSizeExceeded
    for char in value:
        code = ord(char)
        if code < 0x20:
            total += 2 if char in "\b\f\n\r\t" else 6
        elif char == '"' or char == "\\":
            total += 2
        elif code <= 0x7F:
            total += 1
        elif code <= 0x7FF:
            total += 2
        elif code <= 0xFFFF:
            total += 3
        else:
            total += 4
        if total > limit:
            raise _JsonSizeExceeded
    return total


def _json_value_size(value: Any, limit: int) -> int:
    if value is None:
        return 4
    if value is True:
        return 4
    if value is False:
        return 5
    if isinstance(value, str):
        return _json_string_size(value, limit)
    if isinstance(value, int):
        return len(str(value))
    if isinstance(value, float):
        return len(json.dumps(value))
    if isinstance(value, (list, tuple)):
        total = 2
        if total > limit:
            raise _JsonSizeExceeded
        for index, item in enumerate(value):
            if index:
                total += 2
            total += _json_value_size(item, limit - total)
            if total > limit:
                raise _JsonSizeExceeded
        return total
    if isinstance(value, dict):
        total = 2
        if total > limit:
            raise _JsonSizeExceeded
        for index, (key, item) in enumerate(value.items()):
            if index:
                total += 2
            if isinstance(key, str):
                total += _json_string_size(key, limit - total)
            else:
                total += _json_string_size(str(key), limit - total)
            total += 2  # ": "
            total += _json_value_size(item, limit - total)
            if total > limit:
                raise _JsonSizeExceeded
        return total
    total = len(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    if total > limit:
        raise _JsonSizeExceeded
    return total


def _json_size_within(value: Any, limit: int) -> bool:
    if limit < 0:
        return False
    try:
        _json_value_size(value, limit)
        return True
    except _JsonSizeExceeded:
        return False


def _raise_report_too_large() -> None:
    raise PluginError(
        f"The generated report exceeds the size limit ({MAX_REPORT_BYTES:,} bytes). "
        "Reduce columns, rule lines, or warnings.",
        code="report_too_large",
    )


def _ensure_json_budget(payload: dict[str, Any]) -> None:
    """Estimate JSON output size before rendering text or calling json.dumps.

    Control-character escaping can expand the payload several times; estimate first and fail fast.
    """
    if not _json_size_within(payload, MAX_REPORT_BYTES):
        _raise_report_too_large()


def _ensure_report_budget(text: str, payload: dict[str, Any]) -> None:
    text_bytes = len(text.encode("utf-8"))
    if not _json_size_within(payload, MAX_REPORT_BYTES - text_bytes):
        _raise_report_too_large()


def _reject_unknown(parameters: dict[str, Any], allowed: frozenset[str]) -> None:
    unknown = sorted(set(parameters) - allowed)
    if unknown:
        raise PluginError(
            f"Unknown parameter(s): {', '.join(unknown)}. Supported parameters: {', '.join(sorted(allowed))}."
        )


def _file_label(file_meta: object) -> str:
    raw_name = getattr(file_meta, "filename", None)
    if not raw_name:
        extension = str(getattr(file_meta, "extension", "") or "").lstrip(".")
        if extension:
            raw_name = f"upload.{extension}"
    if not raw_name:
        url = str(getattr(file_meta, "url", "") or "")
        candidate = url.rsplit("/", 1)[-1].split("?", 1)[0]
        raw_name = candidate or "upload"
    return str(raw_name).replace("\\", "/").rsplit("/", 1)[-1]


def _read_upload_file(file_meta: object) -> tuple[str, bytes]:
    if file_meta is None:
        raise PluginError("`file` is required. Upload a .csv or .xlsx file.")
    filename = _file_label(file_meta)
    if not filename.lower().endswith((".csv", ".xlsx")):
        raise PluginError(
            "`file` must be a .csv or .xlsx file. Save the table in one of these formats and upload it again.",
            code="unsupported_file_type",
        )
    declared_size = getattr(file_meta, "size", None)
    if isinstance(declared_size, int) and declared_size > PLUGIN_LIMITS.max_upload_bytes:
        raise PluginError(
            f"The file is too large ({declared_size / _MB:.1f} MB). The plugin limit is {PLUGIN_LIMITS.max_upload_mb} MB.",
            code="file_too_large",
        )
    try:
        raw = file_meta.blob  # type: ignore[attr-defined]
    except Exception as exc:
        raise PluginError(
            "Could not read the uploaded file. Upload the file again or check the Dify file storage configuration.",
            code="file_read_failed",
        ) from exc
    if not isinstance(raw, (bytes, bytearray)):
        raise PluginError("Could not read the uploaded file bytes.", code="file_read_failed")
    data = bytes(raw)
    if not data:
        raise PluginError("The uploaded file is empty (0 bytes).", code="empty_file")
    if len(data) > PLUGIN_LIMITS.max_upload_bytes:
        raise PluginError(
            f"The file is too large ({len(data) / _MB:.1f} MB). The plugin limit is {PLUGIN_LIMITS.max_upload_mb} MB.",
            code="file_too_large",
        )
    return filename, data


def _parse_sheet(parameters: dict[str, Any], filename: str) -> str | None:
    value = parameters.get("sheet")
    if value is None:
        return None
    if not isinstance(value, str):
        raise PluginError("`sheet` must be a string containing a worksheet name.")
    sheet = value.strip()
    if not sheet:
        return None
    if filename.lower().endswith(".csv"):
        raise PluginError("`sheet` is only supported for .xlsx files. Leave `sheet` empty for CSV files.")
    return sheet


def _parse_header_row(parameters: dict[str, Any]) -> int:
    value = parameters.get("header_row", 1)
    if value is None or value == "":
        return 1
    if isinstance(value, bool):
        raise PluginError("`header_row` must be a whole number of 1 or greater.")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        number = int(value.strip())
    else:
        raise PluginError("`header_row` must be a whole number of 1 or greater.")
    if number < 1:
        raise PluginError("`header_row` must be 1 or greater (row numbers start at 1).")
    if number > MAX_HEADER_ROW:
        raise PluginError(f"`header_row` must be between 1 and {MAX_HEADER_ROW}.")
    return number


def _parse_bool(parameters: dict[str, Any], name: str, default: bool = False) -> bool:
    value = parameters.get(name)
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "1", "yes", "on"):
            return True
        if lowered in ("false", "0", "no", "off"):
            return False
    raise PluginError(f"`{name}` must be a boolean (true or false).")


def _parse_select(parameters: dict[str, Any], name: str, allowed: tuple[str, ...], default: str) -> str:
    value = parameters.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    text = str(value).strip().lower()
    if text not in allowed:
        raise PluginError(f"`{name}` must be one of: {', '.join(allowed)}. Got {value!r}.")
    return text


def _parse_column_list(parameters: dict[str, Any], name: str, budget: _EntryBudget) -> tuple[str, ...]:
    raw = parameters.get(name)
    if raw is None:
        return ()
    if not isinstance(raw, str):
        raise PluginError(f"`{name}` must be text with one column name per line.")
    names: list[str] = []
    seen: set[str] = set()
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        budget.consume(name)
        if line not in seen:
            seen.add(line)
            names.append(line)
    return tuple(names)


def _parse_pairs(
    parameters: dict[str, Any], name: str, example: str, *, computed: bool, budget: _EntryBudget
) -> tuple[tuple[str, str], ...]:
    raw = parameters.get(name)
    if raw is None:
        return ()
    if not isinstance(raw, str):
        raise PluginError(f"`{name}` must be text with one `{example}` entry per line.")
    pairs: list[tuple[str, str]] = []
    for lineno, raw_line in enumerate(raw.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        budget.consume(name)
        if "=" not in line:
            line = line.replace("＝", "=")
        if "=" not in line:
            raise PluginError(f"`{name}` line {lineno} is missing `=`; expected `{example}`.")
        left, right = (part.strip() for part in line.split("=", 1))
        if not left or not right:
            raise PluginError(f"`{name}` line {lineno} has an empty side of `=`; expected `{example}`.")
        if computed and len(right) > MAX_EXPRESSION_CHARS:
            raise PluginError(
                f"`{name}` line {lineno} expression is too long (more than {MAX_EXPRESSION_CHARS} characters); "
                "split it into multiple columns."
            )
        pairs.append((left, right))
    return tuple(pairs)


def _resolve_export_format(parameters: dict[str, Any], filename: str) -> str:
    choice = _parse_select(parameters, "export_format", ("auto", "csv", "xlsx"), "auto")
    if choice != "auto":
        return choice
    return "xlsx" if filename.lower().endswith(".xlsx") else "csv"


# ---------------------------------------------------------------- English error rendering


def _english_limit_reason(code: str, params: dict[str, Any]) -> str | None:
    if code == "limit_rows":
        return f"the row count ({params.get('rows', 0):,}) exceeds the limit of {params.get('limit', 0):,} rows"
    if code == "limit_cols":
        return f"the column count ({params.get('cols', 0):,}) exceeds the limit of {params.get('limit', 0):,} columns"
    if code == "limit_cells":
        return (
            f"the table has {params.get('cells', 0):,} cells, exceeding the limit of {params.get('limit', 0):,} cells"
        )
    if code == "cell_too_large":
        return f"a cell has {params.get('length', 0):,} characters, exceeding the limit of {params.get('limit', 0):,}"
    if code == "limit_row_span":
        return f"a row number ({params.get('row', 0):,}) is beyond the row limit ({params.get('limit', 0):,})"
    if code == "limit_expanded_bytes":
        return (
            f"cell text expands to {params.get('bytes', 0):,} bytes, exceeding the limit of {params.get('limit', 0):,}"
        )
    if code == "header_too_large":
        return f"a header has {params.get('length', 0):,} characters, exceeding the limit of {params.get('limit', 0):,}"
    if code == "duplicate_cell_ref":
        return f"a cell coordinate is repeated (row {params.get('row', 0)}, column {params.get('col', 0)})"
    if code == "invalid_column_ref":
        return f"an invalid column reference appears ({params.get('ref', '')})"
    if code == "xlsx_aux_too_large":
        return (
            f"auxiliary part {params.get('part', '')} exceeds its budget "
            f"({params.get('kind', '')} {params.get('value', 0):,}; limit {params.get('limit', 0):,})"
        )
    return None


_ERROR_MESSAGES: dict[str, Any] = {
    "unsupported_file_type": lambda p: (
        "Only .csv and .xlsx files are supported. Save the file as one of these formats and try again."
    ),
    "empty_file": lambda p: "The uploaded file is empty (0 bytes).",
    "file_too_large": lambda p: (
        f"The file is too large ({p.get('size_mb', 0):.1f} MB). The plugin limit is {p.get('limit_mb', 0)} MB."
    ),
    "invalid_header_row": lambda p: "`header_row` must be 1 or greater (row numbers start at 1).",
    "timeout": lambda p: (
        f"Processing timed out after {p.get('seconds', 0):g} seconds. Split the file into smaller parts and try again."
    ),
    "limit_rows": lambda p: (
        f"The table has {p.get('rows', 0):,} rows, which exceeds the plugin limit of {p.get('limit', 0):,} rows."
    ),
    "limit_cols": lambda p: (
        f"The table has {p.get('cols', 0):,} columns, which exceeds the plugin limit of {p.get('limit', 0):,} columns."
    ),
    "limit_cells": lambda p: (
        f"The table has {p.get('rows', 0):,} rows x {p.get('cols', 0):,} columns ({p.get('cells', 0):,} cells), "
        f"which exceeds the plugin limit of {p.get('limit', 0):,} cells."
    ),
    "csv_binary": lambda p: (
        "The file contains binary data or uses an unsupported encoding; it cannot be read as CSV. "
        "Save it as CSV UTF-8 and try again."
    ),
    "csv_header_too_large": lambda p: (
        f"CSV header row {p.get('header_row', 1)} was not found (the file may have fewer rows). "
        "Lower `header_row` or check the file."
    ),
    "csv_empty": lambda p: "The CSV file has no data (it is empty or contains only whitespace).",
    "csv_parse_error": lambda p: "The CSV file could not be parsed. Check the delimiter and that quotes are balanced.",
    "csv_ragged_rows": lambda p: (
        f"The CSV has {p.get('header_cols', 0)} header columns but data row {p.get('row', 0)} has "
        f"{p.get('cols', 0)} fields. Remove the extra delimiter/field, or add the column to the header and try again."
    ),
    "csv_encoding_unrecognized": lambda p: (
        "The CSV encoding could not be recognized. Save it as CSV UTF-8 and try again."
    ),
    "xlsx_corrupt": lambda p: "The XLSX file could not be opened. It may be corrupted or not a real .xlsx file.",
    "xlsx_no_sheets": lambda p: "The XLSX file has no readable worksheets. Save it as .xlsx in Excel and try again.",
    "xlsx_sheet_unavailable": lambda p: f'Worksheet "{p.get("sheet", "")}" could not be loaded from the workbook.',
    "xlsx_header_too_large": lambda p: (
        f'Header row {p.get("header_row", 1)} was not found in worksheet "{p.get("sheet", "")}". '
        "Lower `header_row` or choose another sheet."
    ),
    "xlsx_all_sheets_empty": lambda p: (
        "The workbook has no data rows (all worksheets are empty or contain only headers)."
    ),
    "xlsx_uncompressed_too_large": lambda p: (
        f"The XLSX file expands to about {p.get('total_mb', 0):.0f} MB, exceeding the plugin limit of "
        f"{p.get('limit_mb', 0)} MB."
    ),
    "no_columns": lambda p: "The table has no usable columns.",
    "no_data_rows": lambda p: "The table has no data rows (it only has headers or is empty).",
    "sheet_not_found": lambda p: (
        f'Worksheet "{p.get("sheet", "")}" does not exist. Available worksheets: '
        f"{', '.join(str(name) for name in p.get('available', []))}."
    ),
    "all_sheets_over_limit": lambda p: (
        "Every worksheet exceeds the per-sheet limit: "
        + "; ".join(
            f'"{sheet.get("name", "")}" ({_english_limit_reason(str(sheet.get("reason_code")), sheet.get("reason_params", {})) or "exceeds the limit"})'
            for sheet in p.get("sheets", [])
        )
        + "."
    ),
    "excel_export_limit": lambda p: (
        f"The cleaned table exceeds Excel's limit ({p.get('max_rows', 0):,} rows / {p.get('max_cols', 0):,} columns). "
        "Export as CSV instead."
    ),
    "invalid_export_format": lambda p: (
        f"`export_format` must be one of: auto, csv, xlsx. Got {p.get('export_format', '')!r}."
    ),
    "invalid_formula_mode": lambda p: f"`formula_mode` must be one of: quote, zwsp. Got {p.get('mode', '')!r}.",
    "invalid_number_mode": lambda p: f"`number_mode` must be one of: text, number. Got {p.get('mode', '')!r}.",
    "duplicate_rename_target": lambda p: (
        f'Renaming would create duplicate column "{p.get("target", "")}" from columns '
        f"{', '.join(str(name) for name in p.get('columns', []))}. Use unique new column names."
    ),
    "duplicate_columns": lambda p: (
        f"The output would contain duplicate columns: "
        f"{', '.join(str(name) for name in p.get('columns', []))}. Rename them uniquely."
    ),
    "no_columns_after_clean": lambda p: "All columns were dropped. Keep at least one column in the output.",
    "cell_too_large": lambda p: (
        f"A cell contains {p.get('length', 0):,} characters, which exceeds the limit of "
        f"{p.get('limit', 0):,} characters. Shorten the cell and try again."
    ),
    "header_too_large": lambda p: (
        f"A column header contains {p.get('length', 0):,} characters, which exceeds the limit of "
        f"{p.get('limit', 0):,} characters. Shorten the column name and try again."
    ),
    "export_too_large": lambda p: (
        f"The export would be about {p.get('bytes', 0):,} bytes, which exceeds the limit of "
        f"{p.get('limit', 0):,} bytes. Split the table before exporting."
    ),
    "limit_row_span": lambda p: (
        f"A worksheet row number ({p.get('row', 0):,}) is beyond the allowed range (limit {p.get('limit', 0):,}); "
        "remove blank rows or split the file."
    ),
    "limit_expanded_bytes": lambda p: (
        f"Cell text expands to about {p.get('bytes', 0):,} bytes (shared-string references), exceeding the "
        f"limit of {p.get('limit', 0):,} bytes. Split the file."
    ),
    "duplicate_sheet_names": lambda p: (
        f"The workbook has duplicate worksheet names: {', '.join(str(name) for name in p.get('sheets', []))}. "
        "Rename them uniquely and try again."
    ),
    "xlsx_aux_too_large": lambda p: (
        f"An XLSX auxiliary part ({p.get('part', '')}) exceeds its budget "
        f"({p.get('kind', '')} {p.get('value', 0):,}; limit {p.get('limit', 0):,}). "
        "Re-save the workbook in Excel or split it."
    ),
    "limit_sheets": lambda p: (
        f"The workbook has {p.get('sheets', 0):,} worksheets, exceeding the limit of {p.get('limit', 0):,}."
    ),
    "invalid_column_ref": lambda p: (
        f"A worksheet contains an invalid column reference ({p.get('ref', '')}); Excel column letters allow at most "
        f"{p.get('limit_letters', 3)} letters."
    ),
    "duplicate_cell_ref": lambda p: (
        f"A worksheet repeats the same cell coordinate or has a mismatched row reference "
        f"(row {p.get('row', 0)}, column {p.get('col', 0)}). Re-save the workbook in Excel and try again."
    ),
    "xlsx_unsupported_part": lambda p: (
        f"The XLSX package uses an unsupported or non-standard part ({p.get('part', '')}: {p.get('reason', '')}). "
        "Re-save the file in Excel and try again."
    ),
    "limit_decoded_bytes": lambda p: (
        f"Decoded CSV text is {p.get('bytes', 0):,} bytes (UTF-8), exceeding the limit of "
        f"{p.get('limit', 0):,} bytes (GBK/GB18030 encoding expansion is counted); split the file and try again."
    ),
    "xlsx_illegal_character": lambda p: (
        "The table contains control characters that Excel XLSX cannot store; clean the values or export CSV instead."
    ),
    "report_too_large": lambda p: (
        f"The generated report exceeds the size limit ({p.get('limit', MAX_REPORT_BYTES):,} bytes). "
        "Reduce columns, rule lines, or warnings."
    ),
}


def error_message(exc: TableError) -> str:
    """Map a core ``TableError`` to English using its stable code (never parse or leak Chinese text)."""
    renderer = _ERROR_MESSAGES.get(exc.code)
    if renderer is not None:
        return str(renderer(exc.params))
    return f"Processing failed (error code: {exc.code})."


# ---------------------------------------------------------------- English notice rendering


def _names(value: object) -> str:
    return ", ".join(str(item) for item in value) if isinstance(value, list) else str(value)


def _computed_reason(code: str, params: dict[str, Any]) -> str:
    if code == "computed_empty_expression":
        return "the expression is empty"
    if code == "computed_expression_too_long":
        return "the expression is too long; split it into multiple columns"
    if code == "computed_syntax_error":
        return (
            "the expression has invalid syntax; check parentheses, operators, and column names "
            "(wrap names with spaces or parentheses in [brackets])"
        )
    if code == "computed_invalid_constant":
        return "only numbers, column names, and arithmetic operators are allowed"
    if code == "computed_unknown_column":
        return (
            f'column "{params.get("name", "")}" does not exist in the table '
            "(wrap names with spaces or parentheses in [brackets])"
        )
    if code == "computed_unsupported_operator":
        return "only + - * / // % ** are supported; comparisons, bitwise operations, and string concatenation are not allowed"
    if code == "computed_unsupported_function":
        return "only round() and abs() are supported; other functions, attribute access, and indexing are not allowed"
    if code == "computed_keyword_args":
        return "functions do not support keyword arguments; use round(column, 2) instead"
    if code == "computed_unsupported_syntax":
        return "unsupported syntax; only column names, numbers, + - * / // % **, and round()/abs() are allowed"
    if code == "computed_non_numeric_column":
        return f'column "{params.get("name", "")}" is not numeric and cannot be used in arithmetic'
    if code == "computed_power_overflow":
        return "the power expression is too large to compute safely"
    if code == "computed_round_digits":
        return "round() digits must be between -30 and 30"
    if code == "computed_evaluation_error":
        return "the expression could not be evaluated; check that referenced columns are numeric and avoid division by zero"
    if code == "computed_result_too_large":
        return "the result has too many digits; simplify the expression or split it into multiple columns"
    return "the expression could not be evaluated"


def _render_notice(notice: Notice) -> str:
    code = notice.code
    p = notice.params
    if code == "header_row_ignored":
        return (
            f"Header row {p.get('header_row')} was used; {p.get('ignored_rows')} row(s) above it were ignored. "
            "If data rows were skipped, lower `header_row`."
        )
    if code == "csv_delimiter":
        delimiter = str(p.get("delimiter", ","))
        name = _DELIMITER_NAMES.get(delimiter, "non-comma")
        return (
            f"The file is {name}-delimited (not comma-delimited) and was parsed as {name}. "
            "If columns are split incorrectly, save it as CSV UTF-8 (comma-delimited) and upload again."
        )
    if code == "csv_encoding_fallback":
        return (
            "The file is not UTF-8; it was read using GB18030 (GBK-compatible). "
            "If you see garbled text, save the file as CSV UTF-8 and upload again."
        )
    if code == "csv_single_column":
        return (
            "Only one column was parsed: no comma, semicolon, tab, or pipe delimiter was detected. "
            "If the file should have multiple columns, check its format or save it as CSV UTF-8 (comma-delimited)."
        )
    if code == "headers_auto_named":
        names = p.get("names", [])
        shown = ", ".join(str(name) for name in names[:5]) if isinstance(names, list) else str(names)
        suffix = "..." if isinstance(names, list) and len(names) > 5 else ""
        return (
            f"{p.get('count', 0)} blank column name(s) (common with merged cells) were auto-named: "
            f"{shown}{suffix}. Rename them with `rename_columns` if needed."
        )
    if code == "headers_deduplicated":
        return (
            "Duplicate column names were renamed by adding a numeric suffix; "
            "rename them with `rename_columns` if needed."
        )
    if code == "xlsx_merged_cells":
        return (
            f"{p.get('count', 0)} merged cell range(s) cover data rows: only the top-left cell has a value, "
            "so the other cells are read as empty. Be careful with `drop_missing_in_columns` for those rows."
        )
    if code == "xlsx_sheets_skipped_limit":
        sheets = p.get("sheets", [])
        parts = []
        for sheet in sheets if isinstance(sheets, list) else []:
            reason_params = sheet.get("reason_params", {})
            reason = (
                _english_limit_reason(str(sheet.get("reason_code")), reason_params) or "exceeds the per-sheet limit"
            )
            parts.append(f'"{sheet.get("name", "")}" ({reason})')
        return "These worksheets exceed the per-sheet limit and were skipped: " + "; ".join(parts) + "."
    if code == "xlsx_empty_sheets_skipped":
        return (
            f"Leading worksheets with no data were skipped: {_names(p.get('sheets', []))}. "
            f'Read worksheet "{p.get("read", "")}".'
        )
    if code == "xlsx_single_sheet":
        return (
            f'The workbook has {p.get("count", 0)} worksheets; only "{p.get("read", "")}" was read. '
            "Other worksheets were ignored."
        )
    if code == "column_missing_drop":
        return f"Columns to drop were not found and were ignored: {_names(p.get('columns', []))}."
    if code == "column_missing_to_number":
        return f'Column "{p.get("column", "")}" was not found for number conversion and was ignored.'
    if code == "column_missing_to_date":
        return f'Column "{p.get("column", "")}" was not found for date conversion and was ignored.'
    if code == "column_missing_rename":
        return f'Column "{p.get("column", "")}" was not found for renaming and was ignored.'
    if code == "rename_conflict":
        return f'Column "{p.get("new", "")}" already exists, so "{p.get("old", "")}" was not renamed to it.'
    if code == "column_missing_order":
        return f"Columns to move to the front were not found and were ignored: {_names(p.get('columns', []))}."
    if code == "column_missing_dedupe":
        return f"Columns to deduplicate on were not found and were ignored: {_names(p.get('columns', []))}."
    if code == "column_missing_drop_missing":
        return f"Columns checked for missing values were not found and were ignored: {_names(p.get('columns', []))}."
    if code == "conversion_failed":
        examples = p.get("examples", [])
        sample = ""
        if isinstance(examples, list) and examples:
            sample = " (e.g. " + ", ".join(f'"{example}"' for example in examples) + ")"
        target = str(p.get("target", "value"))
        if target == "number":
            hint = "; fix them manually if needed."
            label = "numbers"
        elif target == "date":
            hint = "; common formats are 2024-05-01 and 2024/5/1."
            label = "dates"
        else:
            hint = "."
            label = target
        return (
            f'Column "{p.get("column", "")}": {p.get("failed", 0)} cell(s) could not be converted to {label} '
            f"and kept their original text{sample}{hint}"
        )
    if code == "computed_skipped_empty_name":
        return f'A computed column had an empty name and was skipped (expression: "{p.get("expression", "")}").'
    if code == "computed_skipped_duplicate_name":
        return (
            f'Computed column "{p.get("name", "")}" has the same name as an existing column and was skipped; '
            "choose another name."
        )
    if code == "computed_failed":
        reason = _computed_reason(str(p.get("error_code", "")), p.get("error_params", {}))
        return f'Computed column "{p.get("name", "")}" was not created: {reason}.'
    if code == "computed_all_empty":
        return (
            f'Computed column "{p.get("name", "")}" has all empty results '
            "(referenced columns may not be numeric or are entirely empty); check the expression."
        )
    if code == "rename_duplicate_source":
        return (
            f'Column "{p.get("old", "")}" appears more than once in rename rules; '
            f'only the first mapping was used and the later target "{p.get("new", "")}" was ignored.'
        )
    if code == "xlsx_active_content_stripped":
        parts = _names(p.get("parts", []))
        return (
            "VBA macros, ActiveX controls, macro sheets, ctrlProps, or embedded OLE parts were stripped "
            f"before parsing and were not executed: {parts}."
        )
    if code == "headers_trimmed":
        return (
            f"{p.get('count', 0)} header name(s) had leading/trailing whitespace removed; "
            "rename columns with `rename_columns` if the trim was not intended."
        )
    if code == "text_delimiter":
        return (
            f'Parsed the text table using "{p.get("delimiter_name", "")}"; '
            "change the delimiter manually if the columns look wrong."
        )
    if code == "text_delimiter_manual":
        return (
            f'Parsed the text table with the selected delimiter "{p.get("delimiter_name", "")}"; '
            "choose another delimiter if the columns still look wrong."
        )
    if code == "markdown_table_separator_skipped":
        return f"Skipped {p.get('count', 0)} Markdown table separator row(s) (---)."
    if code == "paste_import":
        return "Read pasted text (copied from Excel/WPS); processed in memory for this session, not saved to disk."
    if code == "paste_generated_header":
        return (
            f"Pasted content was treated as having no header; generated column names "
            f"(Column 1 ... Column {p.get('columns', 0)})."
        )
    if code == "computed_infinite_values":
        return (
            f'Computed column "{p.get("name", "")}": {p.get("count", 0)} cell(s) resulted in infinity '
            "(division by zero or values too large) and were left empty."
        )
    return f"Warning ({code})."


def render_warnings(notices: tuple[Notice, ...]) -> list[str]:
    return [_render_notice(notice) for notice in notices]


# ---------------------------------------------------------------- Reports and output


def _ascii_stem(source_name: str) -> str:
    name = source_name.replace("\\", "/").rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:60]
    return safe or "table"


def output_filename(source_name: str, extension: str, now: datetime | None = None) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"cleaned_{_ascii_stem(source_name)}_{stamp}.{extension}"


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+!|<>~])")


def _md(value: object) -> str:
    """Escape user-controlled text for Markdown reports (JSON stays structured/raw)."""
    text = str(value).replace("\r", " ").replace("\n", " ").replace("\t", " ")
    return _MD_SPECIAL.sub(r"\\\1", text)


def render_inspect_report(result: Any) -> str:
    lines = [
        "# Table Inspection Report",
        "",
        f"- File: {_md(result.filename)}",
    ]
    if result.sheet_name:
        lines.append(f"- Worksheet: {_md(result.sheet_name)}")
    lines.extend(
        [
            f"- Rows: {result.rows:,}",
            f"- Columns: {result.cols:,}",
            f"- Column names: {', '.join(_md(name) for name in result.columns)}",
            "",
            "## Missing Values",
        ]
    )
    missing_items = [(column, count) for column, count in result.missing.items() if count]
    if missing_items:
        lines.extend(f"- {_md(column)}: {count:,} missing cell(s)" for column, count in missing_items)
    else:
        lines.append("- No missing cells.")
    lines.extend(
        ["", "## Duplicate Rows", f"- Exact duplicate rows: {result.duplicate_rows:,}", "", "## Suspicious Formats"]
    )
    if result.suspicious:
        for column, issues in result.suspicious.items():
            counts = {ISSUE_KEYS.get(issue, issue): int(count) for issue, count in issues.items()}
            detail = (
                f"leading/trailing spaces: {counts.get('leading_trailing_spaces', 0):,}; "
                f"formula-like: {counts.get('formula_like', 0):,}"
            )
            lines.append(f"- {_md(column)}: {detail}")
    else:
        lines.append("- No leading/trailing spaces or formula-like values detected.")
    lines.extend(["", "## Warnings"])
    warnings = render_warnings(result.load_notice_items)
    if warnings:
        lines.extend(f"- {_md(warning)}" for warning in warnings)
    else:
        lines.append("- None.")
    return "\n".join(lines) + "\n"


def inspect_payload(result: Any) -> dict[str, Any]:
    suspicious: dict[str, dict[str, int]] = {}
    for column, issues in result.suspicious.items():
        counts = {ISSUE_KEYS.get(issue, issue): int(count) for issue, count in issues.items()}
        suspicious[str(column)] = {
            "leading_trailing_spaces": counts.get("leading_trailing_spaces", 0),
            "formula_like": counts.get("formula_like", 0),
        }
    return {
        "rows": result.rows,
        "cols": result.cols,
        "columns": list(result.columns),
        "missing": {str(column): int(result.missing.get(column, 0)) for column in result.columns},
        "duplicate_rows": result.duplicate_rows,
        "suspicious": suspicious,
        "sheet_name": result.sheet_name,
        "warnings": render_warnings(result.load_notice_items),
    }


def _clean_notices(result: Any) -> list[Notice]:
    notices = list(result.load_notice_items) + list(result.notice_items)
    return notices


def _clean_warnings(result: Any) -> list[str]:
    warnings = render_warnings(tuple(_clean_notices(result)))
    if result.rows_after == 0:
        warnings.append("All data rows were removed; the exported file contains column headers only.")
    return warnings


def render_clean_report(result: Any, output_name: str, formula_mode: str) -> str:
    lines = [
        "# Cleaning Report",
        "",
        f"- Source: {_md(result.source)}",
        f"- Output file: {_md(output_name)}",
        f"- Export format: {_md(result.export_format)}",
    ]
    if result.sheet_name:
        lines.append(f"- Worksheet: {_md(result.sheet_name)}")
    lines.extend(
        [
            f"- Rows before: {result.rows_before:,}",
            f"- Rows after: {result.rows_after:,}",
            f"- Rows removed: {max(result.rows_before - result.rows_after, 0):,}",
        ]
    )
    if result.export_format == "csv":
        lines.append(f"- Formula protection: {formula_mode}")
    else:
        lines.append("- Formula protection: not applicable (XLSX cells are written as text)")
    lines.extend(["", "## Cleaning Steps"])
    if result.step_items:
        lines.extend(f"- {key}: {removed:,} row(s) removed" for key, removed in result.step_items)
    else:
        lines.append("- No row-removal rules were applied.")
    warnings = _clean_warnings(result)
    lines.extend(["", "## Warnings"])
    if warnings:
        lines.extend(f"- {_md(warning)}" for warning in warnings)
    else:
        lines.append("- None.")
    if result.removed_sample:
        lines.extend(["", "## Removed Row Samples"])
        for item in result.removed_sample:
            values = item.get("values", {})
            if isinstance(values, dict):
                value_text = ", ".join(f"{_md(key)}={_md(value)}" for key, value in values.items())
            else:
                value_text = _md(values)
            lines.append(f"- Row {item.get('row_number')}: {_md(item.get('reason'))} ({value_text})")
    return "\n".join(lines) + "\n"


def clean_payload(result: Any, output_name: str, formula_mode: str) -> dict[str, Any]:
    return {
        "rows_before": result.rows_before,
        "rows_after": result.rows_after,
        "steps": [{"key": key, "removed": removed} for key, removed in result.step_items],
        "warnings": _clean_warnings(result),
        "sheet_name": result.sheet_name,
        "export_format": result.export_format,
        "filename": output_name,
        "formula_mode": formula_mode,
        "removed_sample": [dict(item) for item in result.removed_sample],
    }


# ---------------------------------------------------------------- Tool entry points


def inspect_table(tool_parameters: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    parameters = dict(tool_parameters or {})
    _reject_unknown(parameters, INSPECT_PARAMS)
    _check_param_budget(parameters)
    filename, data = _read_upload_file(parameters.get("file"))
    sheet = _parse_sheet(parameters, filename)
    header_row = _parse_header_row(parameters)
    try:
        result = inspect_bytes(
            filename,
            data,
            sheet=sheet,
            header_row=header_row,
            timeout=PLUGIN_LIMITS.timeout_seconds,
            limits=PLUGIN_LIMITS,
            allow_empty=True,
        )
    except TableError as exc:
        raise PluginError(error_message(exc), code=exc.code) from None
    payload = inspect_payload(result)
    _ensure_json_budget(payload)  # estimate JSON before render/json.dumps; control chars expand up to 6x
    text = render_inspect_report(result)
    _ensure_report_budget(text, payload)
    return text, payload


def clean_table(tool_parameters: dict[str, Any]) -> CleanOutput:
    parameters = dict(tool_parameters or {})
    _reject_unknown(parameters, CLEAN_PARAMS)
    _check_param_budget(parameters)
    filename, data = _read_upload_file(parameters.get("file"))
    sheet = _parse_sheet(parameters, filename)
    header_row = _parse_header_row(parameters)
    export_format = _resolve_export_format(parameters, filename)

    budget = _EntryBudget()
    dedupe_on = _parse_column_list(parameters, "dedupe_on_columns", budget)
    drop_missing = _parse_column_list(parameters, "drop_missing_in_columns", budget)
    rename = _parse_pairs(parameters, "rename_columns", "old=new", computed=False, budget=budget)
    drop = _parse_column_list(parameters, "drop_columns", budget)
    order = _parse_column_list(parameters, "order_columns", budget)
    to_number = _parse_column_list(parameters, "to_number_columns", budget)
    to_date = _parse_column_list(parameters, "to_date_columns", budget)
    computed = _parse_pairs(parameters, "computed_columns", "new=expression", computed=True, budget=budget)
    options = CleanOptions(
        header_row=header_row,
        drop_duplicates=_parse_bool(parameters, "drop_duplicates"),
        dedupe_on=dedupe_on,
        drop_missing_in=drop_missing,
        columns=ColumnOps(
            rename=rename,
            drop=drop,
            order=order,
            to_number=to_number,
            to_date=to_date,
            computed=computed,
        ),
    )
    formula_mode = _parse_select(parameters, "formula_mode", ("quote", "zwsp"), "quote")
    number_mode = _parse_select(parameters, "number_mode", ("text", "number"), "text")

    try:
        result = clean_bytes(
            filename,
            data,
            options,
            export_format=export_format,
            formula_mode=formula_mode,
            number_mode=number_mode,
            timeout=PLUGIN_LIMITS.timeout_seconds,
            limits=PLUGIN_LIMITS,
            sheet=sheet,
            sample=SAMPLE_LIMIT,
            allow_empty=True,
        )
    except TableError as exc:
        raise PluginError(error_message(exc), code=exc.code) from None

    output_name = output_filename(filename, export_format)
    payload = clean_payload(result, output_name, formula_mode)
    _ensure_json_budget(payload)
    text = render_clean_report(result, output_name, formula_mode)
    _ensure_report_budget(text, payload)
    return CleanOutput(
        text=text,
        payload=payload,
        blob=result.data,
        mime_type=MIME_TYPES[export_format],
        filename=output_name,
    )
