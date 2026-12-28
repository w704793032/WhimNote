"""life/reminders：重复规则、fire_due_reminders 幂等/推进、SMTP 记录、snooze/lifecycle、reminder_loop。"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.db import read_conn
from app.life import reminders, smtp_helper
from app.life.recurrence import parse_rule
from app.timeutil import day_bounds, to_epoch
from test_life_helpers import (
    at,
    cleanup_life_ids,
    ensure_db,
    events_since,
    fake_settings,
    latest_event_id,
    snapshot_life_ids,
    unique,
)


@pytest.fixture(autouse=True)
def _life_db():
    ensure_db()
    before = snapshot_life_ids()
    yield
    cleanup_life_ids(before)


def _fire(ts: int) -> list[dict]:
    return asyncio.run(reminders.fire_due_reminders(now_ts=ts))


def _delivery_rows(reminder_id: str) -> list[dict]:
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM reminder_delivery WHERE reminder_id = ? ORDER BY occurrence_at, channel",
            (reminder_id,),
        ).fetchall()
    return [dict(row) for row in rows]


# 2031-01-01 是周三；2031-01-06 是周一。
BASE = at("2031-01-01", "09:00")


def test_parse_rule_subset_and_errors():
    assert parse_rule("") is None
    assert parse_rule(None) is None
    r = parse_rule("RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=5;BYDAY=MO,FR")
    assert r is not None
    assert r.freq == "WEEKLY" and r.interval == 2 and r.count == 5 and r.byday == (0, 4)
    assert r.raw == "RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=5;BYDAY=MO,FR"

    daily = parse_rule("freq=daily;interval=3")
    assert daily is not None and daily.freq == "DAILY" and daily.interval == 3
    assert daily.count is None and daily.until is None

    until_utc = parse_rule("FREQ=DAILY;UNTIL=20310103T010000Z")
    assert until_utc is not None and until_utc.until == to_epoch("2031-01-03T01:00:00+00:00")
    until_epoch = parse_rule(f"FREQ=DAILY;UNTIL={BASE + 5}")
    assert until_epoch is not None and until_epoch.until == BASE + 5
    until_date = parse_rule("FREQ=DAILY;UNTIL=2031-01-03")
    assert until_date is not None and until_date.until == day_bounds("2031-01-03")[1] - 1
    monthly = parse_rule("FREQ=MONTHLY;INTERVAL=1")
    assert monthly is not None and monthly.freq == "MONTHLY"

    for bad in (
        "FREQ=YEARLY",
        "FREQ=DAILY;INTERVAL=0",
        "FREQ=DAILY;COUNT=0",
        "FREQ=DAILY;COUNT=x",
        "FREQ=DAILY;BYDAY=MO",
        "FREQ=WEEKLY;BYDAY=XX",
        "FREQ=DAILY;FOO=1",
        "FREQ=DAILY;UNTIL=not-a-time",
        "garbage",
        "FREQ=DAILY;COUNT=1;COUNT=2",
    ):
        with pytest.raises(ValueError):
            parse_rule(bad)
    with pytest.raises(ValueError):
        parse_rule(123)  # type: ignore[arg-type]


def test_fire_once_idempotent_and_event():
    base = BASE
    title = unique("一次性提醒")
    reminder = reminders.create_reminder({"text": title, "remind_at": base})
    assert reminder["status"] == "scheduled" and reminder["next_fire_at"] == base
    assert reminder["recurrence_rule"] == "" and reminder["channels"] == ["in_app"]

    assert _fire(base - 1) == []

    marker = latest_event_id()
    fired = _fire(base)
    assert len(fired) == 1
    item = fired[0]
    assert item["id"] == reminder["id"] and item["occurrence_at"] == base
    assert item["status"] == "done"
    assert item["deliveries"][0]["channel"] == "in_app" and item["deliveries"][0]["status"] == "sent"

    saved = reminders.get_reminder(reminder["id"])
    assert saved["status"] == "done"
    assert saved["last_fired_at"] == base
    assert saved["next_fire_at"] == base  # 最后 occurrence 保留
    rows = _delivery_rows(reminder["id"])
    assert len(rows) == 1
    assert rows[0]["channel"] == "in_app" and rows[0]["status"] == "sent"
    assert rows[0]["occurrence_at"] == base and rows[0]["attempts"] == 1 and rows[0]["sent_at"] == base

    due_events = events_since(marker, "reminder_due")
    matched = [e for e in due_events if e["data"]["reminder_id"] == reminder["id"]]
    assert len(matched) == 1
    data = matched[0]["data"]
    assert data["text"] == title and data["remind_at"] == base and data["occurrence_at"] == base
    assert data["next_fire_at"] is None and data["status"] == "done"

    # 幂等：同一时间再次扫描没有丢重复投递/重复事件
    assert _fire(base) == []
    assert len(_delivery_rows(reminder["id"])) == 1
    assert len([e for e in events_since(marker, "reminder_due") if e["data"]["reminder_id"] == reminder["id"]]) == 1


def test_fire_daily_recurrence():
    reminder = reminders.create_reminder({
        "text": unique("每日提醒"), "remind_at": BASE, "recurrence_rule": "FREQ=DAILY",
    })
    first = _fire(BASE)
    assert len(first) == 1 and first[0]["status"] == "scheduled"
    assert first[0]["next_fire_at"] == at("2031-01-02", "09:00")
    saved = reminders.get_reminder(reminder["id"])
    assert saved["status"] == "scheduled" and saved["next_fire_at"] == at("2031-01-02", "09:00")
    assert saved["last_fired_at"] == BASE and saved["remind_at"] == BASE

    second = _fire(at("2031-01-02", "09:00"))
    assert len(second) == 1 and second[0]["status"] == "scheduled"
    assert second[0]["next_fire_at"] == at("2031-01-03", "09:00")
    assert [r["occurrence_at"] for r in _delivery_rows(reminder["id"])] == [BASE, at("2031-01-02", "09:00")]

    # 再次扫描同一时刻不会再触发
    assert _fire(at("2031-01-02", "09:00")) == []
    reminders.complete_reminder(reminder["id"])
    assert _fire(at("2031-01-03", "09:00")) == []


def test_fire_weekly_interval_count_exhausts():
    reminder = reminders.create_reminder({
        "text": unique("双周提醒"), "remind_at": BASE,
        "recurrence_rule": "FREQ=WEEKLY;INTERVAL=2;COUNT=2",
    })
    first = _fire(BASE)
    assert len(first) == 1 and first[0]["status"] == "scheduled"
    assert first[0]["next_fire_at"] == at("2031-01-15", "09:00")  # +14 天
    second = _fire(at("2031-01-15", "09:00"))
    assert len(second) == 1
    # 返回/落库的 reminder dict 里 next_fire_at 保留最后一次 occurrence；事件 payload 的 next_fire_at 为 None
    assert second[0]["status"] == "done" and second[0]["next_fire_at"] == at("2031-01-15", "09:00")
    saved = reminders.get_reminder(reminder["id"])
    assert saved["status"] == "done" and saved["next_fire_at"] == at("2031-01-15", "09:00")
    assert len(_delivery_rows(reminder["id"])) == 2
    # COUNT 用尽后更晚也不触发
    assert _fire(at("2031-01-29", "09:00")) == []
    assert len(_delivery_rows(reminder["id"])) == 2


def test_fire_monthly_clamps_to_month_end():
    base = at("2027-01-31", "09:00")
    reminder = reminders.create_reminder({
        "text": unique("每月提醒"), "remind_at": base, "recurrence_rule": "FREQ=MONTHLY",
    })
    first = _fire(base)
    assert first[0]["next_fire_at"] == at("2027-02-28", "09:00")
    second = _fire(at("2027-02-28", "09:00"))
    assert second[0]["next_fire_at"] == at("2027-03-31", "09:00")
    third = _fire(at("2027-03-31", "09:00"))
    assert third[0]["next_fire_at"] == at("2027-04-30", "09:00")
    assert reminders.get_reminder(reminder["id"])["status"] == "scheduled"


def test_fire_weekly_byday_sequence():
    monday = at("2031-01-06", "09:00")
    reminder = reminders.create_reminder({
        "text": unique("BYDAY 提醒"), "remind_at": monday,
        "recurrence_rule": "FREQ=WEEKLY;BYDAY=MO,WE,FR",
    })
    first = _fire(monday)
    assert first[0]["next_fire_at"] == at("2031-01-08", "09:00")  # 周三
    second = _fire(at("2031-01-08", "09:00"))
    assert second[0]["next_fire_at"] == at("2031-01-10", "09:00")  # 周五
    third = _fire(at("2031-01-10", "09:00"))
    assert third[0]["next_fire_at"] == at("2031-01-13", "09:00")  # 下周一
    assert len(_delivery_rows(reminder["id"])) == 3


def test_fire_until_boundary():
    until = at("2031-01-03", "09:00")
    reminder = reminders.create_reminder({
        "text": unique("截止提醒"), "remind_at": BASE,
        "recurrence_rule": f"FREQ=DAILY;UNTIL={until}",
    })
    first = _fire(BASE)
    assert first[0]["next_fire_at"] == at("2031-01-02", "09:00")
    second = _fire(at("2031-01-02", "09:00"))
    assert second[0]["next_fire_at"] == until
    third = _fire(until)  # UNTIL 含边界
    assert third[0]["status"] == "done" and third[0]["next_fire_at"] == until
    assert len(_delivery_rows(reminder["id"])) == 3


def test_fire_skips_missed_slots_after_downtime():
    reminder = reminders.create_reminder({
        "text": unique("停机补扫"), "remind_at": BASE, "recurrence_rule": "FREQ=DAILY",
    })
    late = at("2031-01-04", "09:00") + 10
    fired = _fire(late)
    assert len(fired) == 1
    # 只补发 next_fire_at 这一次，不连发积压；下一次跳到 now 之后最近的槽位
    assert fired[0]["occurrence_at"] == BASE
    assert fired[0]["status"] == "scheduled"
    assert fired[0]["next_fire_at"] == at("2031-01-05", "09:00")
    assert len(_delivery_rows(reminder["id"])) == 1
    assert reminders.get_reminder(reminder["id"])["next_fire_at"] == at("2031-01-05", "09:00")


def test_fire_count_with_missed_slots_terminates():
    reminder = reminders.create_reminder({
        "text": unique("COUNT 补扫"), "remind_at": BASE,
        "recurrence_rule": "FREQ=DAILY;COUNT=3",
    })
    assert _fire(BASE)[0]["next_fire_at"] == at("2031-01-02", "09:00")
    late = at("2031-01-11", "09:00")
    second = _fire(late)
    assert len(second) == 1
    assert second[0]["occurrence_at"] == at("2031-01-02", "09:00")
    # 已到 COUNT 上限（中间错过的槽位也算 occurrence），不再排下一次
    assert second[0]["status"] == "done" and second[0]["next_fire_at"] == at("2031-01-02", "09:00")
    assert reminders.get_reminder(reminder["id"])["status"] == "done"
    assert _fire(late) == []


def _clear_smtp(monkeypatch):
    settings = fake_settings(
        smtp_host="", smtp_port=587, smtp_user="", smtp_password="", smtp_from="", smtp_to="",
        smtp_tls=False, smtp_timeout_seconds=1,
    )
    monkeypatch.setattr(reminders, "get_settings", lambda: settings)
    return settings


def test_email_skipped_when_smtp_not_configured(monkeypatch):
    _clear_smtp(monkeypatch)
    reminder = reminders.create_reminder({
        "text": unique("邮件未配置"), "remind_at": BASE, "channels": ["in_app", "email"],
    })
    fired = _fire(BASE)
    assert len(fired) == 1
    by_channel = {d["channel"]: d for d in fired[0]["deliveries"]}
    assert by_channel["in_app"]["status"] == "sent"
    assert by_channel["email"]["status"] == "skipped" and "SMTP" in (by_channel["email"]["error"] or "")
    rows = _delivery_rows(reminder["id"])
    assert {r["channel"]: r["status"] for r in rows} == {"in_app": "sent", "email": "skipped"}
    # 提醒仍然推进为 done，不因邮件未配置卡住
    assert reminders.get_reminder(reminder["id"])["status"] == "done"


def test_email_sent_and_failed_recorded(monkeypatch):
    settings = fake_settings(
        smtp_host="smtp.example.test", smtp_port=2525, smtp_user="", smtp_password="",
        smtp_from="bot@example.test", smtp_to="me@example.test", smtp_tls=False, smtp_timeout_seconds=1,
    )
    monkeypatch.setattr(reminders, "get_settings", lambda: settings)
    calls: list[dict] = []

    def fake_send(subject, body, *, settings=None):
        calls.append({"subject": subject, "body": body, "settings": settings})
        return None

    monkeypatch.setattr(smtp_helper, "send_email", fake_send)
    text = unique("邮件成功")
    reminder = reminders.create_reminder({
        "text": text, "remind_at": BASE, "channels": ["in_app", "browser", "email"],
    })
    fired = _fire(BASE)
    assert len(fired) == 1
    by_channel = {d["channel"]: d for d in fired[0]["deliveries"]}
    assert by_channel["in_app"]["status"] == "sent"
    assert by_channel["browser"]["status"] == "sent"
    assert by_channel["email"]["status"] == "sent" and by_channel["email"]["sent_at"] is not None
    assert by_channel["email"]["error"] is None
    assert len(calls) == 1
    assert calls[0]["settings"] is settings
    assert text in calls[0]["subject"] and text in calls[0]["body"]
    assert "2031-01-01" in calls[0]["body"]  # 邮件正文回显本地时间
    rows = _delivery_rows(reminder["id"])
    assert {r["channel"]: r["status"] for r in rows} == {"browser": "sent", "email": "sent", "in_app": "sent"}

    # 失败路径
    def fail_send(subject, body, *, settings=None):
        raise RuntimeError("smtp boom")

    monkeypatch.setattr(smtp_helper, "send_email", fail_send)
    text2 = unique("邮件失败")
    reminder2 = reminders.create_reminder({
        "text": text2, "remind_at": BASE, "channels": ["in_app", "email"],
    })
    fired2 = _fire(BASE)
    assert len(fired2) == 1 and fired2[0]["id"] == reminder2["id"]
    by_channel2 = {d["channel"]: d for d in fired2[0]["deliveries"]}
    assert by_channel2["in_app"]["status"] == "sent"
    assert by_channel2["email"]["status"] == "failed"
    assert "smtp boom" in (by_channel2["email"]["error"] or "")
    rows2 = {r["channel"]: r for r in _delivery_rows(reminder2["id"])}
    assert rows2["email"]["status"] == "failed" and rows2["email"]["attempts"] == 1
    # 邮件失败不影响提醒推进
    assert reminders.get_reminder(reminder2["id"])["status"] == "done"


def test_snooze_and_lifecycle():
    future = at("2031-03-01", "09:00")
    reminder = reminders.create_reminder({"text": unique("延后提醒"), "remind_at": future})
    rid = reminder["id"]
    before = reminders.get_reminder(rid)

    import time as _time
    t0 = int(_time.time())
    snoozed = reminders.snooze_reminder(rid, minutes=10)
    t1 = int(_time.time())
    assert snoozed["status"] == "scheduled"
    assert t0 + 600 <= snoozed["next_fire_at"] <= t1 + 600
    assert snoozed["remind_at"] == before["remind_at"]  # 只改下一次

    until = at("2031-03-02", "08:30")
    by_until = reminders.snooze_reminder(rid, minutes=999, until=until)
    assert by_until["next_fire_at"] == until and by_until["status"] == "scheduled"
    with pytest.raises(ValueError):
        reminders.snooze_reminder(rid, until=int(_time.time()) - 10)
    with pytest.raises(ValueError):
        reminders.snooze_reminder(rid, minutes=0)

    done = reminders.complete_reminder(rid)
    assert done["status"] == "done"
    done_again = reminders.complete_reminder(rid)
    assert done_again["status"] == "done"
    reactivated = reminders.snooze_reminder(rid, minutes=10)
    assert reactivated["status"] == "scheduled"

    dismissed = reminders.delete_reminder(rid)
    assert dismissed["status"] == "dismissed"
    assert reminders.dismiss_reminder(rid)["status"] == "dismissed"
    assert reminders.snooze_reminder(rid, minutes=5)["status"] == "scheduled"

    assert reminders.get_reminder("NO-SUCH") is None
    for fn in (reminders.complete_reminder, reminders.delete_reminder):
        with pytest.raises(ValueError):
            fn("NO-SUCH")
    with pytest.raises(ValueError):
        reminders.snooze_reminder("NO-SUCH", minutes=5)
    with pytest.raises(ValueError):
        reminders.update_reminder("NO-SUCH", {"text": "x"})


def test_list_reminders_filters_and_limit():
    scheduled = reminders.create_reminder({"text": unique("列表-计划"), "remind_at": at("2031-05-01", "09:00")})
    done = reminders.create_reminder({"text": unique("列表-完成"), "remind_at": at("2031-05-02", "09:00")})
    reminders.complete_reminder(done["id"])
    dismissed = reminders.create_reminder({"text": unique("列表-忽略"), "remind_at": at("2031-05-03", "09:00")})
    reminders.delete_reminder(dismissed["id"])

    scheduled_ids = {r["id"] for r in reminders.list_reminders(status="scheduled")}
    assert scheduled["id"] in scheduled_ids and done["id"] not in scheduled_ids and dismissed["id"] not in scheduled_ids
    done_ids = {r["id"] for r in reminders.list_reminders(status="done")}
    assert done["id"] in done_ids and scheduled["id"] not in done_ids
    dismissed_ids = {r["id"] for r in reminders.list_reminders(status="dismissed")}
    assert dismissed["id"] in dismissed_ids
    all_ids = {r["id"] for r in reminders.list_reminders()}
    assert {scheduled["id"], done["id"], dismissed["id"]} <= all_ids
    assert all_ids == {r["id"] for r in reminders.list_reminders(status="all")}
    assert {r["id"] for r in reminders.list_reminders(limit=500)} >= all_ids
    with pytest.raises(ValueError):
        reminders.list_reminders(status="bogus")


def test_create_update_validation_and_reschedule():
    with pytest.raises(ValueError):
        reminders.create_reminder({"text": "", "remind_at": BASE})
    with pytest.raises(ValueError):
        reminders.create_reminder({"text": "x"})
    with pytest.raises(ValueError):
        reminders.create_reminder({"text": "x", "remind_at": "bad"})
    with pytest.raises(ValueError):
        reminders.create_reminder({"text": "x", "remind_at": BASE, "recurrence_rule": "FREQ=YEARLY"})
    with pytest.raises(ValueError):
        reminders.create_reminder({"text": "x", "remind_at": BASE, "channels": ["telegram"]})
    with pytest.raises(ValueError):
        reminders.create_reminder({"text": "x", "remind_at": BASE, "timezone": "Mars/Olympus"})

    reminder = reminders.create_reminder({
        "text": unique("改期提醒"), "remind_at": BASE, "timezone": "Asia/Shanghai",
        "channels": ["in_app", "email", "email"], "source_refs": [{"type": "message", "id": "M1"}],
    })
    assert reminder["channels"] == ["in_app", "email"]
    assert reminder["source_refs"] == [{"type": "message", "id": "M1"}]

    updated = reminders.update_reminder(reminder["id"], {"text": "新的文案", "recurrence_rule": "FREQ=WEEKLY"})
    assert updated["text"] == "新的文案" and updated["recurrence_rule"] == "FREQ=WEEKLY"
    assert updated["next_fire_at"] == BASE  # 只改规则不改调度位

    new_time = at("2031-06-01", "10:00")
    moved = reminders.update_reminder(reminder["id"], {"remind_at": new_time})
    assert moved["remind_at"] == new_time and moved["next_fire_at"] == new_time

    with pytest.raises(ValueError):
        reminders.update_reminder(reminder["id"], {"recurrence_rule": "FREQ=HOURLY"})
    with pytest.raises(ValueError):
        reminders.update_reminder(reminder["id"], {"channels": ["sms"]})
    with pytest.raises(ValueError):
        reminders.update_reminder(reminder["id"], {"remind_at": None})

    # 已完成的一次性提醒改期 → 自动重新 scheduled
    one = reminders.create_reminder({"text": unique("重新激活"), "remind_at": BASE})
    reminders.complete_reminder(one["id"])
    moved2 = reminders.update_reminder(one["id"], {"remind_at": at("2031-07-01", "09:00")})
    assert moved2["status"] == "scheduled" and moved2["next_fire_at"] == at("2031-07-01", "09:00")


def test_reminder_loop_runs_survives_errors_and_stops(monkeypatch):
    async def scenario():
        calls: list = []

        async def fake_fire(now_ts=None):
            calls.append(now_ts)
            if len(calls) == 1:
                raise RuntimeError("first scan explodes")
            return []

        monkeypatch.setattr(reminders, "fire_due_reminders", fake_fire)
        monkeypatch.setattr(reminders, "get_settings", lambda: fake_settings(reminder_poll_seconds=0.01))
        stop = asyncio.Event()
        task = asyncio.create_task(reminders.reminder_loop(stop))
        deadline = time.time() + 2.0
        while len(calls) < 2 and time.time() < deadline:
            await asyncio.sleep(0.01)
        assert len(calls) >= 2, "reminder_loop 应在首轮失败后继续下一轮"
        stop.set()
        await asyncio.wait_for(task, timeout=1.0)
        assert task.done() and not task.cancelled()

        # 已置位的 stop_event → 立即返回，不再调用
        calls.clear()
        stop2 = asyncio.Event()
        stop2.set()
        await asyncio.wait_for(reminders.reminder_loop(stop2), timeout=1.0)
        assert calls == []

    asyncio.run(scenario())
