# Prism Review v2 — table-cleaner v2.5.1 Phase 1（S0a + P1 必修四件）裁决报告

执行档位：**标准审 · 核心版（manual）**。跳过项：深审双盲（H3/H4/H5 触发深审，资源不足未走用户 waiver，降格并记录）、独立规格挑战会话、L6B 独立会话、全量 L3/L4/L5、阴性 ok 抽查、脚本门控。共同盲区：同模型执行，无用户抽核。详见 `review/ledger/rounds.jsonl`。

## 裁决
- 修复前：存在未决 P0（F1：字段超长绕过参差预检→pandas 静默丢列）与 P1×4 → **BLOCK**。
- 修复后（`c963a3d` + `30f0ec2` + 证据 `d2637cd`）：
  - F1（P0）已修复并复测：流式字段计数不受 csv.field_size_limit 影响；新测试通过。
  - F2/F3/F4/F5（P1）已修复并复测：空行/纯空白行按 pandas 语义；旧测试契约更新；日期补点号/紧凑格式；ANALYTICS 归因如实化。
  - F6–F11（P2）全部修复（float 表头、env 说明、超时标签、硬顶字面断言、双失败导流卡测试、计时 flaky）。
  - 无 open P0/P1；无 waiver；无降级/消解（消解率 0，降级率 0）。
  - 本地验证：878 passed（3.12，本地全量，113s）；ruff/mypy 通过；CI 状态：PR #30 双 runs 全绿：pytest 3.11/3.12、mypy、ruff 均 success（runs 51943855415 / 51943885122）。
- **裁决：FIX-FIRST → 修复完成；无 open P0/P1、P2 已处置、冻结承诺核销、CI 3.11/3.12 全绿 → 满足 MERGE-OK 条件（按 11:24 授权待 Muse 复核后合并）**。
- 要用户/Muse 决定的事：无代码层 P0/P1 待决；按 2026-12-26 11:24 授权，由 Muse 按多棱镜 v2 复核并合并；本次 PR 已附 Before/After 证据与账本。

## 发现表（详见 `ledger/findings.jsonl`）
| id | severity | category | discovered_by | 状态 | 摘要 |
|---|---|---|---|---|---|
| F1 | P0 | silent_misalign | L1,L3,L6 | fixed | 字段超 131072 字符绕过参差预检，pandas 静默丢列 |
| F2 | P1 | legal_input_rejected | L2,L3,L4 | fixed | 前置空行/纯空白行误报参差 |
| F3 | P1 | spec_mismatch | L3 | fixed | 5ee8060 旧表头行测试契约未更新 |
| F4 | P1 | legal_input_rejected | L1 | fixed | 日期白名单误拒 2024.05.01 / 20240501 |
| F5 | P1 | doc_mismatch | L6 | fixed | ANALYTICS 埋点归因失实 |
| F6 | P2 | boundary | L3 | fixed | XLSX 混合数字表头 2024.0 |
| F7 | P2 | doc_mismatch | L2 | fixed | env 高于硬顶时侧栏说明不同步 |
| F8 | P2 | doc_mismatch | L2 | fixed | 默认部署超时标签仍写 0=不限 |
| F9 | P2 | boundary | L5 | fixed | 硬顶测试自比常量（M6 存活） |
| F10 | P2 | spec_mismatch | L5 | fixed | 双导出失败分支无测试（M5 存活） |
| F11 | P2 | boundary | L5 | fixed | 既有 2 秒计时断言偶发 flaky |

## 残余风险（非本轮 finding，已如实记录）
- 批量聚合导出内存未单独设上限（20 项 × 单文件导出上限 50MB 理论累积；上传总量 30MB 已封顶，部署内存限制兜底）。
- Streamlit 平台在应用代码之前的上传缓冲不在 L0 范围；`server.maxUploadSize=20` 在 Streamlit Cloud 实际生效未实测。
- 部署 env 把上传默认值调到 >20MB 时需同步调 `.streamlit/config.toml` 的 `maxUploadSize`（README 已写）。
- `.streamlit/config.toml` 的 20 与 `docs/index.html` 的 GoatCounter 注释「默认关闭」属于已知文档边界（落地页按 SPEC-7 未改）。
- 日期后缀由 pandas 解析（如 "2024-05-01 2024" 可能按 HHMM 解析）；不是本轮三连缺陷，记录为残余。
- README 顶部测试总数徽章/历史发布数字仍为旧口径（backlog P1-17 文档漂移归 S0b；本次已把易漂移命令改为以实跑为准）。

## 做得好的（勿回退）
- 参差/宽行都在 pandas 之前拒绝；CSV/XLSX 数字/日期表头可被规则命中；日期三连修复且保留既有合法格式；批量签名含内容哈希；侧栏硬顶有字面测试与 Before/After 证据；GoatCounter 配置未动。


## Muse 独立复审（2026-12-26 13:12Z）与修复

- 裁决：FIX-FIRST（1 个 open P1，不合并；修复后下一轮复审自动合并）。
- **F12（P1，阻塞，已修复）**：`_iter_csv_record_field_counts` 用 `char.isspace()`，pandas `skip_blank_lines` 只认空格/Tab；首行全角空格 `\u3000`（`\xa0`/`\x0b`/`\x0c`/`\u2028` 同理）被扫描器跳过、pandas 当 1 列表头 → 数据行多出字段被静默截断丢列。修复：空白判定收窄为 `char not in (' ', '\t')`；新增 `test_csv_non_pandas_whitespace_first_line_is_not_blank`（5 字符 + header_row=2 对齐）与 `\t` 空白行用例；2026-12-26 本地测试通过并 push。
- **Muse P2（不阻塞，转 S0b 债，未在本轮修）**：批量签名按 `id(data)` 去重哈希；批量 `total_bytes` 不计未使用的主文件；CSV 扫描按字符数周期查 deadline；日期白名单文档改封闭列举并明说中文年月日不解析；标题行 CSV 报错态模板救援路径；env 上传上限 >20MB 与 `server.maxUploadSize=20` 口径；XLSX 数字/字符串同值表头碰撞测试与 streamlit-free 核心测试拆分。
- 账本：F12 已入 `review/ledger/findings.jsonl`（signature `ce329c008da8eec6`）与 `events.jsonl`；无 waiver/无降级。
