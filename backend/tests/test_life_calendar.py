"""life/calendar_service：CRUD、重叠查询、冲突、ICS 导出、事件。"""
from __future__ import annotations

from datetime import datetime, timezone as dt_timezone

import pytest

from app.life import calendar_service
from app.life.ics import escape_text, fold_line
from test_life_helpers import (
    at,
    cleanup_life_ids,
    ensure_db,
    events_since,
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


def _utc(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), tz=dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _ics_unfold(text: str) -> list[str]:
    """把折叠行还原成逻辑行列表（去掉 CRLF 与续行前导空格）。"""
    logical: list[str] = []
    for raw in text.split("\r\n"):
        if raw.startswith(" ") and logical:
            logical[-1] += raw[1:]
        elif raw:
            logical.append(raw)
    return logical


def test_event_crud_trip_fields_and_events():
    title = unique("日程")
    start = at("2031-08-01", "10:00")
    end = at("2031-08-01", "11:00")
    marker = latest_event_id()
    event = calendar_service.create_event({
        "title": title,
        "start_at": "2031-08-01T10:00:00",  # 无时区 ISO 按本地时区
        "end_at": end,
        "all_day": 1,
        "timezone": "Asia/Shanghai",
        "location": "会议室A",
        "notes": "备注\n第二行",
        "source_refs": [{"type": "message", "id": "M1"}],
        "trip_id": "TRIP1",
        "trip_version": 2,
    })
    assert event["id"]
    assert event["title"] == title
    assert event["start_at"] == start and event["end_at"] == end
    assert event["all_day"] is True
    assert event["timezone"] == "Asia/Shanghai"
    assert event["location"] == "会议室A" and event["notes"] == "备注\n第二行"
    assert event["source_refs"] == [{"type": "message", "id": "M1"}]
    assert event["trip_id"] == "TRIP1" and event["trip_version"] == 2
    assert calendar_service.get_event(event["id"]) == event
    assert calendar_service.get_event("NO-SUCH") is None
    created = events_since(marker, "event_changed")
    assert any(e["data"]["id"] == event["id"] and e["data"]["action"] == "created" for e in created)

    marker2 = latest_event_id()
    updated = calendar_service.update_event(event["id"], {
        "title": title + "-改",
        "start_at": at("2031-08-01", "10:30"),
        "end_at": at("2031-08-01", "11:30"),
        "all_day": False,
        "location": "线上",
        "trip_version": None,
    })
    assert updated["title"] == title + "-改"
    assert updated["start_at"] == at("2031-08-01", "10:30") and updated["end_at"] == at("2031-08-01", "11:30")
    assert updated["all_day"] is False and updated["location"] == "线上" and updated["trip_version"] is None
    assert updated["trip_id"] == "TRIP1"  # 未提供的字段保持
    assert updated["created_at"] == event["created_at"] and updated["updated_at"] >= event["updated_at"]
    assert any(e["data"]["action"] == "updated" for e in events_since(marker2, "event_changed"))

    marker3 = latest_event_id()
    snapshot = calendar_service.delete_event(event["id"])
    assert snapshot["id"] == event["id"] and snapshot["title"] == title + "-改"
    assert calendar_service.get_event(event["id"]) is None  # 物理删
    assert any(e["data"]["action"] == "deleted" for e in events_since(marker3, "event_changed"))
    with pytest.raises(ValueError):
        calendar_service.delete_event(event["id"])
    with pytest.raises(ValueError):
        calendar_service.update_event(event["id"], {"title": "x"})


def test_event_default_end_and_validation():
    start = at("2031-08-02", "09:15")
    event = calendar_service.create_event({"title": unique("默认时长"), "start_at": start})
    assert event["end_at"] == start + 3600
    assert event["all_day"] is False and event["timezone"] == "Asia/Shanghai"

    with pytest.raises(ValueError):
        calendar_service.create_event({"title": "", "start_at": start})
    with pytest.raises(ValueError):
        calendar_service.create_event({"title": "x"})
    with pytest.raises(ValueError):
        calendar_service.create_event({"title": "x", "start_at": "bad"})
    with pytest.raises(ValueError):
        calendar_service.create_event({"title": "x", "start_at": start, "end_at": start - 1})
    with pytest.raises(ValueError):
        calendar_service.create_event({"title": "x", "start_at": start, "timezone": "Bad/Zone"})
    # 允许 end == start（零时长）
    zero = calendar_service.create_event({"title": unique("零时长"), "start_at": start, "end_at": start})
    assert zero["start_at"] == zero["end_at"]
    with pytest.raises(ValueError):
        calendar_service.update_event(zero["id"], {"end_at": start - 10})
    with pytest.raises(ValueError):
        calendar_service.update_event("NO-SUCH", {"title": "x"})


def test_list_events_overlap_window():
    day = "2031-05-01"
    t = lambda hhmm: at(day, hhmm)
    a = calendar_service.create_event({"title": unique("A"), "start_at": t("09:00"), "end_at": t("10:00")})
    b = calendar_service.create_event({"title": unique("B"), "start_at": t("09:30"), "end_at": t("10:30")})
    c = calendar_service.create_event({"title": unique("C"), "start_at": t("10:00"), "end_at": t("11:00")})
    d = calendar_service.create_event({"title": unique("D"), "start_at": t("11:00"), "end_at": t("12:00")})
    e = calendar_service.create_event({"title": unique("E"), "start_at": t("10:30"), "end_at": t("10:45")})

    ids = {ev["id"] for ev in calendar_service.list_events(from_ts=t("10:00"), to_ts=t("11:00"))}
    assert b["id"] in ids and c["id"] in ids and e["id"] in ids
    assert a["id"] not in ids and d["id"] not in ids  # 首尾相接不算重叠

    # date-only 当天整天
    day_ids = {ev["id"] for ev in calendar_service.list_events(from_ts=day, to_ts=day)}
    assert {a["id"], b["id"], c["id"], d["id"], e["id"]} <= day_ids

    # 只给 from：持续到该时刻之后的事件（含正在进行的）
    from_only = {ev["id"] for ev in calendar_service.list_events(from_ts=t("10:45"))}
    assert c["id"] in from_only and d["id"] in from_only
    assert b["id"] not in from_only and e["id"] not in from_only

    # 只给 to
    to_only = {ev["id"] for ev in calendar_service.list_events(to_ts=t("09:45"))}
    assert a["id"] in to_only and b["id"] in to_only and c["id"] not in to_only

    # 无参数返回全部
    all_ids = {ev["id"] for ev in calendar_service.list_events()}
    assert {a["id"], b["id"], c["id"], d["id"], e["id"]} <= all_ids

    # 起止颠倒 → 空
    assert calendar_service.list_events(from_ts=t("12:00"), to_ts=t("11:00")) == []
    # 排序按 start_at 升序
    listed = calendar_service.list_events(from_ts=t("09:00"), to_ts=t("11:00"))
    starts = [ev["start_at"] for ev in listed]
    assert starts == sorted(starts)


def test_find_conflicts():
    t = lambda hhmm: at("2031-06-01", hhmm)
    base = calendar_service.create_event({"title": unique("冲突基准"), "start_at": t("10:00"), "end_at": t("11:00")})

    def conflict_ids(start, end, exclude_id=None):
        return {ev["id"] for ev in calendar_service.find_conflicts(start, end, exclude_id=exclude_id)}

    assert base["id"] in conflict_ids(t("10:30"), t("11:30"))
    assert base["id"] in conflict_ids(t("09:30"), t("10:30"))
    assert base["id"] in conflict_ids(t("10:00"), t("11:00"))
    assert base["id"] in conflict_ids(t("10:15"), t("10:45"))  # 新事件在既有事件内部
    assert base["id"] not in conflict_ids(t("11:00"), t("12:00"))  # 相邻不算
    assert base["id"] not in conflict_ids(t("08:00"), t("10:00"))
    assert base["id"] not in conflict_ids(t("10:30"), t("11:30"), exclude_id=base["id"])
    # 零时长新事件（点）在既有事件内部仍算冲突
    assert base["id"] in conflict_ids(t("10:30"), t("10:30"))
    with pytest.raises(ValueError):
        calendar_service.find_conflicts(t("11:00"), t("10:00"))


def test_ics_export_escaping_uid_and_range():
    title = f"{unique('ICS')}, 评审; 重点\n第二行"
    location = "会议室, A; B"
    notes = "备注; 第一行\n第二行"
    start = at("2031-07-01", "09:00")
    end = at("2031-07-01", "10:00")
    ev = calendar_service.create_event({
        "title": title, "start_at": start, "end_at": end, "all_day": True,
        "location": location, "notes": notes,
    })
    other = calendar_service.create_event({
        "title": unique("范围外"), "start_at": at("2031-07-02", "09:00"), "end_at": at("2031-07-02", "10:00"),
    })

    ics = calendar_service.export_ics(from_ts="2031-07-01", to_ts="2031-07-01")
    assert ics.startswith("BEGIN:VCALENDAR\r\n")
    assert ics.endswith("END:VCALENDAR\r\n")
    logical = _ics_unfold(ics)
    assert "VERSION:2.0" in logical
    assert f"UID:{ev['id']}@whimnote" in logical
    assert f"UID:{other['id']}@whimnote" not in ics
    assert f"DTSTART:{_utc(start)}" in logical and f"DTEND:{_utc(end)}" in logical
    assert "SUMMARY:" + escape_text(title) in logical
    assert "LOCATION:" + escape_text(location) in logical
    assert "DESCRIPTION:" + escape_text(notes) in logical
    assert "X-WHIMNOTE-ALL-DAY:TRUE" in logical
    assert "\\," in ics and "\\;" in ics and "\\n" in ics

    # 每条物理行 <= 75 octets（UTF-8）
    for line in ics.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75

    # 无范围导出包含全部（含 other）
    full = calendar_service.export_ics()
    assert f"UID:{ev['id']}@whimnote" in full and f"UID:{other['id']}@whimnote" in full

    # 长中文标题折叠后可还原
    long_title = "很长的日程标题" * 20
    assert len(long_title.encode("utf-8")) > 75
    folded = fold_line("SUMMARY:" + escape_text(long_title))
    assert len(folded) > 1
    assert all(len(part.encode("utf-8")) <= 75 for part in folded)
    assert all(part.startswith(" ") for part in folded[1:])
    assert folded[0] + "".join(part[1:] for part in folded[1:]) == "SUMMARY:" + escape_text(long_title)
    assert fold_line("SHORT:x") == ["SHORT:x"]
    assert escape_text("a\\b,c;d\ne") == "a\\\\b\\,c\\;d\\ne"
