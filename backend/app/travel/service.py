"""行程域服务：trip/trip_version/agent_thread 持久化、规划 job、对话调整、版本、日历写入与导出。"""
from __future__ import annotations

import copy
import html
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from .. import changes, events
from ..config import get_settings
from ..db import next_ulid, now, read_conn, write_tx
from ..settings_service import get_llm_config
from ..timeutil import add_days, combine_local, date_key_to_date, local_date
from .amap import AmapClient, get_amap_client
from .capability import PROMPT_VERSION, AgentRun, TravelCapability
from .engine import (
    RULE_EXAMPLES,
    REPLAN_TYPES,
    agent_failure_notice,
    append_operations,
    apply_operations,
    parse_rule_operations,
    replan_if_needed,
    sanitize_operations,
    trip_create_from_itinerary,
)
from .planner import build_itinerary, prepare_itinerary_context
from .schemas import MAX_TRIP_DAYS, PlaceInput, TripBrief, TripCreate, normalize_clock

logger = logging.getLogger("whimnote.travel.service")

OWNER_ID = "local"
PLANNER_PROMPT_VERSION = "travel-planner-v1"
RULES_PROMPT_VERSION = "travel-rules-v1"
TRIP_STATUSES = ("draft", "planning", "planned", "needs_places", "failed", "archived")
VALID_PACES = ("comfortable", "balanced", "special_forces")
VALID_MODES = ("walking", "driving", "bicycling", "transit")

_SELECT_TRIP = (
    "SELECT t.*, (SELECT COALESCE(MAX(c.trip_version), 0) FROM calendar_event c "
    "WHERE c.owner_id = t.owner_id AND c.trip_id = t.id) AS live_applied_version "
    "FROM trip t WHERE t.owner_id = ?"
)


# ---------------------------------------------------------------------------
# JSON / time / brief helpers
# ---------------------------------------------------------------------------


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def _today_local() -> str:
    try:
        tz = get_settings().timezone
    except Exception:  # noqa: BLE001
        tz = None
    return local_date(now(), tz=tz)


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts: list[str] = []
        current = ""
        for ch in value:
            if ch in ",，、;；\n":
                if current.strip():
                    parts.append(current.strip())
                current = ""
            else:
                current += ch
        if current.strip():
            parts.append(current.strip())
        return parts
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            if isinstance(item, dict):
                text = item.get("name") or item.get("text") or item.get("title") or ""
                if str(text).strip():
                    out.append(str(text).strip())
            elif item is not None and str(item).strip():
                out.append(str(item).strip())
        return out
    text = str(value).strip()
    return [text] if text else []


def _normalize_budget(value: Any) -> dict[str, Any] | None:
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        out = {str(k): v for k, v in value.items() if v is not None}
        return out or None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return {"currency": "CNY", "total": value, "note": ""}
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
        total: int | float = int(number) if number.is_integer() else number
        return {"currency": "CNY", "total": total, "note": ""}
    except ValueError:
        return {"currency": "CNY", "total": None, "note": text}


