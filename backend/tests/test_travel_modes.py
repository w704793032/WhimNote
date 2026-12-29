"""多选出行方式：brief 归一化、路线选择、步行额度统计与对话重排同步。"""
import asyncio
from datetime import date

import pytest

from app.travel.capability import TravelCapability
from app.travel.engine import trip_create_from_itinerary
from app.travel.planner import (
    build_itinerary,
    prepare_itinerary_context,
    resolve_route_for_trip,
    trip_travel_modes,
    validate_day_plan,
    validate_itinerary,
)
from app.travel.schemas import PlaceInput, TripCreate
from app.travel.service import normalize_brief


class OfflineAmap:
    configured = False


def _trip(**overrides):
    payload = {
        "origin": "上海",
        "origin_longitude": 121.40,
        "origin_latitude": 31.20,
        "start_date": date(2026, 8, 8),
        "days": 1,
        "pace": "balanced",
        "travel_modes": ["walking", "driving"],
        "max_walking_km": 0.6,
        "places": [
            {"name": "近A", "type": "attraction", "longitude": 121.405, "latitude": 31.20, "duration_minutes": 60},
            {"name": "远B", "type": "attraction", "longitude": 121.470, "latitude": 31.20, "duration_minutes": 60},
        ],
    }
    payload.update(overrides)
    return TripCreate.model_validate(payload)


def test_normalize_brief_accepts_multiple_modes_and_preserves_order():
    brief = normalize_brief(
        {"destination": "上海", "start_date": "2026-09-01", "days": 2, "travel_modes": ["walking", "driving", "walking"]},
        default_start=False,
    )
    assert brief["travel_modes"] == ["walking", "driving"]
    assert brief["travel_mode"] == "walking"
    assert brief["max_walking_km"] == 5


def test_normalize_brief_parses_comma_string_and_legacy_single():
    parsed = normalize_brief(
        {"destination": "上海", "start_date": "2026-09-01", "travel_modes": "driving， walking, bicycling"},
        default_start=False,
    )
    assert parsed["travel_modes"] == ["driving", "walking", "bicycling"]
    legacy = normalize_brief(
        {"destination": "上海", "start_date": "2026-09-01", "travel_mode": "driving"},
        default_start=False,
    )
    assert legacy["travel_modes"] == ["driving"] and legacy["travel_mode"] == "driving"


def test_normalize_brief_defaults_and_rejects_unknown_or_malformed_modes():
    default = normalize_brief({"destination": "上海", "start_date": "2026-09-01"}, default_start=False)
    assert default["travel_modes"] == ["transit"] and default["travel_mode"] == "transit"
    with pytest.raises(ValueError):
        normalize_brief({"destination": "上海", "travel_modes": ["walking", "flying"]}, default_start=False)
    with pytest.raises(ValueError):
        normalize_brief({"destination": "上海", "travel_modes": 1}, default_start=False)
    with pytest.raises(ValueError):
        normalize_brief({"destination": "上海", "travel_modes": [""]}, default_start=False)


def test_normalize_brief_edit_keeps_existing_combo_or_allows_single_override():
    existing = {
        "destination": "上海", "start_date": "2026-09-01", "days": 2,
        "travel_mode": "driving", "travel_modes": ["driving", "walking"],
    }
    kept = normalize_brief({"days": 3}, existing=existing, default_start=False)
    assert kept["travel_modes"] == ["driving", "walking"] and kept["travel_mode"] == "driving"
    # 旧版编辑表单/Agent 只传单值，应整体替换为新选择，而不是与旧组合混在一起。
    replaced = normalize_brief({"travel_mode": "bicycling"}, existing=existing, default_start=False)
    assert replaced["travel_modes"] == ["bicycling"] and replaced["travel_mode"] == "bicycling"
    legacy_existing = {"destination": "上海", "travel_mode": "walking"}
    kept_legacy = normalize_brief({"days": 2}, existing=legacy_existing, default_start=False)
    assert kept_legacy["travel_modes"] == ["walking"]


