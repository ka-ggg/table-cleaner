# 公共 API 清单（v2.5.0）

> 权威来源：`cleaning/__init__.py` 的 `__all__`。本文件逐项说明用途与入参/出参约定；
> `__all__` 之外的名字一律视为内部实现，不承诺兼容。旧版 `from cleaning import ...`
> 的导入路径保持可用；新增导出只增不删。

## 预算真相（Core / Plugin / 派生 XML）

- **Core defaults（`cleaning.Limits`）**：上传 10 MB、行 500,000、列 1,000、单元格 2,000,000、
  XLSX 解压 200 MB、超时 60 秒；核心派生 XML 预算：选中工作表 6,505,000 元素 / 9,010,000 属性 /
  20 MB 文本；styles 100,000 元素（辅助部件上限，min(6,505,000,100,000)）/ 9,010,000 属性 / 20 MB 文本；
  清单/workbook rels 100,000 元素且各 8 MB；被引用 sharedStrings 500,000 元素且文本 <= min(20 MB, 上传上限)；
  CSV 解码 UTF-8 文本 <= 上传上限（GBK/GB18030 放大计入）；导出 50 MB。
- **Plugin overrides**：上传 10 MB、行 10,000、列 200、单元格 20,000、XLSX 解压 16 MB、
  `header_row` 10,000、规则 500、参数 64 KB、报告 512 KB、超时 30 秒（协作式软上限，无硬杀）；
  派生 XML 预算：选中工作表 75,000 元素 / 110,000 属性 / 20 MB 文本；styles 75,000 元素
  （min(75,000, 辅助上限 100,000)）/ 110,000 属性 / 20 MB 文本；清单/workbook rels 100,000 元素且各
  8 MB；被引用 sharedStrings 160,000 元素（全局上限 500,000）且文本 <= min(20 MB, 上传上限)；
  共享串/内联展开 <= min(32 MB, 上传上限)；CSV 解码 UTF-8 文本 <= 10 MB（GBK/GB18030 放大计入）。
- **Derived XML budgets**：选中表/styles 与清单/共享串分别计数；未读部件（docProps/chartsheets/
  drawings/comments/pivots/themes/未引用 sharedStrings/未选表等）不解析；VBA/ActiveX/ctrlProps/
  嵌入 OLE 剥离并提示 `xlsx_active_content_stripped`；XML 起始标签（含 xmlns URI）上限 4,096 字节；
  标签名与属性值字节计入预算；256 MB 进程内存是校准目标而非 OS 硬限制。

## 1. 边界与承诺

- **入口层**：`app.py`（Streamlit）、`table-cleaner`（CLI）、`table-cleaner-api`（本地 HTTP）
  只能调用本清单中的名字。`app.py` 不直接 import `cleaning.io` / `cleaning.transform` /
  `cleaning.export` 等内部模块；该约束由 `tests/test_v23_public_api.py` 自动检查。
- **规则载体**：`CleanOptions` 与 `ColumnOps` 是唯一的规则载体，界面、CLI、API 不各拼一套参数。
- **错误约定**：用户可见错误统一抛 `TableError`，消息为中文；入口层负责收敛为退出码/HTTP 错误，
  不把英文堆栈抛给用户。`TableError` 新增可选 `code` 与 `params`（稳定错误码与参数，供英文适配层
  渲染，不解析中文原文）；旧构造方式 `TableError("中文消息")` 保持可用（`code="error"`）。
- **结构化说明**：`Notice` 提供稳定 `code`、原中文 `message` 与英文渲染参数 `params`；`notes` /
  `load_notes` 与中文报告内容一致，`notice_items` / `load_notice_items` 与之一一对应（含行规则缺失列等全部说明）。
- **版本**：`cleaning.__version__` 为包版本；模板格式版本单独用 `template_version` 表示。

## 2. 版本与上限

