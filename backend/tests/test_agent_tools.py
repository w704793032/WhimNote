"""agent.tools 离线测试：21 个通用工具、change_set 策略（applied/pending）、懒导入与错误处理。"""
from __future__ import annotations

import asyncio

import pytest

from app import changes
from app.agent import policy, tools
from app.agent.tools import ServiceUnavailable, ToolContext, dispatch_general
from app.db import next_ulid, read_conn
from app.timeutil import to_epoch
from test_agent_helpers import agent_db, fake_services  # noqa: F401 - pytest fixtures


def _ctx() -> ToolContext:
    # 每次调用用新的 turn_id，避免共享测试 DB 下 idempotency_key 撞车（真实 run_turn 每回合也生成新 ULID）
    return ToolContext(
        thread_id="TH_TEST", user_message_id="AM_TEST", turn_id=next_ulid(),
        source_refs=[{"type": "agent_message", "id": "AM_TEST", "quote": "测试原文"}],
    )


def _call(name: str, args: dict, ctx: ToolContext | None = None) -> dict:
    return asyncio.run(dispatch_general(name, args, ctx or _ctx()))


def test_registry_schemas_and_policy():
    schemas = tools.general_tool_schemas()
    names = [s["function"]["name"] for s in schemas]
    assert len(names) == 21
    assert set(names) == set(policy.GENERAL_TOOL_NAMES) == set(tools.handler_names())
    assert names[:8] == ["get_today", "list_tasks", "get_task", "list_events", "search_records", "list_trips", "get_trip_summary", "recall"]
    assert set(names[8:]) == {
        "create_task", "create_reminder", "create_event", "remember", "capture_note", "complete_task",
        "update_task", "update_event", "delete_event", "forget", "correct_memory", "create_trip", "apply_trip_to_calendar",
    }
    for schema in schemas:
        assert schema["type"] == "function"
        fn = schema["function"]
        assert fn["description"] and fn["parameters"]["type"] == "object"
        assert isinstance(fn["parameters"]["properties"], dict)
    # 返回深拷贝，调用方改动不影响注册表
    schemas[0]["function"]["name"] = "hacked"
    assert tools.general_tool_schemas()[0]["function"]["name"] == "get_today"
    # policy
    for name in names[:8]:
        assert policy.tool_risk(name) == policy.RISK_READ and policy.is_read_tool(name)
    assert policy.requires_confirmation("update_task") and policy.requires_confirmation("apply_trip_to_calendar")
    assert not policy.requires_confirmation("create_task") and policy.should_apply_now("create_task")
    assert policy.should_apply_now("remember") and policy.should_apply_now("capture_note")
    assert "任务" in policy.tool_progress_label("create_task")
    # dispatch 基础校验
    unknown = _call("nope", {})
    assert unknown["ok"] is False and "未知工具" in unknown["error"]
    bad_args = asyncio.run(dispatch_general("get_today", ["x"]))
    assert bad_args["ok"] is False and "JSON 对象" in bad_args["error"]


def test_create_task_applied_source_refs_and_undo(agent_db, fake_services):
    ctx = _ctx()
    res = _call("create_task", {
        "title": "写周报", "detail": "含本周进展", "priority": 2, "project": "工作",
        "due_at": "2026-12-27T18:00:00+08:00", "counterparty": "老王",
    }, ctx)
    assert res["ok"] is True and res["status"] == "applied"
    assert res["change_set_id"] in res["change_set_ids"]
    task = res["task"]
    assert task["id"] in fake_services.tasks
    assert task["title"] == "写周报" and task["detail"] == "含本周进展"
    assert task["priority"] == 2 and task["project"] == "工作" and task["counterparty"] == "老王"
    assert task["due_at"] == to_epoch("2026-12-27T18:00:00+08:00")
    assert task["source_refs"][0]["type"] == "agent_message"
    assert "2026-12-27" in res["message"] and "可撤销" in res["message"]
    cs = changes.get_change_set(res["change_set_id"])
    assert cs["origin"] == "assistant" and cs["status"] == "applied"
    assert cs["thread_id"] == "TH_TEST"
    assert cs["source_refs"] == [{"type": "agent_message", "id": "AM_TEST", "quote": "测试原文"}]
    item = cs["items"][0]
    assert item["action"] == "create" and item["object_type"] == "task" and item["object_id"] == task["id"]
    assert item["after"]["title"] == "写周报"
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM change_set WHERE id = ?", (res["change_set_id"],)).fetchone()
    assert row["idempotency_key"] == f"TH_TEST:{ctx.turn_id}:1:task"
    # 撤销 → 任务软删 cancelled
    undone = changes.undo_change_set(res["change_set_id"])
    assert undone["status"] == "undone"
    assert fake_services.tasks[task["id"]]["status"] == "cancelled"


