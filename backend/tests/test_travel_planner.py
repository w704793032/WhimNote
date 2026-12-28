import asyncio
from datetime import date

import pytest
from pydantic import ValidationError

from app.travel.planner import (
    build_itinerary,
    coordinate_distance_km,
    parse_opening_hours,
    path_distance_km,
    prepare_itinerary_context,
    two_opt_order,
    validate_itinerary,
)
from app.travel.schemas import PlaceInput, TripCreate


class OfflineAmap:
    configured = False


def test_restaurants_are_scheduled_once_in_the_correct_meal_slots():
    trip = TripCreate.model_validate({
        "origin": "",
        "start_date": date(2026, 8, 8),
        "days": 2,
        "pace": "comfortable",
        "travel_mode": "walking",
        "places": [
            {"name": "静安酒店", "type": "hotel", "longitude": 121.4453, "latitude": 31.2231, "duration_minutes": 30, "locked": True},
            {"name": "上海博物馆", "type": "indoor", "longitude": 121.4754, "latitude": 31.2283, "duration_minutes": 120},
            {"name": "武康大楼", "type": "attraction", "longitude": 121.4371, "latitude": 31.205, "duration_minutes": 60},
            {"name": "外滩", "type": "attraction", "longitude": 121.4906, "latitude": 31.2412, "duration_minutes": 120},
            {"name": "豫园", "type": "attraction", "longitude": 121.4921, "latitude": 31.2271, "duration_minutes": 120},
            {"name": "本帮菜午餐", "type": "restaurant", "longitude": 121.4768, "latitude": 31.231, "duration_minutes": 75},
            {"name": "静安素食晚餐", "type": "restaurant", "longitude": 121.451, "latitude": 31.226, "duration_minutes": 75},
        ],
    })

    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    items = [item for day in itinerary["day_plans"] for item in day["items"]]
    lunch = [item for item in items if item["place_name"] == "本帮菜午餐"]
    dinner = [item for item in items if item["place_name"] == "静安素食晚餐"]

    assert len(lunch) == 1
    assert len(dinner) == 1
    assert 11 <= int(lunch[0]["start_time"].split(":")[0]) <= 14
    assert int(dinner[0]["start_time"].split(":")[0]) >= 17
    assert len({item["place_name"] for item in items if item["place_type"] != "hotel"}) == len(items)
    assert len(itinerary["initial_places"]) == 7
    assert itinerary["version"] == 1


def test_two_opt_reduces_a_zigzag_route():
    places = [
        {"name": "p1", "type": "attraction", "longitude": 121.40, "latitude": 31.20},
        {"name": "p2", "type": "attraction", "longitude": 121.50, "latitude": 31.20},
        {"name": "p3", "type": "attraction", "longitude": 121.41, "latitude": 31.21},
        {"name": "p4", "type": "attraction", "longitude": 121.51, "latitude": 31.21},
    ]
    parsed = [PlaceInput.model_validate(place) for place in places]
    anchor = PlaceInput(name="origin", type="other", longitude=121.39, latitude=31.20)
    nearest = [parsed[0], parsed[1], parsed[2], parsed[3]]
    optimized = two_opt_order(nearest, anchor)
    assert path_distance_km(optimized, anchor) <= path_distance_km(nearest, anchor)
    assert all(coordinate_distance_km(a, b) < 20 for a, b in zip(optimized, optimized[1:]))


def test_walking_limit_is_enforced_for_non_locked_places():
    trip = TripCreate.model_validate({
        "start_date": date(2026, 8, 8),
        "days": 1,
        "pace": "balanced",
        "travel_mode": "walking",
        "max_walking_km": 1,
        "places": [
            {"name": "far", "type": "attraction", "longitude": 121.50, "latitude": 31.20},
        ],
    })
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    assert itinerary["day_plans"][0]["total_distance_km"] <= 1.05
    assert itinerary["day_plans"][0]["warnings"]


def test_opening_hours_wait_is_applied_to_visit_start():
    assert parse_opening_hours("09:00-12:00, 13:00~18:00") == [(540, 720), (780, 1080)]
    trip = TripCreate.model_validate({
        "start_date": date(2026, 8, 8),
        "days": 1,
        "start_time": "09:00",
        "places": [{
            "name": "museum",
            "type": "indoor",
            "longitude": 121.40,
            "latitude": 31.20,
            "duration_minutes": 60,
            "opening_hours": "12:00-18:00",
        }],
    })
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    item = itinerary["day_plans"][0]["items"][0]
    assert item["start_time"] == "12:00"
    assert "等待入场" in item["note"]


def test_closed_place_is_kept_in_candidates_when_window_cannot_fit():
    trip = TripCreate.model_validate({
        "start_date": date(2026, 8, 8),
        "days": 1,
        "places": [{
            "name": "closed",
            "type": "attraction",
            "longitude": 121.40,
            "latitude": 31.20,
            "duration_minutes": 60,
            "opening_hours": "08:00-09:00",
        }],
    })
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    assert itinerary["day_plans"][0]["items"] == []
    assert any("营业/开放时间限制" in warning for warning in itinerary["day_plans"][0]["warnings"])
    assert len(itinerary["places"]) == 1


def test_days_supports_up_to_14_and_rejects_more():
    payload = {"origin": "成都", "start_date": date(2026, 8, 8), "days": 14}
    trip = TripCreate.model_validate(payload)
    assert trip.days == 14
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    assert len(itinerary["day_plans"]) == 14
    with pytest.raises(ValidationError):
        TripCreate.model_validate({**payload, "days": 15})


