import asyncio
from datetime import date

from app.travel.engine import (
    apply_operations,
    normalize_day_plan_times,
    parse_rule_day,
    parse_rule_operations,
    replan_if_needed,
    sanitize_operations,
)
from app.travel.planner import build_itinerary
from app.travel.schemas import TripCreate


class OfflineAmap:
    configured = False


def test_rule_parser_understands_move_without_treating_keep_as_lock():
    itinerary = {"places": [{"name": "本帮菜午餐", "type": "restaurant"}]}
    operations = parse_rule_operations("把本帮菜午餐调到第一天，并保留其他地点", itinerary)
    assert operations == [{"type": "move", "target": "本帮菜午餐", "day": 1}]


def test_rule_parser_lock_remove_pace_walking_and_rain():
    itinerary = {"places": [{"name": "宽窄巷子", "type": "attraction"}, {"name": "人民公园", "type": "attraction"}]}
    assert {"type": "lock", "target": "宽窄巷子"} in parse_rule_operations("锁定宽窄巷子", itinerary)
    assert {"type": "unlock", "target": "宽窄巷子"} in parse_rule_operations("解锁宽窄巷子", itinerary)
    assert {"type": "remove", "target": "人民公园"} in parse_rule_operations("把人民公园删掉", itinerary)
    assert {"type": "remove", "target": "人民公园"} not in parse_rule_operations("不要删除人民公园", itinerary)
    assert {"type": "set_pace", "pace": "balanced"} in parse_rule_operations("改成均衡节奏", itinerary)
    assert {"type": "set_max_walking_km", "value": 4.0} in parse_rule_operations("步行不超过 4 公里", itinerary)
    assert {"type": "rain_replan"} in parse_rule_operations("下雨了，下午换室内", itinerary)


def test_rule_parser_day_numbers_include_up_to_14():
    places = [{"name": "人民公园", "type": "attraction"}]
    assert parse_rule_operations("把人民公园移到第三天", {"places": places}) == [{"type": "move", "target": "人民公园", "day": 3}]
    assert parse_rule_operations("把人民公园移到第 8 天", {"places": places})[0]["day"] == 8
    assert parse_rule_operations("把人民公园移到第十二天", {"places": places})[0]["day"] == 12
    assert parse_rule_operations("把人民公园移到第十四天", {"places": places})[0]["day"] == 14
    assert parse_rule_day("两") == 2
    assert parse_rule_day("十") == 10
    assert parse_rule_day("20") is None


def test_second_day_too_full_eases_day_without_reschedule():
    itinerary = {
        "places": [{"name": "A", "type": "attraction"}, {"name": "B", "type": "attraction"}, {"name": "C", "type": "attraction"}],
        "day_plans": [
            {"day": 1, "items": [{"place_name": "A", "place_type": "attraction", "start_time": "09:00", "end_time": "10:00", "duration_minutes": 60, "locked": False}]},
            {"day": 2, "items": [
                {"place_name": "B", "place_type": "attraction", "start_time": "09:00", "end_time": "10:00", "duration_minutes": 60, "locked": False},
                {"place_name": "C", "place_type": "attraction", "start_time": "10:00", "end_time": "11:00", "duration_minutes": 60, "locked": True},
            ]},
        ],
    }
    operations = parse_rule_operations("第二天太满", itinerary)
    assert operations == [{"type": "ease_day", "day": 2}]
    updated, notes = apply_operations(itinerary, sanitize_operations(operations))
    names = [item["place_name"] for item in updated["day_plans"][1]["items"]]
    assert names == ["C"]  # 锁定项保留，未锁定的 B 被减掉
    assert "减负" in notes[0]
    assert any("减负" in warning for warning in updated["day_plans"][1]["warnings"])
    assert [item["place_name"] for item in itinerary["day_plans"][1]["items"]] == ["B", "C"], "不应修改原对象"


def test_move_reflows_overlapping_item_times():
    itinerary = {
        "places": [{"name": "午餐", "type": "restaurant"}],
        "day_plans": [
            {
                "day": 1,
                "items": [
                    {"place_name": "博物馆", "start_time": "12:00", "end_time": "14:00", "duration_minutes": 120, "travel_minutes_from_previous": 0},
                ],
            },
            {
                "day": 2,
                "items": [
                    {"place_name": "午餐", "start_time": "12:00", "end_time": "13:00", "duration_minutes": 60, "travel_minutes_from_previous": 20},
                ],
            },
        ],
    }
    updated, _ = apply_operations(itinerary, [{"type": "move", "target": "午餐", "day": 1}])
    lunch = next(item for item in updated["day_plans"][0]["items"] if item["place_name"] == "午餐")
    assert lunch["start_time"] == "14:20"
    assert lunch["end_time"] == "15:20"


def test_remove_and_lock_apply_to_items_and_places():
    itinerary = {
        "places": [{"name": "A", "type": "attraction"}, {"name": "B", "type": "attraction"}],
        "day_plans": [{"day": 1, "items": [{"place_name": "A"}, {"place_name": "B"}]}],
    }
    locked, notes = apply_operations(itinerary, [{"type": "lock", "target": "A"}])
    assert locked["places"][0]["locked"] is True
    assert locked["day_plans"][0]["items"][0]["locked"] is True
    assert "锁定" in notes[0]
    removed, notes = apply_operations(itinerary, [{"type": "remove", "target": "B"}])
    assert [p["name"] for p in removed["places"]] == ["A"]
    assert [i["place_name"] for i in removed["day_plans"][0]["items"]] == ["A"]
    assert "移除" in notes[0]