def test_create_task_with_reminder_creates_two_applied_sets(agent_db, fake_services):
    ctx = _ctx()
    res = _call("create_task", {
        "title": "交报告", "remind_at": "2026-12-27T15:00:00+08:00", "reminder_text": "交报告提醒",
    }, ctx)
    assert res["ok"] is True and res["status"] == "applied"
    assert len(res["change_set_ids"]) == 2
    assert res["change_set_id"] == res["change_set_ids"][1]
    task, reminder = res["task"], res["reminder"]
    assert task["id"] in fake_services.tasks and reminder["id"] in fake_services.reminders
    assert reminder["task_id"] == task["id"]
    assert reminder["text"] == "交报告提醒"
    assert reminder["remind_at"] == to_epoch("2026-12-27T15:00:00+08:00")
    assert reminder["next_fire_at"] == reminder["remind_at"]
    assert res["remind_at_local"].startswith("2026-12-27T15:00:00")
    assert "2026-12-27" in res["message"]
    first_cs = changes.get_change_set(res["change_set_ids"][0])
    second_cs = changes.get_change_set(res["change_set_ids"][1])
    assert first_cs["status"] == "applied" and second_cs["status"] == "applied"
    assert first_cs["items"][0]["object_type"] == "task"
    assert second_cs["items"][0]["object_type"] == "reminder"
    assert second_cs["items"][0]["after"]["task_id"] == task["id"]
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT idempotency_key FROM change_set WHERE thread_id = 'TH_TEST' AND idempotency_key LIKE ? ORDER BY rowid",
            (f"TH_TEST:{ctx.turn_id}:%",),
        ).fetchall()
    keys = [r["idempotency_key"] for r in rows]
    assert keys == [f"TH_TEST:{ctx.turn_id}:1:task", f"TH_TEST:{ctx.turn_id}:1:reminder"]
    # 撤销任务 → 关联提醒自动 done
    changes.undo_change_set(first_cs["id"])
    assert fake_services.tasks[task["id"]]["status"] == "cancelled"
    assert fake_services.reminders[reminder["id"]]["status"] == "done"
    # 无效 remind_at 时不应创建任务（先校验再写）
    bad = _call("create_task", {"title": "坏提醒", "remind_at": "not-a-date"})
    assert bad["ok"] is False and "remind_at" in bad["error"]
    assert not any(t["title"] == "坏提醒" for t in fake_services.tasks.values())
    # 空标题校验
    assert _call("create_task", {"title": "   "})["ok"] is False
    assert _call("create_task", {"title": "x", "kind": "bogus"})["ok"] is False
    assert _call("create_task", {"title": "x", "priority": 9})["ok"] is False


def test_create_reminder_and_remember_applied(agent_db, fake_services):
    reminder = _call("create_reminder", {"text": "喝水", "remind_at": 1798354800, "recurrence_rule": "FREQ=DAILY;COUNT=3"})
    assert reminder["ok"] is True and reminder["status"] == "applied"
    assert reminder["reminder"]["remind_at"] == 1798354800
    assert reminder["reminder"]["recurrence_rule"] == "FREQ=DAILY;COUNT=3"
    assert reminder["remind_at_local"].startswith("2026-12-27T15:00:00")
    assert "2026-12-27" in reminder["message"] and "可撤销" in reminder["message"]
    assert _call("create_reminder", {"text": "x"})["ok"] is False
    assert _call("create_reminder", {"text": "x", "remind_at": "??"})["ok"] is False
    mem = _call("remember", {"content": "用户喜欢靠窗座位", "kind": "preference", "subject": "座位"})
    assert mem["ok"] is True and mem["status"] == "applied"
    memory = mem["memory"]
    assert memory["kind"] == "preference" and memory["subject"] == "座位"
    assert fake_services.memories[memory["id"]]["content"] == "用户喜欢靠窗座位"
    assert "记住" in mem["message"] and "可撤销" in mem["message"]
    assert _call("remember", {"content": ""})["ok"] is False
    assert _call("remember", {"content": "x", "kind": "bogus"})["ok"] is False


