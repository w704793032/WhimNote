"""Agent Core 唯一 LLM 工具循环与对话回合。

run_tool_loop：所有 scope（general / trip / ...）共用的唯一工具循环。
run_turn：general 对话入口：持久化 agent_thread/agent_message，装配 system + 历史，调工具循环。
"""
from __future__ import annotations

import copy
import inspect
import json
import logging
from typing import Any, Awaitable, Callable

from .. import llm
from ..budget import estimate_tokens
from ..config import get_settings
from ..db import next_ulid, now, read_conn
from ..settings_service import get_llm_config as _get_llm_config
from .context import AGENT_CORE_PROMPT_VERSION

logger = logging.getLogger("whimnote.agent.runtime")


class ThreadNotFound(ValueError):
    """对话线程不存在（API 转 404）。"""


# ---------------------------------------------------------------------------
# 工具 schema / 分发 / 事件小工具
# ---------------------------------------------------------------------------


def normalize_tool_schemas(tools: list[Any] | None) -> list[dict[str, Any]]:
    """把工具定义规整为 OpenAI tools 格式（兼容 {name, description, parameters} 扁平写法）。"""
    out: list[dict[str, Any]] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
            out.append(tool)
        elif tool.get("name"):
            out.append({
                "type": "function",
                "function": {
                    "name": str(tool.get("name")),
                    "description": str(tool.get("description") or ""),
                    "parameters": tool.get("parameters") or {"type": "object", "properties": {}},
                },
            })
    return out


def _tool_names(tools: list[dict[str, Any]]) -> set[str]:
    names: set[str] = set()
    for tool in tools:
        fn = tool.get("function") if isinstance(tool.get("function"), dict) else {}
        name = str(fn.get("name") or tool.get("name") or "").strip()
        if name:
            names.add(name)
    return names


def _normalize_dispatch_result(result: Any) -> dict[str, Any]:
    """dispatch 的结果必须是 JSON 化 dict；非 dict 包一层，不可序列化时回错误。"""
    if result is None:
        return {}
    if isinstance(result, dict):
        value: Any = result
    else:
        value = {"result": result}
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"工具结果无法序列化：{exc}"}


async def _call_dispatch(dispatch: Any, name: str, args: dict[str, Any]) -> Any:
    """dispatch(name, args) 或 {name: handler(args)}；均可 sync/async。"""
    if isinstance(dispatch, dict):
        handler = dispatch.get(name)
        if handler is None:
            raise KeyError(f"未知工具：{name}")
        result = handler(args) if callable(handler) else None
    else:
        result = dispatch(name, args)
    if inspect.isawaitable(result):
        result = await result
    return result


async def _emit(on_event: Any, event_type: str, data: dict[str, Any]) -> None:
    if on_event is None or not callable(on_event):
        return
    try:
        result = on_event(event_type, data)
        if inspect.isawaitable(result):
            await result
    except Exception:  # noqa: BLE001 - 进度回调失败不能打断工具循环
        logger.debug("on_event 回调异常（已忽略）", exc_info=True)


# ---------------------------------------------------------------------------
# 上下文预算
# ---------------------------------------------------------------------------


def _context_window(settings: Any) -> int:
    try:
        window = int(_get_llm_config().context_window or getattr(settings, "llm_context_window", 64000) or 64000)
    except Exception:  # noqa: BLE001 - DB 未就绪/配置异常时退回 env 值
        window = int(getattr(settings, "llm_context_window", 64000) or 64000)
    return max(1024, window)


def _shrink_text(text: str, target_chars: int) -> str:
    if len(text) <= target_chars:
        return text
    note = "…（内容过长，已截断）…"
    keep = max(120, int(target_chars) - len(note))
    head = int(keep * 0.65)
    tail = keep - head
    return text[:head] + note + (text[-tail:] if tail > 0 else "")


