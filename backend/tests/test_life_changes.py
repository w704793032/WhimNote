"""changes ↔ life service 契约集成：create/update/delete 的 apply、pending 确认、undo 反向应用。"""
from __future__ import annotations

import pytest

from app import changes
from app.life import calendar_service, reminders, tasks
from test_life_helpers import (
    at,
    cleanup_life_ids,
    ensure_db,
    snapshot_life_ids,
    unique,
)


@pytest.fixture(autouse=True)
def _life_db():
    ensure_db()
    before = snapshot_life_ids()
    yield
    cleanup_life_ids(before)


def test_change_set_task_create_and_undo():
    title = unique("变更创建任务")
    change = changes.create_change_set(
        origin="assistant",
        apply_now=True,
        items=[{"action": "create", "object_type": "task", "after": {"title": title, "detail": "detail", "priority": 2}}],
        title="创建任务",
        summary_md="- 任务：" + title,
        source_refs=[{"type": "message", "id": "M1", "quote": "原话"}],
    )
    assert change["status"] == "applied" and change["origin"] == "assistant"
    item = change["items"][0]
    assert item["action"] == "create" and item["object_type"] == "task" and item["object_id"]
    task = tasks.get_task(item["object_id"])
    assert task["title"] == title and task["priority"] == 2
    assert task["source_refs"] == [{"type": "message", "id": "M1", "quote": "原话"}]

    undone = changes.undo_change_set(change["id"])
    assert undone["status"] == "undone"
    assert tasks.get_task(item["object_id"])["status"] == "cancelled"
    assert item["object_id"] not in {t["id"] for t in tasks.list_tasks("all")}


def test_change_set_task_update_pending_confirm_undo():
    task = tasks.create_task({"title": unique("原任务"), "priority": 1, "detail": "旧细节", "kind": "task"})
    change = changes.create_change_set(
        origin="assistant",
        apply_now=False,
        items=[{"action": "update", "object_type": "task", "object_id": task["id"],
                "after": {"title": "改后标题", "priority": 0}}],
        title="修改任务",
    )
    assert change["status"] == "pending"
    assert tasks.get_task(task["id"])["title"] == task["title"]  # pending 未落库
    assert change["items"][0]["before"]["title"] == task["title"]

    confirmed = changes.confirm_change_set(change["id"])
    assert confirmed["status"] == "applied"
    updated = tasks.get_task(task["id"])
    assert updated["title"] == "改后标题" and updated["priority"] == 0
    assert updated["detail"] == "旧细节"  # 未改字段保留

    undone = changes.undo_change_set(change["id"])
    assert undone["status"] == "undone"
    restored = tasks.get_task(task["id"])
    assert restored["title"] == task["title"] and restored["priority"] == 1
    assert restored["detail"] == "旧细节" and restored["status"] == "todo"


def test_change_set_task_delete_and_undo_recreates():
    task = tasks.create_task({
        "title": unique("待删除任务"), "detail": "保留细节", "priority": 2,
        "source_refs": [{"type": "message", "id": "M2"}], "counterparty": "老王",
    })
    change = changes.create_change_set(
        origin="assistant", apply_now=True,
        items=[{"action": "delete", "object_type": "task", "object_id": task["id"]}],
    )
    assert change["status"] == "applied"
    assert tasks.get_task(task["id"])["status"] == "cancelled"
    assert task["id"] not in {t["id"] for t in tasks.list_tasks("all")}

    undone = changes.undo_change_set(change["id"])
    assert undone["status"] == "undone"
    new_id = undone["items"][0]["object_id"]
    assert new_id and new_id != task["id"]
    restored = tasks.get_task(new_id)
    assert restored["title"] == task["title"] and restored["detail"] == "保留细节"
    assert restored["priority"] == 2 and restored["counterparty"] == "老王"
    assert restored["status"] == "todo" and restored["source_refs"] == task["source_refs"]
    assert new_id in {t["id"] for t in tasks.list_tasks("all")}


def test_change_set_batch_create_tasks():
    titles = [unique("批量任务A"), unique("批量任务B")]
    change = changes.create_change_set(
        origin="assistant", apply_now=True,
        items=[{"action": "create", "object_type": "task", "after": {"title": t}} for t in titles],
    )
    ids = [item["object_id"] for item in change["items"]]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert {tasks.get_task(i)["title"] for i in ids} == set(titles)
    undone = changes.undo_change_set(change["id"])
    assert undone["status"] == "undone"
    for i in ids:
        assert tasks.get_task(i)["status"] == "cancelled"


