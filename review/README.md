# Review 目录（Prism Review v2 账本与轮次归档）

- `ledger/`：跨轮账本（findings/events/rounds/waiver/triggers-ledger/trigger-vocab/LEDGER.md）。
- `rounds/r1-20261226-v251-s0a/`：第一轮（v2.5.1 Phase 1）冻结规格、lens 压缩归档、合成/验证/裁决。
- 本次按 REVIEW.md 标准审「核心版（manual）」执行；未建成的脚本门控与跳过的步骤在各文件如实标注。
- 哈希链口径：`sha256(prev_hash + canonical_json(event without hash))`；签名口径见 REVIEW.md §6.3（prism-sig-v1）。