def test_create_event_conflict_pending_then_confirm_and_undo(agent_db, fake_services):
    first = _call("create_event", {
        "title": "周会", "start_at": "2026-12-28T10:00:00+08:00", "end_at": "2026-12-28T11:00:00+08:00",
        "location": "会议室", "notes": "带周报",
    })
    assert first["ok"] is True and first["status"] == "applied"
    assert first["event"]["id"] in fake_services.events
    assert first["event"]["all_day"] == 0 and first["event"]["location"] == "会议室"
    assert len(fake_services.events) == 1
    assert "2026-12-28" in first["message"]
    # 冲突 → pending，且不写入
    second = _call("create_event", {"title": "评审", "start_at": "2026-12-28T10:30:00+08:00"})
    assert second["ok"] is True and second["status"] == "pending"
    assert second["conflicts"] and len(second["conflicts"]) == 1
    assert "待确认" in second["message"] or "确认" in second["message"]
    assert len(fake_services.events) == 1
    cs = changes.get_change_set(second["change_set_id"])
    assert cs["status"] == "pending" and cs["origin"] == "assistant"
    after = cs["items"][0]["after"]
    assert after["title"] == "评审"
    assert after["end_at"] == after["start_at"] + 3600  # 缺省结束 = +1h
    confirmed = changes.confirm_change_set(cs["id"])
    assert confirmed["status"] == "applied" and len(fake_services.events) == 2
    # 撤销创建 → 删除该日程
    changes.undo_change_set(cs["id"])
    assert len(fake_services.events) == 1
    # 参数校验
    assert _call("create_event", {"title": "x", "start_at": "2026-12-28T12:00:00+08:00", "end_at": "2026-12-28T11:00:00+08:00"})["ok"] is False
    assert _call("create_event", {"title": "x", "start_at": "nope"})["ok"] is False


def test_update_task_pending_then_confirm_and_undo(agent_db, fake_services):
    created = _call("create_task", {"title": "旧标题", "detail": "旧详情"})
    tid = created["task"]["id"]
    upd = _call("update_task", {"task_id": tid, "title": "新标题", "due_at": "2026-12-30T09:00:00+08:00"})
    assert upd["ok"] is True and upd["status"] == "pending"
    assert "待确认" in upd["message"]
    assert fake_services.tasks[tid]["title"] == "旧标题"  # 未确认前不落库
    cs = changes.get_change_set(upd["change_set_id"])
    assert cs["status"] == "pending"
    item = cs["items"][0]
    assert item["action"] == "update" and item["object_id"] == tid
    assert item["before"]["title"] == "旧标题"
    assert item["after"] == {"title": "新标题", "due_at": to_epoch("2026-12-30T09:00:00+08:00")}
    changes.confirm_change_set(cs["id"])
    assert fake_services.tasks[tid]["title"] == "新标题"
    assert fake_services.tasks[tid]["due_at"] == to_epoch("2026-12-30T09:00:00+08:00")
    changes.undo_change_set(cs["id"])
    assert fake_services.tasks[tid]["title"] == "旧标题"
    assert fake_services.tasks[tid]["due_at"] is None
    assert _call("update_task", {"task_id": tid})["ok"] is False
    assert _call("update_task", {"task_id": "NOPE", "title": "x"})["ok"] is False
    assert _call("update_task", {"task_id": tid, "status": "bogus"})["ok"] is False


def test_complete_task_applied_and_undo(agent_db, fake_services):
    created = _call("create_task", {"title": "买牛奶"})
    tid = created["task"]["id"]
    done = _call("complete_task", {"task_id": tid})
    assert done["ok"] is True and done["status"] == "applied"
    assert fake_services.tasks[tid]["status"] == "done" and fake_services.tasks[tid]["completed_at"]
    assert "可撤销" in done["message"]
    changes.undo_change_set(done["change_set_id"])
    assert fake_services.tasks[tid]["status"] == "todo" and fake_services.tasks[tid]["completed_at"] is None
    assert _call("complete_task", {"task_id": "NOPE"})["ok"] is False