| 名字 | 用途 |
| --- | --- |
| `__version__` | 包版本字符串，当前 `2.5.0` |
| `MAX_UPLOAD_BYTES` / `MAX_ROWS` / `MAX_COLS` / `MAX_CELLS` / `MAX_CELL_CHARS` / `MAX_EXPANDED_BYTES` / `MAX_EXPORT_BYTES` / `MAX_AUX_ELEMENTS` / `MAX_AUX_TEXT_BYTES` / `MAX_SHEETS` / `MAX_MANIFEST_BYTES` / `MAX_MANIFEST_ELEMENTS` / `MAX_SHARED_STRINGS_ELEMENTS` / `MAX_XLSX_UNCOMPRESSED_BYTES` | 现行默认上限常量；运行时可被 `TABLE_CLEANER_*` 环境变量覆盖（单格/表头 32767 不截断、共享串展开 min(32MB, 上传上限)、导出总量 50MB、工作表 256 个、清单 100k 元素/8MB、被引用 sharedStrings 全局 500k 元素） |
| `API_MAX_JOBS` / `API_MAX_BODY_BYTES` / `API_READ_TIMEOUT_SECONDS` | 本地 HTTP API 雏形的内存任务数、请求体上限、正文读取超时 |
| `EXCEL_MAX_ROWS` / `EXCEL_MAX_COLS` | Excel 格式硬上限，导出时使用 |
| `CHUNK_ROWS` / `CHUNK_THRESHOLD_ROWS` / `DEFAULT_TIMEOUT_SECONDS` | 分块与硬超时默认值 |
| `Limits` | 统一配置对象（NamedTuple）：上传字节、行/列/单元格、XLSX 解压上限、超时、分块；提供 `with_overrides()`、`from_env()` |
| `current_limits(**overrides)` | 读取当前生效配置；优先取 `cleaning` 包上的同名常量，便于测试/界面按会话覆盖 |
| `check_shape_limits(...)` / `raise_shape_limit(...)` | 解析前/解析后按配置拒绝超限，抛中文 `TableError` |
| `Deadline(seconds)` | 协作式硬超时；`check(what)` 超时抛中文 `TableError` |
| `TableError` | 所有可展示给用户的中文错误基类（`ValueError` 子类） |

## 3. 读取

| 名字 | 用途 |
| --- | --- |
| `ALLOWED_EXTS` / `CSV_DELIMITERS` / `XLSX_ONE_SHEET_HINT` | 支持的扩展名、CSV 分隔符表、XLSX 单表提示 |
| `LoadedTable(df, notes, sheet_name, sheet_names)` | 读取结果：数据、非阻断说明、实际工作表名、工作簿全部表名；保持旧 4 元组解包兼容，`notice_items` 为附加属性 |
| `load_table(filename, data, sheet=None, header_row=1, timeout=None, limits=None, allow_empty=False, deadline=None, delimiter=None)` | 按扩展名读取 CSV/TSV/TXT/XLSX；`delimiter` 可指定 auto/tab/pipe/spaces/comma/semicolon（XLSX 不接受分隔符）；类型/大小/空文件/损坏/超限/单格超长均抛中文 `TableError`；默认仍拒绝只有表头的空数据行文件，`allow_empty=True` 时允许（插件 clean→inspect 链路使用）；`deadline` 可复用上层总超时 |
| `load_pasted_table(text, *, has_header=True, delimiter=None, timeout=None, limits=None, allow_empty=False, deadline=None)` | 读取剪贴板/粘贴文本：支持含表头与无表头（自动生成 `列1…列N`），自动识别 Tab/竖线（含 Markdown 表格对齐行）/多空格/逗号/分号，可手动指定分隔符 |
| `prepare_pasted_table(text, *, has_header=True, delimiter=None)` | 把粘贴文本规整成标准 CSV 字节 + 说明列表（界面复用；无表头时补列名） |
| `DELIMITER_LABELS` / `DELIMITER_CODES` / `resolve_delimiter` | 分隔符 code/中文标签与校验（非法值抛 `invalid_delimiter`） |
| `check_xlsx_uncompressed_size(data, limits=None)` | 解压体积预检，防压缩炸弹 |
| `xlsx_sheet_names(archive)` / `pick_xlsx_sheet(...)` / `scan_part(...)` / `scan_xlsx_sheet(...)` / `limit_reason(exc)` | XLSX 流式预检与选表 |
| `count_data_merges(archive, part, header_rows=1)` | 统计数据区合并单元格数量 |