def test_trip_travel_modes_falls_back_for_legacy_trip():
    legacy = TripCreate.model_validate({"start_date": date(2026, 8, 8), "days": 1, "travel_mode": "walking"})
    assert trip_travel_modes(legacy) == ["walking"]
    multi = _trip(travel_modes=["walking", "driving", "walking"])
    assert trip_travel_modes(multi) == ["walking", "driving"]


def test_resolve_route_for_trip_short_leg_prefers_walking_in_multi_mode():
    previous = PlaceInput(name="起点", type="other", longitude=121.40, latitude=31.20)
    near = PlaceInput(name="近", type="attraction", longitude=121.404, latitude=31.20)
    route = asyncio.run(resolve_route_for_trip(OfflineAmap(), _trip(places=[]), previous, near))
    assert route["mode"] == "walking" and route["distance_km"] <= 1.2


def test_resolve_route_for_trip_long_leg_uses_fastest_selected_non_walking_mode():
    previous = PlaceInput(name="起点", type="other", longitude=121.40, latitude=31.20)
    far = PlaceInput(name="远", type="attraction", longitude=121.43, latitude=31.20)
    driving = asyncio.run(resolve_route_for_trip(OfflineAmap(), _trip(places=[]), previous, far))
    assert driving["mode"] == "driving" and driving["minutes"] == 7
    transit = asyncio.run(
        resolve_route_for_trip(OfflineAmap(), _trip(places=[], travel_modes=["walking", "transit"]), previous, far)
    )
    assert transit["mode"] == "transit" and transit["minutes"] < 38


def test_resolve_route_for_trip_uses_non_walking_when_walking_budget_is_used_up():
    previous = PlaceInput(name="起点", type="other", longitude=121.40, latitude=31.20)
    near = PlaceInput(name="近", type="attraction", longitude=121.404, latitude=31.20)
    route = asyncio.run(
        resolve_route_for_trip(OfflineAmap(), _trip(places=[]), previous, near, walking_used_km=4.9)
    )
    assert route["mode"] == "driving"
    assert "walking_over_limit" not in route


def test_build_itinerary_mixed_legs_only_count_walking_against_limit():
    itinerary = asyncio.run(build_itinerary(_trip(), OfflineAmap()))
    assert itinerary["travel_mode"] == "walking"
    assert itinerary["travel_modes"] == ["walking", "driving"]
    items = itinerary["day_plans"][0]["items"]
    assert [(item["place_name"], item["travel_mode_from_previous"]) for item in items] == [
        ("近A", "walking"),
        ("远B", "driving"),
    ]
    total = itinerary["day_plans"][0]["total_distance_km"]
    assert total > 6.0, "驾车段距离不计入每日步行额度，但应计入总里程"
    warnings = itinerary["day_plans"][0]["warnings"]
    assert not any("步行上限" in warning for warning in warnings)
    assert not any("walking limit" in issue for issue in itinerary["optimization"]["validation_issues"])
    assert validate_itinerary(itinerary) == []


def test_build_itinerary_walking_budget_switches_following_short_leg_to_driving():
    places = [
        {"name": "近A", "type": "attraction", "longitude": 121.405, "latitude": 31.20, "duration_minutes": 60},
        {"name": "近B", "type": "attraction", "longitude": 121.410, "latitude": 31.20, "duration_minutes": 60},
    ]
    tight = asyncio.run(build_itinerary(_trip(places=places, max_walking_km=0.6), OfflineAmap()))
    loose = asyncio.run(build_itinerary(_trip(places=places, max_walking_km=1.5), OfflineAmap()))
    tight_modes = [item["travel_mode_from_previous"] for item in tight["day_plans"][0]["items"]]
    loose_modes = [item["travel_mode_from_previous"] for item in loose["day_plans"][0]["items"]]
    assert tight_modes == ["walking", "driving"]
    assert loose_modes == ["walking", "walking"]
    assert tight["optimization"]["validation_issues"] == []
    assert loose["optimization"]["validation_issues"] == []