def test_update_event_and_delete_event_pending(agent_db, fake_services):
    first = _call("create_event", {"title": "原会议", "start_at": "2026-12-28T09:00:00+08:00", "end_at": "2026-12-28T10:00:00+08:00"})
    eid = first["event"]["id"]
    upd = _call("update_event", {"event_id": eid, "title": "新会议", "start_at": "2026-12-28T14:00:00+08:00", "end_at": "2026-12-28T15:00:00+08:00"})
    assert upd["ok"] is True and upd["status"] == "pending"
    assert fake_services.events[eid]["title"] == "原会议"
    changes.confirm_change_set(upd["change_set_id"])
    assert fake_services.events[eid]["title"] == "新会议"
    assert fake_services.events[eid]["start_at"] == to_epoch("2026-12-28T14:00:00+08:00")
    changes.undo_change_set(upd["change_set_id"])
    assert fake_services.events[eid]["title"] == "原会议"
    assert fake_services.events[eid]["start_at"] == to_epoch("2026-12-28T09:00:00+08:00")
    # delete 待确认 → 确认删除 → 撤销恢复（新 id）
    dele = _call("delete_event", {"event_id": eid})
    assert dele["ok"] is True and dele["status"] == "pending"
    assert eid in fake_services.events
    changes.confirm_change_set(dele["change_set_id"])
    assert eid not in fake_services.events
    changes.undo_change_set(dele["change_set_id"])
    assert any(e["title"] == "原会议" for e in fake_services.events.values())
    assert _call("delete_event", {"event_id": eid})["ok"] is False
    assert _call("update_event", {"event_id": eid, "end_at": "2026-12-27T00:00:00+08:00"})["ok"] is False


def test_forget_and_correct_memory_pending(agent_db, fake_services):
    mem = _call("remember", {"content": "用户喜欢靠窗座位", "kind": "preference", "subject": "座位"})["memory"]
    mid = mem["id"]
    forget = _call("forget", {"memory_id": mid})
    assert forget["ok"] is True and forget["status"] == "pending"
    assert fake_services.memories[mid]["status"] == "active"
    rejected = changes.reject_change_set(forget["change_set_id"])
    assert rejected["status"] == "rejected" and fake_services.memories[mid]["status"] == "active"
    forget2 = _call("forget", {"memory_id": mid})
    assert forget2["status"] == "pending"
    changes.confirm_change_set(forget2["change_set_id"])
    assert fake_services.memories[mid]["status"] == "deleted"
    assert _call("forget", {"memory_id": "NOPE"})["ok"] is False
    # correct：content 变化 → pending；确认后旧行 superseded，新 active 行出现
    mem2 = _call("remember", {"content": "用户住在上海", "subject": "居住地"})["memory"]
    mid2 = mem2["id"]
    corr = _call("correct_memory", {"memory_id": mid2, "content": "用户住在杭州"})
    assert corr["ok"] is True and corr["status"] == "pending"
    assert fake_services.memories[mid2]["content"] == "用户住在上海"
    confirmed = changes.confirm_change_set(corr["change_set_id"])
    assert confirmed["status"] == "applied"
    assert fake_services.memories[mid2]["status"] == "superseded"
    active = [m for m in fake_services.memories.values() if m["status"] == "active" and m["content"] == "用户住在杭州"]
    assert len(active) == 1
    assert confirmed["items"][0]["object_id"] == mid2
    assert confirmed["items"][0]["after"]["id"] == active[0]["id"]
    assert _call("correct_memory", {"memory_id": mid2})["ok"] is False
    assert _call("correct_memory", {"memory_id": "NOPE", "content": "x"})["ok"] is False


