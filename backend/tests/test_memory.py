"""v0.6 memory 域测试：记忆 CRUD/纠正/忘记、统一索引（FTS5 + LIKE + 自然语言问句）、带引用回忆与 API。"""
from __future__ import annotations

import asyncio
import json
import time
import uuid

import pytest

from app import changes, events, prompts, timeutil
from app.db import next_ulid, now, read_conn, write_tx
from app.memory import index, memories, recall


# ---------------------------------------------------------------------------
# 隔离夹具：所有写入行与索引文档都登记，测试结束清理，避免污染同 session 的其它测试
# ---------------------------------------------------------------------------

class MemoryEnv:
    def __init__(self) -> None:
        self.session_ids: set[str] = set()
        self.message_ids: set[str] = set()
        self.artifact_ids: set[str] = set()
        self.memory_ids: set[str] = set()
        self.thread_ids: set[str] = set()
        self.agent_message_ids: set[str] = set()
        self.trip_ids: set[str] = set()
        self.trip_version_ids: set[str] = set()
        self.change_ids: set[str] = set()
        self.docs: set[tuple[str, str]] = set()

    def track_memory(self, memory_id: str) -> None:
        self.memory_ids.add(memory_id)

    def create_session(self, title: str) -> str:
        sid = next_ulid()
        ts = now()
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO capture_session (id, owner_id, title, status, started_at, created_at, updated_at) "
                "VALUES (?, 'local', ?, 'archived', ?, ?, ?)",
                (sid, title, ts, ts, ts),
            )
        self.session_ids.add(sid)
        return sid

    def set_session_head(self, session_id: str, artifact_id: str) -> None:
        with write_tx() as conn:
            conn.execute(
                "UPDATE capture_session SET head_artifact_id = ? WHERE id = ?", (artifact_id, session_id)
            )

    def create_message(
        self,
        session_id: str | None,
        text: str,
        *,
        derived_text: str = "",
        source_title: str = "",
        status: str = "ready",
        inbox_state: str = "kept",
        created_at: int | None = None,
    ) -> str:
        mid = next_ulid()
        ts = int(created_at if created_at is not None else now())
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO message (id, owner_id, capture_session_id, seq, role, kind, text, derived_text, "
                "source_title, inbox_state, status, created_at, updated_at) "
                "VALUES (?, 'local', ?, NULL, 'user', 'text', ?, ?, ?, ?, ?, ?, ?)",
                (mid, session_id, text, derived_text, source_title, inbox_state, status, ts, ts),
            )
        self.message_ids.add(mid)
        return mid

    def create_artifact(
        self,
        session_id: str,
        *,
        md: str = "",
        version: int = 1,
        status: str = "ready",
        content: dict | None = None,
        created_at: int | None = None,
        kind: str = "rolling_draft",
        set_head: bool = False,
    ) -> str:
        aid = next_ulid()
        ts = int(created_at if created_at is not None else now())
        content_json = json.dumps(content if content is not None else {}, ensure_ascii=False)
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO summary_artifact (id, owner_id, scope, target_id, kind, version, status, content_json, "
                "md, source_refs_json, created_at) VALUES (?, 'local', 'session', ?, ?, ?, ?, ?, ?, '[]', ?)",
                (aid, session_id, kind, version, status, content_json, md, ts),
            )
        self.artifact_ids.add(aid)
        if set_head:
            self.set_session_head(session_id, aid)
        return aid

    def create_memory(self, data: dict) -> dict:
        memory = memories.create_memory(data)
        self.track_memory(memory["id"])
        return memory

    def insert_memory_raw(
        self,
        *,
        content: str,
        subject: str = "",
        kind: str = "fact",
        status: str = "active",
        source_refs: list | None = None,
        created_at: int | None = None,
    ) -> str:
        mid = next_ulid()
        ts = int(created_at if created_at is not None else now())
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO memory_item (id, owner_id, kind, subject, content, valid_from, valid_until, status, "
                "source_refs_json, created_at, updated_at) VALUES (?, 'local', ?, ?, ?, NULL, NULL, ?, ?, ?, ?)",
                (mid, kind, subject, content, status, json.dumps(source_refs or [], ensure_ascii=False), ts, ts),
            )
        self.memory_ids.add(mid)
        return mid

    def create_agent_dialog(
        self, thread_title: str, user_content: str, assistant_content: str | None = None
    ) -> tuple[str, str, str | None]:
        thread_id = next_ulid()
        ts = now()
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO agent_thread (id, owner_id, kind, title, created_at, updated_at) "
                "VALUES (?, 'local', 'assistant', ?, ?, ?)",
                (thread_id, thread_title, ts, ts),
            )
        self.thread_ids.add(thread_id)
        user_id = next_ulid()
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO agent_message (id, owner_id, thread_id, role, content_md, created_at) "
                "VALUES (?, 'local', ?, 'user', ?, ?)",
                (user_id, thread_id, user_content, ts + 1),
            )
        self.agent_message_ids.add(user_id)
        assistant_id: str | None = None
        if assistant_content is not None:
            assistant_id = next_ulid()
            with write_tx() as conn:
                conn.execute(
                    "INSERT INTO agent_message (id, owner_id, thread_id, role, content_md, created_at) "
                    "VALUES (?, 'local', ?, 'assistant', ?, ?)",
                    (assistant_id, thread_id, assistant_content, ts + 2),
                )
            self.agent_message_ids.add(assistant_id)
        return thread_id, user_id, assistant_id

    def create_trip(
        self,
        title: str,
        brief: dict,
        *,
        itinerary: dict | None = None,
        reply_md: str = "",
        created_at: int | None = None,
    ) -> str:
        trip_id = next_ulid()
        version_id = next_ulid()
        ts = int(created_at if created_at is not None else now())
        with write_tx() as conn:
            conn.execute(
                "INSERT INTO trip (id, owner_id, title, destination, departure_city, start_date, days, status, "
                "brief_json, source_refs_json, current_version, current_version_id, created_at, updated_at) "
                "VALUES (?, 'local', ?, ?, ?, ?, ?, 'planned', ?, '[]', 1, ?, ?, ?)",
                (
                    trip_id,
                    title,
                    str(brief.get("destination") or ""),
                    str(brief.get("departure_city") or ""),
                    str(brief.get("start_date") or ""),
                    int(brief.get("days") or 1),
                    json.dumps(brief, ensure_ascii=False),
                    version_id,
                    ts,
                    ts,
                ),
            )
            conn.execute(
                "INSERT INTO trip_version (id, trip_id, version, itinerary_json, reply_md, message, created_at) "
                "VALUES (?, ?, 1, ?, ?, '', ?)",
                (version_id, trip_id, json.dumps(itinerary or {}, ensure_ascii=False), reply_md, ts),
            )
        self.trip_ids.add(trip_id)
        self.trip_version_ids.add(version_id)
        return trip_id

    def upsert_doc(
        self,
        doc_type: str,
        doc_id: str,
        title: str,
        text: str,
        *,
        session_id: str | None = None,
        created_at: int | None = None,
        source_refs: list | None = None,
    ) -> None:
        index.upsert_doc(
            doc_type, doc_id, title, text, session_id=session_id, created_at=created_at, source_refs=source_refs
        )
        self.docs.add((doc_type, str(doc_id)))

    def cleanup(self) -> None:
        all_docs: set[tuple[str, str]] = set(self.docs)
        all_docs.update(("message", mid) for mid in self.message_ids)
        all_docs.update(("summary", sid) for sid in self.session_ids)
        all_docs.update(("memory", mid) for mid in self.memory_ids)
        all_docs.update(("agent", mid) for mid in self.agent_message_ids)
        all_docs.update(("trip", tid) for tid in self.trip_ids)
        with write_tx() as conn:
            for doc_type, doc_id in all_docs:
                row = conn.execute(
                    "SELECT id FROM search_doc WHERE doc_type = ? AND doc_id = ?", (doc_type, doc_id)
                ).fetchone()
                if row is not None:
                    conn.execute("DELETE FROM search_fts WHERE rowid = ?", (int(row["id"]),))
                    conn.execute("DELETE FROM search_doc WHERE id = ?", (int(row["id"]),))
            for table, ids in (
                ("change_set", self.change_ids),
                ("agent_message", self.agent_message_ids),
                ("agent_thread", self.thread_ids),
                ("trip_version", self.trip_version_ids),
                ("trip", self.trip_ids),
                ("memory_item", self.memory_ids),
                ("summary_artifact", self.artifact_ids),
                ("message", self.message_ids),
                ("capture_session", self.session_ids),
            ):
                for item_id in ids:
                    conn.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))


