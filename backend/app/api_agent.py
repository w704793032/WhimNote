"""v0.6 Agent / 收件箱 API：/api/inbox CRUD、/api/agent/turns、/api/agent/threads。

路由由 main.py 统一挂载（prefix /api）。本机免鉴权（沿用 v0.5.1）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .agent import inbox as inbox_mod
from .agent import runtime, threads as thread_store

router = APIRouter(prefix="/api")


class InboxCreate(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


class AgentTurnCreate(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    thread_id: str | None = None
    scope: str = "general"
    ref_id: str | None = None
    context: dict[str, Any] | str | None = None
    message_id: str | None = None  # 可选：从收件箱发起的对话，用于把 change_set 关联回原 message


class ThreadCreate(BaseModel):
    title: str | None = Field(default=None, max_length=120)


# ----------------------------- /api/inbox -----------------------------


@router.post("/inbox")
def api_create_inbox(body: InboxCreate) -> dict[str, Any]:
    try:
        created = inbox_mod.create_inbox_message(body.text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload: dict[str, Any] = {"message": created["message"]}
    if created.get("job_id"):
        payload["job_id"] = created["job_id"]
    return payload


@router.get("/inbox")
def api_list_inbox(state: str = "new", limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    try:
        items = inbox_mod.list_inbox(state=state, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"items": items}


def _set_inbox_state(message_id: str, state: str) -> dict[str, Any]:
    try:
        message = inbox_mod.set_inbox_state(message_id, state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if message is None:
        raise HTTPException(status_code=404, detail="收件箱记录不存在")
    return {"message": message}


@router.post("/inbox/{message_id}/keep")
def api_keep_inbox(message_id: str) -> dict[str, Any]:
    return _set_inbox_state(message_id, "kept")


@router.post("/inbox/{message_id}/archive")
def api_archive_inbox(message_id: str) -> dict[str, Any]:
    return _set_inbox_state(message_id, "archived")


# ----------------------------- /api/agent -----------------------------


@router.post("/agent/turns")
async def api_run_agent_turn(body: AgentTurnCreate) -> dict[str, Any]:
    scope = (body.scope or "general").strip() or "general"
    try:
        return await runtime.run_turn(
            text=body.text,
            thread_id=body.thread_id,
            scope=scope,
            ref_id=body.ref_id,
            context=body.context,
            message_id=body.message_id,
        )
    except runtime.ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/agent/threads")
def api_list_agent_threads(kind: str | None = None, limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    threads = thread_store.list_threads(kind=(kind or None), limit=limit)
    return {"threads": threads}


@router.post("/agent/threads")
def api_create_agent_thread(body: ThreadCreate | None = None) -> dict[str, Any]:
    title = ((body.title if body else None) or "").strip() or "新对话"
    thread = thread_store.create_thread(kind="assistant", title=title)
    return {"thread": thread}


@router.get("/agent/threads/{thread_id}")
def api_get_agent_thread(thread_id: str) -> dict[str, Any]:
    thread = thread_store.get_thread(thread_id)
    if thread is None:
        raise HTTPException(status_code=404, detail="对话线程不存在")
    messages = thread_store.get_thread_messages(thread_id)
    return {"thread": thread, "messages": messages}
