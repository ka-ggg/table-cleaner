# 验证层记录（manual）

- 日期：2026-12-26T11:52:58Z
- 代码/证据快照：`d2637cd`（在 `c963a3d` 修复、`30f0ec2` 测试补齐、`d2637cd` 存 Before/After 证据后）
- 本地环境：Python 3.12.3、pandas 3.1.2、streamlit 1.67.0、pytest；CI 3.11/3.12 由 PR checks 给出。

## 红→绿复现（P0/P1）
| 发现 | 修复前（失败/红） | 修复后（绿） |
|---|---|---|
| F1 字段超长绕过（P0） | `load_table('a,b\n1,2,'+'y'*200000)` 返回 (1,2) 仅 ParserWarning | `tests/test_v251_stop_bleeding.py::test_csv_ragged_row_with_field_over_csv_size_limit_still_rejected` 通过，抛 csv_ragged_rows |
| F2 前置空行误拒（P1） | `b'\na,b\n1,2\n'` 抛 csv_ragged_rows | `test_csv_blank_and_whitespace_lines_before_header_follow_pandas` 通过，返回 (1,2) |
| F3 旧测试契约（P1） | 5ee8060 上 5 个既有测试失败 | 30f0ec2 更新后 `test_app_ui_v2.py`、`test_v250_cache.py`、`test_v240_entry_compat.py` 通过 |
| F4 日期格式回退（P1） | 30f0ec2 上 `2024.05.01`/`20240501` failed=1 | `test_date_conversion_accepts_dot_and_compact_full_dates` 3 参数通过 |
| F5 ANALYTICS 归因失实（P1） | 文档写「已埋好」 | 重写文档，`test_analytics_doc_reflects_enabled_goatcounter` 断言含「无法归因」 |
| F6–F11（P2） | 各复现记录见 ledger/findings.jsonl | 对应新增/更新测试通过 |

## 命令与结果
- `ruff format --check .`：通过（84 files already formatted）
- `ruff check .`：All checks passed
- `mypy`：Success: no issues found in 23 source files
- `pytest -q -rs`（3.12，本地全量）：**878 passed（3.12，本地全量，113s）**
- PR CI（3.11 / 3.12 / mypy / ruff）：**PR #30 双 runs 全绿：pytest 3.11/3.12、mypy、ruff 均 success（runs 51943855415 / 51943885122）**
- 浏览器实测：Chromium headless-shell 156，1440×1000，light，真实 Streamlit 服务
  baseline `f74e058` vs 改动 `c963a3d`；证据见 `evidence/v251/`。
  - 侧栏初始：before 无硬顶说明、标签「0 = 不限」；after 显示硬顶数值与超时标签。
  - 尝试把单表行数上限改成超大值：before 接受并写入 500,000,999,999,999 行；after 被 max=1,000,000 校验拦下。
  - 上传样例并生成下载：before 无导流卡；after 出现带 utm_medium=done 的完成态导流卡。

## 阴性 ok 抽查
本轮未做 fresh 实例的 ok 抽查（timebox/资源限制，按核心版 manual 记 skipped）；L5 在干净快照复跑 25/25 通过作为部分替代证据。


## Muse 独立复审 P1 修复复测（2026-12-26）

- 红：`test_csv_non_pandas_whitespace_first_line_is_not_blank` 5 参数（`\u3000`/`\xa0`/`\x0b`/`\x0c`/`\u2028`）全部失败，cfc3127 上 pandas 发出 ParserWarning 并返回 (2,1)（b 列被静默截断）。
- 绿：收窄空白判定后 5 参数 + `\t` 空白行用例 + `header_row=2` 对齐测试通过；`tests/test_v251_stop_bleeding.py` 全过（见 PR #30 最新 CI）。