def _normalize_source_refs(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise ValueError("source_refs 需为数组")
    out: list[Any] = []
    for ref in value:
        if isinstance(ref, str):
            text = ref.strip()
            if not text:
                continue
            out.append({"type": "url", "url": text} if text.startswith(("http://", "https://")) else {"title": text})
        elif isinstance(ref, dict) and ref:
            out.append(dict(ref))
    try:
        json.dumps(out, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("source_refs 需为可 JSON 序列化的对象数组") from exc
    return out


def _coerce_start_date(value: Any, *, default_start: bool = True) -> str | None:
    if value is None or value == "":
        return add_days(_today_local(), 1) if default_start else None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError as exc:
        raise ValueError("start_date 格式应为 YYYY-MM-DD") from exc


def _coerce_days(value: Any, default: int = 3) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError("行程天数需为 1–14 的整数")
    try:
        days = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("行程天数需为 1–14 的整数") from exc
    if days < 1 or days > MAX_TRIP_DAYS:
        raise ValueError(f"行程天数需在 1–{MAX_TRIP_DAYS} 天之间")
    return days


def normalize_brief(brief: Any, *, existing: dict[str, Any] | None = None, default_start: bool = True) -> dict[str, Any]:
    """把表单/Agent 传入的 brief 规范化为 TripBrief 字段（缺省 start_date=今天+1、days=3、pace=balanced、max_walking_km=5、travel_mode=transit）。"""
    if brief is None:
        brief = {}
    if not isinstance(brief, dict):
        raise ValueError("行程 brief 必须是 JSON 对象")
    raw: dict[str, Any] = dict(existing or {})
    raw.update(brief)
    if "origin" in brief and "destination" not in brief and str(brief.get("origin") or "").strip():
        raw["destination"] = brief["origin"]
    for alias in ("origin_longitude", "destination_longitude"):
        if alias in brief and "destination_longitude" not in brief and brief.get(alias) is not None:
            raw["destination_longitude"] = brief[alias]
    for alias in ("origin_latitude", "destination_latitude"):
        if alias in brief and "destination_latitude" not in brief and brief.get(alias) is not None:
            raw["destination_latitude"] = brief[alias]
    destination = str(raw.get("destination") or "").strip()
    if not destination:
        raise ValueError("行程 brief 需要 destination（主要活动城市）")
    start_date = _coerce_start_date(raw.get("start_date"), default_start=default_start)
    if not start_date:
        start_date = add_days(_today_local(), 1)
    days = _coerce_days(raw.get("days"))
    pace = str(raw.get("pace") or "balanced").strip()
    if pace not in VALID_PACES:
        raise ValueError("pace 仅支持 comfortable / balanced / special_forces")
    incoming = brief if isinstance(brief, dict) else {}
    existing_modes = [str(m).strip() for m in (existing or {}).get("travel_modes") or [] if str(m).strip() in VALID_MODES]
    existing_single = str((existing or {}).get("travel_mode") or "").strip()
    has_modes_input = "travel_modes" in incoming and incoming.get("travel_modes") is not None
    has_single_input = "travel_mode" in incoming and str(incoming.get("travel_mode") or "").strip() != ""
    travel_modes: list[str] = []
    if has_modes_input:
        raw_modes = incoming.get("travel_modes")
        if isinstance(raw_modes, str):
            raw_modes = [part.strip() for part in raw_modes.replace("，", ",").split(",") if part.strip()]
        if not isinstance(raw_modes, (list, tuple)):
            raise ValueError("travel_modes 必须是出行方式数组")
        for item in raw_modes:
            mode = str(item or "").strip()
            if mode not in VALID_MODES:
                raise ValueError("travel_modes 仅支持 walking / driving / bicycling / transit")
            if mode not in travel_modes:
                travel_modes.append(mode)
    if not travel_modes and has_single_input:
        single_mode = str(incoming.get("travel_mode") or "").strip()
        if single_mode not in VALID_MODES:
            raise ValueError("travel_mode 仅支持 walking / driving / bicycling / transit")
        travel_modes = [single_mode]
    if not travel_modes:
        # 旧数据或无输入：沿用原有配置；都没有则 transit（TripBrief 默认值）。
        if existing_modes:
            travel_modes = existing_modes
        elif existing_single in VALID_MODES:
            travel_modes = [existing_single]
        else:
            travel_modes = [str(incoming.get("travel_mode") or "transit").strip()]
    if not travel_modes or any(mode not in VALID_MODES for mode in travel_modes):
        raise ValueError("请至少选择一种出行方式（walking / driving / bicycling / transit）")
    travel_mode = travel_modes[0]
    try:
        max_walking_km = float(raw.get("max_walking_km") if raw.get("max_walking_km") not in (None, "") else 5)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_walking_km 需为数字") from exc
    if max_walking_km < 0 or max_walking_km > 80:
        raise ValueError("max_walking_km 需在 0–80 之间")
    places_raw = raw.get("places")
    places: list[Any] = []
    if places_raw is None:
        places = []
    elif isinstance(places_raw, str):
        places = [{"name": name} for name in _string_list(places_raw)]
    elif isinstance(places_raw, (list, tuple)):
        for item in places_raw:
            if isinstance(item, PlaceInput):
                places.append(item.model_dump(mode="json"))
            elif isinstance(item, dict):
                places.append(dict(item))
            elif isinstance(item, str) and item.strip():
                places.append({"name": item.strip()})
            else:
                raise ValueError("places 项格式不正确（需为地点对象）")
    else:
        raise ValueError("places 需为数组")
    coords: dict[str, Any] = {}
    for key in ("destination_longitude", "destination_latitude"):
        value = raw.get(key)
        if value is None or value == "":
            coords[key] = None
            continue
        try:
            coords[key] = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key} 需为数字") from exc
    day_windows_raw = raw.get("day_windows") or {}
    if not isinstance(day_windows_raw, dict):
        raise ValueError("day_windows 必须是 {天序号: {start_time,end_time}} 对象")
    payload = {
        "destination": destination,
        "departure_city": str(raw.get("departure_city") or "").strip(),
        "start_date": start_date,
        "days": days,
        "travelers": _string_list(raw.get("travelers")),
        "budget": _normalize_budget(raw.get("budget")),
        "preferences": _string_list(raw.get("preferences")),
        "constraints": _string_list(raw.get("constraints")),
        "pace": pace,
        "max_walking_km": max_walking_km,
        "travel_mode": travel_mode,
        "travel_modes": travel_modes,
        "start_time": normalize_clock(raw.get("start_time"), "09:00"),
        "end_time": normalize_clock(raw.get("end_time"), "21:00"),
        "day_windows": day_windows_raw,
        "notes": str(raw.get("notes") or "")[:4000],
        "lodging_area": str(raw.get("lodging_area") or "").strip(),
        "places": places,
        **coords,
    }
    try:
        model = TripBrief.model_validate(payload)
    except Exception as exc:  # pydantic ValidationError（ValueError 子类）→ service ValueError
        raise ValueError(f"行程 brief 校验失败：{exc}") from exc
    return model.model_dump(mode="json")


def _normalize_brief_arg(brief: Any, *, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    return normalize_brief(brief, existing=existing, default_start=True)


def _auto_title(brief: dict[str, Any]) -> str:
    destination = str(brief.get("destination") or "行程").strip() or "行程"
    return f"{destination}·{int(brief.get('days') or 1)}天行程"[:200]


def _trip_create_from_brief(brief: dict[str, Any]) -> TripCreate:
    places = [PlaceInput.model_validate(place) for place in brief.get("places") or []]
    return TripCreate.model_validate({
        "origin": brief.get("destination") or "",
        "origin_longitude": brief.get("destination_longitude"),
        "origin_latitude": brief.get("destination_latitude"),
        "start_date": brief.get("start_date"),
        "days": brief.get("days") or 3,
        "pace": brief.get("pace") or "balanced",
        "start_time": brief.get("start_time") or "09:00",
        "end_time": brief.get("end_time") or "21:00",
        "travel_mode": brief.get("travel_mode") or "transit",
        "travel_modes": brief.get("travel_modes") or [],
        "max_walking_km": brief.get("max_walking_km", 5),
        "preferences": brief.get("preferences") or [],
        "constraints": brief.get("constraints") or [],
        "travelers": brief.get("travelers") or [],
        "budget": brief.get("budget"),
        "day_windows": brief.get("day_windows") or {},
        "lodging_area": brief.get("lodging_area") or "",
        "notes": brief.get("notes") or "",
        "departure_city": brief.get("departure_city") or "",
        "destination": brief.get("destination") or "",
        "places": places,
    })


def _trip_create_for_replan(itinerary: dict[str, Any]) -> TripCreate:
    return trip_create_from_itinerary(itinerary)


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------


def serialize_trip_row(row: Any, *, live_applied: int | None = None) -> dict[str, Any]:
    data = dict(row)
    brief = _loads(data.get("brief_json"), {})
    refs = _loads(data.get("source_refs_json"), [])
    applied = int(data.get("applied_version") or 0) if live_applied is None else int(live_applied or 0)
    return {
        "id": data["id"],
        "title": data["title"] or "",
        "destination": data["destination"] or "",
        "departure_city": data["departure_city"] or "",
        "start_date": data["start_date"] or "",
        "days": int(data["days"] or 0),
        "status": data["status"],
        "brief": brief if isinstance(brief, dict) else {},
        "brief_json": data.get("brief_json") or "{}",
        "source_refs": refs if isinstance(refs, list) else [],
        "source_refs_json": data.get("source_refs_json") or "[]",
        "current_version": int(data.get("current_version") or 0),
        "current_version_id": data.get("current_version_id"),
        "applied_version": applied,
        "created_at": data["created_at"],
        "updated_at": data["updated_at"],
    }


def _serialize_version_meta(row: Any) -> dict[str, Any]:
    return {
        "version": int(row["version"]),
        "created_at": row["created_at"],
        "message": row["message"] or "",
        "reply_md": row["reply_md"] or "",
    }


def _serialize_version(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "trip_id": row["trip_id"],
        "version": int(row["version"]),
        "itinerary": _loads(row["itinerary_json"], {}),
        "reply_md": row["reply_md"] or "",
        "message": row["message"] or "",
        "model": row["model"],
        "prompt_version": row["prompt_version"],
        "created_at": row["created_at"],
    }


# ---------------------------------------------------------------------------
# Trip CRUD / query
# ---------------------------------------------------------------------------


def _fetch_trip_row(conn: Any, trip_id: str) -> Any:
    return conn.execute(_SELECT_TRIP + " AND t.id = ?", (OWNER_ID, trip_id)).fetchone()


def _live_applied_version(conn: Any, trip_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(MAX(trip_version), 0) AS v FROM calendar_event WHERE owner_id = ? AND trip_id = ?",
        (OWNER_ID, trip_id),
    ).fetchone()
    return int(row["v"] or 0) if row is not None else 0


def _thread_row(conn: Any, trip_id: str) -> Any:
    return conn.execute(
        "SELECT * FROM agent_thread WHERE owner_id = ? AND kind = 'trip' AND ref_id = ? "
        "ORDER BY created_at ASC, id ASC LIMIT 1",
        (OWNER_ID, trip_id),
    ).fetchone()


def _thread_id_for(conn: Any, trip_id: str) -> str | None:
    row = _thread_row(conn, trip_id)
    return row["id"] if row is not None else None


def ensure_trip_thread(trip_id: str, title: str = "") -> str:
    with read_conn() as conn:
        existing = _thread_id_for(conn, trip_id)
        if existing:
            return existing
    thread_id = next_ulid()
    ts = now()
    with write_tx() as conn:
        existing = _thread_id_for(conn, trip_id)
        if existing:
            return existing
        conn.execute(
            "INSERT INTO agent_thread (id, owner_id, kind, ref_id, title, state_json, created_at, updated_at) "
            "VALUES (?, ?, 'trip', ?, ?, '{}', ?, ?)",
            (thread_id, OWNER_ID, trip_id, (title or "")[:120], ts, ts),
        )
    return thread_id


def get_trip(trip_id: str) -> dict[str, Any] | None:
    with read_conn() as conn:
        row = _fetch_trip_row(conn, trip_id)
    if row is None:
        return None
    return serialize_trip_row(row, live_applied=int(row["live_applied_version"] or 0))


def list_trips(status: str | None = None) -> list[dict[str, Any]]:
    if status is not None and status not in TRIP_STATUSES:
        raise ValueError(f"未知行程状态：{status}")
    clauses = ["t.owner_id = ?"]
    params: list[Any] = [OWNER_ID]
    if status:
        clauses.append("t.status = ?")
        params.append(status)
    sql = (
        "SELECT t.*, (SELECT COALESCE(MAX(c.trip_version), 0) FROM calendar_event c "
        "WHERE c.owner_id = t.owner_id AND c.trip_id = t.id) AS live_applied_version "
        f"FROM trip t WHERE {' AND '.join(clauses)} ORDER BY t.updated_at DESC, t.created_at DESC, t.id DESC"
    )
    with read_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [serialize_trip_row(row, live_applied=int(row["live_applied_version"] or 0)) for row in rows]


def get_trip_detail(trip_id: str) -> dict[str, Any]:
    with read_conn() as conn:
        row = _fetch_trip_row(conn, trip_id)
        if row is None:
            raise ValueError("行程不存在")
        live_applied = int(row["live_applied_version"] or 0)
        persisted_applied = int(row["applied_version"] or 0)
        trip = serialize_trip_row(row, live_applied=live_applied)
        version_rows = conn.execute(
            "SELECT version, created_at, message, reply_md FROM trip_version WHERE trip_id = ? ORDER BY version DESC",
            (trip_id,),
        ).fetchall()
        current_version = int(trip["current_version"] or 0)
        itinerary: dict[str, Any] | None = None
        if current_version > 0:
            current_row = conn.execute(
                "SELECT * FROM trip_version WHERE trip_id = ? AND version = ?", (trip_id, current_version)
            ).fetchone()
            if current_row is None and version_rows:
                current_row = conn.execute(
                    "SELECT * FROM trip_version WHERE trip_id = ? ORDER BY version DESC LIMIT 1", (trip_id,)
                ).fetchone()
            if current_row is not None:
                itinerary = _loads(current_row["itinerary_json"], {})
        versions = [_serialize_version_meta(vrow) for vrow in version_rows]
    if live_applied != persisted_applied:
        with write_tx() as conn:
            conn.execute("UPDATE trip SET applied_version = ? WHERE id = ?", (live_applied, trip_id))
        trip["applied_version"] = live_applied
    thread_id = ensure_trip_thread(trip_id, trip["title"])
    return {"trip": trip, "itinerary": itinerary, "versions": versions, "thread_id": thread_id}


def get_trip_version_detail(trip_id: str, version: int) -> dict[str, Any]:
    get_trip_detail(trip_id)  # 404 when trip missing
    with read_conn() as conn:
        row = conn.execute(
            "SELECT * FROM trip_version WHERE trip_id = ? AND version = ?", (trip_id, int(version))
        ).fetchone()
    if row is None:
        raise ValueError(f"行程版本 v{version} 不存在")
    return _serialize_version(row)


def _itinerary_summary_md(trip: dict[str, Any], itinerary: dict[str, Any] | None, versions: list[dict[str, Any]]) -> str:
    lines = [f"# {trip['title']}", ""]
    lines.append(f"- 主要活动城市：{trip['destination'] or '未填写'}")
    if trip.get("departure_city"):
        lines.append(f"- 出发城市：{trip['departure_city']}")
    lines.append(f"- 日期：{trip['start_date']} 起 {trip['days']} 天")
    lines.append(f"- 状态：{trip['status']}；当前版本：v{trip['current_version']}；已加入日历版本：v{trip['applied_version']}")
    brief = trip.get("brief") or {}
    if brief.get("preferences"):
        lines.append("- 偏好：" + "、".join(str(x) for x in brief["preferences"]))
    if brief.get("constraints"):
        lines.append("- 约束：" + "、".join(str(x) for x in brief["constraints"]))
    if not itinerary or not itinerary.get("day_plans"):
        lines.extend(["", "尚未生成逐日行程。"])
        return "\n".join(lines)
    for day in itinerary.get("day_plans") or []:
        lines.extend(["", f"## 第 {day.get('day')} 天 · {day.get('date')}"])
        weather = day.get("weather") or {}
        if weather.get("label"):
            status = "（待确认）" if weather.get("weather_status") == "unavailable" else ""
            lines.append(f"天气：{weather.get('label')}{status}")
        for item in day.get("items") or []:
            note = f"（{item.get('note')}）" if item.get("note") else ""
            lines.append(f"- {item.get('start_time')}–{item.get('end_time')} {item.get('place_name')}{note}")
        for warning in day.get("warnings") or []:
            lines.append(f"- 注意：{warning}")
    if len(versions) > 1:
        lines.extend(["", f"历史版本：{len(versions)} 个（最新 v{trip['current_version']}）。"])
    return "\n".join(lines)


def get_trip_summary(trip_id: str) -> dict[str, Any]:
    detail = get_trip_detail(trip_id)
    trip = detail["trip"]
    itinerary = detail["itinerary"]
    return {
        "trip_id": trip["id"],
        "title": trip["title"],
        "destination": trip["destination"],
        "departure_city": trip["departure_city"],
        "start_date": trip["start_date"],
        "days": trip["days"],
        "status": trip["status"],
        "brief": trip["brief"],
        "source_refs": trip["source_refs"],
        "current_version": trip["current_version"],
        "applied_version": trip["applied_version"],
        "thread_id": detail["thread_id"],
        "versions": detail["versions"],
        "itinerary": itinerary,
        "trip": trip,
        "summary_md": _itinerary_summary_md(trip, itinerary, detail["versions"]),
    }


def _refresh_trip_dict(trip_id: str) -> dict[str, Any]:
    trip = get_trip(trip_id)
    if trip is None:
        raise ValueError("行程不存在")
    return trip


def create_trip_from_brief(
    brief: Any,
    *,
    title: str | None = None,
    source_refs: Any = None,
    auto_start: bool = True,
) -> dict[str, Any]:
    """新建行程 + trip 对话线程；auto_start=True 时入队 trip_plan job。"""
    normalized = normalize_brief(brief, default_start=True)
    trip_title = str(title or "").strip()[:200] or _auto_title(normalized)
    refs = _normalize_source_refs(source_refs)
    trip_id = next_ulid()
    thread_id = next_ulid()
    ts = now()
    status = "planning" if auto_start else "draft"
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO trip (id, owner_id, title, destination, departure_city, start_date, days, status, "
            "brief_json, source_refs_json, current_version, current_version_id, applied_version, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, 0, ?, ?)",
            (
                trip_id, OWNER_ID, trip_title, normalized["destination"], normalized.get("departure_city") or "",
                normalized["start_date"], int(normalized["days"]), status, _dumps(normalized), _dumps(refs), ts, ts,
            ),
        )
        conn.execute(
            "INSERT INTO agent_thread (id, owner_id, kind, ref_id, title, state_json, created_at, updated_at) "
            "VALUES (?, ?, 'trip', ?, ?, '{}', ?, ?)",
            (thread_id, OWNER_ID, trip_id, trip_title[:120], ts, ts),
        )
    job_id: str | None = None
    if auto_start:
        try:
            from ..jobs import enqueue_job

            job_id = enqueue_job("trip_plan", f"trip_plan:{trip_id}", {"trip_id": trip_id})
        except Exception as exc:  # noqa: BLE001 - 入队失败不丢行程，回到 draft 可重试
            logger.warning("trip_plan 入队失败（trip=%s）：%s", trip_id, exc)
            with write_tx() as conn:
                conn.execute("UPDATE trip SET status = 'draft', updated_at = ? WHERE id = ?", (now(), trip_id))
    trip = _refresh_trip_dict(trip_id)
    return {"trip": trip, "thread_id": thread_id, "job_id": job_id}


def update_trip(trip_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError("更新内容必须是对象")
    with read_conn() as conn:
        row = _fetch_trip_row(conn, trip_id)
        if row is None:
            raise ValueError("行程不存在")
    old_trip = serialize_trip_row(row, live_applied=int(row["live_applied_version"] or 0))
    title = old_trip["title"]
    brief = old_trip["brief"]
    destination = old_trip["destination"]
    departure_city = old_trip["departure_city"]
    start_date = old_trip["start_date"]
    days = old_trip["days"]
    brief_changed = False
    if "title" in patch and patch["title"] is not None:
        new_title = str(patch["title"]).strip()
        if not new_title:
            raise ValueError("行程标题不能为空")
        title = new_title[:200]
    if "brief" in patch and patch["brief"] is not None:
        normalized = normalize_brief(patch["brief"], existing=brief, default_start=True)
        brief = normalized
        destination = normalized["destination"]
        departure_city = normalized.get("departure_city") or ""
        start_date = normalized["start_date"]
        days = int(normalized["days"])
        brief_changed = True
        # 若标题仍是自动生成/占位标题，则跟随新的目的地/天数更新；自定义标题保持。
        if not ("title" in patch and patch["title"] is not None):
            auto_titles = {_auto_title(old_trip["brief"] or {}), _auto_title({"destination": old_trip["destination"], "days": old_trip["days"]}), "", "未命名行程"}
            if old_trip["title"] in auto_titles:
                title = _auto_title(normalized)
    ts = now()
    with write_tx() as conn:
        conn.execute(
            "UPDATE trip SET title = ?, destination = ?, departure_city = ?, start_date = ?, days = ?, brief_json = ?, updated_at = ? WHERE id = ?",
            (title, destination, departure_city, start_date, days, _dumps(brief), ts, trip_id),
        )
        if brief_changed:
            conn.execute("UPDATE agent_thread SET title = ?, updated_at = ? WHERE owner_id = ? AND kind = 'trip' AND ref_id = ?", (title[:120], ts, OWNER_ID, trip_id))
    _index_trip_safe(trip_id)
    return _refresh_trip_dict(trip_id)


def archive_trip(trip_id: str) -> dict[str, Any]:
    with read_conn() as conn:
        row = _fetch_trip_row(conn, trip_id)
        if row is None:
            raise ValueError("行程不存在")
        current_status = row["status"]
    ts = now()
    with write_tx() as conn:
        conn.execute("UPDATE trip SET status = 'archived', updated_at = ? WHERE id = ?", (ts, trip_id))
        conn.execute(
            "UPDATE job SET status = 'cancelled', updated_at = ? WHERE owner_id = ? AND type = 'trip_plan' "
            "AND dedupe_key = ? AND status = 'queued'",
            (ts, OWNER_ID, f"trip_plan:{trip_id}"),
        )
    trip = _refresh_trip_dict(trip_id)
    if current_status != "archived":
        events.publish("trip_archived", data={"trip_id": trip_id})
    return trip


def retry_trip_plan(trip_id: str) -> dict[str, Any]:
    with read_conn() as conn:
        row = _fetch_trip_row(conn, trip_id)
        if row is None:
            raise ValueError("行程不存在")
        if row["status"] == "archived":
            raise ValueError("行程已归档，不能重试规划")
    with write_tx() as conn:
        conn.execute("UPDATE trip SET status = 'planning', updated_at = ? WHERE id = ?", (now(), trip_id))
    from ..jobs import enqueue_job

    job_id = enqueue_job("trip_plan", f"trip_plan:{trip_id}", {"trip_id": trip_id})
    return {"trip": _refresh_trip_dict(trip_id), "job_id": job_id}


# ---------------------------------------------------------------------------
# Version persistence / planning job
# ---------------------------------------------------------------------------


def _set_trip_status_if_not_archived(trip_id: str, status: str) -> bool:
    with write_tx() as conn:
        cur = conn.execute(
            "UPDATE trip SET status = ?, updated_at = ? WHERE id = ? AND status != 'archived'",
            (status, now(), trip_id),
        )
        return cur.rowcount > 0




def _index_trip_safe(trip_id: str) -> None:
    """写入/更新行程后刷新统一检索索引；派生数据失败不影响主流程。"""
    try:
        from ..memory.index import index_trip

        index_trip(trip_id)
    except Exception:  # noqa: BLE001 - 索引可重建，失败不阻断行程写入
        logger.debug("trip search index update skipped for %s", trip_id, exc_info=True)

def _save_trip_version(
    trip_id: str,
    itinerary: dict[str, Any],
    *,
    reply_md: str = "",
    message: str = "",
    model: str | None = None,
    prompt_version: str | None = None,
    status: str = "planned",
) -> dict[str, Any] | None:
    """追加新的 trip_version 并更新 trip 当前版本；不覆盖旧版本。行程已归档时返回 None。"""
    ts = now()
    version_id = next_ulid()
    itinerary["updated_at"] = datetime.now(timezone.utc).isoformat()
    itinerary.pop("agent_session", None)
    with write_tx() as conn:
        trip_row = conn.execute("SELECT * FROM trip WHERE id = ? AND owner_id = ?", (trip_id, OWNER_ID)).fetchone()
        if trip_row is None:
            raise ValueError("行程不存在")
        if trip_row["status"] == "archived":
            return None
        row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM trip_version WHERE trip_id = ?", (trip_id,)).fetchone()
        new_version = int(row["v"] or 0) + 1
        itinerary["version"] = new_version
        conn.execute(
            "INSERT INTO trip_version (id, trip_id, version, itinerary_json, reply_md, message, model, prompt_version, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (version_id, trip_id, new_version, _dumps(itinerary), reply_md or "", message or "", model, prompt_version, ts),
        )
        conn.execute(
            "UPDATE trip SET current_version = ?, current_version_id = ?, status = ?, updated_at = ? WHERE id = ?",
            (new_version, version_id, status, ts, trip_id),
        )
    _index_trip_safe(trip_id)
    return {"id": version_id, "version": new_version, "created_at": ts, "itinerary": itinerary}


def _publish_plan_progress(trip_id: str, label: str) -> None:
    events.publish("agent_progress", data={"trip_id": trip_id, "label": label})
    events.publish("trip_agent_event", data={"trip_id": trip_id, "type": "progress", "summary": label})


def _short_error(exc: Exception | str | None, limit: int = 160) -> str:
    text = str(exc or "").replace("\n", " ").strip()
    return text[:limit]


def _planning_explanation(itinerary: dict[str, Any]) -> str:
    pace_labels = {"comfortable": "舒适", "balanced": "均衡", "special_forces": "特种兵"}
    pace = pace_labels.get(itinerary.get("pace"), str(itinerary.get("pace") or "当前"))
    reasons = [f"- 按 **{pace}** 节奏控制每天的地点数量和停留缓冲，避免行程强度偏离你的选择。"]
    day_plans = itinerary.get("day_plans") or []
    for day in day_plans[:4]:
        names = [str(item.get("place_name")) for item in day.get("items", []) if item.get("place_name")]
        if names:
            reasons.append(f"- 第 {day.get('day')} 天按相对集中的顺序安排：{' → '.join(names)}，减少跨区域往返。")
        weather = day.get("weather") or {}
        if weather.get("rain_probability", 0) >= 50:
            reasons.append(f"- 第 {day.get('day')} 天降雨风险较高，优先保留室内地点，并为室外活动留下替代空间。")
        elif weather.get("weather_status") == "unavailable":
            reasons.append(f"- 第 {day.get('day')} 天天气待确认（高德未配置或超出预报窗口），出发前请再核实。")
    if not day_plans:
        reasons.append("- 当前候选地点或出发地信息不足，暂未生成可执行的日程顺序。")
    return "\n".join(reasons)


def _deterministic_plan_reply(
    trip: dict[str, Any],
    itinerary: dict[str, Any],
    *,
    prefix: str,
    amap_configured: bool,
) -> str:
    lines: list[str] = [prefix, ""]
    if not amap_configured:
        lines.append("高德未配置：路线/耗时为 Haversine 估算，天气不可用（标「天气待确认」），请出发前人工核实。")
        lines.append("")
    for day in itinerary.get("day_plans") or []:
        weather = day.get("weather") or {}
        weather_label = weather.get("label") or "天气待确认"
        if weather.get("weather_status") == "unavailable":
            weather_label += "（待确认）"
        lines.append(f"### 第 {day.get('day')} 天 · {day.get('date')} · {weather_label}")
        items = day.get("items") or []
        if not items:
            lines.append("- 当天暂无可排入的地点，已保留候选清单，可调整时间窗或删除地点后重试。")
        for item in items:
            note = f" — {item.get('note')}" if item.get("note") else ""
            lines.append(f"- **{item.get('start_time')}–{item.get('end_time')}** {item.get('place_name')}{note}")
        for warning in day.get("warnings") or []:
            lines.append(f"- 注意：{warning}")
        lines.append("")
    lines.extend(["### 为什么这样安排", _planning_explanation(itinerary)])
    return "\n".join(lines)


def _current_job_id(trip_id: str) -> str | None:
    try:
        with read_conn() as conn:
            row = conn.execute(
                "SELECT id FROM job WHERE owner_id = ? AND type = 'trip_plan' AND dedupe_key = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (OWNER_ID, f"trip_plan:{trip_id}"),
            ).fetchone()
        return row["id"] if row is not None else None
    except Exception:  # noqa: BLE001
        return None


async def run_trip_plan(trip_id: str) -> dict[str, Any]:
    """trip_plan job 入口：prepare → Agent(travel scope) → 落 v1；失败降级为确定性规划或 needs_places。

    本函数永不向外抛异常（jobs worker 会标记 succeeded）；结果通过 trip.status + trip_plan_failed / trip_version_ready 事件表达。
    """
    try:
        with read_conn() as conn:
            trip_row = _fetch_trip_row(conn, trip_id)
        if trip_row is None:
            return {"ok": False, "error": "行程不存在"}
        if trip_row["status"] == "archived":
            return {"ok": False, "error": "行程已归档"}
        trip = serialize_trip_row(trip_row, live_applied=int(trip_row["live_applied_version"] or 0))
        amap = get_amap_client()
        amap_configured = bool(amap.configured)
        try:
            brief = normalize_brief(trip["brief"], default_start=False)
        except Exception:
            brief = dict(trip["brief"] or {})
        if not brief.get("start_date"):
            brief["start_date"] = trip["start_date"] or add_days(_today_local(), 1)
        trip_create = _trip_create_from_brief(brief)
        with write_tx() as conn:
            conn.execute("UPDATE trip SET status = 'planning', updated_at = ? WHERE id = ? AND status != 'archived'", (now(), trip_id))
        events.publish("trip_plan_started", data={"trip_id": trip_id, "job_id": _current_job_id(trip_id)})
        _publish_plan_progress(trip_id, "正在准备候选地点与目的地信息")

        itinerary = await prepare_itinerary_context(trip_create, amap)
        _publish_plan_progress(trip_id, "正在规划逐日行程")

        try:
            config = get_llm_config()
            llm_available = bool(config.mock or config.configured)
        except Exception:  # noqa: BLE001
            llm_available = False
        agent_run: AgentRun | None = None
        agent_error: str | None = None
        if llm_available:
            capability = TravelCapability(amap=amap, max_turns=12)

            async def _on_agent_event(event: dict[str, Any]) -> None:
                events.publish("trip_agent_event", data={"trip_id": trip_id, **event})

            try:
                agent_run = await capability.bootstrap(
                    itinerary, on_event=_on_agent_event, brief=brief, source_refs=trip["source_refs"],
                )
            except Exception as exc:  # noqa: BLE001 - LLM/工具失败 → 确定性/needs_places 降级
                agent_error = f"{type(exc).__name__}: {exc}"
                logger.warning("trip plan agent failed for %s: %s", trip_id, _short_error(agent_error))
                agent_run = None

        if agent_run is not None and itinerary.get("day_plans"):
            if agent_run.operations:
                append_operations(itinerary, agent_run.operations)
            reply_md = (agent_run.reply or "").strip() or _deterministic_plan_reply(
                trip, itinerary,
                prefix="已完成结构化行程规划（自动生成摘要）。",
                amap_configured=amap_configured,
            )
            model = agent_run.model
            prompt_version = PROMPT_VERSION
        else:
            has_places = bool(itinerary.get("places"))
            if not has_places:
                error_msg = "缺少候选地点，无法规划行程：请补充候选地点/参考链接，或配置可用的大模型与高德后重试。"
                if not _set_trip_status_if_not_archived(trip_id, "needs_places"):
                    return {"ok": False, "error": "行程已归档"}
                events.publish("trip_plan_failed", data={"trip_id": trip_id, "error": error_msg, "status": "needs_places"})
                return {"ok": False, "status": "needs_places", "error": error_msg}
            # 已有候选地点（用户提供或 Agent 通过高德写入）→ 确定性规划器兜底。
            fallback_trip = _trip_create_for_replan(itinerary)
            built = await build_itinerary(fallback_trip, amap)
            preserved = {
                key: itinerary.get(key)
                for key in ("id", "created_at", "version", "operations", "initial_places", "agent_session")
            }
            itinerary.update(built)
            for key, value in preserved.items():
                if value is not None:
                    itinerary[key] = value
            itinerary.pop("agent_session", None)
            if agent_run is not None:
                prefix = "模型未生成逐日路线（或当前为离线 Mock 模式），已用确定性规划器根据现有候选地点生成基础行程。"
            elif not llm_available:
                prefix = "未配置可用大模型（或当前为离线 Mock），未使用智能 Agent 搜集地点；已根据现有候选地点用确定性规划器生成基础行程。"
            else:
                prefix = agent_failure_notice(agent_error or "")
            reply_md = _deterministic_plan_reply(
                trip, itinerary, prefix=prefix, amap_configured=amap_configured,
            )
            model = agent_run.model if agent_run is not None else None
            prompt_version = PLANNER_PROMPT_VERSION

        saved = _save_trip_version(
            trip_id, itinerary,
            reply_md=reply_md, message="初始行程", model=model, prompt_version=prompt_version, status="planned",
        )
        if saved is None:
            return {"ok": False, "error": "行程已归档"}
        _publish_plan_progress(trip_id, "行程规划完成")
        events.publish("trip_version_ready", data={"trip_id": trip_id, "version": saved["version"]})
        return {"ok": True, "trip_id": trip_id, "version": saved["version"]}
    except Exception as exc:  # noqa: BLE001 - 永不向 job worker 抛异常
        logger.exception("trip plan failed for %s", trip_id)
        error_text = _short_error(f"{type(exc).__name__}: {exc}", 300)
        try:
            _set_trip_status_if_not_archived(trip_id, "failed")
        except Exception:  # noqa: BLE001
            logger.warning("mark trip failed error ignored", exc_info=True)
        events.publish("trip_plan_failed", data={"trip_id": trip_id, "error": error_text, "status": "failed"})
        return {"ok": False, "status": "failed", "error": error_text}


# ---------------------------------------------------------------------------
# Calendar apply (pending change_set, diff against existing trip events)
# ---------------------------------------------------------------------------


def _clock_minutes(value: Any) -> int | None:
    try:
        parts = str(value).strip().split(":")
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
        if hour < 0 or minute < 0 or minute > 59:
            return None
        return hour * 60 + minute
    except (TypeError, ValueError, IndexError):
        return None


def _epoch_for_clock(date_key: str, minutes: int, tz: str) -> int:
    base = date.fromisoformat(date_key)
    target = base + timedelta(days=minutes // 1440)
    rem = minutes % 1440
    return combine_local(target.isoformat(), f"{rem // 60:02d}:{rem % 60:02d}", tz=tz)


def _item_time_bounds(day: dict[str, Any], itinerary: dict[str, Any], item: dict[str, Any], tz: str) -> tuple[str, int, int] | None:
    date_key = str(day.get("date") or "").strip()
    if not date_key:
        try:
            start = date.fromisoformat(str(itinerary.get("start_date") or ""))
            date_key = (start + timedelta(days=int(day.get("day") or 1) - 1)).isoformat()
        except (TypeError, ValueError):
            return None
    try:
        date.fromisoformat(date_key)
    except ValueError:
        return None
    start_min = _clock_minutes(item.get("start_time"))
    if start_min is None:
        return None
    try:
        duration = max(15, int(item.get("duration_minutes") or 60))
    except (TypeError, ValueError):
        duration = 60
    end_min = _clock_minutes(item.get("end_time"))
    start_at = _epoch_for_clock(date_key, start_min, tz)
    if end_min is not None and end_min > start_min:
        end_at = _epoch_for_clock(date_key, end_min, tz)
    else:
        end_at = start_at + duration * 60
    if end_at <= start_at:
        end_at = start_at + duration * 60
    return date_key, start_at, end_at


def _trip_event_ref(trip: dict[str, Any], version: int) -> dict[str, Any]:
    return {"type": "trip", "trip_id": trip["id"], "trip_version": int(version), "title": trip["title"]}


def _trip_calendar_payload(
    trip: dict[str, Any], itinerary: dict[str, Any], version: int, day: dict[str, Any], item: dict[str, Any], tz: str,
) -> tuple[str, dict[str, Any]] | None:
    bounds = _item_time_bounds(day, itinerary, item, tz)
    if bounds is None:
        return None
    date_key, start_at, end_at = bounds
    place = next(
        (p for p in itinerary.get("places") or [] if str(p.get("name") or "") == str(item.get("place_name") or "")),
        {},
    )
    address = str(place.get("address") or "").strip()
    parts = [f"来自行程《{trip['title']}》第 {day.get('day')} 天 · 版本 v{version}"]
    if address:
        parts.append(f"地址：{address}")
    if item.get("note"):
        parts.append(str(item["note"]))
    try:
        travel_minutes = int(item.get("travel_minutes_from_previous") or 0)
        distance_km = float(item.get("distance_km_from_previous") or 0)
    except (TypeError, ValueError):
        travel_minutes, distance_km = 0, 0.0
    if travel_minutes or distance_km:
        parts.append(f"上一站→此站：约 {travel_minutes} 分钟 / {distance_km:.1f} 公里（路线/耗时可能为估算，请以实际为准）")
    if item.get("weather_fit") == "caution":
        parts.append("天气适配提示：谨慎（可能需室内备选）")
    ref = _trip_event_ref(trip, version)
    extra_refs = [r for r in (trip.get("source_refs") or []) if r != ref]
    payload = {
        "title": str(item.get("place_name") or "行程安排")[:200],
        "start_at": start_at,
        "end_at": end_at,
        "all_day": False,
        "timezone": tz,
        "location": address[:500],
        "notes": "\n".join(parts)[:4000],
        "source_refs": [ref, *extra_refs],
        "trip_id": trip["id"],
        "trip_version": int(version),
    }
    return date_key, payload


def _serialize_event_row(row: Any) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "start_at": int(row["start_at"]),
        "end_at": int(row["end_at"]),
        "all_day": bool(row["all_day"]),
        "timezone": row["timezone"],
        "location": row["location"] or "",
        "notes": row["notes"] or "",
        "source_refs": _loads(row["source_refs_json"], []),
        "trip_id": row["trip_id"],
        "trip_version": row["trip_version"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _event_before_snapshot(event: dict[str, Any]) -> dict[str, Any]:
    return {
        key: event.get(key)
        for key in (
            "title", "start_at", "end_at", "all_day", "timezone", "location", "notes",
            "source_refs", "trip_id", "trip_version",
        )
    }


_CALENDAR_COMPARE_FIELDS = (
    "title", "start_at", "end_at", "all_day", "timezone", "location", "notes",
    "source_refs", "trip_id", "trip_version",
)


def _calendar_diff_items(
    trip: dict[str, Any],
    itinerary: dict[str, Any],
    version: int,
    selected_days: list[dict[str, Any]],
    *,
    full_sync: bool,
) -> list[dict[str, Any]]:
    tz = get_settings().timezone
    generated: list[tuple[str, dict[str, Any]]] = []
    selected_date_keys: set[str] = set()
    for day in selected_days:
        date_key = str(day.get("date") or "").strip()
        if not date_key:
            try:
                date_key = (date.fromisoformat(str(itinerary.get("start_date") or "")) + timedelta(days=int(day.get("day") or 1) - 1)).isoformat()
            except (TypeError, ValueError):
                date_key = ""
        if date_key:
            selected_date_keys.add(date_key)
        for item in day.get("items") or []:
            produced = _trip_calendar_payload(trip, itinerary, version, day, item, tz)
            if produced is not None:
                generated.append(produced)
    with read_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM calendar_event WHERE owner_id = ? AND trip_id = ? ORDER BY start_at ASC, id ASC",
            (OWNER_ID, trip["id"]),
        ).fetchall()
    existing = [_serialize_event_row(row) for row in rows]
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for event in existing:
        key = (local_date(event["start_at"], tz=tz), str(event.get("title") or ""))
        by_key.setdefault(key, event)
    items: list[dict[str, Any]] = []
    for date_key, payload in generated:
        key = (date_key, str(payload.get("title") or ""))
        current = by_key.pop(key, None)
        if current is None:
            items.append({"action": "create", "object_type": "calendar_event", "after": payload})
            continue
        changed = any(current.get(field) != payload.get(field) for field in _CALENDAR_COMPARE_FIELDS)
        if changed:
            items.append({
                "action": "update", "object_type": "calendar_event",
                "object_id": current["id"], "after": payload,
            })
    for (date_key, _title), event in by_key.items():
        if full_sync or (selected_date_keys and date_key in selected_date_keys):
            items.append({
                "action": "delete", "object_type": "calendar_event",
                "object_id": event["id"], "before": _event_before_snapshot(event), "after": None,
            })
    return items


def _normalize_days_arg(days: Any) -> list[int] | None:
    if days is None:
        return None
    if isinstance(days, str):
        raw: list[Any] = [part.strip() for part in days.replace("，", ",").split(",") if part.strip()]
    elif isinstance(days, (list, tuple, set)):
        raw = list(days)
    else:
        raw = [days]
    out: list[int] = []
    for value in raw:
        if isinstance(value, bool):
            raise ValueError("days 需为 1..行程天数的整数列表")
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("days 需为 1..行程天数的整数列表") from exc
        if number not in out:
            out.append(number)
    if not out:
        return None
    return sorted(out)


def _latest_calendar_change_row(trip_id: str) -> dict[str, Any] | None:
    with read_conn() as conn:
        row = conn.execute(
            "SELECT * FROM change_set WHERE owner_id = ? AND idempotency_key LIKE ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (OWNER_ID, f"trip-calendar:{trip_id}:%"),
        ).fetchone()
    return dict(row) if row is not None else None


def _virtual_noop_change(trip: dict[str, Any], version: int, thread_id: str) -> dict[str, Any]:
    ts = now()
    return {
        "id": None,
        "origin": "assistant",
        "status": "applied",
        "title": f"行程《{trip['title']}》已在日历中",
        "summary_md": f"日历中已存在与 v{version} 一致的事件，无需变更。",
        "items": [],
        "source_refs": [_trip_event_ref(trip, version)],
        "thread_id": thread_id,
        "message_id": None,
        "created_at": ts,
        "resolved_at": ts,
    }


def apply_trip_to_calendar(trip_id: str, *, version: int | None = None, days: Any = None) -> dict[str, Any]:
    """把行程逐日 item 转为 pending calendar_event change_set（按 trip_id 对比既有事件给差异）。"""
    detail = get_trip_detail(trip_id)
    trip = detail["trip"]
    thread_id = detail["thread_id"]
    if not detail["itinerary"] or int(trip["current_version"] or 0) <= 0:
        raise ValueError("行程尚未生成，暂无可用版本")
    if version is None:
        version_num = int(trip["current_version"])
        itinerary = detail["itinerary"]
    else:
        try:
            version_num = int(version)
        except (TypeError, ValueError) as exc:
            raise ValueError("version 需为整数") from exc
        version_row = get_trip_version_detail(trip_id, version_num)
        itinerary = version_row["itinerary"]
    if not itinerary or not itinerary.get("day_plans"):
        raise ValueError("行程尚无逐日安排，无法加入日历")
    day_list = _normalize_days_arg(days)
    all_day_plans = list(itinerary.get("day_plans") or [])
    if day_list is not None:
        max_day = max(int(dp.get("day") or 0) for dp in all_day_plans) or trip["days"]
        invalid = [d for d in day_list if d < 1 or d > max_day]
        if invalid:
            raise ValueError(f"days 超出范围（1–{max_day}）：{invalid}")
        selected_days = [dp for dp in all_day_plans if int(dp.get("day") or 0) in day_list]
        if not selected_days:
            raise ValueError("所选天数没有可加入日历的行程安排")
    else:
        selected_days = all_day_plans
    items = _calendar_diff_items(trip, itinerary, version_num, selected_days, full_sync=day_list is None)
    latest_row = _latest_calendar_change_row(trip_id)
    days_key = "all" if not day_list else "-".join(str(d) for d in day_list)
    key_base = f"trip-calendar:{trip_id}:v{version_num}:{days_key}"
    if latest_row is not None and latest_row.get("status") == "pending" and latest_row.get("idempotency_key") == key_base:
        return changes.get_change_set(latest_row["id"]) or _virtual_noop_change(trip, version_num, thread_id)
    if not items:
        if latest_row is not None and latest_row.get("status") == "applied":
            existing_change = changes.get_change_set(latest_row["id"])
            if existing_change is not None:
                return existing_change
        return _virtual_noop_change(trip, version_num, thread_id)
    key = key_base if latest_row is None else f"{key_base}:{next_ulid()[:8]}"
    creates = sum(1 for item in items if item["action"] == "create")
    updates = sum(1 for item in items if item["action"] == "update")
    deletes = sum(1 for item in items if item["action"] == "delete")
    plan_summary = f"新增 {creates} 项、更新 {updates} 项、删除 {deletes} 项"
    summary_md = (
        f"行程《{trip['title']}》v{version_num} → 日历：{plan_summary}。"
        + (f" 仅应用第 {'、'.join(str(d) for d in day_list)} 天。" if day_list else "")
        + "\n\n确认后才会写入日历；可拒绝，确认后也可在变更记录中撤销。"
    )
    return changes.create_change_set(
        origin="assistant",
        items=items,
        title=f"将行程《{trip['title']}》加入日历",
        summary_md=summary_md,
        source_refs=[_trip_event_ref(trip, version_num)],
        thread_id=thread_id,
        idempotency_key=key,
        apply_now=False,
    )


# ---------------------------------------------------------------------------
# Thread message helpers + undo/restore
# ---------------------------------------------------------------------------


def _persist_thread_turn(
    thread_id: str, user_text: str, assistant_text: str, *, change_set_ids: list[str] | None = None,
) -> None:
    ts = now()
    ids_json = _dumps(change_set_ids or [])
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO agent_message (id, owner_id, thread_id, role, content_md, citations_json, change_set_ids_json, created_at) "
            "VALUES (?, ?, ?, 'user', ?, '[]', ?, ?)",
            (next_ulid(), OWNER_ID, thread_id, user_text or "", ids_json, ts),
        )
        conn.execute(
            "INSERT INTO agent_message (id, owner_id, thread_id, role, content_md, citations_json, change_set_ids_json, created_at) "
            "VALUES (?, ?, ?, 'assistant', ?, '[]', ?, ?)",
            (next_ulid(), OWNER_ID, thread_id, assistant_text or "", ids_json, ts),
        )
        conn.execute("UPDATE agent_thread SET updated_at = ? WHERE id = ?", (ts, thread_id))


def _version_result(trip_id: str, thread_id: str, saved: dict[str, Any], reply: str, notes: list[str] | None = None, *, operations: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    after_trip = _refresh_trip_dict(trip_id)
    itinerary = saved["itinerary"]
    return {
        "reply": reply,
        "trip": after_trip,
        "itinerary": itinerary,
        "version": saved["version"],
        "operations": list(itinerary.get("operations") or []) if operations is None else list(operations),
        "notes": notes if notes is not None else [reply],
        "change_sets": [],
        "thread_id": thread_id,
    }


def undo_trip(trip_id: str) -> dict[str, Any]:
    detail = get_trip_detail(trip_id)
    trip = detail["trip"]
    thread_id = detail["thread_id"]
    current = int(trip["current_version"] or 0)
    if current <= 0:
        raise ValueError("没有可撤销的版本")
    with read_conn() as conn:
        prev = conn.execute(
            "SELECT * FROM trip_version WHERE trip_id = ? AND version < ? ORDER BY version DESC LIMIT 1", (trip_id, current)
        ).fetchone()
        max_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM trip_version WHERE trip_id = ?", (trip_id,)).fetchone()
    if prev is None:
        raise ValueError("没有可撤销的版本")
    prev_version = int(prev["version"])
    itinerary = _loads(prev["itinerary_json"], {})
    new_version = int(max_row["v"] or 0) + 1
    reply = f"已撤销上一次调整：恢复为 v{prev_version} 的安排，并保存为新版本 v{new_version}。"
    saved = _save_trip_version(
        trip_id, itinerary, reply_md=reply, message="撤销上一次调整", model=None, prompt_version="travel-undo-v1",
    )
    if saved is None:
        raise ValueError("行程已归档，无法撤销")
    _persist_thread_turn(thread_id, "撤销上一次调整", reply)
    events.publish("trip_version_ready", data={"trip_id": trip_id, "version": saved["version"]})
    return _version_result(trip_id, thread_id, saved, reply, [reply], operations=[])


def restore_trip(trip_id: str, version: Any) -> dict[str, Any]:
    detail = get_trip_detail(trip_id)
    thread_id = detail["thread_id"]
    if isinstance(version, bool):
        raise ValueError("version 需为整数")
    try:
        version_num = int(version)
    except (TypeError, ValueError) as exc:
        raise ValueError("version 需为整数") from exc
    with read_conn() as conn:
        row = conn.execute(
            "SELECT * FROM trip_version WHERE trip_id = ? AND version = ?", (trip_id, version_num)
        ).fetchone()
        max_row = conn.execute("SELECT COALESCE(MAX(version), 0) AS v FROM trip_version WHERE trip_id = ?", (trip_id,)).fetchone()
    if row is None:
        raise ValueError(f"行程版本 v{version_num} 不存在")
    itinerary = _loads(row["itinerary_json"], {})
    new_version = int(max_row["v"] or 0) + 1
    reply = f"已恢复 v{version_num} 的安排，并保存为新版本 v{new_version}。"
    saved = _save_trip_version(
        trip_id, itinerary, reply_md=reply, message=f"恢复第 {version_num} 版", model=None, prompt_version="travel-restore-v1",
    )
    if saved is None:
        raise ValueError("行程已归档，无法恢复版本")
    _persist_thread_turn(thread_id, f"恢复第 {version_num} 版", reply)
    events.publish("trip_version_ready", data={"trip_id": trip_id, "version": saved["version"]})
    return _version_result(trip_id, thread_id, saved, reply, [reply], operations=[])


# ---------------------------------------------------------------------------
# Export: md / html / ics
# ---------------------------------------------------------------------------


_PACE_LABELS = {"comfortable": "舒适", "balanced": "均衡", "special_forces": "特种兵"}
_MODE_LABELS = {"walking": "步行", "driving": "驾车", "bicycling": "骑行", "transit": "公交"}


def _brief_travel_modes(brief: dict[str, Any]) -> list[str]:
    """当前 brief 的多选出行方式（旧数据退回单值）；用于对话重排时读取最新规划条件。"""
    raw = [str(mode).strip() for mode in (brief.get("travel_modes") or []) if str(mode).strip() in VALID_MODES]
    if not raw:
        single = str(brief.get("travel_mode") or "").strip()
        raw = [single] if single in VALID_MODES else []
    return list(dict.fromkeys(raw))

def _modes_label(source: dict[str, Any]) -> str:
    """多选出行的展示：按已选顺序用「+」连接；旧数据退回单值。"""
    modes = [str(m).strip() for m in (source.get("travel_modes") or []) if str(m).strip()]
    if not modes:
        modes = [str(source.get("travel_mode") or "transit").strip()]
    labels = [_MODE_LABELS.get(mode, mode) for mode in modes]
    return " + ".join(labels) if labels else "公交"
_TYPE_LABELS = {"attraction": "景点", "restaurant": "餐饮", "hotel": "住宿", "shopping": "购物", "indoor": "室内", "other": "其他"}


def _safe_filename_part(text: Any) -> str:
    cleaned = "".join("_" if (ch in '\\/:*?"<>|' or ch.isspace()) else ch for ch in str(text or "")).strip("_")
    return cleaned[:40] or "行程"


def _fmt_budget(budget: Any) -> str:
    if not isinstance(budget, dict):
        return ""
    total = budget.get("total")
    currency = budget.get("currency") or "CNY"
    note = str(budget.get("note") or "").strip()
    head = f"{currency} {total}" if total not in (None, "") else ""
    return "；".join(part for part in (head, note) if part)


def _export_brief_rows(trip: dict[str, Any]) -> list[tuple[str, str]]:
    brief = trip.get("brief") or {}
    rows: list[tuple[str, str]] = [
        ("主要活动城市", trip["destination"] or "未填写"),
        ("开始日期 / 天数", f"{trip['start_date']} 起 {trip['days']} 天"),
        ("节奏 / 出行方式", f"{_PACE_LABELS.get(brief.get('pace'), brief.get('pace') or '均衡')} / {_modes_label(brief)}"),
        ("每日步行上限", f"{brief.get('max_walking_km', 5)} 公里"),
    ]
    if trip.get("departure_city"):
        rows.append(("出发城市", trip["departure_city"]))
    if brief.get("travelers"):
        rows.append(("同行人", "、".join(str(x) for x in brief["travelers"])))
    if brief.get("preferences"):
        rows.append(("偏好", "、".join(str(x) for x in brief["preferences"])))
    if brief.get("constraints"):
        rows.append(("约束", "、".join(str(x) for x in brief["constraints"])))
    if brief.get("lodging_area"):
        rows.append(("住宿区域", str(brief["lodging_area"])))
    budget_text = _fmt_budget(brief.get("budget"))
    if budget_text:
        rows.append(("预算（仅备注，不自动精算）", budget_text))
    if brief.get("day_windows"):
        parts = []
        for key in sorted(brief["day_windows"], key=lambda x: int(x) if str(x).isdigit() else 99):
            window = brief["day_windows"].get(key) or {}
            parts.append(f"第{key}天 {window.get('start_time', '09:00')}–{window.get('end_time', '21:00')}")
        rows.append(("按天时间窗", "；".join(parts)))
    if brief.get("notes"):
        rows.append(("备注", str(brief["notes"])))
    return rows


def _export_disclaimers(itinerary: dict[str, Any]) -> list[str]:
    try:
        amap_configured = bool(get_settings().amap_configured)
    except Exception:  # noqa: BLE001
        amap_configured = False
    optimization = itinerary.get("optimization") or {}
    estimated = optimization.get("route_source") == "estimate" or not amap_configured
    items = [
        "路线与耗时：高德未配置或部分路线回退，相关距离/耗时为 Haversine 估算，仅供参考，请以实际为准。" if estimated else "路线与耗时来自高德路线服务，仍请以实际路况为准。",
        "天气：仅高德预报窗口内有效；其余日期标「天气待确认」，未用其他日期冒充。",
        "城际大交通、酒店预订、门票与预算结算不在系统规划范围内，请自行核实；本行程不编造班次/票价。",
        "偏好/约束已带入参考，但饮食、口味、无障碍等软约束未经算法验证，请人工确认。",
    ]
    return items


def _export_day_items(itinerary: dict[str, Any], day: dict[str, Any]) -> list[dict[str, Any]]:
    places_by_name = {str(p.get("name") or ""): p for p in itinerary.get("places") or []}
    out: list[dict[str, Any]] = []
    for item in day.get("items") or []:
        place = places_by_name.get(str(item.get("place_name") or ""), {})
        out.append({
            "start_time": item.get("start_time") or "",
            "end_time": item.get("end_time") or "",
            "place_name": item.get("place_name") or "",
            "place_type": item.get("place_type") or "",
            "note": item.get("note") or "",
            "address": place.get("address") or "",
            "travel_minutes_from_previous": item.get("travel_minutes_from_previous") or 0,
            "distance_km_from_previous": item.get("distance_km_from_previous") or 0,
            "weather_fit": item.get("weather_fit") or "good",
            "locked": bool(item.get("locked")),
        })
    return out


def _render_markdown(trip: dict[str, Any], itinerary: dict[str, Any], version: int) -> str:
    lines: list[str] = [f"# {trip['title']}", ""]
    lines.append(f"> 行程版本 v{version} · 导出时间 {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    lines.append("")
    lines.append("## 行程概览")
    lines.append("")
    for label, value in _export_brief_rows(trip):
        lines.append(f"- **{label}**：{value}")
    lines.append("")
    for day in itinerary.get("day_plans") or []:
        weather = day.get("weather") or {}
        status = "（待确认）" if weather.get("weather_status") == "unavailable" else ""
        lines.append(f"## 第 {day.get('day')} 天 · {day.get('date')} · {weather.get('label') or '天气待确认'}{status}")
        if weather.get("temperature"):
            lines.append(f"- 气温参考：{weather.get('temperature')}（{weather.get('source') or ''}）")
        items = _export_day_items(itinerary, day)
        if not items:
            lines.append("- 当天暂无排入地点。")
        for item in items:
            type_label = _TYPE_LABELS.get(item["place_type"], item["place_type"] or "地点")
            lock = " 🔒" if item["locked"] else ""
            lines.append(f"- **{item['start_time']}–{item['end_time']}** {item['place_name']}（{type_label}）{lock}")
            if item["address"]:
                lines.append(f"  - 地址：{item['address']}")
            if item["note"]:
                lines.append(f"  - 提示：{item['note']}")
            if item["travel_minutes_from_previous"] or item["distance_km_from_previous"]:
                lines.append(f"  - 从上一站：约 {item['travel_minutes_from_previous']} 分钟 / {float(item['distance_km_from_previous'] or 0):.1f} 公里")
        for warning in day.get("warnings") or []:
            lines.append(f"- 注意：{warning}")
        lines.append("")
    lines.append("## 出行提示（请核实）")
    lines.append("")
    for note in _export_disclaimers(itinerary):
        lines.append(f"- {note}")
    if trip.get("source_refs"):
        lines.append("")
        lines.append("## 参考链接（未核实）")
        for ref in trip["source_refs"]:
            if isinstance(ref, dict):
                text = ref.get("title") or ref.get("label") or ref.get("url") or ref.get("value") or _dumps(ref)
                url = ref.get("url") or ref.get("source_url") or ""
                lines.append(f"- {text}" + (f" <{url}>" if url and url != text else ""))
            else:
                lines.append(f"- {ref}")
    lines.append("")
    lines.append("\n*本文件由 WhimNote 行程工作室导出；规划结果仅供参考，出发前请核实。*")
    return "\n".join(lines) + "\n"


_HTML_PRINT_CSS = (
    "*{box-sizing:border-box}body{margin:0;background:#f4f1ea;color:#23211d;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;line-height:1.65}"
    ".trip-doc{max-width:840px;margin:32px auto;background:#fffdf8;padding:36px 40px;border:1px solid #e3ded2;border-radius:16px;box-shadow:0 8px 30px rgba(50,40,20,.06)}"
    "h1{font-size:28px;margin:0 0 6px;letter-spacing:.02em}h2{font-size:20px;margin:28px 0 10px;padding-bottom:6px;border-bottom:1px solid #e8e1d3}"
    ".meta{color:#7a7264;font-size:13px}.overview{display:grid;grid-template-columns:120px 1fr;gap:6px 12px;margin:14px 0 4px;font-size:14px}.overview dt{color:#7a7264}.overview dd{margin:0}"
    ".day{display:flex;gap:14px;margin:12px 0;padding:12px 14px;border:1px solid #ece5d8;border-radius:12px;background:#fffefb}"
    ".day-no{min-width:54px;font-weight:700;color:#8b5a2b}.day-body{flex:1}.item{padding:6px 0;border-bottom:1px dashed #eee6d7}.item:last-child{border-bottom:none}"
    ".time{font-variant-numeric:tabular-nums;font-weight:700;color:#5a4630;margin-right:8px}.type{font-size:12px;color:#8b7c68;margin-left:6px}.sub{font-size:13px;color:#6f6558;margin:2px 0 0}"
    ".warnings{margin:8px 0 0;padding:8px 10px;background:#fff5e8;border-radius:8px;font-size:13px;color:#8a4b16}.weather{font-size:13px;color:#6f6558;margin-top:4px}"
    ".tips{margin-top:22px;padding:14px 18px;background:#f8f3e8;border-radius:10px;font-size:13px}.tips li{margin:4px 0}.refs{font-size:13px;word-break:break-all}"
    ".footer{margin-top:22px;color:#948a7a;font-size:12px;text-align:center}"
    "@media(max-width:640px){.trip-doc{margin:0;padding:20px 16px;border-radius:0;border:none}.overview{grid-template-columns:1fr}.overview dt{margin-top:6px}.day{flex-direction:column;gap:4px}}@media print{body{background:#fff}.trip-doc{box-shadow:none;border:none;margin:0;max-width:none;padding:0}}"
)


def _render_html(trip: dict[str, Any], itinerary: dict[str, Any], version: int) -> str:
    esc = html.escape
    parts: list[str] = [
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">",
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{esc(trip['title'])} · 行程 v{version}</title><style>{_HTML_PRINT_CSS}</style></head><body><main class=\"trip-doc\">",
        f"<h1>{esc(trip['title'])}</h1>",
        f"<div class=\"meta\">行程版本 v{version} · 导出时间 {esc(datetime.now().strftime('%Y-%m-%d %H:%M'))} · WhimNote 行程工作室</div>",
        '<h2>行程概览</h2><dl class="overview">',
    ]
    for label, value in _export_brief_rows(trip):
        parts.append(f"<dt>{esc(label)}</dt><dd>{esc(str(value))}</dd>")
    parts.append("</dl>")
    for day in itinerary.get("day_plans") or []:
        weather = day.get("weather") or {}
        weather_text = str(weather.get("label") or "天气待确认")
        if weather.get("weather_status") == "unavailable":
            weather_text += "（待确认）"
        if weather.get("temperature"):
            weather_text += f" · {weather.get('temperature')}"
        parts.append("<section class=\"day\">")
        parts.append(f"<div class=\"day-no\">第 {esc(str(day.get('day')))} 天<br><span class=\"meta\">{esc(str(day.get('date') or ''))}</span></div>")
        parts.append("<div class=\"day-body\">")
        parts.append(f"<div class=\"weather\">天气：{esc(weather_text)}</div>")
        items = _export_day_items(itinerary, day)
        if not items:
            parts.append('<div class="sub">当天暂无排入地点。</div>')
        for item in items:
            type_label = _TYPE_LABELS.get(item["place_type"], item["place_type"] or "地点")
            lock = " · 已锁定" if item["locked"] else ""
            parts.append("<div class=\"item\">")
            parts.append(f"<span class=\"time\">{esc(item['start_time'])}–{esc(item['end_time'])}</span><strong>{esc(item['place_name'])}</strong><span class=\"type\">{esc(type_label)}{esc(lock)}</span>")
            sub_bits: list[str] = []
            if item["address"]:
                sub_bits.append(f"地址：{esc(item['address'])}")
            if item["note"]:
                sub_bits.append(f"提示：{esc(item['note'])}")
            if item["travel_minutes_from_previous"] or item["distance_km_from_previous"]:
                sub_bits.append(f"从上一站约 {esc(str(item['travel_minutes_from_previous']))} 分钟 / {float(item['distance_km_from_previous'] or 0):.1f} 公里")
            if sub_bits:
                parts.append(f"<div class=\"sub\">{'；'.join(sub_bits)}</div>")
            parts.append("</div>")
        if day.get("warnings"):
            warning_html = "".join(f"<li>{esc(str(w))}</li>" for w in day["warnings"])
            parts.append(f"<ul class=\"warnings\">{warning_html}</ul>")
        parts.append("</div></section>")
    parts.append('<section class="tips"><strong>出行提示（请核实）</strong><ul>')
    for note in _export_disclaimers(itinerary):
        parts.append(f"<li>{esc(note)}</li>")
    parts.append("</ul></section>")
    if trip.get("source_refs"):
        parts.append('<section class="tips refs"><strong>参考链接（未核实）</strong><ul>')
        for ref in trip["source_refs"]:
            if isinstance(ref, dict):
                text = str(ref.get("title") or ref.get("label") or ref.get("url") or ref.get("value") or _dumps(ref))
                url = str(ref.get("url") or ref.get("source_url") or "")
                if url.startswith(("http://", "https://")):
                    parts.append(f"<li><a href=\"{esc(url)}\" rel=\"noopener noreferrer\">{esc(text)}</a></li>")
                else:
                    parts.append(f"<li>{esc(text)}</li>")
            else:
                parts.append(f"<li>{esc(str(ref))}</li>")
        parts.append("</ul></section>")
    parts.append('<div class="footer">本文件由 WhimNote 行程工作室导出；规划结果仅供参考，出发前请核实。</div></main></body></html>')
    return "".join(parts)


def _ics_escape(text: Any) -> str:
    value = str(text or "")
    value = value.replace("\\", "\\\\")
    value = value.replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")
    value = value.replace(";", "\\;").replace(",", "\\,")
    return value


def _ics_fold(line: str) -> list[str]:
    if len(line.encode("utf-8")) <= 75:
        return [line]
    out: list[str] = []
    current = ""
    size = 0
    for ch in line:
        ch_size = len(ch.encode("utf-8"))
        limit = 75 if not out else 74
        if size + ch_size > limit and current:
            out.append(current)
            current = " " + ch
            size = 1 + ch_size
        else:
            current += ch
            size += ch_size
    if current:
        out.append(current)
    return out


def _utc_stamp(epoch: int) -> str:
    return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _render_ics(trip: dict[str, Any], itinerary: dict[str, Any], version: int) -> str:
    tz = get_settings().timezone
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//WhimNote//Travel v0.6//ZH",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(trip['title'])}",
        f"X-WR-TIMEZONE:{_ics_escape(tz)}",
    ]
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for day in itinerary.get("day_plans") or []:
        items = _export_day_items(itinerary, day)
        raw_items = day.get("items") or []
        for index, item in enumerate(raw_items):
            bounds = _item_time_bounds(day, itinerary, item, tz)
            if bounds is None:
                continue
            _date_key, start_at, end_at = bounds
            item_id = str(item.get("id") or f"{day.get('day')}-{index}")
            uid = f"{trip['id']}-v{version}-{item_id}@whimnote"
            detail = _export_day_items(itinerary, {**day, "items": [item]})[0] if raw_items else None
            description_bits = [f"来自行程《{trip['title']}》第 {day.get('day')} 天 · 版本 v{version}"]
            if detail and detail["address"]:
                description_bits.append(f"地址：{detail['address']}")
            if detail and detail["note"]:
                description_bits.append(str(detail["note"]))
            if detail and (detail["travel_minutes_from_previous"] or detail["distance_km_from_previous"]):
                description_bits.append(f"从上一站约 {detail['travel_minutes_from_previous']} 分钟 / {float(detail['distance_km_from_previous'] or 0):.1f} 公里（可能为估算）")
            lines.extend([
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{dtstamp}",
                f"DTSTART:{_utc_stamp(start_at)}",
                f"DTEND:{_utc_stamp(end_at)}",
                f"SUMMARY:{_ics_escape(item.get('place_name') or '行程安排')}",
                f"LOCATION:{_ics_escape(detail['address'] if detail else '')}",
                f"DESCRIPTION:{_ics_escape(chr(10).join(description_bits))}",
                "END:VEVENT",
            ])
    lines.append("END:VCALENDAR")
    folded: list[str] = []
    for line in lines:
        folded.extend(_ics_fold(line))
    return "\r\n".join(folded) + "\r\n"


def _export_content(trip_id: str, version: int | None = None) -> tuple[dict[str, Any], dict[str, Any], int]:
    detail = get_trip_detail(trip_id)
    trip = detail["trip"]
    if int(trip["current_version"] or 0) <= 0:
        raise ValueError("行程尚未生成，无法导出")
    if version is None:
        version_num = int(trip["current_version"])
        itinerary = detail["itinerary"]
    else:
        try:
            version_num = int(version)
        except (TypeError, ValueError) as exc:
            raise ValueError("version 需为整数") from exc
        version_detail = get_trip_version_detail(trip_id, version_num)
        itinerary = version_detail["itinerary"]
    if not itinerary or not itinerary.get("day_plans"):
        raise ValueError(f"行程版本 v{version_num} 暂无逐日安排，无法导出")
    return trip, itinerary, version_num


def export_trip(trip_id: str, fmt: str = "md", *, version: int | None = None) -> tuple[str, str, str]:
    """导出 (content, media_type, filename)；format=ics|html|md。"""
    fmt = str(fmt or "md").strip().lower()
    if fmt == "markdown":
        fmt = "md"
    if fmt not in ("ics", "html", "md"):
        raise ValueError("format 仅支持 ics / html / md")
    trip, itinerary, version_num = _export_content(trip_id, version)
    if fmt == "ics":
        content = _render_ics(trip, itinerary, version_num)
        media_type = "text/calendar; charset=utf-8"
    elif fmt == "html":
        content = _render_html(trip, itinerary, version_num)
        media_type = "text/html; charset=utf-8"
    else:
        content = _render_markdown(trip, itinerary, version_num)
        media_type = "text/markdown; charset=utf-8"
    safe_title = _safe_filename_part(trip["title"])
    start_date = trip["start_date"] or _today_local()
    filename = f"{start_date}_{safe_title}_行程v{version_num}.{fmt}"
    return content, media_type, filename


def amap_status() -> dict[str, Any]:
    settings = get_settings()
    out: dict[str, Any] = {"configured": bool(settings.amap_configured)}
    if settings.amap_js_key:
        out["js_key"] = settings.amap_js_key
    return out


# ---------------------------------------------------------------------------
# Chat: rule fast path → travel capability (Agent Core run_tool_loop) → fallback
# ---------------------------------------------------------------------------


def _load_thread_state(thread_id: str) -> dict[str, Any]:
    with read_conn() as conn:
        row = conn.execute("SELECT state_json FROM agent_thread WHERE id = ?", (thread_id,)).fetchone()
    if row is None:
        return {}
    state = _loads(row["state_json"], {})
    return state if isinstance(state, dict) else {}


def _save_thread_state(thread_id: str, state: dict[str, Any]) -> None:
    with write_tx() as conn:
        conn.execute(
            "UPDATE agent_thread SET state_json = ?, updated_at = ? WHERE id = ?",
            (_dumps(state), now(), thread_id),
        )


def _rule_reply(notes: list[str]) -> str:
    lines = ["已按你的要求完成调整："]
    seen: list[str] = []
    for note in notes:
        text = str(note or "").strip()
        if text and text not in seen:
            seen.append(text)
            lines.append(f"- {text}")
    if not seen:
        lines.append("- 操作已应用（详见最新行程）。")
    lines.append("")
    lines.append("本次调整已保存为新版本；可随时撤销或恢复旧版本。")
    return "\n".join(lines)


def _fallback_chat_reply(llm_available: bool, agent_error: str | None) -> str:
    if not llm_available:
        head = "当前没有可用的大模型（未配置或为离线 Mock），无法进行智能对话调整；现有行程保持不变。"
    else:
        error_text = str(agent_error or "")
        if any(token in error_text for token in ("Timeout", "timeout", "超时")):
            head = "智能对话调整暂时超时，现有行程保持不变。"
        elif any(token in error_text for token in ("429", "500", "502", "503", "504", "overload", "rate_limit")):
            head = "模型服务暂时繁忙，智能对话调整未完成，现有行程保持不变。"
        else:
            head = "智能对话调整暂时不可用，现有行程保持不变。"
    return (
        head
        + "\n\n" + RULE_EXAMPLES
        + "\n\n也可以直接告诉我更明确的地点名称、目标天数和是否允许删除/锁定。"
    )


async def chat_trip(trip_id: str, message: Any) -> dict[str, Any]:
    """行程对话调整：规则快路径 → 否则 travel 能力包 Agent（唯一 run_tool_loop）→ 无 LLM 时规则提示。

    成功时追加新的 trip_version（不覆盖旧版），回复与 user/assistant 消息存入 trip 线程。
    """
    text = str(message or "").strip()
    if not text:
        raise ValueError("请输入行程调整内容")
    if len(text) > 2000:
        raise ValueError("消息过长（最多 2000 字）")
    detail = get_trip_detail(trip_id)
    trip = detail["trip"]
    thread_id = detail["thread_id"]
    if trip["status"] == "archived":
        raise ValueError("行程已归档，无法继续调整")
    brief = trip["brief"] or {}
    source_refs = trip["source_refs"] or []
    itinerary = copy.deepcopy(detail["itinerary"]) if detail["itinerary"] is not None else None

    if itinerary is None:
        wants_plan = any(keyword in text for keyword in ("规划", "重试", "开始", "plan", "重新生成", "重新安排", "生成"))
        after_trip = trip
        if wants_plan:
            try:
                after_trip = retry_trip_plan(trip_id)["trip"]
                reply = "已重新开始规划，请稍候查看结果。"
            except ValueError as exc:
                reply = str(exc)
        else:
            reply = "当前行程还没有可用的逐日安排。请先补充候选地点/参考链接，回复「重新规划」后再做调整。"
        _persist_thread_turn(thread_id, text, reply)
        return {
            "reply": reply, "trip": after_trip, "itinerary": None, "version": 0,
            "operations": [], "notes": [reply], "change_sets": [], "thread_id": thread_id,
        }

    # 1) 规则快路径（不依赖 LLM）
    rule_ops = sanitize_operations(parse_rule_operations(text, itinerary))
    if rule_ops:
        _publish_plan_progress(trip_id, "正在应用规则调整")
        amap = get_amap_client()
        updated, notes = apply_operations(itinerary, rule_ops)
        if any(op.get("type") in REPLAN_TYPES for op in rule_ops):
            # 编辑表单后通过对话做雨天/节奏/步行上限重排时，使用最新 brief 里的多选出行方式。
            brief_modes = _brief_travel_modes(brief)
            if brief_modes:
                updated["travel_modes"] = brief_modes
                updated["travel_mode"] = brief_modes[0]
        updated = await replan_if_needed(updated, rule_ops, amap)
        append_operations(updated, rule_ops)
        reply = _rule_reply(notes)
        saved = _save_trip_version(
            trip_id, updated, reply_md=reply, message=text, model=None,
            prompt_version=RULES_PROMPT_VERSION, status="planned",
        )
        if saved is None:
            raise ValueError("行程已归档，无法调整")
        _persist_thread_turn(thread_id, text, reply)
        events.publish("trip_version_ready", data={"trip_id": trip_id, "version": saved["version"]})
        _publish_plan_progress(trip_id, "行程已更新")
        return _version_result(trip_id, thread_id, saved, reply, notes, operations=rule_ops)

    # 2) travel 能力包 Agent（唯一 run_tool_loop；无 LLM/runtime 失败则回退规则提示）
    try:
        config = get_llm_config()
        llm_available = bool(config.mock or config.configured)
    except Exception:  # noqa: BLE001
        llm_available = False
    agent_run: AgentRun | None = None
    agent_error: str | None = None
    working = copy.deepcopy(itinerary)
    if llm_available:
        _publish_plan_progress(trip_id, "正在理解你的行程调整")
        state = _load_thread_state(thread_id)
        capability = TravelCapability(amap=get_amap_client(), max_turns=8)

        async def _on_agent_event(event: dict[str, Any]) -> None:
            events.publish("trip_agent_event", data={"trip_id": trip_id, **event})

        try:
            agent_run = await capability.chat(
                working, state, text,
                on_event=_on_agent_event, brief=brief, source_refs=source_refs,
            )
        except Exception as exc:  # noqa: BLE001 - LLM 失败不 500，不丢已有版本
            agent_error = f"{type(exc).__name__}: {exc}"
            logger.warning("trip chat agent failed for %s: %s", trip_id, _short_error(agent_error))
            agent_run = None
    if agent_run is None:
        reply = _fallback_chat_reply(llm_available, agent_error)
        _persist_thread_turn(thread_id, text, reply)
        _publish_plan_progress(trip_id, "行程未变更")
        return {
            "reply": reply, "trip": _refresh_trip_dict(trip_id), "itinerary": itinerary,
            "version": int(trip["current_version"] or 0), "operations": [], "notes": [reply],
            "change_sets": [], "thread_id": thread_id,
        }

    ops = sanitize_operations(agent_run.operations)
    working = agent_run.itinerary if isinstance(agent_run.itinerary, dict) else working
    if ops:
        append_operations(working, ops)
    if agent_run.error == "context_budget" and not ops and not agent_run.tools:
        reply = agent_run.reply or "上下文内容过长，已超出当前模型的上下文预算。请开启新对话后重试。"
        _save_thread_state(thread_id, agent_run.state)
        _persist_thread_turn(thread_id, text, reply)
        _publish_plan_progress(trip_id, "行程未变更")
        return {
            "reply": reply, "trip": _refresh_trip_dict(trip_id), "itinerary": itinerary,
            "version": int(trip["current_version"] or 0), "operations": [], "notes": [reply],
            "change_sets": [], "thread_id": thread_id,
        }
    reply = (agent_run.reply or "").strip() or "已完成本次行程调整。"
    saved = _save_trip_version(
        trip_id, working, reply_md=reply, message=text, model=agent_run.model,
        prompt_version=PROMPT_VERSION, status="planned",
    )
    if saved is None:
        raise ValueError("行程已归档，无法调整")
    _save_thread_state(thread_id, agent_run.state)
    _persist_thread_turn(thread_id, text, reply)
    events.publish("trip_version_ready", data={"trip_id": trip_id, "version": saved["version"]})
    _publish_plan_progress(trip_id, "行程已更新")
    return _version_result(trip_id, thread_id, saved, reply, agent_run.notes, operations=ops)