## 4. 判定、清洗与列变换

| 名字 | 用途 |
| --- | --- |
| `MISSING_RULE` / `DUPLICATE_RULE` / `SPACE_ISSUE` / `FORMULA_ISSUE` | 判定口径唯一文案 |
| `CleanReport(df, steps, removed, notes)` | 清洗结果：数据、每步删行数、被删样例、说明（`notes` 汇总行规则与列变换的全部说明；`notice_items` 为结构化列表，与 `notes` 一一对应；`step_items` 为属性）；保持旧 4 元组解包兼容 |
| `find_missing(df)` / `missing_mask(df)` / `find_suspicious(df)` / `summarize(df)` | 检查空值、可疑格式、前后统计 |
| `clean_data(df, ...)` | 只按行规则清洗，返回 DataFrame |
| `clean_report(df, ...)` / `clean_table(df, options, ..., engine="pandas")` | 行清洗 + 列变换；`clean_table` 是入口层推荐用法。`engine` 是 v2.4.0 内部预览：默认 `pandas`，可选 `polars`；CLI/API/UI 不传 |
| `removed_sample_frame(removed, columns, ops)` | 给界面展示的被删样例：按列血缘只保留最终存活的列并改成最终列名，已删列的值不会带出（公开 API 的 `CleanResult.removed_sample` 走同一套血缘） |
| `make_sample_df()` | 虚构样例数据 |
| `CleanOptions` / `ColumnOps` | 唯一规则载体；默认空 = 不做任何清洗/列变换 |
| `apply_transforms(df, ops)` | 按「删列 → 转换 → 重命名 → 计算列 → 列顺序」应用列变换 |
| `convert_to_number(series)` / `convert_to_date(series)` / `numeric_series(series)` | 类型转换与数字解析（含长编号精度守卫） |
| `parse_names(text)` / `parse_pairs(text, example=...)` | 解析界面/CLI 的「每行一个」文本 |
| `safe_eval(expr, df)` | AST 白名单安全表达式求值 |

## 5. 导出

| 名字 | 用途 |
| --- | --- |
| `FORMULA_MODES` / `FORMULA_MODE_LABELS` | CSV 公式注入防护三模式及中文文案 |
| `NUMBER_MODES` / `NUMBER_MODE_LABELS` | XLSX 编号导出模式及中文文案 |
| `shield_csv_formulas(df, mode)` | 返回加防护前缀的副本 |
| `to_csv_bytes(df, neutralize_formulas=True)` | 导出 CSV 字节（UTF-8 BOM） |
| `to_xlsx_bytes(df, number_mode="text")` | 导出 XLSX 字节；超 Excel 上限抛中文 `TableError` |
| `numbers_where_possible(df)` | XLSX「尝试转数字」模式的转换 |
| `safe_stem` / `timestamped_name` / `unique_names` / `entry_name` / `build_zip` | 文件名清理、时间戳命名、ZIP 重名处理 |

## 6. 模板

| 名字 | 用途 |
| --- | --- |
| `TEMPLATE_TOOL` | 模板「工具」字段固定值 |
| `TEMPLATE_VERSION` | 旧「版本」字段值（保持 2，兼容既有模板） |
| `TEMPLATE_FORMAT_VERSION` / `LEGACY_TEMPLATE_VERSION` | 新 `template_version` 的当前值 1 / 旧模板 0 |
| `TemplateInfo` / `load_template(data)` | 模板元信息（工具、名称、保存时间、版本、规则、原始对象）与读取入口 |
| `build_template(rules, name="", now=None)` | 校验规则并生成模板对象；写入 `template_version: 1` |
| `dumps(template)` | 模板对象 → UTF-8 JSON 字节 |
| `loads(data)` | 读模板 → 规整后的规则字典（兼容旧模板与只有规则层的 JSON） |
| `normalize_rules(rules)` | 校验并规整规则 |
| `filter_for_columns(rules, columns)` | 剔除当前文件不存在的列，返回（规则, 中文说明） |
| `rules_to_rename_text` / `rules_to_computed_text` / `summarize_rules` | 规则 → 界面文本 / 一行摘要 |

