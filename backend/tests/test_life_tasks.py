"""life/tasks：CRUD、视图、完成/取消与关联提醒联动、事件。"""
from __future__ import annotations

import pytest

from app import events
from app.life import reminders, tasks
from app.timeutil import day_bounds
from test_life_helpers import (
    at,
    cleanup_life_ids,
    ensure_db,
    events_since,
    latest_event_id,
    snapshot_life_ids,
    today_key,
    unique,
)


@pytest.fixture(autouse=True)
def _life_db():
    ensure_db()
    before = snapshot_life_ids()
    yield
    cleanup_life_ids(before)


def test_task_create_get_and_event():
    title = unique("创建任务")
    marker = latest_event_id()
    task = tasks.create_task({
        "title": title,
        "detail": "任务细节\n第二行",
        "kind": "promise",
        "priority": 2,
        "due_at": 1924999200,
        "counterparty": "老王",
        "project": "报价",
        "source_refs": [{"type": "message", "id": "MSG1", "quote": "原话"}],
    })
    assert task["id"]
    assert task["title"] == title
    assert task["detail"].startswith("任务细节")
    assert task["kind"] == "promise" and task["status"] == "todo"
    assert task["priority"] == 2
    assert task["due_at"] == 1924999200
    assert task["counterparty"] == "老王" and task["project"] == "报价"
    assert task["source_refs"] == [{"type": "message", "id": "MSG1", "quote": "原话"}]
    assert task["created_at"] == task["updated_at"]
    assert task["completed_at"] is None

    assert tasks.get_task(task["id"]) == task
    assert tasks.get_task("NO-SUCH-TASK") is None

    changed = events_since(marker, "task_changed")
    assert any(e["data"]["id"] == task["id"] and e["data"]["action"] == "created" for e in changed)


def test_task_done_clears_completed_at_on_reopen_and_closes_reminder():
    task = tasks.create_task({"title": unique("联动任务"), "priority": 1})
    reminder = reminders.create_reminder({
        "text": "跟进任务",
        "remind_at": 1925100000,  # 未来，scheduler 不会碰
        "task_id": task["id"],
    })
    assert reminder["task_id"] == task["id"] and reminder["status"] == "scheduled"
    marker = latest_event_id()

    done = tasks.update_task(task["id"], {"status": "done", "detail": "做完记一笔"})
    assert done["status"] == "done"
    assert isinstance(done["completed_at"], int) and done["completed_at"] > 0
    assert done["detail"] == "做完记一笔"
    assert tasks.get_task(task["id"])["status"] == "done"
    assert reminders.get_reminder(reminder["id"])["status"] == "done"
    assert any(e["type"] == "reminder_changed" and e["data"]["id"] == reminder["id"] for e in events_since(marker))
    assert any(e["data"]["id"] == task["id"] and e["data"]["action"] == "completed" for e in events_since(marker, "task_changed"))

    reopened = tasks.update_task(task["id"], {"status": "todo"})
    assert reopened["status"] == "todo" and reopened["completed_at"] is None
    assert tasks.get_task(task["id"])["completed_at"] is None

    # 重新建一条关联提醒，取消任务时同样关闭
    reminder2 = reminders.create_reminder({
        "text": "取消联动提醒",
        "remind_at": 1925100000,
        "task_id": task["id"],
    })
    cancelled = tasks.update_task(task["id"], {"status": "cancelled"})
    assert cancelled["status"] == "cancelled" and cancelled["completed_at"] is None
    assert reminders.get_reminder(reminder2["id"])["status"] == "done"


def test_task_delete_soft_and_closes_reminder():
    task = tasks.create_task({"title": unique("删除任务")})
    reminder = reminders.create_reminder({
        "text": "删除任务的提醒",
        "remind_at": 1925100000,
        "task_id": task["id"],
    })
    marker = latest_event_id()
    deleted = tasks.delete_task(task["id"])
    assert deleted["status"] == "cancelled" and deleted["completed_at"] is None
    assert tasks.get_task(task["id"])["status"] == "cancelled"
    assert reminder["id"] not in {t["id"] for t in tasks.list_tasks("all")}
    assert reminders.get_reminder(reminder["id"])["status"] == "done"
    assert any(e["data"]["id"] == task["id"] and e["data"]["action"] == "deleted" for e in events_since(marker, "task_changed"))

    # 再次 delete 幂等；不存在抛 ValueError
    again = tasks.delete_task(task["id"])
    assert again["status"] == "cancelled"
    with pytest.raises(ValueError):
        tasks.delete_task("NO-SUCH-TASK")
    with pytest.raises(ValueError):
        tasks.update_task("NO-SUCH-TASK", {"title": "x"})