@pytest.fixture
def env(client):
    helper = MemoryEnv()
    yield helper
    helper.cleanup()


def _token() -> str:
    return uuid.uuid4().hex[:8]


def _ids(results: list[dict], doc_type: str | None = None) -> set[str]:
    # 记忆列表返回 id，搜索返回 doc_id：两者都兼容，便于断言。
    return {r.get("doc_id") or r.get("id") for r in results if doc_type is None or r.get("doc_type") == doc_type}


# ---------------------------------------------------------------------------
# 记忆服务 / prompt / 校验
# ---------------------------------------------------------------------------

def test_prompt_and_memory_service_validation(env):
    prompt = prompts.load_prompt("recall_system")
    assert "used_indices" in prompt
    assert "evidence" in prompt
    assert "[n]" in prompt or "[1]" in prompt
    assert recall.RECALL_PROMPT_VERSION == "recall-v1"

    with pytest.raises(ValueError):
        memories.create_memory({"content": "   "})
    with pytest.raises(ValueError):
        memories.create_memory({"content": "x", "kind": "event"})
    with pytest.raises(ValueError):
        memories.create_memory({"content": "x", "valid_from": 200, "valid_until": 100})
    with pytest.raises(ValueError):
        memories.create_memory({"content": "x", "source_refs": "not-a-list"})
    with pytest.raises(ValueError):
        memories.create_memory({"content": "x", "valid_from": "不是时间"})
    assert memories.get_memory("NOPE-MEMORY") is None
    with pytest.raises(ValueError):
        memories.update_memory("NOPE-MEMORY", {"content": "x"})
    with pytest.raises(ValueError):
        memories.delete_memory("NOPE-MEMORY")
    with pytest.raises(ValueError):
        memories.list_memories(status="unknown")

    token = _token()
    start = timeutil.to_epoch("2026-01-01T00:00:00+08:00")
    memory = env.create_memory(
        {
            "kind": "preference",
            "subject": f"  筛选主体{token}  ",
            "content": f"  喜欢玄霜茶{token}  ",
            "valid_from": "2026-01-01T00:00:00+08:00",
            "valid_until": int(start) + 86400,
            "source_refs": [{"type": "message", "id": f"MSG-{token}", "quote": "原话"}],
        }
    )
    assert memory["subject"] == f"筛选主体{token}"
    assert memory["content"] == f"喜欢玄霜茶{token}"
    assert memory["status"] == "active"
    assert memory["valid_from"] == start and memory["valid_until"] == int(start) + 86400
    assert memory["source_refs"] == [{"type": "message", "id": f"MSG-{token}", "quote": "原话"}]

    assert memory["id"] in _ids(memories.list_memories(subject=f"筛选主体{token}"))
    assert memory["id"] in _ids(memories.list_memories(q=f"玄霜茶{token}"))
    assert memory["id"] not in _ids(memories.list_memories(q="完全不存在的筛选词xyz"))
    assert memories.get_memory(memory["id"]) == memory

    cleared = memories.update_memory(memory["id"], {"valid_until": None})
    assert cleared["valid_until"] is None
    assert cleared["content"] == memory["content"]
    with pytest.raises(ValueError):
        memories.update_memory(memory["id"], {"valid_from": 500, "valid_until": 100})


