"""消息标注（用户显式高置信提示）：固定标签集合，供 API、总结 prompt、导出与 JSONL 共用。"""

from typing import Any

LABEL_OPTIONS: list[dict[str, str]] = [
    {"value": "decision", "label": "决议"},
    {"value": "action", "label": "待办"},
    {"value": "evidence", "label": "证据"},
    {"value": "key", "label": "重点"},
    {"value": "question", "label": "存疑"},
]
LABEL_VALUES: tuple[str, ...] = tuple(item["value"] for item in LABEL_OPTIONS)
LABEL_BY_VALUE: dict[str, str] = {item["value"]: item["label"] for item in LABEL_OPTIONS}


def normalize_labels(values: Any) -> list[str]:  # type: ignore[name-defined]
    """去重并按固定顺序返回合法标签；未知标签由调用方决定拒绝或忽略。"""
    if isinstance(values, str):
        values = [part.strip() for part in values.split(",") if part.strip()]
    if not isinstance(values, (list, tuple, set)):
        return []
    chosen = {str(value).strip() for value in values}
    return [value for value in LABEL_VALUES if value in chosen]


def is_valid_labels(values: Any) -> bool:  # type: ignore[name-defined]
    if isinstance(values, str):
        values = [part.strip() for part in values.split(",") if part.strip()]
    if not isinstance(values, (list, tuple, set)):
        return False
    return all(str(value).strip() in LABEL_VALUES for value in values)