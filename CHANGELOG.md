# 版本变更记录（CHANGELOG）

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。
版本号规则：修 bug 升末位（2.0.0 → 2.0.1），加功能升中位，不兼容改动升首位。

## [Unreleased] — 门前小件：剪贴板导入 + TXT/TSV 伪表格还原 + 渠道门准备

### 新增

- **剪贴板导入**：上传区新增「没有文件？粘贴表格文本」——从 Excel/WPS 复制区域粘贴，
  支持「含表头 / 无表头（自动生成 列1…列N）」两路；粘贴内容只在当前页面服务内存中处理。
- **TXT / TSV / 伪表格还原**：`.txt` / `.tsv` 文件与粘贴文本支持 Tab、竖线 `|`（去掉外层竖线、
  跳过 Markdown `---` 对齐行）、多空格（2 个及以上空白，单空格保留在单元格内）、逗号、分号；
  自动按列数一致性识别。
- **手动改分隔符入口**：文本来源显示「文本分隔符（自动识别不对时手动改）」下拉（自动/Tab/竖线/
  多空格/逗号/分号），作用于 CSV/TXT/TSV 与粘贴文本；XLSX 不接受分隔符参数（界面不发送，API 显式传非 auto 会报 invalid_delimiter）；切换分隔符会刷新解析与检查缓存。
- **入口贯通**：`load_table` 支持 `.txt/.tsv` 与 `delimiter`；新增 `load_pasted_table` /
  `prepare_pasted_table` / `DELIMITER_LABELS|CODES` / `resolve_delimiter`；`clean_bytes` /
  `inspect_bytes` / `BatchJob` / CLI `--delimiter` / HTTP API `delimiter` 同步支持。
- **渠道门准备**：新增 `docs/CHANNEL_GATE_PREP.md`（未启动、未公开发布）：前门小件清单、规划 §6
  门槛与待用户拍板项、GoatCounter 现状/度量口径缺口（只装落地页，Demo 无埋点）、启动前检查清单、
  按当前事实改写的渠道文案草稿（修正旧稿「不上传服务器」等错误表述）、真实脏表招募话术与记录模板。
- 测试：新增 `tests/test_prechannel_clipboard_text.py`（35 项：三类分隔样例集、Markdown 表格、含/无表头、手动分隔符、TXT/TSV 文件、CLI/API/UI，以及 Muse #32 的 P0/P1 资源与解析口径回归）；`.txt/.tsv` 从「不支持」变为支持，`.xls` 仍在读取前拒绝，Dify 插件仍只接受 `.csv/.xlsx`（兼容冻结线不变）。

## [Unreleased] — v2.5.1 S0b 安全债 + 隐私口径

### 新增 / 文档

- **隐私口径明确化（v3 局限 1）**：落地页、README、app 上传区一致写明在线 demo 运行在 **Streamlit Community Cloud**，
  数据经云端、纯内存不落盘；demo 定位试用，机密/敏感数据请本地运行；README 新增「本地运行」步骤；
  落地页加冷启动提示。`scripts/check_landing.py` 同步校验并修正过期 GoatCounter 断言（保持已启用配置不动）。
- **托管形态评估**：新增 `docs/HOSTING_ASSESSMENT.md`（Streamlit Cloud / 自建 VPS / 静态+本地优先 / WASM 比较与结论）。
- **S0b 分诊与去向**：新增 `docs/S0B_DISPOSITION.md`，逐条记录 backlog P1、Muse 复审 P2×7、全角公式矩阵通道与待核查清单去向。
- README 顶部测试数与徽章改为实测口径，补日期封闭白名单与模板救援说明。

### 修复

- **行规则缺失列说明进入 `notes`**：去重/删空指定不存在列不再只在 `notice_items` 里；`clean_table` 的 `notes`
  汇总行规则与列变换全部说明，app 未生效规则提示补去重/删空缺列。
- **批量保留读取警告**：`BatchItem.notes` 合并 `loaded.notes`（GBK/分隔符/表头行等不再丢弃）。
- **计算列收尾原生异常**：复数（如 `(-1)**0.5`）或对象结果统一转中文「没有生成」说明并跳过该列，不再裸抛 TypeError。
- **模板深嵌套 JSON**：`RecursionError` 转中文 `template_too_deep`。
- **Markdown 注入**：app 对动态列名/模板名/数据值/说明做 Markdown 转义，列名里的 `![x](...)` 不再渲染成图片/链接。
- **导出超时**：超时后不再提供未完成的下载文件（与 README 一致），提示拆小/调大超时重试。
- **删列样例泄漏（P1-8）**：新增 `cleaning.removed_sample_frame`，UI 被删样例只保留最终存活列并显示最终列名；
  底层 `CleanReport.removed` 保持原样兼容金标/API。
- **Muse 复审 P2**：批量签名按 `id(data)` 去重哈希；批量总量不再计入未使用的主文件；CSV 流式扫描每 1 MiB 检查
  超时；env 上传上限高于 20MB 时侧栏提示同步 `maxUploadSize`；补 XLSX 数字/字符串同名表头碰撞测试与
  `tests/test_v251_s0b.py`（不依赖 Streamlit 的核心回归）。
- **Prism S0b 复核 P2×9（L1/L2/L4/L6）**：CSV 宽度预扫也检查 deadline；Markdown 转义补 `. : /`
  阻断 GFM autolink；工作表 spinner 转义；报告标题改「## 处理提示」并更新 API 契约；日期白名单
  要求同一分隔符（拒绝 `2024-05/01`）；Polars 引擎补齐缺失列说明；空被删样例也按血缘过滤；
  README/USER_GUIDE 在线 Demo 与微工具清单口径统一。

## [Unreleased] — v2.5.1 止血（S0a）

### 修复

- **CI**：`tests/test_dify_plugin.py` 的依赖断言同步到 `dify_plugin>=0.11.2,<0.12` 与
  `openpyxl>=3.1.5,<4`（原断言过期导致 Python 3.12 唯一失败）。