# ---------------------------------------------------------------------------
# 记忆 API：CRUD、校验、写后同步索引、事件
# ---------------------------------------------------------------------------

def test_memory_api_crud_index_sync_and_errors(env, client):
    token = _token()
    term_old = f"玄霜茶{token}"
    term_new = f"青岚露{token}"
    subject = f"苏禾{token}"
    subject_after = f"苏禾{token}新"

    created = client.post(
        "/api/memory",
        json={
            "id": "HACK-ID",
            "status": "deleted",
            "kind": "preference",
            "subject": subject,
            "content": f"喜欢{term_old}",
            "source_refs": [{"type": "message", "id": f"MSG-{token}", "quote": "喜欢玄霜茶"}],
            "ignored_extra": "ignored",
        },
    )
    assert created.status_code == 200, created.text
    memory = created.json()["memory"]
    env.track_memory(memory["id"])
    assert memory["id"] != "HACK-ID"
    assert memory["status"] == "active"
    assert memory["kind"] == "preference"
    assert memory["source_refs"] == [{"type": "message", "id": f"MSG-{token}", "quote": "喜欢玄霜茶"}]
    assert set(memory) == {
        "id", "kind", "subject", "content", "valid_from", "valid_until", "status",
        "source_refs", "created_at", "updated_at",
    }

    listed = client.get("/api/memory", params={"status": "active", "subject": subject})
    assert listed.status_code == 200
    assert memory["id"] in _ids(listed.json()["memories"])
    searched = client.get("/api/memory", params={"q": term_old})
    assert memory["id"] in _ids(searched.json()["memories"])

    # 写后同步索引：立即可检索（FTS >=3 字）
    search_resp = client.get("/api/search", params={"q": term_old})
    assert search_resp.status_code == 200, search_resp.text
    body = search_resp.json()
    assert body["query"] == term_old
    hit = next(r for r in body["results"] if r["doc_type"] == "memory" and r["doc_id"] == memory["id"])
    assert hit["title"] == f"记忆 · {subject}"
    assert term_old in hit["snippet"] or term_old in hit["text"]
    assert hit["source_refs"] == memory["source_refs"]
    assert isinstance(hit["score"], (int, float))

    # 非 content 字段原地 patch，不换行
    patched = client.patch(f"/api/memory/{memory['id']}", json={"subject": subject_after})
    assert patched.status_code == 200, patched.text
    patched_memory = patched.json()["memory"]
    assert patched_memory["id"] == memory["id"]
    assert patched_memory["subject"] == subject_after
    assert patched_memory["content"] == f"喜欢{term_old}"
    assert patched_memory["source_refs"] == memory["source_refs"]
    assert patched_memory["updated_at"] >= memory["updated_at"]

    # content 变化：旧行 superseded，新建 active 行返回新行；索引同步移除旧词、加入新词
    corrected = client.patch(f"/api/memory/{memory['id']}", json={"content": f"喜欢{term_new}"})
    assert corrected.status_code == 200, corrected.text
    new_memory = corrected.json()["memory"]
    env.track_memory(new_memory["id"])
    assert new_memory["id"] != memory["id"]
    assert new_memory["status"] == "active"
    assert new_memory["content"] == f"喜欢{term_new}"
    assert new_memory["subject"] == subject_after
    assert new_memory["valid_from"] is not None
    assert new_memory["source_refs"] == memory["source_refs"]
    assert memories.get_memory(memory["id"])["status"] == "superseded"

    assert new_memory["id"] in _ids(client.get("/api/search", params={"q": term_new}).json()["results"])
    old_search = client.get("/api/search", params={"q": term_old}).json()["results"]
    assert not ({memory["id"], new_memory["id"]} & _ids(old_search))
    assert memory["id"] in _ids(client.get("/api/memory", params={"status": "superseded", "subject": subject_after}).json()["memories"])
    assert new_memory["id"] in _ids(client.get("/api/memory", params={"status": "active", "subject": subject_after}).json()["memories"])
    assert memory["id"] not in _ids(client.get("/api/memory", params={"subject": subject_after}).json()["memories"])

    # 忘记：软删并移出索引
    deleted = client.delete(f"/api/memory/{new_memory['id']}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["memory"]["status"] == "deleted"
    assert memories.get_memory(new_memory["id"])["status"] == "deleted"
    assert not ({memory["id"], new_memory["id"]} & _ids(client.get("/api/search", params={"q": term_new}).json()["results"]))
    assert new_memory["id"] not in _ids(client.get("/api/memory", params={"subject": subject_after}).json()["memories"])
    all_rows = client.get("/api/memory", params={"status": "all", "subject": subject_after}).json()["memories"]
    statuses = {row["id"]: row["status"] for row in all_rows}
    assert statuses[memory["id"]] == "superseded" and statuses[new_memory["id"]] == "deleted"
    again = client.delete(f"/api/memory/{new_memory['id']}")
    assert again.status_code == 200 and again.json()["memory"]["status"] == "deleted"

    # 事件
    recent = [e for e in events.recent_events(limit=500) if e["type"] == "memory_changed"]
    assert any(e["data"].get("id") == memory["id"] for e in recent)
    assert any(e["data"].get("id") == new_memory["id"] for e in recent)

    # 错误形状
    assert client.post("/api/memory", json={"subject": "缺内容"}).status_code == 400
    assert client.post("/api/memory", json={"content": "x", "kind": "bad"}).status_code == 400
    assert client.patch("/api/memory/NOPE-MEMORY", json={"content": "x"}).status_code == 404
    assert client.delete("/api/memory/NOPE-MEMORY").status_code == 404
    assert client.patch(f"/api/memory/{memory['id']}", json={"content": "   "}).status_code == 400
    assert client.get("/api/memory", params={"status": "bogus"}).status_code == 400
    assert client.get("/api/search", params={"q": "x", "types": "bogus"}).status_code == 400


# ---------------------------------------------------------------------------
# 纠正 / 忘记后回忆结果随之改变
# ---------------------------------------------------------------------------

def test_memory_correction_and_forget_change_recall(env, client, monkeypatch):
    token = _token()
    old_phrase = f"{token}玄霜茶"
    new_phrase = f"{token}青岚露"
    subject = f"林泉{token}"

    created = client.post(
        "/api/memory",
        json={"kind": "preference", "subject": subject, "content": f"林泉喜欢{old_phrase}"},
    ).json()["memory"]
    env.track_memory(created["id"])

    calls: list[str] = []

    async def fake_chat_json(task, system, payload, **kwargs):
        calls.append(task)
        return {"answer": "林泉喜欢玄霜茶[1]。", "used_indices": [1]}

    monkeypatch.setattr(recall, "chat_json", fake_chat_json)

    before = asyncio.run(recall.answer(old_phrase, types=["memory"]))
    assert before["found"] is True
    assert any(c["doc_type"] == "memory" and c["doc_id"] == created["id"] for c in before["citations"])
    assert calls == ["recall_answer"]

    corrected = client.patch(
        f"/api/memory/{created['id']}", json={"content": f"林泉喜欢{new_phrase}"}
    ).json()["memory"]
    env.track_memory(corrected["id"])
    assert corrected["id"] != created["id"]

    calls.clear()
    old_after = asyncio.run(recall.answer(old_phrase, types=["memory"]))
    assert old_after["found"] is False
    assert old_after["citations"] == []
    assert old_after["evidence_count"] == 0
    assert "没有找到相关记录" in old_after["answer"]
    assert calls == []  # 无证据不调 LLM

    new_after = asyncio.run(recall.answer(new_phrase, types=["memory"]))
    assert new_after["found"] is True
    assert any(c["doc_id"] == corrected["id"] for c in new_after["citations"])
    assert calls == ["recall_answer"]

    deleted = client.delete(f"/api/memory/{corrected['id']}").json()["memory"]
    assert deleted["status"] == "deleted"
    calls.clear()
    forgotten = asyncio.run(recall.answer(new_phrase, types=["memory"]))
    assert forgotten["found"] is False and forgotten["citations"] == []
    assert "没有找到相关记录" in forgotten["answer"]
    assert calls == []

    remaining = memories.list_memories(status="all", subject=subject)
    assert {m["id"]: m["status"] for m in remaining}[created["id"]] == "superseded"


# ---------------------------------------------------------------------------
# change_set 纠正 + 撤销（走 lead 的 changes.py → our service）
# ---------------------------------------------------------------------------

def test_memory_change_set_update_and_undo(env):
    token = _token()
    old_phrase = f"{token}青岚花"
    new_phrase = f"{token}白露花"
    memory = env.create_memory({"kind": "preference", "subject": f"云岫{token}", "content": f"云岫喜欢{old_phrase}"})
    assert memory["id"] in _ids(index.search(old_phrase), "memory")

    change = changes.create_change_set(
        origin="assistant",
        items=[
            {
                "action": "update",
                "object_type": "memory_item",
                "object_id": memory["id"],
                "after": {"content": f"云岫喜欢{new_phrase}"},
            }
        ],
        apply_now=True,
    )
    env.change_ids.add(change["id"])
    assert change["status"] == "applied", change
    assert change["items"][0]["object_id"] == memory["id"]
    corrected_row = change["items"][0]["after"]
    env.track_memory(corrected_row["id"])
    assert corrected_row["id"] != memory["id"]
    assert memories.get_memory(memory["id"])["status"] == "superseded"
    assert memories.get_memory(corrected_row["id"])["status"] == "active"
    assert _ids(index.search(new_phrase)) == {corrected_row["id"]}
    assert memory["id"] not in _ids(index.search(old_phrase))

    undone = changes.undo_change_set(change["id"])
    assert undone["status"] == "undone"
    old_row = memories.get_memory(memory["id"])
    new_row = memories.get_memory(corrected_row["id"])
    assert old_row["status"] == "active"
    assert old_row["content"] == f"云岫喜欢{old_phrase}"
    assert new_row["status"] == "superseded"
    assert memory["id"] in _ids(index.search(old_phrase), "memory")
    assert corrected_row["id"] not in _ids(index.search(new_phrase), "memory")


# ---------------------------------------------------------------------------
# 统一索引：FTS5 trigram / 短词 LIKE / upsert 同步 / 过滤
# ---------------------------------------------------------------------------

def test_index_upsert_fts_like_sync_and_filters(env, monkeypatch):
    token = _token()
    doc_id = f"test-doc-{token}"
    doc_title = f"绛霄{token}秘闻"
    doc_text = f"喜欢绛霄，也喜欢{token}花，还喜欢{token}草。"

    calls = {"like": 0}
    original_like = index._run_like

    def counting_like(*args, **kwargs):
        calls["like"] += 1
        return original_like(*args, **kwargs)

    monkeypatch.setattr(index, "_run_like", counting_like)
    env.upsert_doc(
        "memory",
        doc_id,
        doc_title,
        doc_text,
        created_at=now(),
        source_refs=[{"type": "memory", "id": doc_id}],
    )

    # >=3 字：FTS trigram 命中，不走 LIKE
    long_results = index.search("喜欢绛霄")
    assert doc_id in _ids(long_results)
    assert calls["like"] == 0
    # <3 字：FTS 无法匹配，回退 LIKE
    short_results = index.search("绛霄")
    assert doc_id in _ids(short_results)
    assert calls["like"] == 1
    assert "绛霄" in short_results[0]["snippet"] or any("绛霄" in r["snippet"] for r in short_results)
    assert any(r["doc_id"] == doc_id and r["source_refs"] == [{"type": "memory", "id": doc_id}] for r in short_results)
    # 标题也进入 FTS（search_fts 文本 = title + text）
    assert doc_id in _ids(index.search(doc_title))

    with read_conn() as conn:
        doc_row = conn.execute(
            "SELECT id, text FROM search_doc WHERE doc_type = 'memory' AND doc_id = ?", (doc_id,)
        ).fetchone()
        assert doc_row is not None and doc_row["text"] == doc_text
        fts_row = conn.execute("SELECT rowid FROM search_fts WHERE rowid = ?", (int(doc_row["id"]),)).fetchone()
        assert fts_row is not None
        fts_hit = conn.execute(
            "SELECT rowid FROM search_fts WHERE search_fts MATCH ?", ('"喜欢绛霄"',)
        ).fetchall()
        assert int(doc_row["id"]) in {int(r["rowid"]) for r in fts_hit}
        old_pk = int(doc_row["id"])

    # 同 doc id 再 upsert：旧 fts/doc 行先删，旧词不再命中，只剩一行
    new_text = f"现在只喜欢{token}松，不再提旧事。"
    env.upsert_doc("memory", doc_id, doc_title, new_text, created_at=now())
    assert doc_id not in _ids(index.search("喜欢绛霄"))
    assert doc_id in _ids(index.search(f"{token}松"))
    with read_conn() as conn:
        count_doc = conn.execute(
            "SELECT COUNT(*) AS n FROM search_doc WHERE doc_type = 'memory' AND doc_id = ?", (doc_id,)
        ).fetchone()["n"]
        count_fts = conn.execute("SELECT COUNT(*) AS n FROM search_fts WHERE rowid = ?", (old_pk,)).fetchone()["n"]
    assert count_doc == 1 and count_fts == 0

    # 空文本 upsert 删除旧文档（即使 title 非空）
    env.upsert_doc("memory", doc_id, doc_title, "   ")
    with read_conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM search_doc WHERE doc_type = 'memory' AND doc_id = ?", (doc_id,)
        ).fetchone()["n"] == 0
        new_pk_row = conn.execute(
            "SELECT id FROM search_doc WHERE doc_type = 'memory' AND doc_id = ?", (doc_id,)
        ).fetchone()
    assert new_pk_row is None
    assert doc_id not in _ids(index.search(f"{token}松"))
    assert doc_id not in _ids(index.search(doc_title))
    env.docs.discard(("memory", doc_id))

    # 类型 / 日期 / limit 过滤
    shared = f"同游{token}印记"
    ts_now = int(time.time())
    doc_mem = f"filter-mem-{token}"
    doc_msg = f"filter-msg-{token}"
    env.upsert_doc("memory", doc_mem, "记忆过滤", shared, created_at=ts_now - 3600)
    env.upsert_doc("message", doc_msg, "消息过滤", shared, created_at=ts_now)
    only_memory = index.search(shared, types=["memory"], limit=50)
    assert doc_mem in _ids(only_memory) and doc_msg not in _ids(only_memory)
    assert {doc_mem, doc_msg} <= _ids(index.search(shared, types="memory,message", limit=50))
    today = timeutil.local_date(ts_now)
    same_day = index.search(shared, date_from=today, date_to=today, limit=50)
    assert {doc_mem, doc_msg} <= _ids(same_day)
    assert doc_mem not in _ids(index.search(shared, date_from=ts_now + 10, limit=50))
    assert doc_mem not in _ids(index.search(shared, date_to=ts_now - 7200, limit=50))
    assert len(index.search(shared, limit=1)) == 1

    with pytest.raises(ValueError):
        index.search(shared, types=["bogus"])
    with pytest.raises(ValueError):
        index.upsert_doc("bogus", "x", "t", "x")
    with pytest.raises(ValueError):
        index.upsert_doc("memory", "  ", "t", "x")


