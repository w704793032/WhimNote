# WhimNote

单人使用的「随手记录 → 自动总结 → 长期可检索记忆」本机 Web 服务。

当前进度：**M0 基座 + M1 纪要闭环 + 面向长期记忆的 v0.5 增强** 已可运行；长期原子记忆、日摘要、检索问答仍属 M2/M3。

> 本机正在运行：<http://127.0.0.1:8000>（**v0.5.1 起免登录**，直接打开即进入工作台；服务仅监听 127.0.0.1，请勿直接暴露公网）。

## 界面预览

截图来自本机真实 LLM（`deepseek-v4.1-flash-economy`）运行的示例记录：

| 旧版登录页（v0.5.1 起已移除，免登录直接进入工作台） | 工作台（右侧纪要预览支持「纪要 / 配图 / 原始记录」三个标签） |
|------|------|
| ![旧版登录页](docs/assets/ui-login.png) | ![工作台](docs/assets/ui-workspace.png) |

| 图片可选用途（自动判断 / 内容来源 / 纪要插图） | 图片预览灯箱（点击缩略图放大） |
|------|------|
| ![图片用途选择](docs/assets/ui-image-roles.png) | ![图片预览](docs/assets/ui-image-lightbox.png) |

| 导出的 HTML 纪要（多标签页、图文内嵌、可交互） | 导出的「配图」标签页 |
|------|------|
| ![HTML 导出](docs/assets/ui-export-html.png) | ![HTML 配图](docs/assets/ui-export-gallery.png) |

| 导出的「原始记录」标签页（最后，保留全部用户输入） | 右侧预览的「原始记录」标签页 |
|------|------|
| ![HTML 原始记录](docs/assets/ui-export-raw.png) | ![预览原始记录](docs/assets/ui-workspace-raw.png) |

| AI 排版预览（大模型生成 HTML 蓝图，先预览再下载） | AI 编排导出（按内容类型生成自定义标签页） |
|------|------|
| ![AI 排版预览](docs/assets/ui-ai-preview-modal.png) | ![AI 编排导出](docs/assets/ui-export-ai.png) |

| AI 排版生成中（可关闭等待，同版本复用缓存） | AI 编排 · 速查/待确认标签页 |
|------|------|
| ![AI 排版生成中](docs/assets/ui-ai-preview-loading.png) | ![AI 编排标签页](docs/assets/ui-export-ai-tab2.png) |

| 大模型设置 | 新建纪要（标题 + 背景/主题） |
|------|------|
| ![大模型设置](docs/assets/ui-settings.png) | ![新建纪要](docs/assets/ui-new-session.png) |

| 自动总结档位与「正在总结」状态（30 / 60 / 120 / 600 秒） |
|------|
| ![正在总结状态](docs/assets/ui-summary-running.png) |

## 已实现（v0.5）

> **v0.5.1（2026-12-26）：访问口令已移除。** 打开页面直接进入工作台，不需要登录；API 也不再要求 `Authorization`。服务默认只监听 `127.0.0.1`，任何能访问该端口的人/进程都可读写数据——请勿把 8000 直接暴露到公网；远程使用请走 SSH 隧道或自行在反向代理层加鉴权。

### v0.5 新增（参考 Sparrow 的六项改进）

- **分层总结（map-reduce）与锚点**：小批次仍直连滚动；当待总结内容超过 token 预算（`SUMMARY_DIRECT_MAX_TOKENS=8000`）时，自动「分段摘要（map）→ 中间归并 → 最终草稿（reduce）」，解决超长会话与单条长文（URL 剪藏 / PDF）的上下文溢出；总结制品记录 `meta`（模式 / 段数 / 调用数 / 预算）、由代码提取的 `anchors`（消息 seq、附件文件名、URL、网页标题、用户标签）与带引文的 `source_refs`；`summary_segment` 保留分段和中间归并结果供审计；
- **继承上一场（续接要点）**：可为任意有总结的纪要生成结构化「续接要点」（目标 / 约束 / 进展 Done·Doing·Blocked / 关键决议 / 下一步 / 待确认 / 关键上下文）；归档后新建纪要时可选择「继承上一场」，要点自动并入新纪要背景（≤2000 字）并标记 `continued_from`；归档纪要仍不可追加，但上下文可以延续；
- **SSE 实时事件流**：`GET /api/events` 推送 `summary_started / summary_progress / job_retry / summary_ready / summary_failed / message_created / labels_updated / image_ready / session_* / export_ready / ai_layout_ready` 等事件，支持环形缓冲回放（`Last-Event-ID` / `since_id`）与心跳；前端由事件驱动即时刷新，断线时自动降级到轮询；
- **模型调用韧性**：429 / 5xx / 超时 / 连接错误按请求做 full-jitter 指数退避重试（默认最多 2 次）；`LLMError` 带结构化 `error_type`（`rate_limit / overload / timeout / network / auth / config / bad_request / invalid_json / empty` 等），任务层对配置/鉴权错误不再无意义重试；`llm_call` 记录 `error_type / prompt_version / attempts`；
- **URL 剪藏**：输入框「链接」入口粘贴 URL → 服务端抓取可读正文（仅 http/https，默认拒绝内网/回环地址；支持超时、大小、字符上限与截断提示）→ 作为一条记录加入当前纪要或随手记录；原始记录保留来源标题与链接；
- **PDF / DOCX 正文抽取**：上传 `.pdf`（pypdf，最多 200 页；扫描版会提示暂不支持 OCR）与 `.docx`（标准库解析段落/表格）自动抽取正文，参与总结与原始记录；超限、加密、损坏的原因会显示在附件上；
- **消息标注**：每条消息可标「决议 / 待办 / 证据 / 重点 / 存疑」，作为高置信提示进入总结 prompt、原始记录与 HTML 导出；随时可改，不改原文；
- **JSONL 会话备份/恢复**：会话可导出 `whimnote-session v1` JSONL（事件日志：`session` / `attachment`（可选 base64）/ `message`（含 labels、source_url）/ `summary_artifact`（含 anchors/meta/source_refs）/ `checkpoint` / `ai_document`）；导入默认恢复为归档会话（`activate=1` 时遵守单 active 规则）；用于备份、迁移、diff/回放与 Agent 消费；
- **设置与诊断增强**：模型上下文窗口（`context_window`）、总结偏好（≤2000 字，只影响表达/重点，不改变 JSON 结构、事实与来源规则）、`GET /api/diagnostics`（占位 Key、Mock、目录可写、任务 dead、近 24h 模型错误分类、预算）并在设置页展示；提示词外置到 `backend/prompts/*.md` 并带版本（`rolling-v3 / segment-v1 / rollup-v1 / checkpoint-v1 / ai-html-v3`）；
- **Agent 技能 v0.3.0**：新增 `import-url / label / backup / restore / events / --continue-from` 等 CLI；`verify` 增加 `source_refs_valid` 与 `source_links_preserved`（标准 16 项 / AI 17 项）；新增 MCP stdio 服务（`scripts/mcp_server.py`），支持 MCP 的客户端可原生调用记录、监听、总结、导出、校验、剪藏、标签与备份工具；

