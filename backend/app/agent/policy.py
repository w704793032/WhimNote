"""Agent 工具政策：风险分级、scope 工具集、进度标签（统一执行，不依赖提示词自觉）。

读 → 直接执行；单条明确可撤销的创建 → applied change_set；改/删既有对象、批量、
行程→日历 → pending change_set。工具 handler 按本表实现，runtime/测试可用本表核对。
"""
from __future__ import annotations

from typing import Any

RISK_READ = "read"
RISK_WRITE = "write"
RISK_PENDING = "pending"
RISK_BULK = "bulk_change"

TOOL_RISKS: dict[str, str] = {
    # 读：直接执行
    "get_today": RISK_READ,
    "list_tasks": RISK_READ,
    "get_task": RISK_READ,
    "list_events": RISK_READ,
    "search_records": RISK_READ,
    "list_trips": RISK_READ,
    "get_trip_summary": RISK_READ,
    "recall": RISK_READ,
    # 写：单条明确创建 → applied（可撤销）
    "create_task": RISK_WRITE,
    "create_reminder": RISK_WRITE,
    "create_event": RISK_WRITE,
    "remember": RISK_WRITE,
    "capture_note": RISK_WRITE,
    "complete_task": RISK_WRITE,
    "create_trip": RISK_WRITE,
    # 写：改/删既有对象、批量 → pending（需用户确认）
    "update_task": RISK_PENDING,
    "update_event": RISK_PENDING,
    "delete_event": RISK_PENDING,
    "forget": RISK_PENDING,
    "correct_memory": RISK_PENDING,
    "apply_trip_to_calendar": RISK_BULK,
}

# 明确单条、可撤销：写工具内部用 changes.create_change_set(apply_now=True)
APPLIED_TOOLS = frozenset({
    "create_task", "create_reminder", "create_event", "remember", "capture_note", "complete_task", "create_trip",
})
# 修改/删除既有对象或批量：写工具内部用 changes.create_change_set(apply_now=False)
PENDING_TOOLS = frozenset({
    "update_task", "update_event", "delete_event", "forget", "correct_memory", "apply_trip_to_calendar",
})
READ_TOOLS = frozenset(name for name, risk in TOOL_RISKS.items() if risk == RISK_READ)
WRITE_TOOLS = frozenset(name for name, risk in TOOL_RISKS.items() if risk != RISK_READ)

GENERAL_TOOL_NAMES: tuple[str, ...] = tuple(TOOL_RISKS.keys())

PROGRESS_LABELS: dict[str, str] = {
    "get_today": "正在查看今天的安排…",
    "list_tasks": "正在查看任务…",
    "get_task": "正在查看任务详情…",
    "list_events": "正在查看日程…",
    "search_records": "正在检索记录…",
    "recall": "正在回忆相关记录…",
    "list_trips": "正在查看行程…",
    "get_trip_summary": "正在查看行程摘要…",
    "create_task": "正在创建任务…",
    "create_reminder": "正在设置提醒…",
    "create_event": "正在创建日程…",
    "remember": "正在记住这件事…",
    "capture_note": "正在记入收件箱…",
    "complete_task": "正在完成任务…",
    "update_task": "正在整理任务修改…",
    "update_event": "正在整理日程修改…",
    "delete_event": "正在整理日程删除…",
    "forget": "正在整理记忆删除…",
    "correct_memory": "正在整理记忆修改…",
    "create_trip": "正在创建行程…",
    "apply_trip_to_calendar": "正在整理行程到日历的变更…",
}


def tool_names(scope: str = "general") -> list[str]:
    """按 scope 返回工具名。当前只有 general（trip 由 travel 能力包自行提供 schema/dispatch）。"""
    if scope in ("general", "", None):
        return list(GENERAL_TOOL_NAMES)
    return []


def tool_risk(name: str) -> str:
    return TOOL_RISKS.get(name, "unknown")


def is_read_tool(name: str) -> bool:
    return name in READ_TOOLS


def requires_confirmation(name: str, args: dict[str, Any] | None = None) -> bool:
    """该工具调用是否必须生成 pending change_set 等用户确认。"""
    return name in PENDING_TOOLS


def should_apply_now(name: str, args: dict[str, Any] | None = None) -> bool:
    return name in APPLIED_TOOLS


def tool_progress_label(name: str, args: dict[str, Any] | None = None) -> str:
    return PROGRESS_LABELS.get(name, f"正在使用工具：{name}…" if name else "正在处理…")


def policy_summary() -> dict[str, Any]:
    return {
        "read": sorted(READ_TOOLS),
        "applied": sorted(APPLIED_TOOLS),
        "pending": sorted(PENDING_TOOLS),
    }
