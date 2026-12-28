"""llm.chat_tools 离线测试：native tool_calls 解析、重试、mock、错误分类、JSON action 降级。"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app import llm
from app.db import read_conn
from app.settings_service import LLMConfig
from test_agent_helpers import agent_db  # noqa: F401 - pytest fixture


def _config(**overrides):
    base = {
        "base_url": "http://llm.test/v1", "api_key": "secret-key-xyz",
        "model_fast": "fast-m", "model_strong": "strong-m", "model_vision": "",
        "mock": False, "supports_images": False, "context_window": 64000,
    }
    base.update(overrides)
    return LLMConfig(**base)


def _tools() -> list[dict]:
    return [{
        "type": "function",
        "function": {
            "name": "set_todo",
            "description": "创建待办",
            "parameters": {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]},
        },
    }]


def _status_error(status: int, text: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    response = httpx.Response(status, text=text, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def _latest_call(task: str):
    with read_conn() as conn:
        return conn.execute(
            "SELECT * FROM llm_call WHERE task = ? ORDER BY rowid DESC LIMIT 1", (task,)
        ).fetchone()


def test_chat_tools_native_tool_call_and_record(agent_db, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())
    seen: dict = {}

    async def fake_post(config, body, *, timeout_seconds):
        seen["body"] = body
        return {
            "choices": [{
                "message": {
                    "content": None,
                    "tool_calls": [{
                        "id": "call_abc",
                        "type": "function",
                        "function": {"name": "set_todo", "arguments": json.dumps({"title": "写周报"}, ensure_ascii=False)},
                    }],
                },
                "finish_reason": "tool_calls",
            }],
            "usage": {"prompt_tokens": 11, "completion_tokens": 5},
            "model": "m-returned",
        }

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]
    result = asyncio.run(llm.chat_tools(
        messages, _tools(), task="agent_turn", prompt_version="agent-core-v1", tier="strong",
    ))
    body = seen["body"]
    assert body["tools"] == _tools()
    assert body["tool_choice"] == "auto"
    assert body["messages"] == messages
    assert body["model"] == "strong-m"
    assert result["content"] == ""
    assert result["tool_calls"] == [{"id": "call_abc", "name": "set_todo", "arguments": {"title": "写周报"}}]
    assert result["finish_reason"] == "tool_calls"
    assert result["model"] == "m-returned"
    assert result["usage"]["prompt_tokens"] == 11
    row = _latest_call("agent_turn")
    assert row["status"] == "ok"
    assert row["prompt_version"] == "agent-core-v1"
    assert row["attempts"] == 1


def test_chat_tools_without_tools_and_content_fallback(agent_db, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())
    seen: dict = {}

    async def fake_post(config, body, *, timeout_seconds):
        seen["body"] = body
        return {"choices": [{"message": {"content": "直接回答"}, "finish_reason": "stop"}], "usage": {}}

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    result = asyncio.run(llm.chat_tools([{"role": "user", "content": "hi"}], [], task="agent_turn"))
    assert "tools" not in seen["body"]
    assert "tool_choice" not in seen["body"]
    assert result["content"] == "直接回答"
    assert result["tool_calls"] == []
    assert result["finish_reason"] == "stop"
    assert result["model"] == "strong-m"


def test_chat_tools_invalid_arguments_json(agent_db, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())

    async def fake_post(config, body, *, timeout_seconds):
        return {
            "choices": [{"message": {"content": "", "tool_calls": [
                {"id": "call_bad", "type": "function", "function": {"name": "set_todo", "arguments": "{not json"}},
            ]}, "finish_reason": "tool_calls"}],
            "usage": {},
        }

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    result = asyncio.run(llm.chat_tools([{"role": "user", "content": "hi"}], _tools()))
    call = result["tool_calls"][0]
    assert call["id"] == "call_bad"
    assert call["name"] == "set_todo"
    assert call["arguments"] == {}
    assert call["arguments_error"]
    assert call["raw_arguments"] == "{not json"


def test_chat_tools_mock_mode_deterministic(monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config(mock=True))

    async def explode(*args, **kwargs):
        raise AssertionError("_post_chat must not be called in mock mode")

    monkeypatch.setattr(llm, "_post_chat", explode)
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "  明天提醒我交报告  "}]
    first = asyncio.run(llm.chat_tools(messages, _tools(), task="agent_turn"))
    second = asyncio.run(llm.chat_tools(messages, _tools(), task="agent_turn"))
    assert first == second
    assert first["content"].startswith("（测试模式）")
    assert first["tool_calls"] == []
    assert first["finish_reason"] == "stop"
    assert first["model"] == "mock"


def test_chat_tools_not_configured(monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config(base_url="", api_key="", model_fast="", model_strong=""))

    async def explode(*args, **kwargs):
        raise AssertionError("_post_chat must not be called when unconfigured")

    monkeypatch.setattr(llm, "_post_chat", explode)
    with pytest.raises(llm.LLMError) as excinfo:
        asyncio.run(llm.chat_tools([{"role": "user", "content": "hi"}], _tools()))
    assert excinfo.value.error_type == "config"
    assert excinfo.value.retryable is False


def test_chat_tools_retries_retryable_then_succeeds(agent_db, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())
    monkeypatch.setattr(llm.random, "uniform", lambda a, b: 0.0)
    calls = {"n": 0}

    async def fake_post(config, body, *, timeout_seconds):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _status_error(503, "busy")
        return {"choices": [{"message": {"content": "恢复啦"}, "finish_reason": "stop"}], "usage": {}}

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    result = asyncio.run(llm.chat_tools([{"role": "user", "content": "hi"}], [], task="retry_tools_task"))
    assert calls["n"] == 2
    assert result["content"] == "恢复啦"
    row = _latest_call("retry_tools_task")
    assert row["status"] == "ok"
    assert row["attempts"] == 2


def test_chat_tools_400_not_retried(agent_db, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())
    calls = {"n": 0}

    async def fake_post(config, body, *, timeout_seconds):
        calls["n"] += 1
        raise _status_error(400, "bad request: model name unknown")

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    with pytest.raises(llm.LLMError) as excinfo:
        asyncio.run(llm.chat_tools([{"role": "user", "content": "hi"}], _tools(), task="bad_req_tools_task"))
    assert calls["n"] == 1
    assert excinfo.value.error_type == "bad_request"
    row = _latest_call("bad_req_tools_task")
    assert row["status"] == "error"
    assert row["error_type"] == "bad_request"


def test_chat_tools_tools_unsupported_falls_back_to_json_action(agent_db, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())
    calls: list[dict] = []

    async def fake_post(config, body, *, timeout_seconds):
        calls.append(body)
        if len(calls) == 1:
            raise _status_error(400, "tools are not supported by this model")
        return {
            "choices": [{"message": {"content": json.dumps({"action": "tool", "name": "set_todo", "arguments": {"title": "写周报"}}, ensure_ascii=False)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        }

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    messages = [{"role": "system", "content": "你是助理"}, {"role": "user", "content": "记个待办"}]
    result = asyncio.run(llm.chat_tools(messages, _tools(), task="fallback_tools_task", prompt_version="v-test"))
    assert len(calls) == 2
    assert calls[0]["tools"] == _tools()
    assert "tools" not in calls[1]
    assert "工具调用协议" in calls[1]["messages"][0]["content"]
    assert "set_todo" in calls[1]["messages"][0]["content"]
    assert result["tool_calls"][0]["name"] == "set_todo"
    assert result["tool_calls"][0]["arguments"] == {"title": "写周报"}
    assert result["finish_reason"] == "tool_calls"
    assert result["content"] == ""
    rows = []
    with read_conn() as conn:
        rows = conn.execute("SELECT * FROM llm_call WHERE task = 'fallback_tools_task' ORDER BY rowid ASC").fetchall()
    assert [r["status"] for r in rows] == ["error", "ok"]
    assert rows[0]["error_type"] == "tools_unsupported"
    assert rows[0]["attempts"] == 1
    assert rows[1]["status"] == "ok"
    assert rows[1]["prompt_version"] == "v-test"


def test_chat_tools_json_protocol_forced_final_and_tool(agent_db, monkeypatch):
    from app.config import get_settings

    real = get_settings()
    monkeypatch.setattr(llm, "get_settings", lambda: real.model_copy(update={"llm_tool_protocol": "json"}))
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())
    calls: list[dict] = []
    responses: list[str] = []

    async def fake_post(config, body, *, timeout_seconds):
        calls.append(body)
        return {"choices": [{"message": {"content": responses.pop(0)}, "finish_reason": "stop"}], "usage": {}}

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    responses.extend([
        json.dumps({"action": "final", "reply": "好的，已处理。"}, ensure_ascii=False),
        "```json\n" + json.dumps({"action": "tool", "name": "set_todo", "arguments": {"title": "买牛奶"}}, ensure_ascii=False) + "\n```",
        json.dumps({"action": "tool", "name": "set_todo", "arguments": "{bad"}, ensure_ascii=False),
    ])
    messages = [{"role": "system", "content": "你是助理"}, {"role": "user", "content": "hi"}]
    final = asyncio.run(llm.chat_tools(messages, _tools(), task="json_forced_final"))
    assert final["content"] == "好的，已处理。"
    assert final["tool_calls"] == []
    assert final["finish_reason"] == "stop"
    assert len(calls) == 1 and "tools" not in calls[0]
    tool_result = asyncio.run(llm.chat_tools(messages, _tools(), task="json_forced_tool"))
    assert tool_result["tool_calls"][0]["name"] == "set_todo"
    assert tool_result["tool_calls"][0]["arguments"] == {"title": "买牛奶"}
    assert tool_result["finish_reason"] == "tool_calls"
    bad = asyncio.run(llm.chat_tools(messages, _tools(), task="json_forced_badargs"))
    assert bad["tool_calls"][0]["arguments"] == {}
    assert bad["tool_calls"][0]["arguments_error"]


def test_chat_tools_protocol_native_does_not_fallback(agent_db, monkeypatch):
    from app.config import get_settings

    real = get_settings()
    monkeypatch.setattr(llm, "get_settings", lambda: real.model_copy(update={"llm_tool_protocol": "native"}))
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())
    calls = {"n": 0}

    async def fake_post(config, body, *, timeout_seconds):
        calls["n"] += 1
        raise _status_error(400, "tools are not supported by this model")

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    with pytest.raises(llm.LLMError) as excinfo:
        asyncio.run(llm.chat_tools([{"role": "user", "content": "hi"}], _tools(), task="native_only_task"))
    assert excinfo.value.error_type == "tools_unsupported"
    assert excinfo.value.retryable is False
    assert calls["n"] == 1


def test_chat_tools_empty_response_raises(agent_db, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", lambda: _config())

    async def fake_post(config, body, *, timeout_seconds):
        return {"choices": [{"message": {"content": None}, "finish_reason": "stop"}], "usage": {}}

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    with pytest.raises(llm.LLMError) as excinfo:
        asyncio.run(llm.chat_tools([{"role": "user", "content": "hi"}], [], task="empty_tools_task"))
    assert excinfo.value.error_type == "empty"
    assert _latest_call("empty_tools_task")["error_type"] == "empty"


def test_json_protocol_message_flattening_keeps_tool_results():
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "set_todo", "arguments": "{\"title\": \"x\"}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "set_todo", "content": "{\"ok\": true}"},
    ]
    flattened = llm._json_protocol_messages(messages, _tools())
    assert flattened[0]["role"] == "system"
    assert "工具调用协议" in flattened[0]["content"]
    assert flattened[2]["role"] == "assistant"
    assert '"action": "tool"' in flattened[2]["content"] or '"action":"tool"' in flattened[2]["content"]
    assert flattened[3]["role"] == "user"
    assert "set_todo" in flattened[3]["content"] and "ok" in flattened[3]["content"]