- **公网 demo 资源面（backlog P0-2/P0-3）**：侧栏五项上限加硬顶（上传 20 MB、行 1,000,000、
  列 2,000、单元格 4,000,000、XLSX 解压 400 MB），超时侧栏下限 1 秒、上限 300 秒
  （部署默认 0 不限时除外）；`.streamlit/config.toml` 设 `server.maxUploadSize = 20`；
  批量一次最多 20 项、总大小 30 MB，校验发生在 `getvalue()` 拷贝前。部署环境变量默认值
  高于硬顶时以部署默认值为上限。
- **P1 静默数据错位四件**：
  - CSV 首行多字段不再被当成索引吞列：解析前按表头列数检查数据行字段数，
    `a,b\n1,2,3` 给中文 `csv_ragged_rows` 报错；`read_csv` 显式 `index_col=False`。
    带标题行的 CSV 在默认表头行 1 下现在会中文报错并提示把表头行改到真正表头所在行
    （此前会静默读成 1 列错位数据）；对应 UI 测试已按新契约更新。
  - 转日期只认带完整年月日的文本（`2024-05-01`、`2024/5/1`、`2024.5.1`、`20240501` 及带时间/时区）：
    `-5`、`00123`、`13:00` 不再被静默解释成公元前 5 年、公元 123 年或今天，保留原文并计入未转换提示。
  - 批量结果签名加入每个文件内容的 sha256，同名同大小换文件会让旧 ZIP 失效。
  - XLSX 数字/日期表头强制转成字符串（整日日期统一为 `YYYY-MM-DD`），并可被后续按列名
    的规则正常命中。
- **PR #28 salvage**：落地页之外的完成态导流卡（`app.py`）与 `ANALYTICS.md` 承接；`docs/index.html`
  保留现行落地页与 GoatCounter 配置。`ANALYTICS.md` 按实情说明统计只在落地页、落地页 → Streamlit
  Demo 的 UTM 当前无法归因（L6-2 复审修正）。
- **文档**：README 同步侧栏硬顶、批量总量、`maxUploadSize` 与转日期识别范围（含 `2024.5.1` /
  `20240501`）；测试数等易漂移数字改为以实跑为准。
- **多棱镜 v2 复审修复（见 `review/` 账本）**：CSV 形状/参差预检改为不物化字段的流式计数
  （不受 `csv.field_size_limit` 影响，空行/纯空白行按 pandas 跳过，避免误拒合法 CSV）；
  XLSX 混合整数/小数表头把整数值还原为 `2024` 而非 `2024.0`；侧栏硬顶说明随部署 env 默认值
  动态显示、超时标签只在部署默认 0 时写「0 = 不限」。

## [Unreleased] — M1 Dify 插件

### 新增

- **Dify 插件骨架（`dify-plugin/`）**：Tool 插件 `table_cleaner`，提供 `inspect_table` 与
  `clean_table` 两个工具；英文主文案、`PRIVACY.md`、`readme/README_zh_Hans.md`、`_assets/icon.svg`；
  运行依赖仅 `dify_plugin`、`pandas`、`openpyxl`。Phase M1 本地验证，不提交 Marketplace。
- **核心最小向后兼容扩展**：
  - `clean_bytes` 新增可选 `sheet`、`sample`；`inspect_bytes` 新增可选 `sheet`；默认行为不变。
  - 新增 `Notice`、`STEP_KEYS`、`ISSUE_KEYS`；`CleanResult` / `InspectResult` / `CleanReport` /
    `LoadedTable` 新增结构化字段（`step_items`、`notice_items`、`load_notice_items`、`removed_sample`）。
  - `TableError` 新增可选 `code` / `params`，中文原文与旧构造方式不变；插件据此输出英文错误与警告。
- **核心同步脚本**：`scripts/sync_dify_plugin_core.py` 只复制 `cleaning/` 运行时文件到
  `dify-plugin/cleaning/`，`--check` 校验一致性；生成物不入库。
- **测试**：新增 `tests/test_dify_plugin.py` 与 `tests/test_dify_plugin_core.py`，覆盖两工具成功/错误路径、
  英文文案、假文件、虚构 CSV/XLSX（GBK、空/重复表头、合并单元格、千分位、公式开头、多工作表、超限、坏文件）；
  同步修复 `tests/test_v250_release.py` 与当前 README 结构不一致的既有断言。
- **已知限制**：M2 真实 Dify 环境端到端、`minimum_dify_version`、`create_blob_message` meta 行为与
  `network.domains` 未在真实 Dify 验证；M4 公开提交前需用户确认插件名/账号/联系方式与对外口径。

### 修复（PR #26 多棱镜审查阻塞项）

- 列名列表参数不再删除全角 `＝`（`drop_columns="a＝b"` 只精确匹配列名；匹配不上给警告）；
  改名对含全角 `＝` 的列名也支持用 ASCII `=` 分隔。
- 重命名产生重复目标列名（`a=x, b=x`）时抛 `duplicate_rename_target` 明确报错，不再导出重复列/XLSX 崩溃。
- 脱敏：`removed_sample` 只保留最终仍存在的列（已删列不带出原值，改名映射为新列名）；转换失败警告不再带原值样例。
- XLSX 预检改用流式 XML 扫描：无 `r` 属性单元格按同行顺序计列，覆盖 `sharedStrings.xml` 与内联文本；新增单格字符上限 `MAX_CELL_CHARS`（默认 32767，环境变量可调），超限读取与 XLSX 导出均明确报错不截断。
- 删光所有列抛 `no_columns_after_clean`；清洗后剩 0 行输出仅表头文件并在报告中警告，`allow_empty=True` 让 `clean→inspect` 链路可继续读入表头文件（核心默认行为不变）。
- 限额/超时：插件用上传元数据 `size` 在下载前预检 10 MB；`clean_bytes` 用单个 `Deadline` 覆盖读取/清洗/导出；插件新增 `header_row` 上界 10000 与规则总条数 500 上限。
- 兼容与文档：`LoadedTable` / `CleanReport` 改为保持旧 4 元组解包的 tuple 子类（`notice_items` 为附加属性）；同步脚本清理目标前校验符号链接/文件类型/目录名；API.md、README、PRIVACY、工具 YAML 限额同步更新。

### 修复（PR #26 全套复审阻塞项）

