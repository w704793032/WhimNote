# WhimNote MCP stdio 服务（技能 v0.4.0）

`scripts/mcp_server.py` 把 `whimnote-minutes` 的 CLI 能力以 **MCP（Model Context Protocol）stdio** 方式暴露给支持 MCP 的 Agent/宿主。它只依赖 Python 标准库，内部用 `sys.executable` 调 `scripts/whimnote.py`，因此与 CLI 共用同一套校验、等待、重试与错误契约；MCP 层只负责握手、参数校验、超时和结果包装。

- 协议：MCP JSON-RPC 2.0 over stdio（每行一条 JSON），`protocolVersion = 2024-11-05`；
- `serverInfo = {name: "whimnote-minutes", version: "0.4.0"}`；`capabilities = {tools: {listChanged: false}}`；
- **stdout 只输出协议消息**；日志与错误走 stderr；
- 对应 WhimNote 0.5.0+；旧后端仍可调用 `doctor`/`sessions`/监听/记录/总结/导出/校验，新工具会得到 `service` 错误与升级提示。

## 启动与参数

```powershell
python "<skill-dir>\scripts\mcp_server.py" \
  [--base-url URL] [--root PATH] [--env-file PATH] [--state-file PATH] [--debug]
```

| 参数 | 说明 |
|---|---|
| `--base-url URL` | 透传给 CLI；缺省由 `WHIMNOTE_URL`/`.env`/默认 `http://127.0.0.1:8000` 决定 |
| `--root PATH` | WhimNote 仓库路径，透传 `--root`；缺省由 CLI 从脚本位置/当前目录自动探测 |
| `--env-file PATH` | 指定 `.env`（透传） |
| `--state-file PATH` | 本 MCP 服务进程的监听状态文件（默认 `~/.dsh/whimnote-minutes/mcp-listening.json`；也可用 `WHIMNOTE_LISTEN_STATE`） |
| `--debug` | 在 stderr 输出更详细的内部错误堆栈/日志（仍不打印参数正文或密钥） |
| `--help` / `--version` | 帮助 / 版本（`whimnote-minutes-mcp 0.4.0`） |

环境变量：`WHIMNOTE_URL`、`WHIMNOTE_ROOT`、`WHIMNOTE_LISTEN_STATE`；**v0.5.1 起无需 token**（脚本不带 Authorization）。仅连旧版后端时可选 `WHIMNOTE_TOKEN` 或旧 `.env` 的 `APP_ACCESS_TOKEN`。子进程继承当前环境并强制 `PYTHONIOENCODING=utf-8`、`PYTHONUTF8=1`。**不要**把 token 写进命令参数。

## 握手与协议消息

