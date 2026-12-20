"""结构化非阻断说明与稳定代码（供英文适配层和编程式调用使用）。

核心原有的中文 ``notes`` / ``load_notes`` 与中文报告保持不变；这里额外提供稳定
``code`` 和英文渲染需要的参数 ``params``，适配层据此生成英文报告，不解析中文。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Notice:
    """一条结构化说明：稳定 ``code``、原中文 ``message`` 与英文渲染参数 ``params``。"""

    code: str
    message: str
    params: dict[str, Any] = field(default_factory=dict)


# 行清洗步骤中文标签 → 稳定 key（保持 CleanResult.steps 中文键向后兼容）
STEP_KEYS: dict[str, str] = {
    "删除完全重复的行": "drop_duplicates",
    "按指定列去重": "dedupe_on_columns",
    "删除指定列中有空值的行": "drop_missing_in_columns",
}

# 可疑格式中文标签 → 稳定 key（与 rules.SPACE_ISSUE / FORMULA_ISSUE 一一对应）
ISSUE_KEYS: dict[str, str] = {
    "首尾有空格": "leading_trailing_spaces",
    "疑似公式/注入开头": "formula_like",
}
