# Privacy Policy — Table Cleaner

Table Cleaner does not collect, store, log, or transmit any user data to the plugin author or
to any third party.

- **No data collection:** The plugin has no analytics, telemetry, tracking, or error reporting.
- **In-memory processing only:** Uploaded CSV/XLSX bytes are read through the Dify platform file
  URL into plugin memory, parsed with pandas/openpyxl, cleaned, and exported back to Dify as a
  file. The plugin does not write data to local disk and does not use persistent storage or a
  key-value store.
- **No external requests:** The plugin makes no outbound requests to third-party services. The
  only network access is retrieving the uploaded file from the Dify platform, which is part of
  normal Dify file handling. The plugin does not declare or use external domains.
- **No LLM calls:** The plugin does not call any language model and does not generate or execute
  arbitrary code. Computed columns are evaluated with a fixed arithmetic AST whitelist
  (numbers, column names, `+ - * / // % **`, parentheses, `round()`, `abs()`).
- **No content logging:** Row and cell contents are not logged. Errors contain only an English
  message describing the problem.
- **Dify platform behavior:** Dify itself stores and manages uploaded and returned files
  according to the platform's own configuration and policies. The plugin does not keep copies
  after a call completes.
- **CSV formula protection:** Exported CSV files enable formula-injection protection by default
  (`quote` mode; `zwsp` is also available), and XLSX cells beginning with formula characters are
  written as text. No mode disables CSV formula protection.
- **Limits:** Core library defaults (`cleaning.Limits`): upload 10 MB, rows 500,000, columns
  1,000, cells 2,000,000, XLSX uncompressed 200 MB, timeout 60 s; derived core XML budgets:
  selected worksheet 6,505,000 elements / 9,010,000 attributes / 20 MB text; styles 100,000
  elements (the 100,000 auxiliary cap, min(6,505,000,100,000)) / 9,010,000 attributes / 20 MB
  text; manifest 100,000 elements/8 MB; referenced sharedStrings 500,000 elements and text
  <= min(20 MB, upload limit); CSV decoded UTF-8 text <= upload limit; export 50 MB. Plugin
  overrides: upload 10 MB, rows 10,000, columns 200, cells 20,000, XLSX uncompressed 16 MB,
  cell/header <= 32,767 chars, computed results <= 100 digits, shared-string/inline expansion
  <= min(32 MB, upload limit) (10 MB at plugin limits), CSV decoded UTF-8 text <= 10 MB, export
  payload <= 50 MB; derived plugin XML budgets: selected worksheet 75,000 elements / 110,000
  attributes / 20 MB text; styles 75,000 elements (min(75,000, auxiliary cap 100,000)) /
  110,000 attributes / 20 MB text; manifest/workbook rels <= 100,000 elements and <= 8 MB
  each; referenced sharedStrings <= 160,000 elements (global cap 500,000) and text
  <= min(20 MB, upload limit); worksheets <= 256, header_row 1..10,000, rule lines <= 500,
  parameter input <= 64 KB, report output up to 512 KB. XML start tags including xmlns URIs are
  capped at 4,096 bytes; tag names/attribute bytes are budgeted. Timeout is a 30-second
  cooperative soft deadline shared by preflight/read/clean/export (no hard process kill;
  pre-load budgets bound work); 256 MB process memory is a calibrated target. Before parsing,
  an in-memory sanitized zip is built with only whitelisted parts (workbook, workbook rels,
  selected worksheet, styles, referenced shared strings converted to inline strings; mergeCells
  preserved). VBA macros (vbaProject), ActiveX controls, ctrlProps, macro sheets and embedded OLE
  parts are stripped before parsing and reported as `xlsx_active_content_stripped` (never
  executed); other unread parts (docProps, chartsheets, drawings, charts, comments, pivots,
  external hyperlinks, threaded comments, slicer caches, richData, customXml, themes, unused
  sharedStrings) and unselected worksheets are not parsed or budgeted. Exceeding a limit
  returns an English error and no partial output file; data is not silently truncated. Preflight
  is scoped to the selected sheet. Removed-row samples follow column lineage (deleted columns
  never leak) and conversion warnings omit original cell values.

If you have questions about this policy, open an issue at
<https://github.com/ka-ggg/table-cleaner/issues>.