# ---------------------------------------------------------------------------
# rebuild_all：消息 / 最新 summary / active memory / agent user / trip
# ---------------------------------------------------------------------------

def test_rebuild_all_covers_all_sources_and_filters(env, client):
    token = _token()

    # 1) 全部 ready 消息（含 inbox new、standalone）；failed/deleted/空文本跳过
    session_id = env.create_session(f"星槎纪要{token}")
    ts_msg = now() - 120
    msg_ready = env.create_message(
        session_id,
        f"我们决定采用星槎{token}方案，预算四万元。",
        derived_text=f"星槎{token}补充说明",
        source_title=f"星槎{token}来源标题",
        created_at=ts_msg,
    )
    msg_failed = env.create_message(session_id, f"星槎失败{token}", status="failed", created_at=ts_msg)
    msg_empty = env.create_message(session_id, "", created_at=ts_msg)
    msg_inbox = env.create_message(None, f"星槎收件箱{token}", inbox_state="new", created_at=ts_msg + 1)

    # 2) 每场最新 summary：旧版不进索引；无 md 时用结构化文字
    env.create_artifact(session_id, md=f"旧版玉衡{token}摘要", version=1, created_at=ts_msg - 100)
    new_artifact = env.create_artifact(
        session_id,
        md=f"新版玉衡{token}摘要，包含星槎{token}决议。",
        version=2,
        created_at=ts_msg,
        set_head=True,
    )
    session2 = env.create_session(f"璇玑纪要{token}")
    env.create_artifact(
        session2,
        md="",
        version=1,
        created_at=ts_msg,
        content={
            "overview": f"璇玑{token}结构化摘要",
            "topics": [{"title": "主题", "points": [f"要点{token}"]}],
            "decisions": [f"决议{token}"],
            "action_items": [{"task": f"待办{token}", "owner": "小王"}],
        },
        set_head=True,
    )

    # 3) active memory 进索引；superseded/deleted 不进
    mem_active = env.insert_memory_raw(
        subject=f"瑶光{token}", content=f"瑶光{token}新记忆内容", status="active", created_at=ts_msg
    )
    mem_old = env.insert_memory_raw(content=f"瑶光{token}旧记忆内容", status="superseded", created_at=ts_msg)
    mem_deleted = env.insert_memory_raw(content=f"瑶光{token}已忘记忆内容", status="deleted", created_at=ts_msg)

    # 4) agent 用户消息进索引；assistant 不进
    _, agent_user, agent_assistant = env.create_agent_dialog(
        f"天枢线程{token}",
        f"天枢{token}用户说过的话",
        f"天枢{token}助手回复内容",
    )

    # 5) trip brief + 当前 itinerary + 说明
    trip_id = env.create_trip(
        f"蓬莱{token}行程",
        {
            "destination": "蓬莱",
            "departure_city": "青岛",
            "days": 2,
            "preferences": [f"蓬莱{token}仙境偏好"],
            "notes": f"蓬莱{token}旅行备注",
        },
        itinerary={
            "origin": "青岛",
            "days": 2,
            "day_plans": [
                {
                    "day": 1,
                    "date": "2026-05-01",
                    "weather": "晴",
                    "items": [
                        {
                            "place_name": f"蓬莱阁{token}",
                            "start_time": "09:00",
                            "end_time": "11:00",
                            "note": f"天风海涛{token}",
                        }
                    ],
                }
            ],
            "places": [{"name": f"蓬莱阁{token}"}],
        },
        reply_md=f"行程说明{token}：优先海边散步。",
        created_at=ts_msg,
    )

    count = index.rebuild_all()
    assert count >= 7
    assert count == index.count_docs()
    assert count == index.stats()["docs"]

    # message
    assert msg_ready in _ids(index.search(f"星槎{token}方案", limit=50), "message")
    assert msg_ready in _ids(index.search(f"星槎{token}来源标题", limit=50), "message")
    assert msg_ready in _ids(index.search(f"星槎{token}补充说明", limit=50), "message")
    assert msg_inbox in _ids(index.search(f"星槎收件箱{token}", limit=50), "message")
    assert msg_failed not in _ids(index.search(f"星槎失败{token}", limit=50))
    assert msg_empty not in _ids(index.search(f"星槎{token}方案", limit=50))
    # summary 最新
    assert session_id in _ids(index.search(f"新版玉衡{token}摘要", limit=50), "summary")
    assert session_id not in _ids(index.search(f"旧版玉衡{token}摘要", limit=50), "summary")
    assert session2 in _ids(index.search(f"璇玑{token}结构化摘要", limit=50), "summary")
    assert session2 in _ids(index.search(f"待办{token}", limit=50), "summary")
    # memory active
    assert mem_active in _ids(index.search(f"瑶光{token}新记忆内容", limit=50), "memory")
    assert mem_old not in _ids(index.search(f"瑶光{token}旧记忆内容", limit=50), "memory")
    assert mem_deleted not in _ids(index.search(f"瑶光{token}已忘记忆内容", limit=50), "memory")
    # agent user only
    assert agent_user in _ids(index.search(f"天枢{token}用户说过的话", limit=50), "agent")
    assert agent_assistant not in _ids(index.search(f"天枢{token}助手回复内容", limit=50), "agent")
    # trip
    assert trip_id in _ids(index.search(f"蓬莱阁{token}", limit=50), "trip")
    assert trip_id in _ids(index.search(f"天风海涛{token}", limit=50), "trip")
    assert trip_id in _ids(index.search(f"蓬莱{token}仙境偏好", limit=50), "trip")
    assert trip_id in _ids(index.search(f"行程说明{token}", limit=50), "trip")

    # types / 日期过滤
    summary_only = index.search(f"星槎{token}方案", types=["summary"], limit=50)
    assert msg_ready not in _ids(summary_only)
    message_only = index.search(f"星槎{token}方案", types=["message"], limit=50)
    assert msg_ready in _ids(message_only)
    today = timeutil.local_date(ts_msg)
    same_day = index.search(f"星槎{token}方案", date_from=today, date_to=today, limit=50)
    assert msg_ready in _ids(same_day)
    yesterday = timeutil.local_date(ts_msg - 86400)
    assert msg_ready not in _ids(index.search(f"星槎{token}方案", date_to=yesterday, limit=50))
    assert msg_ready not in _ids(index.search(f"星槎{token}方案", date_from=ts_msg + 10, limit=50))

    # API：stats / rebuild 返回契约形状
    stats_resp = client.get("/api/search/stats")
    assert stats_resp.status_code == 200
    assert stats_resp.json() == {"docs": index.count_docs()}
    rebuild_resp = client.post("/api/search/rebuild")
    assert rebuild_resp.status_code == 200, rebuild_resp.text
    indexed = rebuild_resp.json()["indexed"]
    assert indexed >= 7
    assert client.get("/api/search/stats").json()["docs"] == indexed
    assert msg_ready in _ids(index.search(f"星槎{token}方案", limit=50), "message")

    # 记录：新 summary 落库后手工 index_summary 会覆盖旧文档；确认旧 summary 文档已删
    with read_conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM search_doc WHERE doc_type = 'summary' AND doc_id = ?", (session_id,)
        ).fetchone()["n"] == 1
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM search_doc WHERE doc_type = 'trip' AND doc_id = ?", (trip_id,)
        ).fetchone()["n"] == 1
    assert new_artifact  # 仅用于确认夹具