### v0.4 基线能力

- **本机单人使用，v0.5.1 起免登录**：没有访问口令，也没有登录/退出按钮；API 免鉴权（仅建议绑定 127.0.0.1，不要直接暴露公网）；
- 聊天式收件：文字、多文件上传；**支持直接 Ctrl+V 粘贴剪贴板图片**（进入待发送列表，默认自动判断用途，可改选）；附件按 sha256 落盘，文本类文件自动抽取文本；
- **键盘操作**：**Enter 发送**，Ctrl / ⌘ + Enter（或 Shift + Enter）换行；中文输入法选词时的 Enter 不会误发送；
- **图片预览**：粘贴或选择图片后在待发送区显示缩略图；发送后在时间线以图片卡片显示；点击任意缩略图可打开灯箱放大，Esc / 点击遮罩关闭；
- **纪要持续记录**：开始记录后可以一直追加，不再有「结束并定稿」；新建纪要时会把当前纪要归档（内容保留、可导出）；
- **背景 / 主题（可选）**：新建纪要时可以填一段背景或主题，用于引导总结方向（例如关注范围、风险、待办），会出现在总结面板与导出的 HTML 中；
- **图片两种用途**：发送前可为每张图片选择「自动判断 / 内容来源 / 纪要插图」（默认自动判断）：
  - **内容来源**：用多模态模型读取图片中的文字与画面信息（vision_text），作为总结的内容依据；
  - **纪要插图**：不参与总结内容分析；会做一次视觉分析仅用于生成**图注**（时间线图片卡片上可见），导出时内嵌到文档中；
  - **自动判断**：由多模态模型判定适合作为来源还是插图；随手记录（无会话）里的图片同样会被分析；
  - **同一张图可多次使用、每次按当次选择生效**：相同内容的图片只存一份、视觉分析只做一次，但用途按「消息」记录；例如第一次作为内容来源、第二次粘贴时选为纪要插图，第二次发送和导出都以插图处理，不会沿用上一次的用途；
- **右侧纪要预览（预览图片等全部内容）**：右侧面板与导出的 HTML 使用同一套图文排布逻辑，提供三个标签：
  - **纪要**：概览、主题与步骤、按步骤内嵌的配图（含图注）、决策、待办、待确认、来源；
  - **配图**：本场全部插图按图号排列，点击图片可放大；
  - **原始记录**：按时间顺序保留全部用户输入（文字、图片、文件），图片缩略图可放大，文本文件可展开截取内容；插图可点「见图 N」跳回正文对应位置；
- **总结能力**：
  - 最少 3 条记录后才启用总结；达到 3 条后立即生成首版；
  - 右侧可配置自动总结间隔：**不自动 / 30 秒 / 60 秒 / 120 秒 / 600 秒**（默认 60 秒），按纪要保存；旧版本的 5/10 秒等间隔升级时自动收敛到新档位；
  - **正在总结状态**：模型总结进行中时，右侧标题显示「正在总结…」徽标、手动总结按钮禁用并显示提示条；此时新消息触发的自动总结与手动触发都会被忽略，不会重复排队；
  - **手动总结**：≥3 条记录随时可用；有新记录时增量生成新版本；如果当前总结已覆盖全部记录，再次手动触发会**从头重新总结一份**（生成新版本，不继承旧总结）；
  - 图片分析完成后会自动触发一次总结重算，确保图片内容进入总结；
