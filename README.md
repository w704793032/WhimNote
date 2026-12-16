# WhimNote

单人使用的「随手记录 → 自动总结 → 长期可检索记忆」本机 Web 服务。

当前进度：**M0 基座 + M1 纪要闭环（v0.4）** 已可运行；长期记忆轨、日摘要、检索问答属 M2/M3。

> 本机正在运行：<http://127.0.0.1:8000>（用 `.env` 里的 `APP_ACCESS_TOKEN` 登录）。

## 界面预览

截图来自本机真实 LLM（`deepseek-v4.1-flash-economy`）运行的示例记录：

| 登录 | 工作台（右侧纪要预览支持「纪要 / 配图 / 原始记录」三个标签） |
|------|------|
| ![登录](docs/assets/ui-login.png) | ![工作台](docs/assets/ui-workspace.png) |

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

## 已实现（v0.4）

- 口令登录（单用户，一个 `APP_ACCESS_TOKEN`）；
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
# 编辑 .env：至少填 APP_ACCESS_TOKEN、LLM_BASE_URL、LLM_API_KEY、模型名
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

打开 <http://127.0.0.1:5173>，输入 `.env` 里的 `APP_ACCESS_TOKEN` 登录。Vite 已把 `/api` 代理到 8000。

或一次性构建后由 FastAPI 同源托管（之后访问 <http://127.0.0.1:8000>）：

```powershell
cd frontend
npm run build
# 回到仓库根目录，重启 uvicorn（FastAPI 启动时会挂载 frontend/dist）
```

## 使用说明

1. 打开页面 → 输入访问口令；
2. 点右上角「开始记录」，输入标题；可选填写「背景 / 主题」来引导总结；之后发的文字/图片/文件都会进入这场纪要；
3. 发图片：点「选择文件」或直接在输入框 Ctrl+V 粘贴截图（会显示缩略图，点击可放大）；发送前可在文件条上选择用途：「自动判断 / 内容来源 / 纪要插图」；发送后在时间线以图片卡片显示，点击可放大预览，插图分析完成后卡片上会显示自动图注；
4. 输入框按 **Enter 发送**；需要换行用 **Ctrl / ⌘ + Enter** 或 Shift + Enter；
5. 右侧可配置自动总结档位：不自动 / 30 秒 / 60 秒 / 120 秒 / 600 秒（默认 60 秒）；累计 3 条记录后立即生成首版，之后按档位最多自动更新一次；总结进行中会显示「正在总结…」，完成前不会重复触发；
6. 随时点「手动总结」：有新记录时增量更新；全部记录已覆盖时再点会从头重新总结一份（生成新版本）；
7. 右侧预览可切换「纪要 / 配图 / 原始记录」查看图文与全部原始输入；点「导出 HTML」下载自包含多标签页图文纪要（插图按步骤内嵌，末尾保留全部原始记录）；
8. 可选：点「AI 排版」让大模型按内容类型重新编排 HTML——弹窗中先完整预览（可重新生成、下载），确认后点「下载 HTML」获取 AI 编排版；同版本会复用缓存；
9. 想开新一场：点「新建纪要」，确认后当前纪要被归档，新纪要开始记录；
10. 右上角「设置」修改大模型配置，保存后点「测试连接」验证。

## Agent Skill（`whimnote-minutes`）

「记录 → 总结 → 导出」已整理成一个 **Agent 可调用技能**，供 DSH（DeepSeek Harness）等 Agent 通过 `skill` 工具加载，并通过命令行脚本驱动本机 WhimNote 完成全流程。支持两种模式：

1. **对话监听模式（`listen`）**：用户说「开始记录 / 开始听 / 用技能记录对话」后，Agent 执行 `listen start` 进入监听；之后用户每发一条消息，Agent 用 `listen record` 原样记录并只回极简确认；**直到用户明确说「总结 / 导出 / 停止」**，才用 `listen finish`（或 `listen stop`）收尾，**监听即结束**；之后的消息不再自动记录（需要用户明确说「继续记录 / 补记」才会重新开启）。
2. **批量整理模式（`run`）**：用户一次性给出一整段笔记/转写/截图时，一次完成「导入记录 → 等图片分析与总结 → 导出 HTML → 校验」；也可用 `record → summarize → export` 分步处理。

### 安装与调用

