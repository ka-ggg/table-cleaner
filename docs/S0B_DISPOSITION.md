# S0b 安全债分诊与去向（v2.5.1）

日期：2026-12-27　依据：backlog《prism-review-main-v251-backlog-2026-12-20》、规划文档 v2 §4/§11、
Muse PR #30 复审（2026-12-26 13:12Z）P2×7。原则：静默数据/资源类必修；其余逐条书面处置（理由+到期），不静默丢弃。

## 1. P1 数据完整性 / 安全债逐条去向

| # | backlog 项 | 状态 | 证据 / 处置 | 到期 |
|---|---|---|---|---|
| 4 | CSV 首行多字段静默吞列 | 已修 | S0a #30：`csv_ragged_rows` 中文报错 + 流式预检；S0b 补 Muse P1：空白行仅空格/Tab 对齐 pandas；回归 `test_v251_stop_bleeding.py` | 已完成 |
| 5 | 转日期三连（-5/00123/13:00） | 已修 | #30 白名单 + 保留原文计数；S0b 文档改封闭白名单并注明中文年月日不解析；参数化测试 | 已完成 |
| 6 | 批量签名无内容指纹 | 已修 | #30 签名含 sha256；S0b 按 `id(data)` 去重哈希（Muse P2-1） | 已完成 |
| 7 | XLSX 非字符串表头 | 已修 | #30 强制字符串化 + 整数值 float 还原；S0b 补数字/字符串同值碰撞测试 | 已完成 |
| 8 | 删列泄漏（被删样例含已删列） | 已修（S0b） | 公开 API 在 #26 已脱敏；S0b 新增 `removed_sample_frame` 供 UI 展示，只保留存活列并按最终列名（`test_removed_sample_frame_hides_dropped_columns_and_maps_renamed`） | 已完成 |
| 9 | 重命名双目标/order 重复导致重复列 | 已验证已修（#26） | 实测：重名目标抛 `duplicate_rename_target`；order 重复抛 `duplicate_columns`，均有中文错误 | 已验证 |
| 10 | 未捕获原生异常 | 已修 | 10**400→`computed_result_too_large`；控制字符导出→`xlsx_illegal_character`；S0b 修计算列收尾原生异常（复数/对象）→中文说明；模板深嵌套 JSON→`template_too_deep`（S0b 新增）；回归在 `test_v251_s0b.py` | 已完成 |
| 11 | 警告语义：缺失列静默无操作；批量丢弃读取警告；导出超时仍给下载；XLSX 公式缓存/超链接/批注/错误值/重复表头改名静默丢失 | 部分修 + 书面处置 | 已修（S0b）：`clean_report` 行规则缺失列说明进入 `notes`；批量 `BatchItem.notes` 保留 `loaded.notes`（GBK/分隔符等）；导出超时按 README 不提供下载；UI 未生效规则补去重/删空缺列提示；重复表头改名已有 `headers_deduplicated` 提示。**书面处置**：XLSX 超链接/批注/公式结构/错误值只读取值不保留原结构——属格式读取能力边界，已写入 README「已知限制」，不做计数提示以免误报成数据行错误；如未来需保真另立格式转换需求 | 2027-01-10（格式边界复评） |
| 12 | XLSX 预检盲区（稀疏行/无 r 属性/合并洪泛/sharedStrings） | 已验证已修（#26 回合） | `xlsx_scan.py` 流式预检与 `tests/test_review6-9` 覆盖；S0b 未回退 | 已验证 |
| 13 | 模板攻击面（计算列洪泛绕过单元格上限 / filter O(n²)） | 已验证已修 | `transform.py` 计算列逐列增量校验 `limit_cells`（S0b 补测试 `test_computed_columns_respect_cell_limit_incrementally`）；`filter_for_columns` 200 列规则实测 <1ms | 已验证 |
| 14 | Markdown 注入（列名/模板名/数据值进 st.*） | 已修（S0b） | app 新增 `_md()` 转义动态列名/模板名/说明文本（markdown/caption/warning/error/info/success），回归 `test_markdown_metacharacters_in_column_names_are_escaped`；渲染为字面量，不再能注入图片/链接/HTML | 已完成 |
| 15 | zwsp 公式防护不幂等 | 已验证已修（#26） | `tests/test_review7_fixes_core.py` 幂等回归 | 已验证 |
| 16 | 限额内导出超时（2M 单元格 XLSX >98s） | 部分修 + 书面处置 | S0b 修超时后不再提供下载（与 README 一致）；**性能上限**：单次导出 2M 单元格 XLSX 仍可能超时，根因是 openpyxl 内存导出，归入候选 6「大表分块/流式」评估；当前靠 MAX_EXPORT_BYTES/超时提示与 50 万行硬顶兜底 | 2027-02-28（候选6 排期时复评） |
| 17 | 文档漂移（在线 Demo 矛盾/旧测试数/徽章/版本一致性/flaky） | 已修（S0b） | README 顶部/当前口径更新为实测数、删除 674 旧断言、补 Streamlit 云端与本地运行；`scripts/check_landing.py` 过期 GoatCounter 断言已修并全过；报告时间戳与计时 flaky 在 #30 修；历史版本章节保留为历史记录 | 已完成 |

