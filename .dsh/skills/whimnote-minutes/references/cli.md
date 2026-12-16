# whimnote-minutes CLI 参考

脚本：`scripts/whimnote.py`（Python 3.10+，仅标准库）。所有命令输出 JSON 到 stdout；失败时也输出 `{"ok": false, "error": {...}}`，并用非零退出码。

## 环境与路径

| 项 | 说明 |
|---|---|
| 服务地址 | `--base-url` > `WHIMNOTE_URL` > `.env` 的 `WHIMNOTE_URL` >（监听续用）状态文件里的 `base_url` > `.env` 的 `APP_HOST`/`APP_PORT` > `http://127.0.0.1:8000` |
| 访问口令 | `WHIMNOTE_TOKEN` > `.env` 的 `APP_ACCESS_TOKEN`；口令不会出现在输出里 |
| 监听状态文件 | `--state-file` > `WHIMNOTE_LISTEN_STATE` > `~/.dsh/whimnote-minutes/listening-<DSH_SESSION_ID>.json`（无 session 环境变量时 `listening.json`）；不保存 token |
| 仓库根目录 | `--root` > `WHIMNOTE_ROOT` > 脚本所在路径向上查找 `backend/app/main.py` > 当前目录向上查找；也可用 `--env-file` 指定环境文件 |
| 超时 | 公共参数 `--timeout`（秒，默认 240）：等待图片分析/总结；AI 导出 HTTP 请求另给 420 秒上限 |
| 退出码 | 0 成功；2 用法/记录不足/需要用户决策；3 服务/API/网络；4 校验失败；1 内部错误 |

退出码 2 里用 `error.type` 进一步区分：`usage`、`decision_required`。退出码 3 的 `error.details.status` 是 HTTP 状态码（如 401、409、502）。

## 命令一览

```text
whimnote.py doctor   [--root PATH] [--env-file PATH] [--base-url URL]
whimnote.py sessions [--root ...] [--base-url ...]
whimnote.py status   --session-id ID
whimnote.py run      --input FILE|- [--title T] [--context C] [--session-id ID | --archive-current]
                     [--engine standard|ai] [--fallback-standard] [--out DIR]
                     [--split auto|paragraphs|lines|none] [--attach PATH ...] [--usage auto|source|illustration]
                     [--no-verify]
whimnote.py record   --session-id ID | --new [--title T] [--context C] [--archive-current]
                     (--text TEXT | --text-file FILE|-) [--attach PATH ...] [--usage ...]
whimnote.py summarize --session-id ID [--refresh]
whimnote.py export    --session-id ID [--engine standard|ai] [--fallback-standard] [--out DIR] [--no-verify]
whimnote.py verify    --file HTML [--session-id ID] [--engine standard|ai]

whimnote.py listen start  [--session-id ID | --new [--archive-current]] [--title T] [--context C]
                          [--text TEXT | --text-file FILE|-] [--attach PATH ...] [--usage ...]
whimnote.py listen record (--text TEXT | --text-file FILE|-) [--attach PATH ...] [--usage ...]
whimnote.py listen status
whimnote.py listen finish [--action summary|export] [--engine standard|ai] [--fallback-standard]
                          [--out DIR] [--refresh] [--no-verify] [--session-id ID]
whimnote.py listen stop   [--reason TEXT]
```

`listen` 各子命令还接受 `--state-file PATH`（默认见上）；其它公共参数同样可用。

公共参数（除 `--help`/`--version` 外均可放在子命令后）：`--root`、`--env-file`、`--base-url`、`--timeout`。

## 对话监听模式（`listen`，持续接收对话直到总结/导出）

适用：用户让 Agent 开始记录对话，之后逐条发送内容，直到明确要求「总结」「导出」或「停止」。Agent 的完整协议见 `SKILL.md`；这里是 CLI 行为与输出契约。

### 状态机

```text
listen start  ->  active=true  ->  listen record × N  ->  listen finish --action summary|export  -> active=false
                                      |                                                 |
                                      +--> listen stop --------------------------------> active=false
```

- `listen finish` 成功（总结或导出完成）后才把状态置为 `active=false`；失败时保留 active，便于重试或 `listen stop`。
- `listen finish`/`listen stop` 之后，`listen record` 会返回 `usage`（当前没有进行中的监听记录）；不需要、也不应该把后续普通消息自动记录。
- 已结束状态下，`listen finish --session-id <id> --action summary|export` 仍可用于对已有纪要追加总结/导出（不再开启监听）。

### `listen start`