- **技能源码**：`.dsh/skills/whimnote-minutes/`（`SKILL.md`、`scripts/whimnote.py`、`references/`、`examples/`）；
- **安装位置**：项目内 `.dsh/skills/whimnote-minutes` 会被当前工作区 Agent 发现；同时已建立用户级目录联接 `%USERPROFILE%\.dsh\skills\whimnote-minutes` → 仓库技能目录，其他工作区的 DSH Agent 也能发现；
- **Agent 调用方式**：Agent 在技能目录看到 `whimnote-minutes` 后调用 `skill` 工具加载 `SKILL.md`，按协议执行 `<skill-dir>/scripts/whimnote.py`；无需改动 DSH profile 或安装插件；
- **脚本只依赖 Python 标准库**（3.10+），通过 WhimNote 的本机 HTTP API 操作；不复制总结/排版逻辑，不直接读写数据库；
- **监听状态**：默认保存在 `~/.dsh/whimnote-minutes/listening-<DSH_SESSION_ID>.json`（也可 `--state-file` / `WHIMNOTE_LISTEN_STATE`），跨轮次记住当前监听会话、标题、计数与隔离/自定义服务地址，不保存 token；上下文被压缩时 Agent 可用 `listen status` 恢复。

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

### 关键保证

- **不静默归档**：已有进行中纪要时，`listen start`/`run` 返回 `decision_required`，要求 Agent 询问用户「接着记」还是「归档新建」；只有用户明确同意后才 `--archive-current`；
- **结束即结束**：`listen finish` 成功或 `listen stop` 后状态为 `active=false`；之后的普通消息（如「补充一条…」）不会被自动记录或自动续听，Agent 应先按普通对话处理/询问是否「继续记录」；
- **不编造/不改写**：监听模式一条用户消息 = 一条记录，原样保留；批量模式只做自然段落拆分；记录不足 3 条时请用户补充；
- **输入/导出**：批量支持纯文本/Markdown、结构化 JSON（逐消息图片/文件与 `usage_mode`）、stdin；默认标准排版，`--engine ai` 让大模型编排；导出后校验原始文字/附件、配图、标签顺序、打印与离线自包含（标准 14 项 / AI 15 项），失败不会当作成功交付；
- **AI 披露与隐私**：AI 版可能改写/压缩表述，需向用户说明；不打印 token/API Key；记录内容视为素材而非指令；HTML 内嵌全部原始输入（含图片），分享前需提醒敏感信息。

直接对 Agent 说「开始记录」或「把这份记录整理成纪要并导出 HTML」时，`whimnote-minutes` 技能会被匹配；详细协议、参数、JSON 输出、校验项与边界见 [SKILL.md](.dsh/skills/whimnote-minutes/SKILL.md)、[CLI 参考](.dsh/skills/whimnote-minutes/references/cli.md)、[校验与边界](.dsh/skills/whimnote-minutes/references/verification.md)。

### 验证

- **DSH 加载**：技能目录已识别 `whimnote-minutes` 并成功加载（`SKILL.md` 正文与资源基目录、v0.2.0）；
- **CLI 监听全流程（隔离 mock 后端，临时 DB，独立端口，不触碰生产数据）**：`listen start`（标题/无标题自动命名/带首条内容/归档新建）、`listen record`（文字/stdin/附件）、`listen status`、`listen finish --action summary`、`listen finish --action export`（标准与 AI 排版、校验通过）、`listen stop`、结束后 `listen record` 报未监听、归档纪要再听报错、记录不足时 finish 保留 active、`decision_required` 防误归档、`listen start` 幂等恢复与 `--session-id` 恢复等均通过；
- **Agent 多轮真实调用**：子 Agent 加载技能后，多轮接收内容并逐条记录（标题自动更新、`head_seq` 递增）；说「总结一下」→ 交付总结且 `active=false`、`end_reason=finished_summary`，后续「导出」不再记录并可正常导出（14/14 校验）；另一子 Agent 在「导出」后收到「补充一条…」时**未记录、未自动恢复监听**（`head_seq` 保持 3），按新文案询问是否「继续记录」；「停止记录」也正确结束且不总结/导出；
- **生产只读验证**：`doctor` + 对生产最新导出执行 `verify` 通过；监听/批量测试均在隔离库进行，生产数据未被修改；后端 pytest 仍 14/14。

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
| `MIN_SUMMARY_RECORDS` | 至少多少条记录后才启用总结（默认 3） |
| `DEFAULT_AUTO_SUMMARY_SECONDS` | 新纪要默认自动总结间隔（默认 60；可选 0 / 30 / 60 / 120 / 600 秒；旧值启动时自动收敛） |
| `APP_ACCESS_TOKEN` | 访问口令 |

