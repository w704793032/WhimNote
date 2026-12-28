import time

import pytest


def _poll(fn, predicate, timeout: float = 20.0, interval: float = 0.15):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if predicate(last):
            return last
        time.sleep(interval)
    raise AssertionError(f"轮询超时，最后结果：{last}")


def _minutes(client, auth, session_id):
    response = client.get(f"/api/sessions/{session_id}/minutes", headers=auth)
    assert response.status_code == 200
    return response.json()


def test_health_and_public_access(client):
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["llm"]["mock"] is True
    assert health.json()["version"] == "0.6.0"
    # v0.5.1：访问口令已移除，不带 Authorization 也能直接访问所有 API。
    assert client.get("/api/config").status_code == 200
    assert client.get("/api/sessions").status_code == 200
    assert client.get("/api/diagnostics").status_code == 200
    # 旧的客户端即使仍携带 Authorization 头也不会被拒绝或影响结果。
    assert client.get("/api/config", headers={"Authorization": "Bearer legacy-token"}).status_code == 200
    assert client.get("/api/config", headers={"Authorization": "Bearer legacy-token"}).json()["version"] == "0.6.0"


def test_config_and_llm_settings(client, auth):
    config = client.get("/api/config", headers=auth)
    assert config.status_code == 200
    body = config.json()
    assert body["summary"]["min_records"] == 3
    assert body["summary"]["default_auto_seconds"] == 60
    assert body["summary"]["auto_options"] == [0, 30, 60, 120, 600]
    assert body["llm"]["mock"] is True

    settings = client.get("/api/settings/llm", headers=auth)
    assert settings.status_code == 200
    data = settings.json()
    assert data["model_fast"] == "mock-fast"
    assert data["has_api_key"] is True
    assert data["supports_images"] is False
    assert "test-key-1234" not in str(data)

    updated = client.put(
        "/api/settings/llm",
        json={"model_fast": "fast-v2", "model_strong": "strong-v2", "mock": True, "supports_images": True},
        headers=auth,
    )
    assert updated.status_code == 200
    assert updated.json()["model_fast"] == "fast-v2"
    assert updated.json()["model_strong"] == "strong-v2"
    assert updated.json()["supports_images"] is True

    config_after = client.get("/api/config", headers=auth).json()
    assert config_after["capabilities"]["supports_images"] is True

    # 复原为仅文本，供图片门槛测试使用
    reset = client.put(
        "/api/settings/llm",
        json={"supports_images": False},
        headers=auth,
    )
    assert reset.status_code == 200
    assert reset.json()["supports_images"] is False

    test_connection = client.post("/api/settings/llm/test", headers=auth)
    assert test_connection.status_code == 200
    assert test_connection.json()["ok"] is True
    assert test_connection.json()["model"] == "mock"


def test_image_capability_gate(client, auth):
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9c\x63\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    config = client.get("/api/config", headers=auth).json()
    assert config["capabilities"]["supports_images"] is False

    blocked = client.post(
        "/api/uploads",
        files={"file": ("shot.png", png, "image/png")},
        headers=auth,
    )
    assert blocked.status_code == 400
    assert "不支持图片上传" in blocked.json()["detail"]

    enabled = client.put(
        "/api/settings/llm", json={"supports_images": True}, headers=auth
    )
    assert enabled.status_code == 200
    assert enabled.json()["supports_images"] is True
    assert client.get("/api/config", headers=auth).json()["capabilities"]["supports_images"] is True

    uploaded = client.post(
        "/api/uploads",
        files={"file": ("shot.png", png, "image/png")},
        headers=auth,
    )
    assert uploaded.status_code == 200
    image_attachment_id = uploaded.json()["attachment"]["id"]

    sent = client.post(
        "/api/messages",
        json={"text": "看这张截图", "attachment_ids": [image_attachment_id]},
        headers=auth,
    )
    assert sent.status_code == 200

    disabled = client.put(
        "/api/settings/llm", json={"supports_images": False}, headers=auth
    )
    assert disabled.status_code == 200
    blocked_message = client.post(
        "/api/messages",
        json={"text": "再发一次截图", "attachment_ids": [image_attachment_id]},
        headers=auth,
    )
    assert blocked_message.status_code == 400
    assert "图片" in blocked_message.json()["detail"]


def test_upload_attachment_and_standalone_message(client, auth):
    upload = client.post(
        "/api/uploads",
        files={"file": ("notes.txt", "project A landing page copy".encode("utf-8"), "text/plain")},
        headers=auth,
    )
    assert upload.status_code == 200
    attachment = upload.json()["attachment"]
    assert attachment["filename"] == "notes.txt"

    uploaded = client.post(
        "/api/messages",
        json={"text": "附件里是落地页文案初稿", "attachment_ids": [attachment["id"]]},
        headers=auth,
    )
    assert uploaded.status_code == 200
    message = uploaded.json()["message"]
    assert message["kind"] == "mixed"
    assert message["attachments"][0]["filename"] == "notes.txt"
    assert uploaded.json()["session"] is None

    timeline = client.get("/api/messages", headers=auth)
    assert timeline.status_code == 200
    assert any(item["id"] == message["id"] for item in timeline.json()["items"])


