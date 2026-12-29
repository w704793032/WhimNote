from datetime import date, datetime, timedelta, timezone
from math import isfinite
import re
from typing import Any
from uuid import uuid4

from .amap import AmapClient, estimate_route
from .schemas import DayPlan, ItineraryItem, PlaceInput, TripCreate


PACE_CONFIG = {
    "comfortable": {"max_items": 3, "buffer": 25, "attraction_minutes": 120},
    "balanced": {"max_items": 4, "buffer": 15, "attraction_minutes": 90},
    "special_forces": {"max_items": 6, "buffer": 8, "attraction_minutes": 60},
}


_TIME_RANGE_RE = re.compile(
    r"(?P<start>\d{1,2}(?::\d{2})?)\s*(?:-|~|至|到|—|–)\s*(?P<end>\d{1,2}(?::\d{2})?)"
)


def _clock_minutes(value: str) -> int | None:
    try:
        parts = value.split(":", 1)
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) == 2 else 0
        if hour == 24 and minute == 0:
            return 1440
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            return None
        return hour * 60 + minute
    except (TypeError, ValueError):
        return None


def parse_opening_hours(value: str) -> list[tuple[int, int]]:
    """Parse common opening-hour text into same-day minute windows."""
    text = str(value or "").strip().lower()
    if not text:
        return []
    if any(token in text for token in ("全天", "24小时", "24h", "always", "all day")):
        return [(0, 1440)]
    windows: list[tuple[int, int]] = []
    for match in _TIME_RANGE_RE.finditer(text):
        start = _clock_minutes(match.group("start"))
        end = _clock_minutes(match.group("end"))
        if start is None or end is None:
            continue
        if end == start:
            windows.append((0, 1440))
        elif end > start:
            windows.append((start, end))
        else:
            # Overnight windows are split so a visit at 01:00 can still fit.
            windows.extend(((start, 1440), (0, end)))
    return sorted(set(windows))


def _minutes_of(value: datetime) -> int:
    return value.hour * 60 + value.minute