- `removed_sample` 改为按列血缘追踪：删 `secret` 后再计算/改名出同名 `secret` 不会把已删列原值带进报告或 JSON。
- 自动选表：有数据行的工作表优先，找不到才回退只有表头的工作表；`allow_empty` 不再让第一张表头表遮住后面的数据表。
- 表头/新列名超长（> `MAX_CELL_CHARS`）在读取、改名、计算列和导出时明确报 `header_too_large`，不再被 XLSX 静默截断。
- XLSX 预检按选中表范围执行：未选表的超长格/未引用 sharedString 不再让正常表打不开；跳过语义保留。
- 预检资源模型：新增行号跨度（`limit_row_span`）、单元格元素总数（`limit_cells`，含同坐标重复）、共享字符串引用展开字节（`limit_expanded_bytes`，默认 32MB）与导出总字节预算（`export_too_large`，默认 50MB）。
- 插件规则条数上限在解析时逐条生效（不再先 O(n²) 解析 2000+ 条再拒绝）；`parse_names` 保留列名中的全角 `＝`；`parse_pairs` 与插件一致优先 ASCII `=`；报告 Markdown 转义、JSON 保持结构化；`formula_mode=off` 不向 LLM/工具参数开放。
- sync 脚本拒绝 source 内部目标与父链含符号链接；`LoadedTable` / `CleanReport` 补齐 `_fields` / `_asdict` / `_replace` / `_make` 并保持 pickle/解包兼容；文档同步。

### 修复（PR #26 第十轮复审：预算外物化时机与副本叠加）

- CSV 引号状态机与 stdlib `csv.reader` 语义对齐（引号只在字段起始生效、`""` 转义、多行引号字段、字段中杂散引号按字面），流式字段超限在 `csv.reader`/pandas 之前早停；新增引号/转义/多行/分隔符/CRLF 用例。
- 报告预算前置：新增不物化 JSON 的 UTF-8/转义字节估算器，`inspect_table`/`clean_table` 在渲染文本与 `json.dumps` 之前拦截控制字符表头造成的 JSON 放大（`report_too_large`）；保留精确边界测试。
- GBK/GB18030 编码放大与类型转换副本链：CSV 改为单次严格解码并复用文本预检，新增解码后 UTF-8 文本预算 `<= upload limit`（`limit_decoded_bytes`）；最坏 GBK + to_number 副本场景校准 RSS < 256 MiB（约 220 MB）。
- 三个缺失英文渲染的 Notice code 补齐（`computed_all_empty`、`rename_duplicate_source`、`xlsx_active_content_stripped`），并覆盖全部 core Notice code；表头空白去除新增 `headers_trimmed` 警告（不再误报为重复列名）。
- 文档预算数字与实现对齐：选中工作表与 styles 分开写清（core 工作表 6,505,000 元素 vs styles 辅助上限 100,000 元素；plugin 工作表/styles 均 75,000 元素），共享串文本 <= min(20 MB, upload)，CSV 解码预算；文档测试直接断言实现常量计算出的真实数字。
- 真正删除死代码 `_scan_aux_part` 与 `_SafeStream.tag_len`，CHANGELOG 声明与代码一致。
- 次要：XLSX 导出捕获 `IllegalCharacterError` 转为 `xlsx_illegal_character`；自动选表在部分表超限、其余仅表头/为空时给出准确文案；宏表/对话框表（`xl/macrosheets/*`、`xl/dialogsheets/*`）净化时剥离并提示 `xlsx_active_content_stripped`；补 L5 二十处精确性回归测试。

### 架构（PR #26 第八/九轮复审：净化 zip 管线与预算外维度）

- 预检后重建只含白名单部件的内存净化 zip 再交给 openpyxl/pandas：`[Content_Types].xml`、`_rels/.rels`、最小 `xl/workbook.xml`、最小 workbook rels、选中工作表（仅保留 sheetData 值与 mergeCells；共享串按需转 inlineStr、inline 富文本展平、公式剥离保留缓存值、保留样式索引）、可选 `xl/styles.xml`、保留 date1904。
- 未读部件不解析/不进入 pandas：`[Content_Types].xml`、docProps、chartsheets、drawings、charts、批注、透视表、外部超链接、threadedComments、slicerCache、richData、theme、未引用 sharedStrings、未选工作表；共享串懒解析，88 万未引用条目完全不读。
- VBA 宏（vbaProject）、ActiveX、ctrlProps、嵌入 OLE 部件在净化时剥离并提示 `xlsx_active_content_stripped`，公开口径写入 README/PRIVACY/zh/YAML。
- 加载前预算：选中表/styles 各自受缩放 XML 预算（插件 75,000 元素 / 110,000 属性 / 20 MB 文本）；清单/workbook rels 100,000 元素且各 8 MB；被引用 sharedStrings 160,000 元素（全局 500,000）；共享串/内联文本展开 <= min(32 MB, 上传上限)；XML 标签（含 xmlns URI）单标签 <= 4,096 字节，标签名/属性值字节计入预算；CSV 宽行流式数字段超限早停；超限在加载前拦截，不进入 pandas/openpyxl。
- 超时为 30 秒协作式软上限；256 MB 进程内存为校准目标；文档明确 Core 默认、Plugin 覆盖、派生 XML 预算三套口径；计算列全空结果新增 `computed_all_empty` 警告；修复 `quote_bytes` 语义、zwsp 幂等、旧 `TABLE_CLEANER_MAX_MANIFEST_KB` 环境变量兼容；删除旧预检/共享串死代码。
- 新增 `tests/test_review8_fixes_core.py`、`tests/test_review9_fixes_core.py` 与 `scripts/mutation_check.py` + `scripts/mutation_manifest.json`（可复现变异清单）；RSS 校准改为共享串顶格场景子进程 `/proc/self/status VmHWM`（约 216 MiB < 256 MiB）。

## [2.5.0] — 2026-11-21

> 交互与发现性版本：**清洗语义、默认值、上限、公共 API、引擎与 DSL 均未变**，CLI / HTTP API /
> Streamlit 的默认入口行为与 v2.4.0 一致；本版只改界面交互、测试、依赖升级（W5）与发布流程。
> 本 PR 不打 tag、不发布：tag 与正式发布由人工在合并后确认。

### 新增

