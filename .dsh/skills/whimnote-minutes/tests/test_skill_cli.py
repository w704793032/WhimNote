#!/usr/bin/env python3
"""Offline unit tests for the whimnote-minutes CLI/MCP helpers (stdlib unittest).

Run:
  python .dsh/skills/whimnote-minutes/tests/test_skill_cli.py -v
or:
  python -m unittest discover -s .dsh/skills/whimnote-minutes/tests

No WhimNote backend, network or third-party dependency is required.
"""

from __future__ import annotations

import html
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_DIR / "scripts"
CLI_PATH = SCRIPTS_DIR / "whimnote.py"
MCP_PATH = SCRIPTS_DIR / "mcp_server.py"


def load_cli_module():
    spec = importlib.util.spec_from_file_location("whimnote_skill_cli", CLI_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


CLI = load_cli_module()


def make_html(title: str = "测试纪要", body: str = "原始记录正文内容", source_url: str = "", ai: bool = False, extra: str = "") -> str:
    esc = lambda value: html.escape("" if value is None else str(value), quote=True)
    url_html = ""
    if source_url:
        url_html = f'<a href="{esc(source_url)}">{esc(source_url)}</a>'
    ai_marker = "AI 编排" if ai else ""
    padding = "x" * 1200
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<title>{esc(title)}</title></head><body>'
        f'<h1>{esc(title)}</h1>{ai_marker}'
        '<button data-tab="minutes">纪要</button><button data-tab="raw">原始记录</button>'
        f'<section id="panel-raw"><h2>原始记录</h2><div class="raw-list">'
        f'<article class="raw-item"><div class="raw-text">{esc(body)}</div>{url_html}{extra}</article>'
        '</div></section>'
        f'<button class="print-btn">打印</button><style>@media print {{}}</style><!--{padding}--></body></html>'
    )


class LabelOptionTests(unittest.TestCase):
    def test_object_array_from_real_backend(self):
        # /api/config 真实形状：labels.options 是 [{value,label}, ...]
        config = {"labels": {"options": [
            {"value": "decision", "label": "决议"},
            {"value": "action", "label": "待办"},
            {"value": "evidence", "label": "证据"},
            {"value": "key", "label": "重点"},
            {"value": "question", "label": "存疑"},
        ]}}
        self.assertEqual(CLI._label_options(config), ["decision", "action", "evidence", "key", "question"])

    def test_string_array_and_json_string_and_dict(self):
        self.assertEqual(CLI._label_options({"labels": {"options": ["decision", "Key", " key ", ""]}}), ["decision", "key"])
        self.assertEqual(CLI._label_options({"labels": {"options": json.dumps([{"value": "action"}, {"name": "key"}])}}), ["action", "key"])
        self.assertEqual(CLI._label_options({"labels": {"options": {"question": "存疑"}}}), ["question"])

    def test_missing_or_empty_falls_back_to_defaults(self):
        for config in (None, {}, {"labels": None}, {"labels": {"options": None}}, {"labels": {"options": []}}, {"labels": {"options": [""]}}):
            self.assertEqual(CLI._label_options(config), list(CLI.DEFAULT_LABEL_OPTIONS))

    def test_parse_labels_and_unknown(self):
        allowed = ["decision", "action", "evidence", "key", "question"]
        self.assertEqual(CLI._parse_labels("decision,key", allowed), ["decision", "key"])
        self.assertEqual(CLI._parse_labels(" Decision , KEY，decision ", allowed), ["decision", "key"])
        self.assertEqual(CLI._parse_labels("", allowed), [])
        self.assertEqual(CLI._parse_labels(None, allowed), [])
        with self.assertRaises(CLI.UsageError) as ctx:
            CLI._parse_labels("decision,priority", allowed)
        self.assertEqual(ctx.exception.kind, "usage")
        self.assertIn("priority", ctx.exception.details.get("unknown", ""))


