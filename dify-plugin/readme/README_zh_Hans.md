# Table Cleaner for Dify（中文说明）

基于显式规则的确定性 CSV/XLSX 检查与清洗 Dify 工具插件。上传表格并按显式规则清洗，
返回清洗后的文件与英文变更报告；无需凭据、不调用外部服务、不持久化数据、不执行
LLM 生成的代码。

## 工具

- `inspect_table`：只读检查 `.csv` 或 `.xlsx`，返回英文 Markdown 报告与 JSON（行列数、
  列名、每列空值数、完全重复行数、可疑格式、工作表名、读取警告）。参数：`file`、
  `sheet`（仅 XLSX；留空自动选第一张非空表）、`header_row`（从 1 开始，默认 1）。
- `clean_table`：按规则清洗并返回清洗后的文件（`files`）、英文报告（`text`）与 JSON。
  参数：`file`、`sheet`、`header_row`、`drop_duplicates`、`dedupe_on_columns`、
  `drop_missing_in_columns`、`drop_columns`、`to_number_columns`、`to_date_columns`、
  `rename_columns`、`computed_columns`、`order_columns`、`export_format`
  （`auto`/`csv`/`xlsx`）、`formula_mode`（`quote`/`zwsp`）、`number_mode`
  （`text`/`number`）。列名列表每行一个；改名每行 `旧列名=新列名`；计算列每行
  `新列名=表达式`。

规则执行顺序固定：删除完全重复行 → 按列去重 → 删除指定列有空值的行 → 删除列 →
转数字 → 转日期 → 重命名 → 计算列 → 列排序。列不存在、转换失败、计算列失败都会作为
警告出现在英文报告与 JSON 中，不静默忽略。

## 限制

**核心库默认（`cleaning.Limits`）**：上传 10 MB、行 500,000、列 1,000、单元格 2,000,000、
XLSX 解压 200 MB、超时 60 秒；核心派生 XML 预算：选中工作表 6,505,000 元素 / 9,010,000 属性 /
20 MB 文本、styles 100,000 元素（辅助部件上限，即 min(6,505,000,100,000)）/ 9,010,000 属性 / 20 MB 文本、
清单/rels 100,000 元素且各 8 MB、被引用 sharedStrings 500,000 元素且文本 ≤ min(20 MB, 上传上限)、
CSV 解码 UTF-8 文本 ≤ 上传上限（计入 GBK/GB18030 放大）、导出 50 MB。
**插件覆盖**：上传 ≤ 10 MB、行 ≤ 10,000（行号跨度 ≤ 10,001）、列 ≤ 200、单元格 ≤ 20,000、
XLSX 解压 ≤ 16 MB、`header_row` 1..10,000、规则 ≤ 500 条、参数 ≤ 64 KB、报告输出 ≤ 512 KB、
导出 ≤ 50 MB、单格/表头 ≤ 32,767 字符、计算列 ≤ 100 位、共享串/内联文本展开 ≤ min(32 MB, 上传上限)
（插件限额下 10 MB）；CSV 解码 UTF-8 文本 ≤ 10 MB。**插件派生 XML 预算**：选中工作表
75,000 元素 / 110,000 属性 / 20 MB 文本；styles 75,000 元素（min(75,000, 辅助上限 100,000)）/
110,000 属性 / 20 MB 文本；清单/workbook rels ≤ 100,000 元素且各 ≤ 8 MB；被引用 sharedStrings
≤ 160,000 元素（全局上限 500,000）且文本 ≤ min(20 MB, 上传上限)；工作表 ≤ 256 个。未读部件（docProps、chartsheets、drawings、charts、批注、
透视表、外部超链接、threadedComments、slicerCache、richData、customXml、theme、未引用共享串、
未选工作表）在解析前剥离且不计预算；VBA 宏（vbaProject）、ActiveX、ctrlProps 与嵌入式 OLE 部件在读取前
剥离并提示 `xlsx_active_content_stripped`（不会执行）。解析前会重建内存净化 zip，只含白名单部件
（workbook、workbook rels、选中工作表、styles、被引用共享串转 inline 字符串；保留 mergeCells）。
XML 起始标签（含 xmlns URI）上限 4,096 字节；标签名/属性字节计入预算。超时是 30 秒协作式**软上限**
（预检/读取/清洗/导出共用，不做进程级硬杀；加载前预算先行拦截）；256 MB 进程内存是经校准的目标，
不是 OS 硬限制。每次只读取一张工作表，预检只针对选中表。
输入仅支持 `.csv` 与 `.xlsx`。支持 GBK/GB18030 CSV 输入，输出为 UTF-8 BOM CSV 或 XLSX。
CSV 公式防护仅提供 `quote` / `zwsp`。本版本不支持全角数字、
百分号/货币转换、多行合并表头展开。删光所有列会报错；清洗后剩 0 行时返回仅含表头的文件
并给出明确警告，`inspect_table` 可继续读入该文件。removed_sample 按列血缘保留存活列（同名
计算/改名列不会带回已删列原值），文本报告转义 Markdown 特殊字符，JSON 保持结构化原值。

## 隐私与数据流

上传文件由 Dify 文件存储提供，插件通过 Dify 文件 URL 读入内存，使用 pandas/openpyxl
在内存内解析、清洗并导出字节返回 Dify。插件不收集、不存储、不记录、不向第三方传输
任何用户数据；不调用 LLM，不使用持久化存储，不写本地磁盘。CSV 导出默认启用公式注入
防护（`quote`）。详见 [PRIVACY.md](../PRIVACY.md)。

## 源码与维护

源码与问题反馈：<https://github.com/ka-ggg/table-cleaner>（插件源码位于 `dify-plugin/`）。
清洗核心仍在根目录 `cleaning/`，打包前运行 `python scripts/sync_dify_plugin_core.py`
同步运行时文件。本插件免费使用。
