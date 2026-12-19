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

File size <= 10 MB (declared upload size is rejected before download when available); rows
<= 10,000; row-number span <= 10,001; columns <= 200; cell elements <= 20,000; single
cell <= 32,767 characters (headers and renamed columns included); computed results <= 100
digits; shared-string/inline text expansion <= 32 MB; export payload <= 50 MB; Only whitelisted parsed parts are budgeted: the selected worksheet and styles are each bounded by budgets
<= 75,000 elements / 110,000 attributes / 20 MB text (scaled with limits); manifest/workbook rels
<= 100,000 elements and <= 8 MB each; referenced sharedStrings <= 160,000 elements at plugin
limits (500,000 global cap); unread parts (docProps/chartsheets/drawings/comments/pivots/themes/
unused sharedStrings/VBA/ActiveX/embedded OLE) are stripped before parsing; worksheets <= 256;
XLSX uncompressed size <= 16 MB; `header_row` 1..10,000; total rule lines across rule parameters
<= 500; parameter text <= 64 KB; report output <= 512 KB; processing timeout 30 seconds total
(preflight, read, clean and export share one deadline). Column refs use Excel's 1-3 letters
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