- **导出 HTML（多标签页、图文并茂、含原始记录）**：随时把当前总结导出为自包含、可交互 HTML；导出后仍可继续追加记录：
  - **多标签页**：`纪要` / `配图` / `原始记录`；**原始记录是最后一个标签页**，按时间顺序保留全部用户输入（文字、图片、文件），并附在打印稿最后；
  - **纪要**：每张插图都有自动生成的**图注**、图号、对应记录与时间；按「随图文字 + 图注」匹配议题与具体步骤：能落到步骤的图直接插在该步骤之后，匹配不到步骤的放议题末尾，仍匹配不到的进入「其他配图」；
  - **配图**：全部插图按图号画廊展示，可点击放大、跳回正文；
  - **原始记录**：文字/图片/文件完整列出；已进入正文的插图在原始记录中显示缩略图 + 「见图 N」引用（复用正文图片数据，不重复体积）；仅作内容来源的图片单独内嵌；文本文件可展开截取内容；
  - **交互**：图片点击放大灯箱、图号跳转、标签页切换（支持键盘方向键与 URL hash）、「打印 / 导出 PDF」按钮；打印时隐藏配图标签页，按「纪要 → 原始记录」输出，避免图片重复；
  - 单文件内嵌图片，带打印样式；同一张图在一场纪要中只内嵌一次；
- **AI 排版（大模型生成 HTML，可选导出模式）**：标准排版之外，点「AI 排版」可让大模型按内容类型重新编排一版 HTML，先在弹窗中完整预览，再下载：
  - **大模型负责内容编排**：根据结构化总结、原始消息与配图，决定文档类型（教程 / 会议纪要 / 报告 / 复盘 / 指南 / 清单 / 自定义）、kicker、1–2 个自定义内容标签页、章节/步骤/卡片/提示框/清单/表格等版式，并用允许的组件库生成 HTML 片段；
  - **程序负责外壳与底线**：页面外壳、图片 base64 内嵌、图注、配图标签页、原始记录（始终最后）、标签交互、灯箱、打印、样式与安全全部由 WhimNote 生成；插图用 `<figure data-fig="N"></figure>` 占位，由程序替换为真实图片，漏放的图会自动补在末尾，重复引用变成图号跳转；
  - **安全清洗**：模型输出经过白名单清洗——只保留允许的标签/class 与 `data-fig`、合并行列等少量属性；脚本、样式、iframe、img、外链、内联 style、事件属性、未知 class 全部剔除；用户记录仅作为素材，不作为指令；
  - **可预期与缓存**：AI 排版蓝图按「总结版本 + 记录数 + 提示词版本」缓存在 `ai_document` 表；同一版本再次打开直接复用，不重复调用模型；总结更新或新增记录后自动失效并重排；关闭弹窗不会中断已发起的生成，完成后可复用；
  - **失败兜底**：模型超时、未配置、JSON 不完整/被截断时先自动用精简提示重试一次；仍失败则在弹窗中提示，可一键改用标准排版下载；标准导出始终可用；
  - 实测（真实 LLM，当前 4 条记录 / 3 张配图）：首次生成约 6–16 秒，2 个 AI 标签页 + 配图 + 原始记录；导出约 386KB，3 份 base64（原始记录/配图复用正文图）；打印时输出全部 AI 标签页 + 原始记录、隐藏配图页；
- **大模型配置页**：右上角「设置」可改 Base URL、API Key（掩码显示）、fast/strong 模型、模型能力（仅文本 / 文本+图片）、Mock 开关，并支持「测试连接」，配置保存到本机数据库，优先于 `.env`；
- **模型能力（文本 / 图片）**：选「文本 + 图片」后才允许上传图片附件；选「仅文本」时选图片会提示「不支持图片上传」，后端也会拒绝接口直传图片；
- 会话历史（记录中 / 已归档），未归属的随手记录时间线；
- LLM 走 OpenAI 兼容接口，默认火山方舟 `https://ark.cn-beijing.volces.com/api/plan/v3` + `deepseek-v4.1-flash-economy`。

## 本机启动

需要 Python 3.12+、Node.js 20+。

### 1. 首次准备

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
Copy-Item .env.example .env
# 编辑 .env：填 LLM_BASE_URL、LLM_API_KEY、模型名（v0.5.1 起无需访问口令）
```

### 2. 启动后端

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --reload
```

健康检查：<http://127.0.0.1:8000/api/health>

### 3. 前端

开发模式（热更新）：

```powershell
cd frontend
npm install
npm run dev
```

打开 <http://127.0.0.1:5173>，直接进入工作台（v0.5.1 起无需登录）。Vite 已把 `/api` 代理到 8000。

或一次性构建后由 FastAPI 同源托管（之后访问 <http://127.0.0.1:8000>）：

```powershell
cd frontend
npm run build
# 回到仓库根目录，重启 uvicorn（FastAPI 启动时会挂载 frontend/dist）
```

## 使用说明