class QuoteAndVerifyTests(unittest.TestCase):
    def test_quote_present_handles_normalized_whitespace(self):
        raw = "第一行：确认上线。\n\n第二行：王五负责回归。"
        html_text = make_html(body=raw)
        html_ws = re.sub(r"\s+", " ", html_text)
        quote = re.sub(r"\s+", " ", raw.strip())[:80]  # 后端 _quote_from_payload 的折叠规则
        self.assertIn("\n", raw)
        self.assertNotIn(quote, html_text)  # 未折叠时按字面找不到
        self.assertTrue(CLI._quote_present_in_html(quote, html_text, html_ws))
        self.assertFalse(CLI._quote_present_in_html("被篡改的引文", html_text, html_ws))

    def test_quote_present_attachment_only_fallback(self):
        html_text = make_html(body="", extra='<span class="att">图 1.png</span>')
        html_ws = re.sub(r"\s+", " ", html_text)
        self.assertTrue(CLI._quote_present_in_html("[附件] 图 1.png", html_text, html_ws))
        self.assertFalse(CLI._quote_present_in_html("[附件] 缺失.png", html_text, html_ws))

    def test_source_checks_counts_and_details(self):
        raw = "第一行：确认上线。\n\n第二行：王五负责回归。"
        session = {"title": "测试纪要"}
        preview = {"raw_messages": [{"seq": 1, "id": "M1", "text": raw, "attachments": [], "source_url": "https://example.com/a?x=1&y=2", "labels": []}], "figures": []}
        html_text = make_html(body=raw, source_url="https://example.com/a?x=1&y=2")
        quote = re.sub(r"\s+", " ", raw.strip())[:80]
        minutes = {"artifact": {"source_refs": [{"seq": 1, "quote": quote, "time": ""}]}}
        checks = CLI.verify_export(html_text, preview, engine_used="standard", session=session, minutes=minutes)
        self.assertEqual(len(checks), 16)
        by_name = {item["name"]: item for item in checks}
        self.assertTrue(by_name["source_refs_valid"]["ok"], by_name["source_refs_valid"])
        self.assertEqual(by_name["source_refs_valid"]["detail"]["quotes_checked"], 1)
        self.assertTrue(by_name["source_links_preserved"]["ok"], by_name["source_links_preserved"])
        self.assertEqual(by_name["source_links_preserved"]["detail"]["links"], 1)
        self.assertTrue(all(item["ok"] for item in checks), [x for x in checks if not x["ok"]])

        ai_checks = CLI.verify_export(make_html(body=raw, source_url="https://example.com/a?x=1&y=2", ai=True), preview, engine_used="ai", session=session, minutes=minutes)
        self.assertEqual(len(ai_checks), 17)
        self.assertTrue(all(item["ok"] for item in ai_checks))

        standalone = CLI.verify_export(make_html(body=raw), None, engine_used="standard", session={})
        self.assertEqual(len(standalone), 6)
        ai_standalone = CLI.verify_export(make_html(body=raw, ai=True), None, engine_used="ai", session={})
        self.assertEqual(len(ai_standalone), 7)

    def test_source_ref_failures_and_skip_notes(self):
        session = {"title": "测试纪要"}
        preview = {"raw_messages": [{"seq": 1, "id": "M1", "text": "正文内容", "attachments": [], "source_url": "", "labels": []}], "figures": []}
        html_text = make_html(body="正文内容")
        bad = CLI.verify_export(html_text, preview, engine_used="standard", session=session, minutes={"artifact": {"source_refs": [
            {"seq": 1, "quote": "不存在的引用"}, {"seq": 99, "quote": "正文内容"}, "bad",
        ]}})
        refs = next(item for item in bad if item["name"] == "source_refs_valid")
        self.assertFalse(refs["ok"])
        self.assertEqual([item["seq"] for item in refs["detail"]["bad_seq"]], [99, "bad"])
        self.assertEqual(refs["detail"]["missing_quotes"][0]["seq"], 1)

        no_refs = CLI.verify_export(html_text, preview, engine_used="standard", session=session, minutes={"artifact": {}})
        refs_ok = next(item for item in no_refs if item["name"] == "source_refs_valid")
        self.assertTrue(refs_ok["ok"])
        self.assertIn("reason", refs_ok["detail"])
        links_ok = next(item for item in no_refs if item["name"] == "source_links_preserved")
        self.assertTrue(links_ok["ok"])
        self.assertIn("reason", links_ok["detail"])

        no_minutes = CLI.verify_export(html_text, preview, engine_used="standard", session=session, minutes=None)
        self.assertEqual(len(no_minutes), 16)
        self.assertTrue(all(item["ok"] for item in no_minutes))

        preview_url = {"raw_messages": [{"seq": 1, "id": "M1", "text": "正文内容", "attachments": [], "source_url": "https://example.com/x", "labels": []}], "figures": []}
        links_bad = CLI.verify_export(html_text, preview_url, engine_used="standard", session=session, minutes={"artifact": {"source_refs": []}})
        link_check = next(item for item in links_bad if item["name"] == "source_links_preserved")
        self.assertFalse(link_check["ok"])
        self.assertEqual(link_check["detail"]["missing"], ["https://example.com/x"])


