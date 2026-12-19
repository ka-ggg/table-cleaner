# Table Cleaner for Dify

Deterministic, rule-based inspection and cleaning for uploaded CSV and XLSX tables. Table
Cleaner is a Dify Tool plugin that turns an uploaded file and explicit rules into a cleaned
file plus an English change report. No credentials, no external API calls, no persistent
storage, and no LLM-generated code.

## Tools

### `inspect_table`

Inspect an uploaded `.csv` or `.xlsx` file without modifying it. Returns an English Markdown
report (`text`) and JSON (`json`) with row/column counts, column names, missing cells per
column, exact duplicate rows, suspicious formats (leading/trailing spaces, formula-like
values), the worksheet name, and read warnings.

Parameters: `file` (required), `sheet` (XLSX only; empty auto-selects the first non-empty
sheet), `header_row` (1-based, default `1`).

### `clean_table`

Clean an uploaded `.csv` or `.xlsx` file with explicit rules and return the cleaned file
(`files` blob), an English report (`text`), and stable JSON (`json`).

Parameters: `file` (required), `sheet`, `header_row`, `drop_duplicates`,
`dedupe_on_columns`, `drop_missing_in_columns`, `drop_columns`, `to_number_columns`,
`to_date_columns`, `rename_columns`, `computed_columns`, `order_columns`, `export_format`
(`auto`/`csv`/`xlsx`), `formula_mode` (`quote`/`zwsp`), `number_mode` (`text`/`number`).
Column-list parameters take one column name per line; `rename_columns` takes `old=new` lines;
`computed_columns` takes `new=expression` lines.

Rules run in a fixed order: exact duplicate rows, deduplicate on columns, drop rows with
missing values in columns, drop columns, convert numbers, convert dates, rename columns,
computed columns, column order. Missing columns and failed conversions are reported as
warnings instead of silently ignored.

Output: CSV (UTF-8 with BOM, formula protection default `quote`) or XLSX. Export file names
are ASCII-safe: `cleaned_<stem>_<UTC timestamp>.<ext>`. The JSON contains `rows_before`,
`rows_after`, `steps` (stable keys such as `drop_duplicates`, `dedupe_on_columns`,
`drop_missing_in_columns` with removed counts), `warnings`, `sheet_name`, `export_format`,
`filename`, `formula_mode`, and up to five `removed_sample` rows.

## Limits and supported scope

**Core library defaults** (`cleaning.Limits`): upload 10 MB, rows 500,000, columns 1,000,
cells 2,000,000, XLSX uncompressed 200 MB, timeout 60 s; derived core XML budgets: selected
worksheet 6,505,000 elements / 9,010,000 attributes / 20 MB text; styles 100,000 elements
(the 100,000 auxiliary cap, so min(6,505,000, 100,000)) / 9,010,000 attributes / 20 MB text;
manifest/rels 100,000 elements and 8 MB each; referenced sharedStrings 500,000 elements and
text <= min(20 MB, upload limit); CSV decoded UTF-8 text <= upload limit (GBK/GB18030
expansion counted); export 50 MB.