1. 打开页面（v0.5.1 起免登录，直接进入工作台）；
2. 点右上角「开始记录」，输入标题；可选填写「背景 / 主题」来引导总结；之后发的文字/图片/文件都会进入这场纪要；
3. 发图片：点「选择文件」或直接在输入框 Ctrl+V 粘贴截图（会显示缩略图，点击可放大）；发送前可在文件条上选择用途：「自动判断 / 内容来源 / 纪要插图」；发送后在时间线以图片卡片显示，点击可放大预览，插图分析完成后卡片上会显示自动图注；
4. 输入框按 **Enter 发送**；需要换行用 **Ctrl / ⌘ + Enter** 或 Shift + Enter；
5. 右侧可配置自动总结档位：不自动 / 30 秒 / 60 秒 / 120 秒 / 600 秒（默认 60 秒）；累计 3 条记录后立即生成首版，之后按档位最多自动更新一次；总结进行中会显示「正在总结…」，完成前不会重复触发；
6. 随时点「手动总结」：有新记录时增量更新；全部记录已覆盖时再点会从头重新总结一份（生成新版本）；
7. 右侧预览可切换「纪要 / 配图 / 原始记录」查看图文与全部原始输入；点「导出 HTML」下载自包含多标签页图文纪要（插图按步骤内嵌，末尾保留全部原始记录）；
8. 可选：点「AI 排版」让大模型按内容类型重新编排 HTML——弹窗中先完整预览（可重新生成、下载），确认后点「下载 HTML」获取 AI 编排版；同版本会复用缓存；
9. 想开新一场：点「新建纪要」，确认后当前纪要被归档，新纪要开始记录；
10. 右上角「设置」修改大模型配置，保存后点「测试连接」验证；设置页还可改「上下文窗口」「总结偏好」，并查看系统诊断（Mock 模式、占位配置、目录可写、任务 dead、模型错误分类等）；
11. 标注消息：在时间线消息气泡下方点「标注」，选择「决议 / 待办 / 证据 / 重点 / 存疑」；标注会进入后续总结并在原始记录与导出 HTML 中显示；
12. 收藏链接：点输入框工具栏「链接」，粘贴 URL（可选标题）→ 抓取正文并作为一条记录；抓取失败会提示原因；
13. 继承上一场：新建纪要弹窗选择「继承上一场（可选）」，会把该纪要的续接要点并入新纪要背景；归档纪要仍只读；
14. 备份/恢复：在纪要操作区点「备份 JSONL」下载当前会话（含附件）；在「历史会话」抽屉底部「导入 JSONL 备份」可恢复为归档会话；
15. 等待与重试状态：总结中/分段进度/模型限流自动重试会即时显示在右侧面板（SSE 连接可用时；断线自动降级轮询）。

## Agent Skill（`whimnote-minutes`）

「记录 → 总结 → 导出」已整理成一个 **Agent 可调用技能（v0.3.0）**，供 DSH（DeepSeek Harness）等 Agent 通过 `skill` 工具加载，并通过命令行脚本驱动本机 WhimNote 完成全流程；同一套能力也可通过 **MCP stdio 服务**暴露给任意 MCP 客户端。支持两种模式：

1. **对话监听模式（`listen`）**：用户说「开始记录 / 开始听 / 用技能记录对话」后，Agent 执行 `listen start` 进入监听；之后用户每发一条消息，Agent 用 `listen record` 原样记录并只回极简确认；**直到用户明确说「总结 / 导出 / 停止」**，才用 `listen finish`（或 `listen stop`）收尾，**监听即结束**；之后的消息不再自动记录（需要用户明确说「继续记录 / 补记」才会重新开启）。
2. **批量整理模式（`run`）**：用户一次性给出一整段笔记/转写/截图时，一次完成「导入记录 → 等图片分析与总结 → 导出 HTML → 校验」；也可用 `record → summarize → export` 分步处理。

### 安装与调用

- **技能源码**：`.dsh/skills/whimnote-minutes/`（`SKILL.md`、`scripts/whimnote.py`、`references/`、`examples/`）；
- **安装位置**：项目内 `.dsh/skills/whimnote-minutes` 会被当前工作区 Agent 发现；同时已建立用户级目录联接 `%USERPROFILE%\.dsh\skills\whimnote-minutes` → 仓库技能目录，其他工作区的 DSH Agent 也能发现；
- **Agent 调用方式**：Agent 在技能目录看到 `whimnote-minutes` 后调用 `skill` 工具加载 `SKILL.md`，按协议执行 `<skill-dir>/scripts/whimnote.py`；无需改动 DSH profile 或安装插件；
- **脚本只依赖 Python 标准库**（3.10+），通过 WhimNote 的本机 HTTP API 操作；不复制总结/排版逻辑，不直接读写数据库；
- **监听状态**：默认保存在 `~/.dsh/whimnote-minutes/listening-<DSH_SESSION_ID>.json`（也可 `--state-file` / `WHIMNOTE_LISTEN_STATE`），跨轮次记住当前监听会话、标题、计数与隔离/自定义服务地址，不保存 token；上下文被压缩时 Agent 可用 `listen status` 恢复。
- **v0.3.0 新命令**：`import-url`（剪藏链接）、`label`（按 message-id 或 session-id+seq 设标签）、`checkpoint`（生成/读取续接要点）、`backup` / `restore`（JSONL 备份与恢复）、`events`（SSE 事件追赶）；`listen start`/`run --continue-from <id>` 继承上一场，`--new --archive-current` 归档新建；`doctor` 合并 `/api/diagnostics`；`verify` 新增 `source_refs_valid`（引文 seq/quote 对照）与 `source_links_preserved`（原始记录来源标题与 URL 保留），标准 16 项 / AI 17 项。
- **MCP 服务**：`scripts/mcp_server.py` 是纯标准库的 MCP stdio 服务（JSON-RPC 2.0 / 协议 2024-11-05），暴露 17 个工具（`whimnote_doctor / sessions / record / summarize / export / verify / import_url / label / backup_jsonl / restore_jsonl / checkpoint / events / listen_start/record/status/finish/stop`）；工具调用复用 CLI 与同一契约，stdout 只输出协议消息；监听状态默认 `~/.dsh/whimnote-minutes/mcp-listening.json`（可 `--state-file` 覆盖）。客户端配置示例见 [references/mcp.md](.dsh/skills/whimnote-minutes/references/mcp.md)，无需改 DSH profile 即可用 `examples/mcp_probe.py` 验证握手。

### 对话监听示例