- 不带 `--session-id`/`--new` 且没有活跃监听状态：视为新建；若已有进行中纪要且未给 `--archive-current`，返回 `decision_required`（无副作用）。
- 当前有活跃监听状态且目标会话仍为 active：再次 `listen start`（不带 `--new`/`--session-id`）会幂等恢复原监听（`resumed=true`），不会新建。
- `--session-id ID`：把已有 active 纪要作为监听目标（继续记录）；归档纪要报 `usage`。
- `--new`：强制新建；已有 active 时必须同时 `--archive-current`（经用户明确同意），否则 `decision_required`。
- 标题：`--title` > 首条文字自动推导 > 「未命名纪要」；无标题时状态 `title_auto=true`，第一条文字记录会通过 `PATCH /sessions/{id}` 自动把标题更新为内容摘要。
- 可带首条内容：`--text`/`--text-file`（`-` 为 stdin）与 `--attach`（可重复）；成功时返回 `initial_record`。
- 输出：`listening`（active、session_id、title、title_auto、records、last_seq、base_url、state_file 等）、`session`、`session_action`（mode: created/appended/resumed；archived_session_id）、`resumed`、`initial_record`、`controls`、`warnings`。
- 若附带首条内容发送失败：监听状态与纪要保持 active，错误 `details` 带 `session_id`、`state_file`、`listening_active=true`，可重试 `listen record`。

### `listen record`

- 读取状态文件；无活跃监听返回 `usage`（`details` 给出 state_file 与 `last_session_id`）。
- 记录一条用户消息：`--text` 或 `--text-file -`（推荐 stdin，保留多行/引号）；`--attach` 可重复（图片用途 `--usage auto|source|illustration`）；空内容报 `usage`。
- 不拆分、不改写、不等待总结；一条命令对应一条记录。
- 自动标题：`title_auto=true` 时，第一条文字记录会尝试 `PATCH /sessions/{id}` 更新标题；返回 `title_updated`，失败仅记 warning。
- 若监听会话已归档/不可追加：自动把状态置为 `active=false`（`end_reason=session_inactive`），返回 `usage` 并提示用 `listen start --new` 或 `--archive-current`。
- 输出：`recorded`（seq、chars、attachments）、`listening`、`session`、`title_updated`、`warnings`。
- 服务/上传/发送失败时状态保持 active，错误 `details` 带 `session_id`、`state_file`、`listening_active=true`。

### `listen status`

- 读取状态文件；无状态时返回 `listening.active=false`。
- active 时尝试连接服务，返回 `service_ok`、`session`、`head_seq`、`summarizing`、`summary`、`counts`、`recent_records`（最近 3 条，文本截断 160 字符）；服务不可达时仍返回 `ok=true`、`service_ok=false` 与状态文件内容，便于恢复/排查。

### `listen finish`

- `--action summary`：等待图片分析/最新总结（按需触发刷新），成功后结束监听，返回 `summary`；不写 HTML。
- `--action export`（默认）：在总结基础上导出 `standard`/`ai` HTML、下载、校验，成功后结束监听，返回 `summary` + `export`。
- `--engine`、`--fallback-standard`、`--out`、`--no-verify` 同 `export`；`--refresh` 强制从头总结；`--session-id` 仅在无活跃监听时指定已有纪要（用于「总结后又要导出」等）。
- 正在监听的会话与 `--session-id` 不一致时报 `usage`，提示用 `export --session-id` 或先 `listen stop`。
- 失败（如记录不足 3 条、服务/AI 失败、校验失败）时监听状态仍为 active（除非原本已结束），错误 `details` 带 `session_id`、`listening_active`、`state_file`；可继续补记录、重试，或 `listen stop`。
- 成功时状态置 `active=false`、`end_reason=finished_summary|finished_export`、`ended_at`、`summary_version`（导出时还有 `export_path`）；输出 `listening`、`session`、`summary`，导出时带 `export`，以及 `warnings`。

### `listen stop`

- 不调用服务、不总结、不导出；把状态置 `active=false`（`end_reason` 默认 `stopped`，可用 `--reason` 自定义），保留记录与会话；返回 `session_id`、`listening` 与续用提示。无活跃监听时幂等返回 `active=false`。

### 监听相关错误

| 情况 | 表现 | Agent 处理 |
|---|---|---|
| 已有 active 纪要，未决定追加/新建 | `decision_required`（退出 2） | 问用户：接着记（`--session-id`）或明确同意归档新建（`--new --archive-current`） |
| 没有活跃监听时调用 `listen record` | `usage`（退出 2），`details.last_session_id` | 不要假装记录；按普通对话处理，或经用户明确要求后 `listen start --session-id` |
| 监听会话已归档 | `usage`，状态自动 inactive | 告诉用户；需继续则新开/归档新建 |
| 记录不足 3 条时 `listen finish` | `usage`（退出 2），状态保持 active | 告诉用户还差几条，继续记录或 `listen stop` |
| 服务/口令/AI 失败 | `service`（退出 3），状态保持 active | 按 hint 修复后重试；或 `listen stop` |
| 导出校验失败 | `verification_failed`（退出 4），状态保持 active | 不交付；查看 failed_checks，重试或 `listen stop` |
## `doctor`