- **缓存与计算反馈（W1）**：解析/检查/清洗结果按文件指纹与规则缓存，规则未变时显示
  「已复用本次会话的计算结果（规则未变）」；计算、换表与导出都有 spinner，超过 10 万行保留
  分块进度条。导出区改为 `st.fragment`，生成下载、切换防护/编号模式不再整页重跑。
  50k×12 的 warm 交互中位数约 **0.19 s**（v2.4.0 基线 0.827 s）。
- **模板入口与场景预设（W2）**：第 1 步概览后新增「套用最近模板」入口，一键还原规则并提示
  当前文件缺少的列（这些规则会被跳过）；第 3 步按列名匹配最多两条场景预设提示，只提示、
  不自动勾选；删行数 >0 时显示提示条与「查看被删样例（前 5 行）」按钮。
- **未生效汇总、上限入口与转换预览（W3）**：导出前汇总「以下规则本次没有生效」；
  上传区公布当前上限并指向左侧「高级设置」，命中上限的错误一并给出该入口；
  第 4 步新增「转换预览（只预览，不改结果）」，显示前 5 个非空值与整列保留原文数量。

### 变更

- **覆盖率与 mypy 门禁（W4）**：CI 的 pytest job 改用 `coverage run`，分别公布 `cleaning/`
  与 `app.py` 两个覆盖率（只公布，不设 `fail_under`）；新增独立 `mypy` job，
  存量 EX-001~EX-004 已清零，mypy 0 错误成为硬门禁。
- **依赖（W5，独立 PR）**：`streamlit==1.67.0` + `pillow>=13.0.0,<14`。pillow 只经 Streamlit
  传递、仓库无直接 import；升级后此前 pillow 12.3.0 的 **42 条**漏洞命中降为 **0 条**
  （W5 验收时以更新后的漏洞库复扫口径；规划期口径为 39 条）。
- **版本号**：`pyproject.toml`、`cleaning.__version__`、README、USER_GUIDE、API.md 统一升到
  **2.5.0**；README / USER_GUIDE / FAQ 补齐本版新交互，TEST_REPORT 追加发布口径。
- **测试**：v2.4.0 基线 557 项，新增 W1 42 项、W2 17 项、W3 54 项（W2+W3 合计 71 项；
  W0 为选择器加固、未新增用例），累计 **670** 项；本批另加 4 项发布验收，合计 **674** 项。

### 测试与质量基线（2026-11-21 实跑）

- `python -m pytest -q -rs`：**674 passed，0 skipped**（包含 `tests/test_v250_golden.py` 金标）。
- `coverage report --include='cleaning/*'`：**96%**；`coverage report --include='app.py'`：**94%**
  （两个口径分开统计，不设 `fail_under`，不与历史 94%/95% 合成一个数）。
- `mypy`：**Success: no issues found in 22 source files**（0 错误）。
- `ruff format --check .` 与 `ruff check .`：全绿。
- 50k×12 交互：warm 中位数 **0.19 s**（W4 实测；W6 在 streamlit 1.67 复测 0.21 s，
  均 ≤1.0 s 门槛），冷上传 + 首次渲染 **0.94 s**（≤2.0 s 门槛）；
  CSV / XLSX / CleanReport 金标与 v2.4.0 一致。完整明细见 `TEST_REPORT.md`。

### 已知限制与未完成项

- **在线 Demo 未建**：本版不部署、不编造链接，仍用本地 `streamlit run app.py` 或 CLI/API 试用。
- **手机真机人工验收未做**：容器内无真机，只有 AppTest 与无头浏览器证据；不当作已通过项。
- **P2 只读计划预览未决**：运行前计划预览不在本版范围，留待后续版本评审。
- **CLI / HTTP API 仍是预览版**：参数兼容承诺自 v3.0 起算；HTTP API 无鉴权，只适合本机/可信内网。
- **Python 3.11 本地未实跑**：本机只有 3.12，由 CI 的 3.11/3.12 矩阵覆盖。
- **未执行**：pip-audit CI 门禁、真实浏览器人工点击、多用户并发与 500 万行场景。
- **tag 未打**：本 PR 只准备版本与文档，不创建 tag、不发布。

## [2.4.0] — 2026-11-07

> 入口兼容与发布准备（W5）：**默认引擎仍是 pandas**，清洗语义、默认值、上限、公共 API、
> CLI / HTTP API / Streamlit 默认行为与 v2.3.0 一致。Polars 只作为**内部预览**接入，
> 不进入任何默认入口；本 PR 不打 tag、不发布，tag 与正式发布由人工在 CP3 通过后另行确认。

### 新增

- **双引擎预埋**：新增 `cleaning/engine/` 引擎协议、17 项能力注册表、pandas 参考实现、
  Polars 预览实现与已知差异登记表；核心结构算子 6/6 对齐，Polars 独立承担率 86.2%，
  9 个流水线节点中有整节点回落路径的只有 3/9（R5 / R6 / R8）。
- **入口关键字（内部预览）**：`clean_table` / `clean_bytes` 新增 keyword-only
  `engine="pandas"`。默认值与显式 `"pandas"` 直通 v2.3.0 的 pandas 实现，不 import
  引擎包；显式 `"polars"` 才惰性加载可选依赖。未安装 Polars 时抛中文 `TableError`，
  不静默回落。`run_batch`、CLI、HTTP API、Streamlit 不暴露该参数。
- **Pipeline DSL v1**：内部模块 `cleaning/pipeline.py` 提供严格三层校验、旧模板迁移、
  编译为 `CleanOptions`、只读计划描述；不进入 `cleaning.__all__`，CLI / API / 界面不读取。
- **专题文档**：新增 `docs/ENGINE_ALIGNMENT.md`（17 项能力、Polars 独立承担/回落原因、
  已知差异摘要、回退演练、P1 benchmark 指针）与 `docs/PIPELINE_DSL.md`（字段、节点、顺序、
  版本、迁移、中文错误与示例）；文档表格由测试与注册表/DSL 合同逐项核对。
- **回退演练**：用子进程模拟未安装 Polars，验证默认公共 API、CLI、批量完整可用；
  显式请求 Polars 给中文错误。步骤与结果写入引擎对齐文档并有自动化测试。
- **benchmark P1**：`benchmarks/worker.py` 支持 `--engine`，`benchmarks/run.py` 支持
  `--engines`；新增 `benchmarks/verify_engines.py` 在真实小/中/大三档数据上比较
  pandas / Polars 的帧、报告字段与 CSV 字节。只记录、不设性能门禁。