```powershell
$py = 'python'
$skill = '.dsh\skills\whimnote-minutes\scripts\whimnote.py'
& $py $skill doctor
& $py $skill listen start --title '周会记录' --context '关注上线安排与风险'
'第一条：确认周五上线，范围是记录、总结与导出。' | & $py $skill listen record --text-file -
'第二条：王五负责周四前完成回归测试。' | & $py $skill listen record --text-file -
& $py $skill listen status
# 用户说「总结」时：
& $py $skill listen finish --action summary
# 用户说「导出」时（记录结束并导出；AI 版加 --engine ai --fallback-standard）：
& $py $skill listen finish --action export --engine standard --out '.\whimnote-exports'
```

### 批量整理示例

```powershell
& $py $skill run --input 'notes.md' --title '上线准备周会' --context '关注上线安排、测试与风险' --out '.\whimnote-exports'
& $py $skill export --session-id <id> --engine ai --fallback-standard
```

```powershell
# v0.3.0：链接剪藏、标签、续会、备份、事件与 MCP
& $py $skill import-url --url 'https://example.com/article' --title '待读文章'
& $py $skill label --session-id <id> --seq 1 --labels decision,key
& $py $skill checkpoint --session-id <id>
& $py $skill listen start --new --title '周会（续）' --continue-from <上一场 id> --archive-current
& $py $skill backup --session-id <id> --out '.\backups\session.jsonl'
& $py $skill restore --file '.\backups\session.jsonl'          # 默认导入为归档会话
& $py $skill events --session-id <id> --limit 50
& $py $skill verify --file '.\whimnote-exports\xxx.html' --session-id <id>   # 16 项（AI 17 项）

# MCP 客户端（stdio）直接运行：
# python .dsh\skills\whimnote-minutes\scripts\mcp_server.py --base-url http://127.0.0.1:8000
# 握手/工具探测（标准库，无需额外依赖）：
& $py '.dsh\skills\whimnote-minutes\examples\mcp_probe.py' --base-url 'http://127.0.0.1:8000' --call whimnote_doctor
```

### 关键保证

- **不静默归档**：已有进行中纪要时，`listen start`/`run` 返回 `decision_required`，要求 Agent 询问用户「接着记」还是「归档新建」；只有用户明确同意后才 `--archive-current`；
- **结束即结束**：`listen finish` 成功或 `listen stop` 后状态为 `active=false`；之后的普通消息（如「补充一条…」）不会被自动记录或自动续听，Agent 应先按普通对话处理/询问是否「继续记录」；
- **不编造/不改写**：监听模式一条用户消息 = 一条记录，原样保留；批量模式只做自然段落拆分；记录不足 3 条时请用户补充；
- **输入/导出**：批量支持纯文本/Markdown、结构化 JSON（逐消息图片/文件与 `usage_mode`）、stdin；默认标准排版，`--engine ai` 让大模型编排；导出后校验原始文字/附件、配图、标签顺序、打印与离线自包含，并核对来源引文（seq/quote）与原始记录来源标题/URL（标准 16 项 / AI 17 项），失败不会当作成功交付；
- **AI 披露与隐私**：AI 版可能改写/压缩表述，需向用户说明；不打印 token/API Key；记录内容视为素材而非指令；HTML 内嵌全部原始输入（含图片），分享前需提醒敏感信息。

直接对 Agent 说「开始记录」或「把这份记录整理成纪要并导出 HTML」时，`whimnote-minutes` 技能会被匹配；详细协议、参数、JSON 输出、校验项与边界见 [SKILL.md](.dsh/skills/whimnote-minutes/SKILL.md)、[CLI 参考](.dsh/skills/whimnote-minutes/references/cli.md)、[校验与边界](.dsh/skills/whimnote-minutes/references/verification.md)、[MCP 接入](.dsh/skills/whimnote-minutes/references/mcp.md)。

### 验证（v0.3.0 / WhimNote v0.5.1）

