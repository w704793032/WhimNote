"""本机端到端冒烟（v0.3）：创建纪要 → 发消息 → 临时总结 → 手动总结 → 导出 → 归档新建。

用法：先启动后端，再用虚拟环境 python 运行；可通过 WHIMNOTE_API 指定 API 根地址
（默认 http://127.0.0.1:8000/api），通过 WHIMNOTE_DB 指定数据库路径（用于打印调用统计）。
"""
import json
import os
import sqlite3
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
API = os.environ.get("WHIMNOTE_API", "http://127.0.0.1:8000/api").rstrip("/")
ORIGIN = API.rsplit("/api", 1)[0]


def load_env() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def wait_for(client: httpx.Client, fn, predicate, timeout: float = 120.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if predicate(last):
            return last
        time.sleep(1)
    raise SystemExit(f"等待超时，最后结果：{last}")


def main() -> int:
    env = load_env()
    token = os.environ.get("WHIMNOTE_TOKEN", env["APP_ACCESS_TOKEN"])
    client = httpx.Client(base_url=API, headers={"Authorization": f"Bearer {token}"}, timeout=180)

    for _ in range(40):
        try:
            health = client.get("/health", timeout=3)
            if health.status_code == 200:
                print("health:", json.dumps(health.json(), ensure_ascii=False))
                break
        except httpx.HTTPError:
            time.sleep(1)
    else:
        print("服务未启动：" + API)
        return 1

    created = client.post("/sessions", json={"title": "WhimNote v0.4 冒烟"})
    if created.status_code == 409:
        if not os.environ.get("WHIMNOTE_ARCHIVE_CURRENT"):
            print("当前已有进行中的纪要；如确认可归档并新建测试纪要，请设置 WHIMNOTE_ARCHIVE_CURRENT=1 后重跑。")
            return 1
        created = client.post(
            "/sessions",
            json={"title": "WhimNote v0.4 冒烟", "archive_current": True},
        )
    created.raise_for_status()
    session = created.json()["session"]
    sid = session["id"]
    print("session:", sid, session["title"], "auto=", session["auto_summary_seconds"])

    messages = [
        "今天验证 WhimNote v0.4：纪要持续记录，不再有结束并定稿。",
        "右侧可以配置自动总结间隔，最少三条记录后才会开始总结，也可以随时手动总结。",
        "导出的是当前总结，导出后还可以继续追加记录；新建纪要会归档旧的记录。",
    ]
    for text in messages:
        client.post("/messages", json={"text": text, "capture_session_id": sid}).raise_for_status()
    print("messages sent: 3")

    draft = wait_for(
        client,
        lambda: client.get(f"/sessions/{sid}/minutes").json(),
        lambda body: body.get("artifact") is not None,
    )
    artifact = draft["artifact"]
    print(f"\n=== 临时总结 v{artifact['version']} ===")
    print(artifact["md"])

    client.patch(f"/sessions/{sid}", json={"auto_summary_seconds": 0}).raise_for_status()
    for text in ["补充：总结间隔可配置为不自动、5/10/30/60 秒或自定义。", "风险：模型可能编造，需要来源引用与人工检查。"]:
        client.post("/messages", json={"text": text, "capture_session_id": sid}).raise_for_status()
    time.sleep(2)
    before = artifact["version"]
    client.post(f"/sessions/{sid}/refresh-summary").raise_for_status()
    updated = wait_for(
        client,
        lambda: client.get(f"/sessions/{sid}/minutes").json(),
        lambda body: body.get("artifact") is not None and body["artifact"]["version"] > before,
    )
    artifact = updated["artifact"]
    print(f"\n=== 手动总结后 v{artifact['version']} ===")
    print(artifact["md"])

    export = client.post(f"/sessions/{sid}/export", json={"format": "html"}).json()["export"]
    download = client.get(ORIGIN + export["download_url"])
    download.raise_for_status()
    print(f"\nexport: {export['filename']} bytes={len(download.content)} html={download.content[:15]!r}")

    new_session = client.post("/sessions", json={"title": "归档验证", "archive_current": True}).json()["session"]
    print("new session:", new_session["id"], "status=", new_session["status"])
    old = client.get(f"/sessions/{sid}").json()["session"]
    print("old session status:", old["status"])
    archived_export = client.post(f"/sessions/{sid}/export", json={"format": "html"}).json()["export"]
    archived_download = client.get(ORIGIN + archived_export["download_url"])
    print("archived export bytes:", len(archived_download.content))

    db_path = Path(os.environ.get("WHIMNOTE_DB", ROOT / env.get("DATABASE_PATH", "backend/data/whimnote.db")))
    conn = sqlite3.connect(db_path)
    rows = conn.execute(
        "SELECT task, model, prompt_tokens, completion_tokens, latency_ms, status FROM llm_call ORDER BY created_at DESC LIMIT 8"
    ).fetchall()
    print("\n=== llm_call 最近 8 条 ===")
    for row in rows:
        print(row)
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())