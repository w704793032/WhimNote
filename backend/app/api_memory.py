"""memory 域薄路由：/api/memory、/api/recall、/api/search、/api/search/rebuild、/api/search/stats。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict

from . import events
from .memory import index as index_mod
from .memory import memories, recall

router = APIRouter(prefix="/api", tags=["memory"])


class MemoryCreate(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str = "fact"
    subject: str = ""
    content: str = ""
    valid_from: Any = None
    valid_until: Any = None
    source_refs: list[Any] | None = None


class MemoryPatch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: str | None = None
    subject: str | None = None
    content: str | None = None
    valid_from: Any = None
    valid_until: Any = None
    source_refs: list[Any] | None = None


class RecallRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    query: str = ""
    types: list[str] | str | None = None
    date_from: Any = None
    date_to: Any = None


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="记忆不存在")


@router.get("/memory")
def list_memory(
    status: str | None = None,
    subject: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    try:
        items = memories.list_memories(
            status=status if status not in (None, "") else "active",
            subject=subject,
            q=q,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"memories": items}


@router.post("/memory")
def create_memory(body: MemoryCreate) -> dict[str, Any]:
    try:
        memory = memories.create_memory(body.model_dump())
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"memory": memory}


@router.patch("/memory/{memory_id}")
def patch_memory(memory_id: str, body: MemoryPatch) -> dict[str, Any]:
    if memories.get_memory(memory_id) is None:
        raise _not_found()
    patch = body.model_dump(exclude_unset=True)
    try:
        memory = memories.update_memory(memory_id, patch)
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"memory": memory}


@router.delete("/memory/{memory_id}")
def delete_memory(memory_id: str) -> dict[str, Any]:
    if memories.get_memory(memory_id) is None:
        raise _not_found()
    try:
        memory = memories.delete_memory(memory_id)
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"memory": memory}


@router.post("/recall")
async def recall_answer(body: RecallRequest) -> dict[str, Any]:
    try:
        return await recall.answer(
            body.query,
            types=body.types,
            date_from=body.date_from,
            date_to=body.date_to,
        )
    except ValueError as exc:
        raise _bad_request(exc) from exc


@router.get("/search")
def search_records(
    q: str = "",
    types: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    query = (q or "").strip()
    try:
        results = index_mod.search(query, types=types, limit=limit)
    except ValueError as exc:
        raise _bad_request(exc) from exc
    return {"query": query, "results": results}


@router.post("/search/rebuild")
def rebuild_search() -> dict[str, int]:
    try:
        indexed = index_mod.rebuild_all()
    except ValueError as exc:
        raise _bad_request(exc) from exc
    events.publish("search_index_updated", data={"indexed": indexed})
    return {"indexed": indexed}


@router.get("/search/stats")
def search_stats() -> dict[str, int]:
    return {"docs": index_mod.count_docs()}