def test_summary_flow_without_finalize(client, auth):
    context_text = "重点关注范围、风险与待办，忽略闲聊。"
    created = client.post(
        "/api/sessions",
        json={"title": "需求评审", "context": context_text},
        headers=auth,
    )
    assert created.status_code == 200
    session = created.json()["session"]
    session_id = session["id"]
    assert session["status"] == "active"
    assert session["auto_summary_seconds"] == 60
    assert session["context"] == context_text

    context_updated = client.patch(
        f"/api/sessions/{session_id}",
        json={"context": "背景：产品方案评审"},
        headers=auth,
    )
    assert context_updated.status_code == 200
    assert context_updated.json()["session"]["context"] == "背景：产品方案评审"

    first = client.post(
        "/api/messages",
        json={"text": "张三负责接口联调，计划下周三开始。", "capture_session_id": session_id},
        headers=auth,
    )
    assert first.status_code == 200

    too_early = client.post(f"/api/sessions/{session_id}/refresh-summary", headers=auth)
    assert too_early.status_code == 409
    assert "3" in too_early.json()["detail"]

    for text in ["李四准备测试环境，今天下班前完成。", "决议：本周先完成登录模块。"]:
        response = client.post(
            "/api/messages",
            json={"text": text, "capture_session_id": session_id},
            headers=auth,
        )
        assert response.status_code == 200

    draft = _poll(
        lambda: _minutes(client, auth, session_id),
        lambda body: body.get("artifact") is not None,
    )
    artifact = draft["artifact"]
    assert artifact["kind"] == "rolling_draft"
    assert "离线模式总结" in artifact["content_json"]["overview"]
    draft_version = artifact["version"]

    closed_auto = client.patch(
        f"/api/sessions/{session_id}",
        json={"auto_summary_seconds": 0},
        headers=auth,
    )
    assert closed_auto.status_code == 200
    assert closed_auto.json()["session"]["auto_summary_seconds"] == 0

    for text in ["补充：下周三上午十点联调。", "风险：测试环境可能申请不下来。"]:
        client.post(
            "/api/messages",
            json={"text": text, "capture_session_id": session_id},
            headers=auth,
        ).raise_for_status()

    time.sleep(1.0)
    still_v1 = _minutes(client, auth, session_id)
    assert still_v1["artifact"]["version"] == draft_version

    manual = client.post(f"/api/sessions/{session_id}/refresh-summary", headers=auth)
    assert manual.status_code == 200
    updated = _poll(
        lambda: _minutes(client, auth, session_id),
        lambda body: body.get("artifact") is not None and body["artifact"]["version"] > draft_version,
    )
    assert updated["artifact"]["version"] > draft_version

    # 已经总结完成后，再次手动触发应重新总结一份（生成新版本）。
    version_before_rerun = updated["artifact"]["version"]
    rerun = client.post(f"/api/sessions/{session_id}/refresh-summary", headers=auth)
    assert rerun.status_code == 200
    rerun_body = rerun.json()
    assert rerun_body["ignored"] is False
    assert rerun_body["refresh_all"] is True
    rerun_updated = _poll(
        lambda: _minutes(client, auth, session_id),
        lambda body: body.get("artifact") is not None
        and body["artifact"]["version"] > version_before_rerun,
    )
    rerun_version = rerun_updated["artifact"]["version"]

    # 模型正在总结时：显示 summarizing，新的手动/自动信号都被忽略，不重复排队。
    import json as _json

    from app.db import next_ulid, now as db_now, read_conn, write_tx

    running_job_id = next_ulid()
    running_payload = _json.dumps({"session_id": session_id, "refresh_all": False})
    with write_tx() as conn:
        conn.execute(
            "INSERT INTO job (id, owner_id, type, dedupe_key, status, payload_json, attempts, max_attempts, "
            "scheduled_at, started_at, lease_until, created_at, updated_at) "
            "VALUES (?, 'local', 'rolling_summary', ?, 'running', ?, 1, 5, ?, ?, ?, ?, ?)",
            (
                running_job_id,
                f"rsum:{session_id}",
                running_payload,
                db_now(),
                db_now(),
                db_now() + 120,
                db_now(),
                db_now(),
            ),
        )
    running_state = _minutes(client, auth, session_id)
    assert running_state["summarizing"] is True
    assert running_state["summary_job_status"] == "running"

    duplicate = client.post(f"/api/sessions/{session_id}/refresh-summary", headers=auth)
    assert duplicate.status_code == 200
    duplicate_body = duplicate.json()
    assert duplicate_body["ignored"] is True
    assert duplicate_body["job_id"] == running_job_id

    client.post(
        "/api/messages",
        json={"text": "总结进行中追加的新记录。", "capture_session_id": session_id},
        headers=auth,
    ).raise_for_status()
    with read_conn() as conn:
        live_jobs = conn.execute(
            "SELECT id FROM job WHERE type = 'rolling_summary' AND dedupe_key = ? AND status IN ('queued', 'running')",
            (f"rsum:{session_id}",),
        ).fetchall()
    assert [row["id"] for row in live_jobs] == [running_job_id]
    assert _minutes(client, auth, session_id)["summarizing"] is True

    # 模拟本次模型总结完成；再手动触发，应把进行中新增的记录纳入新版本。
    with write_tx() as conn:
        conn.execute(
            "UPDATE job SET status = 'succeeded', finished_at = ?, updated_at = ? WHERE id = ?",
            (db_now(), db_now(), running_job_id),
        )
    resumed = client.post(f"/api/sessions/{session_id}/refresh-summary", headers=auth)
    assert resumed.status_code == 200
    resumed_body = resumed.json()
    assert resumed_body["ignored"] is False
    assert resumed_body["refresh_all"] is False
    resumed_updated = _poll(
        lambda: _minutes(client, auth, session_id),
        lambda body: body.get("artifact") is not None
        and body["artifact"]["version"] > rerun_version,
    )
    assert resumed_updated["artifact"]["version"] > rerun_version

    # 自动总结间隔只允许 关闭 / 30 / 60 / 120 / 600 秒。
    for value in (30, 60, 120, 600):
        custom = client.patch(
            f"/api/sessions/{session_id}",
            json={"auto_summary_seconds": value},
            headers=auth,
        )
        assert custom.status_code == 200, custom.text
        assert custom.json()["session"]["auto_summary_seconds"] == value
    for bad in (5, 7, 45, 3600, -1):
        rejected = client.patch(
            f"/api/sessions/{session_id}",
            json={"auto_summary_seconds": bad},
            headers=auth,
        )
        assert rejected.status_code == 400, bad
    reset_interval = client.patch(
        f"/api/sessions/{session_id}",
        json={"auto_summary_seconds": 60},
        headers=auth,
    )
    assert reset_interval.status_code == 200

    exported = client.post(
        f"/api/sessions/{session_id}/export", json={"format": "html"}, headers=auth
    )
    assert exported.status_code == 200
    export_body = exported.json()["export"]
    assert export_body["filename"].endswith("_纪要.html")
    download = client.get(export_body["download_url"], headers=auth)
    assert download.status_code == 200
    assert "text/html" in download.headers["content-type"]
    assert "<!doctype html>" in download.text
    assert "需求评审" in download.text
    assert "背景 / 主题" in download.text
    assert "定稿" not in download.text

    new_session = client.post(
        "/api/sessions",
        json={"title": "第二场评审", "archive_current": True},
        headers=auth,
    )
    assert new_session.status_code == 200
    assert new_session.json()["session"]["status"] == "active"
    old = client.get(f"/api/sessions/{session_id}", headers=auth)
    assert old.json()["session"]["status"] == "archived"

    blocked = client.post(
        "/api/sessions",
        json={"title": "第三场"},
        headers=auth,
    )
    assert blocked.status_code == 409

    archived_message = client.post(
        "/api/messages",
        json={"text": "归档后补一条", "capture_session_id": session_id},
        headers=auth,
    )
    assert archived_message.status_code == 409

    archived_export = client.post(
        f"/api/sessions/{session_id}/export", json={"format": "html"}, headers=auth
    )
    assert archived_export.status_code == 200
    archived_download = client.get(archived_export.json()["export"]["download_url"], headers=auth)
    assert "已归档" in archived_download.text
    assert 'class="figure"' not in archived_download.text
    assert 'id="panel-gallery"' not in archived_download.text
    assert '原始记录' in archived_download.text
    assert '张三负责接口联调' in archived_download.text

    history = client.get("/api/sessions", headers=auth)
    assert history.status_code == 200
    statuses = {item["id"]: item["status"] for item in history.json()["items"]}
    assert statuses[session_id] == "archived"