def test_read_tools_with_fake_services(agent_db, fake_services):
    task = fake_services.create_task({"title": "写周报", "due_at": to_epoch("2026-12-27T18:00:00+08:00")})
    fake_services.create_task({"title": "答应发合同", "kind": "promise"})
    event = fake_services.create_event({
        "title": "周会", "start_at": to_epoch("2026-12-27T10:00:00+08:00"), "end_at": to_epoch("2026-12-27T11:00:00+08:00"),
    })
    today = _call("get_today", {"date": "2026-12-27"})
    assert today["ok"] is True
    assert today["today"]["date"] == "2026-12-27"
    assert len(today["today"]["events"]) == 1 and len(today["today"]["tasks_due"]) == 2
    assert today["today"]["brief"]["md"]
    assert today["today"]["events"][0]["start_at_local"].startswith("2026-12-27T10:00:00")
    tasks = _call("list_tasks", {"view": "all"})
    assert tasks["ok"] is True and tasks["count"] == 2
    assert tasks["tasks"][0]["due_at_local"].startswith("2026-12-27T18:00:00")
    assert _call("list_tasks", {"view": "bogus"})["ok"] is False
    got = _call("get_task", {"task_id": task["id"]})
    assert got["ok"] is True and got["task"]["title"] == "写周报"
    assert _call("get_task", {"task_id": "NOPE"})["ok"] is False
    events = _call("list_events", {"from": "2026-12-27T00:00:00+08:00", "to": "2026-12-28T00:00:00+08:00"})
    assert events["ok"] is True and events["count"] == 1
    assert events["events"][0]["id"] == event["id"]
    assert events["events"][0]["end_at_local"].startswith("2026-12-27T11:00:00")
    assert _call("list_events", {"from": "2026-12-29T00:00:00+08:00"})["count"] == 0
    assert _call("list_events", {"from": "not-a-time"})["ok"] is False
    # search_records
    fake_services.search_results = [
        {"doc_type": "message", "doc_id": "MSG1", "title": "周会记录", "snippet": "…周五交周报…", "text": "周五交周报，老王负责合同",
         "created_at": 1798270000, "session_id": None, "source_refs": [], "score": 0.9},
        {"doc_type": "memory", "doc_id": "MEM1", "title": "偏好", "snippet": "…", "text": "喜欢靠窗", "created_at": 1798270001, "session_id": None, "source_refs": [], "score": 0.8},
    ]
    searched = _call("search_records", {"query": "周报", "types": "message"})
    assert searched["ok"] is True and searched["count"] == 1
    assert searched["results"][0]["doc_id"] == "MSG1"
    assert "周报" in searched["results"][0]["snippet"]
    assert searched["results"][0]["created_at_local"]
    assert _call("search_records", {"query": ""})["ok"] is False
    assert _call("search_records", {"query": "x", "types": ["bogus"]})["ok"] is False
    # recall：结果 citations 收集进 ctx（run_turn 会写入 agent_message.citations）
    fake_services.recall_result = {
        "query": "", "answer": "你答应老王周五前发合同 [1]。", "found": True,
        "citations": [{"index": 1, "doc_type": "message", "doc_id": "MSG2", "title": "聊天", "quote": "我答应老王周五前发合同", "source_refs": [], "score": 0.9}],
        "evidence_count": 1,
    }
    ctx = _ctx()
    recalled = asyncio.run(dispatch_general("recall", {"query": "我答应老王什么"}, ctx))
    assert recalled["ok"] is True and recalled["found"] is True
    assert recalled["answer"] == "你答应老王周五前发合同 [1]。"
    assert len(recalled["citations"]) == 1 and ctx.citations == recalled["citations"]
    fake_services.recall_result = {"query": "", "answer": "没有找到相关记录。", "found": False, "citations": [], "evidence_count": 0}
    empty = _call("recall", {"query": "不存在的事"})
    assert empty["ok"] is True and empty["found"] is False and empty["citations"] == []
    # list_trips / get_trip_summary 走 travel.service
    created = _call("create_trip", {"destination": "杭州", "days": 2, "start_date": "2026-12-28", "preferences": "美食、博物馆", "budget": 3000})
    assert created["ok"] is True and created["trip"]["id"] in fake_services.trips
    calls = fake_services.trip_calls
    assert calls[-1]["brief"]["preferences"] == ["美食", "博物馆"]
    assert calls[-1]["brief"]["budget"] == {"total": 3000}
    assert calls[-1]["auto_start"] is True and calls[-1]["source_refs"][0]["type"] == "agent_message"
    trips = _call("list_trips", {})
    assert trips["ok"] is True and trips["count"] == 1 and trips["trips"][0]["destination"] == "杭州"
    summary = _call("get_trip_summary", {"trip_id": created["trip"]["id"]})
    assert summary["ok"] is True and summary["summary"]["trip"]["id"] == created["trip"]["id"]
    assert _call("get_trip_summary", {"trip_id": "NOPE"})["ok"] is False
    # apply_trip_to_calendar：pending change_set 且记入 ctx
    ctx2 = _ctx()
    applied = asyncio.run(dispatch_general("apply_trip_to_calendar", {"trip_id": created["trip"]["id"], "days": [1]}, ctx2))
    assert applied["ok"] is True and applied["status"] == "pending"
    assert applied["change_set_id"] in ctx2.change_set_ids
    assert fake_services.trip_apply_calls[-1] == {"trip_id": created["trip"]["id"], "version": None, "days": [1]}
    cs = changes.get_change_set(applied["change_set_id"])
    assert cs["status"] == "pending" and cs["items"][0]["object_type"] == "calendar_event"
    assert _call("apply_trip_to_calendar", {"trip_id": created["trip"]["id"], "days": "x"})["ok"] is False
    assert _call("apply_trip_to_calendar", {"trip_id": "NOPE"})["ok"] is False
    # 无 destination/places 的 create_trip 拒绝；auto_start=False 不返回 job
    assert _call("create_trip", {})["ok"] is False
    no_job = _call("create_trip", {"destination": "苏州", "auto_start": False})
    assert no_job["ok"] is True and no_job["job_id"] is None and no_job["trip"]["status"] == "draft"
    # 助理也能一次传入多种出行方式（如既可以驾车也可以步行）。
    combo = _call("create_trip", {"destination": "成都", "start_date": "2026-12-29", "travel_modes": ["walking", "driving"], "auto_start": False})
    assert combo["ok"] is True
    assert fake_services.trip_calls[-1]["brief"]["travel_modes"] == ["walking", "driving"]


