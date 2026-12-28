import asyncio
import json
from datetime import date

import pytest

from app.travel.capability import TravelCapability, local_tool_loop
from app.travel.planner import build_itinerary
from app.travel.schemas import TripCreate


class OfflineAmap:
    configured = False


class FakeSettings:
    llm_configured = True
    llm_model = "deepseek-v4-flash"
    llm_api_key = "test-key"
    llm_base_url = "https://example.invalid"
    llm_timeout_seconds = 1


async def fake_builder(trip):
    return {"day_plans": [], "places": [place.model_dump(mode="json") for place in trip.places]}


def _base_itinerary(places=None):
    return {
        "id": "task-1",
        "origin": "上海",
        "start_date": "2026-08-08",
        "days": 2,
        "pace": "comfortable",
        "travel_mode": "walking",
        "max_walking_km": 8,
        "places": places if places is not None else [],
        "day_plans": [],
        "operations": [],
        "version": 1,
    }


def test_exposes_nine_travel_tools_in_original_order():
    runtime = TravelCapability(FakeSettings(), OfflineAmap(), fake_builder)
    names = [schema["function"]["name"] for schema in runtime.tool_schemas]
    assert names == [
        "plan_itinerary", "get_current_itinerary", "update_itinerary", "upsert_place",
        "amap_search_places", "amap_geocode", "amap_weather", "amap_route", "web_search",
    ]
    descriptions = {item["function"]["name"]: item["function"]["description"] for item in runtime.tool_schemas}
    assert "局部行程调整" in descriptions["update_itinerary"]
    assert "不能用来新增未排入的地点" in descriptions["update_itinerary"]
    assert "返回范围受高德预报窗口限制" in descriptions["amap_weather"]


def test_system_prompt_is_general_and_injects_brief_and_context():
    runtime = TravelCapability(FakeSettings(), OfflineAmap(), fake_builder)
    prompt = runtime._system_prompt(
        {
            "origin": "上海虹桥机场",
            "destination": "上海",
            "departure_city": "西安",
            "start_date": "2026-08-08",
            "days": 2,
            "pace": "comfortable",
            "travel_mode": "walking",
            "max_walking_km": 8,
            "version": 2,
            "places": [{"name": "外滩", "type": "attraction", "longitude": 121.49, "latitude": 31.24}],
            "initial_places": [{"name": "外滩", "type": "attraction", "longitude": 121.49, "latitude": 31.24}],
            "day_plans": [],
        },
        brief={
            "destination": "上海",
            "departure_city": "西安",
            "preferences": ["喜欢茶馆", "公园"],
            "constraints": ["爸爸不太能吃辣"],
            "travelers": ["我", "爸爸", "妈妈"],
            "budget": {"currency": "CNY", "total": 4000},
            "lodging_area": "春熙路附近",
            "notes": "从西安北坐高铁",
            "day_windows": {"1": {"start_time": "14:00", "end_time": "21:00"}},
        },
        source_refs=[{"type": "url", "title": "参考路线", "url": "https://example.com/a"}],
    )
    assert "地点详情问答" in prompt
    assert "路线与距离问答" in prompt
    assert "旅行闲聊" in prompt
    assert "<task_context>" in prompt and "</task_context>" in prompt
    assert '"origin":"上海虹桥机场"' in prompt
    assert '"departure_city":"西安"' in prompt
    assert "喜欢茶馆" in prompt and "爸爸不太能吃辣" in prompt
    assert "春熙路附近" in prompt and "从西安北坐高铁" in prompt
    assert "14:00" in prompt
    assert "参考路线" in prompt and "https://example.com/a" in prompt
    assert "remove 会永久删除候选地点" not in prompt
    # 上下文只出现一个槽位
    assert prompt.count("<task_context>") == 1


def test_initial_prompt_without_candidates_forbids_fabrication():
    runtime = TravelCapability(FakeSettings(), OfflineAmap(), fake_builder)
    prompt = runtime.initial_prompt(_base_itinerary())
    assert "暂无候选地点" in prompt
    assert "不得编造坐标" in prompt or "不要编造地点" in prompt
    assert "高德未配置" in prompt


def test_agent_rejects_candidate_removal_without_user_delete_intent():
    runtime = TravelCapability(FakeSettings(), OfflineAmap(), fake_builder)
    itinerary = {"id": "task-protected", "places": [{"name": "午餐"}], "day_plans": []}
    received_operations = []

    def fake_apply(value, operations):
        received_operations.extend(operations)
        return value, []

    runtime.operation_applier = fake_apply
    result, notes, operations = asyncio.run(runtime._execute_tool(
        "update_itinerary",
        {"operations": [{"type": "remove", "target": "午餐"}]},
        itinerary,
        allow_candidate_delete=False,
    ))
    assert received_operations == []
    assert operations == []
    assert itinerary["places"] == [{"name": "午餐"}]
    assert "用户没有明确要求" in notes[0]
    assert "未删除" in result