def test_weather_is_unavailable_without_amap_never_fabricated():
    trip = TripCreate.model_validate({
        "origin": "成都",
        "start_date": date(2026, 8, 8),
        "days": 3,
        "places": [{"name": "宽窄巷子", "type": "attraction", "longitude": 104.05, "latitude": 30.67}],
    })
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    for day in itinerary["day_plans"]:
        weather = day["weather"]
        assert weather["label"] == "天气待确认"
        assert weather["temperature"] == "-- / --"
        assert weather["weather_status"] == "unavailable"
        assert weather["source"] != "demo forecast"
        assert "雨" not in weather["label"]
    assert itinerary["optimization"]["route_source"] == "estimate"


def test_day_windows_override_global_start_and_end():
    trip = TripCreate.model_validate({
        "origin": "成都",
        "start_date": date(2026, 8, 8),
        "days": 2,
        "start_time": "09:00",
        "end_time": "21:00",
        "travel_mode": "walking",
        "day_windows": {"1": {"start_time": "14:00", "end_time": "18:00"}, "2": {"start_time": "09:00", "end_time": "12:00"}},
        "places": [
            {"name": "A", "type": "attraction", "longitude": 104.05, "latitude": 30.67, "duration_minutes": 90, "priority": 5},
            {"name": "B", "type": "attraction", "longitude": 104.06, "latitude": 30.68, "duration_minutes": 90, "priority": 5},
            {"name": "C", "type": "attraction", "longitude": 104.07, "latitude": 30.69, "duration_minutes": 90, "priority": 5},
            {"name": "D", "type": "attraction", "longitude": 104.08, "latitude": 30.70, "duration_minutes": 90, "priority": 5},
        ],
    })
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    day1, day2 = itinerary["day_plans"]
    assert day1["items"], "第一天 14:00 后应有可安排地点"
    assert all(item["start_time"] >= "14:00" for item in day1["items"])
    assert all(item["end_time"] <= "18:00" for item in day1["items"])
    assert all(item["end_time"] <= "12:00" for item in day2["items"])
    assert itinerary["day_windows"]["1"]["start_time"] == "14:00"


def test_prepare_context_keeps_candidates_and_time_windows():
    trip = TripCreate.model_validate({
        "origin": "成都",
        "destination": "成都",
        "departure_city": "西安",
        "start_date": date(2026, 8, 8),
        "days": 3,
        "preferences": ["喜欢茶馆"],
        "constraints": ["不吃辣"],
        "travelers": ["我", "爸爸"],
        "day_windows": {"1": {"start_time": "14:00", "end_time": "21:00"}},
        "places": [{"name": "宽窄巷子", "type": "attraction", "longitude": 104.05, "latitude": 30.67}],
    })
    context = asyncio.run(prepare_itinerary_context(trip, OfflineAmap()))
    assert context["day_plans"] == []
    assert context["initial_places"][0]["name"] == "宽窄巷子"
    assert context["preferences"] == ["喜欢茶馆"]
    assert context["constraints"] == ["不吃辣"]
    assert context["travelers"] == ["我", "爸爸"]
    assert context["day_windows"]["1"]["start_time"] == "14:00"
    assert context["departure_city"] == "西安"
    assert context["origin_location"] is None


def test_weather_forecast_is_matched_by_date_not_list_index():
    class ForecastAmap:
        configured = True

        async def geocode(self, address, city=""):
            return {"address": address, "longitude": 104.06, "latitude": 30.67}

        async def weather(self, city):
            return {"city": city, "casts": [
                {"date": "2026-08-07", "dayweather": "晴", "nightweather": "晴", "daytemp": "33", "nighttemp": "25"},
                {"date": "2026-08-08", "dayweather": "大雨", "nightweather": "大雨", "daytemp": "29", "nighttemp": "23"},
            ]}

        async def route(self, mode, origin, destination, city=""):
            return {"minutes": 10, "distance_km": 1.0}

    trip = TripCreate.model_validate({
        "origin": "成都",
        "start_date": date(2026, 8, 8),
        "days": 3,
        "travel_mode": "walking",
        "places": [{"name": "宽窄巷子", "type": "attraction", "longitude": 104.05, "latitude": 30.67}],
    })
    itinerary = asyncio.run(build_itinerary(trip, ForecastAmap()))
    day1, day2, day3 = itinerary["day_plans"]
    assert day1["weather"]["weather_status"] == "forecast"
    assert day1["weather"]["label"] == "大雨"
    assert day1["weather"]["rain_probability"] >= 50
    # 8/9、8/10 超出预报：标不可用，不能把 8/7 的晴或 8/8 的雨挪给别的日期
    assert day2["weather"]["weather_status"] == "unavailable"
    assert day2["weather"]["label"] == "天气待确认"
    assert day3["weather"]["weather_status"] == "unavailable"


def test_validate_itinerary_reports_unplanned_and_time_overlap():
    itinerary = {
        "max_walking_km": 30,
        "travel_mode": "driving",
        "origin": "",
        "place_count_note": "",
        "places": [
            {"name": "A", "type": "attraction", "longitude": 104.05, "latitude": 30.67},
            {"name": "B", "type": "attraction", "longitude": 104.06, "latitude": 30.68},
        ],
        "day_plans": [{"day": 1, "items": [
            {"place_name": "A", "start_time": "10:00", "end_time": "12:00", "distance_km_from_previous": 1},
            {"place_name": "A", "start_time": "11:30", "end_time": "13:00", "distance_km_from_previous": 1},
        ]}],
    }
    issues = validate_itinerary(itinerary)
    assert any("duplicate place: A" in issue for issue in issues)
    assert any("time overlap: A" in issue for issue in issues)
    assert any("unplanned candidates: B" in issue for issue in issues)