## 2. Muse PR #30 复审 P2×7（S0b 同批处理）

| 项 | 状态 | 说明 |
|---|---|---|
| 1 批量签名重复哈希 | 已修（S0b） | `batch_signature` 按 `id(data)` 缓存 sha256；测试断言共享 bytes 只哈希一次 |
| 2 批量总量误拒未使用主文件 | 已修（S0b） | 新增 `_batch_total_bytes`，base_jobs=0 时不计主文件；测试覆盖 |
| 3 CSV 扫描 deadline 按字符检查 | 已修（S0b） | `_iter_csv_record_field_counts` 每 1 MiB 调 `deadline.check`；测试用小间隔注入超时 |
| 4 日期白名单文档封闭列举 | 已修（S0b） | README/app 帮助改为封闭白名单并注明中文年月日当前不解析 |
| 5 标题行 CSV 模板救援路径 | 已修（S0b 文档） | README 模板节与 app 帮助说明：先手动改表头行再套模板 |
| 6 env 上传上限 >20MB 与 maxUploadSize 口径 | 已修（S0b） | env 高于硬顶时侧栏说明提示同步调 `.streamlit/config.toml` 的 `server.maxUploadSize` |
| 7 XLSX 同值表头碰撞测试 + streamlit-free 核心测试 | 部分修 | 碰撞测试已加（`test_xlsx_numeric_and_string_same_header_collision_is_deduped_and_usable`）；新增 `test_v251_s0b.py` 为不依赖 Streamlit 的核心回归；旧 `test_v251_stop_bleeding.py` 的模块级 streamlit skip 拆分留待 S0b 后维护窗口（不影响 CI：CI 装 requirements-dev） |

## 3. 全角公式矩阵（通道状态）

- 本机可用：LibreOffice（`/usr/bin/soffice`，headless）。不可用：Microsoft Excel、WPS（需用户 Windows/手机端）。
- 本轮**未完成**三方矩阵实测：仅单通道无法证明 Excel/WPS 行为，不冒充完成；默认导出仍为单引号防护 + XLSX 强制文本
  （既有测试与 #26 守卫保留）。通道建立：请用户在自有 Windows/Excel 或 WPS 机器上按 README「公式注入防护」
  的三种模式各打开一次 CSV，记录 `=1+1` / `+1` / `-1` / `@SUM(A1)` / 全角起始字符是否被当公式。
- 到期：2027-01-10；在完成前不把「全角公式矩阵」标为已覆盖，不声称兼容所有表格软件。

## 4. 待核查清单销账