- **测试**：新增 58 组双引擎对齐用例（W3）、17 项注册表合同、DSL 校验/迁移/计划、
  入口兼容与默认回归、文档一致性、未装 Polars 回退演练与双引擎真实字节校验。

### 变更

- **版本号**：`pyproject.toml`、`cleaning.__version__`、README、USER_GUIDE、API.md
  统一升到 **2.4.0**。
- **API.md**：补充 `engine` keyword-only 内部预览的入参/默认值/错误说明，并链接两份专题文档。
- **CI**：Ruff job 从警告模式切换为门禁（v2.2.0 / v2.3.0 连续两个版本全绿且
  `per-file-ignores` 为 0，满足 `ENGINEERING_STANDARDS.md` 第 2.2 / 14.1 节的切换条件）；
  pytest 3.11 / 3.12 矩阵与 `requirements-dev.txt` 不变。
- **README / USER_GUIDE / 已知限制**：补 v2.4.0 改动、Polars 内部预览限制与双引擎文档入口。

### 已知差异与回落清单（摘要）

共 10 条登记（9 条回落、1 条已对齐），无「待定 / 未知」项，无 `accepted_difference`。
完整权威表见 `cleaning/engine/known_differences.py` 与 `docs/ENGINE_ALIGNMENT.md`：

- **R5 转数字**（KD-0001 ~ KD-0004）：货币符号/百分号、超过 15 位有效数字的长编号、
  溢出、混合列边界整条流水线回落 pandas；
- **R6 转日期**（KD-0005 ~ KD-0006）：混合格式、混时区不猜格式，整条流水线回落 pandas；
- **R8 计算列**（KD-0007）：`//`、`%`、`**` 边界与常量幂守卫回落；
- **引擎级**（KD-0009 / KD-0011）：`sample > 0`、混合 object 列、带时区 datetime
  等无法无损映射的 dtype 预检回落；
- **已对齐**（KD-0010）：Polars 执行后按原 dtype 回填 pandas，L1/L2/L3 一致，
  仅内部 null/NaN 表示不同且不可见。

**回退原则**：默认路径隔离、计划期整条流水线回落、运行期异常按用户错误处理、
不做静默重跑；`sample > 0` 统一回落 pandas 以保证样例与删除原因一致。

### 明确未做（本版不承诺）

- 不做 lazy / streaming；
- 不做行级血缘；
- 不做性能目标（不承诺 500 万行、不承诺内存下降 60%）；P1 benchmark 只作信息性记录；
- 不把 Polars 暴露为 CLI / HTTP API / UI 选项，不新增公共导出；
- 本轮不打 tag、不发布；pillow 既有漏洞按单独评审处理，不在本 PR。

### 测试与质量基线（2026-11-07 实跑）

- `python -m pytest -q -rs`：**557 passed，0 skipped**。
- `python -m pytest --collect-only -q`：**557 tests collected**。
- `ruff format --check .` 通过；`ruff check .`：`All checks passed!`。
- `mypy`（`cleaning/` + `api/`，非严格）：**Found 4 errors in 1 file**，仍是
  EX-001 ~ EX-004 的存量 `transform.py` 错误，本版 0 新增。
- `coverage report --include='cleaning/*'`：**95%**（3131 statements / 142 missed，目标 ≥94%）；
  新增引擎/DSL 模块 95%–100%。
- 双引擎真实数据校验：`benchmarks/verify_engines.py` 在真实小（1 万）/中（10 万）/大（50 万）三档数据上比较，pandas 与 Polars 的 DataFrame、steps、notes、removed 与 CSV 字节完全一致；三档标准流水线均按登记表在 R5 / R6 / R8 边界整条回落 pandas（实际引擎 pandas，无静默切换）。
- P1 benchmark（信息性，3 次中位数，见 `benchmarks/ENGINE_BENCHMARK.md`）：
  pandas 小 **0.290 s** / 中 **2.446 s** / 大 **11.755 s**；Polars 小 **0.580 s** /
  中 **2.729 s** / 大 **12.821 s**。pandas 相对 v2.3.0 基线（0.281 / 2.408 / 11.826 s）为
  +3.2% / +1.6% / -0.6%，均未超过 10% 回退门禁；Polars 数字包含转换开销，只作信息性记录。
- 回退演练：未安装 Polars 时默认公共 API / CLI / 批量完整可用；显式 `engine="polars"`
  抛中文 `TableError`，已验证不静默回落。

### 已知限制与未完成项

- **Polars 是内部预览**：不进入 CLI / HTTP API / Streamlit / 批量；已知差异见上表与
  `docs/ENGINE_ALIGNMENT.md`，v3.0 前重新评审。
- **未设性能门禁**：Polars 结果包含 pandas↔Polars 转换开销，不能解释为 v3.0 性能；
  大档在 8 GB 环境下可能吃紧。
- **未做 lazy / streaming、行级血缘**：留 v3.0。
- **未发布**：v2.4.0 tag 与正式发布由人工在本 PR 合并后确认；本 PR 只做发布准备。
- **pip-audit 未接入 CI**：规范列为目标，本版未加 workflow 依赖审计门禁。实现期临时运行
  `pip-audit -r requirements-dev.txt`：48 个依赖中只有既有 `pillow 12.3.0` 命中 39 条
  漏洞（13.0.0 修复）；按 issue 范围「pillow 既有漏洞处理单独评审，不在本 PR」，本版未升级、
  未把它写成已解决；新增的 `polars` / `jsonschema` 未命中漏洞。
- **Python 3.11 本地未实跑**：本机只有 3.12；CI 矩阵覆盖 3.11。
- **mypy 仍有 4 条存量错误**：未通过改逻辑或 `Any` 压掉，属 EX-001 ~ EX-004 棘轮还债项。

## [2.3.0] — 2026-11-07

> 只变形态，不动清洗语义：把 v3 路线图「v2.2 过渡版」里 v2.2.0 未完成的 CLI、API 雏形、
> benchmark 基线、模板 `template_version`、limits 配置对象、batch 纯函数化补齐。
> 现有 214 项测试全部保留并通过，新增 92 项，总数 306。

### 新增

