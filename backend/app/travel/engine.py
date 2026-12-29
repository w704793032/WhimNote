"""行程引擎：把 StayOrRun main.py 中的规则解析、局部调整、时间重排、重规划逻辑搬入 travel/engine.py。

路由与 service 不包含业务逻辑；所有函数只操作 itinerary dict 并返回副本/说明。
"""
from __future__ import annotations

import copy
import re
from datetime import date, datetime, timezone
from typing import Any

from .amap import AmapClient, get_amap_client
from .planner import build_itinerary
from .schemas import ItineraryOperation, TripCreate

PACE_VALUES = ("comfortable", "balanced", "special_forces")
TRAVEL_MODES = ("walking", "driving", "bicycling", "transit")
RULE_OPERATION_TYPES = {
    "move", "remove", "lock", "unlock", "set_pace", "rain_replan",
    "set_max_walking_km", "ease_day", "upsert_place",
}
REPLAN_TYPES = {"set_pace", "remove", "lock", "unlock", "set_max_walking_km", "rain_replan"}

_CN_DAY_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def agent_failure_notice(session: dict[str, Any] | str | None) -> str:
    if isinstance(session, str):
        error = session
    else:
        error = str((session or {}).get("error") or (session or {}).get("last_error") or (session or {}).get("last_error") or "")
    if "HTTPStatusError" in error and any(code in error for code in ("429", "500", "502", "503", "504")):
        return "模型服务暂时繁忙，系统已先生成基础行程。稍后可以直接在右侧对话中继续调整。"
    if any(name in error for name in ("ReadTimeout", "ConnectTimeout", "RemoteProtocolError", "TimeoutException")):
        return "模型响应暂时超时，系统已先生成基础行程。稍后可以直接在右侧对话中继续调整。"
    return "模型暂时无法完成智能规划，系统已先生成基础行程。稍后可以直接重试或继续对话调整。"


def find_place(itinerary: dict[str, Any], target: str) -> dict[str, Any] | None:
    target = str(target or "").strip()
    if not target:
        return None
    places = itinerary.get("places") or []
    for place in places:
        if str(place.get("name") or "") == target:
            return place
    lowered = target.lower()
    for place in places:
        if lowered in str(place.get("name") or "").lower() or lowered in str(place.get("address") or "").lower():
            return place
    return None


def parse_rule_day(value: str) -> int | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        number = int(raw)
        return number if 1 <= number <= 14 else None
    if raw == "十":
        return 10
    if raw.startswith("十") and len(raw) == 2:
        digit = _CN_DAY_DIGITS.get(raw[1])
        return 10 + digit if digit else None
    if raw.endswith("十") and len(raw) == 2:
        digit = _CN_DAY_DIGITS.get(raw[0])
        return digit * 10 if digit else None
    if len(raw) == 3 and raw[1] == "十":
        tens, ones = _CN_DAY_DIGITS.get(raw[0]), _CN_DAY_DIGITS.get(raw[2])
        if tens and ones:
            return tens * 10 + ones
    return _CN_DAY_DIGITS.get(raw)


_DAY_TOKEN = r"(\d+|[一二两三四五六七八九十]{1,3})"