def test_upsert_place_replaces_placeholder_and_replans():
    builder_calls = []

    async def builder(trip):
        builder_calls.append(trip)
        return {
            "places": [place.model_dump(mode="json") for place in trip.places],
            "day_plans": [],
            "initial_places": [place.model_dump(mode="json") for place in trip.places],
        }

    runtime = TravelCapability(FakeSettings(), OfflineAmap(), builder)
    original = {
        "name": "本帮菜午餐",
        "type": "restaurant",
        "address": "人民广场附近",
        "longitude": 121.47,
        "latitude": 31.23,
        "duration_minutes": 75,
        "priority": 3,
        "indoor": True,
        "opening_hours": "",
        "locked": False,
    }
    itinerary = {
        "id": "task-upsert",
        "origin": "上海",
        "start_date": "2026-08-08",
        "days": 2,
        "pace": "comfortable",
        "travel_mode": "walking",
        "max_walking_km": 8,
        "places": [dict(original)],
        "initial_places": [dict(original)],
        "day_plans": [],
        "operations": [],
        "version": 2,
        "created_at": "2026-08-03T00:00:00+00:00",
    }
    _, notes, operations = asyncio.run(runtime._execute_tool(
        "upsert_place",
        {
            "replace_target": "本帮菜午餐",
            "name": "老瑞福上海菜(人民广场店)",
            "type": "restaurant",
            "address": "凤阳路238号",
            "longitude": 121.471406,
            "latitude": 31.234099,
        },
        itinerary,
    ))
    assert len(builder_calls) == 1
    assert [place["name"] for place in itinerary["places"]] == ["老瑞福上海菜(人民广场店)"]
    assert itinerary["initial_places"][0]["name"] == "本帮菜午餐"
    assert itinerary["places"][0]["meal_slot"] == "lunch"
    assert operations[0]["type"] == "upsert_place"
    assert "已将“本帮菜午餐”替换" in notes[0]


def test_amap_tool_reports_error_when_unconfigured():
    runtime = TravelCapability(FakeSettings(), OfflineAmap(), fake_builder)
    with pytest.raises(RuntimeError, match="高德未配置"):
        asyncio.run(runtime._execute_tool("amap_search_places", {"keyword": "外滩"}, _base_itinerary()))


def test_chat_via_runtime_with_scripted_chat_tools(monkeypatch):
    responses = [
        {
            "content": "",
            "tool_calls": [{"id": "call-1", "name": "update_itinerary", "arguments": {"operations": [{"type": "set_pace", "pace": "balanced"}]}}],
            "finish_reason": "tool_calls",
            "usage": {},
            "model": "fake-model",
        },
        {"content": "已调整为均衡节奏。", "tool_calls": [], "finish_reason": "stop", "usage": {}, "model": "fake-model"},
    ]
    seen_messages = []

    async def fake_chat_tools(messages, tools=None, **kwargs):
        seen_messages.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        return responses.pop(0)

    monkeypatch.setattr("app.llm.chat_tools", fake_chat_tools)
    trip = TripCreate.model_validate({
        "origin": "上海",
        "start_date": date(2026, 8, 8),
        "days": 2,
        "pace": "comfortable",
        "travel_mode": "walking",
        "max_walking_km": 20,
        "places": [
            {"name": "上海博物馆", "type": "indoor", "longitude": 121.4754, "latitude": 31.2283, "duration_minutes": 120},
            {"name": "外滩", "type": "attraction", "longitude": 121.4906, "latitude": 31.2412, "duration_minutes": 90},
        ],
    })
    itinerary = asyncio.run(build_itinerary(trip, OfflineAmap()))
    runtime = TravelCapability(FakeSettings(), OfflineAmap())
    state = runtime.new_state(itinerary)
    result = asyncio.run(runtime.chat(itinerary, state, "改成均衡节奏"))

    assert result.reply == "已调整为均衡节奏。"
    assert result.tools == ["update_itinerary"]
    assert result.itinerary["pace"] == "balanced"
    assert result.operations == [{"type": "set_pace", "target": "", "pace": "balanced"}]
    assert "已调整行程节奏" in result.notes
    assert result.error is None
    assert result.model is None or isinstance(result.model, str)
    assert result.state["status"] == "active"
    assert result.state["turns"] == 1
    assert result.state["last_reply"] == "已调整为均衡节奏。"
    roles = [message["role"] for message in result.state["messages"]]
    assert roles[0] == "system"
    assert roles.count("user") == 1 and roles.count("assistant") >= 2 and "tool" in roles
    # 第二次模型请求应带上 tool_calls 与 role=tool 结果
    second = seen_messages[1]
    assert any(message.get("role") == "assistant" and message.get("tool_calls") for message in second)
    assert any(message.get("role") == "tool" and message.get("tool_call_id") == "call-1" for message in second)
    event_types = [event["type"] for event in result.events]
    assert "tool_call" in event_types and "tool_result" in event_types and event_types[-1] == "final"
    assert result.events[event_types.index("tool_call")]["tool_name"] == "update_itinerary"