检查仓库定位、口令来源、`/api/health`、`/api/config`，返回：`root`、`env_file`、`base_url`、`token_source`、`health`、`summary`（min_records/default_auto_seconds/auto_options）、`llm`（configured/mock/models）、`capabilities.supports_images`、`limits.max_upload_mb`、`checks`、`warnings`。服务不可达时按退出码 3 报错并提示启动命令。

## `sessions` / `status`

- `sessions`：返回 `active_session_id` 与最近 20 场纪要（`id/title/status/head_seq/draft_version/auto_summary_seconds/context/started_at/archived_at`）。
- `status --session-id ID`：返回 `session`、`head_seq`、`summarizing`、`summary_job_status`、`auto_summary_seconds`、`summary`（见下）、`versions`、`counts`（messages/illustrations）、`llm`。省略 `--session-id` 等价于 `sessions`。

`summary` 对象（导出/总结命令同样使用）：

```json
{
  "version": 3, "kind": "rolling_draft", "covered_to_seq": 5, "model": "...", "created_at": 1797393468,
  "overview": "...", "topics": [{"title": "...", "points": ["..."]}],
  "decisions": ["..."], "action_items": [{"task": "...", "owner": null, "due": null}],
  "open_questions": ["..."], "sources": [1, 2, 3]
}
```

## 输入：纯文本 vs 结构化 JSON

### 纯文本（`.md`/`.txt`/stdin）

`--split`：

- `auto`（默认）：先按空行分段，再按行、再按句；若仍少于 `min_records`（当前 WhimNote 为 3）且全文 ≥ 24 字符，会把最长记录对半拆继续补足；仍不足则返回 `usage` 错误（`too_few_records` 信息在 details），不编造内容。
- `paragraphs` / `lines` / `none`：严格按对应方式切分；少于门槛直接报错。
- 每条记录最长约 4000 字符（长段落会在句/换行处拆开）；记录总数超过 120 时相邻合并，保证不超过 120 条且保留全部文字。
- 切分只去除记录边界空白，不改变内容与顺序。

### 结构化 JSON（推荐用于多图或精确关联）

```json
{
  "title": "上线准备周会",
  "context": "关注上线安排、测试与风险",
  "messages": [
    {"text": "确认周五上线第一版。"},
    {"text": "登录页截图如下。", "attachments": [{"path": "screens/login.png", "usage_mode": "illustration"}]},
    {"text": "待办：王五负责回归测试。", "attachments": []}
  ]
}
```

- `messages` 也可写成 `records`；消息可以是字符串或 `{text, attachments}`；附件可为路径字符串或 `{path|file|source, usage_mode|usage|role}`。路径相对 **JSON 文件所在目录**（stdin 则相对当前目录）。
- `usage_mode`：`auto`（默认，由模型判断来源/插图）、`source`（内容来源，分析结果进入总结）、`illustration`（仅作插图，分析生成图注）。
- 结构化输入必须显式给出 ≥ `min_records` 条消息（不会自动再拆）；不足会返回 `usage`。
- 纯文本输入的 `--attach` 路径相对**当前目录**，全部附加到首条记录；结构化输入用消息内的 attachments（命令行 `--attach` 不参与结构化输入）。

## `run` 流程与输出

1. 加载配置与输入（先验证所有附件存在、大小、图片能力；不通过不会创建会话）；
2. 解析目标会话：`--session-id` 追加到进行中纪要；否则新建；若已有进行中纪要且未给 `--archive-current`，返回 `decision_required`（不产生副作用）；
3. 逐条上传附件并发送消息（某条失败会在 `error.details` 给出 `session_id`、`sent_records`、`total_records`，可用该 session 继续）；
4. 等待图片视觉分析完成（失败仅记 warning）；
5. 等待/确保最新总结覆盖全部 `head_seq`（必要时调用 `refresh-summary`；`--timeout` 内完成）；
6. 调用导出引擎，下载 HTML 到 `--out`（默认 `./whimnote-exports`，重名自动加 `-2` 等，不覆盖）；
7. 拉取该会话的预览数据做校验；失败则抛出 `verification_failed`（保留文件与 failed_checks）。

成功输出关键字段：

```json
{
  "ok": true, "command": "run", "skill_version": "0.1.0",
  "session": {"id": "...", "title": "...", "status": "active", "head_seq": 4, "auto_summary_seconds": 60, "context": "..."},
  "session_action": {"mode": "created|appended", "archived_session_id": null},
  "records": {"input_source": "file:batch.json", "split": "paragraphs|lines|sentences|explicit|paragraphs+chunk", "sent": 4, "attachments": 1, "input_chars": 429, "total_head_seq": 4, "message_ids": ["..."]},
  "summary": {"...": "同 summary 对象"},
  "export": {"engine_requested": "standard", "engine_used": "standard|ai", "fallback": false, "filename": "...html", "path": "绝对路径", "bytes": 12345, "download_url": "/api/exports/.../download", "verification": {"ok": true, "checks": [{"name": "...", "ok": true}]}},
  "warnings": []
}
```

