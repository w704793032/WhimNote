"""life/today + life/briefings：结构化 Today、确定性每日/周简报、幂等/force、job 入口、事件。"""
from __future__ import annotations

import asyncio

import pytest

from app import changes
from app.config import get_settings
from app.life import briefings, calendar_service, reminders, tasks, today
from app.timeutil import day_bounds, local_date, week_bounds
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


def _ids(items: list[dict]) -> set[str]:
    return {item["id"] for item in items}


def test_build_today_sections_and_daily_briefing():
    date_key = "2031-03-03"
    start, end = day_bounds(date_key)
    assert end > start

    event = calendar_service.create_event({
        "title": unique("今日日程"), "start_at": start + 3600 * 9, "end_at": start + 3600 * 10,
        "location": "会议室A",
    })
    due1 = tasks.create_task({"title": unique("今日到期"), "due_at": start + 3600 * 11})
    due2 = tasks.create_task({
        "title": unique("今日承诺"), "due_at": start + 3600 * 12, "kind": "promise", "counterparty": "老王",
    })
    overdue = tasks.create_task({"title": unique("已逾期"), "due_at": start - 3600})
    waiting = tasks.create_task({"title": unique("我在等"), "kind": "waiting", "counterparty": "小李"})
    reminder = reminders.create_reminder({"text": unique("今日提醒"), "remind_at": start + 3600 * 8})
    pending_title = unique("待确认变更")
    pending = changes.create_change_set(
        origin="inbox", title=pending_title,
        items=[{"action": "create", "object_type": "task", "after": {"title": unique("建议任务")}}],
        apply_now=False,
    )
    assert pending["status"] == "pending"

    marker = latest_event_id()
    data = today.build_today(date_key)
    required = {"date", "timezone", "events", "tasks_due", "tasks_overdue", "waiting",
                "reminders_due", "pending_changes", "brief"}
    assert required <= set(data.keys())
    assert data["date"] == date_key
    assert data["timezone"] == get_settings().timezone

    assert event["id"] in _ids(data["events"])
    assert {due1["id"], due2["id"]} <= _ids(data["tasks_due"])
    assert overdue["id"] not in _ids(data["tasks_due"])
    assert overdue["id"] in _ids(data["tasks_overdue"])
    assert due1["id"] not in _ids(data["tasks_overdue"])
    assert waiting["id"] in _ids(data["waiting"])
    assert reminder["id"] in _ids(data["reminders_due"])
    assert pending["id"] in _ids(data["pending_changes"])

    brief = data["brief"]
    assert brief["kind"] == "daily" and brief["date_key"] == date_key
    assert brief["md"].strip()
    for key in ("id", "kind", "date_key", "content", "md", "created_at", "updated_at"):
        assert key in brief
    assert {"events", "tasks_due", "tasks_overdue", "waiting", "pending_changes", "reminders"} <= set(brief["content"].keys())
    assert event["id"] in _ids(brief["content"]["events"])
    assert {due1["id"], due2["id"]} <= _ids(brief["content"]["tasks_due"])
    assert overdue["id"] in _ids(brief["content"]["tasks_overdue"])
    assert waiting["id"] in _ids(brief["content"]["waiting"])
    assert reminder["id"] in _ids(brief["content"]["reminders"])
    assert pending["id"] in _ids(brief["content"]["pending_changes"])
    # 确定性 md 回显关键对象
    assert due1["title"] in brief["md"] and event["title"] in brief["md"] and pending_title in brief["md"]
    # 缺失时生成 → briefing_ready
    ready = [e for e in events_since(marker, "briefing_ready") if e["data"].get("briefing_id") == brief["id"]]
    assert ready and ready[0]["data"]["kind"] == "daily" and ready[0]["data"]["date_key"] == date_key

    # 第二次：brief 幂等复用；结构化 sections 实时反映新任务，旧 brief 内容不包含新任务
    new_task = tasks.create_task({"title": unique("后加任务"), "due_at": start + 3600 * 13})
    second = today.build_today(date_key)
    assert second["brief"]["id"] == brief["id"]
    assert new_task["id"] in _ids(second["tasks_due"])
    assert new_task["id"] not in _ids(second["brief"]["content"]["tasks_due"])

    # force 重建：同 id、内容更新、md 回显新任务
    refreshed = briefings.get_or_generate_briefing("daily", date_key, force=True)
    assert refreshed["id"] == brief["id"]
    assert new_task["id"] in _ids(refreshed["content"]["tasks_due"])
    assert new_task["title"] in refreshed["md"]
    assert refreshed["updated_at"] >= brief["updated_at"]
    assert refreshed["created_at"] == brief["created_at"]

    # 其它日期：不包含 3/3 的日程/到期/提醒
    other = today.build_today("2031-03-04")
    assert other["date"] == "2031-03-04"
    assert event["id"] not in _ids(other["events"])
    assert due1["id"] not in _ids(other["tasks_due"])
    assert reminder["id"] not in _ids(other["reminders_due"])
    assert other["brief"]["date_key"] == "2031-03-04"

    with pytest.raises(ValueError):
        today.build_today("2031-13-40")
    with pytest.raises(ValueError):
        today.collect_today("not-a-date")