def test_change_set_reminder_roundtrip():
    # create via change_set → applied → undo (dismissed)
    reminder_title = unique("变更提醒")
    change = changes.create_change_set(
        origin="assistant", apply_now=True,
        items=[{"action": "create", "object_type": "reminder", "after": {
            "text": reminder_title, "remind_at": at("2031-09-01", "09:00"),
            "recurrence_rule": "FREQ=DAILY;COUNT=2", "channels": ["in_app"],
        }}],
    )
    reminder_id = change["items"][0]["object_id"]
    created = reminders.get_reminder(reminder_id)
    assert created["text"] == reminder_title and created["next_fire_at"] == at("2031-09-01", "09:00")
    assert created["recurrence_rule"] == "FREQ=DAILY;COUNT=2"
    assert changes.undo_change_set(change["id"])["status"] == "undone"
    assert reminders.get_reminder(reminder_id)["status"] == "dismissed"

    # update via pending change_set → confirm → undo
    reminder = reminders.create_reminder({
        "text": unique("原提醒文案"), "remind_at": at("2031-09-02", "09:00"), "timezone": "Asia/Shanghai",
    })
    new_time = at("2031-09-03", "10:30")
    upd = changes.create_change_set(
        origin="assistant", apply_now=False,
        items=[{"action": "update", "object_type": "reminder", "object_id": reminder["id"],
                "after": {"text": "新提醒文案", "remind_at": new_time}}],
    )
    assert upd["status"] == "pending"
    assert reminders.get_reminder(reminder["id"])["text"] == reminder["text"]
    changes.confirm_change_set(upd["id"])
    after = reminders.get_reminder(reminder["id"])
    assert after["text"] == "新提醒文案" and after["remind_at"] == new_time and after["next_fire_at"] == new_time
    changes.undo_change_set(upd["id"])
    restored = reminders.get_reminder(reminder["id"])
    assert restored["text"] == reminder["text"] and restored["remind_at"] == reminder["remind_at"]
    assert restored["next_fire_at"] == reminder["next_fire_at"] and restored["status"] == "scheduled"

    # delete via change_set → dismissed → undo recreate
    delete_cs = changes.create_change_set(
        origin="assistant", apply_now=True,
        items=[{"action": "delete", "object_type": "reminder", "object_id": reminder["id"]}],
    )
    assert reminders.get_reminder(reminder["id"])["status"] == "dismissed"
    undone = changes.undo_change_set(delete_cs["id"])
    new_id = undone["items"][0]["object_id"]
    assert new_id != reminder["id"]
    recreated = reminders.get_reminder(new_id)
    assert recreated["text"] == reminder["text"] and recreated["status"] == "scheduled"
    assert recreated["remind_at"] == reminder["remind_at"] and recreated["next_fire_at"] == reminder["next_fire_at"]


def test_change_set_event_roundtrip():
    # create via change_set → undo deletes physically
    title = unique("变更日程")
    start = at("2031-10-01", "09:00")
    end = at("2031-10-01", "10:00")
    create_cs = changes.create_change_set(
        origin="assistant", apply_now=True,
        items=[{"action": "create", "object_type": "calendar_event", "after": {
            "title": title, "start_at": start, "end_at": end, "all_day": False,
            "location": "会议室A", "notes": "备注",
        }}],
    )
    event_id = create_cs["items"][0]["object_id"]
    event = calendar_service.get_event(event_id)
    assert event["title"] == title and event["start_at"] == start and event["end_at"] == end
    assert event["location"] == "会议室A" and event["all_day"] is False
    changes.undo_change_set(create_cs["id"])
    assert calendar_service.get_event(event_id) is None

    # update via pending change_set → confirm → undo
    base = calendar_service.create_event({"title": unique("原日程"), "start_at": start, "end_at": end})
    new_end = at("2031-10-01", "11:00")
    upd = changes.create_change_set(
        origin="assistant", apply_now=False,
        items=[{"action": "update", "object_type": "calendar_event", "object_id": base["id"],
                "after": {"title": "新日程标题", "end_at": new_end, "all_day": 1}}],
    )
    changes.confirm_change_set(upd["id"])
    updated = calendar_service.get_event(base["id"])
    assert updated["title"] == "新日程标题" and updated["end_at"] == new_end and updated["all_day"] is True
    changes.undo_change_set(upd["id"])
    restored = calendar_service.get_event(base["id"])
    assert restored["title"] == base["title"] and restored["end_at"] == base["end_at"]
    assert restored["all_day"] is False

    # delete via change_set → 物理删 → undo 重建新 id
    delete_cs = changes.create_change_set(
        origin="assistant", apply_now=True,
        items=[{"action": "delete", "object_type": "calendar_event", "object_id": base["id"]}],
    )
    assert calendar_service.get_event(base["id"]) is None
    undone = changes.undo_change_set(delete_cs["id"])
    recreated_id = undone["items"][0]["object_id"]
    assert recreated_id != base["id"]
    recreated = calendar_service.get_event(recreated_id)
    assert recreated["title"] == base["title"] and recreated["start_at"] == base["start_at"]
    assert recreated["end_at"] == base["end_at"] and recreated["all_day"] is False