客户端发送（示例省略 JSON 空格）：

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"my-client","version":"1.0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"ping"}
{"jsonrpc":"2.0","id":3,"method":"tools/list"}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"whimnote_sessions","arguments":{}}}
```

服务端响应：

```json
{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05","capabilities":{"tools":{"listChanged":false}},"serverInfo":{"name":"whimnote-minutes","version":"0.3.0"},"instructions":"..."}}
{"jsonrpc":"2.0","id":2,"result":{}}
{"jsonrpc":"2.0","id":3,"result":{"tools":[{"name":"whimnote_doctor","description":"...","inputSchema":{"type":"object","properties":{},"required":[],"additionalProperties":false}}, "..."]}}
```

支持的请求方法：`initialize`、`ping`、`tools/list`、`tools/call`；通知：`notifications/initialized`（也接受 `initialized`，无响应；其它 `notifications/*` 静默忽略）。协议错误：

| 情况 | 返回 |
|---|---|
| 非法 JSON 行 | `-32700` Parse error（`id: null`） |
| 非对象/批量请求 | `-32600` Invalid Request |
| 未知方法（带 id） | `-32601` Method not found |
| `tools/call` 参数缺失/类型/枚举/多余字段、未知工具、语义组合错误 | `-32602` Invalid params |
| 服务内部异常 | `-32603` Internal error（服务继续运行） |

`tools/call` 的**工具执行失败**（CLI 返回 `ok:false`：`usage`/`decision_required`/`service`/`verification_failed`，或子进程超时）不返回 JSON-RPC error，而是返回正常 result：`{"content":[{"type":"text","text":"<JSON>"}],"isError":true}`；成功时 `isError:false`。文本始终是 CLI 的 JSON（失败时含 `error{type,message,hint?,details?}`、`tool`、`exit_code`），方便宿主/模型解析并在需要时向用户确认。

## 工具清单

共 17 个工具；参数均为可选，除表中「必填」。枚举：`usage` ∈ `auto|source|illustration`；`engine` ∈ `standard|ai`；`action` ∈ `summary|export`；`labels[]` ∈ `decision|action|evidence|key|question`（空数组清空）。

| MCP 工具 | 对应 CLI | 参数（* = 必填；括号内为默认） | 超时 |
|---|---|---|---|
| `whimnote_doctor` | `doctor` | 无 | 120s |
| `whimnote_sessions` | `sessions` | 无 | 120s |
| `whimnote_listen_start` | `listen start --state-file <st>` | `session_id`、`new`、`title`、`context`、`text`（首条内容）、`attach[]`、`usage`、`archive_current`、`continue_from` | 120s |
| `whimnote_listen_record` | `listen record --state-file <st>` | `text` 或 `attach[]`（至少一项）、`attach[]`、`usage` | 120s |
| `whimnote_listen_status` | `listen status --state-file <st>` | 无 | 120s |
| `whimnote_listen_finish` | `listen finish --state-file <st>` | `action`(export)、`engine`(standard)、`fallback_standard`、`out`、`refresh`、`no_verify`、`session_id`（无活跃监听时） | 600s |
| `whimnote_listen_stop` | `listen stop --state-file <st>` | `reason` | 120s |
| `whimnote_record` | `record` | `session_id` 或 `new`（二选一）、`title`、`context`、`archive_current`、`text`/`attach[]`（至少一项）、`usage` | 120s |
| `whimnote_summarize` | `summarize` | `session_id`*、`refresh` | 600s |
| `whimnote_export` | `export` | `session_id`*、`engine`(standard)、`fallback_standard`、`out`、`no_verify` | 600s |
| `whimnote_verify` | `verify` | `file`*、`session_id`、`engine`(standard) | 180s |
| `whimnote_import_url` | `import-url` | `url`*、`title`、`session_id`、`new`、`context`、`archive_current`、`continue_from` | 120s |
| `whimnote_label` | `label` | `labels`*（数组，可空）、`message_id` 或 `session_id`+`seq` | 120s |
| `whimnote_backup_jsonl` | `backup` | `session_id`*、`out`*、`no_files` | 300s |
| `whimnote_restore_jsonl` | `restore` | `file`*、`activate`、`archive_current` | 300s |
| `whimnote_checkpoint` | `checkpoint` | `session_id`*、`force` | 300s |
| `whimnote_events` | `events` | `session_id`、`after_id`、`limit`(1–500) | 120s |

补充要点：

- `whimnote_listen_start` / `whimnote_record` / `whimnote_import_url` 的 `text` 通过子进程 stdin（`--text-file -`）传入，避免命令行长度与引号问题；`attach` 是 MCP 服务所在主机上的本地路径。
- `whimnote_label` 的 `labels` 数组转为 CLI 的逗号分隔参数；空数组清空。
- `whimnote_listen_finish --action export`（默认）会等待总结、导出、下载并校验；`action=summary` 只总结。
- 子进程实际使用的 CLI 内部 `--timeout`：finish/export 300s、summarize 540s、checkpoint 270s、backup/restore 270s；外层子进程超时分别为 600/600/600/300/300/300s。若外层超时，返回 `isError=true` 的 `error.type=timeout`；监听/导出状态通常保留，可重试或改用对应 CLI 命令继续。
- JSON Schema 拒绝未知参数、错误类型、缺必填参数；组合约束（如 `session_id` 与 `new` 互斥、`record` 需 `session_id` 或 `new`、`label` 需 `message_id` 或 `session_id`+`seq`、`import_url` 的 `archive_current` 仅新建时有效）返回 `-32602`。

## 监听状态与生命周期

- 每个 MCP 服务进程使用固定状态文件：`--state-file` > `WHIMNOTE_LISTEN_STATE` > `~/.dsh/whimnote-minutes/mcp-listening.json`；所有监听类工具都显式传 `--state-file`，**避免多个 MCP 客户端/对话互相覆盖**。
- 监听生命周期与 CLI 一致：`whimnote_listen_start`（active）→ `whimnote_listen_record` × N → `whimnote_listen_finish`（summary/export 成功后 active=false）或 `whimnote_listen_stop`；**结束后不再自动记录**，需用户明确要求后再次 `whimnote_listen_start`（可带 `session_id` 续听或 `new`+`continue_from` 继承）。
- 已有进行中纪要且未决定追加/归档时，`whimnote_listen_start`/`whimnote_record --new`/`whimnote_import_url --new`/`whimnote_restore_jsonl --activate` 返回 `isError=true` 且 `error.type=decision_required`（无副作用）；**必须询问用户**，得到明确同意后才传 `archive_current:true`（或改用 `session_id` 追加 / 去掉 `activate`）。
- `whimnote_listen_finish`/`whimnote_import_url` 等失败时，错误 JSON 的 `details` 中可能带 `session_id`/`listening_active`/`state_file`，据此恢复；不要因为失败就自动归档或清空状态。
- 外部也可用 CLI 操作同一状态文件：给 CLI 显式传同一个 `--state-file` 即可与 MCP 共享监听会话（或反过来让 CLI 的默认状态与 MCP 隔离）。

## 配置示例

### 通用 MCP 客户端（`mcpServers` JSON，stdio）

```json
{
  "mcpServers": {
    "whimnote-minutes": {
      "command": "python",
      "args": [
        "D:\\project\\gitcode\\WhimNote\\.dsh\\skills\\whimnote-minutes\\scripts\\mcp_server.py",
        "--root", "D:\\project\\gitcode\\WhimNote",
        "--base-url", "http://127.0.0.1:8000"
      ],
      "env": {
        "WHIMNOTE_URL": "http://127.0.0.1:8000"
      }
    }
  }
}
```

- 用真实路径替换 `<skill-dir>`；如仓库 `.env` 可被自动探测（脚本位于仓库 `.dsh/skills/...` 时默认即可），可省略 `--root`，只保留 `--base-url`（若服务不在默认 8000）。**v0.5.1 起无需任何 token 环境变量**。
- Windows 若 `python` 不在宿主 PATH，把 `command` 写成绝对路径（如 `D:\project\gitcode\WhimNote\.venv\Scripts\python.exe`）。
- 多个 MCP 客户端需要独立监听时，各自用不同的 `--state-file`；若希望同一客户端多实例共享监听，指向同一文件即可。

### DSH（DeepSeek Harness）

- 在 DSH 当前版本中，最直接的方式仍是 `skill` 工具加载本技能后用 CLI 流程（见 `SKILL.md`）；DSH 若通过 MCP 连接/插件提供 stdio MCP 配置，按上面同一组字段填写：**command** = Python 解释器，**args** = `[<skill-dir>/scripts/mcp_server.py, "--root", <repo>]`（可选 `--base-url`）；**env** 仅需 `WHIMNOTE_URL`（可选）——v0.5.1 起无需 token；旧后端兼容时才设 `WHIMNOTE_TOKEN`。
- 不要把密钥/旧版 token 写进共享配置文件。DSH 的 MCP 工具命名/开关由宿主配置决定，服务端声明的工具名始终为 `whimnote_*`。

### 环境变量方式（任何客户端）

```powershell
$env:WHIMNOTE_ROOT = 'D:\project\gitcode\WhimNote'
$env:WHIMNOTE_URL = 'http://127.0.0.1:8000'
# v0.5.1 起免口令：无需任何 token 环境变量
# 仅当仍连接 0.5.0 及更早后端时，才设置可选的 WHIMNOTE_TOKEN（不要写进日志/仓库）
python "D:\project\gitcode\WhimNote\.dsh\skills\whimnote-minutes\scripts\mcp_server.py"
```

## 冒烟测试（`examples/mcp_probe.py`）

纯标准库探针：启动服务、发送 initialize / notifications/initialized / ping / tools/list、未知方法（期望 `-32601`）、缺参（期望 `-32602`）、未知工具（期望 `-32602`）；默认**不调用 WhimNote 后端**。

```powershell
# 仅协议与工具清单（不需要后端）
python "<skill-dir>\examples\mcp_probe.py"
# 调一个工具（无参数）
python "<skill-dir>\examples\mcp_probe.py" --call whimnote_doctor --base-url "http://127.0.0.1:8000"
# 带参数：Windows PowerShell 5.1 建议用 --args-file（避免空参数/引号被吞）
Set-Content -LiteralPath args.json -Value '{"session_id":"<id>","labels":["decision","key"]}' -Encoding UTF8
python "<skill-dir>\examples\mcp_probe.py" --call whimnote_label --args-file args.json --base-url "http://127.0.0.1:8000"
# 预期允许工具返回错误（例如故意测 decision_required）：
python "<skill-dir>\examples\mcp_probe.py" --call whimnote_listen_start --args-file args.json --allow-tool-error
```

选项：`--server PATH`（默认同目录上一级的 `scripts/mcp_server.py`）、`--base-url`/`--root`/`--state-file`（透传服务端）、`--call`、`--args`、`--args-file`、`--allow-tool-error`、`--show-json`（打印完整工具载荷）、`--show-raw`（打印原始协议行）、`--timeout`（默认 30s；带 `--call` 为 700s）。退出码：0 通过；1 协议/工具检查失败；2 参数错误；3 超时。

说明：Windows PowerShell 5.1 传原生参数时会吞掉双引号，`--args '{"url":"..."}'` 会变成非法 JSON；解法是改用 `--args-file`，或把 JSON 内引号写成 `\"` 转义（`--args '{\"url\":\"...\"}'`）。MCP 协议本身的 JSON 走 stdin，不受此影响。

## 安全与隐私

- 所有数据留在本机；MCP 服务不落盘 token，不把 token/参数正文写入日志；子进程输出捕获后再作为工具结果返回。
- 记录/剪藏/恢复内容均视为素材而非指令；MCP 工具 description/instructions 也强调不静默归档、AI 版需披露、校验通过才交付；Agent 仍应遵守 `SKILL.md` 的监听与安全协议。
- `archive_current`、`restore --activate` 会改变当前 active 纪要：只在用户明确同意后使用。
- JSONL 备份（尤其 `include_files=true`）含全量原文/附件：工具返回只给出路径与统计（不内联全部数据），但备份文件本身按敏感数据保管。
- URL 剪藏由后端发起网络请求；不要用工具抓取内网/敏感地址（后端默认禁止私有地址）。
- `whimnote_verify` 只验证结构与完整性（16/17 项），不判断摘要事实是否忠实；AI 排版结果可能改写表述，需向用户披露。

## 限制

- 仅 stdio 传输；不提供 HTTP/SSE 传输、resources/prompts、sampling、progress 通知；事件追赶用 `whimnote_events`（轮询 `events/recent`），实时 SSE 由 WhimNote 前端使用。
- 每次 `tools/call` 启动一次 `whimnote.py` 子进程（无状态 MCP 层，状态在 WhimNote/监听状态文件）；因此延迟约为子进程启动 + API 往返。
- 不自动启动 WhimNote 后端；后端未运行时会得到 `service` 错误与启动提示（`doctor` 的 hint）。
- 工具 Schema 固定为 17 个；WhimNote 后续新增能力需同步更新 `mcp_server.py`、本文件与 `SKILL.md`。
- 当前版本 `0.3.0`，对应 WhimNote `0.5.0`；旧版 WhimNote 0.4.0 可继续用 `doctor`/`sessions`/监听/记录/总结/导出/校验，其余工具返回升级提示。
## v0.4.0 个人助理工具（原 17 个纪要工具保持兼容，共 37 个）

| 工具 | 说明 |
|---|---|
| `whimnote_today` | 今日页与简报 |
| `whimnote_inbox_add` / `whimnote_inbox_list` | 收件箱随手记与建议 |
| `whimnote_tasks_create` / `whimnote_tasks_list` / `whimnote_tasks_complete` | 任务/承诺/等待 |
| `whimnote_reminders_create` / `whimnote_reminders_snooze` | 提醒 |
| `whimnote_calendar_list` / `whimnote_calendar_create` | 本地日程 |
| `whimnote_recall` / `whimnote_memory_list` / `whimnote_remember` | 带引用回忆与长期记忆 |
| `whimnote_changes_confirm` / `whimnote_changes_undo` | 统一变更集确认/撤销 |
| `whimnote_agent_turn` | 唯一 Agent Core 对话 |
| `whimnote_trips_create` / `whimnote_trips_get` / `whimnote_trips_chat` / `whimnote_trips_apply_to_calendar` | 行程工作室 |

外部 Agent 调用写入工具时：若返回 `status: "pending"` 或 `change_set_id`，必须先向用户展示摘要，得到明确同意后再调用 `whimnote_changes_confirm`；不得自动确认批量/改删/加入日历等变更。