模板格式版本规则见 `cleaning/templates.py` 与 README「规则模板」：

- 保存时写 `"template_version": 1`；
- 字段缺失 = 旧模板（版本 0），正常读入；
- 字段为大于 1 的整数或类型错误：中文 `TableError`，不崩溃、不猜测版本。

## 7. 批量

| 名字 | 用途 |
| --- | --- |
| `BatchJob(source, sheet, data, delimiter=None)` | 一项待处理数据：文件名、工作表名（CSV 为 None）、原始字节 |
| `BatchItem` / `BatchReport` | 单项结果 / 批次结果（ZIP 字节、逐项结果、成功数） |
| `run_batch(jobs, options, *, export_format="csv", number_mode="text", formula_mode="quote", timeout=None, limits=None, progress=None)` | 纯函数批量处理：逐项读取→清洗→导出→打包；单项失败不拖垮整批 |

## 8. 编程式与 HTTP 入口（v2.3.0 新增）

| 名字 | 用途 |
| --- | --- |
| `CleanResult` | 编程式清洗结果：来源文件名、建议输出名、文件字节、前后行数、步骤、说明、报告文本；新增 `step_items`（稳定 step key + 删行数）、`notice_items`/`load_notice_items`（结构化说明）、`removed_sample`（被删样例，最多 sample 行） |
| `InspectResult` | 只检查结果：行列、列名、空值、重复行、可疑格式、读取说明、报告文本；新增 `load_notice_items` |
| `clean_bytes(filename, data, options, ..., sheet=None, sample=0, allow_empty=False, engine="pandas", delimiter=None)` | 对内存中的文件字节执行一次完整清洗并导出；单个 `Deadline` 覆盖读取/清洗/导出全流程。`engine` 同上，默认 `pandas`；`sheet` 只对 XLSX 生效，`sample>0` 时 `removed_sample` 只保留最终仍存在的列（已删列不带出原值，改名用新列名），`allow_empty=True` 允许只有表头的输入，默认值保持旧行为；`delimiter` 只对 CSV/TXT/TSV 生效 |
| `inspect_bytes(filename, data, ..., sheet=None, allow_empty=False, delimiter=None)` | 只检查不清洗，返回结构化结果与中文报告；`sheet` 只对 XLSX 生效；`allow_empty=True` 允许只有表头的文件 |
| `Notice` / `STEP_KEYS` / `ISSUE_KEYS` | 结构化说明载体、行步骤中文标签到稳定 key 的映射、可疑格式中文标签到稳定 key 的映射；`conversion_failed` 的 `params` 不含原始单元格值（中文原文保持兼容），适配层警告脱敏 |

### 8.2 错误 code 与安全边界（v2.5.0+）

