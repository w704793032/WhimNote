"""travel 能力包：StayOrRun TravelAgent 的 9 工具 schema / 提示词 / task_context / dispatch。

不保留独立 LLM 循环：bootstrap/chat 统一调用 agent.runtime.run_tool_loop（唯一循环），
LLM 调用走共享 llm.chat_tools；若 runtime 尚不存在（开发期）则本地只做同形状的最小循环兜底。
"""
from __future__ import annotations

import copy
import inspect
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from uuid import uuid4

from ..prompts import load_prompt
from ..settings_service import get_llm_config
from .amap import AmapClient, get_amap_client
from .engine import (
    REPLAN_TYPES,
    agent_failure_notice,
    append_operations,
    apply_operations,
    find_place,
    parse_rule_operations,
    replan_if_needed,
    sanitize_operations,
    trip_create_from_itinerary,
)
from .planner import build_itinerary
from .schemas import PlaceInput, TripCreate
from .web_search import web_search as web_search_tool

logger = logging.getLogger("whimnote.travel.capability")

PROMPT_VERSION = "travel-agent-v1"
TASK_NAME = "travel_agent"
MAX_TURNS = 8  # 旅行调整可能同时含移动/锁定/步行上限等多个操作；8 轮避免中途截断

PlanBuilder = Callable[[TripCreate], Awaitable[dict[str, Any]]]
AgentEventCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


@dataclass
class AgentRun:
    state: dict[str, Any]
    itinerary: dict[str, Any]
    reply: str
    notes: list[str]
    operations: list[dict[str, Any]]
    tools: list[str]
    events: list[dict[str, Any]] = field(default_factory=list)
    model: str | None = None
    error: str | None = None


async def _call_callback(callback: Any, event: dict[str, Any]) -> None:
    if not callable(callback):
        return
    try:
        result = callback(event)
        if inspect.isawaitable(result):
            await result
    except Exception:  # noqa: BLE001 - 进度回调不能打断工具循环
        logger.debug("travel on_event 回调异常（已忽略）", exc_info=True)


def _normalize_loop_event(event_type: str, data: dict[str, Any] | None) -> dict[str, Any]:
    """把 runtime 的 (event_type, data) 规整为 trip_agent_event 兼容的统一事件 dict。"""
    payload = dict(data or {})
    name = str(payload.get("name") or payload.get("tool_name") or "")
    if event_type == "tool_call":
        args = payload.get("arguments")
        return {
            "type": "tool_call",
            "turn": payload.get("turn"),
            "tool_name": name,
            "name": name,
            "arguments": args if isinstance(args, dict) else {},
            "summary": f"调用工具 {name}" if name else "调用工具",
        }
    if event_type == "tool_result":
        error = payload.get("error")
        ok = bool(payload.get("ok", True)) and not error
        return {
            "type": "tool_result",
            "turn": payload.get("turn"),
            "tool_name": name,
            "name": name,
            "ok": ok,
            "error": error,
            "summary": (f"工具 {name} 失败：{error}" if error else f"工具 {name} 已完成"),
        }
    if event_type == "assistant_tool_calls":
        calls = payload.get("calls") if isinstance(payload.get("calls"), list) else []
        names = [str(call.get("name") or "") for call in calls if isinstance(call, dict)]
        return {
            "type": "assistant_tool_calls",
            "turn": payload.get("turn"),
            "tool_names": [n for n in names if n],
            "summary": "准备调用工具：" + "、".join(n for n in names if n) if names else "准备调用工具",
        }
    if event_type == "final":
        content = str(payload.get("content") or "")
        return {"type": "final", "turn": payload.get("turn"), "content": content[:500], "summary": "已生成回复"}
    if event_type == "max_turns":
        return {"type": "max_turns", "turn": payload.get("turns"), "summary": "达到工具调用上限，已先停在当前结果"}
    if event_type == "context_budget":
        return {"type": "context_budget", "turn": payload.get("turns"), "summary": "上下文超出预算"}
    return {"type": event_type, **payload}