| 项 | 状态 | 去向 / 到期 |
|---|---|---|
| README 测试数徽章与当前口径 | 已修（S0b） | 顶部徽章/表格改为实测数，历史发布数字保留在历史章节；`check_landing.py` 通过 |
| 在线 Demo 与「未提供在线 Demo」文案矛盾 | 已验证无矛盾（S0b） | README 与落地页均明确 Streamlit 云端 demo，`check_landing.py` 通过 |
| 基准 benchmark 基线冻结 | 未做 | 2027-01-10 在 S0b 收尾/候选1 前补一次基线存档（需稳定环境，非阻塞） |
| iOS Safari / 微信内置浏览器真机 | 未做 | 需用户设备；2027-01-31 前完成一次上传→清洗→导出记录（不阻塞 S0b） |
| GitHub Release 页（v2.5.1） | 未做 | 版本号/Release 文档另开 release-prep；需用户确认发布动作，到期 2027-01-10 |
| Dify daemon 真实安装与审核回音 | 未触发 | 等待 PR #4519 回音；有回音时按兼容冻结线响应 |
| KD 9 open / 1 resolved、86.2% 分母 | 未核 | 属 Dify 审核期口径，等回音后复核；到期 2027-01-10 |

## 5. 残余风险（明确不声称解决）

- Streamlit 平台在应用代码之前的上传缓冲、平台自身 `maxUploadSize` 实机验证（本地配置/真实服务已验，云端未验）。
- 批量聚合导出内存（20 项 × 单文件 50MB 预算理论上限）未设总量；靠部署内存上限兜底，候选6 一起处理。
- 模板深嵌套已改为中文 `TableError`，但未限制任意 JSON 总节点数（1MB 文件上限 + 规则 schema 校验兜底）。
- Excel/WPS 全角公式行为、iOS/微信真机、Dify 远程运行时未在本机验证。

## 6. Prism S0b 复核（L1/L2/L4/L6）修复

- 复核账本见 `review/rounds/r3-20261227-s0b/` 与 `review/ledger/findings.jsonl` F13–F21（9 个唯一 P2，全部 fixed）。
- 修复要点：CSV 宽度预扫 `_csv_fields_exceed` 同样按 1 MiB 检查 deadline；Markdown 转义补齐 `. : /` 阻断 GFM
  autolink；XLSX 工作表 spinner 文本也转义；行规则说明并入 `notes` 后报告标题改「## 处理提示」并更新 API 契约；
  日期白名单要求同一分隔符（`2024-05/01` 拒绝）；Polars 引擎共用缺失列说明；空 `removed_sample_frame` 也执行
  血缘过滤；README/USER_GUIDE 在线 Demo 口径与微工具清单修正。新增/扩展回归后本地全量 910 passed。


## 7. Muse PR #31 复审（2026-12-27）

- **P1（阻塞，已修）**：Polars 引擎 `clean_table` 带列变换时用列变换 notes 覆盖行规则缺失列说明并丢弃 `notice_items`；
  已改为 `tuple(report.notes) + tuple(notes)` 并保留 `report.notice_items`，回归补 `ColumnOps` 路径（`test_v251_s0b.py`）。
- **P2×8（不阻塞，记债，到期 2027-01-10）**：
  1. `removed_sample_frame` 改名目标为「删除原因」时重名列（展示歧义）；
  2. `_md()` 补换行/`#`/`>`/`-`/`~`/`$` 排版注入与两处导出错误 warning 转义；
  3. `report_text` 文件名/notes 的 Markdown 渲染转义；
  4. 计算列收尾 `except Exception` 收窄（不吞 MemoryError/RecursionError）；
  5. 测试数断言改为与 collect 数比对，消除自指漂移；
  6. `docs/index.html` GoatCounter 注释改为「已启用」口径（不动脚本配置）；
  7. app 导出区 caption 隐私措辞对齐「经云端」；
  8. 行规则缺失列提示在页面两处重复的去重。
  以上不阻塞本次合并，记录为后续 S0b 维护窗口/下一 PR 债。