def align_to_opening_hours(current: datetime, duration_minutes: int, opening_hours: str) -> tuple[datetime, bool, bool]:
    """Return (start, fits, waited) for a visit with an optional time window."""
    windows = parse_opening_hours(opening_hours)
    if not windows:
        return current, True, False
    arrival = _minutes_of(current)
    for start, end in windows:
        if arrival <= start and start + duration_minutes <= end:
            return current.replace(hour=start // 60, minute=start % 60), True, start > arrival
        if start <= arrival and arrival + duration_minutes <= end:
            return current, True, False
    return current, False, False


def fits_opening_hours(start_minutes: int, end_minutes: int, opening_hours: str) -> bool:
    windows = parse_opening_hours(opening_hours)
    return not windows or any(start <= start_minutes and end_minutes <= finish for start, finish in windows)


def parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%H:%M")


def format_time(value: datetime) -> str:
    return value.strftime("%H:%M")


def place_id(place: PlaceInput) -> str:
    raw = f"{place.name}|{place.address}|{place.longitude}|{place.latitude}"
    return str(abs(hash(raw)))


def coordinate_distance(first: PlaceInput | None, second: PlaceInput | None) -> float:
    if not first or not second or first.longitude is None or first.latitude is None or second.longitude is None or second.latitude is None:
        return float("inf")
    longitude_scale = 0.85
    return ((first.longitude - second.longitude) * longitude_scale) ** 2 + (first.latitude - second.latitude) ** 2


def coordinate_distance_km(first: PlaceInput | None, second: PlaceInput | None) -> float:
    """Cheap geographic distance used while searching permutations.

    The final leg values still come from Amap.  This approximation keeps the
    optimizer deterministic and avoids an O(n²) burst of remote API calls.
    """
    value = coordinate_distance(first, second)
    return 0.0 if value == 0 else (value ** 0.5) * 111.0


def path_distance_km(places: list[PlaceInput], anchor: PlaceInput | None = None) -> float:
    previous = anchor
    total = 0.0
    for place in places:
        distance = coordinate_distance_km(previous, place)
        total += distance if isfinite(distance) else 1.5
        previous = place
    return total


def order_by_nearest_neighbor(places: list[PlaceInput], anchor: PlaceInput | None) -> list[PlaceInput]:
    remaining = list(places)
    ordered: list[PlaceInput] = []
    current = anchor
    while remaining:
        next_place = min(remaining, key=lambda place: coordinate_distance(current, place)) if current else remaining[0]
        ordered.append(next_place)
        remaining.remove(next_place)
        current = next_place
    return ordered


def two_opt_order(places: list[PlaceInput], anchor: PlaceInput | None = None) -> list[PlaceInput]:
    """Improve a nearest-neighbour path without moving the fixed anchor."""
    best = order_by_nearest_neighbor(places, anchor)
    if len(best) < 3 or any(coordinate_distance_km(a, b) == float("inf") for a, b in zip(best, best[1:])):
        return best
    best_cost = path_distance_km(best, anchor)
    improved = True
    # A small bounded 2-opt is enough for the handful of places a trip holds.
    for _ in range(min(8, len(best))):
        if not improved:
            break
        improved = False
        for start in range(len(best) - 1):
            for end in range(start + 1, len(best)):
                candidate = best[:start] + list(reversed(best[start : end + 1])) + best[end + 1 :]
                candidate_cost = path_distance_km(candidate, anchor)
                if candidate_cost + 0.001 < best_cost:
                    best, best_cost, improved = candidate, candidate_cost, True
    return best


def select_places_for_trip(places: list[PlaceInput], days: int, maximum_per_day: int) -> list[PlaceInput]:
    """Keep locked places and fill the remaining capacity by priority."""
    capacity = max(days * maximum_per_day, 1)
    locked = [place for place in places if place.locked]
    unlocked = sorted((place for place in places if not place.locked), key=lambda p: (-p.priority, p.name))
    if len(locked) >= capacity:
        return locked
    return [*locked, *unlocked[: capacity - len(locked)]]


def split_balanced(places: list[PlaceInput], days: int, maximum_per_day: int) -> list[list[PlaceInput]]:
    groups: list[list[PlaceInput]] = [[] for _ in range(days)]
    if not places:
        return groups
    # The normal case is capped by pace.  Locked places are allowed to spill
    # into the final day so an explicit user constraint is never silently lost.
    usable = list(places)
    base, remainder = divmod(len(usable), days)
    cursor = 0
    for day_index in range(days):
        count = min(maximum_per_day, base + (1 if day_index < remainder else 0))
        groups[day_index] = usable[cursor: cursor + count]
        cursor += count
    if cursor < len(usable):
        groups[-1].extend(usable[cursor:])
    return groups


def geographic_day_groups(places: list[PlaceInput], days: int, maximum_per_day: int, anchor: PlaceInput | None) -> list[list[PlaceInput]]:
    """Create contiguous geographic clusters rather than arbitrary day chunks."""
    selected = select_places_for_trip(places, days, maximum_per_day)
    ordered = two_opt_order(selected, anchor)
    return split_balanced(ordered, days, maximum_per_day)


def _meal_window(slot: str) -> tuple[int, int]:
    return (11 * 60 + 15, 14 * 60) if slot == "lunch" else (17 * 60 + 30, 20 * 60)


def _estimated_arrival(
    sequence: list[tuple[PlaceInput, str | None]],
    index: int,
    anchor: PlaceInput | None,
    start_minutes: int = 9 * 60,
    buffer_minutes: int = 15,
) -> int:
    current = start_minutes
    previous = anchor
    for item_index, (place, meal_slot) in enumerate(sequence):
        distance = coordinate_distance_km(previous, place)
        current += max(5, round((distance if isfinite(distance) else 1.5) / 4.5 * 60))
        if item_index == index:
            return current
        if meal_slot:
            window_start, _ = _meal_window(meal_slot)
            current = max(current, window_start)
        current += place.duration_minutes + buffer_minutes
        previous = place
    return current


def insert_meal_in_route(
    attractions: list[PlaceInput],
    meal: PlaceInput,
    slot: str,
    anchor: PlaceInput | None,
    existing_meal_index: int | None = None,
    start_minutes: int = 9 * 60,
    buffer_minutes: int = 15,
) -> list[tuple[PlaceInput, str | None]]:
    """Insert a restaurant at the least-cost position inside its meal window."""
    base: list[tuple[PlaceInput, str | None]] = [(place, None) for place in attractions]
    return insert_meal_in_sequence(base, meal, slot, anchor, existing_meal_index, start_minutes, buffer_minutes)


def insert_meal_in_sequence(
    sequence: list[tuple[PlaceInput, str | None]],
    meal: PlaceInput,
    slot: str,
    anchor: PlaceInput | None,
    existing_meal_index: int | None = None,
    start_minutes: int = 9 * 60,
    buffer_minutes: int = 15,
) -> list[tuple[PlaceInput, str | None]]:
    """Insert a meal while retaining meals already inserted in the sequence."""
    low, high = _meal_window(slot)
    min_index = (existing_meal_index + 1) if existing_meal_index is not None else (1 if sequence else 0)
    candidates: list[tuple[float, int, list[tuple[PlaceInput, str | None]]]] = []
    for index in range(min_index, len(sequence) + 1):
        candidate = [*sequence[:index], (meal, slot), *sequence[index:]]
        arrival = _estimated_arrival(candidate, index, anchor, start_minutes, buffer_minutes)
        path = path_distance_km([item[0] for item in candidate], anchor)
        # Waiting before opening is acceptable; arriving after closing is not.
        late_penalty = max(0, arrival - high) * 20
        early_wait = max(0, low - arrival)
        score = path + late_penalty + early_wait * 0.02
        candidates.append((score, index, candidate))
    return min(candidates, key=lambda item: (item[0], item[1]))[2] if candidates else [*sequence, (meal, slot)]


def detect_backtracking(places: list[PlaceInput], anchor: PlaceInput | None = None) -> bool:
    """Detect a material detour (A→B→near-A) in a day's route."""
    points = ([anchor] if anchor else []) + list(places)
    if len(points) < 3 or any(point is None or point.longitude is None or point.latitude is None for point in points):
        return False
    legs = [coordinate_distance_km(a, b) for a, b in zip(points, points[1:])]
    direct = coordinate_distance_km(points[0], points[-1])
    if sum(legs) > max(direct * 2.4, direct + 5.0):
        return True
    for first, middle, last in zip(points, points[1:], points[2:]):
        outbound = coordinate_distance_km(first, middle)
        inbound = coordinate_distance_km(middle, last)
        shortcut = coordinate_distance_km(first, last)
        if outbound > 2.0 and inbound > 2.0 and shortcut < (outbound + inbound) * 0.3:
            return True
    return False


def validate_day_plan(
    day: dict[str, Any],
    max_walking_km: float,
    travel_mode: str | list[str],
    anchor: PlaceInput | None = None,
    place_lookup: dict[str, PlaceInput] | None = None,
) -> list[str]:
    issues: list[str] = []
    previous_end: int | None = None
    names: set[str] = set()
    total_distance = 0.0
    item_places: list[PlaceInput] = []
    for item in day.get("items", []):
        name = str(item.get("place_name") or "")
        if name in names:
            issues.append(f"duplicate place: {name}")
        names.add(name)
        try:
            start_hour, start_minute = map(int, str(item.get("start_time")).split(":", 1))
            end_hour, end_minute = map(int, str(item.get("end_time")).split(":", 1))
            start = start_hour * 60 + start_minute
            end = end_hour * 60 + end_minute
            if previous_end is not None and start < previous_end:
                issues.append(f"time overlap: {name}")
            previous_end = end
            if place_lookup and name in place_lookup and not fits_opening_hours(start, end, place_lookup[name].opening_hours):
                issues.append(f"opening-hours conflict: {name}")
        except (TypeError, ValueError):
            issues.append(f"invalid time: {name}")
        try:
            total_distance += float(item.get("distance_km_from_previous") or 0)
        except (TypeError, ValueError):
            pass
        if place_lookup and name in place_lookup:
            item_places.append(place_lookup[name])
    modes = [travel_mode] if isinstance(travel_mode, str) else list(travel_mode or [])
    if "walking" in modes and max_walking_km > 0:
        items_with_mode = [item for item in day.get("items", []) if item.get("travel_mode_from_previous")]
        if items_with_mode:
            walking_distance = sum(float(item.get("distance_km_from_previous") or 0) for item in items_with_mode if item.get("travel_mode_from_previous") == "walking")
        else:
            # 旧版 itinerary 没有逐段方式字段；单步行时全部距离都按步行算。
            walking_distance = total_distance
        if walking_distance > max_walking_km + 0.05:
            issues.append(f"walking limit exceeded: {round(walking_distance, 2)}km > {max_walking_km}km")
    if detect_backtracking(item_places, anchor):
        issues.append("possible backtracking")
    return issues


def validate_itinerary(itinerary: dict[str, Any]) -> list[str]:
    """Return deterministic quality issues for API/agent diagnostics."""
    # Hotels are anchors rather than visit nodes and therefore are not expected
    # to appear in a day plan.
    raw_places = itinerary.get("places", [])
    hotel_anchor = next(
        (PlaceInput.model_validate(place) for place in raw_places if place.get("type") == "hotel"),
        None,
    )
    places = {
        place.get("name"): PlaceInput.model_validate(place)
        for place in itinerary.get("places", [])
        if place.get("name") and place.get("type") != "hotel"
    }
    issues: list[str] = []
    for day in itinerary.get("day_plans", []):
        anchor = hotel_anchor
        if day.get("day") == 1 and itinerary.get("origin_location"):
            origin = itinerary["origin_location"]
            anchor = PlaceInput(name=origin.get("name") or itinerary.get("origin") or "origin", type="other", longitude=origin.get("longitude"), latitude=origin.get("latitude"))
        day_issues = validate_day_plan(
            day,
            float(itinerary.get("max_walking_km") or 0),
            itinerary.get("travel_modes") or itinerary.get("travel_mode", "walking"),
            anchor,
            places,
        )
        issues.extend([f"day {day.get('day')}: {issue}" for issue in day_issues])
        for item in day.get("items", []):
            if item.get("place_name") in places:
                places.pop(item.get("place_name"), None)
    if places:
        issues.append("unplanned candidates: " + ", ".join(places))
    return issues


def preferred_meal_slot(place: PlaceInput) -> str | None:
    if place.meal_slot:
        return place.meal_slot
    label = f"{place.name} {place.address}".lower()
    if any(word in label for word in ("晚餐", "晚饭", "dinner", "supper")):
        return "dinner"
    if any(word in label for word in ("午餐", "午饭", "lunch")):
        return "lunch"
    return None


def weather_for_day(day: int, origin: str) -> dict[str, Any]:
    """没有可用高德预报时的占位：绝不编造温度/降雨概率，只标「天气待确认」。"""
    return {
        "label": "天气待确认",
        "temperature": "-- / --",
        "rain_probability": 0,
        "fit": "caution",
        "origin": origin or "",
        "source": "天气未获取（高德未配置或超出预报窗口）",
        "weather_status": "unavailable",
        "estimated": True,
    }


def normalize_weather(cast: dict[str, Any], origin: str) -> dict[str, Any]:
    label = cast.get("dayweather") or cast.get("nightweather") or "天气未知"
    rainy = any(word in label for word in ["雨", "雪", "雷", "冰雹"])
    return {
        "label": label,
        "temperature": f"{cast.get('nighttemp', '--')}° / {cast.get('daytemp', '--')}°",
        "rain_probability": 65 if rainy else 10,
        "fit": "caution" if rainy else "good",
        "origin": origin,
        "source": "高德天气",
        "weather_status": "forecast",
        "date": str(cast.get("date") or ""),
        "estimated": False,
    }


def weather_for_date(forecast_casts: list[dict[str, Any]], day_date: date, origin: str) -> dict[str, Any]:
    """按日期匹配高德预报（不按数组下标硬套，避免把别的日期当成行程日天气）。"""
    for cast in forecast_casts or []:
        if str(cast.get("date") or "") != day_date.isoformat():
            continue
        if not (cast.get("dayweather") or cast.get("nightweather")):
            continue
        return normalize_weather(cast, origin)
    return weather_for_day(0, origin)


def day_window(trip: TripCreate, day: int) -> tuple[str, str]:
    """按天覆盖的时间窗（首日到达晚/末日早走）；无覆盖使用全局 start_time/end_time。"""
    window = (trip.day_windows or {}).get(str(day))
    if window is not None:
        if hasattr(window, "model_dump"):
            raw = window.model_dump()
        elif isinstance(window, dict):
            raw = window
        else:
            raw = {}
        start = str(raw.get("start_time") or "").strip()
        end = str(raw.get("end_time") or "").strip()
        if start and end:
            return start, end
    return trip.start_time, trip.end_time


TRAVEL_MODES = ("walking", "driving", "bicycling", "transit")
# 多选组合时：短于此距离的接驳优先步行，其余从所选的非步行方式里选最快。
WALKING_SHORT_LEG_KM = 1.2


def trip_travel_modes(trip: TripCreate) -> list[str]:
    """返回本次行程允许的出行方式；旧数据只有 travel_mode 时退化为单元素列表。"""
    raw = [str(mode).strip() for mode in (getattr(trip, "travel_modes", None) or [])]
    modes = list(dict.fromkeys(mode for mode in raw if mode in TRAVEL_MODES))
    if not modes:
        fallback = str(getattr(trip, "travel_mode", "") or "walking").strip()
        modes = [fallback if fallback in TRAVEL_MODES else "walking"]
    return modes


def _trip_base_fields(trip: TripCreate) -> dict[str, Any]:
    day_windows: dict[str, Any] = {}
    for key, window in (trip.day_windows or {}).items():
        if hasattr(window, "model_dump"):
            day_windows[str(key)] = window.model_dump()
        elif isinstance(window, dict):
            day_windows[str(key)] = dict(window)
    return {
        "origin": trip.origin,
        "destination": trip.destination or trip.origin,
        "departure_city": trip.departure_city,
        "start_date": trip.start_date.isoformat(),
        "days": trip.days,
        "start_time": trip.start_time,
        "end_time": trip.end_time,
        "pace": trip.pace,
        "travel_mode": trip_travel_modes(trip)[0],
        "travel_modes": trip_travel_modes(trip),
        "max_walking_km": trip.max_walking_km,
        "day_windows": day_windows,
        "preferences": list(trip.preferences),
        "constraints": list(trip.constraints),
        "travelers": list(trip.travelers),
        "budget": trip.budget,
        "lodging_area": trip.lodging_area,
        "notes": trip.notes,
    }


async def resolve_route(amap: AmapClient, mode: str, previous: PlaceInput | None, place: PlaceInput, origin_context: str) -> dict[str, Any]:
    origin = (previous.longitude, previous.latitude) if previous and previous.longitude is not None and previous.latitude is not None else None
    destination = (place.longitude, place.latitude) if place.longitude is not None and place.latitude is not None else None
    if amap.configured and origin and destination:
        try:
            return await amap.route(mode, origin, destination, origin_context)
        except Exception:
            pass
    return estimate_route(origin, destination, mode)


async def resolve_route_for_trip(
    amap: AmapClient,
    trip: TripCreate,
    previous: PlaceInput | None,
    place: PlaceInput,
    *,
    walking_used_km: float = 0.0,
) -> dict[str, Any]:
    """按 trip.travel_modes 选择本段实际方式并返回路线。

    - 单方式：与旧行为一致（walking 超限由调用方根据 walking_over_limit 决定跳过）。
    - 多方式：<=1.2km 且仍在每日步行额度内 → 步行；否则在其余已选方式中选耗时最短；
      没有任何非步行方式可选时退回步行（并标记 walking_over_limit）。
    返回值含 minutes / distance_km / mode，可能含 walking_over_limit 或 estimated。
    """
    modes = trip_travel_modes(trip)
    routes: dict[str, dict[str, Any]] = {}
    for mode in modes:
        route = await resolve_route(amap, mode, previous, place, trip.origin)
        routes[mode] = {**route, "mode": mode}
    limit = float(trip.max_walking_km or 0)
    walking_route = routes.get("walking")
    if len(modes) == 1:
        route = routes[modes[0]]
        if modes[0] == "walking" and limit > 0 and walking_used_km + float(route.get("distance_km") or 0) > limit + 0.05:
            route = {**route, "walking_over_limit": True}
        return route
    if walking_route is not None:
        walk_distance = float(walking_route.get("distance_km") or 0)
        walk_fits_limit = limit <= 0 or walking_used_km + walk_distance <= limit + 0.05
        if walk_fits_limit and walk_distance <= WALKING_SHORT_LEG_KM:
            return walking_route
    others = [
        routes[mode]
        for mode in modes
        if mode != "walking"
    ]
    if others:
        return min(others, key=lambda route: (int(route.get("minutes") or 0), modes.index(str(route.get("mode")))))
    # 只选了步行（理论上已被上面的单方式分支覆盖）：保持旧语义。
    route = routes[modes[0]]
    return {**route, "walking_over_limit": True} if limit > 0 and walking_used_km + float(route.get("distance_km") or 0) > limit + 0.05 else route


async def resolve_origin_anchor(trip: TripCreate, amap: AmapClient) -> tuple[PlaceInput | None, dict[str, Any] | None]:
    if not trip.origin:
        return None, None
    if trip.origin_longitude is not None and trip.origin_latitude is not None:
        location = {"name": trip.origin, "address": trip.origin, "longitude": trip.origin_longitude, "latitude": trip.origin_latitude, "source": "user"}
    elif amap.configured:
        location = None
        try:
            location = await amap.geocode(trip.origin)
        except Exception:
            try:
                location = await amap.search_place(trip.origin)
            except Exception:
                location = None
        if not location:
            return None, None
    else:
        return None, None
    anchor = PlaceInput(name=trip.origin, type="other", address=location.get("address", trip.origin), longitude=location["longitude"], latitude=location["latitude"], duration_minutes=15, priority=5, indoor=True, locked=True)
    return anchor, {"name": trip.origin, "address": location.get("address", trip.origin), "longitude": location["longitude"], "latitude": location["latitude"], "source": location.get("source", "amap")}


async def prepare_itinerary_context(trip: TripCreate, amap: AmapClient) -> dict[str, Any]:
    """Enrich candidate places before the Agent starts planning.

    This deliberately does not choose days or routes.  It only resolves the
    user-provided places (and optional origin) so the Agent receives reliable
    addresses, coordinates and automatic categories as its initial context.
    """
    enriched: list[PlaceInput] = []
    for place in trip.places:
        if (place.longitude is None or place.latitude is None) and amap.configured:
            try:
                geo = await amap.geocode(place.address or place.name, trip.origin)
                place = place.model_copy(update={"address": geo.get("address") or place.address, "longitude": geo["longitude"], "latitude": geo["latitude"]})
            except Exception:
                try:
                    found = await amap.search_place(place.name, trip.origin)
                    place = place.model_copy(update={key: found[key] for key in ("address", "longitude", "latitude", "type", "indoor", "opening_hours") if found.get(key) is not None})
                except Exception:
                    pass
        enriched.append(place)
    _, origin_location = await resolve_origin_anchor(trip, amap)
    now = datetime.now(timezone.utc).isoformat()
    return {
        "id": str(uuid4()),
        **_trip_base_fields(trip),
        "origin_location": origin_location,
        "places": [place.model_dump(mode="json") for place in enriched],
        "initial_places": [place.model_dump(mode="json") for place in enriched],
        "day_plans": [],
        "operations": [],
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }


async def build_itinerary(trip: TripCreate, amap: AmapClient) -> dict[str, Any]:
    config = PACE_CONFIG[trip.pace]
    places = list(trip.places)
    enriched: list[PlaceInput] = []
    for place in places:
        if place.longitude is None or place.latitude is None:
            if amap.configured and place.address:
                try:
                    geo = await amap.geocode(place.address, trip.origin)
                    place = place.model_copy(update={"longitude": geo["longitude"], "latitude": geo["latitude"]})
                except Exception:
                    pass
        if place.type == "attraction" and place.duration_minutes == 90:
            place = place.model_copy(update={"duration_minutes": config["attraction_minutes"]})
        enriched.append(place)

    hotels = [p for p in enriched if p.type == "hotel"]
    restaurants = [p for p in enriched if p.type == "restaurant"]
    attractions = [p for p in enriched if p.type not in {"hotel", "restaurant"}]
    origin_anchor, origin_location = await resolve_origin_anchor(trip, amap)
    route_anchor = origin_anchor or (hotels[0] if hotels else None)
    attraction_groups = geographic_day_groups(attractions, trip.days, config["max_items"], route_anchor)

    restaurant_slots: list[dict[str, PlaceInput]] = [{} for _ in range(trip.days)]
    unscheduled_restaurants: list[PlaceInput] = []
    for restaurant in restaurants:
        preferred = preferred_meal_slot(restaurant)
        slot_options = [preferred] if preferred else ["lunch", "dinner"]
        choices: list[tuple[float, int, str]] = []
        for day_index, day_attractions in enumerate(attraction_groups):
            anchor = day_attractions or ([route_anchor] if route_anchor else [])
            for slot in slot_options:
                if slot and slot not in restaurant_slots[day_index]:
                    distance = min((coordinate_distance_km(point, restaurant) for point in anchor), default=0.0)
                    choices.append((distance, day_index, slot))
        if not choices:
            unscheduled_restaurants.append(restaurant)
            continue
        _, day_index, slot = min(choices, key=lambda choice: (choice[0], len(restaurant_slots[choice[1]]), choice[1]))
        restaurant_slots[day_index][slot] = restaurant
    forecast_casts: list[dict[str, Any]] = []
    if amap.configured and trip.origin:
        try:
            forecast_casts = (await amap.weather(trip.origin)).get("casts", [])
        except Exception:
            forecast_casts = []

    day_plans: list[dict[str, Any]] = []
    for day in range(1, trip.days + 1):
        day_date = trip.start_date + timedelta(days=day - 1)
        weather = weather_for_date(forecast_casts, day_date, trip.origin)
        day_start, day_end = day_window(trip, day)
        current = parse_time(day_start)
        end_limit = parse_time(day_end)
        start_minutes = _minutes_of(current)
        previous = origin_anchor if day == 1 and origin_anchor else (hotels[0] if hotels else origin_anchor)
        items: list[dict[str, Any]] = []
        day_attractions = attraction_groups[day - 1]
        lunch = restaurant_slots[day - 1].get("lunch")
        dinner = restaurant_slots[day - 1].get("dinner")
        day_anchor = previous
        sequence: list[tuple[PlaceInput, str | None]] = [(place, None) for place in day_attractions]
        if lunch:
            sequence = insert_meal_in_route(
                day_attractions,
                lunch,
                "lunch",
                previous,
                start_minutes=start_minutes,
                buffer_minutes=config["buffer"],
            )
        if dinner:
            lunch_index = next((index for index, (_, slot) in enumerate(sequence) if slot == "lunch"), None)
            sequence = insert_meal_in_sequence(
                sequence,
                dinner,
                "dinner",
                previous,
                lunch_index,
                start_minutes,
                config["buffer"],
            )
        total_travel = 0
        total_distance = 0.0
        walking_used_km = 0.0
        skipped_places: list[str] = []
        walking_skipped_places: list[str] = []
        meal_window_issues: list[str] = []
        opening_issues: list[str] = []
        time_limit_reached = False
        for place, meal_slot in sequence:
            current_before_route = current
            route = await resolve_route_for_trip(amap, trip, previous, place, walking_used_km=walking_used_km)
            current += timedelta(minutes=route["minutes"])
            if meal_slot:
                target_hour = 12 if meal_slot == "lunch" else 18
                target = current.replace(hour=target_hour, minute=30)
                if current < target:
                    current = target
            current, fits_opening, waited_for_opening = align_to_opening_hours(current, place.duration_minutes, place.opening_hours)
            if meal_slot:
                _, high = _meal_window(meal_slot)
                if _minutes_of(current) > high:
                    meal_window_issues.append(f"{place.name} {meal_slot} window exceeded")
            if not fits_opening:
                opening_issues.append(f"{place.name} opening-hours conflict")
                if not place.locked:
                    skipped_places.append(place.name)
                    current = current_before_route
                    continue
            start = current
            current += timedelta(minutes=place.duration_minutes)
            if current > end_limit:
                time_limit_reached = True
                break
            if route.get("walking_over_limit") and not place.locked:
                skipped_places.append(place.name)
                walking_skipped_places.append(place.name)
                current = current_before_route
                continue
            weather_fit = "good"
            note = ""
            if waited_for_opening:
                note = "已按营业/开放时间等待入场"
            if not place.indoor and weather["rain_probability"] >= 50:
                weather_fit = "caution"
                note = f"{note}；午后可能有雨，建议准备室外备用方案" if note else "午后可能有雨，建议准备室外备用方案"
            item = ItineraryItem(
                id=str(uuid4()),
                place_id=place_id(place),
                place_name=place.name,
                place_type=place.type,
                start_time=format_time(start),
                end_time=format_time(current),
                duration_minutes=place.duration_minutes,
                travel_minutes_from_previous=route["minutes"],
                distance_km_from_previous=route["distance_km"],
                note=note,
                locked=place.locked,
                weather_fit=weather_fit,
                travel_mode_from_previous=str(route.get("mode") or ""),
            )
            items.append(item.model_dump(mode="json"))
            total_travel += route["minutes"]
            total_distance += route["distance_km"]
            if route.get("mode") == "walking":
                walking_used_km += float(route.get("distance_km") or 0)
            previous = place
            current += timedelta(minutes=config["buffer"])
        warnings: list[str] = []
        if weather["rain_probability"] >= 50:
            warnings.append("午后降雨概率较高，室外活动建议保留替代方案")
        if time_limit_reached:
            warnings.append("部分地点超出当天时间范围，已保留在候选清单")
        if walking_skipped_places:
            warnings.append(f"已按每日步行上限减少路线：{'、'.join(walking_skipped_places)}")
        if meal_window_issues:
            warnings.append("餐厅到达时间超出建议用餐时段：" + "、".join(meal_window_issues))
        if opening_issues:
            warnings.append("营业/开放时间限制：" + "、".join(opening_issues))
        if detect_backtracking([PlaceInput.model_validate(place) for place, _ in sequence if place.name not in skipped_places], day_anchor):
            warnings.append("检测到路线可能存在回头路，已使用地理分组与 2-opt 优化")
        if day == trip.days and unscheduled_restaurants:
            warnings.append(f"餐厅时段容量不足，未排入：{'、'.join(place.name for place in unscheduled_restaurants)}")
        day_plans.append(DayPlan(day=day, date=trip.start_date + timedelta(days=day - 1), weather=weather, items=items, total_travel_minutes=total_travel, total_distance_km=round(total_distance, 2), warnings=warnings).model_dump(mode="json"))

    now = datetime.now(timezone.utc).isoformat()
    result = {
        "id": str(uuid4()),
        **_trip_base_fields(trip),
        "origin_location": origin_location,
        "places": [p.model_dump(mode="json") for p in enriched],
        "initial_places": [p.model_dump(mode="json") for p in enriched],
        "day_plans": day_plans,
        "operations": [],
        "version": 1,
        "created_at": now,
        "updated_at": now,
    }
    result["optimization"] = {
        "method": "geographic clustering + nearest-neighbor + 2-opt",
        "meal_windows": {"lunch": "11:15-14:00", "dinner": "17:30-20:00"},
        "validation_issues": validate_itinerary(result),
    }
    if not amap.configured:
        result["optimization"]["route_source"] = "estimate"
        result["optimization"]["notes"] = "高德未配置：路线/耗时为 Haversine 估算，天气不可用"
    return result
