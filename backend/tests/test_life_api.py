"""api_life：通过 conftest 的 client（main 已挂载 api_life router）测试 HTTP 形状与错误码。"""
from __future__ import annotations

import time

import pytest

from app.timeutil import day_bounds, local_date, to_epoch
from test_life_helpers import (
    at,
    cleanup_life_ids,
    ensure_db,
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


def _titles(tasks_json: list[dict]) -> set[str]:
    return {t["title"] for t in tasks_json}


def test_tasks_api_crud_and_views(client):
    title = unique("API任务")
    due = at("2031-01-01", "10:00")
    resp = client.post("/api/tasks", json={
        "title": title, "detail": "细节", "kind": "promise", "priority": 2,
        "due_at": due, "counterparty": "老王", "project": "项目P", "unknown_field": "ignored",
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "task" in body and "reminder" not in body
    task = body["task"]
    tid = task["id"]
    assert task["title"] == title and task["kind"] == "promise" and task["priority"] == 2
    assert task["due_at"] == due and task["counterparty"] == "老王" and task["project"] == "项目P"
    assert task["status"] == "todo" and task["completed_at"] is None
    assert "unknown_field" not in task

    got = client.get(f"/api/tasks/{tid}")
    assert got.status_code == 200 and got.json()["task"]["id"] == tid
    assert client.get("/api/tasks/NO-SUCH-TASK").status_code == 404

    listed = client.get("/api/tasks?view=promise")
    assert listed.status_code == 200 and tid in {t["id"] for t in listed.json()["tasks"]}
    assert client.get("/api/tasks?view=bogus").status_code == 422
    assert client.get("/api/tasks?view=today&date_from=bad").status_code == 422

    patched = client.patch(f"/api/tasks/{tid}", json={"title": title + "-改", "due_at": None, "priority": 1})
    assert patched.status_code == 200, patched.text
    assert patched.json()["task"]["title"] == title + "-改"
    assert patched.json()["task"]["due_at"] is None and patched.json()["task"]["priority"] == 1
    assert patched.json()["task"]["counterparty"] == "老王"  # 未提供字段保持
    assert client.patch("/api/tasks/NO-SUCH-TASK", json={"title": "x"}).status_code == 404

    completed = client.post(f"/api/tasks/{tid}/complete")
    assert completed.status_code == 200
    assert completed.json()["task"]["status"] == "done" and completed.json()["task"]["completed_at"] is not None
    assert client.post("/api/tasks/NO-SUCH-TASK/complete").status_code == 404

    deleted = client.delete(f"/api/tasks/{tid}")
    assert deleted.status_code == 200 and deleted.json()["task"]["status"] == "cancelled"
    assert client.get(f"/api/tasks/{tid}").json()["task"]["status"] == "cancelled"
    assert tid not in {t["id"] for t in client.get("/api/tasks?view=all").json()["tasks"]}
    assert client.delete("/api/tasks/NO-SUCH-TASK").status_code == 404

    # date_from/date_to（date-only 含当天）与固定日期任务
    fixed_day = "2031-01-01"
    fixed = client.post("/api/tasks", json={"title": unique("固定日期API"), "due_at": at(fixed_day, "11:00")}).json()["task"]
    ranged = client.get(f"/api/tasks?view=today&date_from={fixed_day}&date_to={fixed_day}")
    assert ranged.status_code == 200
    ranged_ids = {t["id"] for t in ranged.json()["tasks"]}
    assert fixed["id"] in ranged_ids and tid not in ranged_ids


def test_tasks_api_validation_and_remind_at(client):
    for payload in (
        {},
        {"title": ""},
        {"title": "   "},
        {"title": "x", "kind": "bogus"},
        {"title": "x", "status": "bogus"},
        {"title": "x", "priority": 5},
        {"title": "x", "priority": "abc"},
        {"title": "x", "due_at": "not-a-time"},
        {"title": "x", "remind_at": "not-a-time"},
    ):
        assert client.post("/api/tasks", json=payload).status_code == 422, payload

    # 非法 remind_at 不留下半成品任务
    bad_title = unique("非法提醒任务")
    assert client.post("/api/tasks", json={"title": bad_title, "remind_at": "not-a-time"}).status_code == 422
    assert bad_title not in _titles(client.get("/api/tasks?view=all").json()["tasks"])

    title = unique("带提醒任务")
    remind_at = at("2031-02-01", "09:00")
    resp = client.post("/api/tasks", json={
        "title": title, "remind_at": remind_at, "reminder_text": "提醒正文",
        "reminder_channels": ["in_app"], "source_refs": [{"type": "message", "id": "M9"}],
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body.keys()) == {"task", "reminder"}
    assert body["task"]["source_refs"] == [{"type": "message", "id": "M9"}]
    rem = body["reminder"]
    assert rem["task_id"] == body["task"]["id"]
    assert rem["text"] == "提醒正文" and rem["remind_at"] == remind_at and rem["next_fire_at"] == remind_at
    assert rem["status"] == "scheduled" and rem["channels"] == ["in_app"]

    # 未给 reminder_text 时用任务标题；未知字段忽略
    resp2 = client.post("/api/tasks", json={"title": unique("默认提醒文案"), "remind_at": at("2031-02-02", "09:00"), "xx": 1})
    assert resp2.status_code == 200
    assert resp2.json()["reminder"]["text"] == resp2.json()["task"]["title"]

    # PATCH 校验失败不改变既有值
    tid = body["task"]["id"]
    assert client.patch(f"/api/tasks/{tid}", json={"title": ""}).status_code == 422
    assert client.patch(f"/api/tasks/{tid}", json={"kind": "bogus"}).status_code == 422
    assert client.patch(f"/api/tasks/{tid}", json={"priority": 9}).status_code == 422
    assert client.get(f"/api/tasks/{tid}").json()["task"]["title"] == title


def test_reminders_api(client):
    title = unique("API提醒")
    base = at("2031-02-10", "09:00")
    resp = client.post("/api/reminders", json={
        "text": title, "remind_at": base, "recurrence_rule": "FREQ=DAILY;COUNT=3",
        "channels": ["in_app"], "unknown": 1,
    })
    assert resp.status_code == 200, resp.text
    rem = resp.json()["reminder"]
    rid = rem["id"]
    assert rem["text"] == title and rem["remind_at"] == base and rem["next_fire_at"] == base
    assert rem["recurrence_rule"] == "FREQ=DAILY;COUNT=3" and rem["status"] == "scheduled"

    listed = client.get("/api/reminders?status=scheduled")
    assert listed.status_code == 200 and rid in {r["id"] for r in listed.json()["reminders"]}
    assert client.get("/api/reminders?status=bogus").status_code == 422
    assert client.get("/api/reminders").status_code == 200

    patched = client.patch(f"/api/reminders/{rid}", json={"text": "改文案"})
    assert patched.status_code == 200 and patched.json()["reminder"]["text"] == "改文案"
    assert client.patch(f"/api/reminders/{rid}", json={"recurrence_rule": "FREQ=YEARLY"}).status_code == 422
    assert client.patch(f"/api/reminders/{rid}", json={"channels": ["sms"]}).status_code == 422
    assert client.patch("/api/reminders/NO-SUCH", json={"text": "x"}).status_code == 404

    new_time = at("2031-02-12", "10:00")
    moved = client.patch(f"/api/reminders/{rid}", json={"remind_at": new_time})
    assert moved.status_code == 200
    assert moved.json()["reminder"]["remind_at"] == new_time and moved.json()["reminder"]["next_fire_at"] == new_time

    t0 = int(time.time())
    snoozed = client.post(f"/api/reminders/{rid}/snooze", json={"minutes": 15})
    t1 = int(time.time())
    assert snoozed.status_code == 200, snoozed.text
    assert snoozed.json()["reminder"]["status"] == "scheduled"
    assert t0 + 900 <= snoozed.json()["reminder"]["next_fire_at"] <= t1 + 900 + 2

    until = at("2031-02-13", "08:30")
    by_until = client.post(f"/api/reminders/{rid}/snooze", json={"until": until})
    assert by_until.status_code == 200 and by_until.json()["reminder"]["next_fire_at"] == until
    assert client.post(f"/api/reminders/{rid}/snooze", json={"until": at("2000-01-01", "00:00")}).status_code == 422
    assert client.post(f"/api/reminders/{rid}/snooze", json={"minutes": 0}).status_code == 422
    # 空 body 使用默认 10 分钟
    t0 = int(time.time())
    no_body = client.post(f"/api/reminders/{rid}/snooze")
    t1 = int(time.time())
    assert no_body.status_code == 200, no_body.text
    assert t0 + 600 <= no_body.json()["reminder"]["next_fire_at"] <= t1 + 600 + 2
    assert client.post("/api/reminders/NO-SUCH/snooze", json={"minutes": 5}).status_code == 404

    done = client.post(f"/api/reminders/{rid}/done")
    assert done.status_code == 200 and done.json()["reminder"]["status"] == "done"
    assert rid in {r["id"] for r in client.get("/api/reminders?status=done").json()["reminders"]}
    assert client.post("/api/reminders/NO-SUCH/done").status_code == 404

    dismissed = client.delete(f"/api/reminders/{rid}")
    assert dismissed.status_code == 200 and dismissed.json()["reminder"]["status"] == "dismissed"
    assert rid in {r["id"] for r in client.get("/api/reminders?status=dismissed").json()["reminders"]}
    assert client.delete("/api/reminders/NO-SUCH").status_code == 404
    # design 的 dismiss 别名也真实可用
    rid2 = client.post("/api/reminders", json={"text": unique("dismiss别名"), "remind_at": at("2031-02-14", "09:00")}).json()["reminder"]["id"]
    assert client.post(f"/api/reminders/{rid2}/dismiss").json()["reminder"]["status"] == "dismissed"

    for payload in (
        {"text": "x"},
        {"remind_at": base},
        {"text": "", "remind_at": base},
        {"text": "x", "remind_at": "bad"},
        {"text": "x", "remind_at": base, "recurrence_rule": "FREQ=YEARLY"},
        {"text": "x", "remind_at": base, "channels": ["telegram"]},
    ):
        assert client.post("/api/reminders", json=payload).status_code == 422, payload

    # 时间可用 ISO 字符串
    iso = client.post("/api/reminders", json={"text": unique("ISO时间提醒"), "remind_at": "2031-02-15T09:30:00"})
    assert iso.status_code == 200 and iso.json()["reminder"]["remind_at"] == at("2031-02-15", "09:30")


def test_calendar_api(client):
    day = "2031-08-15"
    t = lambda hhmm: at(day, hhmm)
    title = unique("API日程")
    resp = client.post("/api/calendar/events", json={
        "title": title, "start_at": f"{day}T10:00:00", "end_at": t("11:00"),
        "location": "会议室A", "notes": "备注", "unknown_field": 1,
    })
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body.keys()) == {"event", "conflicts"} and body["conflicts"] == []
    first = body["event"]
    assert first["title"] == title and first["start_at"] == t("10:00") and first["end_at"] == t("11:00")
    assert first["all_day"] is False and first["location"] == "会议室A"
    assert "unknown_field" not in first

    second_resp = client.post("/api/calendar/events", json={
        "title": unique("API日程-重叠"), "start_at": t("10:30"), "end_at": t("11:30"),
    })
    assert second_resp.status_code == 200
    second = second_resp.json()["event"]
    conflict_ids = {c["id"] for c in second_resp.json()["conflicts"]}
    assert first["id"] in conflict_ids

    assert client.post("/api/calendar/events", json={"title": "x", "start_at": t("11:00"), "end_at": t("10:00")}).status_code == 422
    assert client.post("/api/calendar/events", json={"title": "", "start_at": t("10:00")}).status_code == 422
    assert client.post("/api/calendar/events", json={"title": "x"}).status_code == 422
    assert client.post("/api/calendar/events", json={"title": "x", "start_at": "bad"}).status_code == 422

    from_epoch = day_bounds(day)[0]
    to_epoch_bound = day_bounds(day)[1]
    listed = client.get(f"/api/calendar/events?from={from_epoch}&to={to_epoch_bound}")
    assert listed.status_code == 200
    ids = {e["id"] for e in listed.json()["events"]}
    assert {first["id"], second["id"]} <= ids
    date_only = client.get(f"/api/calendar/events?from={day}&to={day}")
    assert {first["id"], second["id"]} <= {e["id"] for e in date_only.json()["events"]}
    assert client.get("/api/calendar/events?from=bad").status_code == 422
    assert client.get("/api/calendar/events").status_code == 200

    # 改期后不再冲突；再改回重叠时提示冲突
    moved = client.patch(f"/api/calendar/events/{first['id']}", json={
        "start_at": t("14:00"), "end_at": t("15:00"), "title": title + "-改",
    })
    assert moved.status_code == 200, moved.text
    assert moved.json()["event"]["start_at"] == t("14:00") and moved.json()["event"]["title"] == title + "-改"
    assert second["id"] not in {c["id"] for c in moved.json()["conflicts"]}
    overlap = client.patch(f"/api/calendar/events/{second['id']}", json={
        "start_at": t("14:30"), "end_at": t("15:30"),
    })
    assert overlap.status_code == 200 and first["id"] in {c["id"] for c in overlap.json()["conflicts"]}
    assert client.patch(f"/api/calendar/events/{first['id']}", json={"end_at": t("13:00")}).status_code == 422
    assert client.patch("/api/calendar/events/NO-SUCH", json={"title": "x"}).status_code == 404

    ics_resp = client.get(f"/api/calendar/export.ics?from={day}&to={day}")
    assert ics_resp.status_code == 200
    assert "text/calendar" in ics_resp.headers["content-type"]
    assert "attachment" in ics_resp.headers["content-disposition"]
    assert "whimnote.ics" in ics_resp.headers["content-disposition"]
    ics = ics_resp.text
    assert ics.startswith("BEGIN:VCALENDAR") and ics.rstrip().endswith("END:VCALENDAR")
    assert f"UID:{first['id']}@whimnote" in ics and f"UID:{second['id']}@whimnote" in ics
    assert "DTSTART:" in ics and "DTEND:" in ics and "SUMMARY:" in ics
    assert client.get("/api/calendar/export.ics?from=bad").status_code == 422

    deleted = client.delete(f"/api/calendar/events/{first['id']}")
    assert deleted.status_code == 200 and deleted.json()["event"]["id"] == first["id"]
    assert client.delete("/api/calendar/events/NO-SUCH").status_code == 404
    remaining = {e["id"] for e in client.get(f"/api/calendar/events?from={day}&to={day}").json()["events"]}
    assert first["id"] not in remaining and second["id"] in remaining
    assert f"UID:{first['id']}@whimnote" not in client.get(f"/api/calendar/export.ics?from={day}&to={day}").text


def test_today_and_briefings_api(client):
    day = "2031-04-04"
    start, _end = day_bounds(day)
    event = client.post("/api/calendar/events", json={
        "title": unique("Today日程API"), "start_at": start + 3600 * 9, "end_at": start + 3600 * 10,
    }).json()["event"]
    task_title = unique("Today到期API")
    task = client.post("/api/tasks", json={"title": task_title, "due_at": start + 3600 * 11}).json()["task"]

    today_resp = client.get(f"/api/today?date={day}")
    assert today_resp.status_code == 200, today_resp.text
    data = today_resp.json()
    required = {"date", "timezone", "events", "tasks_due", "tasks_overdue", "waiting",
                "reminders_due", "pending_changes", "brief"}
    assert required <= set(data.keys())
    assert data["date"] == day
    assert event["id"] in {e["id"] for e in data["events"]}
    assert task["id"] in {t["id"] for t in data["tasks_due"]}
    assert data["brief"]["kind"] == "daily" and data["brief"]["date_key"] == day
    assert data["brief"]["md"].strip()
    assert {"events", "tasks_due", "tasks_overdue", "waiting", "pending_changes", "reminders"} <= set(data["brief"]["content"].keys())
    assert client.get("/api/today?date=bad").status_code == 422

    # POST /api/briefings 重建（force）
    rebuilt = client.post("/api/briefings", json={"kind": "daily", "date": day, "force": True})
    assert rebuilt.status_code == 200, rebuilt.text
    briefing = rebuilt.json()["briefing"]
    assert briefing["id"] == data["brief"]["id"] and briefing["kind"] == "daily" and briefing["md"].strip()

    listed = client.get("/api/briefings?kind=daily&limit=200")
    assert listed.status_code == 200 and briefing["id"] in {b["id"] for b in listed.json()["briefings"]}
    weekly_ok = client.post("/api/briefings", json={"kind": "weekly", "date": day, "force": True})
    assert weekly_ok.status_code == 200
    weekly = weekly_ok.json()["briefing"]
    assert weekly["kind"] == "weekly" and {"completed", "overdue", "waiting", "upcoming"} <= set(weekly["content"].keys())
    assert weekly["md"].strip()
    assert briefing["id"] not in {b["id"] for b in client.get("/api/briefings?kind=weekly&limit=200").json()["briefings"]}

    assert client.post("/api/briefings", json={"kind": "yearly"}).status_code == 422
    assert client.post("/api/briefings", json={"kind": "daily", "date": "bad-date"}).status_code == 422
    assert client.get("/api/briefings?kind=bogus").status_code == 422

    # 无 body 默认：today 的 daily
    default_resp = client.post("/api/briefings")
    assert default_resp.status_code == 200, default_resp.text
    default_brief = default_resp.json()["briefing"]
    assert default_brief["kind"] == "daily" and default_brief["date_key"] == today_key()
