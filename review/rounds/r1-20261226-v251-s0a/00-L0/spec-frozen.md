# L0 冻结件 — table-cleaner v2.5.1 Phase 1（S0a + P1 必修四件 + PR #28 salvage）

- 日期：2026-12-26
- 对象：`ka-ggg/table-cleaner` 分支 `agent/table-cleaner-v3-0fc14cb08339`，相对基线 `f74e058`
- 执行档位：**标准审（核心版，manual）**；载体/脚本未建成，L0/账本/校验按 manual 执行并记账。
  L5 变异按墙钟预算抽样，L6 单人盲段（无第二盲段）。触发判定见下；本 PR 为公开分发前的止血修复，
  触发 H3/H4/H5，资源不足未走用户 waiver，按标准审执行并如实记 skipped（不称完整版/深审）。
- 事实包：backlog `prism-review-main-v251-backlog-2026-12-20.md`（P0 1–3、P1 4–10/14–17）；
  规划文档 v2 §4 S0a；Issue #9 用户拍板丙与止血清单。

## 规格承诺（SPEC）

| 编号 | 承诺（可判定） |
|---|---|
| SPEC-1 CI | `tests/test_dify_plugin.py` 依赖断言与 `dify-plugin/requirements.txt` 当前 pin 一致；3.11/3.12 全量测试绿。 |
| SPEC-2 参差 CSV | 表头有 H 列时，首条字段数 > H 的数据行必须在进入 `pd.read_csv` 前抛 `TableError(code="csv_ragged_rows")`，中文说明表头列数/第几条数据/字段数；宽行（字段数 > `max_cols`）仍先以 `limit_cols` 拒绝；引号内逗号/换行、短行（补空）、`header_row>1` 的标题行不误报；`pd.read_csv` 传 `index_col=False`。 |
| SPEC-3 批量与上传 | `.streamlit/config.toml` 设 `server.maxUploadSize = 20` 且等于 `app.HARD_MAX_UPLOAD_MB`；批量一次 ≤20 项且上传总字节 ≤30 MB，在 `getvalue()` 拷贝前校验，超限中文报错并停止处理；批量结果签名含每个文件内容 sha256，同名同大小换内容后旧 `批量_结果` 失效。 |
| SPEC-4 侧栏硬顶 | 侧栏 5 项 `max_value` 设硬顶（上传 20 MB、行 1,000,000、列 2,000、单元格 4,000,000、XLSX 解压 400 MB）；超时侧栏下限 1 秒（仅部署默认 0 时允许 0）、上限 300 秒；部署 env 默认值高于硬顶时以 env 为上限且控件不报错；会话覆盖不改全局默认。 |
| SPEC-5 转日期 | 仅把形如完整年月日（`2024-05-01`、`2024/5/1`、`2024年5月1日`、`2024-05-01 13:00`、ISO 带 T/时区）的文本交给 pandas；`-5`、`00123`、`13:00` 保留原文并计入失败；不抛原生异常；混合有效/无效时有效值转换、无效值保留；既有合法格式与时区行为不回退。 |
| SPEC-6 XLSX 表头 | XLSX 数字/日期表头一律转为字符串列名（整日日期 `YYYY-MM-DD`），返回的 df 所有列名为 `str`；按列名的规则（重命名/转数字/转日期）能命中，不再静默失效；空白/重名表头既有自动命名/去重不变。 |
| SPEC-7 PR #28 salvage | `app.py` 完成态导流卡只在已生成下载文件后出现，链向 `https://ka-ggg.github.io/table-split-merge/?utm_source=table-cleaner&utm_medium=done`；`docs/index.html` 与 GoatCounter 配置不动；`ANALYTICS.md` 说明 GoatCounter 已启用且可插拔（留空关闭）、归因口径与启用/关闭步骤。 |
| SPEC-8 兼容与边界 | 不改 Dify 插件公开接口/参数语义/依赖 pin；不改旧模板、`CleanOptions`/`run_batch` 签名、旧导入方式；不动 GoatCounter；不提交凭据/隐私数据；新增错误码在插件英文渲染层有映射；README/CHANGELOG 与实现一致。 |

## 威胁边界

- 攻击面：公开 Streamlit demo 上不可信 CSV/XLSX 文件（内容、文件名、行列结构、公式文本、XLSX zip/XML）；
  批量上传的项数与总字节；侧栏会话控件取值；日期/表头等静默变换的边界输入。
- 共享进程：多会话同进程，单会话资源上限影响全部访客。
- 不在范围（明确不声明已解决）：Streamlit 平台在应用代码之前的上传缓冲/连接层；部署容器内存、并发、
  反代限流（部署层措施）；XLSX 解析库/openpyxl 自身漏洞；GoatCounter 后台与隐私政策；Dify 审核/远程接口；
  XLSX 预检盲区、警告语义、Markdown 注入、导出超时等 backlog 其余 P1（归 S0b 逐条分诊，不静默丢弃）。

## 可判定通过条件（出口）

- SPEC-1..8 均有对应测试或可复跑 PoC；`pytest -q` 全绿（3.12 本地；3.11 由 CI 验证）、`ruff format --check`、`ruff check`、`mypy` 全过。
- 每条 P0/P1 发现（见 `review/ledger/findings.jsonl`）修复后复跑对应构造输入；未决 P0 不降级消解。
- 账本按 `review/ledger/` 写入，裁决按 §8.3 确定性映射。

## 敏感项（机械底线）

资源预算/上限常数、不可信输入解析（CSV/XLSX）、静默数据变换（日期/表头/行列）、公开 API 契约
（`load_table`/`clean_bytes`/`run_batch`/`Limits`/`CleanOptions`）、Dify 插件接口与依赖 pin、旧模板兼容、
GoatCounter 配置与落地页。

## 触发判定（manual）

- H3：解析核心符号变更（`cleaning/io.py` `_read_csv`/`_normalize_headers_detailed` 等 >20 行）。
- H4：预算常数新增/变更（`app.py` `HARD_MAX_*`/`BATCH_MAX_*`、`.streamlit/config.toml` `maxUploadSize`）。
- H5：静默变换符号变更（`convert_to_date`、表头规范化）。
- 判定：命中 H3/H4/H5 → 深审触发；本会话资源不足，未走用户 waiver，**按标准审执行并记 skipped（深审双盲/第三轮复审）**，
  不冒充完整版/深审。分身：L1/L2/L3/L4/L6 并行 + L5 抽样 + 合成/盲定级/验证由 lead 执行（manual）。
