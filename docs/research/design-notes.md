# WhimNote 设计笔记（可直接照着写代码）

> 单用户自用，不做用户管理；owner_id 全表预留（当前恒为 'local'），日后多用户不用改表。
> 时间列统一 INTEGER UTC epoch 秒；主键统一 TEXT ULID；JSON 列存 TEXT，读写时用 json 校验。
> 存储：元数据全在 SQLite（WAL），附件按 data/blobs/<sha256[:2]>/<sha256> 落盘；/api/v1/* 一律 Authorization: Bearer $APP_ACCESS_TOKEN（常数时间比较），CORS 只放开本地前端。（注：v0.5.1 起访问口令已移除，仅保留 127.0.0.1 监听边界，见方案 §17.17——这段为 v0.4 早期调研快照。）
> 迁移：schema.sql 为全量基线；变更走 migrations/00N_*.sql + schema_migrations，启动按 version 顺序执行，执行前 VACUUM INTO 备份。

## 0. 建模总则

- 原始输入不可变：message / attachment / feedback 只追加；派生结果（summary_artifact / memory_atom / digest）可重算、可版本化。
- 临时总结 / 定稿 / 人工编辑都是 summary_artifact 的不同 kind，用 parent_id + version 成链，绝不原地覆盖。
- 幂等三件套：客户端 client_msg_id；业务 dedupe_key（job 部分唯一索引）；内容 sha256 / content_hash。
- 软删（deleted_at / status='deleted'）+ 引用快照（quote），删源消息后引用不悬空。
- 日切 / 周报按 owner.timezone 计算；时间线查询按 UTC 存、本地展示。

## 1. SQLite DDL 草案（schema.sql）

```sql
PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA foreign_keys=ON; PRAGMA busy_timeout=5000;

-- ── 主体 / 迁移
CREATE TABLE owner (id TEXT PRIMARY KEY, display_name TEXT NOT NULL DEFAULT 'Me',
  timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai', created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')));
CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL,
  applied_at INTEGER NOT NULL DEFAULT (strftime('%s','now')));

-- ── 收件 / 纪要会话
CREATE TABLE capture_session (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  title TEXT NOT NULL DEFAULT '未命名纪要', status TEXT NOT NULL DEFAULT 'draft'
    CHECK (status IN ('draft','active','paused','closing','closed','reopened','discarded')),
  started_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), ended_at INTEGER, closed_at INTEGER,
  head_seq INTEGER NOT NULL DEFAULT 0, last_covered_seq INTEGER NOT NULL DEFAULT 0,  -- 增量总结游标
  draft_version INTEGER NOT NULL DEFAULT 0, head_artifact_id TEXT, final_artifact_id TEXT, minutes_id TEXT,
  auto_close_at INTEGER, client_token TEXT, meta_json TEXT NOT NULL DEFAULT '{}',
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')));

CREATE TABLE message (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  capture_session_id TEXT REFERENCES capture_session(id),  -- NULL=零散记录，走长期记忆轨
  seq INTEGER, client_msg_id TEXT,                          -- 会话内序号 / 客户端幂等键
  role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user','assistant','system')),
  kind TEXT NOT NULL DEFAULT 'text' CHECK (kind IN ('text','attachment','mixed','voice')),
  text TEXT NOT NULL DEFAULT '', text_chars INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'ready' CHECK (status IN ('pending','processing','ready','failed','deleted')),
  error TEXT, meta_json TEXT NOT NULL DEFAULT '{}', deleted_at INTEGER,
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')));

CREATE TABLE attachment (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  sha256 TEXT NOT NULL, size_bytes INTEGER NOT NULL, mime TEXT NOT NULL, ext TEXT,
  storage_path TEXT NOT NULL, orig_name TEXT, width INTEGER, height INTEGER, page_count INTEGER,
  parse_status TEXT NOT NULL DEFAULT 'pending' CHECK (parse_status IN ('pending','parsed','failed','skipped')),
  parse_error TEXT, text_path TEXT, text_chars INTEGER, ref_count INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), UNIQUE (owner_id, sha256));  -- 附件 hash 去重

CREATE TABLE message_attachment (message_id TEXT NOT NULL REFERENCES message(id) ON DELETE CASCADE,
  attachment_id TEXT NOT NULL REFERENCES attachment(id), ordinal INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (message_id, attachment_id));

-- ── 纪要（临时总结 / 定稿）
CREATE TABLE minutes (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  session_id TEXT NOT NULL UNIQUE REFERENCES capture_session(id),  -- 1:1 会话
  status TEXT NOT NULL DEFAULT 'rolling' CHECK (status IN ('rolling','finalizing','final','edited','stale')),
  head_artifact_id TEXT, draft_artifact_id TEXT, final_artifact_id TEXT, version INTEGER NOT NULL DEFAULT 0,
  title TEXT, one_line TEXT, key_points_json TEXT NOT NULL DEFAULT '[]', action_items_json TEXT NOT NULL DEFAULT '[]',
  source_msg_from INTEGER, source_msg_to INTEGER, finalized_at INTEGER, user_edited_at INTEGER,
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')));

CREATE TABLE summary_artifact (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  scope TEXT NOT NULL CHECK (scope IN ('session','digest')), target_id TEXT NOT NULL,  -- 多态，无 FK
  kind TEXT NOT NULL CHECK (kind IN ('rolling_draft','final','manual_edit','digest')), version INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','ready','superseded','frozen','failed')),
  parent_id TEXT REFERENCES summary_artifact(id), covered_from_seq INTEGER, covered_to_seq INTEGER,
  content_json TEXT NOT NULL DEFAULT '{}', md TEXT NOT NULL DEFAULT '',
  sections_json TEXT NOT NULL DEFAULT '[]',       -- 分节锁 {key,title,md,locked,user_edited}
  source_refs_json TEXT NOT NULL DEFAULT '[]',    -- [{type:'message',id,seq,quote}]
  token_count INTEGER, model TEXT, prompt_version TEXT, user_edited INTEGER NOT NULL DEFAULT 0,
  created_by TEXT NOT NULL DEFAULT 'system' CHECK (created_by IN ('system','user')),
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), superseded_by TEXT REFERENCES summary_artifact(id),
  UNIQUE (scope, target_id, kind, version));

-- ── 长期记忆原子
CREATE TABLE memory_atom (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  kind TEXT NOT NULL CHECK (kind IN ('event','preference','progress','todo','relation','idea','fact','emotion','habit','decision')),
  content TEXT NOT NULL, normalized_text TEXT NOT NULL DEFAULT '', content_hash TEXT NOT NULL,  -- 精确去重
  dedupe_key TEXT,                          -- kind+实体+槽位 规范化键，如 todo:projectX:上线
  occurred_at INTEGER, temporal_kind TEXT NOT NULL DEFAULT 'point'
    CHECK (temporal_kind IN ('point','range','ongoing','recurring','none')),
  valid_from INTEGER, valid_until INTEGER,  -- 双时态：事实有效期
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','active','merged','superseded','deleted')),
  superseded_by TEXT REFERENCES memory_atom(id), supersedes TEXT REFERENCES memory_atom(id),
  importance REAL NOT NULL DEFAULT 0.5 CHECK (importance BETWEEN 0 AND 1),
  confidence REAL NOT NULL DEFAULT 0.6 CHECK (confidence BETWEEN 0 AND 1),
  pinned INTEGER NOT NULL DEFAULT 0, sensitivity TEXT NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal','private','secret')),
  source_message_id TEXT REFERENCES message(id), source_session_id TEXT REFERENCES capture_session(id),
  quote TEXT, embedding_ref TEXT, mention_count INTEGER NOT NULL DEFAULT 1, last_seen_at INTEGER,
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')));

CREATE TABLE entity (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  type TEXT NOT NULL CHECK (type IN ('person','org','project','place','topic','tool','event')),
  name TEXT NOT NULL, canonical_name TEXT NOT NULL, aliases_json TEXT NOT NULL DEFAULT '[]', note TEXT,
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
  UNIQUE (owner_id, type, canonical_name));
CREATE TABLE atom_entity (atom_id TEXT NOT NULL REFERENCES memory_atom(id) ON DELETE CASCADE,
  entity_id TEXT NOT NULL REFERENCES entity(id) ON DELETE CASCADE,
  role TEXT NOT NULL DEFAULT 'mention' CHECK (role IN ('subject','object','participant','mention','location','tag')),
  weight REAL NOT NULL DEFAULT 1.0, PRIMARY KEY (atom_id, entity_id, role));

CREATE TABLE task_progress (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  task_key TEXT NOT NULL, title TEXT NOT NULL,  -- 稳定业务键，幂等更新同一行
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','blocked','done','cancelled')),
  progress_pct INTEGER CHECK (progress_pct BETWEEN 0 AND 100), due_at INTEGER,
  last_atom_id TEXT REFERENCES memory_atom(id), milestone_json TEXT NOT NULL DEFAULT '[]',
  started_at INTEGER, done_at INTEGER, created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
  updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), UNIQUE (owner_id, task_key));

CREATE TABLE digest (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  kind TEXT NOT NULL CHECK (kind IN ('daily','weekly','monthly')), period_key TEXT NOT NULL,  -- 本地日期/周
  period_start INTEGER NOT NULL, period_end INTEGER NOT NULL, timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
  status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','ready','failed','skipped')),
  artifact_id TEXT REFERENCES summary_artifact(id), md TEXT NOT NULL DEFAULT '',
  stats_json TEXT NOT NULL DEFAULT '{}', model TEXT, error TEXT, generated_at INTEGER,
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), UNIQUE (owner_id, kind, period_key));

-- ── 基础设施：任务 / 导出 / 反馈
CREATE TABLE job (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id), type TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','succeeded','failed','dead','cancelled')),
  dedupe_key TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}', priority INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5,
  scheduled_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), started_at INTEGER, finished_at INTEGER,
  heartbeat_at INTEGER, lease_until INTEGER, progress REAL NOT NULL DEFAULT 0, cursor_json TEXT NOT NULL DEFAULT '{}',
  last_error TEXT, result_json TEXT, created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
  updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')));

CREATE TABLE export (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  target_type TEXT NOT NULL CHECK (target_type IN ('minutes','digest','memory_bundle')), target_id TEXT NOT NULL,
  artifact_id TEXT REFERENCES summary_artifact(id),  -- 快照绑定，后续编辑不影响已导出文件
  format TEXT NOT NULL CHECK (format IN ('md','docx','pdf','json','zip')),
  status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','rendering','ready','failed','superseded')),
  file_path TEXT, file_sha256 TEXT, size_bytes INTEGER, stale INTEGER NOT NULL DEFAULT 0,
  error TEXT, expires_at INTEGER, created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), finished_at INTEGER);

CREATE TABLE feedback (id TEXT PRIMARY KEY, owner_id TEXT NOT NULL REFERENCES owner(id),
  target_type TEXT NOT NULL CHECK (target_type IN ('memory_atom','digest','minutes','summary_artifact','entity')),
  target_id TEXT NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('confirm','correct','pin','unpin','delete','restore','merge','split','reject')),
  payload_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','applied','rejected')),
  applied_at INTEGER, created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')), updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')));

-- ── 索引（关键路径）
CREATE UNIQUE INDEX ux_message_client ON message(owner_id, client_msg_id) WHERE client_msg_id IS NOT NULL;
CREATE UNIQUE INDEX ux_message_seq ON message(capture_session_id, seq) WHERE seq IS NOT NULL;
CREATE INDEX ix_message_session ON message(capture_session_id, seq);
CREATE INDEX ix_message_owner_time ON message(owner_id, created_at);
CREATE INDEX ix_session_owner_status ON capture_session(owner_id, status);
CREATE UNIQUE INDEX ux_atom_hash ON memory_atom(owner_id, content_hash) WHERE status IN ('active','merged');
CREATE INDEX ix_atom_timeline ON memory_atom(owner_id, occurred_at DESC) WHERE status != 'deleted';
CREATE INDEX ix_atom_dedupe ON memory_atom(owner_id, kind, dedupe_key);
CREATE INDEX ix_atom_source ON memory_atom(source_message_id);
CREATE INDEX ix_task_due ON task_progress(owner_id, status, due_at);
CREATE UNIQUE INDEX ux_digest_period ON digest(owner_id, kind, period_key);
CREATE UNIQUE INDEX ux_export_live ON export(owner_id, artifact_id, format) WHERE status IN ('queued','rendering');
CREATE UNIQUE INDEX ux_job_dedupe_live ON job(owner_id, type, dedupe_key) WHERE status IN ('queued','running');
CREATE INDEX ix_job_pick ON job(status, priority DESC, scheduled_at) WHERE status = 'queued';
CREATE INDEX ix_job_lease ON job(status, lease_until) WHERE status = 'running';
CREATE INDEX ix_feedback_target ON feedback(target_type, target_id);
CREATE INDEX ix_artifact_chain ON summary_artifact(scope, target_id, kind, version DESC);

-- ── FTS5：contentless，rowid=源表 rowid，由 reindex_fts job 增量维护（不用触发器，方便换词典重建）
CREATE VIRTUAL TABLE atom_fts_trgm USING fts5(text, tokenize='trigram', content='');
CREATE VIRTUAL TABLE atom_fts_seg USING fts5(text_seg, tokenize="unicode61 remove_diacritics 2", content='');
CREATE VIRTUAL TABLE message_fts USING fts5(text, tokenize='trigram', content='');
-- 可选：CREATE VIRTUAL TABLE vec_atom USING vec0(atom_rowid INTEGER PRIMARY KEY, embedding FLOAT[1024]);
```

## 2. 状态机

### capture_session
draft（壳已建未收消息，24h 无消息可清理）→ active（首条消息）→ paused（用户暂停，不自动总结）→ active/closing；active、paused → closing（用户结束）→ closed（finalize 成功）| active（失败/取消回退）；closed → reopened → active（继续记录，旧 final 冻结）；任意 → discarded（软删）。closing 中拒收新消息（409 code=session_closing），其余非法流转一律 409。

### minutes 与 summary_artifact
minutes：rolling（有临时草稿）→ finalizing（finalize job 运行）→ final；final → edited（用户编辑产生 manual_edit）→ final；reopened 后 final → stale → rolling（新周期）。
artifact：pending（LLM 生成中）→ ready；ready → superseded（被更新版本取代）| frozen（final/导出快照，不可覆盖）| failed（失败，保留上一版 head）。
不变量：同 target+kind 的 version 单调递增；同一 target 至多 1 个 pending、至多 1 个 frozen final（reopen 后新 final 才把旧 final 置 superseded）。

### memory_atom
pending（抽取落库待归并）→ active；active → merged（并入他原子）| superseded（被新事实取代）| deleted；merged/superseded → deleted；pinned 与 status 正交。归并/取代事务同时更新 superseded_by、supersedes 与 valid_until。

### job
queued → running（领取写 lease_until=now+120，heartbeat 30s）；running → succeeded | failed | cancelled；failed → queued（backoff 且 attempts<max）| dead（达上限）；running 且 lease 超时 → queued（watchdog 重入队，attempts+1）；dead → queued（人工重试，attempts 归零）。

## 3. REST API 列表（/api/v1 前缀，JSON；错误统一 {error:{code,message,detail}}；列表用 cursor 分页）

【收件】`POST /uploads`：multipart → 201 {attachment_id, sha256, deduped, parse_status}，sha256 命中复用已有行；`POST /messages`：{text?, attachment_ids[], client_msg_id, capture_session_id?} → 201 {message_id, seq}，client_msg_id 重复 → 200 返回原消息；`GET /messages?session_id&before_seq&limit=50` 倒序分页；`DELETE /messages/{id}` 软删；`GET /inbox?limit` 未归属会话的零散消息。
【纪要】`POST /sessions`：{title?, client_token} → 201，同 token 幂等；`GET /sessions?status&cursor&limit`；`GET /sessions/{id}` → 会话 + minutes 概要 + head_artifact_id；`PATCH /sessions/{id}`：{title, action: start|pause|resume|reopen|discard}，按 §2 校验；`POST /sessions/{id}/messages` 强制分配 seq。
【纪要】`GET /sessions/{id}/minutes` → minutes + head artifact（md/content_json/sections_json）；`GET /sessions/{id}/artifacts?kind&limit` → 版本链；`POST /sessions/{id}/summary/refresh`：{force?} → 202 {job_id}，幂等键 rsum:{id}:{head_seq}，服务端防抖；`PATCH /artifacts/{id}`：人工编辑 {md? content_json? locked_sections[]} → 201 新 manual_edit artifact（仅 rolling_draft/final 可编辑）。
【纪要】`POST /sessions/{id}/finalize`：{export_md?} → 202 {job_id}，会话进入 closing；`POST /sessions/{id}/reopen` 开新周期；`GET /minutes/{id}` 定稿全文 + 来源引用 + 版本。
【导出】`POST /exports`：{target_type: minutes|digest|memory_bundle, target_id, artifact_id?, format: md|docx|pdf|json|zip} → 202 {export_id}，未给 artifact_id 自动取 final/frozen 快照；`GET /exports/{id}` 状态/进度/错误；`GET /exports/{id}/download` 文件流（private cache）；`GET /exports?target_id` 历史导出（含 stale 标记）。
【记忆】`GET /memories?kind&entity_id&from&to&status=active|all&pinned&q&cursor` → 原子列表；`GET /memories/{id}` → 原子 + entities + 源消息 quote + supersede 链 + 反馈历史；`GET /memories/timeline?from&to&bucket=day|week&kinds` → 本地日/周分组；`POST /memories` 手记一条（source=manual, confidence=1）。
【记忆】`PATCH /memories/{id}`：{content?, kind?, occurred_at?, pinned?, importance?} → 200，事实变更内部转 supersede；`POST /memories/{id}/supersede`：{content, occurred_at} → 新原子 active + 旧原子 superseded；`POST /memories/{id}/feedback`：{action: confirm|pin|unpin|delete|restore|reject|correct|split, payload}；`POST /memories/merge`：{target_id, source_ids[]}。
【摘要/实体】`GET /digests?kind&limit`；`GET /digests/{id}`；`PATCH /digests/{id}`：{md_append?, pinned_atoms[]} 人工增补；`POST /digests:generate`：{kind: daily|weekly, period?} → 202 {job_id}，幂等键 dig:{kind}:{period_key}；`GET /entities?type&q&limit`；`GET /entities/{id}` → 画像；`PATCH /entities/{id}`：{canonical_name?, aliases?, merge_into?}；`POST /entities/merge`。
【检索问答】`GET /search?q&mode=hybrid|fts|vector&kind&entity_id&from&to&limit` → items[{type: atom|message|digest, id, score, highlight}]；`POST /ask`：{question, stream=true, filters} → SSE（事件 retrieval → token → citation → done），非流式返回 {answer, citations[], used_atoms[]}；`GET /ask/stream?q=…` EventSource 兼容，Last-Event-ID 断线续传。
【数据/运维】`POST /data/export`：{include_blobs:false} → 202 zip（SQLite 备份 + md/JSON），幂等键 dex:{yyyy-mm-dd}，`GET /data/export/{job_id}/download`；`GET /stats` 计数/容量/队列；`GET /health` → {ok, db, wal, llm:{reachable,latency}, storage:{free}, queue:{queued,running,dead}, version}，`GET /ready` 探活；`GET /events` 全局 SSE（job.updated / minutes.updated / digest.ready / atom.created，带 id 支持 Last-Event-ID）；`GET /sessions/{id}/stream` 会话 SSE（token 增量、草稿版本、定稿完成）。

## 4. 处理流水线（单进程 asyncio + job 表轮询）

### 4.1 job 类型 / 触发 / 幂等键 / 失败降级
```text
parse_attachment  上传或消息落库后   att:{attachment_id}          标记 parse_status=failed，消息照常可用，提示「附件无法解析，可补文字」
embed_message     消息 ready          emb:message:{id}           向量不可用 → 只走 FTS，embedding_ref=NULL，记 dead 不阻塞主流程
embed_atom        原子 active         emb:atom:{id}              同上
extract_memory    消息 ready，攒 3 条或 idle 30s 批量  mem:{message_id}  规则兜底（时间/todo/偏好正则），confidence≤0.4 标 needs_review
reconcile_memory  extract 完成后      rec:{atom_id}              保留重复原子标 pending，定时重试
roll_summary      见 4.2              rsum:{session_id}:{head_seq}  保留上一版草稿，SSE 报错，3 次失败转人工刷新
finalize_minutes  用户结束会话        fin:{session_id}:{head_seq}   用最新草稿定稿，content_json.degraded=true，提示「定稿基于草稿」
digest            定时/手动           dig:{kind}:{period_key}    空窗口 → skipped；LLM 失败给模板化摘要
render_export     导出请求            exp:{export_id}            置 status=failed，artifact 保留可重试
reindex_fts       维护/换分词词典     idx:fts:{version}          增量，cursor_json 断点续跑
reembed           换 embedding 模型   idx:vec:{model}:{version}  旧向量保留可用，成功后原子切换
data_export       数据导出请求        dex:{yyyy-mm-dd}           失败可重跑，zip 原子 rename
sweep             每 60s              sweep:{minute}             见下：看门狗 + 会话忘关收尾 + export 过期 + WAL checkpoint
```
- 并发：LLM 类 job 信号量 2、解析 2；DB 写单连接串行；领取用 `UPDATE … WHERE status='queued'` 条件更新，防多 worker 抢同一条。
- 重试：失败 attempts+1，scheduled_at = now + min(2^n*30, 3600) + jitter(0..15)s；attempts ≥ max_attempts → dead 并推 SSE，UI 手动重试（dead→queued, attempts=0）。
- 看门狗：lease_until < now 的 running 重入队（attempts+1，抗进程崩溃）；同 (owner,type,dedupe_key) 由部分唯一索引保证至多 1 个 alive job。
- 事务边界：一个 job 的「产物 + 游标 + 状态变更」在同一 BEGIN IMMEDIATE 事务提交，避免半成品。

### 4.2 增量滚动总结算法（临时总结草稿）
1) 触发：会话 active 且 head_seq - last_covered_seq ≥ 3（ROLL_MIN_DELTA，可配；省 token 模式可回落到 6），或新消息后 idle 15s 尾触发（防抖）；并设 60s 硬上限：自首条未覆盖消息起最迟 60s 必更新一次草稿；paused/closing/closed 不触发；入队前查 dedupe 部分唯一索引，已存在 rsum:{id}:{head_seq} 则跳过。
2) 合并：读 head_artifact（上一版 JSON + sections 锁）与 seq ∈ (last_covered_seq, head_seq] 的消息；一次 LLM 调用把「上一版草稿 + 新增窗口」合成新 JSON；提示词硬约束：locked 分节原样保留、只增删未锁内容、必须输出 schema 合规 JSON。
3) 稳定性优先：schema 校验或 JSON 解析失败 → repair prompt 重试 1 次；仍失败则丢弃本次结果、保留旧草稿（宁可旧不可坏）。
4) 落库：新 artifact kind=rolling_draft, version=v+1, parent=旧 head, covered_from/to_seq, status=ready；同一事务更新 capture_session.last_covered_seq=head_seq、draft_version=v+1、head_artifact_id；旧草稿置 superseded（frozen 除外）。
5) 超长会话：窗口 >6k token → 按消息边界切 ≤4k token 块，map 出部分 JSON（key_points/decisions/actions/open_q/entities），reduce 与上一版合并；块数 >8 走两级 map-reduce；全会话 >200k token 进入 degraded 模式（结构化骨架 + 最近 30 条全文 + 历史压缩索引），UI 提示精度下降。
6) 版本关系：rolling_draft 可被下一版滚动 supersede；用户编辑保存生成 manual_edit（parent=head, user_edited=1，编辑分节 locked），后续滚动必须原样保留 locked 分节；finalize 产出 kind=final, status=frozen，此后 rolling 停止；reopen 后旧 final 保持 frozen 作为历史快照，新一轮从 last_covered_seq 继续，新 final 才把旧 final 置 superseded。
7) 定稿：finalize job 重读全会话（不只草稿）+ 最新草稿 + 未锁分节重写 + 合并来源引用，写 minutes（key_points/action_items）并自动生成 md 导出快照；同会话 roll/finalize 以 asyncio per-session lock + job 唯一索引互斥。

## 5. 记忆原子 schema、抽取与去重

- kind：event 事件 / preference 偏好 / progress 进展 / todo 待办 / relation 关系 / idea 灵感 / fact 事实 / emotion 情绪 / habit 习惯 / decision 决策。
- 时效：temporal_kind = point（一次性）/ range（起止）/ ongoing（持续，valid_until NULL）/ recurring / none；occurred_at 是事实发生时间，抽取不到则回落消息时间且 confidence-0.1。
- 抽取输入：消息文本 + 附件解析文本 + 最近 5 条上下文 + 已知实体候选；输出严格 JSON（示例）：
```json
{"atoms":[{"kind":"todo","content":"周五前把落地页文案改完",
   "normalized":"周五前 改完 落地页 文案","occurred_at":1765900000,"temporal_kind":"point",
   "importance":0.6,"confidence":0.85,"dedupe_key":"todo:project:landing:copy","supersedes_id":null,
   "entities":[{"type":"project","name":"落地页","role":"subject"}],"quote":"周五前把落地页文案改完"}],
 "entities":[{"type":"project","name":"落地页","aliases":["landing page"]}]}
```
- 去重三级：(a) content_hash 命中 → mention_count+1、last_seen_at 更新；(b) dedupe_key 同 kind 且实体交集非空 → 快模型判定 same/conflict/different，same 合并文本、旧原子 merged；(c) 向量余弦 ≥0.92（top5）→ 同上判定。
- 冲突消解：同 kind+实体+槽位但互斥（「喝美式」vs「改喝拿铁」；「周五截止」vs「改下周一」）→ 新原子 valid_from=now，旧原子 valid_until=now、status=superseded、superseded_by=新 id；默认检索只看 active，问「以前怎样」时纳入 superseded 按时间排序。
- 重要度：0.3 基线 + 0.2 LLM 打分 + 0.2 含明确时间/金额/健康 + 0.1 重复提及 + 0.2 用户 pin，裁剪到 [0,1]；只影响排序与摘要选材，不用于自动删除。
- 任务进度：todo 原子经 reconcile 关联 task_progress.task_key（幂等更新同一行），progress_pct / due_at 由抽取可选字段驱动；用户可 pin/纠正/删除，动作落 feedback 表并即时生效。

## 6. 中文检索方案（FTS5 三方案对比 + 混合检索）

| 方案 | 召回 | 精度/排序 | 成本与坑 | 结论 |
|---|---|---|---|---|
| unicode61 直接吃中文 | 差：连续汉字被当 1 个 token（无词边界），长句几乎只能整段命中 | 低 | 零成本 | 不作主方案，只适合英文/编号 |
| trigram | 好：任意 3 字子串命中，中文/混排稳定 | 中（无词级语义） | 索引约正文 2~3 倍；<3 字查询退化 LIKE | 一期默认召回通道 |
| jieba 预分词 + unicode61 | 好且可控，词级匹配 | 高（BM25 在词上更有意义） | 需维护分词列与查询端同词典，换词典要重建 | 关键词精排通道（与 trigram 双路） |
- 落地：normalized_text 进 atom_fts_trgm；另存 text_seg（jieba 空格分隔）进 atom_fts_seg；message 建 message_fts。FTS 为 contentless，reindex_fts job 增量维护、支持整表重建。
- 查询：中文同时跑两路——trigram 用带引号子串 MATCH，seg 用 jieba 切词后 AND；两路各取 top30，与向量 top30 一起 RRF(k=60) 融合。
- 向量：优先 sqlite-vec（vec0 float[1024]，随 DB 备份）；扩展加载失败则 numpy 兜底：data/vectors/<owner>.npy（float32 N×1024）+ ids.json，内存暴力余弦（<2 万原子 P99 <50ms），每日重建。
- 排序：RRF 融合 → 过滤（status=active，kind/实体/时间）→ 可选快模型 rerank top12 → 终分 = 相似度*0.5 + importance*0.3 + 时效衰减*0.2。
- 时效衰减：base * 0.5^(age/半衰期)，半衰期按 kind（event/todo 7 天、progress 30 天、preference 180 天、relation 365 天）；pinned 不衰减。
- 问答：检索 ≤12 条原子 + 3 条消息 + 1 篇最近 digest → 组织带引用上下文 → 流式回答，每个结论附 [atom_id]；top1 分数过低或引用不足时回答「没有找到可靠记录」并列候选；不自动写库（用户点「存为记忆」才落 memory_atom）。

## 7. 边界情况与处理建议

1. 并发发送：client_msg_id 唯一索引兜底，重复 200 回原消息；seq 分配用 `UPDATE capture_session SET head_seq=head_seq+1 … RETURNING head_seq`（BEGIN IMMEDIATE），不跳号不撞号。
2. 超长文本：单条上限 1MB / 2 万字符，超出按段拆多条 message（同 client_msg_id 不同 part）；>8k 字符先摘要再抽取，避免 token 超限。
3. 附件解析失败：parse_status=failed + 保留原件，消息照常入库并提示补文字；同 sha256 重传复用，不重复占盘。
4. LLM 超时/限流：httpx timeout=(5,60)，429/5xx 走 §4 退避；连续失败降级（规则摘要/无向量），UI 明示「AI 结果暂缺，稍后自动补」。
5. 会话忘关：auto_close_at 默认最后消息 +12h，到期先提醒、再 12h 自动 closing→closed，定稿标 auto_finalized=true，可 reopen。
6. 重复文件：sha256 一行多引用（message_attachment + ref_count），删消息只减引用不删 blob。
7. 敏感信息：入库前正则识别手机号/身份证/银行卡，sensitivity=private；调外部 LLM 前按配置脱敏（LLM_REDACT 默认开），导出默认打码。
8. 时区/夏令时：UTC 存储、owner.timezone 渲染；digest 用本地 04:00 日切，period_key 用本地日期，避免跨时区重复或漏生成。
9. 多版总结并发：同会话 roll/finalize 互斥（asyncio lock + job 唯一索引）；closing 期间拒收消息（409），避免定稿漏消息。
10. 任务卡死：lease_until + heartbeat 兜底，sweep 重入队；dead job 在健康页可见并支持手动重试。
11. token 超限：按模型分档预算（汇总 12k / 问答 8k）；超预算固定策略——保留最近窗口 + 实体清单 + locked 分节，记 degraded 标记。
12. 纠错后重新导出：编辑产生新 artifact 快照，旧 export 标 stale=1 不删除；新导出绑定新 artifact_id，列表展示版本与时间。
13. SSE 断线：事件带 id，Last-Event-ID 续传；/events 每 30s 发心跳注释行防代理超时。
14. 源消息被删：原子 quote 与 artifact source_refs 保留快照，详情显示「源消息已删除」，时间线不隐藏原子。
15. 空/重复摘要：窗口为空跳过不写版本；内容 hash 与上一版相同则不新增版本，只推进 last_covered_seq。
16. 迁移/备份/磁盘：启动前 VACUUM INTO bak/，迁移失败回滚并拒绝启动；sweep 定期 WAL checkpoint，磁盘 <10% 拒绝新附件并告警。