def test_image_roles_and_html_illustration(client, auth):
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9c\x63\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    screenshot_png = png + b"SCREENSHOT"
    photo_png = png + b"PHOTO"
    enabled = client.put("/api/settings/llm", json={"supports_images": True}, headers=auth)
    assert enabled.status_code == 200
    created = client.post(
        "/api/sessions",
        json={"title": "图片角色测试", "context": "关注截图中的信息与现场照片", "archive_current": True},
        headers=auth,
    )
    assert created.status_code == 200
    sid = created.json()["session"]["id"]

    screenshot = client.post(
        "/api/uploads",
        files={"file": ("screenshot.png", screenshot_png, "image/png")},
        data={"usage_mode": "auto"},
        headers=auth,
    )
    assert screenshot.status_code == 200
    photo = client.post(
        "/api/uploads",
        files={"file": ("photo.png", photo_png, "image/png")},
        data={"usage_mode": "illustration"},
        headers=auth,
    )
    assert photo.status_code == 200

    screenshot_id = screenshot.json()["attachment"]["id"]
    photo_id = photo.json()["attachment"]["id"]
    message_ids = []
    for text, attachment_id in (
        ("截图里是接口返回示例。", screenshot_id),
        ("这是现场照片。", photo_id),
        ("待办：核对截图字段与照片说明。", None),
    ):
        payload = {"text": text, "capture_session_id": sid}
        if attachment_id:
            payload["attachment_ids"] = [attachment_id]
        response = client.post("/api/messages", json=payload, headers=auth)
        assert response.status_code == 200
        message_ids.append(response.json()["message"]["id"])

    def get_messages():
        return client.get(f"/api/messages?session_id={sid}", headers=auth).json()["items"]

    timeline = _poll(
        get_messages,
        lambda items: {
            attachment["filename"]
            for item in items
            for attachment in item.get("attachments", [])
            if attachment["vision_status"] == "ready"
        } >= {"screenshot.png", "photo.png"},
    )
    by_name = {item["attachments"][0]["filename"]: item["attachments"][0] for item in timeline if item.get("attachments")}
    assert by_name["screenshot.png"]["usage_mode"] == "auto"
    assert by_name["screenshot.png"]["resolved_role"] == "source"
    assert by_name["photo.png"]["usage_mode"] == "illustration"
    assert by_name["photo.png"]["resolved_role"] == "illustration"
    # 插图也会做一次视觉分析，用于生成图注；角色仍按用户选择的插图处理。
    assert by_name["photo.png"]["vision_status"] == "ready"
    assert "照片" in by_name["photo.png"]["caption"]

    draft = _poll(
        lambda: _minutes(client, auth, sid),
        lambda body: body.get("artifact") is not None,
    )
    assert draft["artifact"]["kind"] == "rolling_draft"

    preview = client.get(f"/api/sessions/{sid}/preview", headers=auth)
    assert preview.status_code == 200
    preview_body = preview.json()
    assert preview_body["counts"] == {"messages": 3, "illustrations": 1}
    figure = preview_body["figures"][0]
    assert figure["filename"] == "photo.png"
    assert figure["caption"] == by_name["photo.png"]["caption"]
    assert figure["figure_no"] == 1
    assert figure["topic_index"] == 0 and figure["point_index"] == 1
    raw_messages = preview_body["raw_messages"]
    assert len(raw_messages) == 3
    assert raw_messages[0]["attachments"][0]["filename"] == "screenshot.png"
    assert raw_messages[0]["attachments"][0]["role"] == "source"
    assert raw_messages[0]["attachments"][0]["figure_no"] is None
    assert raw_messages[1]["attachments"][0]["filename"] == "photo.png"
    assert raw_messages[1]["attachments"][0]["figure_no"] == 1
    assert "data_url" not in raw_messages[0]["attachments"][0]
    assert "截图里是接口返回示例。" in raw_messages[0]["text"]
    assert "这是现场照片。" in raw_messages[1]["text"]

    exported = client.post(
        f"/api/sessions/{sid}/export", json={"format": "html"}, headers=auth
    )
    assert exported.status_code == 200
    assert exported.json()["export"]["filename"].endswith("_纪要.html")
    download = client.get(exported.json()["export"]["download_url"], headers=auth)
    assert download.status_code == 200
    html = download.text
    assert 'class="figure"' in html and 'id="fig-1"' in html
    assert 'id="panel-minutes"' in html and 'id="panel-gallery"' in html and 'id="panel-raw"' in html
    assert 'class="tab-btn' in html
    assert 'data-clone="fig-img-1"' in html
    assert "data:image/png;base64" in html
    # 原始记录保留全部用户输入：source 图片直接内嵌在原始记录中，插图以缩略图 + 见图 1 引用。
    assert "screenshot.png" in html and "photo.png" in html
    assert 'class="fig-caption"' in html
    assert by_name["photo.png"]["caption"] in html
    assert "截图里是接口返回示例。" in html and "这是现场照片。" in html
    assert "见 图 1" in html
    assert 'id="panel-raw"' in html and "原始记录" in html


