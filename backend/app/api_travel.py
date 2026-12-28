"""行程域 HTTP API（/api/trips/*、/api/amap/status|search|geocode）；薄路由，业务在 travel/service.py。"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from .travel import service as travel_service
from .travel.amap import get_amap_client

router = APIRouter(prefix="/api")


class TripCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str | None = Field(default=None, max_length=200)
    brief: dict[str, Any] | None = None
    auto_start: bool = True


class TripUpdateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str | None = Field(default=None, max_length=200)
    brief: dict[str, Any] | None = None


class TripChatBody(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class TripRestoreBody(BaseModel):
    version: int


class TripApplyBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: int | None = None
    days: list[int] | None = None


def _http_error(exc: Exception) -> HTTPException:
    message = str(exc) or "行程操作失败"
    if isinstance(exc, ValueError):
        if "不存在" in message:
            return HTTPException(status_code=404, detail=message)
        if any(token in message for token in ("已归档", "尚未", "暂无", "没有可撤销")):
            return HTTPException(status_code=409, detail=message)
        return HTTPException(status_code=400, detail=message)
    return HTTPException(status_code=500, detail="行程操作失败")


@router.get("/trips")
def api_list_trips(status: str | None = None) -> dict[str, Any]:
    try:
        trips = travel_service.list_trips(status=status)
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"trips": trips}


@router.post("/trips")
def api_create_trip(body: TripCreateBody) -> dict[str, Any]:
    try:
        result = travel_service.create_trip_from_brief(
            body.brief or {}, title=body.title, auto_start=body.auto_start,
        )
    except ValueError as exc:
        raise _http_error(exc) from exc
    if result.get("job_id") is None:
        result.pop("job_id", None)
    return result


@router.get("/trips/{trip_id}")
def api_get_trip(trip_id: str) -> dict[str, Any]:
    try:
        return travel_service.get_trip_detail(trip_id)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.patch("/trips/{trip_id}")
def api_update_trip(trip_id: str, body: TripUpdateBody) -> dict[str, Any]:
    try:
        trip = travel_service.update_trip(trip_id, body.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"trip": trip}


@router.post("/trips/{trip_id}/archive")
def api_archive_trip(trip_id: str) -> dict[str, Any]:
    try:
        trip = travel_service.archive_trip(trip_id)
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"trip": trip}


@router.post("/trips/{trip_id}/retry-plan")
def api_retry_trip_plan(trip_id: str) -> dict[str, Any]:
    try:
        return travel_service.retry_trip_plan(trip_id)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/trips/{trip_id}/chat")
async def api_chat_trip(trip_id: str, body: TripChatBody) -> dict[str, Any]:
    try:
        return await travel_service.chat_trip(trip_id, body.message)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/trips/{trip_id}/undo")
def api_undo_trip(trip_id: str) -> dict[str, Any]:
    try:
        return travel_service.undo_trip(trip_id)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/trips/{trip_id}/restore")
def api_restore_trip(trip_id: str, body: TripRestoreBody) -> dict[str, Any]:
    try:
        return travel_service.restore_trip(trip_id, body.version)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.post("/trips/{trip_id}/apply-to-calendar")
def api_apply_trip_to_calendar(trip_id: str, body: TripApplyBody | None = None) -> dict[str, Any]:
    payload = body or TripApplyBody()
    try:
        change = travel_service.apply_trip_to_calendar(trip_id, version=payload.version, days=payload.days)
    except ValueError as exc:
        raise _http_error(exc) from exc
    return {"change": change}


@router.get("/trips/{trip_id}/versions/{version}")
def api_get_trip_version(trip_id: str, version: int) -> dict[str, Any]:
    try:
        return travel_service.get_trip_version_detail(trip_id, version)
    except ValueError as exc:
        raise _http_error(exc) from exc


@router.get("/trips/{trip_id}/export")
def api_export_trip(
    trip_id: str,
    format: str = Query(default="md"),
    version: int | None = Query(default=None),
) -> Response:
    try:
        content, media_type, filename = travel_service.export_trip(trip_id, format, version=version)
    except ValueError as exc:
        raise _http_error(exc) from exc
    ext = filename.rsplit(".", 1)[-1] if "." in filename else "md"
    ascii_name = f"trip-{trip_id[:8]}.{ext}"
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"
    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={"Content-Disposition": disposition, "Access-Control-Expose-Headers": "Content-Disposition"},
    )


@router.get("/amap/status")
def api_amap_status() -> dict[str, Any]:
    return travel_service.amap_status()


@router.get("/amap/search")
async def api_amap_search(
    keywords: str = Query(default=""),
    city: str = Query(default=""),
    limit: int = Query(default=8, ge=1, le=25),
) -> dict[str, Any]:
    if not travel_service.amap_status().get("configured"):
        raise HTTPException(status_code=409, detail="高德未配置（AMAP_WEB_SERVICE_KEY 为空），无法搜索地点")
    if not keywords.strip():
        return {"results": []}
    try:
        results = await get_amap_client().search_places(keywords.strip(), city.strip(), limit)
    except Exception as exc:  # noqa: BLE001 - 上游错误显式转 502
        raise HTTPException(status_code=502, detail=f"高德搜索失败：{exc}") from exc
    return {"results": results}


@router.get("/amap/geocode")
async def api_amap_geocode(address: str = Query(default=""), city: str = Query(default="")) -> dict[str, Any]:
    if not travel_service.amap_status().get("configured"):
        raise HTTPException(status_code=409, detail="高德未配置（AMAP_WEB_SERVICE_KEY 为空），无法定位地址")
    if not address.strip():
        raise HTTPException(status_code=400, detail="address 不能为空")
    try:
        result = await get_amap_client().geocode(address.strip(), city.strip())
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"高德地理编码失败：{exc}") from exc
    return {"result": {key: result.get(key) for key in ("address", "longitude", "latitude")}}