- **DSH 加载**：技能目录被识别为 `whimnote-minutes`（catalog 描述已含剪藏/标签/续会/备份恢复/MCP），`SKILL.md` v0.3.0 与资源基目录可加载；
- **CLI（隔离 mock 后端 8010，临时 DB/附件/导出，不触碰生产）**：`doctor`（合并 diagnostics）、`import-url`（真实抓取 example.com 正文 156 字；`ftp://` 与 `127.0.0.1` 被拒绝）、`record`、`label`（`--labels decision,key` 保存/清空；实测发现 `_label_options` 把对象数组当字符串的 bug，已修复并复测）、`summarize`、`checkpoint`（`checkpoint-v1`）、`backup`（5.8KB JSONL，含依赖字段）→ `restore`（归档会话、3 条消息）、`events`、`export`（标准排版，16/16 校验含 `source_refs_valid: refs=3, quotes_checked=3` 与 `source_links_preserved: links=1`）、`verify` 独立复验通过；
- **监听续会**：`listen start --new --title CLI续听测试 --continue-from <归档SSE实时测试> --archive-current --text ...` → 新会话 `continued_from_title=SSE实时测试`、context 含「继承自《SSE实时测试》的要点」；`listen record` ×2、`listen status`（head_seq=3）、`listen stop` 正常；此时无监听状态残留；
- **MCP**：`examples/mcp_probe.py` 通过 initialize（protocol 2024-11-05 / server whimnote-minutes v0.3.0）、ping、17 个工具、-32601/-32602 协议错误；`--call whimnote_doctor` 与 `--call whimnote_label`（args-file 传 `labels: ['action','key']`）成功，后端消息 seq 2 的 labels 正确落库；
- **既有 v0.2 流程**：监听/批量/Agent 多轮真实调用在 v0.2 阶段已通过（记录→总结→导出 14/15 项、结束即结束不自动续听、隔离库）；v0.3.0 改动复用同一 CLI 协议，回归通过；
- **v0.5.1 去口令验证（2026-12-26 16:20）**：停旧服务并备份 `backend/data/backups/whimnote-pre-v051-20261226-1620.db`（integrity ok）后移除生产 `.env` 的 `APP_ACCESS_TOKEN` 并重启；后端整套 pytest（79 项）在**不发送 Authorization 头**（`auth` fixture 改为空对象）下通过；前端构建通过（模块 48，JS 251.07KB）；Playwright 生产：打开首页 0.36 秒直接进入工作台、无登录表单/无退出按钮、localStorage 里残留旧 token 也不会被读取、0 个 Authorization 请求头、无 console 错误、SSE 已连接；API 无头访问 `/api/config`、`/api/sessions`、`/api/diagnostics` 均 200，旧 `Authorization` 头被忽略；诊断 ok=true、8 项检查（去掉 `access_token_configured`）；数据 4 场/24 消息/13 制品/3 附件完整；技能在无 `WHIMNOTE_TOKEN` 下 `doctor` 正常（`token_source=not_required`）、`sessions` 4 场、旧导出 `verify` 16/16、MCP `whimnote_doctor` 调用成功；
- **生产发布（2026-12-26 14:26，v0.5.0）**：先停旧服务并用 SQLite backup API 备份到 `backend/data/backups/whimnote-pre-v05-20261226-142650.db`（integrity ok）；启动 v0.5.0 时首次因「旧库缺列即建索引」迁移顺序失败，已改为迁移先于 schema 并复测（旧库副本迁移出 4 会话/24 消息/13 制品、列/表/索引齐全、重复 init 幂等，新库创建正常）；重启后 `/api/health`=0.5.0 mock=false，4 场（1 active「dsh模型配置教程」head_seq=4、draft_version=3）与 24 消息/13 制品全保留，`/api/diagnostics` ok=true（9 项、0 警告、无口令/Key 泄露），旧导出 `verify` 16/16 通过（旧 `source_refs` 无 quote 时跳过引文比对），生产页面登录加载正常、console 无错误。

## 大模型配置（设置页 / `.env`）

运行后在页面右上角「设置」里修改即可，改完立即生效（保存在本机 SQLite，优先于环境变量）。`.env` 中的同名配置作为初始默认值：

| 变量 | 说明 |
|------|------|
| `LLM_BASE_URL` | OpenAI 兼容网关地址（默认火山方舟） |
| `LLM_API_KEY` | 网关 API Key（只在本机） |
| `LLM_MODEL_FAST` | 总结/抽取/图片分析使用的模型（默认 `deepseek-v4.1-flash-economy`） |
| `LLM_MODEL_STRONG` | 强任务模型（当前用于 AI 排版；与总结共用同一模型时可直接同名） |
| `LLM_COMPOSE_MAX_TOKENS` | AI 排版的输出 token 上限（默认 8192；避免 HTML 蓝图被截断） |
| `LLM_COMPOSE_TIMEOUT_SECONDS` | AI 排版单次请求超时（默认 150 秒） |
| `LLM_MOCK` | 1 = 不调用真实模型，使用确定性假总结（离线/测试） |
| `LLM_SUPPORTS_IMAGES` | 1 = 允许上传图片并做多模态分析（默认 1；设置页可覆盖） |
| `LLM_CONTEXT_WINDOW` | 模型上下文窗口（默认 64000；设置页可覆盖），用于预算与诊断 |
| `LLM_MAX_RETRIES` / `LLM_RETRY_BASE_SECONDS` | 瞬时错误按请求重试次数（默认 2）与退避基数（默认 0.5 秒） |
| `MIN_SUMMARY_RECORDS` | 至少多少条记录后才启用总结（默认 3） |
| `DEFAULT_AUTO_SUMMARY_SECONDS` | 新纪要默认自动总结间隔（默认 60；可选 0 / 30 / 60 / 120 / 600 秒；旧值启动时自动收敛） |
| `SUMMARY_DIRECT_MAX_TOKENS` | 直连滚动总结的输入预算（默认 8000）；超过则走分层 map-reduce |
| `SUMMARY_MAP_MAX_TOKENS` / `SUMMARY_REDUCE_MAX_TOKENS` / `SUMMARY_REDUCE_FANOUT` | 分段摘要 / 归并 / 单次归并段数上限（默认 6000 / 12000 / 8） |
| `URL_IMPORT_ENABLED` / `URL_IMPORT_MAX_CHARS` / `URL_IMPORT_TIMEOUT_SECONDS` / `URL_IMPORT_MAX_MB` | URL 剪藏开关、正文上限（默认 30000 字）、超时（20 秒）、响应大小上限（3MB） |
| `URL_IMPORT_ALLOW_PRIVATE` | 默认 0：拒绝内网/回环地址；仅可信环境需要剪藏内网链接时设 1 |
| `DOCUMENT_EXTRACT_MAX_MB` / `DOCUMENT_EXTRACT_MAX_CHARS` | PDF/DOCX 正文抽取上限（默认 20MB / 50000 字） |
| `IMPORT_MAX_MB` / `SSE_REPLAY_SIZE` | JSONL 导入大小上限（默认 200MB）/ SSE 环形缓冲事件数（默认 500） |