- **CLI 预览版**：新增 `table-cleaner` console script 与 `cleaning/cli.py`，含 `clean` / `inspect` /
  `template` / `batch` 四个子命令；退出码 0 成功、1 输入/数据错误、2 参数用法错误、3 内部错误；
  错误统一中文提示，不打印英文堆栈。参数兼容承诺自 v3.0 起算。
- **API 雏形**：新增 `cleaning/service.py` 编程式入口（`clean_bytes` / `inspect_bytes` /
  `options_from_rules` / `render_report`）与 `api/http_api.py` 标准库本地 HTTP 服务
  （`table-cleaner-api`），只做提交清洗、取结果、取报告三件事；无账号、权限、任务队列与持久化。
- **benchmark 套件**：新增 `benchmarks/`（固定随机种子生成脚本、标准流水线 worker、运行器、
  `BASELINE.md`），小 1 万 / 中 10 万 / 大 50 万三档，每项跑 3 次取中位数，记录端到端、读取、
  清洗、导出耗时与进程内存峰值；本版只建基线，不设提升目标。
- **模板格式版本**：模板保存时写入整数 `"template_version": 1`；新增 `load_template` /
  `TemplateInfo` / `TEMPLATE_FORMAT_VERSION` / `LEGACY_TEMPLATE_VERSION`；字段缺失按旧模板
  （版本 0）读入，更高版本给中文提示但不崩溃。
- **公共 API 清单**：新增 `API.md`，明确 `cleaning.__all__` 内公共名字、用途与入参出参；
  新增 `CleanResult` / `InspectResult` 等公共类型。
- **测试**：新增 `tests/test_v23_*.py` 共 92 项，覆盖 CLI 四子命令与坏文件退出码、HTTP API 三件事、
  limits 配置对象、template_version 兼容与逐单元格一致、batch 纯函数边界、公共 API 边界、
  benchmark 冒烟。

### 变更

- **`cleaning/limits.py`**：`Limits` 从只含 5 个字段的 NamedTuple 扩为统一配置对象，
  增加 `timeout_seconds` / `chunk_rows` / `chunk_threshold_rows` 与 `with_overrides()`、`from_env()`；
  前 5 个字段顺序不变，旧 `_replace()` 与 `current_limits()` 用法兼容。默认值与 v2.2.0 逐项一致：
  10 MB / 500,000 行 / 1,000 列 / 2,000,000 单元格 / XLSX 200 MB / 超时 60 秒；环境变量覆盖名不变。
- **`cleaning/batch.py`**：抽取 `_process_job` 纯函数，`run_batch` 只接收纯数据入参；
  行为与现有批量测试一致，不感知 Streamlit 会话。
- **`cleaning/templates.py`**：新增版本识别路径；旧「版本」字段（2）保持不动，新 `template_version`
  单独表示模板格式版本（1）。
- **`app.py`**：确认只通过 `cleaning/__init__.py` 的公共导出调用，不直接 import `cleaning.io` /
  `transform` / `export` 等内部模块；新增自动化边界测试防止回退。
- **版本号**：`pyproject.toml`、`cleaning.__version__`、README、USER_GUIDE 统一升到 **2.3.0**；
  `app.py` 页面版本读 `cleaning.__version__` 自动跟随。
- **`pyproject.toml`**：新增 console scripts `table-cleaner = "cleaning.cli:main"`、
  `table-cleaner-api = "api.http_api:main"`。
- **文档**：README 增加 v2.3.0 改动、CLI、API 雏形、benchmark 与已知限制；
  USER_GUIDE 增加 CLI 简要说明；新增 `API.md`。

### 修复

- **HTTP API 半截请求挂起**：`api/http_api.py` 的 `_read_payload` 原用阻塞式 `read(length)` 且无超时，客户端声明
  `Content-Length` 却不发够正文时 handler 线程会一直挂住、永远不回 400。现改为带读取超时的
  分块读取，正文不完整/超时返回中文 400「请求体不完整或读取超时」，并补「坏请求不阻塞后续
  正常请求」的并发回归用例。
- `CleanResult` 区分来源文件名（`source`）与建议输出文件名（`filename`），避免报告把建议输出名
  误标成输入文件。
- benchmark worker 读不到数据集时补中文错误（原会抛 `FileNotFoundError`）。
- 本版无语义修复项；未改任何清洗判定规则、默认值或导出行为。

### 测试与质量基线（2026-11-07 实跑）

- `python -m pytest -q -rs`：**306 passed，0 skipped**（全量跑两遍，结果一致；第二遍结果见交付报告）。
- `python -m pytest --collect-only -q`：**306 tests collected**。
- `ruff format --check .`：通过；`ruff check .`：`All checks passed!`。
- `mypy`（`cleaning/` + `api/`，非严格）：`Found 4 errors in 1 file (checked 14 source files)`，
  仍是 EX-001~EX-004 的存量 transform.py 错误，本版未新增。
- `coverage report --include='cleaning/*'`：**94%**（1595 statements / 99 missed），
  高于 v2.2.0 的 93% 基线；本版只公布，CI 不设覆盖率门禁。
- CLI 实跑：`clean`（模板 + 报告）、`inspect`（双表 XLSX）、`template --check`、
  `batch`（samples 目录）均退出 0；坏文件/坏模板/缺参数分别退出 1/1/2，只输出中文提示。
- API 实跑：`POST /api/jobs` 返回 201，`GET .../result` 返回 CSV，`GET .../report` 返回中文报告；
  结果与公共 API `clean_bytes` 逐字节一致；半截正文请求在读取超时后返回中文 400，不挂住线程。
- benchmark 首版基线（median）：小档端到端 **0.281 s** / 峰值 **133.2 MB**；
  中档 **2.408 s** / **212.6 MB**；大档 **11.826 s** / **532.7 MB**。
  环境：Python 3.12.3、pandas 3.1.1、numpy 2.5.4、openpyxl 3.1.5、Linux、4 核 / 7934 MB。

### 已知限制与未完成项

- **CLI 是预览版**：参数兼容承诺自 v3.0 起算，v2.3.0 期间可能调整；调整会记入本文件。
- **HTTP API 没有鉴权**：默认只监听 127.0.0.1，仅供本机/可信内网；任务只存内存、最多 20 个，
  服务重启即丢；不做账号、权限、队列、并发调度和结果持久化。不要直接暴露公网。