- `TableError.code` 新增：`cell_too_large`（单格超过 `MAX_CELL_CHARS`，读取/导出均明确报错不截断）、`header_too_large`（表头/新列名超长）、`export_too_large`（导出总量超 `MAX_EXPORT_BYTES`）、`duplicate_rename_target` / `duplicate_columns`（重命名产生重复列名时拒绝，避免导出崩溃）、`no_columns_after_clean`（删光所有列时拒绝）、`limit_row_span`（稀疏行号跨度）、`limit_expanded_bytes`（共享字符串引用展开字节）、`duplicate_sheet_names` / `limit_sheets`（重名工作表/工作表数上限）、`xlsx_aux_too_large`（sharedStrings/workbook/styles 元素/文本/字节预算）、`limit_decoded_bytes`（CSV 解码后 UTF-8 文本超上传上限）、`xlsx_illegal_character`（XLSX 导出遇到不可打印控制字符）、`csv_ragged_rows`（CSV 某条数据字段数多于表头，中文报错不静默丢列）、`template_too_deep`（模板 JSON 嵌套过深）、`invalid_column_ref` / `duplicate_cell_ref`（>3 字母列引用、同坐标/同行重复）、`computed_result_too_large`（计算列结果 >100 位）、`timeout`（总超时，含检查末端与导出）等；CSV 预检逐记录统计最大列数（宽行早停）；清理后按最终行列再次校验列数/单元格上限；导出预算按所有列实际字符串化 UTF-8 字节计，并支持重复列名。
- XLSX 预检覆盖无 `r` 属性单元格、稀疏行号跨度、单元格元素总数、单格长度与共享字符串引用展开字节；预检按选中表范围进行（自动选表优先有数据行的工作表，只有表头表仅作回退），未引用共享字符串/未选表的超长格不会拖死正常表。
| `render_report(result)` | 把 `CleanResult` / `InspectResult` 渲染成终端/Markdown 可读文本 |
| `options_from_rules(rules)` | 模板规则字典 → `CleanOptions` |

HTTP 入口不在 `__all__` 内，通过 `python -m api.http_api` 或 console script
`table-cleaner-api` 启动；接口说明见 `README.md` 的「API 雏形」章节。

### 8.1 引擎关键字（v2.4.0 内部预览）

- `engine` 是 `clean_table` / `clean_bytes` 的 keyword-only 参数，默认 `"pandas"`；
  默认值与显式 `"pandas"` 走 v2.3.0 的现行实现，不 import 引擎包、不依赖 Polars。
- 可选 `"polars"` 仅用于内部/测试预览；显式请求但环境未安装 Polars 时抛中文
  `TableError`，提示安装可选依赖，不会静默改用 pandas。
- 能力表或执行前预检判定必须回落的节点，整条流水线改走 pandas，计划描述标记
  `effective_engine=pandas`；`sample > 0` 统一回落 pandas 以保持样例与删除原因一致。
- `run_batch`、CLI、HTTP API、Streamlit 不新增引擎参数/字段；`cleaning.__all__` 不增删。
- 双引擎摘要、17 项能力状态与已知差异见 [`docs/ENGINE_ALIGNMENT.md`](docs/ENGINE_ALIGNMENT.md)；
  Pipeline DSL v1 见 [`docs/PIPELINE_DSL.md`](docs/PIPELINE_DSL.md)（内部模块，不进 `__all__`）。

## 9. HTTP API 雏形（无鉴权，仅本机/内网）

| 方法与路径 | 作用 |
| --- | --- |
| `POST /api/jobs` | 提交一次清洗；JSON 字段：`filename`（.csv/.tsv/.txt/.xlsx）、`content_base64`、可选 `delimiter`（auto/tab/pipe/spaces/comma/semicolon，仅文本文件）、`template`（模板对象）或 `rules`（规则对象）、`export_format`、`formula_mode`、`number_mode` |
| `GET /api/jobs/{id}/result` | 取清洗后的结果文件 |
| `GET /api/jobs/{id}/report` | 取中文清洗报告与步骤/说明（JSON） |

- 默认只监听 `127.0.0.1:8765`，**没有鉴权**，不要直接暴露到公网。
- 任务只存在进程内存，最多保留 20 个（FIFO），服务重启即丢；不做队列/持久化。
- 所有错误返回中文 JSON：`{"错误": "..."}`；请求体上限默认 32 MB（`TABLE_CLEANER_API_MAX_BODY_MB`）。
- 正文读取默认 5 秒超时（`TABLE_CLEANER_API_READ_TIMEOUT_SECONDS`）；半截正文/超时返回中文 400，不会挂住线程。