def test_same_image_can_change_usage_per_message(client, auth):
    """同一张图片（sha256 相同）在不同纪要/消息里可分别作为内容来源或插图，不能被去重逻辑锁死。"""
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
        b"\x00\x00\x00\nIDATx\x9c\x63\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        b"SHARED-ROLE-IMAGE"
    )
    assert client.put("/api/settings/llm", json={"supports_images": True}, headers=auth).status_code == 200

    def new_session(title: str) -> str:
        response = client.post(
            "/api/sessions", json={"title": title, "archive_current": True}, headers=auth
        )
        assert response.status_code == 200
        return response.json()["session"]["id"]

    def upload(usage_mode: str) -> dict:
        response = client.post(
            "/api/uploads",
            files={"file": ("screenshot-shared.png", png, "image/png")},
            data={"usage_mode": usage_mode},
            headers=auth,
        )
        assert response.status_code == 200
        return response.json()

    def send(sid: str, text: str, attachment_id: str | None, usage_mode: str | None = None):
        payload = {"text": text, "capture_session_id": sid}
        if attachment_id is not None:
            payload["attachments"] = [{"id": attachment_id, "usage_mode": usage_mode or "auto"}]
        response = client.post("/api/messages", json=payload, headers=auth)
        assert response.status_code == 200
        return response.json()

    def session_messages(sid: str):
        return client.get(f"/api/messages?session_id={sid}", headers=auth).json()["items"]

    def wait_role(sid: str, role: str):
        return _poll(
            lambda: session_messages(sid),
            lambda items: any(
                item.get("attachments") and item["attachments"][0]["resolved_role"] == role
                for item in items
            ),
        )

    def export_html(sid: str) -> str:
        _poll(lambda: _minutes(client, auth, sid), lambda body: body.get("artifact") is not None)
        exported = client.post(f"/api/sessions/{sid}/export", json={"format": "html"}, headers=auth)
        assert exported.status_code == 200
        download = client.get(exported.json()["export"]["download_url"], headers=auth)
        assert download.status_code == 200
        return download.text

    # 1) 首次上传，在纪要 A 作为内容来源
    first = upload("auto")
    assert first["deduped"] is False
    image_id = first["attachment"]["id"]
    sid_a = new_session("同一图片-来源")
    send(sid_a, "这页截图作为内容来源。", image_id, "source")
    timeline_a = wait_role(sid_a, "source")
    att_a = next(item["attachments"][0] for item in timeline_a if item.get("attachments"))
    assert att_a["usage_mode"] == "source" and att_a["resolved_role"] == "source"
    send(sid_a, "补充说明一。", None)
    send(sid_a, "补充说明二。", None)
    html_a = export_html(sid_a)
    # 作为内容来源的图片不进入正文配图，但必须保留在末尾原始记录中。
    assert 'id="fig-1"' not in html_a and 'id="panel-gallery"' not in html_a
    assert "screenshot-shared.png" in html_a and "这页截图作为内容来源。" in html_a
    assert 'id="panel-raw"' in html_a

    # 2) 同一张图在纪要 B 明确选为插图：上传去重但用途必须按本次生效
    second = upload("illustration")
    assert second["deduped"] is True and second["attachment"]["id"] == image_id
    sid_b = new_session("同一图片-插图")
    sent_b = send(sid_b, "这张图这次只做插图。", image_id, "illustration")
    att_b = sent_b["message"]["attachments"][0]
    assert att_b["usage_mode"] == "illustration" and att_b["resolved_role"] == "illustration"
    send(sid_b, "正文一。", None)
    send(sid_b, "正文二。", None)
    # 视觉结果已由 A 分析过，B 不应被改回 source
    timeline_b = wait_role(sid_b, "illustration")
    att_b2 = next(item["attachments"][0] for item in timeline_b if item.get("attachments"))
    assert att_b2["usage_mode"] == "illustration" and att_b2["resolved_role"] == "illustration"
    assert att_b2["vision_status"] == "ready"
    html_b = export_html(sid_b)
    assert 'id="fig-1"' in html_b and 'id="panel-gallery"' in html_b
    assert "data:image/png;base64" in html_b
    assert "screenshot-shared.png" in html_b
    assert "离线模式界面截图图注" in html_b
    assert "这张图这次只做插图。" in html_b and "见 图 1" in html_b
    # 既有 A 纪要里的角色不能被 B 的插图用法改写
    timeline_a_after = session_messages(sid_a)
    att_a_after = next(item["attachments"][0] for item in timeline_a_after if item.get("attachments"))
    assert att_a_after["resolved_role"] == "source"

    # 3) 同一张图在纪要 C 再作为自动判断：复用视觉结果，自动判为来源
    sid_c = new_session("同一图片-自动")
    third = upload("auto")
    assert third["deduped"] is True and third["attachment"]["usage_mode"] == "auto"
    send(sid_c, "这张图这次自动判断。", image_id, "auto")
    timeline_c = wait_role(sid_c, "source")
    att_c = next(item["attachments"][0] for item in timeline_c if item.get("attachments"))
    assert att_c["usage_mode"] == "auto" and att_c["resolved_role"] == "source"
    send(sid_c, "自动判断补充一。", None)
    send(sid_c, "自动判断补充二。", None)
    html_c = export_html(sid_c)
    assert 'id="fig-1"' not in html_c and 'id="panel-gallery"' not in html_c
    assert "screenshot-shared.png" in html_c and "这张图这次自动判断。" in html_c



