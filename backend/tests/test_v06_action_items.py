"""v0.6 闭环：纪要 action_items → 任务/等待（用户按钮触发；含来源与幂等）。"""
from __future__ import annotations

import json

from app.db import next_ulid, now, read_conn, write_tx


def test_import_action_items_creates_tasks_and_waits(client, auth):
    sid = next_ulid()
    aid = next_ulid()
    ts = now()
    title = f"行动项测试纪要-{sid[-6:]}"
    content = {"action_items": [
        {"task": "周五前给老王报价", "owner": "我", "due": "周五"},
        {"task": "整理合同附件", "owner": "", "due": "下周一"},
        {"task": "确认供应商报价", "owner": "小王", "due": "周四"},
    ]}
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO capture_session (id, owner_id, title, status, started_at, created_at, updated_at, head_artifact_id) "
            "VALUES (?, 'local', ?, 'archived', ?, ?, ?, ?)", (sid, title, ts, ts, ts, aid),
        )
        conn.execute(
            "INSERT INTO summary_artifact (id, owner_id, scope, target_id, kind, version, status, content_json, md, source_refs_json, created_at) "
            "VALUES (?, 'local', 'session', ?, 'rolling_draft', 1, 'ready', ?, ?, '[]', ?)",
            (aid, sid, json.dumps(content, ensure_ascii=False), "测试纪要", ts),
        )
    r = client.post(f"/api/sessions/{sid}/action-items/import", json={}, headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["imported"] == 3 and body["skipped"] == 0
    change = body["change"]
    assert change["status"] == "applied" and change["origin"] == "user"
    assert change["idempotency_key"] if "idempotency_key" in change else True
    # 幂等：重复点击不重复建任务
    again = client.post(f"/api/sessions/{sid}/action-items/import", json={}, headers=auth)
    assert again.status_code == 200 and again.json()["change"]["id"] == change["id"]
    with read_conn() as conn:
        rows = conn.execute("SELECT * FROM task WHERE source_refs_json LIKE ?", (f"%{sid}%",)).fetchall()
    titled = {row["title"]: row for row in rows}
    assert set(titled) == {"周五前给老王报价", "整理合同附件", "确认供应商报价"}
    assert titled["周五前给老王报价"]["kind"] == "task"
    assert titled["整理合同附件"]["kind"] == "task"
    assert titled["确认供应商报价"]["kind"] == "waiting" and titled["确认供应商报价"]["counterparty"] == "小王"
    assert all(json.loads(row["source_refs_json"])[0]["type"] == "summary" for row in rows)
    # 撤销：回滚 3 条任务（软删 cancelled），不是物理删除
    undone = client.post(f"/api/changes/{change['id']}/undo", headers=auth)
    assert undone.status_code == 200, undone.text
    with read_conn() as conn:
        rows2 = conn.execute("SELECT status FROM task WHERE id IN (?, ?, ?)", (titled["周五前给老王报价"]["id"], titled["整理合同附件"]["id"], titled["确认供应商报价"]["id"])).fetchall()
    assert {row["status"] for row in rows2} == {"cancelled"}


def test_import_action_items_requires_summary(client, auth):
    sid = next_ulid()
    ts = now()
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO capture_session (id, owner_id, title, status, started_at, created_at, updated_at) "
            "VALUES (?, 'local', '无总结纪要', 'archived', ?, ?, ?)", (sid, ts, ts, ts),
        )
    r = client.post(f"/api/sessions/{sid}/action-items/import", json={}, headers=auth)
    assert r.status_code == 400 and "总结" in r.json()["detail"]