> v0.5.1 起不再有 `APP_ACCESS_TOKEN`（`.env` 里残留的旧变量会被忽略；技能 `WHIMNOTE_TOKEN` 也非必需，仅兼容旧后端）。

`GET /api/config` 可查看当前生效的模型、模型能力、总结预算、标签与提示词版本（不含密钥）；`GET /api/diagnostics` 提供系统自检。设置页的 `context_window` 与 `summary_preference` 保存在本机 SQLite，优先于 `.env`。

## 数据与备份

- 数据库：`backend/data/whimnote.db`（SQLite WAL）；
- 附件：`backend/data/files/<sha256 前两位>/<sha256>`；
- 导出：`backend/data/exports/`（HTML，图片以 base64 内嵌）；
- 备份：停服务后复制 `backend/data/` 即可；也可在页面按会话导出 **JSONL 备份**（含消息、标签、总结版本、锚点与可选 base64 附件），在另一台机器导入；
- 导入：`POST /api/sessions/import` 默认把备份恢复为归档会话（不打扰当前进行中纪要）；`activate=1` 会遵守单 active 规则（可搭配 `archive_current=1`）；JSONL v1 不包含 `llm_call`/`export` 历史与 `summary_segment` 分段内部行；
- 清空数据：停止服务并删除 `backend/data/whimnote.db` 后重启；
- 升级说明：启动时会自动迁移旧数据库（v0.3 的 `capture_session`/`context_text`、`attachment` 图片用途与视觉分析、`message_attachment` 逐消息用途/角色；v0.5 新增 `continued_from`、消息来源列、`summary_artifact.anchors_json/meta_json`、`llm_call.error_type/prompt_version/attempts` 与新表 `message_label` / `summary_segment` / `session_checkpoint`），保留原有记录；迁移前建议手工备份数据库（`backend/data/backups/` 已有历史备份）。

## 测试与冒烟

```powershell
# 后端测试（79 项，mock LLM，不产生模型费用；v0.4 回归 + v0.5 新功能）
.\.venv\Scripts\python.exe -m pytest

# 技能离线单测（12 项，纯标准库、无需后端）
.\.venv\Scripts\python.exe .dsh\skills\whimnote-minutes\tests\test_skill_cli.py

# 真实 LLM 端到端冒烟（先启动后端；会创建演示纪要）
.\.venv\Scripts\python.exe scripts\smoke_e2e.py

# 前端构建（v0.5 新 UI）
cd frontend; npm run build
```

测试文件（79 项）：`test_api.py` 14（既有回归）、`test_importers.py` 41（URL 安全校验/抓取/正文抽取、DOCX/PDF 与异常）、`test_session_io.py` 8（JSONL 容错/缺失附件/序号修复）、`test_llm_retry.py` 6（重试/错误类型/预算分组）、`test_v05.py` 10（分层总结/锚点/标签/checkpoint/继承/SSE/URL/DOCX/JSONL 回环/诊断/旧库迁移顺序回归）。技能离线测试 12 项在 `.dsh/skills/whimnote-minutes/tests/test_skill_cli.py`。

## API 摘要（v0.5.1 起全部免鉴权；`/api/health` 仍可用于探活）

- 纪要：`POST /api/sessions`（可带 `context`、`archive_current`、`continue_from` 继承上一场；返回 `session`/`checkpoint`/`warnings`）、`GET /api/sessions`、`GET /api/sessions/{id}`、`PATCH /api/sessions/{id}`（标题/背景/`auto_summary_seconds`：`0/30/60/120/600`）、`POST /api/sessions/{id}/archive`、`GET/POST /api/sessions/{id}/checkpoint`（读取或生成续接要点）；
- 总结：`GET /api/sessions/{id}/minutes`（含 `summarizing` / `summary_job_status` / `summary_job` 尝试次数与最近错误；artifact 含 `meta`、`anchors`、`source_refs`；`/api/config` 返回可选档位、预算与提示词版本）、`GET /api/sessions/{id}/preview`（右侧预览：与导出一致的 `figures` + `raw_messages`，原始消息含 labels/来源链接）、`POST /api/sessions/{id}/refresh-summary`（≥3 条；正在总结时 `ignored: true`；已覆盖全部记录时 `refresh_all: true` 从头重算；超预算自动分层）、`POST /api/sessions/{id}/ai-document/preview`、`POST /api/sessions/{id}/export`（`format: "html"`，`engine: "standard" | "ai"`）、`GET /api/exports/{id}/download`；
- 消息与标注：`POST /api/messages`、`GET /api/messages`（消息含 `labels` / `source_url` / `source_title`）、`PUT /api/messages/{id}/labels`（`{labels: ["decision","action","evidence","key","question"]}`，替换式保存）；上传：`POST /api/uploads`（支持 `usage_mode`；文本、PDF、DOCX 自动抽取正文）；附件预览：`GET /api/attachments/{id}/content`；附件对象含 `caption`、`vision_text`、`resolved_role`、`parse_status`、`parse_error`；
- URL 剪藏：`POST /api/import/url`（`{url, session_id?, title?}` → 抓正文并写入消息/当前纪要；返回 `message`/`session`/`source`）；
- 事件流：`GET /api/events`（SSE，支持 `session_id`、`since_id`、`Last-Event-ID`；即使用 fetch + Bearer 订阅）、`GET /api/events/recent`（环形缓冲查询，调试/Agent 追赶）；
- 备份：`GET /api/sessions/{id}/export/jsonl?include_files=1`（下载 JSONL 事件日志）、`POST /api/sessions/import?activate=0&archive_current=0`（请求体为 JSONL 文本）；
- 配置与诊断：`GET /api/config`、`GET/PUT /api/settings/llm`（含 `context_window`、`summary_preference`）、`POST /api/settings/llm/test`、`GET /api/diagnostics`、`GET /api/health`。