def parse_rule_operations(message: str, itinerary: dict[str, Any]) -> list[dict[str, Any]]:
    """规则快路径：识别明确的结构化调整（不调用 LLM）。"""
    message = str(message or "")
    operations: list[dict[str, Any]] = []
    pace = {"舒适": "comfortable", "轻松": "comfortable", "均衡": "balanced", "特种兵": "special_forces"}
    for label, value in pace.items():
        if label in message:
            operations.append({"type": "set_pace", "pace": value})
            break
    if "下雨" in message or "雨天" in message or "降雨" in message:
        operations.append({"type": "rain_replan"})
    distance = re.search(r"(?:不超过|最多|少于|控制在)\s*(\d+(?:\.\d+)?)\s*(?:公里|km|千米)", message, re.I)
    if not distance:
        distance = re.search(r"(?:步行上限|每日步行|步行距离|走路).{0,8}?(\d+(?:\.\d+)?)\s*(?:公里|km|千米)", message, re.I)
    if distance:
        operations.append({"type": "set_max_walking_km", "value": float(distance.group(1))})
    elif any(phrase in message for phrase in ("少走路", "少走点", "少走一些", "别太累")) and "少走路" in message:
        operations.append({"type": "set_max_walking_km", "value": 3.0})

    # 「第二天太满」：减负；未指定天则整体降为舒适节奏。
    if any(word in message for word in ("太满", "太赶", "太累", "安排太多", "太紧凑")):
        match = re.search(r"第?\s*" + _DAY_TOKEN + r"\s*天", message)
        day = parse_rule_day(match.group(1)) if match else None
        if day:
            operations.append({"type": "ease_day", "day": day})
        elif not any(op.get("type") == "set_pace" and op.get("pace") == "comfortable" for op in operations):
            operations.append({"type": "set_pace", "pace": "comfortable"})

    if any(phrase in message for phrase in ("轻松一点", "轻松点", "慢一点", "不要那么赶", "别那么赶")) and not any(
        op.get("type") == "set_pace" and op.get("pace") == "comfortable" for op in operations
    ):
        operations.append({"type": "set_pace", "pace": "comfortable"})

    move_words = ("改到", "放到", "安排到", "移到", "移动到", "调到", "挪到", "换到", "换成", "换为", "改成", "改为", "调成")
    negated_delete = any(phrase in message for phrase in ("不要删除", "不要删", "别删除", "别删"))
    for place in itinerary.get("places") or []:
        name = str(place.get("name") or "")
        if not name or name not in message:
            continue
        unlock_requested = any(word in message for word in ("解锁", "不要固定", "取消锁定"))
        if any(word in message for word in ("锁定", "固定", "一定要")) and not unlock_requested:
            operations.append({"type": "lock", "target": name})
        if unlock_requested:
            operations.append({"type": "unlock", "target": name})
        if not negated_delete and any(word in message for word in ("删除", "删掉", "去掉", "不去了")):
            operations.append({"type": "remove", "target": name})
        day_match = re.search(r"第?\s*" + _DAY_TOKEN + r"\s*天", message)
        if day_match and any(word in message for word in move_words):
            day = parse_rule_day(day_match.group(1))
            if day:
                operations.append({"type": "move", "target": name, "day": day})
    return operations