def test_capture_note_writes_standalone_inbox_message(agent_db, fake_services):
    res = _call("capture_note", {"text": "记一下：周三交报告"})
    assert res["ok"] is True and res["status"] == "captured"
    mid = res["message_id"]
    assert res["inbox_state"] == "new" and res["job_id"] is None  # LLM_MOCK=1 下不入队
    with read_conn() as conn:
        row = conn.execute("SELECT * FROM message WHERE id = ?", (mid,)).fetchone()
    assert row is not None
    assert row["capture_session_id"] is None and row["seq"] is None
    assert row["inbox_state"] == "new" and row["status"] == "ready" and row["kind"] == "text"
    assert row["text"] == "记一下：周三交报告"
    assert ("message", mid) in fake_services.indexed
    with read_conn() as conn:
        cs_count = conn.execute("SELECT COUNT(*) AS n FROM change_set WHERE message_id = ?", (mid,)).fetchone()["n"]
    assert cs_count == 0  # capture_note 不建对象
    assert _call("capture_note", {"text": "  "})["ok"] is False


def test_missing_dependency_returns_readable_tool_error(agent_db, monkeypatch):
    def broken(name):
        raise ServiceUnavailable(f"依赖模块 {name} 暂不可用（测试）")

    monkeypatch.setattr(tools, "_import_app", broken)
    for name, args in [("list_tasks", {}), ("recall", {"query": "x"}), ("list_trips", {}), ("get_today", {})]:
        res = _call(name, args)
        assert res["ok"] is False and "暂不可用" in res["error"], (name, res)


def test_handlers_validate_arguments_before_writing(agent_db, fake_services):
    # 缺 task_id / event_id / memory_id 均返回 ok False 而非抛异常
    for name in ("get_task", "complete_task", "update_task", "update_event", "delete_event", "forget", "correct_memory", "get_trip_summary", "apply_trip_to_calendar"):
        res = _call(name, {})
        assert res["ok"] is False and res.get("error"), name
    # 时间非法统一报错
    for name, args in [("create_task", {"title": "x", "due_at": "bad"}), ("create_reminder", {"text": "x", "remind_at": "bad"}), ("create_event", {"title": "x", "start_at": "bad"})]:
        res = _call(name, args)
        assert res["ok"] is False and "无法解析" in res["error"]
    # create_trip 未提供目的地
    assert _call("create_trip", {"days": 2})["ok"] is False