class BackupHelperTests(unittest.TestCase):
    def test_filename_from_disposition(self):
        header = "attachment; filename=\"session_backup.jsonl\"; filename*=UTF-8''%E6%B5%8B%E8%AF%95_%E4%BC%9A%E8%AF%9D%E5%A4%87%E4%BB%BD.jsonl"
        self.assertEqual(CLI._filename_from_disposition(header, "fallback.jsonl"), "测试_会话备份.jsonl")
        self.assertEqual(CLI._filename_from_disposition('attachment; filename="plain.jsonl"', "f.jsonl"), "plain.jsonl")
        self.assertEqual(CLI._filename_from_disposition(None, "fallback.jsonl"), "fallback.jsonl")
        self.assertEqual(CLI._filename_from_disposition('attachment; filename="../../evil.jsonl"', "f.jsonl"), "evil.jsonl")

    def test_jsonl_stats(self):
        events = [
            {"type": "session", "version": 1, "format": "whimnote-session", "session": {"title": "T"}},
            {"type": "attachment", "attachment": {"id": "A1", "data_base64": "AAAA"}},
            {"type": "message", "message": {"id": "M1", "text": "hi", "labels": ["decision", "key"]}},
            {"type": "message", "message": {"id": "M2", "text": "yo", "labels": []}},
            {"type": "summary_artifact", "artifact": {"id": "S1"}},
            {"type": "checkpoint", "checkpoint": {"id": "C1"}},
            {"type": "ai_document", "ai_document": {"layout": "custom"}},
        ]
        payload = ("\n".join(json.dumps(item, ensure_ascii=False) for item in events) + "\n\nnot-json\n").encode("utf-8")
        stats = CLI._jsonl_stats(payload)
        self.assertEqual(stats["lines"], 8)
        self.assertEqual(stats["parsed"], 7)
        self.assertEqual(stats["invalid_lines"], 1)
        self.assertTrue(stats["header_ok"])
        self.assertEqual(stats["messages"], 2)
        self.assertEqual(stats["attachments"], 1)
        self.assertEqual(stats["files_included"], 1)
        self.assertEqual(stats["summary_artifacts"], 1)
        self.assertEqual(stats["checkpoints"], 1)
        self.assertEqual(stats["ai_documents"], 1)
        self.assertEqual(stats["labels"], 2)
        self.assertEqual(stats["types"], {"session": 1, "attachment": 1, "message": 2, "summary_artifact": 1, "checkpoint": 1, "ai_document": 1})

    def test_backup_target_rules(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            # 不存在且无 .jsonl 后缀 -> 目录
            target = CLI._resolve_backup_target(str(base / "backups"), "测试_会话备份.jsonl")
            self.assertEqual(target, base / "backups" / "测试_会话备份.jsonl")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("first", encoding="utf-8")
            second = CLI._resolve_backup_target(str(base / "backups"), "测试_会话备份.jsonl")
            self.assertEqual(second.name, "测试_会话备份-2.jsonl")
            # 显式文件路径已存在 -> -2
            file_path = base / "explicit.jsonl"
            file_path.write_text("first", encoding="utf-8")
            third = CLI._resolve_backup_target(str(file_path), "ignored.jsonl")
            self.assertEqual(third.name, "explicit-2.jsonl")
            # 已存在目录
            existing_dir = base / "dir"
            existing_dir.mkdir()
            fourth = CLI._resolve_backup_target(str(existing_dir), "x.jsonl")
            self.assertEqual(fourth, existing_dir / "x.jsonl")


class McpHandshakeTests(unittest.TestCase):
    def test_initialize_tools_list_and_protocol_errors(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "unit-test", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "unknown/method"},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "whimnote_summarize", "arguments": {}}},
        ]
        payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, str(MCP_PATH)],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        responses = {}
        for line in proc.stdout.splitlines():
            item = json.loads(line)
            self.assertEqual(item.get("jsonrpc"), "2.0")
            responses[item.get("id")] = item
        init = responses[1]["result"]
        self.assertEqual(init["protocolVersion"], "2024-11-05")
        self.assertEqual(init["serverInfo"]["name"], "whimnote-minutes")
        self.assertEqual(init["serverInfo"]["version"], CLI.VERSION)
        self.assertIn("tools", init["capabilities"])
        self.assertEqual(responses[2]["result"], {})
        tools = responses[3]["result"]["tools"]
        names = {tool["name"] for tool in tools}
        self.assertGreaterEqual(len(tools), 37)
        self.assertEqual(len(tools), len({tool['name'] for tool in tools}))
        self.assertEqual(CLI.VERSION, '0.4.0')
        names = {tool['name'] for tool in tools}
        self.assertTrue({'whimnote_today', 'whimnote_inbox_add', 'whimnote_tasks_create', 'whimnote_recall', 'whimnote_trips_create', 'whimnote_changes_confirm'} <= names)
        self.assertTrue({"whimnote_doctor", "whimnote_listen_start", "whimnote_listen_finish", "whimnote_import_url", "whimnote_label", "whimnote_backup_jsonl", "whimnote_restore_jsonl", "whimnote_checkpoint"} <= names)
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
        self.assertEqual(responses[4]["error"]["code"], -32601)
        self.assertEqual(responses[5]["error"]["code"], -32602)


if __name__ == "__main__":
    unittest.main(verbosity=2)