async def local_tool_loop(
    messages: list[dict[str, Any]],
    tools: list[Any],
    dispatch: Any,
    *,
    max_turns: int = MAX_TURNS,
    on_event: AgentEventCallback | None = None,
    task: str = TASK_NAME,
    prompt_version: str = PROMPT_VERSION,
    tier: str = "strong",
) -> dict[str, Any]:
    """runtime 尚不可用时的同形状最小循环；仍只调用共享 llm.chat_tools，不另建 LLM 栈。"""
    from .. import llm

    history: list[dict[str, Any]] = [dict(msg) for msg in messages or [] if isinstance(msg, dict)]
    tool_log: list[dict[str, Any]] = []
    turns = 0
    final_text = ""
    error: str | None = None
    model: str | None = None
    limit = max(1, int(max_turns or MAX_TURNS))
    while turns < limit:
        turns += 1
        response = await llm.chat_tools(
            history, tools, task=task, prompt_version=prompt_version, tier=tier
        )
        model = str(response.get("model") or model or "")
        content = str(response.get("content") or "")
        raw_calls = response.get("tool_calls") or []
        calls: list[dict[str, Any]] = []
        serialized_calls: list[dict[str, Any]] = []
        if isinstance(raw_calls, list):
            for index, raw_call in enumerate(raw_calls):
                if not isinstance(raw_call, dict):
                    continue
                cid = str(raw_call.get("id") or f"call_{turns}_{index}")
                cname = str(raw_call.get("name") or "")
                cargs = raw_call.get("arguments") if isinstance(raw_call.get("arguments"), dict) else {}
                calls.append({"id": cid, "name": cname, "arguments": cargs})
                serialized_calls.append({
                    "id": cid,
                    "type": "function",
                    "function": {"name": cname, "arguments": json.dumps(cargs, ensure_ascii=False)},
                })
        assistant_msg: dict[str, Any] = {"role": "assistant", "content": content}
        if serialized_calls:
            assistant_msg["tool_calls"] = serialized_calls
        history.append(assistant_msg)
        if not calls:
            final_text = content
            await _call_callback(on_event, _normalize_loop_event("final", {"content": content, "turn": turns}))
            break
        await _call_callback(on_event, _normalize_loop_event("assistant_tool_calls", {
            "turn": turns,
            "calls": [{"id": c["id"], "name": c["name"], "arguments": c["arguments"]} for c in calls],
        }))
        for call in calls:
            await _call_callback(on_event, _normalize_loop_event("tool_call", {
                "id": call["id"], "name": call["name"], "arguments": call["arguments"], "turn": turns,
            }))
            try:
                raw_result = dispatch(call["name"], call["arguments"])
                if inspect.isawaitable(raw_result):
                    raw_result = await raw_result
                result = raw_result if isinstance(raw_result, dict) else {"result": raw_result}
            except Exception as exc:  # noqa: BLE001 - 工具失败回填给模型
                result = {"ok": False, "error": f"工具执行失败：{type(exc).__name__}: {exc}"}
            tool_log.append({"id": call["id"], "name": call["name"], "arguments": call["arguments"], "result": result})
            history.append({
                "role": "tool",
                "tool_call_id": call["id"],
                "name": call["name"],
                "content": json.dumps(result, ensure_ascii=False, default=str),
            })
            ok_flag = bool(result.get("ok", True)) and not result.get("error")
            await _call_callback(on_event, _normalize_loop_event("tool_result", {
                "id": call["id"], "name": call["name"], "ok": ok_flag, "turn": turns,
                "error": result.get("error"),
            }))
    else:
        error = "max_turns"
        final_text = "已完成部分查询或操作，但本轮工具调用达到上限。请继续告诉我需要调整的地点或条件。"
        await _call_callback(on_event, _normalize_loop_event("max_turns", {"turns": turns, "limit": limit}))
    result_dict: dict[str, Any] = {
        "messages": history,
        "final_text": final_text,
        "turns": turns,
        "tool_calls": tool_log,
        "model": model,
    }
    if error:
        result_dict["error"] = error
    return result_dict


async def run_loop(
    messages: list[dict[str, Any]],
    tools: list[Any],
    dispatch: Any,
    *,
    max_turns: int = MAX_TURNS,
    on_event: AgentEventCallback | None = None,
    task: str = TASK_NAME,
    prompt_version: str = PROMPT_VERSION,
    tier: str = "strong",
) -> dict[str, Any]:
    """优先使用 Agent Core 唯一循环 run_tool_loop；不可用时退回同形状 local_tool_loop。"""
    try:
        from ..agent.runtime import run_tool_loop as runtime_loop
    except Exception:  # noqa: BLE001 - 开发期 runtime 文件缺失
        runtime_loop = None
    if runtime_loop is None:
        return await local_tool_loop(
            messages, tools, dispatch, max_turns=max_turns, on_event=on_event,
            task=task, prompt_version=prompt_version, tier=tier,
        )

    async def _adapter(event_type: str, data: dict[str, Any]) -> None:
        await _call_callback(on_event, _normalize_loop_event(event_type, data))

    return await runtime_loop(
        messages, tools, dispatch, task=task, prompt_version=prompt_version,
        max_turns=max_turns, tier=tier, on_event=_adapter,
    )