def test_html_export_places_figures_by_topic_and_captions():
    from app.html_export import render_html_minutes

    content = {
        "overview": "一份图文教程摘要。",
        "topics": [
            {"title": "进入设置", "points": ["在用户菜单中点击「设置」菜单项。"]},
            {"title": "配置模型提供商", "points": ["填写模型提供商信息并保存。"]},
        ],
        "decisions": [],
        "action_items": [],
        "open_questions": [],
        "sources": [1, 2, 3, 4, 5, 6],
    }
    illustrations = [
        {
            "filename": "用户菜单.png",
            "data_url": "data:image/png;base64,AAA",
            "caption": "在用户菜单中点击设置入口",
            "description": "用户菜单截图",
            "context": "点击设置",
            "seq": 2,
            "time": 1797343683,
        },
        {
            "filename": "模型配置.png",
            "data_url": "data:image/png;base64,BBB",
            "caption": "填写模型提供商信息",
            "description": "模型配置截图",
            "context": "填写模型信息",
            "seq": 4,
            "time": 1797343939,
        },
        {
            "filename": "午餐.png",
            "data_url": "data:image/png;base64,CCC",
            "caption": "午饭照片",
            "description": "一碗面",
            "context": "午饭吃了面",
            "seq": 6,
            "time": 1797344000,
        },
    ]
    html = render_html_minutes(
        "图文导出测试",
        content,
        {"started_at": 1797340000, "head_seq": 6, "status": "active", "context_text": "配置教程"},
        2,
        illustrations,
    )
    assert "WHIMNOTE · 互动图文纪要" in html
    assert html.count('class="figure"') == 3
    assert html.count('class="gallery-card"') == 3
    assert 'id="panel-raw"' in html
    assert "3 张配图" in html
    assert "图 1" in html and "图 2" in html and "图 3" in html
    assert "在用户菜单中点击设置入口" in html
    assert "对应记录：填写模型信息" in html
    # 匹配到议题的图插在对应议题内；匹配不到的图进入「其他配图」。
    pos_topic1 = html.index("进入设置")
    pos_fig1 = html.index("data:image/png;base64,AAA")
    pos_topic2 = html.index("配置模型提供商")
    pos_fig2 = html.index("data:image/png;base64,BBB")
    pos_other = html.index("其他配图")
    pos_fig3 = html.index("data:image/png;base64,CCC")
    assert pos_topic1 < pos_fig1 < pos_topic2 < pos_fig2 < pos_other < pos_fig3
    assert "原始记录" in html
    assert "本文件已内嵌图片，可离线分享或打印。" in html


