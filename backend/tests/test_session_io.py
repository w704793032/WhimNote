"""session_io 单元测试：JSONL 备份格式、容错与缺失附件恢复（v0.5）。"""

import json

import pytest

from app import session_io


AUTH = {"Authorization": "Bearer test-token"}


def _create_session(client, title: str):
    response = client.post("/api/sessions", json={"title": title, "archive_current": True}, headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()["session"]["id"]


def _post_message(client, session_id: str, text: str, attachments=None):
    payload = {"text": text, "capture_session_id": session_id}
    if attachments:
        payload["attachments"] = attachments
    response = client.post("/api/messages", json=payload, headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()["message"]


def test_build_unknown_session_raises(client):
    with pytest.raises(session_io.SessionNotFoundError):
        session_io.build_session_jsonl("NOPE-SESSION")


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not-json\n",
        json.dumps({"type": "session", "format": "other", "version": 1}) + "\n",
        json.dumps({"type": "session", "format": "whimnote-session", "version": 999, "session": {}}) + "\n",
        json.dumps({"type": "message", "message": {"text": "x"}}) + "\n",
    ],
)
def test_import_rejects_malformed_backups(client, raw):
    with pytest.raises(session_io.SessionImportError):
        session_io.import_session_jsonl(raw)


def test_export_without_files_and_missing_attachment_warning(client):
    sid = _create_session(client, "JSONL单元测试")
    upload = client.post(
        "/api/uploads",
        files={"file": ("unit-note.txt", "单元测试附件正文".encode("utf-8"), "text/plain")},
        headers=AUTH,
    )
    assert upload.status_code == 200, upload.text
    attachment_id = upload.json()["attachment"]["id"]
    _post_message(client, sid, "第一条：带附件的消息。", [{"id": attachment_id, "usage_mode": "auto"}])
    _post_message(client, sid, "第二条：纯文本消息。")

    body, filename, stats = session_io.build_session_jsonl(sid, include_files=False)
    assert filename.endswith(".jsonl")
    assert stats["messages"] == 2
    events = [json.loads(line) for line in body.splitlines() if line.strip()]
    attachment_event = next(item for item in events if item["type"] == "attachment")
    assert "data_base64" not in attachment_event["attachment"]
    assert attachment_event["attachment"]["sha256"]

    # include_files=False 时，如果本机已有同 sha 附件则复用（同一数据库/附件目录）
    result = session_io.import_session_jsonl(body)
    assert result["session_id"]
    assert result["stats"]["messages"] == 2
    assert result["stats"]["attachments"] == 1

    # 模拟「跨机导入且备份不含附件文件」：换 id 与 sha256，移除 data_base64 → 仅恢复元数据并 warning
    old_attachment_id = next(
        ref["attachment_id"]
        for item in events if item["type"] == "message"
        for ref in item["message"].get("attachments", [])
    )
    missing_id = "ATT-MISSING-0001"
    missing_sha = "ab" * 32
    for item in events:
        if item["type"] == "attachment":
            item["attachment"]["id"] = missing_id
            item["attachment"]["sha256"] = missing_sha
            item["attachment"].pop("data_base64", None)
        elif item["type"] == "message":
            for ref in item["message"].get("attachments", []):
                if ref.get("attachment_id") == old_attachment_id:
                    ref["attachment_id"] = missing_id
    mutated = "\n".join(json.dumps(item, ensure_ascii=False) for item in events) + "\n"
    missing_result = session_io.import_session_jsonl(mutated)
    assert missing_result["stats"]["files_missing"] == 1
    assert missing_result["stats"]["attachments"] == 1
    assert any("未随备份提供文件数据" in warning for warning in missing_result["warnings"]), missing_result["warnings"]
    missing_session_id = missing_result["session_id"]
    messages = client.get(f"/api/messages?session_id={missing_session_id}", headers=AUTH).json()["items"]
    assert len(messages) == 2
    assert messages[0]["attachments"][0]["filename"] == "unit-note.txt"


def test_import_renumbers_duplicate_seq_with_warning(client):
    sid = _create_session(client, "JSONL序号修复测试")
    _post_message(client, sid, "第一条。")
    _post_message(client, sid, "第二条。")
    body, _filename, _stats = session_io.build_session_jsonl(sid, include_files=False)
    events = [json.loads(line) for line in body.splitlines() if line.strip()]
    for item in events:
        if item["type"] == "message":
            item["message"]["seq"] = 1
    mutated = "\n".join(json.dumps(item, ensure_ascii=False) for item in events) + "\n"
    result = session_io.import_session_jsonl(mutated)
    assert any("重新编号" in warning for warning in result["warnings"]), result["warnings"]
    messages = client.get(f"/api/messages?session_id={result['session_id']}", headers=AUTH).json()["items"]
    assert [item["seq"] for item in messages] == [1, 2]
    assert [item["text"] for item in messages] == ["第一条。", "第二条。"]