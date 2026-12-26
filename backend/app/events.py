"""进程内事件总线：把总结/消息/标签等状态变化推给 SSE 订阅者，并保留一小段环形历史供断线回放。

单进程部署（uvicorn 默认单 worker + 同进程 job worker）下工作；从任何线程 publish 都安全。"""

import asyncio
import json
import threading
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable

from .config import get_settings
from .db import now

_lock = threading.Lock()
_event_id = 0
_ring: deque[dict[str, Any]] = deque(maxlen=500)


@dataclass(eq=False)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue
    session_id: str | None


_subscribers: set[_Subscriber] = set()


def _ensure_ring_size() -> None:
    global _ring
    try:
        size = max(100, int(get_settings().sse_replay_size))
    except Exception:  # noqa: BLE001 - 配置异常时退回默认值
        size = 500
    if _ring.maxlen != size:
        _ring = deque(list(_ring)[-size:], maxlen=size)


def publish(event_type: str, *, session_id: str | None = None, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """发布一个事件；即使当前没有订阅者也会进入环形缓冲。"""
    global _event_id
    with _lock:
        _ensure_ring_size()
        _event_id += 1
        event: dict[str, Any] = {
            "id": _event_id,
            "type": str(event_type),
            "session_id": session_id,
            "ts": now(),
            "data": data or {},
        }
        _ring.append(event)
        subscribers = list(_subscribers)
    for sub in subscribers:
        if sub.session_id and event["session_id"] != sub.session_id:
            continue
        try:
            sub.loop.call_soon_threadsafe(_put_latest, sub.queue, event)
        except RuntimeError:
            # 事件循环已关闭（关闭服务/测试结束）；忽略该订阅者。
            pass
    return event


def _put_latest(queue: asyncio.Queue, event: dict[str, Any]) -> None:
    try:
        queue.put_nowait(event)
    except asyncio.QueueFull:
        # 消费过慢：丢弃最旧的事件，保证不阻塞发布方。
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            pass


def subscribe(session_id: str | None = None) -> tuple[asyncio.Queue, Callable[[], None]]:
    """订阅事件；session_id 非空时只接收该会话的事件。返回队列与取消订阅函数。"""
    loop = asyncio.get_running_loop()
    sub = _Subscriber(loop=loop, queue=asyncio.Queue(maxsize=1000), session_id=session_id or None)
    with _lock:
        _subscribers.add(sub)

    def unsubscribe() -> None:
        with _lock:
            _subscribers.discard(sub)

    return sub.queue, unsubscribe


def recent_events(session_id: str | None = None, *, after_id: int = 0, limit: int = 100) -> list[dict[str, Any]]:
    """读取环形缓冲中的事件（供 SSE 回放、调试与 Agent 追赶）。"""
    limit = max(1, min(int(limit), 500))
    with _lock:
        events = [event for event in list(_ring) if event["id"] > int(after_id or 0)]
    if session_id:
        events = [event for event in events if event.get("session_id") == session_id]
    return events[-limit:]


def latest_event_id() -> int:
    with _lock:
        return _event_id


def subscriber_count() -> int:
    with _lock:
        return len(_subscribers)


def reset() -> None:
    """清空环形缓冲与事件编号（仅测试使用）。"""
    global _event_id
    with _lock:
        _ring.clear()
        _event_id = 0
        _subscribers.clear()


def format_sse(event: dict[str, Any]) -> str:
    return (
        f"id: {event['id']}\n"
        f"event: {event['type']}\n"
        f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"
    )