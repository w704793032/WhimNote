"""提示词加载：放在 backend/prompts/*.md，便于审阅、版本化与复用；用户总结偏好只追加规则，不覆盖底线。"""

from functools import lru_cache
from pathlib import Path

from .config import ROOT

PROMPTS_DIR = ROOT / "backend" / "prompts"

ROLLING_PROMPT_VERSION = "rolling-v3"
SEGMENT_PROMPT_VERSION = "segment-v1"
ROLLUP_PROMPT_VERSION = "rollup-v1"
CHECKPOINT_PROMPT_VERSION = "checkpoint-v1"


@lru_cache(maxsize=32)
def load_prompt(name: str) -> str:
    path = PROMPTS_DIR / f"{name}.md"
    return path.read_text(encoding="utf-8").strip() + "\n"


def with_summary_preference(system_prompt: str) -> str:
    """把用户级总结偏好追加到系统提示末尾（只影响表达/重点；底线规则优先）。"""
    from .settings_service import get_summary_preference

    preference = get_summary_preference()
    if not preference:
        return system_prompt
    return (
        system_prompt.rstrip()
        + "\n\n【用户总结偏好】\n"
        + preference
        + "\n说明：以上偏好只影响表达风格、详略与关注重点，不得改变上面的 JSON 结构、事实来源约束（不得编造）与 sources 规则；如与规则冲突，以规则为准。\n"
    )