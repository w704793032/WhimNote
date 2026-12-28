"""v0.6 检索索引写入钩子：主流程不因索引失败而失败；rebuild_all 可兜底重建。"""
from __future__ import annotations


def index_message(message_id: str) -> None:
    try:
        from .memory.index import index_message as _index
        _index(message_id)
    except Exception:
        pass


def index_agent_message(message_id: str) -> None:
    try:
        from .memory.index import index_agent_message as _index
        _index(message_id)
    except Exception:
        pass


def index_summary(session_id: str) -> None:
    try:
        from .memory.index import index_summary as _index
        _index(session_id)
    except Exception:
        pass


def rebuild_all() -> None:
    try:
        from .memory.index import rebuild_all as _rebuild
        _rebuild()
    except Exception:
        pass