- **在线 Demo 未提供**：本版没有可用的托管环境，未部署、未编造链接；只能用本地 Streamlit / CLI / API。
- **真机/手机浏览器人工验收未执行**：容器读屏、截图与端口可达性限制，未写「通过」，
  也未用桌面端自动化测试替代；清单见 README/USER_GUIDE。
- **干净环境 `pip install .` 未完整执行**：本机无网络，构建隔离所需的 `setuptools` 无法从 PyPI 拉取；
  已在现有 `.venv` 用 `--no-build-isolation` 完成 editable 安装并验证 console script 可用，
  未把它写成「干净环境安装通过」。
- **Python 3.11 本地未实跑**：本机只有 3.12；CI 配置覆盖 3.11，本地实测记为「未执行」。
- **mypy 仍有 4 条存量错误**：未通过改逻辑或 `Any` 压掉，属 EX-001~EX-004 棘轮还债项。
- **coverage 只公布不设门禁**：本版实测 `cleaning/` 行覆盖率 **94%**（1595 statements / 99 missed），高于 v2.2.0 的 93% 基线；CI 仍不按覆盖率拦截。
- **pip-audit 未接入 CI**：规范列为目标，本版未安装、未加入 workflow。
- **benchmark 只有单机首版基线**：v2.0.1 / v2.2.0 没有 benchmark 套件，历史列无法补测，标「未执行」；
  本版不设 10% 回退门禁，跨机器只比相对值。
- **未 push**：tag `v2.3.0` 打在本地最终提交上，推送由需求方验收后执行。

## [2.2.0] — 2026-11-06

> 只变形态，不动清洗语义：把工程规范、打包、静态检查、类型检查、覆盖率测量、
> CI 矩阵、许可证与 PR 流程补齐。清洗行为、判定规则、公共 API 导出均未改变。

### 新增

- **`ENGINEERING_STANDARDS.md`**：常设《工程标准与细节要求》，14 节正文 + 40 条细节总清单；
  每条标准五要素齐全（编号/级别/条文/检查方法/违反后果），含豁免登记表、规范变更记录、
  棘轮还债节奏、6 类改动的边缘清单与 M1–M4 落地安排。
- **`pyproject.toml`**：`name = "table-cleaner"`、`version = "2.2.0"`、Python `>=3.11`；
  setuptools 构建配置使 `pip install .` 可安装 `cleaning` 包；同时写入 Ruff（format + check）、
  mypy（非严格）、coverage 配置。公共 API 仍以 `cleaning/__init__.py` 的 `__all__` 为唯一清单。
- **Ruff 0.17.4**：全仓 `ruff format` 与 `ruff check --fix`，只做格式化与导入排序，无语义变更；
  `ruff format --check .` 与 `ruff check .` 均通过，无 `per-file-ignores`。
- **mypy 2.4.1**：对 `cleaning/` 启用非严格检查（`ignore_missing_imports`、
  `follow_imports = "silent"` 等），基线错误 **4 条**，全部在 `cleaning/transform.py`，
  登记为棘轮还债项（未改逻辑换通过）。
- **coverage 7.17.2**：实测 `cleaning/` 行覆盖率 **93%**（1178→格式化后 1183 statements，83 missed），
  仅测量公布，本版不设门禁。
- **`.github/pull_request_template.md`**：按 ENGINEERING_STANDARDS 第 11 节写 7 组自检清单
  （改动归类、边缘清单、回归测试与旧代码失败验证、文档同步、benchmark 影响、豁免登记、CHANGELOG）。
- **`.github/workflows/tests.yml`**：测试矩阵扩到 Python **3.11 + 3.12**（测试 job 仍是门禁）；
  新增 Ruff 检查 job，`continue-on-error: true` 警告期运行，注释写明切换条件。
- **`LICENSE`**：MIT，`Copyright (c) 2026 ka-ggg`。
- `requirements-dev.txt` 补 `ruff==0.17.4`、`mypy==2.4.1`、`coverage==7.17.2`（本机实测可装版本）。

### 变更

- 现行版本统一升到 **2.2.0**：`pyproject.toml`、`cleaning/__init__.py` 的 `__version__`、
  页面标题下方版本（`app.py` 读 `cleaning.__version__`，自动跟随）、README 首屏与版本核对命令。
- README 项目结构、CI 说明同步新增文件与 Python 3.11/3.12 矩阵；
  `USER_GUIDE.md` 的现行版本号同步为 v2.2.0。历史文档中叙述旧版本行为的文字未改。
- `tests/test_v2_features.py` 与 `tests/test_regressions_v201.py` 各 1 处版本断言
  从 `2.0.1` 更新为 `2.2.0`；只改版本期望值，测试逻辑与数量不变（仍为 214 项）。

### 测试与质量基线（2026-11-06 实跑）

- `python -m pytest -q -rs`：**214 passed，0 skipped**（Ruff 格式化前后各跑一次，均全过）。
- `ruff format --check .`：通过；`ruff check .`：`All checks passed!`。
- `mypy`（`cleaning/`，非严格）：`Found 4 errors in 1 file (checked 10 source files)`。
- `coverage run -m pytest -q` + `coverage report --include='cleaning/*'`：**93%**。
- `pip install .`：在已有 `.venv` 中安装成功，元数据版本 `2.2.0`，`import cleaning` 正常。

### 已知限制与未完成项

- **覆盖率仅基线、未设门禁**：93% 只是实测公布值，CI 不按覆盖率拦截；门禁切换按规范第 14 节排期。
- **mypy 非严格**：仍有 4 条 transform.py 错误，未通过改逻辑或 `Any` 绕过；属棘轮还债项。
- **Ruff 仍处警告期**：CI 的 Ruff job `continue-on-error: true`，不阻断合并；切换条件已写入规范。
- **Python 3.11 矩阵未在本地实跑**：本机只有 3.12，3.11 由 CI 配置覆盖，本地实测记为「未执行」。
- **真机/手机浏览器人工验收未执行**：容器读屏、截图与端口可达性限制，详见 README 与 TEST_REPORT 的未执行项。
- **pip-audit 未接入 CI**：规范列为目标，本版未安装、未加入 workflow。
- **benchmark 基线未建立**：性能回退 10% 阈值只是目标值，本版未测、未设门禁。
- **CLI、引擎替换、模板 version 字段、Benchmark 套件**：不在本版范围（见任务简报「明确不做」）。
- 本次未执行 push；tag `v2.2.0` 打在本地最终提交上，推送由需求方验收后执行。

