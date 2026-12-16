# 校验、API 依赖与边界

## 导出校验项

`run` / `export` 在下载文件后，会拉取 `/api/sessions/{id}/preview` 并用 `verify_export` 逐项检查；`verify` 命令可单独重跑。检查项（`export.verification.checks` 或 `verify` 的 `verification.checks`）：

| 名称 | 检查内容 | 失败常见原因 |
|---|---|---|
| `html_structure` | `<!doctype html>` 开头、`</html>` 结尾、非空、大小合理 | 下载不完整、文件不是 WhimNote 导出 |
| `title_present` | 会话标题出现在 HTML 中（提供会话时） | 会话/文件不匹配 |
| `tabs_present` | 至少两个 `data-tab` 按钮且含 `raw` | 不是多标签导出、模板异常 |
| `raw_tab_last` | 最后一个标签必须是原始记录 | 原始记录未放在最后 |
| `raw_panel_present` | 存在 `panel-raw` 与「原始记录」 | 缺原始记录面板 |
| `print_ready` | 含 `@media print` 与打印按钮 | 打印样式缺失 |
| `offline_self_contained` | 无外部资源引用（`script/link/img/iframe/source/video/audio/embed/object` 的 `http(s):`、`file:`、协议相对 URL，以及 CSS `url(http...)`；`data:` 允许） | 引入外链资源 |
| `ai_layout_marker` | `engine=ai` 时页面含「AI 编排」标记 | 引擎不匹配或文件为旧导出 |
| `raw_record_count` | `.raw-item` 数量等于预览中的全部原始消息数 | 缺消息、文件/会话已变更 |
| `raw_text_preserved` | 每条非空原始消息文字（按 HTML 转义、去首尾空白）都出现在 HTML 中 | 原始输入被截断/改写 |
| `raw_attachments_preserved` | 每个附件文件名都出现在 HTML 中 | 附件清单缺失 |
| `figure_count` | `.figure` 主图数量等于插图数 | 配图缺失/重复 |
| `figures_present` | 每张插图有 `id="fig-N"` 与 `data-clone="fig-img-N"` | 配图占位未被替换 |
| `figure_captions_present` | 每张插图的图注出现在 HTML 中 | 图注丢失 |
| `images_embedded` | 内嵌 `data:image/` 的 `<img>` 数量 ≥ 插图数 + 未进正文的来源图片数 | 图片未内嵌/丢失 |

**校验不覆盖**：摘要是否忠实于原始记录、决议/待办是否抽取正确、配图位置是否最合理、AI 排版文风是否合适。这些需要 Agent/用户阅读 `summary` 与原始记录判断；AI 版可能有改写/压缩，应以原始记录和标准版为准。

## 依赖的 WhimNote API

脚本只使用本机 WhimNote 的公开 HTTP API（`/api`，Bearer 或 query token；脚本用 Bearer，不落盘 token）：

| 用途 | 接口 |
|---|---|
| 健康/配置 | `GET /api/health`、`GET /api/config` |
| 会话 | `GET /api/sessions`、`POST /api/sessions`（`archive_current` 需显式）、`GET /api/sessions/{id}` |
| 消息 | `POST /api/messages`（`attachments: [{id, usage_mode}]`）、`GET /api/messages?session_id=...&limit=500` |
| 上传 | `POST /api/uploads`（multipart：`file`、`usage_mode`）；图片能力由 `/api/config.capabilities.supports_images` 检查 |
| 总结 | `GET /api/sessions/{id}/minutes`、`POST /api/sessions/{id}/refresh-summary` |
| 导出 | `POST /api/sessions/{id}/export`（`{format: "html", engine: "standard"|"ai"}`）、`GET /api/exports/{id}/download` |
| 校验/预览 | `GET /api/sessions/{id}/preview`（`figures` + `raw_messages`） |

## 导出引擎与 AI 排版

- **standard**：程序把结构化总结排成多标签 HTML（纪要 / 配图 / 原始记录），图片 base64 内嵌，原始记录在最后；稳定、无需 LLM。
- **ai**：后端调用大模型生成内容标签页（1–2 个）的 HTML 片段；程序负责外壳、图片、配图、原始记录、交互、打印与安全清洗；结果按「总结 artifact + head_seq + prompt 版本」缓存；失败时后端自动精简重试一次，仍失败返回 502；`--fallback-standard` 可自动回退。生成耗时常见 6–60 秒，取决于模型与内容量。
- 源图片（role=source）在原始记录中以 base64 内嵌；插图在正文/画廊内嵌一次，原始记录/画廊缩略图复用同一图片数据，因此文件不会因原始记录翻倍。

