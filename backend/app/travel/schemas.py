"""旅行域数据模型：由 StayOrRun schemas.py 移植并扩展（destination/brief 字段、1–14 天、按天时间窗）。"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


PlaceType = Literal["hotel", "attraction", "restaurant", "shopping", "indoor", "other"]
Pace = Literal["comfortable", "balanced", "special_forces"]
TravelMode = Literal["walking", "driving", "bicycling", "transit"]

MAX_TRIP_DAYS = 14


def normalize_clock(value: Any, default: str = "09:00") -> str:
    """把 9:00 / 09:00 / 9 之类的写法规范成 HH:MM；无法解析时返回 default。"""
    raw = str(value or "").strip()
    if not raw:
        return default
    try:
        parts = raw.split(":")
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
        if hour == 24 and minute == 0:
            return "24:00"
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return default
        return f"{hour:02d}:{minute:02d}"
    except (TypeError, ValueError, IndexError):
        return default


class PlaceInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    type: PlaceType = "attraction"
    address: str = ""
    longitude: float | None = None
    latitude: float | None = None
    duration_minutes: int = Field(default=90, ge=15, le=720)
    priority: int = Field(default=3, ge=1, le=5)
    indoor: bool = False
    opening_hours: str = ""
    locked: bool = False
    meal_slot: Literal["lunch", "dinner"] | None = None


class DayWindow(BaseModel):
    start_time: str = "09:00"
    end_time: str = "21:00"

    @field_validator("start_time", mode="before")
    @classmethod
    def _v_start(cls, value: Any) -> str:
        return normalize_clock(value, "09:00")

    @field_validator("end_time", mode="before")
    @classmethod
    def _v_end(cls, value: Any) -> str:
        return normalize_clock(value, "21:00")


class TripCreate(BaseModel):
    """确定性规划器输入：origin 即主要活动城市（destination）。"""

    origin: str = Field(default="", max_length=160)
    origin_longitude: float | None = None
    origin_latitude: float | None = None
    start_date: date
    days: int = Field(default=2, ge=1, le=MAX_TRIP_DAYS)
    pace: Pace = "balanced"
    start_time: str = "09:00"
    end_time: str = "21:00"
    travel_mode: TravelMode = "walking"
    # v0.6.3：可多选；travel_mode 为首选/旧版单值兼容字段。空列表时按 [travel_mode]。
    travel_modes: list[TravelMode] = Field(default_factory=list)
    max_walking_km: float = Field(default=10, ge=0, le=80)
    preferences: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    travelers: list[str] = Field(default_factory=list)
    budget: dict[str, Any] | None = None
    day_windows: dict[str, DayWindow] = Field(default_factory=dict)
    lodging_area: str = ""
    notes: str = ""
    departure_city: str = ""
    destination: str = ""
    places: list[PlaceInput] = Field(default_factory=list)

    @field_validator("start_time", mode="before")
    @classmethod
    def _v_start_time(cls, value: Any) -> str:
        return normalize_clock(value, "09:00")

    @field_validator("end_time", mode="before")
    @classmethod
    def _v_end_time(cls, value: Any) -> str:
        return normalize_clock(value, "21:00")

    @field_validator("day_windows", mode="before")
    @classmethod
    def _v_day_windows(cls, value: Any) -> dict[str, Any]:
        if not value:
            return {}
        if not isinstance(value, dict):
            raise ValueError("day_windows 必须是 {天序号: {start_time,end_time}} 对象")
        normalized: dict[str, Any] = {}
        for key, window in value.items():
            try:
                day_number = int(str(key).strip())
            except (TypeError, ValueError):
                continue
            if not 1 <= day_number <= MAX_TRIP_DAYS or isinstance(window, DayWindow):
                normalized[str(day_number)] = window
                continue
            if not isinstance(window, dict):
                continue
            normalized[str(day_number)] = {
                "start_time": normalize_clock(window.get("start_time") or window.get("start"), "09:00"),
                "end_time": normalize_clock(window.get("end_time") or window.get("end"), "21:00"),
            }
        return normalized


class TripBrief(BaseModel):
    """行程 brief（trip.brief_json 解析后的规范形态）。start_date 缺省由 service 填今天+1。"""

    destination: str = Field(min_length=1, max_length=160)
    departure_city: str = Field(default="", max_length=160)
    start_date: str | None = None
    days: int = Field(default=3, ge=1, le=MAX_TRIP_DAYS)
    travelers: list[str] = Field(default_factory=list)
    budget: dict[str, Any] | None = None
    preferences: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    pace: Pace = "balanced"
    max_walking_km: float = Field(default=5, ge=0, le=80)
    travel_mode: TravelMode = "transit"
    travel_modes: list[TravelMode] = Field(default_factory=list)
    start_time: str = "09:00"
    end_time: str = "21:00"
    day_windows: dict[str, DayWindow] = Field(default_factory=dict)
    notes: str = ""
    lodging_area: str = ""
    places: list[PlaceInput] = Field(default_factory=list)
    destination_longitude: float | None = None
    destination_latitude: float | None = None

    @field_validator("start_time", mode="before")
    @classmethod
    def _vb_start_time(cls, value: Any) -> str:
        return normalize_clock(value, "09:00")

    @field_validator("end_time", mode="before")
    @classmethod
    def _vb_end_time(cls, value: Any) -> str:
        return normalize_clock(value, "21:00")

    @field_validator("day_windows", mode="before")
    @classmethod
    def _vb_day_windows(cls, value: Any) -> dict[str, Any]:
        return TripCreate._v_day_windows(value)  # type: ignore[attr-defined]


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class ItineraryOperation(BaseModel):
    type: str
    target: str = ""
    day: int | None = None
    pace: Pace | None = None
    value: Any = None


class ItineraryItem(BaseModel):
    id: str
    place_id: str
    place_name: str
    place_type: PlaceType
    start_time: str
    end_time: str
    duration_minutes: int
    travel_minutes_from_previous: int = 0
    distance_km_from_previous: float = 0
    note: str = ""
    locked: bool = False
    weather_fit: Literal["good", "caution", "poor"] = "good"
    # v0.6.3：本段实际采用的方式（多选时可为 walking/driving/... 混合）；空为旧版数据。
    travel_mode_from_previous: str = ""


class DayPlan(BaseModel):
    day: int
    date: date
    weather: dict[str, Any]
    items: list[ItineraryItem]
    total_travel_minutes: int = 0
    total_distance_km: float = 0
    warnings: list[str] = Field(default_factory=list)


class Itinerary(BaseModel):
    id: str | UUID
    origin: str
    origin_location: dict[str, Any] | None = None
    start_date: date
    days: int
    start_time: str = "09:00"
    end_time: str = "21:00"
    pace: Pace
    travel_mode: str
    travel_modes: list[str] = Field(default_factory=list)
    max_walking_km: float
    places: list[PlaceInput]
    day_plans: list[DayPlan]
    operations: list[ItineraryOperation] = Field(default_factory=list)
    version: int = 1
    created_at: datetime
    updated_at: datetime
    # v0.6 扩展（全部可选，兼容原 StayOrRun Itinerary JSON）
    initial_places: list[PlaceInput] | None = None
    optimization: dict[str, Any] = Field(default_factory=dict)
    destination: str = ""
    departure_city: str = ""
    day_windows: dict[str, Any] = Field(default_factory=dict)
    preferences: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    travelers: list[str] = Field(default_factory=list)
    budget: dict[str, Any] | None = None
    lodging_area: str = ""
    notes: str = ""