def test_illustration_caption_is_backfilled_for_existing_image(client, auth):
    """旧图片已分析过但没有图注时，作为插图发送应补生成图注，供图文导出使用。"""
    from app.db import write_tx

    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
        b"\x00\x00\x00\nIDATx\x9c\x63\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        b"LEGACY-CAPTION-IMAGE"
    )
    assert client.put("/api/settings/llm", json={"supports_images": True}, headers=auth).status_code == 200
    created_a = client.post(
        "/api/sessions", json={"title": "旧图补图注-来源", "archive_current": True}, headers=auth
    )
    sid_a = created_a.json()["session"]["id"]
    upload = client.post(
        "/api/uploads",
        files={"file": ("legacy-screenshot.png", png, "image/png")},
        data={"usage_mode": "auto"},
        headers=auth,
    )
    image_id = upload.json()["attachment"]["id"]
    client.post(
        "/api/messages",
        json={"text": "旧截图先作为来源。", "capture_session_id": sid_a, "attachments": [{"id": image_id, "usage_mode": "source"}]},
        headers=auth,
    )

    def att_a():
        items = client.get(f"/api/messages?session_id={sid_a}", headers=auth).json()["items"]
        return [a for item in items for a in item.get("attachments", [])]

    first = _poll(lambda: att_a(), lambda rows: rows and rows[0]["vision_status"] == "ready")
    assert first[0]["caption"]
    # 模拟旧库：视觉分析已完成，但当年没有 caption 字段/图注。
    with write_tx() as conn:
        conn.execute("UPDATE attachment SET caption = '' WHERE id = ?", (image_id,))

    created_b = client.post(
        "/api/sessions", json={"title": "旧图补图注-插图", "archive_current": True}, headers=auth
    )
    sid_b = created_b.json()["session"]["id"]
    client.post(
        "/api/messages",
        json={"text": "这张旧图现在作为插图。", "capture_session_id": sid_b, "attachments": [{"id": image_id, "usage_mode": "illustration"}]},
        headers=auth,
    )
    for text in ("正文一。", "正文二。"):
        client.post("/api/messages", json={"text": text, "capture_session_id": sid_b}, headers=auth)

    def att_b():
        items = client.get(f"/api/messages?session_id={sid_b}", headers=auth).json()["items"]
        return [a for item in items for a in item.get("attachments", [])]

    rows_b = _poll(lambda: att_b(), lambda rows: rows and rows[0]["vision_status"] == "ready" and bool(rows[0].get("caption")))
    assert rows_b[0]["resolved_role"] == "illustration"
    assert rows_b[0]["caption"]

    _poll(lambda: _minutes(client, auth, sid_b), lambda body: body.get("artifact") is not None)
    exported = client.post(f"/api/sessions/{sid_b}/export", json={"format": "html"}, headers=auth)
    download = client.get(exported.json()["export"]["download_url"], headers=auth)
    assert "<figure" in download.text
    assert rows_b[0]["caption"] in download.text
    assert "legacy-screenshot.png" in download.text