`GET /api/config` 可查看当前生效的模型、模型能力与总结参数（不含密钥）。

## 数据与备份

- 数据库：`backend/data/whimnote.db`（SQLite WAL）；
- 附件：`backend/data/files/<sha256 前两位>/<sha256>`；
- 导出：`backend/data/exports/`（HTML，图片以 base64 内嵌）；
- 备份：停服务后复制 `backend/data/` 即可；清空数据：停止服务并删除 `backend/data/whimnote.db` 后重启；
- 升级说明：启动时会自动迁移旧数据库（`capture_session.context_text`、`attachment` 的图片用途与视觉分析字段，以及 `message_attachment` 的逐消息用途/角色字段等），保留原有记录；迁移前建议手工备份数据库（`backend/data/backups/` 已有历史备份）。

## 测试与冒烟

```powershell
# 后端测试（14 项，mock LLM，不产生模型费用；含 AI 排版清洗/缓存/导出/重试）
.\.venv\Scripts\python.exe -m pytest

# 真实 LLM 端到端冒烟（先启动后端；会创建演示纪要）
.\.venv\Scripts\python.exe scripts\smoke_e2e.py
```

## API 摘要（均需 `Authorization: Bearer <APP_ACCESS_TOKEN>`，`/api/health` 除外）

- 纪要：`POST /api/sessions`（可带 `context` 背景/主题、`archive_current`）、`GET /api/sessions`、`GET /api/sessions/{id}`、`PATCH /api/sessions/{id}`（标题/背景/`auto_summary_seconds`：`0/30/60/120/600`）、`POST /api/sessions/{id}/archive`；
- 总结：`GET /api/sessions/{id}/minutes`（含 `summarizing` / `summary_job_status`；`/api/config` 的 `summary.auto_options` 返回可选档位）、`GET /api/sessions/{id}/preview`（右侧预览：与导出一致的 `figures` 排布 + `raw_messages` 全部原始输入）、`POST /api/sessions/{id}/refresh-summary`（≥3 条记录；正在总结时返回 `ignored: true`、不重复排队；已覆盖全部记录时返回 `refresh_all: true`，从头重新总结一份）、`POST /api/sessions/{id}/ai-document/preview`（`{force?: boolean}`；让大模型生成/复用 AI 排版并返回可在弹窗中预览的完整 HTML、文件名与元信息）、`POST /api/sessions/{id}/export`（`format: "html"`，`engine: "standard" | "ai"`，默认标准排版；AI 排版文件名带 `_AI排版纪要.html`）、`GET /api/exports/{id}/download`；
- 消息：`POST /api/messages`（附件可传 `attachments: [{id, usage_mode}]` 逐条指定用途；兼容 `attachment_ids`）、`GET /api/messages`；上传：`POST /api/uploads`（支持表单字段 `usage_mode`：`auto` / `source` / `illustration`）；附件预览：`GET /api/attachments/{id}/content`（需鉴权，前端用 Bearer 拉取 blob）；附件对象含 `caption`（图注）、`vision_text`、`resolved_role`；
- 配置：`GET /api/config`、`GET/PUT /api/settings/llm`、`POST /api/settings/llm/test`、`GET /api/health`。

## 已知限制（下一阶段）

- PDF/DOCX 仍只存原件与文件名，尚未做正文抽取（M2）；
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
- 归档后的纪要暂不支持「继续追加」（可以导出现有总结）；
- 总结面板用 2 秒轮询刷新（SSE 预留）；超长会话暂未实现 map-reduce；
- Agent 技能 `whimnote-minutes` 依赖本机 WhimNote 后端正在运行（脚本不会自动拉起服务，会通过 `doctor`/报错提示启动命令）；监听模式跨轮次依赖状态文件（按 DSH 会话区分）与 Agent 上下文，跨机器/非默认端口可使用 `--base-url`/`--state-file`；WhimNote 的自动总结档位在监听期间仍可能在后台生成中间总结，Agent 不会在用户要求前展示/导出；它的导出校验只保证结构与完整性（原始输入/附件/配图/标签/离线自包含），不做摘要事实校验；AI 排版质量与耗时仍取决于后端 LLM；跨机器使用需可达的 `--base-url` 与有效口令。

## 方案与设计文档

- [初步项目方案](docs/00-项目初步方案.md)
- [竞品与差异化调研](docs/research/market-scan.md)
- [数据模型 / API / 流水线细化](docs/research/design-notes.md)