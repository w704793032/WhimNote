"""高德 Web 服务封装（从 StayOrRun amap.py 移植）。

key / base URL / 超时全部来自 WhimNote `get_settings()`；未配置时 `configured=False`，
各 API 方法抛出明确中文错误，不返回编造数据；路线缺失时由 planner 用 Haversine 估算。
"""
from __future__ import annotations

from math import asin, cos, radians, sin, sqrt
from typing import Any

import httpx

from ..config import get_settings


class AmapClient:
    """高德 Web 服务客户端；参数可显式传入（测试/兼容旧签名），缺省读取 WhimNote settings。"""

    def __init__(self, base_url: str | None = None, key: str | None = None, timeout: float | None = None):
        settings = get_settings()
        self.base_url = str(base_url if base_url is not None else settings.amap_api_base).rstrip("/")
        self.key = str(key if key is not None else settings.amap_web_service_key or "").strip()
        self.timeout_seconds = float(timeout if timeout is not None else settings.amap_timeout_seconds)

    @property
    def configured(self) -> bool:
        return bool(self.key)

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.configured:
            raise RuntimeError("高德未配置（AMAP_WEB_SERVICE_KEY 为空），无法搜索地点/查询天气/路线")
        query = {**params, "key": self.key, "output": "json"}
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.get(f"{self.base_url}{path}", params=query)
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException as exc:
            raise RuntimeError("高德服务请求超时") from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"高德服务 HTTP {exc.response.status_code}") from exc
        except httpx.HTTPError as exc:
            raise RuntimeError(f"高德服务网络错误：{exc}") from exc
        except ValueError as exc:
            raise RuntimeError("高德返回内容不是合法 JSON") from exc
        if not isinstance(data, dict):
            raise RuntimeError("高德返回结构异常")
        if str(data.get("status")) != "1":
            code = data.get("infocode", "unknown")
            raise RuntimeError(f"{data.get('info', 'Amap request failed')} ({code})")
        return data

    async def geocode(self, address: str, city: str = "") -> dict[str, Any]:
        data = await self._get("/v3/geocode/geo", {"address": address, "city": city})
        geocodes = data.get("geocodes") or []
        if not geocodes:
            raise RuntimeError("地点未找到")
        location = str(geocodes[0].get("location", "")).split(",")
        if len(location) != 2 or not location[0] or not location[1]:
            raise RuntimeError("高德未返回有效坐标")
        try:
            longitude, latitude = float(location[0]), float(location[1])
        except ValueError as exc:
            raise RuntimeError("高德返回坐标格式异常") from exc
        return {"address": address, "longitude": longitude, "latitude": latitude, "raw": geocodes[0]}

    @staticmethod
    def classify_place(poi: dict[str, Any]) -> tuple[str, bool]:
        type_code = str(poi.get("typecode", ""))
        type_text = str(poi.get("type", ""))
        name = str(poi.get("name", ""))
        searchable = f"{type_text} {name}"
        if type_code.startswith("050") or "餐饮" in searchable or any(word in name for word in ["餐厅", "咖啡", "小吃", "火锅"]):
            return "restaurant", True
        if type_code.startswith("100") or "住宿" in searchable or any(word in name for word in ["酒店", "宾馆", "民宿"]):
            return "hotel", True
        if type_code.startswith("060") or "购物" in searchable or any(word in name for word in ["商场", "购物中心"]):
            return "shopping", True
        if type_code.startswith(("140", "210")) or any(word in name for word in ["博物馆", "美术馆", "展览馆", "剧院", "科技馆"]):
            return "indoor", True
        if type_code.startswith("110") or "风景名胜" in searchable or "景点" in searchable:
            return "attraction", False
        return "other", False

    async def search_places(self, keyword: str, city: str = "", limit: int = 8) -> list[dict[str, Any]]:
        keyword = str(keyword or "").strip()
        if not keyword:
            return []
        data = await self._get("/v3/place/text", {
            "keywords": keyword,
            "city": city,
            "citylimit": "false",
            "offset": str(min(max(int(limit or 8), 1), 25)),
            "page": "1",
        })
        places: list[dict[str, Any]] = []
        for poi in (data.get("pois") or []):
            location = str(poi.get("location", "")).split(",")
            if len(location) != 2 or not location[0] or not location[1]:
                continue
            try:
                longitude, latitude = float(location[0]), float(location[1])
            except ValueError:
                continue
            place_type, indoor = self.classify_place(poi)
            business = poi.get("business") or {}
            opening_hours = (
                business.get("opentime_today")
                or business.get("opentime_week")
                or business.get("opening_hours")
                or ""
            )
            places.append({
                "name": str(poi.get("name") or keyword),
                "address": str(poi.get("address") or poi.get("pname", "") or ""),
                "longitude": longitude,
                "latitude": latitude,
                "type": place_type,
                "indoor": indoor,
                "opening_hours": str(opening_hours),
                "type_text": str(poi.get("type", "")),
            })
        return places

    async def search_place(self, keyword: str, city: str = "") -> dict[str, Any]:
        places = await self.search_places(keyword, city, limit=1)
        if not places:
            raise RuntimeError("地点未找到")
        return places[0]

    async def weather(self, city: str) -> dict[str, Any]:
        city = str(city or "").strip()
        if not city:
            raise RuntimeError("缺少查询天气的城市")
        data = await self._get("/v3/weather/weatherInfo", {"city": city, "extensions": "all"})
        forecasts = data.get("forecasts") or []
        return forecasts[0] if forecasts else {"city": city, "casts": []}

    async def route(self, mode: str, origin: tuple[float, float], destination: tuple[float, float], city: str = "") -> dict[str, Any]:
        endpoints = {
            "driving": "/v3/direction/driving",
            "walking": "/v3/direction/walking",
            "bicycling": "/v4/direction/bicycling",
            "transit": "/v3/direction/transit/integrated",
        }
        params: dict[str, Any] = {
            "origin": f"{origin[0]},{origin[1]}",
            "destination": f"{destination[0]},{destination[1]}",
        }
        if mode == "transit":
            params["city"] = city
            params["strategy"] = 0
        data = await self._get(endpoints.get(mode, endpoints["walking"]), params)
        route = data.get("route") or {}
        paths = route.get("paths") or route.get("transits") or []
        if not paths:
            raise RuntimeError("路线未找到")
        first = paths[0]
        try:
            minutes = round(int(float(first.get("duration", 0))) / 60)
            distance_km = round(int(float(first.get("distance", 0))) / 1000, 2)
        except (TypeError, ValueError) as exc:
            raise RuntimeError("高德路线返回格式异常") from exc
        return {"minutes": minutes, "distance_km": distance_km, "raw": first}


def get_amap_client() -> AmapClient:
    """按当前 WhimNote settings 构造客户端（key 可空）。"""
    return AmapClient()


def estimate_route(origin: tuple[float, float] | None, destination: tuple[float, float] | None, mode: str = "walking") -> dict[str, Any]:
    """无高德时的 Haversine 估算；缺坐标时使用保守默认估计并标记 estimated。"""
    if not origin or not destination:
        return {"minutes": 20, "distance_km": 1.5, "estimated": True}
    lon1, lat1 = origin
    lon2, lat2 = destination
    earth_km = 6371
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    value = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    distance = earth_km * 2 * asin(sqrt(value))
    speed = {"walking": 4.5, "bicycling": 15, "driving": 25, "transit": 20}.get(mode, 4.5)
    return {"minutes": max(5, round(distance / speed * 60)), "distance_km": round(distance, 2), "estimated": True}
