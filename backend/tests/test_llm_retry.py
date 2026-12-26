import asyncio
import json

import httpx
import pytest

from app import llm
from app.db import read_conn
from app.settings_service import LLMConfig


def _llm_config() -> LLMConfig:
    return LLMConfig(
        base_url="http://llm.test/v1",
        api_key="secret-key-xyz",
        model_fast="fast-m",
        model_strong="strong-m",
        model_vision="",
        mock=False,
        supports_images=False,
        context_window=64000,
    )


def _ok_data(content: dict) -> dict:
    return {
        "choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)}}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 5},
    }


def _status_error(status: int, text: str = "error") -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://llm.test/v1/chat/completions")
    response = httpx.Response(status, text=text, request=request)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def _latest_call(task: str):
    with read_conn() as conn:
        return conn.execute(
            "SELECT * FROM llm_call WHERE task = ? ORDER BY rowid DESC LIMIT 1", (task,)
        ).fetchone()


def test_chat_json_retries_transient_error(client, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", _llm_config)
    monkeypatch.setattr(llm.random, "uniform", lambda a, b: 0.0)
    calls = {"n": 0}

    async def fake_post(config, body, *, timeout_seconds):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _status_error(503, "busy")
        return _ok_data({"ok": True})

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    result = asyncio.run(llm.chat_json("retry_ok_task", "sys", {"a": 1}, prompt_version="pv-test"))
    assert result == {"ok": True}
    assert calls["n"] == 2
    row = _latest_call("retry_ok_task")
    assert row["status"] == "ok"
    assert row["attempts"] == 2
    assert row["prompt_version"] == "pv-test"
    assert row["error_type"] is None


def test_chat_json_rate_limit_exhausts_retries(client, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", _llm_config)
    monkeypatch.setattr(llm.random, "uniform", lambda a, b: 0.0)
    calls = {"n": 0}

    async def fake_post(config, body, *, timeout_seconds):
        calls["n"] += 1
        raise _status_error(429, "rate limited")

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    with pytest.raises(llm.LLMError) as excinfo:
        asyncio.run(llm.chat_json("retry_429_task", "sys", {}) )
    error = excinfo.value
    assert error.error_type == "rate_limit"
    assert error.retryable is True
    assert error.attempts == 3
    assert calls["n"] == 3
    row = _latest_call("retry_429_task")
    assert row["status"] == "error"
    assert row["error_type"] == "rate_limit"
    assert row["attempts"] == 3


def test_chat_json_does_not_retry_4xx(client, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", _llm_config)
    monkeypatch.setattr(llm.random, "uniform", lambda a, b: 0.0)
    calls = {"n": 0}

    async def fake_post(config, body, *, timeout_seconds):
        calls["n"] += 1
        raise _status_error(400, "bad request")

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    with pytest.raises(llm.LLMError) as excinfo:
        asyncio.run(llm.chat_json("retry_400_task", "sys", {}))
    assert excinfo.value.error_type == "bad_request"
    assert excinfo.value.attempts == 1
    assert calls["n"] == 1
    row = _latest_call("retry_400_task")
    assert row["error_type"] == "bad_request"
    assert row["attempts"] == 1


def test_chat_json_invalid_json_and_empty_content_error_types(client, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", _llm_config)
    monkeypatch.setattr(llm.random, "uniform", lambda a, b: 0.0)
    responses = iter(["这不是 JSON", ""]).__next__

    async def fake_post(config, body, *, timeout_seconds):
        content = responses()
        return {"choices": [{"message": {"content": content}}], "usage": {}}

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    with pytest.raises(llm.LLMError) as invalid_json:
        asyncio.run(llm.chat_json("invalid_json_task", "sys", {}))
    assert invalid_json.value.error_type == "invalid_json"
    assert _latest_call("invalid_json_task")["error_type"] == "invalid_json"
    with pytest.raises(llm.LLMError) as empty:
        asyncio.run(llm.chat_json("empty_task", "sys", {}))
    assert empty.value.error_type == "empty"
    assert _latest_call("empty_task")["error_type"] == "empty"


def test_test_connection_reports_error_type(client, monkeypatch):
    monkeypatch.setattr(llm, "get_llm_config", _llm_config)

    async def fake_post(config, body, *, timeout_seconds):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(llm, "_post_chat", fake_post)
    result = asyncio.run(llm.test_connection())
    assert result["ok"] is False
    assert result["error_type"] == "network"
    row = _latest_call("settings_test")
    assert row["error_type"] == "network"


def test_budget_estimator_and_grouping():
    from app import budget

    assert budget.estimate_tokens("你好世界") > 0
    assert budget.estimate_tokens("a" * 400) >= 100
    long_text = "长内容测试，包含足够多的中文细节。" * 300
    payload = {"seq": 1, "text": long_text, "attachments": []}
    groups = budget.plan_message_groups([payload], max_tokens=2500, overhead_tokens=200)
    assert len(groups) >= 2
    flat = [item for group in groups for item in group]
    assert any(str(item.get("part") or "").startswith("1/") for item in flat)
    assert all(item.get("seq") == 1 for item in flat)
    # 顺序保留、不丢内容：各分片拼接后应与原文一致（忽略空白与拼接分隔）
    joined = "".join(str(item.get("text") or "") for item in flat)
    assert joined.replace("\n", "") == long_text.replace("\n", "")
    summaries = [{"overview": "摘要内容" * 120, "sources": [index]} for index in range(1, 9)]
    summary_groups = budget.plan_summary_groups(summaries, max_tokens=1800, overhead_tokens=100)
    assert len(summary_groups) >= 2
    assert all(len(group) >= 2 for group in summary_groups)