def test_auto_summary_interval_normalization():
    from app.config import AUTO_SUMMARY_OPTIONS, normalize_auto_summary_seconds

    assert AUTO_SUMMARY_OPTIONS == (0, 30, 60, 120, 600)
    assert normalize_auto_summary_seconds(0) == 0
    assert normalize_auto_summary_seconds(-5) == 0
    assert normalize_auto_summary_seconds(5) == 30
    assert normalize_auto_summary_seconds(10) == 30
    assert normalize_auto_summary_seconds(30) == 30
    assert normalize_auto_summary_seconds(45) == 60
    assert normalize_auto_summary_seconds(60) == 60
    assert normalize_auto_summary_seconds(90) == 120
    assert normalize_auto_summary_seconds(300) == 600
    assert normalize_auto_summary_seconds(3600) == 600


def test_idempotent_message(client, auth):
    payload = {"text": "重复提交测试", "client_msg_id": "fixed-client-id-1"}
    first = client.post("/api/messages", json=payload, headers=auth)
    second = client.post("/api/messages", json=payload, headers=auth)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["message"]["id"] == second.json()["message"]["id"]


PNG_1X1 = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9c\x63\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"


def test_ai_document_sanitizer_and_normalization():
    from app.ai_document import ComposeError, normalize_composition, sanitize_fragment

    dirty = (
        '<p class="ai-lead evil" onclick="alert(1)" style="color:red">Hello <strong>world</strong>'
        '<img src=x onerror=alert(2)><script>alert(3)</script><a href="https://evil">link</a></p>'
        '<figure data-fig="2" data-caption="x"><img src=x><figcaption>bad</figcaption></figure>'
        '<iframe src="https://evil"></iframe><p>end</p>'
    )
    cleaned = sanitize_fragment(dirty, 3)
    assert "onclick" not in cleaned and "style=" not in cleaned and "onerror" not in cleaned
    assert "<script" not in cleaned and "<iframe" not in cleaned and "<img" not in cleaned
    assert "evil" not in cleaned and "https://evil" not in cleaned
    assert '<figure data-fig="2"></figure>' in cleaned
    assert "Hello <strong>world</strong>" in cleaned and "end" in cleaned
    # 非法图号被丢弃；figure 内自带的图片/图注被忽略
    assert sanitize_fragment('<figure data-fig="9"></figure><p>x</p>', 3) == "<p>x</p>"

    normalized = normalize_composition(
        {
            "layout": "weird",
            "kicker": "<b>标题</b>",
            "tabs": [
                {"label": "<b>正文</b>", "html": "<section class=\"section\"><h2>标题</h2></section>"},
                {"label": "正文", "html": "<p>第二页</p>"},
                {"label": "空", "html": "<script>1</script>"},
                {"label": "超限", "html": "<p>不应出现</p>"},
                {"label": "超限2", "html": "<p>不应出现</p>"},
            ],
        },
        1,
    )
    assert normalized["layout"] == "custom"
    assert normalized["kicker"] == "WHIMNOTE · 标题"
    assert [tab["label"] for tab in normalized["tabs"]] == ["正文", "正文 2"]
    with pytest.raises(ComposeError):
        normalize_composition({"tabs": [{"label": "空", "html": "<script>x</script>"}]}, 1)