## [2.0.1] — 2026-10-20

> 只修 bug，不加功能。来自一次从零开始的商业化交付审查
> （明细见 `BUGS_AND_FIXES.md`，测试证据见 `TEST_REPORT.md`）。

### 修复（会改坏数据 / 卡死程序）

- **计算列指数爆炸会卡死页面**：`9**9**9`、`10**100000000` 这类常量指数运算在求值前就被拦截，
  给中文提示「结果太大…已停止计算」。修复前会真的去算 9 的 3.8 亿次方（约 1.6 GB 整数），
  页面卡死、内存飙升。
- **「转数字」把长编号悄悄改值**：超过 15 位有效数字的整数在 int64 里会被截成
  `9223372036854775807`、在 float64 里会丢尾数。现在这类格子保持文本，
  并在页面提示「N 个单元格没转成功」；XLSX「尝试转数字」模式同样保持文本。
  `00123 → 123`、`1,000 → 1000` 的预期效果不变。
- **计算列整数溢出静默回绕**：`4000000000*4000000000` 修复前得到
  `-2446744073709551616`（且无提示）。现在按 float64（与 Excel 一致）计算，
  溢出留空并提示「结果是无穷大（除以 0 或数字太大）」。
- **`round()` 不再能卡住页面**（复审补充）：`round(1, -10000000)` 修复前要 18.3 秒
  （C 层算 10 的 1000 万次方），现在保留位数限制 ±30，立刻中文提示。
- **纯整数长编号列**（复审补充，BUG-002 的补丁不完整）：整列都是 18 位整数时，
  pandas 给出精确的 int64，守卫失效 → 导出的 XLSX 里两个不同身份证号并成同一个值。
  现在守卫以 float64 精度为准，并补了专门的回归测试。

### 修复（用户可见故障）

- **日期列混时区整页崩溃**：同一列既有带时区又有不带时区的日期时，修复前整页变成
  `ValueError: Mixed timezones detected…` 的英文堆栈，导出按钮全部消失。
  现在整列保留原文 + 中文提示，页面照常可用；同一时区的日期按「当地时间的日期」处理
  （Excel 不支持时区，时区标记不保留）。
- **模板「列顺序」静默失效**：模板里把「改名后的列」「计算列」排在最前面时，
  套用后排序被丢掉，还错误提示「当前文件没有这一列」。已修复（过滤时把新列名算进可用列）。
- **数据区合并单元格没有提示**：合并区域只有左上角有值，修复前勾「删除空值行」会把
  合并区域里的行当空行删掉。现在读取时给出提示（数量 + 影响），表头合并不会误报。
- **计算列引用日期/布尔列**：原来抛原生英文异常，现在中文提示「列「X」不是数字…」。

### 修复（复审补充的数据完整性/兼容性）

- **`-3%` 被当成公式**：导出变成 `'-3%`，工具自身往返一次就改了值。现在带 `%` 的纯数字不算公式。
- **XLSX 里以文本保存的编号**：`00123` 不再被读成 `123`（数字/日期列仍按正常类型读），
  自己导出的文本编号文件再传回来也不会丢前导零。

### 修复（测试与文档）

- **干净环境（无 lxml）4 项测试失败**：测试用精确正则匹配 `<dimension ref="…"/>`，
  openpyxl 在无 lxml 时写成 `<dimension ref="…" />`（多一个空格）导致断言失败。
  也就是说 CI 在干净 runner 上会红。已改成两种序列化都认。
- 文档：重复列名的实际命名（`金额.1`，不是 `_2`）、百分比/货币格式不保留、
  XLSX 长编号精度限制、大 XLSX 每次操作重读、时区处理——写进 README「已知限制」与 `FAQ.md`。
- 新增 `AUDIT_REPORT.md`、`BUGS_AND_FIXES.md`、`TEST_REPORT.md`、`USER_GUIDE.md`、
  `FAQ.md`、`SELLER_SUPPORT_GUIDE.md`、`RELEASE_CHECKLIST.md`、`THIRD_PARTY_LICENSES.md`。
- 第二轮独立复审又发现 4 个问题（BUG-009~012），已全部修复并补测试；
  已知限制补充「计算列大整数导出 XLSX 会按 15 位精度显示」「极老日期的 pandas 版本差异」。

### 测试

- 从 **194 项增加到 214 项**：新增 `tests/test_regressions_v201.py`（18 项逻辑回归）
  + `tests/test_app_ui_v2.py` 加 2 项界面回归。
- 每项回归测试都先在**修复前的代码**上跑出失败，再在修复后通过（见 `TEST_REPORT.md`）。
- 三套环境验证：开发机、全新 venv（无 lxml）、最低允许版本（streamlit 1.50 + pandas 2.2）。

### 升级注意

- 旧版导出的、包含 16 位以上编号的文件**建议重新导出并核对**（旧版可能已经改值）。
- 计算列结果现在按浮点计算再显示回整数，界面观感不变；极端大数会显示为空 + 提示，
  不再出现负数/怪数。
- 版本号变成 `2.0.1`（页面标题下、`cleaning/__init__.py`）。

## [2.0.0] — 2026-10-20

- 批量处理（多工作表 / 多文件 → 一个 ZIP）、清洗规则模板（JSON）、指定表头行、
  进阶列操作（改名/删列/排序/转数字/转日期/安全计算列）、三种 CSV 公式防护模式、
  XLSX 编号文本/数字开关、可配置上限与协作式超时、分块清洗。
- `cleaning.py` 拆成 `cleaning/` 包（limits/errors/xlsx_scan/io/rules/transform/export/templates/batch）。
- 测试 107 → 194。

## 更早版本

v1.5.0 → v1.8.0 的变更记录保留在 `README.md` 的「版本历史」一节（多工作表、按列去重、
超限表跳过、CSV 分隔符识别、压缩炸弹防护、XLSX 预检加固等）。