def sanitize_operations(operations: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """把模型/规则产生的操作规范成 dict；丢弃未知/畸形操作。"""
    sanitized: list[dict[str, Any]] = []
    for operation in operations or []:
        if not isinstance(operation, dict):
            continue
        kind = str(operation.get("type") or "").strip()
        if kind not in RULE_OPERATION_TYPES:
            continue
        item = dict(operation)
        item["type"] = kind
        item["target"] = str(item.get("target") or "")
        if kind == "set_pace":
            if item.get("pace") not in PACE_VALUES:
                continue
        elif kind == "set_max_walking_km":
            try:
                value = float(item.get("value"))
            except (TypeError, ValueError):
                continue
            if value < 0 or value > 80:
                continue
            item["value"] = value
        elif kind in ("move", "ease_day"):
            try:
                day = int(item.get("day"))
            except (TypeError, ValueError):
                continue
            if not 1 <= day <= 14:
                continue
            item["day"] = day
        sanitized.append(item)
    return sanitized


def normalize_day_plan_times(itinerary: dict[str, Any]) -> None:
    """Keep moved items chronological without replacing the planner's route data."""
    def to_minutes(value: Any) -> int | None:
        try:
            hour, minute = str(value).split(":", 1)
            return int(hour) * 60 + int(minute)
        except (TypeError, ValueError):
            return None

    def to_clock(value: int) -> str:
        return f"{value // 60:02d}:{value % 60:02d}"

    for day in itinerary.get("day_plans") or []:
        items = day.get("items") or []
        items.sort(key=lambda item: str(item.get("start_time") or "23:59"))
        previous_end: int | None = None
        for item in items:
            start = to_minutes(item.get("start_time"))
            end = to_minutes(item.get("end_time"))
            if start is None:
                continue
            duration = item.get("duration_minutes")
            try:
                duration_minutes = int(duration)
            except (TypeError, ValueError):
                duration_minutes = max((end or start + 60) - start, 15)
            travel_minutes = item.get("travel_minutes_from_previous") or 0
            try:
                travel_minutes = max(int(travel_minutes), 0)
            except (TypeError, ValueError):
                travel_minutes = 0
            earliest = start if previous_end is None else previous_end + travel_minutes
            start = max(start, earliest)
            end = start + duration_minutes
            item["start_time"] = to_clock(start)
            item["end_time"] = to_clock(end)
            previous_end = end


def apply_operations(itinerary: dict[str, Any], operations: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    next_itinerary = copy.deepcopy(itinerary)
    next_itinerary.setdefault("day_plans", [])
    next_itinerary.setdefault("places", [])
    notes: list[str] = []
    for operation in operations or []:
        if not isinstance(operation, dict):
            continue
        kind = operation.get("type")
        target = str(operation.get("target") or "")
        place = find_place(next_itinerary, target) if target else None
        if kind in {"lock", "unlock"} and place:
            place["locked"] = kind == "lock"
            for day in next_itinerary["day_plans"]:
                for item in day.get("items", []):
                    if item.get("place_name") == place["name"]:
                        item["locked"] = kind == "lock"
            notes.append(f"已{('锁定' if kind == 'lock' else '解除锁定')}“{place['name']}”")
        elif kind == "remove" and place:
            next_itinerary["places"] = [p for p in next_itinerary["places"] if p.get("name") != place["name"]]
            for day in next_itinerary["day_plans"]:
                day["items"] = [item for item in day.get("items", []) if item.get("place_name") != place["name"]]
            notes.append(f"已从行程移除“{place['name']}”")
        elif kind == "set_pace" and operation.get("pace") in PACE_VALUES:
            next_itinerary["pace"] = operation["pace"]
            notes.append("已调整行程节奏")
        elif kind == "set_max_walking_km":
            try:
                value = float(operation.get("value", next_itinerary.get("max_walking_km", 5)))
            except (TypeError, ValueError):
                value = next_itinerary.get("max_walking_km", 5)
            if 0 <= value <= 80:
                next_itinerary["max_walking_km"] = value
                notes.append(f"每日步行上限调整为 {next_itinerary['max_walking_km']} 公里")
        elif kind == "rain_replan":
            rainy_days = [day for day in next_itinerary["day_plans"] if (day.get("weather") or {}).get("rain_probability", 0) >= 50]
            target_days = rainy_days or list(next_itinerary["day_plans"])
            for day in target_days:
                warning = "已按雨天模式标记室外活动，请优先选择室内备选点"
                day["warnings"] = list(dict.fromkeys([*day.get("warnings", []), warning]))
                for item in day.get("items", []):
                    if item.get("weather_fit") == "caution" or (item.get("place_type") != "indoor" and item.get("place_type") not in ("restaurant", "hotel")):
                        item["note"] = "雨天建议替换为室内地点"
                        item["weather_fit"] = "caution"
            notes.append("已按雨天场景调整提示" if rainy_days else "已按雨天场景提示：天气数据不足，已优先标注室外活动，请人工确认室内备选")
        elif kind == "move" and place and operation.get("day"):
            source_day = next((day for day in next_itinerary["day_plans"] if any(i.get("place_name") == place["name"] for i in day.get("items", []))), None)
            target_day = next((day for day in next_itinerary["day_plans"] if day.get("day") == operation["day"]), None)
            if source_day and target_day and source_day is not target_day:
                item = next(i for i in source_day["items"] if i.get("place_name") == place["name"])
                source_day["items"].remove(item)
                target_day.setdefault("items", []).append(item)
                notes.append(f"已将“{place['name']}”移到第 {operation['day']} 天")
            elif not target_day:
                notes.append(f"未找到第 {operation['day']} 天，未移动“{place['name']}”")
        elif kind == "ease_day":
            target_day = next((day for day in next_itinerary["day_plans"] if day.get("day") == operation.get("day")), None)
            if target_day:
                removable = next((item for item in reversed(target_day.get("items", [])) if not item.get("locked") and item.get("place_type") != "hotel"), None)
                if removable is not None:
                    target_day["items"].remove(removable)
                    warning = f"已按你的要求为第 {operation['day']} 天减负：移除“{removable.get('place_name')}”（仍在候选清单）"
                    target_day["warnings"] = list(dict.fromkeys([*target_day.get("warnings", []), warning]))
                    notes.append(f"已为第 {operation['day']} 天减负，移除“{removable.get('place_name')}”")
                else:
                    notes.append(f"第 {operation['day']} 天没有可减少的未锁定地点")
    normalize_day_plan_times(next_itinerary)
    now = datetime.now(timezone.utc).isoformat()
    next_itinerary["updated_at"] = now
    if not notes:
        notes.append("我暂时没有识别出明确的行程修改，请指出要移动、删除、锁定或调整的地点和条件。")
    return next_itinerary, notes


def trip_create_from_itinerary(itinerary: dict[str, Any], *, places: list[dict[str, Any]] | None = None) -> TripCreate:
    """从 itinerary（或带 brief 扩展字段）构造规划器输入；保留按天时间窗/偏好等扩展。"""
    origin_location = itinerary.get("origin_location") or {}
    payload = {
        "origin": itinerary.get("origin") or itinerary.get("destination") or "",
        "origin_longitude": origin_location.get("longitude", itinerary.get("origin_longitude")),
        "origin_latitude": origin_location.get("latitude", itinerary.get("origin_latitude")),
        "start_date": itinerary.get("start_date"),
        "days": itinerary.get("days", 1),
        "start_time": itinerary.get("start_time") or "09:00",
        "end_time": itinerary.get("end_time") or "21:00",
        "pace": itinerary.get("pace") or "balanced",
        "travel_mode": itinerary.get("travel_mode") or "transit",
        "travel_modes": itinerary.get("travel_modes") or [],
        "max_walking_km": itinerary.get("max_walking_km", 5),
        "day_windows": itinerary.get("day_windows") or {},
        "preferences": itinerary.get("preferences") or [],
        "constraints": itinerary.get("constraints") or [],
        "travelers": itinerary.get("travelers") or [],
        "budget": itinerary.get("budget"),
        "lodging_area": itinerary.get("lodging_area") or "",
        "notes": itinerary.get("notes") or "",
        "departure_city": itinerary.get("departure_city") or "",
        "destination": itinerary.get("destination") or itinerary.get("origin") or "",
        "places": places if places is not None else (itinerary.get("places") or []),
    }
    return TripCreate.model_validate(payload)


async def replan_if_needed(
    itinerary: dict[str, Any],
    operations: list[dict[str, Any]],
    amap: AmapClient | None = None,
    *,
    places: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """当全局条件变化时用确定性规划器重建 day_plans；局部移动/减负不重排。"""
    if not any(isinstance(op, dict) and op.get("type") in REPLAN_TYPES for op in operations or []):
        return itinerary
    trip = trip_create_from_itinerary(itinerary, places=places)
    refreshed = await build_itinerary(trip, amap or get_amap_client())
    itinerary["day_plans"] = refreshed["day_plans"]
    itinerary["optimization"] = refreshed.get("optimization", {})
    itinerary["updated_at"] = datetime.now(timezone.utc).isoformat()
    return itinerary


def append_operations(itinerary: dict[str, Any], operations: list[dict[str, Any]]) -> dict[str, Any]:
    """把本次操作追加到 itinerary.operations（规范化为 ItineraryOperation 形状）。"""
    valid: list[dict[str, Any]] = []
    for operation in operations or []:
        try:
            valid.append(ItineraryOperation.model_validate(operation).model_dump(mode="json"))
        except Exception:  # noqa: BLE001 - 非规范操作不写进历史
            continue
    itinerary["operations"] = [*(itinerary.get("operations") or []), *valid]
    return itinerary


RULE_EXAMPLES = (
    "当前模型不可用或未识别你的请求，可尝试明确的规则指令："
    "「第二天太满」「把某个地点移到第三天」「删除某个地点」「锁定某个地点」「步行不超过 4 公里」"
    "「改成舒适节奏」「下雨了，按雨天调整」。也可以补充候选地点后重试规划。"
)
