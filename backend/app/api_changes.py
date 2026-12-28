from fastapi import APIRouter, HTTPException, Query

from . import changes

router = APIRouter(prefix="/api")


@router.get("/changes")
def api_list_changes(status: str | None = None, origin: str | None = None, message_id: str | None = None, limit: int = Query(default=100, ge=1, le=500)) -> dict:
    return {"changes": changes.list_change_sets(status=status, origin=origin, message_id=message_id, limit=limit)}


@router.get("/changes/{change_id}")
def api_get_change(change_id: str) -> dict:
    change = changes.get_change_set(change_id)
    if change is None:
        raise HTTPException(status_code=404, detail="变更集不存在")
    return {"change": change}


@router.post("/changes/{change_id}/confirm")
def api_confirm_change(change_id: str) -> dict:
    try:
        return {"change": changes.confirm_change_set(change_id)}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/changes/{change_id}/reject")
def api_reject_change(change_id: str) -> dict:
    try:
        return {"change": changes.reject_change_set(change_id)}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/changes/{change_id}/undo")
def api_undo_change(change_id: str) -> dict:
    try:
        return {"change": changes.undo_change_set(change_id)}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