def test_single_walking_mode_still_skips_over_limit_place():
    trip = _trip(
        travel_mode="walking",
        travel_modes=["walking"],
        max_walking_km=1,
        places=[{"name": "far", "type": "attraction", "longitude": 121.47, "latitude": 31.20}],
    )
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    day = itinerary["day_plans"][0]
    assert day["items"] == []
    assert any("步行上限" in warning for warning in day["warnings"])
    assert itinerary["travel_modes"] == ["walking"]


def test_validate_day_plan_handles_mixed_and_legacy_walking_distance():
    mixed = {
        "items": [
            {"place_name": "A", "start_time": "09:00", "end_time": "10:00", "distance_km_from_previous": 0.5, "travel_mode_from_previous": "walking"},
            {"place_name": "B", "start_time": "10:10", "end_time": "11:10", "distance_km_from_previous": 10.0, "travel_mode_from_previous": "driving"},
        ]
    }
    assert validate_day_plan(mixed, 1.0, ["walking", "driving"]) == []
    legacy = {"items": [
        {"place_name": "A", "start_time": "09:00", "end_time": "10:00", "distance_km_from_previous": 0.6},
        {"place_name": "B", "start_time": "10:10", "end_time": "11:10", "distance_km_from_previous": 0.6},
    ]}
    assert any("walking limit exceeded" in issue for issue in validate_day_plan(legacy, 1.0, "walking"))


def test_prepare_context_and_replan_trip_keep_multiple_modes():
    trip = _trip(places=[])
    context = asyncio.run(prepare_itinerary_context(trip, OfflineAmap()))
    assert context["travel_modes"] == ["walking", "driving"] and context["travel_mode"] == "walking"
    rebuilt = trip_create_from_itinerary(context)
    assert rebuilt.travel_modes == ["walking", "driving"] and rebuilt.travel_mode == "walking"
    legacy = {"origin": "上海", "start_date": "2026-08-08", "days": 1, "travel_mode": "driving"}
    assert trip_create_from_itinerary(legacy).travel_mode == "driving"


def test_capability_prompt_and_replan_use_latest_brief_modes():
    class FakeSettings:
        llm_configured = True
        llm_model = "fake"
        llm_api_key = "test"
        llm_base_url = "https://example.invalid"
        llm_timeout_seconds = 1

    captured = {}

    async def builder(trip):
        captured["modes"] = list(trip.travel_modes)
        captured["mode"] = trip.travel_mode
        return {"day_plans": [], "places": [], "travel_mode": trip.travel_mode, "travel_modes": list(trip.travel_modes)}

    runtime = TravelCapability(FakeSettings(), OfflineAmap(), builder)
    itinerary = {
        "id": "trip-1", "origin": "上海", "start_date": "2026-08-08", "days": 1,
        "pace": "balanced", "travel_mode": "walking", "travel_modes": ["walking"],
        "max_walking_km": 5, "places": [], "day_plans": [], "version": 1,
    }
    prompt = runtime.initial_prompt(
        itinerary,
        brief={"destination": "上海", "travel_modes": ["walking", "driving"], "max_walking_km": 5},
    )
    assert "步行 + 驾车出行" in prompt and "短距离步行" in prompt
    # 编辑 brief 后说「重新规划」：规划器应使用最新组合，而不是旧行程的单方式。
    asyncio.run(
        runtime._execute_tool(
            "plan_itinerary", {}, itinerary,
            brief={"destination": "上海", "travel_modes": ["walking", "driving"]},
        )
    )
    assert captured == {"modes": ["walking", "driving"], "mode": "walking"}
    assert itinerary["travel_modes"] == ["walking", "driving"] and itinerary["travel_mode"] == "walking"
