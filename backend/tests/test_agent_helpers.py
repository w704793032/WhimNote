"""Agent 测试公共夹具：隔离 DB 的裸 FastAPI app + 可注入的 life/memory/travel 假 service（离线、确定性）。"""
from __future__ import annotations

import sys
import types
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture(scope="session")
def agent_db():
    """初始化隔离临时 DB（conftest 已设置 DATABASE_PATH 等环境变量）。"""
    from app.db import init_db
    init_db()
    return True


@pytest.fixture(scope="session")
def agent_client(agent_db):
    """只挂 api_agent.router 的裸 app：不依赖 main.py 的其他域模块与 job worker。"""
    from app.api_agent import router

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        yield client


class FakeServices:
    """按契约 §2/§3/§4 签名实现的内存版 service，供 tools / runtime / inbox 离线测试。"""

    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {}
        self.reminders: dict[str, dict[str, Any]] = {}
        self.events: dict[str, dict[str, Any]] = {}
        self.memories: dict[str, dict[str, Any]] = {}
        self.trips: dict[str, dict[str, Any]] = {}
        self.trip_calls: list[dict[str, Any]] = []
        self.trip_apply_calls: list[dict[str, Any]] = []
        self.indexed: list[tuple[str, str]] = []
        self.search_results: list[dict[str, Any]] = []
        self.recall_result: dict[str, Any] = {
            "query": "", "answer": "没有找到相关记录。", "found": False, "citations": [], "evidence_count": 0,
        }
        self._seq = 0
        self._counters: dict[str, int] = {}

    # -- 内部序号/ID --
    def _ts(self) -> int:
        self._seq += 1
        return 1_700_000_000 + self._seq

    def _new_id(self, prefix: str) -> str:
        self._counters[prefix] = self._counters.get(prefix, 0) + 1
        return f"{prefix}_{self._counters[prefix]}"

    # -- life.tasks --
    def list_tasks(self, view: str = "all", date_from: Any = None, date_to: Any = None) -> list[dict[str, Any]]:
        rows = [dict(row) for row in self.tasks.values()]
        if view == "done":
            return [row for row in rows if row["status"] == "done"]
        if view in ("promise", "waiting"):
            return [row for row in rows if row["kind"] == view and row["status"] not in ("done", "cancelled")]
        return [row for row in rows if row["status"] != "cancelled"]

    def get_task(self, id: str) -> dict[str, Any] | None:
        row = self.tasks.get(id)
        return dict(row) if row is not None else None

    def create_task(self, data: dict[str, Any]) -> dict[str, Any]:
        title = str(data.get("title") or "").strip()
        if not title:
            raise ValueError("标题不能为空")
        kind = data.get("kind") or "task"
        if kind not in ("task", "promise", "waiting"):
            raise ValueError(f"不支持的 kind: {kind}")
        status = data.get("status") or "todo"
        priority = int(data.get("priority", 1))
        if priority < 0 or priority > 2:
            raise ValueError("priority 必须在 0..2")
        ts = self._ts()
        tid = self._new_id("TASK")
        row = {
            "id": tid, "title": title, "detail": str(data.get("detail") or ""), "kind": kind, "status": status,
            "priority": priority, "due_at": data.get("due_at"), "counterparty": str(data.get("counterparty") or ""),
            "project": str(data.get("project") or ""), "source_refs": list(data.get("source_refs") or []),
            "created_at": ts, "updated_at": ts, "completed_at": ts if status == "done" else None,
        }
        self.tasks[tid] = row
        return dict(row)

    def _finish_task_reminders(self, task_id: str) -> None:
        for reminder in self.reminders.values():
            if reminder.get("task_id") == task_id and reminder["status"] == "scheduled":
                reminder["status"] = "done"
                reminder["updated_at"] = self._ts()

    def update_task(self, id: str, patch: dict[str, Any]) -> dict[str, Any]:
        row = self.tasks.get(id)
        if row is None:
            raise ValueError(f"任务不存在: {id}")
        allowed = ("title", "detail", "kind", "status", "priority", "due_at", "counterparty", "project", "source_refs", "completed_at")
        for key, value in patch.items():
            if key not in allowed:
                continue
            if key == "title" and not str(value or "").strip():
                raise ValueError("标题不能为空")
            row[key] = value
        if "priority" in patch:
            row["priority"] = int(row["priority"])
        if "status" in patch:
            if row["status"] == "done" and not row.get("completed_at"):
                row["completed_at"] = self._ts()
            elif row["status"] != "done":
                row["completed_at"] = None
            if row["status"] in ("done", "cancelled"):
                self._finish_task_reminders(id)
        row["updated_at"] = self._ts()
        return dict(row)

    def delete_task(self, id: str) -> dict[str, Any]:
        row = self.tasks.get(id)
        if row is None:
            raise ValueError(f"任务不存在: {id}")
        row["status"] = "cancelled"
        row["updated_at"] = self._ts()
        self._finish_task_reminders(id)
        return dict(row)

    # -- life.reminders --
    def list_reminders(self, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.reminders.values()]
        if status:
            rows = [r for r in rows if r["status"] == status]
        return rows[:limit]

    def get_reminder(self, id: str) -> dict[str, Any] | None:
        row = self.reminders.get(id)
        return dict(row) if row is not None else None

    def create_reminder(self, data: dict[str, Any]) -> dict[str, Any]:
        text = str(data.get("text") or "").strip()
        if not text:
            raise ValueError("提醒内容不能为空")
        remind_at = data.get("remind_at")
        if remind_at in (None, ""):
            raise ValueError("remind_at 不能为空")
        ts = self._ts()
        rid = self._new_id("REM")
        row = {
            "id": rid, "text": text, "remind_at": int(remind_at), "timezone": data.get("timezone") or "Asia/Shanghai",
            "recurrence_rule": data.get("recurrence_rule") or "", "task_id": data.get("task_id"), "event_id": data.get("event_id"),
            "status": "scheduled", "next_fire_at": int(remind_at), "last_fired_at": None,
            "channels": list(data.get("channels") or ["in_app"]), "source_refs": list(data.get("source_refs") or []),
            "created_at": ts, "updated_at": ts,
        }
        self.reminders[rid] = row
        return dict(row)

    def update_reminder(self, id: str, patch: dict[str, Any]) -> dict[str, Any]:
        row = self.reminders.get(id)
        if row is None:
            raise ValueError(f"提醒不存在: {id}")
        for key in ("text", "remind_at", "timezone", "recurrence_rule", "task_id", "event_id", "status", "next_fire_at", "source_refs"):
            if key in patch:
                row[key] = patch[key]
        row["updated_at"] = self._ts()
        return dict(row)

    def delete_reminder(self, id: str) -> dict[str, Any]:
        row = self.reminders.get(id)
        if row is None:
            raise ValueError(f"提醒不存在: {id}")
        row["status"] = "dismissed"
        row["updated_at"] = self._ts()
        return dict(row)

    # -- life.calendar_service --
    def list_events(self, from_ts: int | None = None, to_ts: int | None = None) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.events.values()]
        if from_ts is not None:
            rows = [r for r in rows if r["end_at"] > from_ts]
        if to_ts is not None:
            rows = [r for r in rows if r["start_at"] < to_ts]
        return sorted(rows, key=lambda r: r["start_at"])

    def get_event(self, id: str) -> dict[str, Any] | None:
        row = self.events.get(id)
        return dict(row) if row is not None else None

    def create_event(self, data: dict[str, Any]) -> dict[str, Any]:
        title = str(data.get("title") or "").strip()
        if not title:
            raise ValueError("日程标题不能为空")
        start_at = data.get("start_at")
        end_at = data.get("end_at")
        if start_at in (None, "") or end_at in (None, ""):
            raise ValueError("start_at/end_at 不能为空")
        if int(end_at) < int(start_at):
            raise ValueError("end_at 不能早于 start_at")
        ts = self._ts()
        eid = self._new_id("EVT")
        row = {
            "id": eid, "title": title, "start_at": int(start_at), "end_at": int(end_at),
            "all_day": int(bool(data.get("all_day") or 0)), "timezone": data.get("timezone") or "Asia/Shanghai",
            "location": str(data.get("location") or ""), "notes": str(data.get("notes") or ""),
            "source_refs": list(data.get("source_refs") or []), "trip_id": data.get("trip_id"), "trip_version": data.get("trip_version"),
            "created_at": ts, "updated_at": ts,
        }
        self.events[eid] = row
        return dict(row)

    def update_event(self, id: str, patch: dict[str, Any]) -> dict[str, Any]:
        row = self.events.get(id)
        if row is None:
            raise ValueError(f"日程不存在: {id}")
        candidate = dict(row)
        for key in ("title", "start_at", "end_at", "all_day", "timezone", "location", "notes", "source_refs", "trip_id", "trip_version"):
            if key in patch:
                candidate[key] = patch[key]
        if int(candidate["end_at"]) < int(candidate["start_at"]):
            raise ValueError("end_at 不能早于 start_at")
        candidate["updated_at"] = self._ts()
        self.events[id] = candidate
        return dict(candidate)

    def delete_event(self, id: str) -> dict[str, Any]:
        row = self.events.pop(id, None)
        if row is None:
            raise ValueError(f"日程不存在: {id}")
        return dict(row)

    def find_conflicts(self, start_at: int, end_at: int, exclude_id: str | None = None) -> list[dict[str, Any]]:
        out = []
        for row in self.events.values():
            if exclude_id and row["id"] == exclude_id:
                continue
            if int(row["start_at"]) < int(end_at) and int(row["end_at"]) > int(start_at):
                out.append(dict(row))
        return out

    # -- memory.memories --
    def list_memories(self, status: str = "active", subject: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.memories.values() if (not status or r["status"] == status)]
        return rows

    def get_memory(self, id: str) -> dict[str, Any] | None:
        row = self.memories.get(id)
        return dict(row) if row is not None else None

    def create_memory(self, data: dict[str, Any]) -> dict[str, Any]:
        content = str(data.get("content") or "").strip()
        if not content:
            raise ValueError("记忆内容不能为空")
        kind = data.get("kind") or "fact"
        if kind not in ("fact", "preference"):
            raise ValueError(f"不支持的记忆 kind: {kind}")
        ts = self._ts()
        mid = self._new_id("MEM")
        row = {
            "id": mid, "kind": kind, "subject": str(data.get("subject") or ""), "content": content,
            "valid_from": data.get("valid_from"), "valid_until": data.get("valid_until"), "status": "active",
            "source_refs": list(data.get("source_refs") or []), "created_at": ts, "updated_at": ts,
        }
        self.memories[mid] = row
        return dict(row)

    def update_memory(self, id: str, patch: dict[str, Any]) -> dict[str, Any]:
        row = self.memories.get(id)
        if row is None:
            raise ValueError(f"记忆不存在: {id}")
        if "content" in patch and str(patch["content"]).strip() != row["content"]:
            row["status"] = "superseded"
            row["updated_at"] = self._ts()
            new_id = self._new_id("MEM")
            new = dict(row)
            new["id"] = new_id
            new["status"] = "active"
            new["created_at"] = new["updated_at"] = self._ts()
            for key in ("kind", "subject", "content", "valid_from", "valid_until", "source_refs"):
                if key in patch:
                    new[key] = patch[key]
            self.memories[new_id] = new
            return dict(new)
        for key in ("kind", "subject", "content", "valid_from", "valid_until", "source_refs", "status"):
            if key in patch:
                row[key] = patch[key]
        row["updated_at"] = self._ts()
        return dict(row)

    def delete_memory(self, id: str) -> dict[str, Any]:
        row = self.memories.get(id)
        if row is None:
            raise ValueError(f"记忆不存在: {id}")
        row["status"] = "deleted"
        row["updated_at"] = self._ts()
        return dict(row)

    # -- life.today --
    def build_today(self, date_key: str | None = None) -> dict[str, Any]:
        from app.timeutil import local_date
        date = date_key or local_date()
        return {
            "date": date, "timezone": "Asia/Shanghai", "events": self.list_events(),
            "tasks_due": self.list_tasks(), "tasks_overdue": [], "waiting": [],
            "reminders_due": self.list_reminders(), "pending_changes": [],
            "brief": {"id": "BRIEF_1", "kind": "daily", "date_key": date, "content": {}, "md": f"今日简报 {date}"},
        }

    # -- memory.index / memory.recall --
    def index_message(self, message_id: str) -> None:
        self.indexed.append(("message", message_id))

    def index_agent_message(self, message_id: str) -> None:
        self.indexed.append(("agent", message_id))

    def search(self, query: str, *, types: Any = None, date_from: Any = None, date_to: Any = None, limit: Any = 10) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.search_results]
        if types:
            wanted = types if isinstance(types, (list, tuple, set)) else [types]
            rows = [r for r in rows if r.get("doc_type") in wanted]
        return rows[: int(limit or 10)]

    async def recall_answer(self, query: str, *, types: Any = None, date_from: Any = None, date_to: Any = None) -> dict[str, Any]:
        result = dict(self.recall_result)
        result["query"] = query
        return result

    # -- travel.service --
    def list_trips(self, status: str | None = None) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.trips.values()]
        if status:
            rows = [r for r in rows if r["status"] == status]
        return rows

    def get_trip_summary(self, trip_id: str) -> dict[str, Any] | None:
        trip = self.trips.get(trip_id)
        if trip is None:
            return None
        return {"trip": dict(trip), "itinerary": None, "version": trip.get("current_version", 0), "status": trip["status"]}

    def create_trip_from_brief(self, brief: dict[str, Any], *, title: str | None = None, source_refs: list[Any] | None = None, auto_start: bool = True) -> dict[str, Any]:
        destination = str(brief.get("destination") or "").strip()
        if not destination:
            raise ValueError("destination 不能为空")
        self.trip_calls.append({"brief": dict(brief), "title": title, "source_refs": list(source_refs or []), "auto_start": auto_start})
        ts = self._ts()
        trip_id = self._new_id("TRIP")
        trip = {
            "id": trip_id, "title": title or f"{destination}之旅", "destination": destination,
            "departure_city": str(brief.get("departure_city") or ""), "start_date": str(brief.get("start_date") or "2026-12-27"),
            "days": int(brief.get("days") or 3), "status": "planning" if auto_start else "draft",
            "brief": dict(brief), "source_refs": list(source_refs or []), "current_version": 0, "applied_version": 0,
            "created_at": ts, "updated_at": ts,
        }
        self.trips[trip_id] = trip
        result: dict[str, Any] = {"trip": dict(trip), "thread_id": f"THREAD_{trip_id}"}
        if auto_start:
            result["job_id"] = f"JOB_{trip_id}"
        return result

    def apply_trip_to_calendar(self, trip_id: str, *, version: int | None = None, days: list[int] | None = None) -> dict[str, Any]:
        from app import changes
        trip = self.trips.get(trip_id)
        if trip is None:
            raise ValueError(f"行程不存在: {trip_id}")
        self.trip_apply_calls.append({"trip_id": trip_id, "version": version, "days": days})
        start_at = 1_800_000_000
        return changes.create_change_set(
            origin="assistant",
            items=[{"action": "create", "object_type": "calendar_event", "after": {
                "title": f"行程：{trip['title']} Day 1", "start_at": start_at, "end_at": start_at + 3600, "all_day": 0,
                "timezone": "Asia/Shanghai", "location": trip["destination"], "notes": "",
            }}],
            title=f"行程加入日历：{trip['title']}",
            summary_md="- 将行程日程加入日历（待确认）",
            apply_now=False,
        )