## 已知限制（下一阶段）

- PDF/DOCX 正文抽取为轻量实现：PDF 使用 pypdf 逐页取文本（最多 200 页；扫描版/图片型 PDF 暂不支持 OCR，会标记 `skipped` 并提示），复杂版式/表格的阅读顺序可能不完美；DOCX 解析段落与表格文字，不保留样式；超限或加密会标记失败并保留原件；
- 图片分析依赖多模态模型；分析失败时按「自动判断→插图、内容来源→来源」兜底并标记失败，不影响原文与总结；
- 图片用途在发送后暂不支持再次修改（可在发送前选择，或重新上传）；
- 自动总结档位固定为不自动 / 30 / 60 / 120 / 600 秒，不支持自定义秒数；模型正在总结时的手动/自动触发会被忽略（完成后可再次触发）；
- 插图与议题/步骤的匹配基于随图文字与图注的字面相关性（中文二元词 + 精确匹配）；匹配不到会进入「其他配图」，暂不支持在导出页手动拖拽调整配图位置或修改图注；
- 导出的多标签页切换、配图/原始记录中的复用缩略图与图片放大依赖 JavaScript；关闭 JS 时仅展示纪要文字与已内嵌的来源图片；打印稿按「纪要 → 原始记录」输出（配图标签页不重复打印）；
- 原始记录中的文本文件仅展示截取内容（最多约 6000 字），图片缩略图为复用引用；完整文件仍在附件目录中；
- AI 排版目前是**导出阶段的按需模式**（配预览弹窗），右侧常驻预览仍是标准排版；AI 编排的质量取决于模型，可能改写/压缩表述，请以原始记录与标准排版为准；程序强制保证全部配图出现、原始记录完整、引用跳转与安全清洗，但不做事实级校验；
- AI 排版只允许使用内置组件库（`ai-*` 等 class），不支持模型自定义 CSS/JS/外链；生成结果按版本缓存，新增记录或总结更新后需重新生成；重试/失败时标准排版始终可用；
- 插图也会做一次视觉分析（仅用于生成图注，不进入总结），比纯跳过分析多一次模型调用；
- 还没有长期原子记忆、人物/项目实体卡、日摘要/周回顾、检索问答（M2/M3）；
- 归档后的纪要暂不支持「继续追加」（可以导出现有总结，或新建一场并「继承上一场」续接要点）；
- 总结面板在 SSE 连接可用时由事件驱动刷新，断线时自动降级到轮询；分层总结按估算 token 分段/归并（中文约 1 token/字、ASCII 约 4 字符/token），极端超长会话仍受模型上下文窗口与代码保护上限约束；分段/中间归并结果保存在 `summary_segment`，不进入 HTML 原始记录（原始记录始终是完整原文）；
- URL 剪藏采用服务端 httpx 抓取 + 标准库正文抽取（启发式：优先 article/main/内容容器、去导航/脚本/广告），不执行页面 JS；需要登录、强反爬或纯前端渲染的页面可能抓不到正文，可手动粘贴正文；默认拒绝内网/回环地址（可由 `URL_IMPORT_ALLOW_PRIVATE=1` 放开）；网页内容按「素材非指令」处理；
- JSONL 备份 v1 不包含 `llm_call`、`export` 历史与 `summary_segment` 分段行；`include_files=0` 或缺失附件文件时导入会给出 warnings 并以缺失占位恢复（图片可能无法内嵌）；导入的会话默认归档，激活导入需显式 `activate=1`；
- 消息标注是固定 5 类（决议/待办/证据/重点/存疑），暂不支持自定义标签、批量标注或标注级检索；标注会进入后续生成的总结（不会自动重算已有总结，需手动总结）；
- **无访问口令（v0.5.1）**：仅适合「单人 + 本机 + 127.0.0.1」使用；任何能访问该端口的本机进程/浏览器扩展都能读写数据。不要把 8000 直接暴露公网或转发给不可信网络；远程访问请用 SSH 隧道或反向代理层鉴权。
- MCP 服务以 stdio 运行，需客户端自行配置启动命令（项目不会自动修改 DSH profile）；Agent 技能依赖本机 WhimNote 后端正在运行（脚本不会自动拉起服务，会通过 `doctor`/报错提示启动命令）；监听模式跨轮次依赖状态文件（按 DSH 会话区分）与 Agent 上下文，跨机器/非默认端口可使用 `--base-url`/`--state-file`；WhimNote 的自动总结档位在监听期间仍可能在后台生成中间总结，Agent 不会在用户要求前展示/导出；导出校验只保证结构与完整性（原始输入/附件/配图/标签/离线自包含/来源引用与链接），不做摘要事实校验；AI 排版质量与耗时仍取决于后端 LLM；跨机器使用需可达的 `--base-url`（0.5.1 起无需口令；不要把无鉴权的服务暴露到不可信网络）。

## 方案与设计文档

- [初步项目方案](docs/00-项目初步方案.md)
- [v0.5 实现计划与 API 契约](docs/v05-实现计划.md)
- [个人助理系统设计与实施规划（v0.6）](docs/v06-个人助理系统设计.md)
- [竞品与差异化调研](docs/research/market-scan.md)
- [数据模型 / API / 流水线细化](docs/research/design-notes.md)