def test_ai_document_compose_preview_and_export(client, auth):
    assert client.put("/api/settings/llm", json={"supports_images": True}, headers=auth).status_code == 200
    created = client.post(
        "/api/sessions",
        json={"title": "AI 排版教程", "context": "写一份软件配置教程", "archive_current": True},
        headers=auth,
    )
    assert created.status_code == 200
    sid = created.json()["session"]["id"]

    def upload():
        response = client.post(
            "/api/uploads",
            files={"file": ("ai-step.png", PNG_1X1, "image/png")},
            data={"usage_mode": "illustration"},
            headers=auth,
        )
        assert response.status_code == 200
        return response.json()["attachment"]["id"]

    def send(text, attachment_id=None):
        payload = {"text": text, "capture_session_id": sid}
        if attachment_id:
            payload["attachments"] = [{"id": attachment_id, "usage_mode": "illustration"}]
        response = client.post("/api/messages", json=payload, headers=auth)
        assert response.status_code == 200

    image_id = upload()
    send("打开客户端 dsh")
    send("打开设置", image_id)
    send("填入模型信息并保存")
    _poll(lambda: _minutes(client, auth, sid), lambda body: body.get("artifact") is not None)
    _poll(
        lambda: client.get(f"/api/messages?session_id={sid}", headers=auth).json()["items"],
        lambda items: any(
            item.get("attachments") and item["attachments"][0]["vision_status"] == "ready"
            for item in items
        ),
    )

    first = client.post(f"/api/sessions/{sid}/ai-document/preview", json={"force": False}, headers=auth)
    assert first.status_code == 200
    body = first.json()
    html = body["html"]
    assert body["filename"].endswith("_AI排版纪要.html")
    assert body["document"]["layout"] == "tutorial" and body["document"]["layout_label"] == "教程"
    assert body["document"]["tabs"] == ["教程正文", "操作速查"]
    assert body["document"]["cached"] is False
    assert "WHIMNOTE · AI 图文教程" in html and "AI 编排" in html
    assert 'data-tab="ai-0"' in html and 'data-tab="ai-1"' in html and 'data-tab="gallery"' in html and 'data-tab="raw"' in html
    assert html.index('data-tab="ai-0"') < html.index('data-tab="ai-1"') < html.index('data-tab="gallery"') < html.index('data-tab="raw"')
    assert 'class="ai-steps"' in html and 'class="ai-table"' in html
    assert 'id="fig-1"' in html and 'data-clone="fig-img-1"' in html
    assert 'id="panel-raw"' in html and "打开客户端 dsh" in html and "填入模型信息并保存" in html
    assert "见 图 1" in html
    assert html.count("data:image/png;base64") == 1  # 原始记录/配图复用正文图，不重复内嵌
    assert 'data-goto-tab="ai-0"' in html

    second = client.post(f"/api/sessions/{sid}/ai-document/preview", json={"force": False}, headers=auth)
    assert second.status_code == 200 and second.json()["document"]["cached"] is True
    forced = client.post(f"/api/sessions/{sid}/ai-document/preview", json={"force": True}, headers=auth)
    assert forced.status_code == 200 and forced.json()["document"]["cached"] is False

    # 新消息使 head_seq 变化：即使总结版本未变，也重新排版并把新输入保留在原始记录中
    send("补充：保存后重启客户端")
    _poll(lambda: _minutes(client, auth, sid), lambda body: body.get("head_seq") == 4)
    stale = client.post(f"/api/sessions/{sid}/ai-document/preview", json={"force": False}, headers=auth)
    assert stale.status_code == 200
    assert stale.json()["document"]["cached"] is False
    assert stale.json()["document"]["head_seq"] == 4
    assert "补充：保存后重启客户端" in stale.json()["html"]

    exported = client.post(
        f"/api/sessions/{sid}/export", json={"format": "html", "engine": "ai"}, headers=auth
    )
    assert exported.status_code == 200
    export_body = exported.json()["export"]
    assert export_body["engine"] == "ai" and export_body["filename"].endswith("_AI排版纪要.html")
    download = client.get(export_body["download_url"], headers=auth)
    assert download.status_code == 200 and "AI 编排" in download.text and "补充：保存后重启客户端" in download.text
    assert 'data-tab="ai-1"' in download.text and 'id="panel-raw"' in download.text
    assert client.post(
        f"/api/sessions/{sid}/export", json={"format": "html", "engine": "bogus"}, headers=auth
    ).status_code == 400


def test_ai_document_sanitizes_model_output_and_handles_failure(client, auth, monkeypatch):
    from app import ai_document
    from app.llm import LLMError

    created = client.post(
        "/api/sessions",
        json={"title": "AI 安全测试", "context": "普通记录", "archive_current": True},
        headers=auth,
    )
    sid = created.json()["session"]["id"]
    for text in ("第一条记录", "第二条记录", "第三条记录"):
        assert client.post("/api/messages", json={"text": text, "capture_session_id": sid}, headers=auth).status_code == 200
    _poll(lambda: _minutes(client, auth, sid), lambda body: body.get("artifact") is not None)

    async def malicious_chat_json(*args, **kwargs):
        return {
            "layout": "meeting",
            "kicker": "WHIMNOTE · AI 安全测试",
            "tabs": [
                {
                    "label": "正文",
                    "html": (
                        '<section class="section evil" onclick="alert(1)"><h2>安全内容</h2>'
                        '<p style="color:red">正常文字<script>alert(2)</script><img src=x onerror=alert(3)></p>'
                        '<iframe src="https://evil.example"></iframe>'
                        '<figure data-fig="1"></figure><figure data-fig="99"></figure>'
                        "</section>"
                    ),
                }
            ],
        }

    monkeypatch.setattr(ai_document, "chat_json", malicious_chat_json)
    response = client.post(f"/api/sessions/{sid}/ai-document/preview", json={"force": True}, headers=auth)
    assert response.status_code == 200
    html = response.json()["html"]
    assert "安全内容" in html and "正常文字" in html
    assert "alert(1)" not in html and "alert(2)" not in html and "alert(3)" not in html
    assert "<iframe" not in html and "<img src=x" not in html
    assert "onclick=\"alert" not in html and "onerror" not in html and "style=" not in html and "evil.example" not in html
    assert 'class="section evil"' not in html
    assert '<figure data-fig="1"' not in html and '<figure data-fig="99"' not in html

    async def failing_chat_json(*args, **kwargs):
        raise LLMError("模型暂时不可用")

    monkeypatch.setattr(ai_document, "chat_json", failing_chat_json)
    failed = client.post(f"/api/sessions/{sid}/ai-document/preview", json={"force": True}, headers=auth)
    assert failed.status_code == 502
    assert "AI 排版失败" in failed.json()["detail"] and "标准排版" in failed.json()["detail"]
    standard = client.post(f"/api/sessions/{sid}/export", json={"format": "html"}, headers=auth)
    assert standard.status_code == 200