def test_daily_briefing_idempotent_force_and_list():
    date_key = "2031-03-05"
    first = briefings.get_or_generate_briefing("daily", date_key)
    assert first["kind"] == "daily" and first["date_key"] == date_key
    assert first["md"].strip()
    assert {"events", "tasks_due", "tasks_overdue", "waiting", "pending_changes", "reminders"} <= set(first["content"].keys())

    again = briefings.get_or_generate_briefing("daily", date_key)
    assert again == first

    task = tasks.create_task({"title": unique("简报新建任务"), "due_at": at(date_key, "10:00")})
    cached = briefings.get_or_generate_briefing("daily", date_key)
    assert task["id"] not in _ids(cached["content"]["tasks_due"])

    marker = latest_event_id()
    forced = briefings.get_or_generate_briefing("daily", date_key, force=True)
    assert forced["id"] == first["id"]
    assert task["id"] in _ids(forced["content"]["tasks_due"])
    assert task["title"] in forced["md"]
    assert forced["created_at"] == first["created_at"]
    assert any(e["data"].get("briefing_id") == forced["id"] for e in events_since(marker, "briefing_ready"))

    listed = briefings.list_briefings(kind="daily", limit=200)
    assert forced["id"] in {b["id"] for b in listed}
    weekly_list = briefings.list_briefings(kind="weekly", limit=200)
    assert forced["id"] not in {b["id"] for b in weekly_list}
    assert forced["id"] in {b["id"] for b in briefings.list_briefings(limit=200)}

    with pytest.raises(ValueError):
        briefings.get_or_generate_briefing("monthly", date_key)
    with pytest.raises(ValueError):
        briefings.get_or_generate_briefing("daily", "bad-date")
    with pytest.raises(ValueError):
        briefings.list_briefings(kind="monthly")


def test_weekly_briefing_content_and_counts():
    date_key = today_key()
    week_start, next_start = week_bounds(date_key)
    week_start_ts = day_bounds(week_start)[0]
    week_end_ts = day_bounds(next_start)[0]
    week_end_inclusive = local_date(week_end_ts - 1)

    completed = tasks.create_task({"title": unique("本周完成")})
    tasks.update_task(completed["id"], {"status": "done"})
    overdue_task = tasks.create_task({"title": unique("本周未完成"), "due_at": week_start_ts + 100})
    waiting_task = tasks.create_task({"title": unique("本周在等"), "kind": "waiting"})
    upcoming_task = tasks.create_task({"title": unique("下周任务"), "due_at": week_end_ts + 86400})

    briefing = briefings.get_or_generate_briefing("weekly", date_key, force=True)
    assert briefing["kind"] == "weekly" and briefing["date_key"] == date_key
    assert {"completed", "overdue", "waiting", "upcoming"} <= set(briefing["content"].keys())
    assert briefing["content"]["week_start"] == week_start
    assert briefing["content"]["week_end"] == week_end_inclusive
    assert briefing["md"].strip()
    assert completed["title"] in briefing["md"] and overdue_task["title"] in briefing["md"]
    assert completed["id"] in _ids(briefing["content"]["completed"])
    assert overdue_task["id"] in _ids(briefing["content"]["overdue"])
    assert upcoming_task["id"] in _ids(briefing["content"]["upcoming"])
    assert waiting_task["id"] in _ids(briefing["content"]["waiting"])
    assert completed["id"] not in _ids(briefing["content"]["overdue"])
    assert briefing["content"]["counts"]["completed"] == len(briefing["content"]["completed"])
    assert briefing["id"] in {b["id"] for b in briefings.list_briefings(kind="weekly", limit=200)}


def test_handle_briefing_job():
    date_key = "2031-03-06"
    marker = latest_event_id()
    briefing = asyncio.run(briefings.handle_briefing_job({"kind": "daily", "date_key": date_key, "force": True}))
    assert briefing["kind"] == "daily" and briefing["date_key"] == date_key and briefing["md"].strip()
    assert any(e["data"].get("briefing_id") == briefing["id"] for e in events_since(marker, "briefing_ready"))

    again = asyncio.run(briefings.handle_briefing_job({"kind": "daily", "date_key": date_key}))
    assert again["id"] == briefing["id"]

    weekly = asyncio.run(briefings.handle_briefing_job({"kind": "weekly", "date": date_key, "force": True}))
    assert weekly["kind"] == "weekly" and weekly["date_key"] == date_key
    assert {"completed", "overdue", "waiting", "upcoming"} <= set(weekly["content"].keys())

    default = asyncio.run(briefings.handle_briefing_job({"kind": "daily"}))
    assert default["kind"] == "daily" and default["date_key"] == today_key()

    with pytest.raises(ValueError):
        asyncio.run(briefings.handle_briefing_job({"kind": "daily", "date_key": "bad"}))
    with pytest.raises(ValueError):
        asyncio.run(briefings.handle_briefing_job({"kind": "yearly"}))
