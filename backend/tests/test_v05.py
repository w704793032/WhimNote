import asyncio
import json
import time

import httpx
import pytest


def _poll(fn, predicate, timeout: float = 30.0, interval: float = 0.12):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if predicate(last):
            return last
        time.sleep(interval)
    raise AssertionError(f"轮询超时，最后结果：{last}")


def _create_session(client, auth, title: str, **extra):
    payload = {"title": title, "archive_current": True, **extra}
    response = client.post("/api/sessions", json=payload, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()["session"]


def _post_text(client, auth, session_id: str, text: str, **extra):
    payload = {"text": text, "capture_session_id": session_id, **extra}
    response = client.post("/api/messages", json=payload, headers=auth)
    assert response.status_code == 200, response.text
    return response.json()["message"]


def _poll_artifact(client, auth, session_id: str, *, min_version: int = 1):
    def check():
        response = client.get(f"/api/sessions/{session_id}/minutes", headers=auth)
        assert response.status_code == 200, response.text
        return response.json()

    return _poll(
        check,
        lambda body: body.get("artifact") is not None and int((body.get("artifact") or {}).get("version") or 0) >= min_version,
    )


def test_config_v05_and_summary_preference(client, auth):
    from app import prompts

    config = client.get("/api/config", headers=auth).json()
    assert config["version"] == "0.5.1"
    assert config["llm"]["context_window"] == 64000
    assert config["capabilities"]["url_import"] is True
    assert config["capabilities"]["labels"] is True
    assert config["capabilities"]["sse"] is True
    assert config["capabilities"]["hierarchical_summary"] is True
    assert config["summary"]["map_max_tokens"] == 6000
    assert config["summary"]["direct_max_tokens"] == 8000
    assert any(item["value"] == "decision" and item["label"] == "决议" for item in config["labels"]["options"])
    assert config["prompt_versions"]["rolling"] == "rolling-v3"
    assert prompts.ROLLING_PROMPT_VERSION == "rolling-v3"
    assert "labels" in prompts.load_prompt("rolling_system")
    assert "progress" in prompts.load_prompt("checkpoint_system")

    settings = client.get("/api/settings/llm", headers=auth).json()
    assert settings["context_window"] == 64000
    assert settings["summary_preference"] == ""
    updated = client.put(
        "/api/settings/llm",
        json={"context_window": 32768, "summary_preference": "先给结论，再列待办；不要冗长背景。"},
        headers=auth,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["context_window"] == 32768
    assert "先给结论" in updated.json()["summary_preference"]
    assert "先给结论" in prompts.with_summary_preference("BASE")
    assert "不得改变上面的 JSON 结构" in prompts.with_summary_preference("BASE")
    invalid = client.put("/api/settings/llm", json={"context_window": 100}, headers=auth)
    assert invalid.status_code == 422
    reset = client.put(
        "/api/settings/llm",
        json={"context_window": 64000, "summary_preference": ""},
        headers=auth,
    )
    assert reset.status_code == 200
    assert reset.json()["summary_preference"] == ""


def test_diagnostics_contract_and_privacy(client, auth):
    response = client.get("/api/diagnostics", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == "0.5.1"
    assert isinstance(body["checks"], list) and body["checks"]
    names = {item["name"] for item in body["checks"]}
    assert {"llm_configured", "data_dirs_writable", "no_dead_jobs", "llm_recent_errors"} <= names
    # v0.5.1：访问口令已移除，诊断不再出现 access_token_configured 检查。
    assert "access_token_configured" not in names
    assert any(item["name"] == "mock_mode" for item in body["checks"])
    text = json.dumps(body, ensure_ascii=False)
    assert "test-token" not in text
    assert "test-key-1234" not in text
    runtime = body["runtime"]
    assert "llm_calls_24h" in runtime and "counts" in runtime
    assert "messages" in runtime["counts"]
    assert body["config"]["summary"]["map_max_tokens"] == 6000
    assert body["config"]["llm"]["has_api_key"] is True


def test_labels_flow_summary_and_raw_export(client, auth):
    session = _create_session(client, auth, "标签测试")
    sid = session["id"]
    first = _post_text(client, auth, sid, "第一条：周五上线第一版。")
    _post_text(client, auth, sid, "第二条：王五负责回归测试。")
    labeled = client.put(
        f"/api/messages/{first['id']}/labels",
        json={"labels": ["key", "decision", "decision"]},
        headers=auth,
    )
    assert labeled.status_code == 200, labeled.text
    assert labeled.json()["message"]["labels"] == ["decision", "key"]
    invalid = client.put(f"/api/messages/{first['id']}/labels", json={"labels": ["bogus"]}, headers=auth)
    assert invalid.status_code == 400
    assert client.put("/api/messages/NOPE/labels", json={"labels": ["key"]}, headers=auth).status_code == 404
    _post_text(client, auth, sid, "第三条：回滚方案待补充。")

    draft = _poll_artifact(client, auth, sid)
    decisions = draft["artifact"]["content_json"]["decisions"]
    assert any("第一条" in item for item in decisions), decisions

    messages = client.get(f"/api/messages?session_id={sid}", headers=auth).json()["items"]
    labels_by_id = {item["id"]: item["labels"] for item in messages}
    assert labels_by_id[first["id"]] == ["decision", "key"]
    preview = client.get(f"/api/sessions/{sid}/preview", headers=auth).json()
    first_raw = next(item for item in preview["raw_messages"] if item["seq"] == 1)
    assert first_raw["labels"] == ["decision", "key"]

    exported = client.post(f"/api/sessions/{sid}/export", json={"format": "html"}, headers=auth)
    assert exported.status_code == 200, exported.text
    html = client.get(exported.json()["export"]["download_url"], headers=auth).text
    assert 'data-labels="decision,key"' in html
    assert 'class="raw-label-chip"' in html
    assert 'data-label="decision"' in html
    assert '>决议<' in html


def test_checkpoint_and_continue_from(client, auth):
    old = _create_session(client, auth, "续接测试")
    old_id = old["id"]
    first = _post_text(client, auth, old_id, "第一条：确定周五上线。")
    client.put(f"/api/messages/{first['id']}/labels", json={"labels": ["decision"]}, headers=auth).raise_for_status()
    _post_text(client, auth, old_id, "第二条：王五负责回归测试，周四完成。")
    _post_text(client, auth, old_id, "第三条：回滚方案待补充。")
    _poll_artifact(client, auth, old_id)

    created = client.post(f"/api/sessions/{old_id}/checkpoint", json={}, headers=auth)
    assert created.status_code == 200, created.text
    checkpoint = created.json()["checkpoint"]
    content = checkpoint["content"]
    assert checkpoint["prompt_version"] == "checkpoint-v1"
    assert content["goal"]
    assert any("周五上线" in item for item in content["key_decisions"] + content["progress"]["done"])
    assert checkpoint["md"] and "目标" in checkpoint["md"]
    cached = client.get(f"/api/sessions/{old_id}/checkpoint", headers=auth)
    assert cached.status_code == 200
    assert cached.json()["checkpoint"]["id"] == checkpoint["id"]

    nxt = client.post(
        "/api/sessions",
        json={"title": "续接下一场", "continue_from": old_id, "archive_current": True},
        headers=auth,
    )
    assert nxt.status_code == 200, nxt.text
    next_body = nxt.json()
    next_session = next_body["session"]
    assert next_session["status"] == "active"
    assert next_session["continued_from"] == old_id
    assert next_session["continued_from_title"] == "续接测试"
    assert "继承自《续接测试》" in next_session["context"]
    assert "周五上线" in next_session["context"]
    assert next_body["checkpoint"]["id"] == checkpoint["id"]
    archived = client.get(f"/api/sessions/{old_id}", headers=auth).json()["session"]
    assert archived["status"] == "archived"

    # 没有总结的纪要不能被继承
    empty = _create_session(client, auth, "无总结纪要")
    failed = client.post(
        "/api/sessions",
        json={"title": "不能继承", "continue_from": empty["id"], "archive_current": True},
        headers=auth,
    )
    assert failed.status_code == 400
    assert "还没有可继承的总结" in failed.json()["detail"]


def test_hierarchical_summary_anchors_and_quotes(client, auth):
    from app.db import read_conn

    session = _create_session(client, auth, "分层总结测试")
    sid = session["id"]
    upload = client.post(
        "/api/uploads",
        files={"file": ("spec.txt", "附件：上线检查清单与回滚步骤".encode("utf-8"), "text/plain")},
        headers=auth,
    )
    assert upload.status_code == 200, upload.text
    attachment_id = upload.json()["attachment"]["id"]
    filler = "这是一段用于触发分层总结的详细讨论内容，涉及范围、风险、待办和截止时间。" * 140
    first_text = "第一条：关于上线安排与风险。参考文档 https://example.com/spec 。" + filler
    assert len(first_text) > 4000
    first = _post_text(
        client, auth, sid, first_text,
        attachments=[{"id": attachment_id, "usage_mode": "auto"}],
    )
    _post_text(client, auth, sid, "第二条：测试负责人王五，周四前完成回归。" + filler)
    client.put(f"/api/messages/{first['id']}/labels", json={"labels": ["decision"]}, headers=auth).raise_for_status()
    _post_text(client, auth, sid, "第三条：回滚方案和监控告警待补齐。" + filler)

    draft = _poll_artifact(client, auth, sid)
    artifact = draft["artifact"]
    meta = artifact["meta"]
    assert meta["mode"] == "hierarchical", meta
    assert meta["leaf_segments"] >= 2
    assert meta["segments"] >= meta["leaf_segments"]
    assert meta["reduce_calls"] >= 1
    assert meta["anchor_count"] >= 3
    assert artifact["prompt_version"] == "rollup-v1"
    assert artifact["covered_to_seq"] == 3
    assert "分层归并" in artifact["content_json"]["overview"]
    assert any("第一条" in item for item in artifact["content_json"]["decisions"])

    anchors = artifact["anchors"]
    anchor_keys = {(item["kind"], item["value"]) for item in anchors if isinstance(item, dict)}
    assert ("url", "https://example.com/spec") in anchor_keys
    assert ("file", "spec.txt") in anchor_keys
    assert ("label", "decision") in anchor_keys
    refs = artifact["source_refs"]
    assert refs, "应至少包含一条来源引文"
    assert all(isinstance(ref.get("seq"), int) and 1 <= ref["seq"] <= 3 for ref in refs)
    first_ref = next((ref for ref in refs if ref["seq"] == 1), None)
    assert first_ref is not None and first_ref.get("quote", "").startswith("第一条")

    with read_conn() as conn:
        rows = conn.execute(
            "SELECT level, COUNT(*) AS n FROM summary_segment WHERE artifact_id = ? GROUP BY level",
            (artifact["id"],),
        ).fetchall()
    levels = {int(row["level"]) for row in rows}
    assert 1 in levels and sum(int(row["n"]) for row in rows) == meta["segments"]

    # 已覆盖全部记录后再次手动总结：refresh_all 走分层重算，生成新版本
    rerun = client.post(f"/api/sessions/{sid}/refresh-summary", headers=auth)
    assert rerun.status_code == 200, rerun.text
    assert rerun.json()["refresh_all"] is True
    newer = _poll_artifact(client, auth, sid, min_version=artifact["version"] + 1)
    assert newer["artifact"]["meta"]["mode"] == "hierarchical"
    assert newer["artifact"]["version"] == artifact["version"] + 1


def test_event_bus_recent_and_sse_generator(client, auth):
    from app import events
    from app.api import stream_events

    events.reset()
    session = _create_session(client, auth, "事件测试")
    sid = session["id"]
    _post_text(client, auth, sid, "事件一条")

    recent = client.get("/api/events/recent", params={"session_id": sid}, headers=auth)
    assert recent.status_code == 200, recent.text
    payload = recent.json()
    event_types = [item["type"] for item in payload["events"]]
    assert "session_created" in event_types
    assert "message_created" in event_types
    created_event = next(item for item in payload["events"] if item["type"] == "message_created")
    assert created_event["data"]["seq"] == 1
    assert payload["latest_id"] >= created_event["id"]

    class _FakeRequest:
        async def is_disconnected(self) -> bool:
            return False

    async def scenario():
        events.reset()
        events.publish("test_ping", session_id="sse-test", data={"hello": "world"})
        response = await stream_events(_FakeRequest(), "sse-test", 0, None)
        iterator = response.body_iterator
        first = await asyncio.wait_for(iterator.__anext__(), timeout=2)
        assert first.startswith(": connected")
        chunks: list[str] = []
        while True:
            chunk = await asyncio.wait_for(iterator.__anext__(), timeout=2)
            chunks.append(chunk)
            if "test_ping" in chunk:
                break
        await iterator.aclose()
        text = "".join(chunks)
        assert "event: test_ping" in text
        assert '"hello":"world"' in text
        assert "id: " in text

    asyncio.run(scenario())
    events.reset()


def _make_docx() -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            "<w:p><w:r><w:t>上线评审会议纪要</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>决定周五发布第一版，王五负责回归测试。</w:t></w:r></w:p>"
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>负责人：王五</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
            "</w:body></w:document>",
        )
    return buffer.getvalue()


def test_url_import_source_export(client, auth, monkeypatch):
    from app import importers

    session = _create_session(client, auth, "链接收藏测试")
    sid = session["id"]

    bad_scheme = client.post("/api/import/url", json={"url": "ftp://example.com/a"}, headers=auth)
    assert bad_scheme.status_code == 400
    private = client.post("/api/import/url", json={"url": "http://127.0.0.1:9/secret"}, headers=auth)
    assert private.status_code == 400
    assert "内网" in private.json()["detail"] or "本机" in private.json()["detail"]

    async def fake_fetch(url, **kwargs):
        return {
            "url": url,
            "final_url": url,
            "title": "示例文章标题",
            "text": "正文第一段：关于上线计划。\n\n正文第二段：风险与待办。",
            "excerpt": "正文第一段：关于上线计划。",
            "chars": 26,
            "truncated": False,
            "content_type": "text/html",
            "status_code": 200,
            "fetched_at": int(time.time()),
        }

    monkeypatch.setattr(importers, "validate_url", lambda url, allow_private=False: url.strip())
    monkeypatch.setattr(importers, "fetch_url", fake_fetch)
    imported = client.post(
        "/api/import/url",
        json={"url": "https://example.com/article"},
        headers=auth,
    )
    assert imported.status_code == 200, imported.text
    body = imported.json()
    message = body["message"]
    assert message["seq"] == 1
    assert message["source_url"] == "https://example.com/article"
    assert message["source_title"] == "示例文章标题"
    assert "正文第一段" in message["text"]
    assert body["source"]["chars"] == 26
    assert body["session"]["head_seq"] == 1

    _post_text(client, auth, sid, "第二条：讨论上线范围。")
    _post_text(client, auth, sid, "第三条：确认回滚方案待补充。")
    draft = _poll_artifact(client, auth, sid)
    assert draft["artifact"]["covered_to_seq"] == 3

    preview = client.get(f"/api/sessions/{sid}/preview", headers=auth).json()
    raw_first = next(item for item in preview["raw_messages"] if item["seq"] == 1)
    assert raw_first["source_url"] == "https://example.com/article"
    assert raw_first["source_title"] == "示例文章标题"
    exported = client.post(f"/api/sessions/{sid}/export", json={"format": "html"}, headers=auth)
    assert exported.status_code == 200, exported.text
    html = client.get(exported.json()["export"]["download_url"], headers=auth).text
    assert 'class="raw-source"' in html
    assert "https://example.com/article" in html
    assert "示例文章标题" in html
    assert "正文第一段：关于上线计划。" in html


def test_docx_upload_extracts_text_and_raw_appendix(client, auth):
    session = _create_session(client, auth, "DOCX抽取测试")
    sid = session["id"]
    uploaded = client.post(
        "/api/uploads",
        files={
            "file": (
                "会议记录.docx",
                _make_docx(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
        headers=auth,
    )
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()["attachment"]
    assert attachment["parse_status"] == "parsed"
    assert attachment["parse_error"] == ""
    first = _post_text(
        client, auth, sid, "见附件会议记录",
        attachments=[{"id": attachment["id"], "usage_mode": "auto"}],
    )
    assert first["attachments"][0]["parse_status"] == "parsed"
    _post_text(client, auth, sid, "第二条：测试负责人王五。")
    _post_text(client, auth, sid, "第三条：风险待补充。")
    draft = _poll_artifact(client, auth, sid)
    assert draft["artifact"]["covered_to_seq"] == 3
    preview = client.get(f"/api/sessions/{sid}/preview", headers=auth).json()
    raw_attachment = preview["raw_messages"][0]["attachments"][0]
    assert "上线评审会议纪要" in (raw_attachment.get("text") or "")
    assert "负责人：王五" in (raw_attachment.get("text") or "")
    exported = client.post(f"/api/sessions/{sid}/export", json={"format": "html"}, headers=auth)
    html = client.get(exported.json()["export"]["download_url"], headers=auth).text
    assert "上线评审会议纪要" in html
    assert "会议记录.docx" in html


def test_jsonl_backup_and_import_roundtrip(client, auth):
    session = _create_session(client, auth, "备份回环测试")
    sid = session["id"]
    upload = client.post(
        "/api/uploads",
        files={"file": ("backup-note.txt", "备份附件：第一版上线检查清单".encode("utf-8"), "text/plain")},
        headers=auth,
    )
    attachment_id = upload.json()["attachment"]["id"]
    first = _post_text(
        client, auth, sid, "第一条：周五上线第一版。",
        attachments=[{"id": attachment_id, "usage_mode": "auto"}],
    )
    client.put(f"/api/messages/{first['id']}/labels", json={"labels": ["decision", "key"]}, headers=auth).raise_for_status()
    _post_text(client, auth, sid, "第二条：王五负责回归测试。")
    _post_text(client, auth, sid, "第三条：回滚方案待补充。")
    old_artifact = _poll_artifact(client, auth, sid)["artifact"]
    ckpt_response = client.post(f"/api/sessions/{sid}/checkpoint", json={}, headers=auth)
    assert ckpt_response.status_code == 200, ckpt_response.text

    exported = client.get(f"/api/sessions/{sid}/export/jsonl", params={"include_files": "1"}, headers=auth)
    assert exported.status_code == 200, exported.text
    assert "application/x-ndjson" in exported.headers.get("content-type", "")
    assert ".jsonl" in exported.headers.get("content-disposition", "")
    events = [json.loads(line) for line in exported.text.splitlines() if line.strip()]
    event_types = [item["type"] for item in events]
    assert event_types[0] == "session"
    assert events[0]["format"] == "whimnote-session"
    assert events[0]["version"] == 1
    for expected_type in ("attachment", "message", "summary_artifact", "checkpoint"):
        assert expected_type in event_types, event_types
    attachment_event = next(item for item in events if item["type"] == "attachment")
    assert attachment_event["attachment"].get("data_base64")
    message_events = [item for item in events if item["type"] == "message"]
    assert message_events[0]["message"]["labels"] == ["decision", "key"]
    assert message_events[0]["message"]["attachments"]

    imported = client.post(
        "/api/sessions/import",
        content=exported.content,
        headers={**auth, "Content-Type": "application/x-ndjson"},
    )
    assert imported.status_code == 200, imported.text
    import_body = imported.json()
    new_session = import_body["session"]
    assert new_session["id"] != sid
    assert new_session["status"] == "archived"
    assert new_session["title"] == "备份回环测试"
    assert new_session["head_seq"] == 3
    stats = import_body["stats"]
    assert stats["messages"] == 3
    assert stats["summary_artifacts"] == 1
    assert stats["checkpoints"] == 1

    messages = client.get(f"/api/messages?session_id={new_session['id']}", headers=auth).json()["items"]
    assert [item["seq"] for item in messages] == [1, 2, 3]
    assert [item["text"] for item in messages] == ["第一条：周五上线第一版。", "第二条：王五负责回归测试。", "第三条：回滚方案待补充。"]
    assert messages[0]["labels"] == ["decision", "key"]
    restored_attachment = messages[0]["attachments"][0]
    assert restored_attachment["filename"] == "backup-note.txt"
    assert restored_attachment["parse_status"] == "parsed"
    content_response = client.get(f"/api/attachments/{restored_attachment['id']}/content", headers=auth)
    assert content_response.status_code == 200
    assert "备份附件" in content_response.content.decode("utf-8")

    restored_minutes = client.get(f"/api/sessions/{new_session['id']}/minutes", headers=auth).json()
    restored_artifact = restored_minutes["artifact"]
    assert restored_artifact["version"] == old_artifact["version"]
    assert restored_artifact["content_json"]["overview"] == old_artifact["content_json"]["overview"]
    assert restored_artifact["anchors"] == old_artifact["anchors"]
    assert restored_artifact["source_refs"] == old_artifact["source_refs"]
    restored_checkpoint = client.get(f"/api/sessions/{new_session['id']}/checkpoint", headers=auth).json()["checkpoint"]
    assert restored_checkpoint is not None and restored_checkpoint["content"]["goal"]
    preview = client.get(f"/api/sessions/{new_session['id']}/preview", headers=auth).json()
    assert preview["raw_messages"][0]["labels"] == ["decision", "key"]

    html_export = client.post(f"/api/sessions/{new_session['id']}/export", json={"format": "html"}, headers=auth)
    assert html_export.status_code == 200, html_export.text
    html = client.get(html_export.json()["export"]["download_url"], headers=auth).text
    assert "第一条：周五上线第一版。" in html
    assert "raw-label-chip" in html
    assert "backup-note.txt" in html

    # 导入默认归档不会抢占 active；activate=1 在已有 active 时应冲突
    conflict = client.post(
        "/api/sessions/import?activate=1",
        content=exported.content,
        headers={**auth, "Content-Type": "application/x-ndjson"},
    )
    assert conflict.status_code == 409, conflict.text
    activated = client.post(
        "/api/sessions/import?activate=1&archive_current=1",
        content=exported.content,
        headers={**auth, "Content-Type": "application/x-ndjson"},
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["session"]["status"] == "active"

    invalid = client.post("/api/sessions/import", content=b"not-jsonl\n", headers=auth)
    assert invalid.status_code == 400
    missing = client.get("/api/sessions/NOPE/export/jsonl", headers=auth)
    assert missing.status_code == 404


def test_v05_migration_adds_columns_before_schema_indexes(tmp_path):
    """旧库升级回归：先补列再建索引；表不存在时 no-op，重复执行幂等。"""
    import sqlite3

    from app import db as app_db

    conn = sqlite3.connect(str(tmp_path / "legacy.db"))
    conn.row_factory = sqlite3.Row
    try:
        # 全新库路径：这些表还不存在，补列函数必须安全跳过
        app_db._migrate_v05(conn)
        conn.executescript(
            "CREATE TABLE capture_session (id TEXT PRIMARY KEY, title TEXT);"
            "CREATE TABLE message (id TEXT PRIMARY KEY, seq INTEGER);"
            "CREATE TABLE summary_artifact (id TEXT PRIMARY KEY);"
            "CREATE TABLE llm_call (id TEXT PRIMARY KEY);"
            "INSERT INTO capture_session VALUES ('old-session', '旧会话');"
        )
        app_db._migrate_v05(conn)
        # 补列之后 schema 里的索引才能建立（旧版启动失败的根因）
        conn.execute("CREATE INDEX ix_session_continued_from ON capture_session(continued_from)")
        app_db._migrate_v05(conn)  # 幂等
        assert "continued_from" in {row[1] for row in conn.execute("PRAGMA table_info(capture_session)")}
        assert {"source_url", "source_title"} <= {row[1] for row in conn.execute("PRAGMA table_info(message)")}
        assert {"anchors_json", "meta_json"} <= {row[1] for row in conn.execute("PRAGMA table_info(summary_artifact)")}
        assert {"error_type", "prompt_version", "attempts"} <= {row[1] for row in conn.execute("PRAGMA table_info(llm_call)")}
        assert conn.execute("SELECT title FROM capture_session WHERE id = 'old-session'").fetchone()[0] == "旧会话"
    finally:
        conn.close()