`run` 的 `records.split` 在结构化输入时为 `explicit`；纯文本时为 `paragraphs` / `lines` / `sentences` / `paragraphs+chunk` 等。

## `record`

- `--session-id ID` 或 `--new` 二选一；`--new` 且已有 active 时需 `--archive-current`，否则返回 `decision_required`。
- `--text` 或 `--text-file`（可 `-` 读 stdin）；可只发附件（仅 `--attach`）；`--attach` 可重复；图片用途 `--usage`。
- 返回 `session`、`session_action`、`message{id,seq,kind}`、`attachments[{filename,usage_mode}]`、`warnings`。该命令**不会**等待总结（自动总结仍按 WhimNote 档位进行）；随后用 `summarize`/`export` 确保最新总结。

## `summarize`

- 确保当前 `head_seq` 被最新总结覆盖；已覆盖且不在总结中时直接返回，不重复调用模型；
- 不满足时等待正在进行的总结，必要时触发 `refresh-summary`；`--refresh` 强制从头重新总结（生成新版本，`refresh_all` 行为由 WhimNote 决定）；
- 归档纪要：有总结则直接返回，不重新总结；`--refresh` 会报错。
- 输出 `session`、`summary`、`refreshed`、`warnings`。

## `export`

- 先调用与 `summarize` 相同的逻辑确保最新总结（归档纪要只读已有总结）；然后导出、下载、校验；
- `--engine standard`（默认）：程序化排版，稳定、快；`--engine ai`：大模型编排内容标签页/版式（首版生成约 6–60 秒，缓存命中会快；失败时若带了 `--fallback-standard` 且 HTTP 状态为 400/500/502 则回退标准版，`export.fallback=true` 并写入 warnings）；
- `--out` 行为同 `run`；`--no-verify` 跳过校验（`verification: {ok: null, skipped: true}`）。
- 输出：`session`、`summary`、`export`、`warnings`。

## `verify`

- `--file HTML` 必填；`--session-id ID` 强烈建议：提供时逐条核对原始记录/附件/配图；省略时仅做结构、标签、打印、离线自包含等基础检查，并在 `warnings` 说明；
- `--engine ai` 时额外要求页面包含 AI 编排标记；
- 校验失败会返回退出码 4 与 `error.details.failed_checks`；该校验**只验证结构与完整性**，不验证摘要事实是否忠实（见 `verification.md`）。

## 常见错误

| type | 场景 | 处理 |
|---|---|---|
| `decision_required` | 已有进行中纪要，未决定追加/归档 | 询问用户；追加用 `--session-id <id>`；归档新建需用户明确同意后 `--archive-current` |
| `usage` | 参数错误、输入为空、记录不足 3 条、附件不存在/超限/图片能力未开启 | 按 `error.hint` 修正；不要编造记录凑数；图片能力可在 WhimNote 设置中开启 |
| `service` | 服务不可达（3）、401、409、AI 502 等 | 看 `error.hint`/`details.status`；启动后端、检查口令、重试或换标准引擎 |
| `verification_failed` | 导出缺内容/不满足离线要求 | 不要交付；看 `failed_checks`，重新 export 或检查服务/会话数据 |
| `usage`（listen 专属） | 无活跃监听、监听会话已归档、finish 与当前监听会话不一致、记录不足 | 按 `error.hint` 处理；不要自动重开监听，除非用户明确要求继续记录/补记 |

## 示例

```powershell
$py = 'python'
$s = '.dsh\skills\whimnote-minutes\scripts\whimnote.py'
& $py $s doctor
& $py $s run --input 'examples\sample-notes.md' --title '上线准备周会' --context '关注上线安排、测试与风险'
& $py $s sessions
& $py $s record --session-id <id> --text '补充：回滚脚本周五前准备好。'
& $py $s summarize --session-id <id>
& $py $s export --session-id <id> --engine ai --fallback-standard
& $py $s verify --file '.\whimnote-exports\<导出的文件>.html' --session-id <id> --engine ai

# 对话监听：开始 -> 逐条记录 -> 用户要求后结束
& $py $s listen start --title '周会记录' --context '关注上线安排与风险'
'第一条：确认周五上线。' | & $py $s listen record --text-file -
'第二条：王五负责回归测试。' | & $py $s listen record --text-file -
& $py $s listen finish --action export --engine standard --out '.\whimnote-exports'
```