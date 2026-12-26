# Prism Review Ledger（generated/manual view）

> generated at 2026-12-26T11:52:58Z（manual 生成；源数据 `findings.jsonl` / `events.jsonl` / `rounds.jsonl` / `triggers-ledger.jsonl`）

## 轮次

- round: `r1-20261226-v251-s0a`
- 审查提交：`d2637cd`（基线 `f74e058`；修复 `c963a3d`，测试 `30f0ec2`）
- 档位：标准审 · 核心版（manual）；构建/跳过项见 `rounds.jsonl.skipped`
- 发现：P0 1 / P1 5 / P2 6（合并后 12 条；原始报告 15 条 + Muse 独立复审 F12）
- 处置：全部 fixed（F12 由 Muse 独立复审发现后修复）；waiver 0；降级/消解 0；Muse 复审 P2×7 转 S0b 债
- 验证：本地 3.12 全量 878 passed（3.12，本地全量，113s）；ruff/mypy 通过；CI：PR #30 双 runs 全绿：pytest 3.11/3.12、mypy、ruff 均 success（runs 51943855415 / 51943885122）
- 账本事件：`events.jsonl` 追加 22 条（哈希链，v0：sha256(prev_hash + canonical_json)）

## 发现清单

| id | severity | category | discovered_by | signature | status |
|---|---|---|---|---|---|
| F1 | P0 | silent_misalign | L1,L3,L6 | `8abe7f7e58c45dfb` | fixed |
| F2 | P1 | legal_input_rejected | L2,L3,L4 | `b4d5d79cc0ccb08c` | fixed |
| F3 | P1 | spec_mismatch | L3 | `ece1b12eae714f5e` | fixed |
| F4 | P1 | legal_input_rejected | L1 | `b36b4d5be6741a7a` | fixed |
| F5 | P1 | doc_mismatch | L6 | `5b69082d1f205d36` | fixed |
| F6 | P2 | boundary | L3 | `4ebdf96639372212` | fixed |
| F7 | P2 | doc_mismatch | L2 | `a1844433ffb9165d` | fixed |
| F8 | P2 | doc_mismatch | L2 | `91c66749a0b19e6d` | fixed |
| F9 | P2 | boundary | L5 | `1f5c12e2a847a3eb` | fixed |
| F10 | P2 | spec_mismatch | L5 | `3f71fda90d859fd8` | fixed |
| F11 | P2 | boundary | L5 | `204751207a4a5345` | fixed |
| F12 | P1 | silent_misalign | Muse | `ce329c008da8eec6` | fixed |

## 原始 lens 报告 → 合并

- L1: F1 (L1-1, P0)、F4 (L1-2, P1)
- L2: F2 (L2-1, P1)、F7 (L2-2, P2)、F8 (L2-3, P2)
- L3: F1 (L3-1, P0)、F2 (L3-2, P1)、F3 (L3-3, P1)、F6 (L3-4, P2)
- L4: F2 (L4-1, P1)
- L5: F9 (L5-1, P2)、F10 (L5-2, P2)、F11 (note, P2)
- L6: F1 (L6-1, P0)、F5 (L6-2, P1)

## 口径与限制

- 全部 6 个 lens 为独立 fresh 子上下文、互不可见；L0 冻结件见 `review/rounds/r1-20261226-v251-s0a/00-L0/spec-frozen.md`。
- 深审双盲、L6B 独立会话、ok 抽查、脚本门控未执行，已记入 `rounds.jsonl.skipped`；不得用本轮数据做 lens 存废或机制效能结论。
- 本轮为 manual 账本：token/费用未回传，wall_min 为估计；首次入账轮次，历史基线为空。

## 残余风险与后续

- 见 `review/rounds/r1-20261226-v251-s0a/06-verdict/verdict.md` 的「残余风险」；无 open P0/P1。
- 后续阶段（S0b）应继续按 REVIEW.md 记账；本账本 `findings.jsonl` 可作为跨轮签名起点。