def test_agent_blocks_unrequested_replan(monkeypatch):
    builder_calls = []

    async def builder(trip):
        builder_calls.append(trip)
        return {"day_plans": [], "places": [place.model_dump(mode="json") for place in trip.places]}

    responses = [
        {"content": "", "tool_calls": [{"id": "call-blocked", "name": "plan_itinerary", "arguments": {}}], "finish_reason": "tool_calls"},
        {"content": "当前行程保持不变。", "tool_calls": [], "finish_reason": "stop"},
    ]

    async def fake_chat_tools(messages, tools=None, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr("app.llm.chat_tools", fake_chat_tools)
    runtime = TravelCapability(FakeSettings(), OfflineAmap(), builder)
    itinerary = {
        "id": "task-2", "origin": "Shanghai", "start_date": "2026-08-08", "days": 2,
        "pace": "balanced", "travel_mode": "walking", "max_walking_km": 10,
        "places": [], "day_plans": [], "version": 1,
    }
    state = runtime.new_state(itinerary)
    result = asyncio.run(runtime.chat(itinerary, state, "请查看当前安排"))
    assert builder_calls == []
    assert result.tools == ["plan_itinerary"]
    assert "当前行程保持不变" in result.reply
    # 工具错误应被回填给模型（role=tool 里含 error）
    tool_messages = [message for message in result.state["messages"] if message.get("role") == "tool"]
    assert tool_messages and "error" in tool_messages[0]["content"]


def test_agent_falls_back_to_deterministic_reply_if_final_summary_times_out(monkeypatch):
    # 第一轮调用 plan_itinerary；第二轮 chat_tools 超时 → LLMError 向上抛，由 service 降级。
    from app.llm import LLMError

    calls = []

    async def builder(trip):
        return {
            "places": [place.model_dump(mode="json") for place in trip.places],
            "initial_places": [place.model_dump(mode="json") for place in trip.places],
            "day_plans": [{
                "day": 1, "date": "2026-08-08", "weather": {}, "warnings": [],
                "items": [{"place_name": "外滩", "start_time": "10:00", "end_time": "12:00"}],
            }],
        }

    async def fake_chat_tools(messages, tools=None, **kwargs):
        calls.append(len(messages))
        if len(calls) == 1:
            return {"content": "", "tool_calls": [{"id": "call-plan", "name": "plan_itinerary", "arguments": {}}], "finish_reason": "tool_calls"}
        raise LLMError("超时", error_type="timeout", retryable=True)

    monkeypatch.setattr("app.llm.chat_tools", fake_chat_tools)
    runtime = TravelCapability(FakeSettings(), OfflineAmap(), builder)
    itinerary = _base_itinerary([{"name": "外滩", "type": "attraction", "address": "上海", "longitude": 121.49, "latitude": 31.24, "duration_minutes": 120, "priority": 5, "indoor": False, "opening_hours": "", "locked": False}])
    itinerary["initial_places"] = []
    itinerary["created_at"] = "2026-08-03T00:00:00+00:00"
    with pytest.raises(LLMError):
        asyncio.run(runtime.bootstrap(itinerary))
    # 工具已成功执行，itinerary 被更新（service 可据此直接落版本，不必再跑 planner）
    assert len(itinerary["day_plans"]) == 1
    assert itinerary["day_plans"][0]["items"][0]["place_name"] == "外滩"


def test_local_tool_loop_works_without_runtime(monkeypatch):
    responses = [
        {"content": "", "tool_calls": [{"id": "c1", "name": "get_current_itinerary", "arguments": {}}], "model": "local-fake"},
        {"content": "完成。", "tool_calls": [], "model": "local-fake"},
    ]

    async def fake_chat_tools(messages, tools=None, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr("app.llm.chat_tools", fake_chat_tools)
    seen = []

    async def dispatch(name, args):
        seen.append((name, args))
        return {"ok": True, "name": name}

    result = asyncio.run(local_tool_loop([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], [], dispatch))
    assert result["final_text"] == "完成。"
    assert result["turns"] == 2
    assert result["tool_calls"][0]["name"] == "get_current_itinerary"
    assert seen == [("get_current_itinerary", {})]
    assert result["model"] == "local-fake"
    assert any(message.get("role") == "tool" for message in result["messages"])


def test_is_replan_and_candidate_delete_intent():
    session = {"messages": [{"role": "assistant", "content": "我可以恢复两家餐厅并重新规划，你确认后执行。"}]}
    assert TravelCapability._is_replan_request("把午餐换成老瑞福") is True
    assert TravelCapability._is_replan_request("确认，然后帮我选下餐厅", session) is True
    assert TravelCapability._is_replan_request("为什么第二天这样安排？", session) is False
    assert TravelCapability._is_replan_request("为什么就一个地方？") is True
    assert TravelCapability._is_candidate_delete_request("为什么删除了午餐？") is False
    assert TravelCapability._is_candidate_delete_request("不要删除午餐") is False
    assert TravelCapability._is_candidate_delete_request("请删除午餐") is True