def build_fake_modules(services: FakeServices) -> dict[str, types.ModuleType]:
    """构造 app.life.* / app.memory.* / app.travel.* 假模块，由 monkeypatch.setitem(sys.modules, ...) 注入。"""
    life = types.ModuleType("app.life"); life.__path__ = []  # type: ignore[attr-defined]
    tasks = types.ModuleType("app.life.tasks")
    for name in ("list_tasks", "get_task", "create_task", "update_task", "delete_task"):
        setattr(tasks, name, getattr(services, name))
    reminders = types.ModuleType("app.life.reminders")
    for name in ("list_reminders", "get_reminder", "create_reminder", "update_reminder", "delete_reminder"):
        setattr(reminders, name, getattr(services, name))
    calendar_service = types.ModuleType("app.life.calendar_service")
    for name in ("list_events", "get_event", "create_event", "update_event", "delete_event", "find_conflicts"):
        setattr(calendar_service, name, getattr(services, name))
    today = types.ModuleType("app.life.today")
    today.build_today = services.build_today  # type: ignore[attr-defined]
    life.tasks = tasks  # type: ignore[attr-defined]
    life.reminders = reminders  # type: ignore[attr-defined]
    life.calendar_service = calendar_service  # type: ignore[attr-defined]
    life.today = today  # type: ignore[attr-defined]

    memory = types.ModuleType("app.memory"); memory.__path__ = []  # type: ignore[attr-defined]
    memories = types.ModuleType("app.memory.memories")
    for name in ("list_memories", "get_memory", "create_memory", "update_memory", "delete_memory"):
        setattr(memories, name, getattr(services, name))
    index = types.ModuleType("app.memory.index")
    index.index_message = services.index_message  # type: ignore[attr-defined]
    index.index_agent_message = services.index_agent_message  # type: ignore[attr-defined]
    index.search = services.search  # type: ignore[attr-defined]
    recall = types.ModuleType("app.memory.recall")
    recall.answer = services.recall_answer  # type: ignore[attr-defined]
    memory.memories = memories  # type: ignore[attr-defined]
    memory.index = index  # type: ignore[attr-defined]
    memory.recall = recall  # type: ignore[attr-defined]

    travel = types.ModuleType("app.travel"); travel.__path__ = []  # type: ignore[attr-defined]
    service = types.ModuleType("app.travel.service")
    service.list_trips = services.list_trips  # type: ignore[attr-defined]
    service.get_trip_summary = services.get_trip_summary  # type: ignore[attr-defined]
    service.create_trip_from_brief = services.create_trip_from_brief  # type: ignore[attr-defined]
    service.apply_trip_to_calendar = services.apply_trip_to_calendar  # type: ignore[attr-defined]
    travel.service = service  # type: ignore[attr-defined]

    return {
        "app.life": life, "app.life.tasks": tasks, "app.life.reminders": reminders,
        "app.life.calendar_service": calendar_service, "app.life.today": today,
        "app.memory": memory, "app.memory.memories": memories, "app.memory.index": index, "app.memory.recall": recall,
        "app.travel": travel, "app.travel.service": service,
    }


@pytest.fixture
def fake_services(monkeypatch):
    services = FakeServices()
    for name, module in build_fake_modules(services).items():
        monkeypatch.setitem(sys.modules, name, module)
    return services