# ---------------------------------------------------------------------------
# 自然语言问句召回（FTS/LIKE 直接匹配失败后走关键词 n-gram 松弛召回）
# ---------------------------------------------------------------------------

def test_natural_language_question_recall_and_no_evidence(env, client, monkeypatch):
    session_id = env.create_session("家庭记录")
    message_id = env.create_message(session_id, "我妈妈对花生过敏，她喜欢兰花。")
    env.create_message(session_id, "我妈妈对花粉过敏。", created_at=now() - 10)

    # 先走增量索引，再用 rebuild_all 验证重建后仍可召回
    index.index_message(message_id)
    assert message_id in _ids(index.search("花生过敏", limit=50))
    index.rebuild_all()

    for question in ("我妈对什么过敏？", "妈妈喜欢什么花？", "上次我妈说她喜欢什么花来着？"):
        results = index.search(question, limit=50)
        assert message_id in _ids(results), (question, results)
    nl_hit = next(r for r in index.search("我妈对什么过敏？", limit=50) if r["doc_id"] == message_id)
    assert nl_hit["snippet"]
    assert "过敏" in nl_hit["snippet"] or "我妈" in nl_hit["snippet"]

    # 关键词仍可命中：>=3 字 FTS、2 字 LIKE
    assert message_id in _ids(index.search("花生过敏", limit=50))
    assert message_id in _ids(index.search("兰花", limit=50))

    api_search = client.get("/api/search", params={"q": "我妈对什么过敏？", "limit": 20})
    assert api_search.status_code == 200
    assert message_id in _ids(api_search.json()["results"])

    # 真问题 → 有证据 → 调用 LLM 并校验引用
    calls: list[tuple[tuple, dict]] = []

    async def fake_chat_json(*args, **kwargs):
        calls.append((args, kwargs))
        return {"answer": "你妈妈对花生过敏[1]，喜欢兰花[1]。", "used_indices": [1]}

    monkeypatch.setattr(recall, "chat_json", fake_chat_json)
    result = asyncio.run(recall.answer("我妈对什么过敏？"))
    assert result["found"] is True
    assert result["query"] == "我妈对什么过敏？"
    assert result["evidence_count"] >= 1
    assert len(result["citations"]) == result["evidence_count"]
    assert any(c["doc_id"] == message_id for c in result["citations"])
    assert "[1]" in result["answer"] and "[1]" in result["answer"]
    assert calls and calls[0][0][0] == "recall_answer"
    task, system_prompt, payload = calls[0][0]
    assert task == "recall_answer"
    assert "evidence" in system_prompt and "used_indices" in system_prompt
    assert payload["question"] == "我妈对什么过敏？"
    assert [e["index"] for e in payload["evidence"]] == list(range(1, len(payload["evidence"]) + 1))
    assert calls[0][1].get("tier") == "strong"
    assert calls[0][1].get("prompt_version") == recall.RECALL_PROMPT_VERSION
    # API 复用同一 recall 管线
    api_recall = client.post("/api/recall", json={"query": "我妈对什么过敏？"})
    assert api_recall.status_code == 200, api_recall.text
    api_body = api_recall.json()
    assert api_body["found"] is True
    assert any(c["doc_id"] == message_id for c in api_body["citations"])
    assert api_body["query"] == "我妈对什么过敏？"

    # 无效引用剔除：[99]/[42] 不在 answer，也不在 citations；有效 [1] 保留
    async def fake_with_invalid(*args, **kwargs):
        return {"answer": "你妈妈对花生过敏[1][99]，喜欢兰花[42]。", "used_indices": [1, 99, 42]}

    monkeypatch.setattr(recall, "chat_json", fake_with_invalid)
    sanitized = asyncio.run(recall.answer("我妈对什么过敏？"))
    assert sanitized["found"] is True
    assert "[1]" in sanitized["answer"]
    assert "[99]" not in sanitized["answer"] and "[42]" not in sanitized["answer"]
    valid = {c["index"] for c in sanitized["citations"]}
    assert valid == set(range(1, sanitized["evidence_count"] + 1))

    # 只有无效引用 / LLM 异常 / 空答案：回退原文片段，不编造
    async def fake_bad_only(*args, **kwargs):
        return {"answer": "你妈妈喜欢玫瑰[99]。", "used_indices": [99]}

    monkeypatch.setattr(recall, "chat_json", fake_bad_only)
    fallback = asyncio.run(recall.answer("我妈对什么过敏？"))
    assert fallback["found"] is True
    assert fallback["answer"].startswith("以下是找到的相关记录")
    assert "[99]" not in fallback["answer"]
    assert "[1]" in fallback["answer"]
    assert any(c["doc_id"] == message_id for c in fallback["citations"])

    async def fake_raises(*args, **kwargs):
        raise RuntimeError("LLM 不可用")

    monkeypatch.setattr(recall, "chat_json", fake_raises)
    fallback2 = asyncio.run(recall.answer("我妈对什么过敏？"))
    assert fallback2["found"] is True
    assert fallback2["answer"].startswith("以下是找到的相关记录")
    assert "[1]" in fallback2["answer"]
    assert fallback2["citations"] == fallback["citations"]

    async def fake_empty(*args, **kwargs):
        return {"answer": "   ", "used_indices": []}

    monkeypatch.setattr(recall, "chat_json", fake_empty)
    fallback3 = asyncio.run(recall.answer("我妈对什么过敏？"))
    assert fallback3["found"] is True and fallback3["answer"].startswith("以下是找到的相关记录")

    # 无证据：found=False，不调用 chat_json，answer 明确说没找到
    no_evidence_query = "我什么时候在土卫六买了宫殿？"
    assert index.search(no_evidence_query) == []
    calls.clear()

    async def fake_should_not_call(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("无证据时不应调用 chat_json")

    monkeypatch.setattr(recall, "chat_json", fake_should_not_call)
    none = asyncio.run(recall.answer(no_evidence_query))
    assert calls == []
    assert none["query"] == no_evidence_query
    assert none["found"] is False
    assert "没有找到相关记录" in none["answer"]
    assert none["citations"] == []
    assert none["evidence_count"] == 0
    api_none = client.post("/api/recall", json={"query": no_evidence_query})
    assert api_none.status_code == 200
    assert api_none.json()["found"] is False
    assert calls == []

    # API 校验错误 → 400，不调 LLM
    bad_types = client.post("/api/recall", json={"query": "我妈对什么过敏？", "types": ["bogus"]})
    assert bad_types.status_code == 400
    bad_date = client.post("/api/recall", json={"query": "我妈对什么过敏？", "date_from": "not-a-date"})
    assert bad_date.status_code == 400
    assert calls == []

    # 引用清洗细节
    cleaned, used = recall._sanitize_answer("甲[1]，乙[1, 99]，丙[2][2]，丁[0]。", {1, 2})
    assert cleaned == "甲[1]，乙[1]，丙[2][2]，丁。"
    assert used == {1, 2}


# ---------------------------------------------------------------------------
# search / recall 请求形状小检查
# ---------------------------------------------------------------------------

def test_search_and_recall_endpoint_shapes(env, client):
    assert client.get("/api/search").json() == {"query": "", "results": []}
    assert client.get("/api/search", params={"q": "   ", "limit": 0}).json() == {"query": "", "results": []}
    assert client.get("/api/search", params={"q": "x", "limit": 5}).status_code == 200
    assert client.post("/api/search/rebuild").json()["indexed"] >= 0

    empty = client.post("/api/recall", json={})
    assert empty.status_code == 200, empty.text
    body = empty.json()
    assert body["query"] == ""
    assert body["found"] is False
    assert "没有找到相关记录" in body["answer"]
    assert body["citations"] == [] and body["evidence_count"] == 0
    assert client.post("/api/recall", json={"query": "x", "types": ["bogus"]}).status_code == 400