def fit_messages_to_budget(
    history: list[dict[str, Any]],
    *,
    window: int,
    output_tokens: int = 2048,
    tool_schemas: list[Any] | None = None,
) -> list[dict[str, Any]]:
    """按 token 预算裁剪送往模型的 messages：先丢最旧的整轮历史，再二分缩短当前轮最长内容。

    只返回裁剪后的副本，不改动调用方的完整 history。system 与最近一次用户提问之后的内容始终保留。
    """
    msgs = copy.deepcopy(history)
    reserve = max(256, min(int(output_tokens or 2048), max(256, int(window) // 4)))
    limit = max(256, int(window) - reserve)
    if tool_schemas:
        limit = max(256, limit - estimate_tokens(tool_schemas))
    if estimate_tokens(msgs) <= limit:
        return msgs
    system_msgs = [m for m in msgs if m.get("role") == "system"]
    rest = [m for m in msgs if m.get("role") != "system"]
    last_user = -1
    for idx, msg in enumerate(rest):
        if msg.get("role") == "user":
            last_user = idx
    protected = rest[last_user:] if last_user >= 0 else (rest[-1:] if rest else [])
    older = rest[:last_user] if last_user > 0 else []

    def build() -> list[dict[str, Any]]:
        return system_msgs + older + protected

    # 1) 从最旧的历史轮次开始整轮丢弃
    while older and estimate_tokens(build()) > limit:
        drop = 1
        if older[0].get("role") == "user":
            next_user = next((j for j in range(1, len(older)) if older[j].get("role") == "user"), -1)
            drop = next_user if next_user > 0 else len(older)
        older = older[drop:]
    if estimate_tokens(build()) <= limit:
        return build()
    # 2) 二分缩短当前轮里最长的文本（工具结果 → assistant → user → system）
    candidates = [m for m in (protected + system_msgs) if isinstance(m.get("content"), str) and m.get("content")]
    for _ in range(14):
        if estimate_tokens(build()) <= limit:
            break
        if not candidates:
            break
        biggest = max(candidates, key=lambda m: len(m.get("content") or ""))
        content = biggest.get("content") or ""
        if len(content) <= 220:
            break
        biggest["content"] = _shrink_text(content, max(200, len(content) // 2))
    return build()


# ---------------------------------------------------------------------------
# 唯一 LLM 工具循环
# ---------------------------------------------------------------------------


async def run_tool_loop(
    messages: list[dict[str, Any]],
    tools: list[Any] | None,
    dispatch: Any,
    *,
    task: str = "agent_turn",
    prompt_version: str = "agent-core-v1",
    max_turns: int | None = None,
    tier: str = "strong",
    on_event: Callable[[str, dict[str, Any]], Any] | None = None,
) -> dict[str, Any]:
    """唯一 LLM 工具循环（native function calling；chat_tools 内部自动处理 JSON 降级）。

    返回 {messages, final_text, turns, tool_calls:[{id,name,arguments,result?}], error?}。
    - 每轮把 assistant(tool_calls) 与 role=tool 结果回填；无 tool_calls 的 content 即 final_text；
    - 工具异常/未知工具/参数非 JSON 对象 → {"ok": False, "error": ...} 喂回模型，不抛出；
    - 达到 max_turns 仍有 tool_calls → 用已有结果给出可理解收尾并返回 error="max_turns"；
    - 超出上下文预算 → 裁剪历史；仍超 → 返回 error="context_budget" 的可读收尾；
    - LLMError 向上抛（由调用方决定降级/错误回复）。
    """
    settings = get_settings()
    tool_schemas = normalize_tool_schemas(tools)
    known = _tool_names(tool_schemas)
    limit_turns = int(max_turns or getattr(settings, "agent_max_turns", 6) or 6)
    limit_turns = max(1, min(limit_turns, 24))
    history: list[dict[str, Any]] = []
    for msg in messages or []:
        if isinstance(msg, dict):
            history.append(dict(msg))
        else:
            history.append({"role": "user", "content": str(msg)})
    window = _context_window(settings)
    output_tokens = int(getattr(settings, "llm_max_tokens", 2048) or 2048)
    tool_log: list[dict[str, Any]] = []
    turns = 0
    final_text = ""
    last_content = ""
    error: str | None = None
    while turns < limit_turns:
        outgoing = fit_messages_to_budget(history, window=window, output_tokens=output_tokens, tool_schemas=tool_schemas)
        if estimate_tokens(outgoing) > window:
            error = "context_budget"
            final_text = "上下文内容过长，已超出当前模型的上下文预算。请精简内容或开启新对话后重试。"
            await _emit(on_event, "context_budget", {"turns": turns, "window": window})
            break
        turns += 1
        response = await llm.chat_tools(
            outgoing,
            tool_schemas,
            task=task,
            prompt_version=prompt_version,
            tier=tier,
        )
        content = str(response.get("content") or "")
        calls = response.get("tool_calls") or []
        if not isinstance(calls, list):
            calls = []
        if content.strip():
            last_content = content.strip()
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content}
        if calls:
            serialized_calls: list[dict[str, Any]] = []
            for raw_call in calls:
                if not isinstance(raw_call, dict):
                    continue
                cid = str(raw_call.get("id") or f"call_{next_ulid()}")
                cname = str(raw_call.get("name") or "")
                cargs = raw_call.get("arguments")
                if not isinstance(cargs, dict):
                    cargs = {}
                serialized_calls.append({
                    "id": cid,
                    "type": "function",
                    "function": {"name": cname, "arguments": json.dumps(cargs, ensure_ascii=False)},
                })
            assistant_msg["tool_calls"] = serialized_calls
        history.append(assistant_msg)
        if not calls:
            final_text = content
            await _emit(on_event, "final", {"content": content, "turn": turns})
            break
        await _emit(on_event, "assistant_tool_calls", {
            "turn": turns,
            "calls": [{"id": c.get("id"), "name": c.get("name"), "arguments": c.get("arguments")} for c in calls if isinstance(c, dict)],
        })
        for raw_call in calls:
            if not isinstance(raw_call, dict):
                continue
            cid = str(raw_call.get("id") or f"call_{next_ulid()}")
            cname = str(raw_call.get("name") or "")
            cargs = raw_call.get("arguments")
            if not isinstance(cargs, dict):
                cargs = {}
            log_entry: dict[str, Any] = {"id": cid, "name": cname, "arguments": cargs}
            tool_log.append(log_entry)
            await _emit(on_event, "tool_call", {"id": cid, "name": cname, "arguments": cargs, "turn": turns})
            if raw_call.get("arguments_error"):
                result: dict[str, Any] = {
                    "ok": False,
                    "error": "工具参数不是合法的 JSON 对象：" + str(raw_call.get("arguments_error")) + "；请重新给出合法 JSON 对象参数。",
                }
            elif known and cname not in known:
                result = {"ok": False, "error": f"未知工具：{cname}。可用工具：{', '.join(sorted(known))}"}
            else:
                try:
                    raw_result = await _call_dispatch(dispatch, cname, cargs)
                    result = _normalize_dispatch_result(raw_result)
                except Exception as exc:  # noqa: BLE001 - 工具异常转为结果喂回模型
                    result = {"ok": False, "error": f"工具执行失败：{type(exc).__name__}: {exc}"}
            log_entry["result"] = result
            tool_content = json.dumps(result, ensure_ascii=False, default=str)
            history.append({"role": "tool", "tool_call_id": cid, "name": cname, "content": tool_content})
            ok_flag = bool(result.get("ok", True)) and not result.get("error")
            await _emit(on_event, "tool_result", {"id": cid, "name": cname, "ok": ok_flag, "turn": turns, "error": result.get("error")})
    else:
        closing = "（已到达本轮工具调用上限，先停在这里。已完成的操作见变更卡片；如需继续，请回复「继续」。）"
        if last_content:
            final_text = last_content + "\n\n" + closing
        else:
            final_text = "已完成部分查询或操作，但本轮工具调用达到上限。" + closing
        error = "max_turns"
        await _emit(on_event, "max_turns", {"turns": turns, "limit": limit_turns, "tool_calls": len(tool_log)})
    result_dict: dict[str, Any] = {
        "messages": history,
        "final_text": final_text,
        "turns": turns,
        "tool_calls": tool_log,
    }
    if error:
        result_dict["error"] = error
    return result_dict


# ---------------------------------------------------------------------------
# 对话回合 run_turn
# ---------------------------------------------------------------------------


def _readable_llm_error(exc: Exception) -> str:
    error_type = str(getattr(exc, "error_type", "") or "unknown")
    mapping = {
        "config": "助理还没有配置大模型。请先在「设置 → 大模型」中填写 Base URL、API Key 与模型（或开启 Mock 模式）后再试。",
        "auth": "大模型鉴权失败（API Key 可能无效），请到「设置 → 大模型」检查配置后再试。",
        "rate_limit": "大模型当前请求过于频繁（限流），请稍等一会儿再试。",
        "timeout": "大模型响应超时，请稍后再试。",
        "overload": "大模型服务当前繁忙，请稍后再试。",
        "network": "连接大模型时网络异常，请稍后再试。",
        "tools_unsupported": "当前大模型不支持工具调用，且 JSON action 降级也未成功；请更换支持工具调用的模型后再试。",
        "empty": "大模型返回了空内容，请稍后重试（推理模型可调大 LLM_MAX_TOKENS）。",
    }
    if error_type in mapping:
        return mapping[error_type]
    text = str(exc).strip().replace("\n", " ")
    if len(text) > 240:
        text = text[:240] + "…"
    return f"助理调用大模型失败（{error_type}）：{text}"


def _index_agent_message(message_id: str) -> None:
    try:
        from ..memory import index as memory_index
        memory_index.index_agent_message(message_id)
    except Exception:  # noqa: BLE001 - 索引是派生数据；缺失/失败不影响对话
        logger.debug("索引 agent 消息失败（已忽略）", exc_info=True)


def _get_message_row(message_id: str) -> Any:
    try:
        with read_conn() as conn:
            return conn.execute("SELECT * FROM message WHERE id = ? AND owner_id = ?", (message_id, "local")).fetchone()
    except Exception:  # noqa: BLE001
        return None


async def run_turn(
    *,
    text: str,
    thread_id: str | None = None,
    scope: str = "general",
    ref_id: str | None = None,
    context: Any = None,
    message_id: str | None = None,
) -> dict[str, Any]:
    """执行一轮助理对话并持久化：agent_thread / agent_message / state。

    返回 {thread_id, thread, user_message, assistant_message, reply, change_sets}；
    LLM 异常会变成可读错误回复（HTTP 仍 200），并在结果中带 error_type。
    """
    from .. import changes, events
    from . import context as context_mod
    from . import threads as thread_store
    from . import tools as agent_tools

    cleaned = str(text or "").strip()
    if not cleaned:
        raise ValueError("消息不能为空")
    if len(cleaned) > 20000:
        raise ValueError("消息过长（最多 20000 字）")
    settings = get_settings()
    thread = thread_store.get_thread(thread_id) if thread_id else None
    if thread_id and thread is None:
        raise ThreadNotFound("对话线程不存在")
    if thread is None:
        kind = "trip" if (str(scope or "") == "trip" and ref_id) else "assistant"
        title = cleaned.replace("\n", " ").strip()[:24] or "新对话"
        thread = thread_store.create_thread(kind=kind, title=title, ref_id=ref_id or "")
    tid = thread["id"]
    turn_id = next_ulid()

    inbox_row = _get_message_row(message_id) if message_id else None
    inbox_text = None
    if inbox_row is not None:
        inbox_text = str(inbox_row["text"] or inbox_row["derived_text"] or "")[:1000]

    user_message = thread_store.add_agent_message(thread_id=tid, role="user", content_md=cleaned)
    uid = user_message["id"]
    events.publish("agent_message_created", data={"thread_id": tid, "message_id": uid, "role": "user"})
    _index_agent_message(uid)

    source_refs: list[dict[str, Any]] = [{"type": "agent_message", "id": uid, "quote": cleaned[:80]}]
    if inbox_row is not None:
        source_refs.insert(0, {
            "type": "message",
            "id": message_id,
            "session_id": inbox_row["capture_session_id"],
            "seq": inbox_row["seq"],
            "quote": (inbox_text or "")[:80],
        })

    history = thread_store.recent_messages_for_prompt(
        tid,
        limit=int(getattr(settings, "agent_context_messages", 24) or 24),
        max_chars=int(getattr(settings, "agent_history_chars", 24000) or 24000),
    )
    system_prompt = context_mod.build_system_prompt(scope=scope or "general", context=context, message_text=inbox_text)
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}] + history

    ctx = agent_tools.ToolContext(
        thread_id=tid,
        user_message_id=uid,
        turn_id=turn_id,
        message_id=message_id,
        scope=str(scope or "general"),
        source_refs=source_refs,
    )

    async def _dispatch(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return await agent_tools.dispatch_general(name, args, ctx)

    async def _on_event(event_type: str, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            data = {}
        if event_type == "tool_call":
            label = agent_tools.tool_progress_label(str(data.get("name") or ""))
            events.publish("agent_progress", data={"thread_id": tid, "label": label, "tool": data.get("name"), "stage": "tool_call"})
        elif event_type == "assistant_tool_calls":
            events.publish("agent_progress", data={"thread_id": tid, "label": "正在整理下一步…", "stage": "thinking"})

    events.publish("agent_progress", data={"thread_id": tid, "label": "正在思考…", "stage": "start"})
    error_type: str | None = None
    try:
        loop_result = await run_tool_loop(
            messages,
            agent_tools.general_tool_schemas(),
            _dispatch,
            task="agent_turn",
            prompt_version=AGENT_CORE_PROMPT_VERSION,
            tier="strong",
            on_event=_on_event,
        )
        reply = str(loop_result.get("final_text") or "").strip()
        if not reply:
            reply = "（助理没有返回文本内容）"
    except llm.LLMError as exc:
        error_type = str(exc.error_type or "unknown")
        reply = _readable_llm_error(exc)
    except Exception as exc:  # noqa: BLE001 - 对话入口不 500：给可读错误回复
        logger.exception("run_turn 执行失败")
        error_type = "unknown"
        reply = f"抱歉，助理处理这次请求时出错了：{str(exc)[:200]}。请稍后重试。"

    change_sets: list[dict[str, Any]] = []
    for change_id in list(ctx.change_set_ids):
        cs = changes.get_change_set(change_id)
        if cs is not None:
            change_sets.append(cs)
    change_ids = [cs["id"] for cs in change_sets]
    citations = list(ctx.citations)[:20]

    assistant_message = thread_store.add_agent_message(
        thread_id=tid,
        role="assistant",
        content_md=reply,
        citations=citations,
        change_set_ids=change_ids,
    )
    events.publish("agent_message_created", data={"thread_id": tid, "message_id": assistant_message["id"], "role": "assistant"})

    state_patch: dict[str, Any] = {
        "scope": str(scope or "general"),
        "last_turn_id": turn_id,
        "last_user_message_id": uid,
        "last_assistant_message_id": assistant_message["id"],
        "last_turn_at": now(),
    }
    if error_type:
        state_patch["last_error_type"] = error_type
    updated_thread = thread_store.update_thread_state(tid, state_patch)

    result: dict[str, Any] = {
        "thread_id": tid,
        "thread": updated_thread,
        "user_message": user_message,
        "assistant_message": assistant_message,
        "reply": reply,
        "change_sets": change_sets,
    }
    if error_type:
        result["error_type"] = error_type
    return result