class TravelCapability:
    """行程 scope 的能力包：只含工具定义、提示词、任务上下文与 dispatch。"""

    max_turns = MAX_TURNS

    def __init__(
        self,
        settings: Any = None,
        amap: AmapClient | None = None,
        plan_builder: PlanBuilder | None = None,
        max_turns: int | None = None,
    ):
        self.settings = settings
        self.max_turns = max(1, min(int(max_turns or MAX_TURNS), 24))
        self.amap = amap if amap is not None else get_amap_client()
        self.plan_builder: PlanBuilder = plan_builder or self._default_plan_builder
        self.operation_applier = apply_operations
        self.replan = lambda itinerary, operations: replan_if_needed(itinerary, operations, self.amap)

    async def _default_plan_builder(self, trip: TripCreate) -> dict[str, Any]:
        return await build_itinerary(trip, self.amap)

    @property
    def configured(self) -> bool:
        try:
            config = get_llm_config()
        except Exception:  # noqa: BLE001 - 测试/未初始化 DB 时按未配置处理
            return False
        return bool(config.mock or config.configured)

    @property
    def tool_names(self) -> list[str]:
        return [schema["function"]["name"] for schema in self.tool_schemas]

    @property
    def tool_schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "plan_itinerary",
                    "description": "根据当前任务槽位中的候选地点生成完整行程。仅在首次规划、用户明确要求重新规划/整体重排，或核心条件发生变化时调用；局部移动、锁定、删除、节奏和雨天调整使用 update_itinerary。reason 仅用于记录原因，不会新增、恢复或替换候选地点；新增、恢复或替换地点必须先调用 upsert_place。调用后应根据工具结果用 Markdown 汇报行程和主要理由。",
                    "parameters": {
                        "type": "object",
                        "properties": {"reason": {"type": "string", "description": "规划原因或用户最新要求"}},
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_current_itinerary",
                    "description": "读取当前任务的完整结构化状态。用户询问当前安排、地点是否已排入、版本、天气或路线前，优先使用此工具核对最新状态；工具结果是当前行程的事实来源。",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "update_itinerary",
                    "description": "应用用户明确提出的局部行程调整。move 只能把已经排入某一天的地点移动到另一日，不能用来新增未排入的地点；lock/unlock 只改变保留偏好；set_pace、set_max_walking_km 和 rain_replan 修改对应规划条件；remove 会从整个候选池永久删除地点，只能在用户明确要求删除该地点时使用，绝不能用来消除某一天的重复项。地点缺失、替换或恢复请使用 upsert_place。执行后必须以工具结果为准，不要只在文本中声称修改成功。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "operations": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "type": {"type": "string", "enum": ["move", "remove", "lock", "unlock", "set_pace", "rain_replan", "set_max_walking_km", "ease_day"], "description": "要执行的局部操作；删除仅限用户明确要求删除地点"},
                                        "target": {"type": "string", "description": "操作涉及的当前候选地点名称；全局设置可留空"},
                                        "day": {"type": "integer", "minimum": 1, "maximum": 14, "description": "move/ease_day 的目标天数，必须是已有行程天数"},
                                        "pace": {"type": "string", "enum": ["comfortable", "balanced", "special_forces"], "description": "set_pace 使用的节奏"},
                                        "value": {"type": ["number", "string", "null"], "description": "set_max_walking_km 或 rain_replan 的值"},
                                    },
                                    "required": ["type"],
                                },
                            }
                        },
                        "required": ["operations"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "upsert_place",
                    "description": "把已确认的地点新增到候选池，或用 replace_target 替换/恢复原有地点，并立即重新计算结构化行程。用户要求选择、更换、恢复餐厅/景点，或高德搜索得到新 POI 时使用；必须提供真实地址和经纬度，不能凭空编造，也不能只在文本中描述新地点。若地点来自高德搜索，应优先保留其自动分类、室内属性和原餐饮时段。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "replace_target": {"type": "string", "description": "要替换的原候选地点名称；新增时留空"},
                            "name": {"type": "string", "description": "已确认的新地点名称"},
                            "type": {"type": "string", "enum": ["hotel", "attraction", "restaurant", "shopping", "indoor", "other"], "description": "地点类型；优先采用高德自动分类"},
                            "address": {"type": "string", "description": "高德返回的完整地址"},
                            "longitude": {"type": "number", "description": "高德经度"},
                            "latitude": {"type": "number", "description": "高德纬度"},
                            "duration_minutes": {"type": "integer", "minimum": 15, "maximum": 720, "description": "预计停留分钟数"},
                            "priority": {"type": "integer", "minimum": 1, "maximum": 5, "description": "用户偏好优先级"},
                            "indoor": {"type": "boolean", "description": "是否室内"},
                            "opening_hours": {"type": "string", "description": "已知营业或开放时间"},
                            "locked": {"type": "boolean", "description": "是否锁定该地点"},
                            "meal_slot": {"type": "string", "enum": ["lunch", "dinner"], "description": "餐厅的用餐时段；替换午餐/晚餐占位地点时应保持原时段"},
                        },
                        "required": ["name", "type", "address", "longitude", "latitude"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "amap_search_places",
                    "description": "使用高德 POI 搜索用户提到、想替换或想了解的地点，返回名称、地址、经纬度和自动分类。候选已有完整地址和坐标时不要重复搜索；搜索结果只能作为候选，采用前必须用 upsert_place 写入任务槽位。高德未配置时会返回错误，不要编造。",
                    "parameters": {
                        "type": "object",
                        "properties": {"keyword": {"type": "string", "description": "用户要搜索的地点或关键词"}, "city": {"type": "string", "description": "可选城市范围"}},
                        "required": ["keyword"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "amap_geocode",
                    "description": "将用户提供但缺少坐标的地址转换为高德经纬度。只用于定位核实，不负责判断用户是否选择该地点；结果仍需结合任务需求决定是否用 upsert_place 写入。",
                    "parameters": {
                        "type": "object",
                        "properties": {"address": {"type": "string", "description": "待定位的地址"}, "city": {"type": "string", "description": "可选城市范围"}},
                        "required": ["address"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "amap_weather",
                    "description": "查询指定城市的高德天气预报，用于回答天气问题或判断室内外活动适配。返回范围受高德预报窗口限制；如果没有覆盖用户日期，必须明确说明天气待确认，不能用其他日期冒充。",
                    "parameters": {"type": "object", "properties": {"city": {"type": "string", "description": "需要查询天气的城市"}}, "required": ["city"]},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "amap_route",
                    "description": "查询两个真实坐标之间的高德路线、距离和预计时间，用于回答路线问题或规划行程。origin 和 destination 必须使用“经度,纬度”格式；缺少坐标时先用高德搜索/地理编码，不要编造路线。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "mode": {"type": "string", "enum": ["walking", "driving", "bicycling", "transit"], "description": "出行方式"},
                            "origin": {"type": "string", "description": "起点，经度,纬度"},
                            "destination": {"type": "string", "description": "终点，经度,纬度"},
                            "city": {"type": "string", "description": "公交等路线模式可选城市"},
                        },
                        "required": ["mode", "origin", "destination"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "搜索公开网页信息，用于回答景点开放提示、临时公告、餐厅近期信息或一般旅行问题。网页结果可能过期或不完整，只能作为参考；地点位置和路线以高德为准，回答时应说明不确定性，不能把搜索摘要当作已验证事实。",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string", "description": "要搜索的旅行问题或公开信息"}, "num_results": {"type": "integer", "minimum": 1, "maximum": 8, "description": "最多返回 8 条"}},
                        "required": ["query"],
                    },
                },
            },
        ]

    @staticmethod
    def _compact_place(place: dict[str, Any]) -> dict[str, Any]:
        return {
            key: place.get(key)
            for key in (
                "name", "type", "address", "longitude", "latitude", "duration_minutes",
                "priority", "indoor", "opening_hours", "locked", "meal_slot",
            )
            if place.get(key) is not None
        }

    @classmethod
    def _task_context(
        cls,
        itinerary: dict[str, Any],
        *,
        brief: dict[str, Any] | None = None,
        source_refs: list[Any] | None = None,
    ) -> dict[str, Any]:
        """Build the single dynamic context slot appended to the system prompt."""
        brief = brief or {}
        current_days = []
        for day in itinerary.get("day_plans") or []:
            current_days.append({
                "day": day.get("day"),
                "date": day.get("date"),
                "weather": day.get("weather") or {},
                "items": [
                    {
                        key: item.get(key)
                        for key in ("place_name", "place_type", "start_time", "end_time", "note", "locked", "weather_fit", "travel_mode_from_previous")
                        if item.get(key) is not None
                    }
                    for item in day.get("items") or []
                ],
                "warnings": day.get("warnings") or [],
            })
        refs: list[Any] = []
        for ref in source_refs or []:
            if isinstance(ref, dict):
                refs.append({
                    key: ref.get(key)
                    for key in ("type", "kind", "title", "url", "label", "source_url", "source_title", "value")
                    if ref.get(key) is not None
                })
            elif isinstance(ref, str):
                refs.append({"url": ref})
        travel_modes = cls._effective_travel_modes(itinerary, brief)
        return {
            "origin": itinerary.get("origin") or brief.get("destination") or "",
            "destination": itinerary.get("destination") or brief.get("destination") or itinerary.get("origin") or "",
            "departure_city": itinerary.get("departure_city") or brief.get("departure_city") or "",
            "origin_location": itinerary.get("origin_location"),
            "start_date": itinerary.get("start_date") or brief.get("start_date"),
            "days": itinerary.get("days") or brief.get("days"),
            "start_time": itinerary.get("start_time", brief.get("start_time", "09:00")),
            "end_time": itinerary.get("end_time", brief.get("end_time", "21:00")),
            "day_windows": itinerary.get("day_windows") or brief.get("day_windows") or {},
            "pace": itinerary.get("pace") or brief.get("pace"),
            "travel_mode": travel_modes[0],
            "travel_modes": travel_modes,
            "max_walking_km": itinerary.get("max_walking_km", brief.get("max_walking_km")),
            "preferences": itinerary.get("preferences") or brief.get("preferences") or [],
            "constraints": itinerary.get("constraints") or brief.get("constraints") or [],
            "travelers": itinerary.get("travelers") or brief.get("travelers") or [],
            "budget": itinerary.get("budget") if itinerary.get("budget") is not None else brief.get("budget"),
            "lodging_area": itinerary.get("lodging_area") or brief.get("lodging_area") or "",
            "notes": itinerary.get("notes") or brief.get("notes") or "",
            "version": itinerary.get("version", 1),
            "candidate_places": [cls._compact_place(place) for place in itinerary.get("places") or []],
            "initial_candidate_places": [
                cls._compact_place(place) for place in (itinerary.get("initial_places") or itinerary.get("places") or [])
            ],
            "current_day_plans": current_days,
            "source_refs_unverified": refs[:12],
        }

    def _system_prompt(
        self,
        itinerary: dict[str, Any],
        *,
        brief: dict[str, Any] | None = None,
        source_refs: list[Any] | None = None,
    ) -> str:
        base = load_prompt("travel_agent_system").rstrip()
        task_context = json.dumps(
            self._task_context(itinerary, brief=brief, source_refs=source_refs),
            ensure_ascii=False, separators=(",", ":"), default=str,
        )
        return base + "\n\n<task_context>\n" + task_context + "\n</task_context>"

    def initial_prompt(
        self,
        itinerary: dict[str, Any],
        *,
        brief: dict[str, Any] | None = None,
        source_refs: list[Any] | None = None,
    ) -> str:
        brief = brief or {}
        pace_labels = {"comfortable": "舒适", "balanced": "均衡", "special_forces": "特种兵"}
        mode_labels = {"walking": "步行", "driving": "驾车", "bicycling": "骑行", "transit": "公交"}
        origin = itinerary.get("origin") or brief.get("destination") or "未提供主要活动城市"
        departure = itinerary.get("departure_city") or brief.get("departure_city") or ""
        places = "、".join(str(place.get("name", "")) for place in itinerary.get("places", [])) or "暂无候选地点"
        day_windows = itinerary.get("day_windows") or brief.get("day_windows") or {}
        travel_modes = self._effective_travel_modes(itinerary, brief)
        mode_text = " + ".join(mode_labels.get(mode, str(mode)) for mode in travel_modes)
        mode_note = "（已选方式可组合：短距离步行由规划器优先，其余按所选方式选最快）" if len(travel_modes) > 1 else ""
        head = (
            f"请为以下行程生成完整规划：主要活动城市为{origin}"
            + (f"（从{departure}出发）" if departure else "")
            + f"，{itinerary.get('start_date')}开始，持续{itinerary.get('days')}天，"
            f"{pace_labels.get(itinerary.get('pace'), itinerary.get('pace'))}强度，"
            f"{mode_text}出行{mode_note}，"
            f"每天可安排 {itinerary.get('start_time', '09:00')}–{itinerary.get('end_time', '21:00')}。"
        )
        if day_windows:
            head += f"按天时间窗：{json.dumps(day_windows, ensure_ascii=False, default=str)}。"
        lines = [head, f"候选地点：{places}。"]
        if itinerary.get("places"):
            lines.append(
                "请先使用已有地点详情，按需调用高德天气、路线或网页搜索，已有地址和坐标无需重复搜索；"
                "然后必须调用 plan_itinerary 生成完整行程，并用 Markdown 汇报规划结果与关键取舍。"
            )
        else:
            lines.append(
                "当前没有候选地点。若高德可用，请根据 task_context 中的偏好、住宿区域和备注，用 amap_search_places 搜索并核实候选地点，"
                "再用 upsert_place 写入真实地点（不得编造坐标）；若高德未配置或搜索失败，不要编造地点，直接说明需要用户提供候选地点。"
                "有真实候选地点后必须调用 plan_itinerary 生成完整行程。"
            )
        if source_refs:
            lines.append("task_context.source_refs_unverified 中的链接只是用户参考线索（未核实），不得当作已验证事实。")
        return "".join(lines)

    def new_state(
        self,
        itinerary: dict[str, Any],
        *,
        brief: dict[str, Any] | None = None,
        source_refs: list[Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "messages": [{"role": "system", "content": self._system_prompt(itinerary, brief=brief, source_refs=source_refs)}],
            "turns": 0,
            "last_tools": [],
            "last_reply": "",
            "status": "active",
        }

    @staticmethod
    def _compact_itinerary(itinerary: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": itinerary.get("id"),
            "origin": itinerary.get("origin", ""),
            "destination": itinerary.get("destination") or itinerary.get("origin", ""),
            "departure_city": itinerary.get("departure_city") or "",
            "start_date": itinerary.get("start_date"),
            "days": itinerary.get("days"),
            "start_time": itinerary.get("start_time", "09:00"),
            "end_time": itinerary.get("end_time", "21:00"),
            "day_windows": itinerary.get("day_windows") or {},
            "pace": itinerary.get("pace"),
            "travel_mode": itinerary.get("travel_mode"),
            "travel_modes": itinerary.get("travel_modes") or [],
            "max_walking_km": itinerary.get("max_walking_km"),
            "preferences": itinerary.get("preferences") or [],
            "constraints": itinerary.get("constraints") or [],
            "version": itinerary.get("version", 1),
            "optimization": itinerary.get("optimization", {}),
            "places": [
                {key: place.get(key) for key in ("name", "type", "address", "longitude", "latitude", "opening_hours", "locked", "indoor", "meal_slot")}
                for place in itinerary.get("places", [])
            ],
            "day_plans": [
                {
                    "day": day.get("day"),
                    "date": day.get("date"),
                    "weather": day.get("weather", {}),
                    "items": [
                        {key: item.get(key) for key in ("place_name", "place_type", "start_time", "end_time", "note", "locked", "travel_mode_from_previous")}
                        for item in day.get("items", [])
                    ],
                    "warnings": day.get("warnings", []),
                }
                for day in itinerary.get("day_plans", [])
            ],
        }

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, default=str)

    @staticmethod
    def _is_replan_request(message: str, session: dict[str, Any] | None = None) -> bool:
        """Return whether a chat message explicitly asks for a new plan."""
        normalized = (message or "").strip().lower()
        keywords = (
            "重新规划", "重新安排", "重新生成", "重排", "换一套", "从头规划",
            "replan", "re-plan", "plan again", "start over",
        )
        if any(keyword in normalized for keyword in keywords):
            return True
        repair_keywords = ("为什么只有", "为什么就", "怎么只有", "少了", "漏了", "没有安排", "没排上", "排漏")
        if any(keyword in normalized for keyword in repair_keywords):
            return True
        change_keywords = (
            "修改", "调整", "改成", "改为", "换成", "更换", "替换", "增加", "添加",
            "恢复", "移到", "移动", "安排到", "帮我选", "采用", "优先安排",
            "太满", "太赶", "太累", "走路", "下雨", "锁定", "解锁", "删除", "删掉", "去掉",
        )
        if any(keyword in normalized for keyword in change_keywords):
            return True
        confirmation = normalized.startswith(("确认", "可以", "好的", "好，", "就按", "同意", "没问题"))
        if confirmation and session:
            previous = next(
                (str(item.get("content") or "") for item in reversed(session.get("messages") or []) if item.get("role") == "assistant"),
                "",
            )
            return any(keyword in previous for keyword in ("重新规划", "重新安排", "调整", "修改", "恢复", "替换", "更换", "采用"))
        return False

    @staticmethod
    def _is_candidate_delete_request(message: str) -> bool:
        normalized = (message or "").strip().lower()
        if any(phrase in normalized for phrase in ("不要删除", "不要删", "别删除", "别删", "保留")):
            return False
        if normalized.startswith(("为什么", "怎么")) and any(word in normalized for word in ("删除", "删掉", "移除")):
            return False
        return any(keyword in normalized for keyword in ("删除", "删掉", "移除", "去掉", "不去了", "取消这个地点", "remove", "delete"))

    @staticmethod
    def _brief_travel_modes(brief: dict[str, Any] | None) -> list[str]:
        """读取当前 brief 里最新的出行方式（多选优先；旧数据退回单值）。"""
        brief = brief or {}
        raw = [str(mode).strip() for mode in (brief.get("travel_modes") or []) if str(mode).strip()]
        if not raw:
            single = str(brief.get("travel_mode") or "").strip()
            raw = [single] if single else []
        return list(dict.fromkeys(mode for mode in raw if mode in ("walking", "driving", "bicycling", "transit")))

    @classmethod
    def _effective_travel_modes(cls, itinerary: dict[str, Any], brief: dict[str, Any] | None = None) -> list[str]:
        """提示词/上下文/重排共用的出行方式：最新 brief 优先，旧数据退回行程本身。"""
        modes = cls._brief_travel_modes(brief)
        if modes:
            return modes
        modes = cls._brief_travel_modes(itinerary)
        return modes or ["transit"]

    @classmethod
    def _trip_from_itinerary(cls, itinerary: dict[str, Any], brief: dict[str, Any] | None = None) -> TripCreate:
        trip = trip_create_from_itinerary(itinerary)
        modes = cls._brief_travel_modes(brief)
        if modes:
            # brief 是规划条件来源：编辑表单后即使对话重排，也按最新多选组合计算。
            trip = trip.model_copy(update={"travel_modes": modes, "travel_mode": modes[0]})
        return trip

    @classmethod
    def _apply_brief_modes(cls, itinerary: dict[str, Any], brief: dict[str, Any] | None = None) -> dict[str, Any]:
        modes = cls._brief_travel_modes(brief)
        if modes:
            itinerary["travel_modes"] = modes
            itinerary["travel_mode"] = modes[0]
        return itinerary

    async def _execute_tool(
        self,
        name: str,
        args: dict[str, Any],
        itinerary: dict[str, Any],
        *,
        allow_replan: bool = True,
        allow_candidate_delete: bool = False,
        brief: dict[str, Any] | None = None,
    ) -> tuple[str, list[str], list[dict[str, Any]]]:
        """执行一个工具；itinerary 原地更新；返回 (JSON 结果字符串, notes, operations)。"""
        if name == "get_current_itinerary":
            return self._json(self._compact_itinerary(itinerary)), [], []
        if name == "plan_itinerary":
            if not allow_replan:
                return self._json({"error": "当前消息未明确要求重新规划，不能替换现有行程。"}), [], []
            fresh = await self.plan_builder(self._trip_from_itinerary(itinerary, brief))
            preserved = {
                key: itinerary.get(key)
                for key in ("id", "created_at", "version", "operations", "initial_places", "agent_session")
            }
            itinerary.update(fresh)
            for key, value in preserved.items():
                if value is not None:
                    itinerary[key] = value
            summary = {
                "version": itinerary.get("version", 1),
                "optimization": itinerary.get("optimization", {}),
                "candidate_names": [place.get("name") for place in itinerary.get("places", [])],
                "days": [
                    {
                        "day": day.get("day"),
                        "date": day.get("date"),
                        "weather": {key: (day.get("weather") or {}).get(key) for key in ("label", "temperature", "rain_probability", "fit", "weather_status")},
                        "items": [
                            {key: item.get(key) for key in ("place_name", "place_type", "start_time", "end_time", "travel_minutes_from_previous", "distance_km_from_previous", "note")}
                            for item in day.get("items", [])
                        ],
                        "warnings": day.get("warnings", []),
                    }
                    for day in itinerary.get("day_plans", [])
                ],
            }
            return self._json(summary), ["已调用规划工具重新计算行程"], []
        if name == "update_itinerary":
            raw_operations = args.get("operations") or []
            if not isinstance(raw_operations, list):
                raw_operations = []
            operations: list[dict[str, Any]] = []
            rejected_notes: list[str] = []
            allowed = {"move", "remove", "lock", "unlock", "set_pace", "rain_replan", "set_max_walking_km", "ease_day"}
            for operation in sanitize_operations(raw_operations):
                if operation["type"] not in allowed:
                    continue
                if operation["type"] == "remove" and not allow_candidate_delete:
                    rejected_notes.append(f"未删除“{operation.get('target')}”：用户没有明确要求从候选地点中删除")
                    continue
                operations.append(operation)
            if operations:
                updated, notes = self.operation_applier(itinerary, operations)
                if any(op.get("type") in REPLAN_TYPES for op in operations):
                    updated = self._apply_brief_modes(updated, brief)
                updated = await self.replan(updated, operations)
            else:
                updated, notes = itinerary, []
            notes = [*rejected_notes, *notes]
            if updated is itinerary:
                updated = dict(updated)
            itinerary.clear()
            itinerary.update(updated)
            return self._json({"notes": notes, "itinerary": self._compact_itinerary(itinerary)}), notes, operations
        if name == "upsert_place":
            replace_target = str(args.get("replace_target") or "").strip()
            places = [dict(place) for place in itinerary.get("places", [])]
            replace_index = next(
                (index for index, place in enumerate(places) if replace_target and place.get("name") == replace_target),
                None,
            )
            if replace_index is None:
                replace_index = next((index for index, place in enumerate(places) if place.get("name") == args.get("name")), None)
            base = places[replace_index] if replace_index is not None else {}
            defaults = {
                "duration_minutes": 75 if args.get("type") == "restaurant" else 90,
                "priority": 3,
                "indoor": args.get("type") in {"hotel", "restaurant", "indoor", "shopping"},
                "opening_hours": "",
                "locked": False,
                "meal_slot": "lunch" if "午餐" in replace_target or "午饭" in replace_target else "dinner" if "晚餐" in replace_target or "晚饭" in replace_target else None,
            }
            place_payload = {**defaults, **base, **{key: value for key, value in args.items() if key != "replace_target" and value is not None}}
            if not place_payload.get("meal_slot"):
                if "午餐" in replace_target or "午饭" in replace_target:
                    place_payload["meal_slot"] = "lunch"
                elif "晚餐" in replace_target or "晚饭" in replace_target:
                    place_payload["meal_slot"] = "dinner"
            place = PlaceInput.model_validate(place_payload).model_dump(mode="json")
            if replace_index is None:
                places.append(place)
                note = f"已新增候选地点“{place['name']}”"
            else:
                old_name = str(places[replace_index].get("name") or replace_target)
                places[replace_index] = place
                note = f"已将“{old_name}”替换为“{place['name']}”"
            itinerary["places"] = places
            fresh = await self.plan_builder(self._trip_from_itinerary(itinerary))
            preserved = {
                key: itinerary.get(key)
                for key in ("id", "created_at", "version", "operations", "initial_places", "agent_session")
            }
            itinerary.update(fresh)
            for key, value in preserved.items():
                if value is not None:
                    itinerary[key] = value
            operation = {"type": "upsert_place", "target": place["name"], "value": {"replace_target": replace_target, "place": place}}
            schedule = [
                {
                    "day": day.get("day"),
                    "items": [
                        {key: item.get(key) for key in ("place_name", "start_time", "end_time")}
                        for item in day.get("items", [])
                    ],
                }
                for day in itinerary.get("day_plans", [])
            ]
            result = {"note": note, "place": place, "candidate_names": [item.get("name") for item in itinerary.get("places", [])], "days": schedule}
            return self._json(result), [note, "已重新计算行程"], [operation]
        if name in {"amap_search_places", "amap_geocode", "amap_weather", "amap_route"} and not self.amap.configured:
            raise RuntimeError("高德未配置（AMAP_WEB_SERVICE_KEY 为空），无法使用该工具；请仅使用已有候选地点并说明估算/不可用")
        if name == "amap_search_places":
            results = await self.amap.search_places(str(args.get("keyword", "")), str(args.get("city", "")))
            return self._json({"suggestions": results}), [], []
        if name == "amap_geocode":
            result = await self.amap.geocode(str(args.get("address", "")), str(args.get("city", "")))
            return self._json({key: result.get(key) for key in ("address", "longitude", "latitude")}), [], []
        if name == "amap_weather":
            result = await self.amap.weather(str(args.get("city", "")))
            casts = []
            for cast in (result.get("casts") or [])[:4]:
                casts.append({key: cast.get(key) for key in ("date", "week", "dayweather", "nightweather", "daytemp", "nighttemp")})
            return self._json({"city": result.get("city", args.get("city", "")), "casts": casts}), [], []
        if name == "amap_route":
            def parse_location(value: Any) -> tuple[float, float]:
                if isinstance(value, (list, tuple)) and len(value) == 2:
                    return float(value[0]), float(value[1])
                parts = str(value).split(",")
                if len(parts) != 2:
                    raise ValueError("坐标格式应为经度,纬度")
                return float(parts[0]), float(parts[1])

            result = await self.amap.route(
                str(args.get("mode", "walking")),
                parse_location(args.get("origin")),
                parse_location(args.get("destination")),
                str(args.get("city", "")),
            )
            return self._json({key: result.get(key) for key in ("minutes", "distance_km", "estimated")}), [], []
        if name == "web_search":
            try:
                result = await web_search_tool(str(args.get("query", "")), int(args.get("num_results", 5)))
            except Exception as exc:  # noqa: BLE001 - 搜索失败即说明不可用
                result = {"engine": "none", "query": str(args.get("query", "")), "results": [], "error": f"网页搜索暂时不可用：{exc}"}
            return self._json(result), [], []
        return self._json({"error": f"未知工具: {name}"}), [], []

    async def _run(
        self,
        state: dict[str, Any],
        itinerary: dict[str, Any],
        user_message: str,
        *,
        allow_replan: bool = True,
        on_event: AgentEventCallback | None = None,
        require_explanation: bool = False,
        brief: dict[str, Any] | None = None,
        source_refs: list[Any] | None = None,
    ) -> AgentRun:
        working_state = copy.deepcopy(state) if state else {}
        messages: list[dict[str, Any]] = list(working_state.get("messages") or [])
        system_message = {"role": "system", "content": self._system_prompt(itinerary, brief=brief, source_refs=source_refs)}
        if messages and messages[0].get("role") == "system":
            messages[0] = system_message
        else:
            messages.insert(0, system_message)
        messages.append({"role": "user", "content": user_message})

        events: list[dict[str, Any]] = []
        notes: list[str] = []
        operations: list[dict[str, Any]] = []
        used_tools: list[str] = []

        async def emit(event: dict[str, Any]) -> None:
            events.append(event)
            await _call_callback(on_event, event)

        async def dispatch(name: str, args: Any) -> dict[str, Any]:
            if not isinstance(args, dict):
                args = {}
            used_tools.append(name)
            try:
                result_text, tool_notes, tool_operations = await self._execute_tool(
                    name, args, itinerary,
                    allow_replan=allow_replan,
                    allow_candidate_delete=self._is_candidate_delete_request(user_message),
                    brief=brief,
                )
            except Exception as exc:  # noqa: BLE001 - 工具失败喂回模型
                logger.info("travel tool %s failed: %s", name, exc)
                return {"ok": False, "error": f"工具执行失败：{type(exc).__name__}: {exc}"}
            notes.extend(tool_notes)
            operations.extend(tool_operations)
            try:
                parsed = json.loads(result_text)
            except (TypeError, json.JSONDecodeError):
                parsed = {"result": result_text}
            if isinstance(parsed, dict) and parsed.get("error"):
                parsed.setdefault("ok", False)
            return parsed

        loop_result = await run_loop(
            messages, self.tool_schemas, dispatch,
            max_turns=self.max_turns, on_event=emit,
        )
        turns = int(loop_result.get("turns") or 0)
        final_text = str(loop_result.get("final_text") or "").strip()
        loop_error = loop_result.get("error")
        planning_tools_used = any(name in {"plan_itinerary", "upsert_place"} for name in used_tools)

        if not final_text:
            if planning_tools_used and itinerary.get("day_plans"):
                final_text = self._fallback_itinerary_reply(itinerary)
            else:
                final_text = "我已完成当前可执行的步骤，请继续告诉我需要调整的地点或条件。"
        if planning_tools_used:
            consistency_notice = self._itinerary_consistency_notice(itinerary)
            if consistency_notice and consistency_notice not in final_text:
                final_text = f"{final_text}\n\n{consistency_notice}"
        if (require_explanation or "plan_itinerary" in used_tools) and "### 为什么这样安排" not in final_text:
            final_text = f"{final_text}\n\n### 为什么这样安排\n{self._planning_explanation(itinerary)}"

        result_messages = loop_result.get("messages")
        if not isinstance(result_messages, list):
            result_messages = messages
        working_state["messages"] = [copy.deepcopy(item) for item in result_messages if isinstance(item, dict)]
        working_state["turns"] = int(working_state.get("turns") or 0) + 1
        working_state["last_tools"] = list(used_tools)
        working_state["last_reply"] = final_text
        working_state["status"] = "active"
        working_state.pop("last_error", None)
        working_state.pop("error", None)

        model: str | None = loop_result.get("model")
        if not model:
            try:
                config = get_llm_config()
                model = "mock" if config.mock else (config.model_strong or None)
            except Exception:  # noqa: BLE001 - DB 未初始化时不影响结果
                model = None
        return AgentRun(
            state=working_state,
            itinerary=itinerary,
            reply=final_text,
            notes=notes or ([final_text] if final_text else []),
            operations=operations,
            tools=used_tools,
            events=events,
            model=model,
            error=str(loop_error) if loop_error else None,
        )

    async def bootstrap(
        self,
        itinerary: dict[str, Any],
        *,
        on_event: AgentEventCallback | None = None,
        brief: dict[str, Any] | None = None,
        source_refs: list[Any] | None = None,
    ) -> AgentRun:
        state = self.new_state(itinerary, brief=brief, source_refs=source_refs)
        return await self._run(
            state, itinerary, self.initial_prompt(itinerary, brief=brief, source_refs=source_refs),
            allow_replan=True, on_event=on_event, require_explanation=True,
            brief=brief, source_refs=source_refs,
        )

    async def chat(
        self,
        itinerary: dict[str, Any],
        state: dict[str, Any] | None,
        message: str,
        *,
        on_event: AgentEventCallback | None = None,
        brief: dict[str, Any] | None = None,
        source_refs: list[Any] | None = None,
    ) -> AgentRun:
        if not state or not state.get("messages"):
            state = self.new_state(itinerary, brief=brief, source_refs=source_refs)
        else:
            state = copy.deepcopy(state)
            state["status"] = "active"
            state.pop("error", None)
            state.pop("last_error", None)
        allow_replan = self._is_replan_request(message, state)
        return await self._run(
            state, itinerary, message,
            allow_replan=allow_replan, on_event=on_event,
            brief=brief, source_refs=source_refs,
        )

    @staticmethod
    def _tool_result_summary(name: str, result: Any) -> str:
        if isinstance(result, str):
            try:
                value = json.loads(result)
            except (TypeError, json.JSONDecodeError):
                return str(result)[:180]
        elif isinstance(result, dict):
            value = result
        else:
            return str(result)[:180]
        if isinstance(value, dict) and value.get("error"):
            return f"工具返回错误：{value['error']}"
        if name == "amap_search_places":
            return f"高德返回 {len(value.get('suggestions') or [])} 个候选地点"
        if name == "web_search":
            return f"网页搜索返回 {len(value.get('results') or [])} 条结果"
        if name == "get_current_itinerary":
            return "已读取当前行程快照"
        if name == "update_itinerary":
            return "已应用行程调整"
        if name == "upsert_place":
            return "已写入候选地点并重新计算行程"
        if name == "plan_itinerary":
            return "已重新计算行程"
        if name == "amap_weather":
            return "已获取天气预报"
        if name == "amap_route":
            return "已获取路线与距离"
        if name == "amap_geocode":
            return "已完成地址定位"
        return "工具执行完成"

    @staticmethod
    def _planning_explanation(itinerary: dict[str, Any]) -> str:
        pace_labels = {"comfortable": "舒适", "balanced": "均衡", "special_forces": "特种兵"}
        pace = pace_labels.get(itinerary.get("pace"), str(itinerary.get("pace") or "当前"))
        reasons = [f"- 按 **{pace}** 节奏控制每天的地点数量和停留缓冲，避免行程强度偏离你的选择。"]
        day_plans = itinerary.get("day_plans") or []
        for day in day_plans[:3]:
            names = [str(item.get("place_name")) for item in day.get("items", []) if item.get("place_name")]
            if names:
                reasons.append(f"- 第 {day.get('day')} 天按相对集中的顺序安排：{' → '.join(names)}，减少跨区域往返。")
            weather = day.get("weather") or {}
            if weather.get("rain_probability", 0) >= 50:
                reasons.append(f"- 第 {day.get('day')} 天降雨风险较高，优先保留室内地点，并给室外活动留下替代空间。")
            elif weather.get("weather_status") == "unavailable":
                reasons.append(f"- 第 {day.get('day')} 天天气待确认（高德未配置或超出预报窗口），出发前请再核实。")
        if not day_plans:
            reasons.append("- 当前候选地点或出发地信息不足，Agent 暂未生成可执行的日程顺序。")
        return "\n".join(reasons)

    def _fallback_itinerary_reply(self, itinerary: dict[str, Any]) -> str:
        lines = ["已完成结构化行程规划。模型总结响应较慢，以下为系统根据实际行程生成的结果。"]
        for day in itinerary.get("day_plans", []):
            lines.extend(["", f"### 第 {day.get('day')} 天 · {day.get('date')}"])
            for item in day.get("items", []):
                lines.append(f"- **{item.get('start_time')}–{item.get('end_time')}** {item.get('place_name')}")
            for warning in day.get("warnings", []):
                lines.append(f"- 注意：{warning}")
        consistency_notice = self._itinerary_consistency_notice(itinerary)
        if consistency_notice:
            lines.extend(["", consistency_notice])
        lines.extend(["", "### 为什么这样安排", self._planning_explanation(itinerary)])
        return "\n".join(lines)

    @staticmethod
    def _itinerary_consistency_notice(itinerary: dict[str, Any]) -> str:
        candidate_names = [str(place.get("name")) for place in itinerary.get("places", []) if place.get("type") != "hotel" and place.get("name")]
        scheduled_names = [str(item.get("place_name")) for day in itinerary.get("day_plans", []) for item in day.get("items", []) if item.get("place_name")]
        missing = [name for name in candidate_names if name not in scheduled_names]
        duplicates = sorted({name for name in scheduled_names if scheduled_names.count(name) > 1})
        notices = []
        if missing:
            notices.append(f"- 尚未排入结构化行程：{'、'.join(missing)}")
        if duplicates:
            notices.append(f"- 结构化行程中存在重复地点：{'、'.join(duplicates)}")
        if not notices:
            return ""
        return "### 结构化结果校验\n" + "\n".join(notices)


# 兼容旧名称（StayOrRun TravelAgent 语义）；新代码请用 TravelCapability。
TravelAgent = TravelCapability
