#!/usr/bin/env python3
"""Plain-stdlib smoke probe for the WhimNote MCP stdio server.

Usage:
  python examples/mcp_probe.py
  python examples/mcp_probe.py --call whimnote_doctor --args '{}'
  python examples/mcp_probe.py --call whimnote_sessions --base-url http://127.0.0.1:8010

By default it only exercises the protocol (initialize / notifications/initialized /
ping / tools/list) plus protocol error handling (-32601, -32602); it does NOT call
any WhimNote HTTP endpoint. Use --call to invoke one tool (the tool talks to the
WhimNote service configured by --base-url or WHIMNOTE_URL / .env).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_SERVER = SCRIPT_DIR.parent / "scripts" / "mcp_server.py"
REQUIRED_TOOLS = {
    "whimnote_doctor",
    "whimnote_sessions",
    "whimnote_listen_start",
    "whimnote_listen_record",
    "whimnote_listen_status",
    "whimnote_listen_finish",
    "whimnote_listen_stop",
    "whimnote_record",
    "whimnote_summarize",
    "whimnote_export",
    "whimnote_verify",
    "whimnote_import_url",
    "whimnote_label",
    "whimnote_backup_jsonl",
    "whimnote_restore_jsonl",
    "whimnote_checkpoint",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Smoke probe for WhimNote MCP stdio server (no third-party deps).")
    parser.add_argument("--server", default=str(DEFAULT_SERVER), help="Path to mcp_server.py")
    parser.add_argument("--base-url", default=None, help="Forward --base-url to the MCP server")
    parser.add_argument("--root", default=None, help="Forward --root to the MCP server")
    parser.add_argument("--state-file", default=None, help="Forward --state-file to the MCP server")
    parser.add_argument("--call", default=None, help="Optional MCP tool name to call after the handshake")
    parser.add_argument("--args", dest="tool_args", default="{}", help="JSON object with arguments for --call (on Windows PowerShell 5.1 prefer --args-file to avoid quote stripping)")
    parser.add_argument("--args-file", default=None, help="Read JSON arguments for --call from a UTF-8 file (recommended on Windows PowerShell 5.1)")
    parser.add_argument("--allow-tool-error", action="store_true", help="Do not fail when --call returns isError=true")
    parser.add_argument("--timeout", type=float, default=None, help="Overall probe timeout seconds (default 30; 700 with --call)")
    parser.add_argument("--show-raw", action="store_true", help="Print raw protocol responses")
    parser.add_argument("--show-json", action="store_true", help="Print the full tool payload JSON returned by --call")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    server_path = Path(args.server).resolve()
    if not server_path.is_file():
        print(f"[probe] server not found: {server_path}")
        return 2
    try:
        if args.args_file:
            tool_args = json.loads(Path(args.args_file).read_text(encoding="utf-8-sig"))
        else:
            tool_args = json.loads(args.tool_args)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[probe] arguments JSON could not be read/parsed: {exc}")
        return 2
    if not isinstance(tool_args, dict):
        print("[probe] tool arguments must be a JSON object")
        return 2
    server_cmd = [sys.executable, str(server_path)]
    for flag, value in (("--base-url", args.base_url), ("--root", args.root), ("--state-file", args.state_file)):
        if value:
            server_cmd.extend([flag, value])
    requests: list[dict] = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "mcp-probe", "version": "0.3.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 90, "method": "unknown/method"},
        {"jsonrpc": "2.0", "id": 91, "method": "tools/call", "params": {"name": "whimnote_summarize", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 92, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
    ]
    if args.call:
        requests.append(
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": args.call, "arguments": tool_args}}
        )
    payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in requests) + "\n"
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    timeout = args.timeout if args.timeout is not None else (700.0 if args.call else 30.0)
    try:
        proc = subprocess.run(
            server_cmd,
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        print(f"[probe] server timed out after {timeout:g}s")
        return 3
    raw_lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
    responses: dict[Any, dict] = {}
    protocol_errors: list[str] = []
    for index, line in enumerate(raw_lines):
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            protocol_errors.append(f"stdout line {index + 1} is not JSON: {line[:160]!r}")
            continue
        if not isinstance(item, dict) or item.get("jsonrpc") != "2.0":
            protocol_errors.append(f"stdout line {index + 1} is not a JSON-RPC 2.0 message")
            continue
        responses[item.get("id")] = item
    failures: list[str] = protocol_errors[:]
    if args.show_raw:
        print("[probe] raw responses:")
        for line in raw_lines:
            print("  " + line[:2000])
    init = responses.get(1)
    if not init or "result" not in init:
        failures.append("missing initialize result")
    else:
        result = init["result"]
        if result.get("protocolVersion") != "2024-11-05":
            failures.append(f"unexpected protocolVersion: {result.get('protocolVersion')!r}")
        server_info = result.get("serverInfo") or {}
        if server_info.get("name") != "whimnote-minutes":
            failures.append(f"unexpected serverInfo.name: {server_info.get('name')!r}")
        if not server_info.get("version"):
            failures.append("serverInfo.version missing")
        if "tools" not in (result.get("capabilities") or {}):
            failures.append("capabilities.tools missing")
        print(f"[probe] initialize: protocol={result.get('protocolVersion')} server={server_info.get('name')} v{server_info.get('version')}")
    ping = responses.get(2)
    if not ping or ping.get("result") != {}:
        failures.append("ping did not return an empty result")
    else:
        print("[probe] ping: ok")
    tools_resp = responses.get(3)
    tools: list[dict] = []
    if not tools_resp or "result" not in tools_resp:
        failures.append("missing tools/list result")
    else:
        tools = tools_resp["result"].get("tools") or []
        names = {str(item.get("name")) for item in tools if isinstance(item, dict)}
        missing = sorted(REQUIRED_TOOLS - names)
        if missing:
            failures.append(f"tools/list missing tools: {missing}")
        for item in tools:
            schema = item.get("inputSchema") if isinstance(item, dict) else None
            if not isinstance(schema, dict) or schema.get("type") != "object":
                failures.append(f"tool {item.get('name')} has no object inputSchema")
            if not str(item.get("description") or "").strip():
                failures.append(f"tool {item.get('name')} has empty description")
        print(f"[probe] tools/list: {len(tools)} tools (required {len(REQUIRED_TOOLS)} present)")
    unknown = responses.get(90)
    err90 = (unknown or {}).get("error") or {}
    if err90.get("code") != -32601:
        failures.append(f"unknown method should return -32601, got {err90.get('code')!r}")
    bad_params = responses.get(91)
    err91 = (bad_params or {}).get("error") or {}
    if err91.get("code") != -32602:
        failures.append(f"missing required argument should return -32602, got {err91.get('code')!r}")
    unknown_tool = responses.get(92)
    err92 = (unknown_tool or {}).get("error") or {}
    if err92.get("code") != -32602:
        failures.append(f"unknown tool should return -32602, got {err92.get('code')!r}")
    if not failures:
        print("[probe] protocol errors: -32601 and -32602 as expected")
    if args.call:
        call_resp = responses.get(4)
        if not call_resp:
            failures.append(f"missing tools/call response for {args.call}")
        else:
            if "error" in call_resp:
                print(f"[probe] tools/call {args.call}: JSON-RPC error {call_resp['error']}")
                failures.append(f"tools/call {args.call} returned JSON-RPC error: {call_resp['error']}")
            else:
                result = call_resp.get("result") or {}
                is_error = bool(result.get("isError"))
                content = result.get("content") or []
                text = content[0].get("text", "") if content and isinstance(content[0], dict) else ""
                print(f"[probe] tools/call {args.call}: isError={is_error}")
                try:
                    parsed = json.loads(text)
                    summary = {key: parsed.get(key) for key in ("ok", "command", "skill_version") if key in parsed}
                    if isinstance(parsed.get("error"), dict):
                        summary["error"] = {k: parsed["error"].get(k) for k in ("type", "message", "hint") if parsed["error"].get(k)}
                    print("[probe] tool payload summary: " + json.dumps(summary, ensure_ascii=False))
                    if not is_error and "path" in parsed:
                        print("[probe] tool file path: " + str(parsed.get("path")))
                    if args.show_json:
                        print("[probe] tool payload JSON:\n" + json.dumps(parsed, ensure_ascii=False, indent=2))
                except json.JSONDecodeError:
                    print("[probe] tool text (not JSON): " + text[:500])
                if is_error and not args.allow_tool_error:
                    failures.append(f"tools/call {args.call} returned isError=true")
    if proc.returncode != 0 and not any("server" in failure for failure in failures):
        # A tool error (isError) still exits the server with 0; non-zero means the server crashed.
        failures.append(f"MCP server exited with code {proc.returncode}")
    stderr_text = (proc.stderr or "").strip()
    if failures:
        print("[probe] FAILED:")
        for failure in failures:
            print("  - " + failure)
        if stderr_text:
            print("[probe] server stderr (tail):")
            print("\n".join(stderr_text.splitlines()[-10:]))
        return 1
    print("[probe] OK: MCP handshake, tools/list and protocol error checks passed")
    if stderr_text:
        print("[probe] server stderr: " + " | ".join(stderr_text.splitlines()[-3:]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())