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
- **Limits:** To protect the managed runtime, processing is bounded: files up to 10 MB (declared
  upload size is checked before download), tables up to 10,000 rows (row-number span <= 10,001),
  200 columns, 20,000 cell elements/cells, single-cell text and headers up to 32,767
  characters (computed results up to 100 digits), shared-string expansion up to 32 MB, export
  payload up to 50 MB, selected worksheet and styles each bounded by budgets <= 75,000 elements /
  110,000 attributes / 20 MB text (scaled with limits), manifest/workbook rels <= 100,000
  elements and <= 8 MB each, referenced sharedStrings <= 160,000 elements at plugin limits
  (500,000 global cap), at most 256 worksheets, XLSX uncompressed size up to 16 MB, `header_row`
  1..10,000, up to 500 rule lines, parameter input up to 64 KB, report output up to 512 KB,
  and a 30-second total processing timeout. Before parsing, the plugin rebuilds an in-memory
  sanitized zip with only whitelisted parts (workbook, workbook rels, selected worksheet,
  styles, referenced shared strings converted to inline strings; mergeCells preserved).
  VBA macros, ActiveX controls and embedded OLE parts are stripped before parsing and reported
  as `xlsx_active_content_stripped` (never executed); other non-data parts (docProps,
  chartsheets, drawings, charts, comments, pivots, external hyperlinks, threaded comments,
  slicer caches, richData, customXml, unused sharedStrings, themes) and unselected worksheets
  are not parsed. Only the selected worksheet, styles, manifest/workbook rels and referenced
  shared strings are budgeted. Exceeding a limit returns an English error and no partial output file;
  data is not silently truncated. Preflight is scoped to the selected sheet. Removed-row samples
  follow column lineage (deleted columns never leak, even if a computed/renamed column reuses the
  name) and warnings do not include original cell values in conversion failures.

If you have questions about this policy, open an issue at
<https://github.com/ka-ggg/table-cleaner/issues>.
