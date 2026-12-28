"""agent.runtime 离线测试：唯一工具循环（run_tool_loop）+ 对话回合（run_turn）。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app import budget, changes, llm
from app.agent import runtime, threads as thread_store
from app.db import read_conn
from test_agent_helpers import agent_db, fake_services  # noqa: F401 - pytest fixtures


def _fn(name: str) -> dict:
    return {"type": "function", "function": {"name": name, "description": name, "parameters": {"type": "object", "properties": {}}}}


def _tool_call(call_id: str, name: str, arguments: dict, **extra) -> dict:
    call = {"id": call_id, "name": name, "arguments": arguments}
    call.update(extra)
    return call


def _resp(content: str = "", *, tool_calls: list[dict] | None = None) -> dict:
    return {
        "content": content,
        "tool_calls": tool_calls or [],
        "finish_reason": "tool_calls" if tool_calls else "stop",
        "usage": {},
        "model": "fake",
    }


def _script(monkeypatch, responses: list):
    """把 llm.chat_tools 换成脚本化 fake；记录每次收到的 messages/kwargs 与剩余响应。"""
    state = {"calls": [], "kwargs": [], "remaining": list(responses)}

    async def fake_chat_tools(messages, tools, **kwargs):
        state["calls"].append([dict(m) for m in messages])
        state["kwargs"].append(kwargs)
        if not state["remaining"]:
            raise AssertionError("chat_tools 脚本响应已用尽")
        item = state["remaining"].pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(llm, "chat_tools", fake_chat_tools)
    return state


# ---------------------------------------------------------------------------
# run_tool_loop
# ---------------------------------------------------------------------------


def test_run_tool_loop_final_without_tools(agent_db, monkeypatch):
    state = _script(monkeypatch, [_resp("你好，我是助理")])
    events: list[tuple[str, dict]] = []
    dispatch_calls: list = []

    async def dispatch(name, args):
        dispatch_calls.append((name, args))
        return {"ok": True}

    result = asyncio.run(runtime.run_tool_loop(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        [], dispatch, task="agent_turn", prompt_version="pv-test",
        on_event=lambda etype, data: events.append((etype, data)),
    ))
    assert result["turns"] == 1
    assert result["final_text"] == "你好，我是助理"
    assert result["tool_calls"] == []
    assert "error" not in result
    assert [m["role"] for m in result["messages"]] == ["system", "user", "assistant"]
    assert dispatch_calls == []
    assert [e[0] for e in events] == ["final"]
    assert state["kwargs"][0]["task"] == "agent_turn"
    assert state["kwargs"][0]["prompt_version"] == "pv-test"


def test_run_tool_loop_tool_then_final_and_event_callback(agent_db, monkeypatch):
    state = _script(monkeypatch, [
        _resp(tool_calls=[_tool_call("c1", "echo", {"x": 1})]),
        _resp("完成了"),
    ])
    dispatched: list = []
    events: list = []

    async def dispatch(name, args):
        dispatched.append((name, args))
        return {"ok": True, "got": args}

    def on_event(etype, data):
        events.append((etype, data))

    result = asyncio.run(runtime.run_tool_loop(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        [_fn("echo")], dispatch, on_event=on_event,
    ))
    assert result["turns"] == 2
    assert result["final_text"] == "完成了"
    assert dispatched == [("echo", {"x": 1})]
    assert len(result["tool_calls"]) == 1
    log = result["tool_calls"][0]
    assert log["id"] == "c1" and log["name"] == "echo" and log["arguments"] == {"x": 1}
    assert log["result"] == {"ok": True, "got": {"x": 1}}
    roles = [m["role"] for m in result["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    assistant_tool_msg = result["messages"][2]
    assert assistant_tool_msg["tool_calls"][0]["id"] == "c1"
    assert assistant_tool_msg["tool_calls"][0]["function"]["name"] == "echo"
    tool_msg = result["messages"][3]
    assert tool_msg["tool_call_id"] == "c1" and tool_msg["name"] == "echo"
    assert "got" in tool_msg["content"]
    # 第二次 LLM 调用能看到 tool 结果
    assert [m["role"] for m in state["calls"][1]] == ["system", "user", "assistant", "tool"]
    event_names = [e[0] for e in events]
    assert event_names == ["assistant_tool_calls", "tool_call", "tool_result", "final"]
    assert events[1][1]["name"] == "echo" and events[2][1]["ok"] is True


def test_run_tool_loop_dispatch_exception_becomes_tool_error(agent_db, monkeypatch):
    _script(monkeypatch, [
        _resp(tool_calls=[_tool_call("c1", "boom", {})]),
        _resp("工具失败了"),
    ])
    events: list = []

    async def dispatch(name, args):
        raise RuntimeError("boom! 服务炸了")

    result = asyncio.run(runtime.run_tool_loop(
        [{"role": "user", "content": "hi"}], [_fn("boom")], dispatch,
        on_event=lambda etype, data: events.append((etype, data)),
    ))
    assert result["turns"] == 2
    assert result["final_text"] == "工具失败了"
    tool_result = result["tool_calls"][0]["result"]
    assert tool_result["ok"] is False
    assert "boom!" in tool_result["error"]
    tool_msgs = [m for m in result["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 1 and "工具执行失败" in tool_msgs[0]["content"]
    tool_result_event = [e for e in events if e[0] == "tool_result"][0]
    assert tool_result_event[1]["ok"] is False


def test_run_tool_loop_unknown_tool_and_bad_arguments_do_not_dispatch(agent_db, monkeypatch):
    _script(monkeypatch, [
        _resp(tool_calls=[
            _tool_call("c1", "nope", {}),
            _tool_call("c2", "echo", {}, arguments_error="bad json", raw_arguments="{oops"),
        ]),
        _resp("收到错误了"),
    ])
    dispatched: list = []

    async def dispatch(name, args):
        dispatched.append((name, args))
        return {"ok": True}

    result = asyncio.run(runtime.run_tool_loop([{"role": "user", "content": "hi"}], [_fn("echo")], dispatch))
    assert dispatched == []
    assert result["turns"] == 2
    r1, r2 = result["tool_calls"][0]["result"], result["tool_calls"][1]["result"]
    assert r1["ok"] is False and "未知工具" in r1["error"]
    assert r2["ok"] is False and "JSON" in r2["error"]
    tool_msgs = [m for m in result["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 2
    assert tool_msgs[0]["tool_call_id"] == "c1" and tool_msgs[1]["tool_call_id"] == "c2"


def test_run_tool_loop_max_turns_graceful(agent_db, monkeypatch):
    state = _script(monkeypatch, [
        _resp(tool_calls=[_tool_call("c1", "echo", {"n": 1})]),
        _resp(tool_calls=[_tool_call("c2", "echo", {"n": 2})]),
    ])
    events: list = []

    async def dispatch(name, args):
        return {"ok": True}

    result = asyncio.run(runtime.run_tool_loop(
        [{"role": "user", "content": "hi"}], [_fn("echo")], dispatch, max_turns=2,
        on_event=lambda etype, data: events.append((etype, data)),
    ))
    assert len(state["calls"]) == 2
    assert result["turns"] == 2
    assert result["error"] == "max_turns"
    assert "上限" in result["final_text"]
    assert len(result["tool_calls"]) == 2
    assert "max_turns" in [e[0] for e in events]
    assert result["messages"][-1]["role"] == "tool"


def test_run_tool_loop_propagates_llm_error(agent_db, monkeypatch):
    _script(monkeypatch, [llm.LLMError("鉴权失败", error_type="auth")])

    async def dispatch(name, args):
        return {"ok": True}

    with pytest.raises(llm.LLMError) as excinfo:
        asyncio.run(runtime.run_tool_loop([{"role": "user", "content": "hi"}], [_fn("echo")], dispatch))
    assert excinfo.value.error_type == "auth"


def test_fit_messages_to_budget_drops_old_truncates_tool_and_keeps_original():
    history = [
        {"role": "system", "content": "系统提示" * 60},
        {"role": "user", "content": "旧问题" * 120},
        {"role": "assistant", "content": "旧回答" * 120},
        {"role": "user", "content": "当前问题" * 100},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "x", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "x", "content": "结果" * 2500},
    ]
    out = runtime.fit_messages_to_budget(history, window=1200, output_tokens=200)
    assert out[0]["role"] == "system"
    current_user = [m for m in out if m.get("role") == "user"][-1]["content"]
    assert "当前问题" in current_user  # 当前轮内容被缩短时保留开头
    assert not any("旧问题" in (m.get("content") or "") for m in out)
    assert budget.estimate_tokens(out) <= 1200
    tool_msg = [m for m in out if m.get("role") == "tool"][0]
    assert "已截断" in tool_msg["content"]
    assert history[5]["content"] == "结果" * 2500  # 原 history 不被修改


def test_run_tool_loop_context_budget_returns_graceful_error(agent_db, monkeypatch):
    monkeypatch.setattr(runtime, "_get_llm_config", lambda: SimpleNamespace(context_window=1024))
    monkeypatch.setattr(llm, "get_settings", lambda: runtime.get_settings().model_copy(update={"llm_max_tokens": 256}))

    async def explode(*args, **kwargs):
        raise AssertionError("超出上下文预算时不应再调用 LLM")

    monkeypatch.setattr(llm, "chat_tools", explode)
    packed = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    for i in range(40):
        packed.append({"role": "assistant", "content": "a" * 100})
        packed.append({"role": "tool", "tool_call_id": f"c{i}", "name": "x", "content": "b" * 100})

    async def dispatch(name, args):
        return {"ok": True}

    result = asyncio.run(runtime.run_tool_loop(packed, [_fn("x")], dispatch, max_turns=2))
    assert result["error"] == "context_budget"
    assert "上下文" in result["final_text"]
    assert result["turns"] == 0
    assert result["tool_calls"] == []


# ---------------------------------------------------------------------------
# run_turn
# ---------------------------------------------------------------------------


def test_run_turn_persists_messages_state_and_change_sets(agent_db, fake_services, monkeypatch):
    state = _script(monkeypatch, [
        _resp(tool_calls=[_tool_call("c1", "create_task", {"title": "交周报", "remind_at": "2026-12-27T15:00:00+08:00"})]),
        _resp("已创建任务《交周报》，提醒时间 2026-12-27（星期日）15:00，可在卡片中撤销。"),
    ])
    result = asyncio.run(runtime.run_turn(
        text="明天下午 3 点提醒我交周报", context={"page": "today"},
    ))
    assert state["remaining"] == []
    assert result["reply"].startswith("已创建任务《交周报》")
    assert result["thread_id"] == result["thread"]["id"]
    assert result["user_message"]["role"] == "user"
    assert result["user_message"]["content_md"] == "明天下午 3 点提醒我交周报"
    assert result["assistant_message"]["role"] == "assistant"
    assert result["assistant_message"]["content_md"] == result["reply"]
    assert len(result["change_sets"]) == 2
    task_cs, reminder_cs = result["change_sets"]
    assert task_cs["status"] == "applied" and reminder_cs["status"] == "applied"
    assert [cs["origin"] for cs in result["change_sets"]] == ["assistant", "assistant"]
    task = task_cs["items"][0]["after"]
    reminder = reminder_cs["items"][0]["after"]
    assert task["title"] == "交周报"
    assert reminder["task_id"] == task["id"]
    assert reminder["remind_at"] == 1798354800  # 2026-12-27 15:00 +08:00
    assert result["assistant_message"]["change_set_ids"] == [task_cs["id"], reminder_cs["id"]]
    assert task["id"] in fake_services.tasks
    assert reminder["id"] in fake_services.reminders
    # 持久化：线程 state、两条消息、change_set 归属
    with read_conn() as conn:
        thread_row = conn.execute("SELECT * FROM agent_thread WHERE id = ?", (result["thread_id"],)).fetchone()
        msgs = conn.execute("SELECT role, content_md FROM agent_message WHERE thread_id = ? ORDER BY rowid ASC", (result["thread_id"],)).fetchall()
        cs_rows = conn.execute("SELECT * FROM change_set WHERE thread_id = ? ORDER BY rowid ASC", (result["thread_id"],)).fetchall()
    assert thread_row is not None and thread_row["kind"] == "assistant"
    assert result["thread"]["state"]["scope"] == "general"
    assert result["thread"]["state"]["last_user_message_id"] == result["user_message"]["id"]
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content_md"] == result["reply"]
    assert len(cs_rows) == 2 and all(r["idempotency_key"] for r in cs_rows)
    assert any(r["idempotency_key"].endswith(":task") for r in cs_rows)
    assert any(r["idempotency_key"].endswith(":reminder") for r in cs_rows)
    # 第一轮 LLM 看到 system（含注入时间/上下文）+ user；第二轮看到 role=tool 回填
    first_messages = state["calls"][0]
    system_text = first_messages[0]["content"]
    assert first_messages[0]["role"] == "system"
    assert "当前本地时间" in system_text and "Asia/Shanghai" in system_text
    assert "scope：general" in system_text
    assert "today" in system_text
    assert first_messages[-1]["role"] == "user" and first_messages[-1]["content"] == "明天下午 3 点提醒我交周报"
    assert [m["role"] for m in state["calls"][1]] == ["system", "user", "assistant", "tool"]
    # 索引 user 消息
    assert ("agent", result["user_message"]["id"]) in fake_services.indexed
    # 撤销任务 → 关联提醒也被收尾（done）
    undone = changes.undo_change_set(task_cs["id"])
    assert undone["status"] == "undone"
    assert fake_services.tasks[task["id"]]["status"] == "cancelled"
    assert fake_services.reminders[reminder["id"]]["status"] == "done"


def test_run_turn_existing_thread_includes_history(agent_db, monkeypatch):
    state = _script(monkeypatch, [_resp("第一轮回复"), _resp("第二轮回复")])
    first = asyncio.run(runtime.run_turn(text="第一轮问题"))
    tid = first["thread_id"]
    second = asyncio.run(runtime.run_turn(text="第二轮问题", thread_id=tid))
    assert second["thread_id"] == tid
    assert second["reply"] == "第二轮回复"
    assert len(state["calls"]) == 2
    second_messages = state["calls"][1]
    contents = [m["content"] for m in second_messages if m["role"] in ("user", "assistant")]
    assert contents == ["第一轮问题", "第一轮回复", "第二轮问题"]
    thread = thread_store.get_thread(tid)
    assert thread["message_count"] == 4
    messages = thread_store.get_thread_messages(tid)
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert messages[1]["content_md"] == "第一轮回复"
    assert second["thread"]["state"]["last_user_message_id"] == second["user_message"]["id"]


def test_run_turn_llm_error_becomes_readable_reply(agent_db, monkeypatch):
    _script(monkeypatch, [llm.LLMError("LLM 未配置：请设置", error_type="config")])
    result = asyncio.run(runtime.run_turn(text="帮我查一下今天安排"))
    assert "error_type" in result and result["error_type"] == "config"
    assert "配置" in result["reply"] and "设置" in result["reply"]
    assert result["change_sets"] == []
    assert result["assistant_message"]["content_md"] == result["reply"]
    assert result["thread"]["state"]["last_error_type"] == "config"
    messages = thread_store.get_thread_messages(result["thread_id"])
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert "未配置" not in result["reply"] or "大模型" in result["reply"]


def test_run_turn_validates_inputs_and_missing_thread(agent_db):
    with pytest.raises(ValueError):
        asyncio.run(runtime.run_turn(text="   "))
    with pytest.raises(runtime.ThreadNotFound):
        asyncio.run(runtime.run_turn(text="hi", thread_id="NOPE_THREAD"))


def test_run_turn_with_inbox_message_source_refs(agent_db, fake_services, monkeypatch):
    from app.agent import inbox as inbox_mod

    created = inbox_mod.create_inbox_message("周五前提醒我交报告")
    mid = created["message"]["id"]
    state = _script(monkeypatch, [
        _resp(tool_calls=[_tool_call("c1", "create_task", {"title": "交报告", "due_at": "2026-12-31T18:00:00+08:00"})]),
        _resp("已创建任务《交报告》，截止 2026-12-31（星期四）18:00。"),
    ])
    result = asyncio.run(runtime.run_turn(text="把这条变成任务", message_id=mid))
    assert result["change_sets"] and result["change_sets"][0]["message_id"] == mid
    refs = result["change_sets"][0]["source_refs"]
    ref_types = [r.get("type") for r in refs]
    assert "message" in ref_types and "agent_message" in ref_types
    msg_ref = [r for r in refs if r.get("type") == "message"][0]
    assert msg_ref["id"] == mid and "交报告" in msg_ref["quote"]
    system_text = state["calls"][0][0]["content"]
    assert "关联的原始记录" in system_text and "周五前提醒我交报告" in system_text


def test_run_turn_progress_events_published(agent_db, fake_services, monkeypatch):
    from app import events

    events.reset()
    _script(monkeypatch, [
        _resp(tool_calls=[_tool_call("c1", "list_tasks", {"view": "today"})]),
        _resp("今天的任务看完了"),
    ])
    result = asyncio.run(runtime.run_turn(text="今天有什么任务"))
    recent = events.recent_events(limit=100)
    types = [e["type"] for e in recent]
    assert "agent_message_created" in types
    assert "agent_progress" in types
    progress = [e for e in recent if e["type"] == "agent_progress"]
    assert any(e["data"].get("label") == "正在思考…" for e in progress)
    assert any("任务" in (e["data"].get("label") or "") for e in progress)
    assert all(e["data"].get("thread_id") == result["thread_id"] for e in progress)
    created = [e for e in recent if e["type"] == "agent_message_created"]
    assert {e["data"]["role"] for e in created} == {"user", "assistant"}


def test_run_tool_loop_dispatch_as_dict(agent_db, monkeypatch):
    state = {"queue": [_resp(tool_calls=[_tool_call("c1", "echo", {"a": 1})]), _resp("done")]}

    async def fake_chat_tools(messages, tools, **kwargs):
        return state["queue"].pop(0)

    monkeypatch.setattr(llm, "chat_tools", fake_chat_tools)
    result = asyncio.run(runtime.run_tool_loop(
        [{"role": "user", "content": "hi"}], [_fn("echo")], {"echo": lambda args: {"ok": True, "args": args}},
    ))
    assert result["turns"] == 2
    assert result["final_text"] == "done"
    assert result["tool_calls"][0]["result"] == {"ok": True, "args": {"a": 1}}