def test_task_views_filters():
    today = today_key()
    start, end = day_bounds(today)
    prefix = unique("视图")
    today_task = tasks.create_task({"title": f"{prefix}-today", "due_at": start + (end - start) // 2})
    overdue_task = tasks.create_task({"title": f"{prefix}-overdue", "due_at": start - 3600})
    upcoming_task = tasks.create_task({"title": f"{prefix}-upcoming", "due_at": end + 3600})
    tomorrow_task = tasks.create_task({"title": f"{prefix}-tomorrow", "due_at": end + 7200})
    promise_task = tasks.create_task({"title": f"{prefix}-promise", "kind": "promise"})
    waiting_task = tasks.create_task({"title": f"{prefix}-waiting", "kind": "waiting", "counterparty": "小李"})
    done_task = tasks.create_task({"title": f"{prefix}-done"})
    tasks.update_task(done_task["id"], {"status": "done"})
    cancelled_task = tasks.create_task({"title": f"{prefix}-cancelled"})
    tasks.delete_task(cancelled_task["id"])

    today_ids = {t["id"] for t in tasks.list_tasks("today")}
    assert today_task["id"] in today_ids
    assert overdue_task["id"] not in today_ids
    assert upcoming_task["id"] not in today_ids
    assert done_task["id"] not in today_ids

    upcoming_ids = {t["id"] for t in tasks.list_tasks("upcoming")}
    assert upcoming_task["id"] in upcoming_ids and tomorrow_task["id"] in upcoming_ids
    assert overdue_task["id"] not in upcoming_ids
    assert done_task["id"] not in upcoming_ids and cancelled_task["id"] not in upcoming_ids

    promise_ids = {t["id"] for t in tasks.list_tasks("promise")}
    assert promise_task["id"] in promise_ids
    assert waiting_task["id"] not in promise_ids

    waiting_ids = {t["id"] for t in tasks.list_tasks("waiting")}
    assert waiting_task["id"] in waiting_ids
    assert promise_task["id"] not in waiting_ids

    done_ids = {t["id"] for t in tasks.list_tasks("done")}
    assert done_task["id"] in done_ids and today_task["id"] not in done_ids

    all_ids = {t["id"] for t in tasks.list_tasks("all")}
    assert today_task["id"] in all_ids and done_task["id"] in all_ids
    assert cancelled_task["id"] not in all_ids

    # date_from/date_to 覆盖 today 视图；date-only 含当天
    ranged = tasks.list_tasks("today", date_from="2031-01-01", date_to="2031-01-01")
    assert ranged == []
    fixed = tasks.create_task({"title": unique("固定日期"), "due_at": at("2031-01-01", "10:00")})
    ranged_ids = {t["id"] for t in tasks.list_tasks("today", date_from="2031-01-01", date_to="2031-01-01")}
    assert fixed["id"] in ranged_ids
    assert today_task["id"] not in ranged_ids

    with pytest.raises(ValueError):
        tasks.list_tasks("bogus")


def test_task_validation_and_defaults():
    with pytest.raises(ValueError):
        tasks.create_task({"title": ""})
    with pytest.raises(ValueError):
        tasks.create_task({})
    with pytest.raises(ValueError):
        tasks.create_task({"title": "x", "kind": "bogus"})
    with pytest.raises(ValueError):
        tasks.create_task({"title": "x", "status": "bogus"})
    with pytest.raises(ValueError):
        tasks.create_task({"title": "x", "priority": 5})
    with pytest.raises(ValueError):
        tasks.create_task({"title": "x", "due_at": "not-a-date"})

    default = tasks.create_task({"title": unique("默认值")})
    assert default["kind"] == "task" and default["status"] == "todo"
    assert default["priority"] == 1 and default["detail"] == "" and default["source_refs"] == []
    assert default["due_at"] is None and default["completed_at"] is None

    # 直接以 done 创建 → completed_at 有值
    done = tasks.create_task({"title": unique("直接完成"), "status": "done"})
    assert done["completed_at"] is not None

    with pytest.raises(ValueError):
        tasks.update_task(default["id"], {"title": "  "})
    with pytest.raises(ValueError):
        tasks.update_task(default["id"], {"priority": 9})
    # 未知/只读字段被忽略，不报错
    same = tasks.update_task(default["id"], {"id": "HACK", "unknown": 1, "created_at": 1})
    assert same["id"] == default["id"]