**Plugin overrides** (`dify-plugin` / LLM tool): upload/declared file <= 10 MB, rows <= 10,000
(row-number span <= 10,001), columns <= 200, cells <= 20,000, XLSX uncompressed <= 16 MB,
`header_row` 1..10,000, rule lines <= 500, parameter text <= 64 KB, report output <= 512 KB, export
<= 50 MB, cell/header <= 32,767 chars, computed results <= 100 digits; shared-string/inline
text expansion <= min(32 MB, upload limit) (10 MB at plugin limits). **Derived plugin XML
budgets**: selected worksheet 75,000 elements / 110,000 attributes / 20 MB text; styles 75,000
elements (min(75,000, auxiliary cap 100,000)) / 110,000 attributes / 20 MB text;
manifest/workbook rels <= 100,000 elements and <= 8 MB each; referenced sharedStrings
<= 160,000 elements (global cap 500,000) and text <= min(20 MB, upload limit); worksheets
<= 256; CSV decoded UTF-8 text <= upload limit (10 MB at plugin limits).
Unread parts (`docProps`, chartsheets, drawings, charts, comments, pivots, external hyperlinks,
threadedComments, slicerCache, richData, customXml, themes, unused sharedStrings and unselected
worksheets) are stripped before parsing and are not budgeted; VBA macros (`vbaProject`), ActiveX,
`ctrlProps` and embedded OLE parts are stripped before parsing and reported as
`xlsx_active_content_stripped` (never executed). Before parsing an in-memory sanitized zip is
built with only whitelisted parts (workbook, workbook rels, selected worksheet, styles,
referenced shared strings converted to inline strings; mergeCells preserved). XML start tags
(including xmlns URIs) are capped at 4,096 bytes; tag names/attribute bytes count in budgets.
Processing timeout is a 30-second **cooperative soft deadline** shared by preflight/read/clean/
export (no hard process kill; pre-load budgets bound work). The 256 MB plugin process memory is
a target validated by calibration, not an OS-enforced limit. Cells after computed columns are
re-checked against the cell limit; files are processed in memory; only one sheet is read per
call (auto-selection prefers the first sheet with data rows, falling back to header-only only if
no data sheet exists). Input must be `.csv` or `.xlsx`; GBK/GB18030 CSV supported; output UTF-8
BOM CSV or XLSX; CSV formula protection modes `quote`/`zwsp` only. Full-width digits,
percentage/currency conversion and multi-row merged headers are unsupported. Dropping every
column is an error; if cleaning removes all data rows the tool returns a header-only file with a
warning, and `inspect_table` can read it.

Column refs use Excel's 1-3 letters
(case-insensitive); duplicate cells/rows in a worksheet are rejected; output cells after
computed columns are re-checked against the cell limit. Files are processed in memory and the
plugin process memory is declared as 256 MB. Only single-sheet reading is supported per call;
preflight only rejects the selected sheet (auto-selection prefers the first sheet with data
rows, falling back to a header-only sheet only if no data sheet exists). Input must be `.csv`
or `.xlsx`. GBK/GB18030 CSV input is supported; output is UTF-8 BOM CSV or XLSX. CSV formula
protection modes are `quote` and `zwsp` only. Full-width
digits, percentage/currency conversion, and multi-row merged headers are not supported in this
version. Dropping every column is an error; if cleaning removes all data rows the tool returns
a header-only file with an explicit warning, and `inspect_table` can read such files.
Removed-row samples use column lineage (deleted columns never leak by name collision) and
text reports escape user-controlled Markdown characters; JSON stays structured.

## Installation

Install the plugin package in Dify, then add either tool to a workflow or Agent. No provider
credentials are required. The plugin has no external network or storage permissions.

## Data flow and privacy

Uploaded file -> Dify file storage -> plugin reads the Dify file URL into memory -> pandas /
openpyxl parsing and cleaning in memory -> exported bytes returned to Dify. The plugin does not
collect, store, log, or send user data to third parties. See [PRIVACY.md](./PRIVACY.md).

## Source and maintenance

Source code and issues: <https://github.com/ka-ggg/table-cleaner> (plugin sources live in
`dify-plugin/`). For bug reports or questions, open an issue at
<https://github.com/ka-ggg/table-cleaner/issues>. The cleaning core remains a single source of
truth in the root `cleaning/` package; run `python scripts/sync_dify_plugin_core.py` before
packaging to copy its runtime files into the plugin. This plugin is free to use.

VBA macros, ActiveX controls and embedded OLE objects are stripped before parsing and reported as `xlsx_active_content_stripped`; non-data parts (comments, pivots, external hyperlinks, threaded comments, slicer caches, richData, customXml) and unselected worksheets are not parsed.