## 副作用与数据位置

- 记录会写入本机 WhimNote SQLite（`backend/data/whimnote.db`）与附件目录（`backend/data/files/`）；
- `run --archive-current` 会把当前 active 纪要置为 archived（这是唯一改变既有纪要状态的操作；不加该参数不会归档）；
- 导出会写入 WhimNote 的 `backend/data/exports/`，并复制一份到 `--out`（默认 `./whimnote-exports`，不覆盖同名旧文件）；
- `summarize --refresh` 会生成新版本；`export`/`summarize` 在总结过期时可能触发总结（按 WhimNote 规则消耗模型调用）；
- AI 排版蓝图缓存在 `ai_document` 表；新增记录或总结更新后自动失效重排；
- 脚本不删除任何纪要/消息/附件，也不修改 `.env`/模型配置。

## 对话监听模式（`listen`）补充

- `listen start` 只新建或复用/追加一场纪要，不会归档，除非显式 `--new --archive-current`（且需用户明确同意）；
- 每条 `listen record` 写入一条消息（含附件），不拆分、不改写；第一条文字可在 `title_auto=true` 时通过 `PATCH /sessions/{id}` 自动命名；
- 监听状态文件位于 `~/.dsh/whimnote-minutes/listening-<DSH_SESSION_ID>.json`（或 `--state-file`/`WHIMNOTE_LISTEN_STATE`）；只保存 session_id、标题、记录数、服务地址、起止原因/时间等，**不保存访问口令/API Key**；
- `listen finish --action summary` 只确保最新总结并结束监听，不生成 HTML；`--action export` 额外导出并校验；`listen stop` 直接结束监听、不调用服务；
- `listen finish` / `listen stop` 成功后状态为 `active=false`；之后不会自动记录消息，也不会自动重开监听（需要用户明确说「继续记录/补记」才由 Agent 执行 `listen start --session-id`）；
- WhimNote 自身仍可能按该纪要的自动总结档位在后台生成中间总结（例如 60 秒档），Agent 不会在用户要求前主动展示/导出；`listen finish` 会等待并确保总结覆盖全部记录；
- 如果服务在监听期间不可用，状态文件保持 active；恢复后 Agent 可重试 `listen record`/`listen finish`，或 `listen stop` 结束；
- 状态文件按 DSH 会话区分，避免不同对话互相覆盖；同一 DSH 会话内跨轮次继续监听依赖该文件与 Agent 上下文；上下文被压缩时可用 `listen status` 恢复。

## 隐私与限额

- 所有数据留在本机；WhimNote 的总结/视觉分析会调用用户配置的 LLM；导出 HTML 会内嵌原始文字与图片（包括截图），分享前需提醒敏感信息；
- 脚本不打印 token/API Key；`doctor` 只显示口令来源；
- 图片上传受 WhimNote `limits.max_upload_mb`（默认 50MB）限制；图片能力未开启时脚本会在创建会话前报错；
- 单条纯文本消息在 WhimNote 上限 200,000 字符；脚本按 ≤4000 字符切块并最多 120 条记录（超出时合并），保留全部输入；
- 记录不足 WhimNote `summary.min_records`（默认 3）时不会生成总结；脚本不会伪造记录来绕过门槛。

## 自检与维护

- 修改本技能或 WhimNote 导出模板后，建议依次运行：`doctor` → 用 `examples/sample-batch.json` 做一次 `run` → `verify`；监听模式建议用隔离后端（临时 `DATABASE_PATH`/`FILES_DIR`/`EXPORTS_DIR` + mock LLM）走一遍：`listen start` → 2–3 次 `listen record` → `listen status` → `listen finish --action export` → 再 `listen record`（应报未监听）；
- 当前技能版本：`0.2.0`；与 WhimNote `0.4.0` 的接口匹配；若 WhimNote API 字段变化，优先更新 `scripts/whimnote.py` 与本文档。