def test_unrecognized_operation_returns_helpful_note():
    itinerary = {"places": [{"name": "A"}], "day_plans": [{"day": 1, "items": []}]}
    updated, notes = apply_operations(itinerary, [])
    assert updated == itinerary or updated["places"] == itinerary["places"]
    assert "没有识别出" in notes[0]


def test_sanitize_operations_drops_bad_items_and_fills_target():
    ops = [
        {"type": "set_pace", "target": None, "pace": "balanced"},
        {"type": "set_pace", "pace": "warp"},
        {"type": "move", "target": "A", "day": "x"},
        {"type": "nonsense"},
        "bad",
        {"type": "set_max_walking_km", "value": "4.5"},
    ]
    sanitized = sanitize_operations(ops)
    assert sanitized == [
        {"type": "set_pace", "target": "", "pace": "balanced"},
        {"type": "set_max_walking_km", "target": "", "value": 4.5},
    ]


def test_rain_replan_marks_outdoor_when_weather_unavailable():
    itinerary = {
        "places": [{"name": "外滩", "type": "attraction"}],
        "day_plans": [{"day": 1, "weather": {"rain_probability": 0, "weather_status": "unavailable"}, "items": [{"place_name": "外滩", "place_type": "attraction", "weather_fit": "good", "note": ""}], "warnings": []}],
    }
    updated, notes = apply_operations(itinerary, [{"type": "rain_replan"}])
    item = updated["day_plans"][0]["items"][0]
    assert item["weather_fit"] == "caution"
    assert "雨天" in item["note"]
    assert updated["day_plans"][0]["warnings"]
    assert "雨天" in notes[0]


def test_replan_rebuilds_after_pace_and_walking_changes():
    trip = TripCreate.model_validate({
        "origin": "成都",
        "start_date": date(2026, 8, 8),
        "days": 2,
        "pace": "balanced",
        "travel_mode": "walking",
        "max_walking_km": 20,
        "places": [
            {"name": "A", "type": "attraction", "longitude": 104.05, "latitude": 30.67, "duration_minutes": 90, "priority": 5},
            {"name": "B", "type": "attraction", "longitude": 104.06, "latitude": 30.68, "duration_minutes": 90, "priority": 5},
            {"name": "C", "type": "attraction", "longitude": 104.07, "latitude": 30.69, "duration_minutes": 90, "priority": 5},
            {"name": "D", "type": "attraction", "longitude": 104.08, "latitude": 30.70, "duration_minutes": 90, "priority": 5},
        ],
    })
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    itinerary["created_at"] = "2026-08-01T00:00:00+00:00"
    itinerary["updated_at"] = "2026-08-01T00:00:00+00:00"
    operations = [{"type": "set_pace", "pace": "comfortable"}, {"type": "set_max_walking_km", "value": 60}]
    updated, _ = apply_operations(itinerary, sanitize_operations(operations))
    refreshed = asyncio.run(replan_if_needed(updated, operations, OfflineAmap()))
    # comfortable：每天最多 3 个地点、景点默认 120 分钟
    assert refreshed["pace"] == "comfortable"
    assert refreshed["max_walking_km"] == 60
    for day in refreshed["day_plans"]:
        assert len(day["items"]) <= 3
        for item in day["items"]:
            if item["place_type"] == "attraction":
                assert item["duration_minutes"] == 120
    assert refreshed["day_windows"] == {}


def test_replan_preserves_day_windows_from_itinerary():
    trip = TripCreate.model_validate({
        "origin": "成都",
        "start_date": date(2026, 8, 8),
        "days": 2,
        "pace": "balanced",
        "travel_mode": "walking",
        "max_walking_km": 30,
        "day_windows": {"1": {"start_time": "14:00", "end_time": "18:00"}, "2": {"start_time": "09:00", "end_time": "12:00"}},
        "places": [{"name": "A", "type": "attraction", "longitude": 104.05, "latitude": 30.67, "duration_minutes": 90}],
    })
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    operations = [{"type": "set_pace", "pace": "comfortable"}]
    updated, _ = apply_operations(itinerary, sanitize_operations(operations))
    refreshed = asyncio.run(replan_if_needed(updated, operations, OfflineAmap()))
    assert refreshed["day_windows"]["1"]["start_time"] == "14:00"
    day1 = refreshed["day_plans"][0]
    assert all(item["start_time"] >= "14:00" for item in day1["items"])


def test_normalize_day_plan_times_sorts_and_reflows():
    itinerary = {"day_plans": [{"items": [
        {"place_name": "B", "start_time": "13:00", "end_time": "14:00", "duration_minutes": 60, "travel_minutes_from_previous": 0},
        {"place_name": "A", "start_time": "09:00", "end_time": "10:00", "duration_minutes": 60, "travel_minutes_from_previous": 0},
    ]}]}
    normalize_day_plan_times(itinerary)
    assert [item["place_name"] for item in itinerary["day_plans"][0]["items"]] == ["A", "B"]
    assert itinerary["day_plans"][0]["items"][0]["end_time"] == "10:00"


def test_parse_rule_natural_replacement_and_walk_limit():
    from app.travel.engine import parse_rule_operations
    itinerary = {'places': [{'name': '人民公园'}, {'name': '宽窄巷子'}], 'day_plans': []}
    ops = parse_rule_operations('第二天下午换成人民公园，并把步行上限设为4公里', itinerary)
    assert {'type': 'move', 'target': '人民公园', 'day': 2} in ops
    assert {'type': 'set_max_walking_km', 'value': 4.0} in ops

