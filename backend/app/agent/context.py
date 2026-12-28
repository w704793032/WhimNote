"""Agent 上下文装配：当前本地时间/时区/scope/页面上下文 + 提示词文件。

不预先把全库塞进 prompt；结构化状态由模型按需调用读工具获得。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from ..config import get_settings
from ..db import now
from ..prompts import load_prompt
from ..timeutil import get_tz

AGENT_CORE_PROMPT_VERSION = "agent-core-v1"
INBOX_EXTRACT_PROMPT_VERSION = "inbox-extract-v1"

_WEEKDAYS = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
_FALLBACK_SYSTEM = (
    "你是 WhimNote 的个人助理。请按需调用工具读取或写入数据；不编造事实、编号或时间；"
    "信息不足时先问 1–2 个关键问题；回复使用简洁中文 Markdown。"
)


def weekday_cn(dt: datetime) -> str:
    return _WEEKDAYS[dt.weekday()]


def time_context(now_epoch: int | None = None, tz_name: str | None = None) -> dict[str, Any]:
    """当前本地时间上下文（供系统提示与 inbox 抽取 payload 共用）。"""
    settings = get_settings()
    zone_name = tz_name or settings.timezone or "Asia/Shanghai"
    epoch = int(now_epoch) if now_epoch is not None else now()
    dt = datetime.fromtimestamp(epoch, get_tz(zone_name))
    return {
        "now": epoch,
        "local": dt.strftime("%Y-%m-%d %H:%M:%S"),
        "date": dt.strftime("%Y-%m-%d"),
        "time": dt.strftime("%H:%M"),
        "weekday": weekday_cn(dt),
        "timezone": zone_name,
        "iso": dt.isoformat(timespec="seconds"),
    }


def build_system_prompt(
    *,
    scope: str = "general",
    context: Any = None,
    message_text: str | None = None,
    extra_instructions: str = "",
    now_epoch: int | None = None,
) -> str:
    """agent_core_system.md + 服务端注入的当前时间/时区/scope/页面上下文。"""
    settings = get_settings()
    try:
        base = load_prompt("agent_core_system")
    except Exception:  # noqa: BLE001 - 提示词缺失时仍能给出最小可用的规则
        base = _FALLBACK_SYSTEM
    tc = time_context(now_epoch=now_epoch, tz_name=settings.timezone)
    lines = [
        "",
        "【当前上下文（服务端注入，真实可信）】",
        f"- 当前本地时间：{tc['local']}（{tc['weekday']}）",
        f"- 当前日期：{tc['date']}（{tc['weekday']}）",
        f"- 时区：{tc['timezone']}",
        f"- 当前 UTC epoch 秒：{tc['now']}",
        f"- scope：{scope or 'general'}",
    ]
    if context not in (None, "", {}, []):
        text = context if isinstance(context, str) else json.dumps(context, ensure_ascii=False, default=str)
        lines.append("- 页面上下文：" + str(text)[:3000])
    if message_text:
        lines.append("- 关联的原始记录：" + str(message_text)[:1500])
    if extra_instructions:
        lines.append(str(extra_instructions))
    return base.rstrip() + "\n" + "\n".join(lines) + "\n"
