// WhimNote 前端数据模型与公共类型（时间字段均为 epoch 秒，展示时需 *1000）。
export type SessionStatus = 'active' | 'archived' | 'discarded';

export type BadgeTone = 'active' | 'archived' | 'muted';

export type ToastTone = 'info' | 'success' | 'error';

export type NotifyFn = (message: string, tone?: ToastTone) => void;

export interface Session {
  id: string;
  title: string;
  status: SessionStatus;
  /** 新建纪要时填写的背景 / 主题（可选）。 */
  context: string | null;
  head_seq: number;
  last_covered_seq: number;
  draft_version: number;
  /** 自动总结间隔（秒）；0 表示不自动总结。 */
  auto_summary_seconds: number;
  created_at: number;
  started_at: number | null;
  archived_at: number | null;
  /** 续会：继承自的会话 id（v0.5）。 */
  continued_from?: string | null;
  /** 续会：继承自的会话标题（后端补全，用于展示「继承自《…》」）。 */
  continued_from_title?: string | null;
}

export type ImageUsageMode = 'auto' | 'source' | 'illustration';

export interface AttachmentRef {
  id: string;
  filename: string;
  mime: string;
  size: number;
  /** 文本抽取状态：parsed / failed / skipped。 */
  parse_status?: 'parsed' | 'failed' | 'skipped' | string | null;
  /** 文本抽取失败原因（仅 failed 时给出，用于小提示与 tooltip）。 */
  parse_error?: string | null;
  /** 图片用途（非图片附件为 auto）。 */
  usage_mode?: ImageUsageMode | string | null;
  /** 最终判定用途：内容来源 / 纪要插图。 */
  resolved_role?: 'source' | 'illustration' | string | null;
  vision_status?: 'pending' | 'ready' | 'failed' | 'skipped' | string | null;
  /** 图片图注（由视觉分析生成，用于文档配图）。 */
  caption?: string | null;
}

export type UploadAttachment = AttachmentRef & { client_id?: string };

/** 消息标签（固定五种，中文名与颜色见 lib/labels.ts）。 */
export type MessageLabel = 'decision' | 'action' | 'evidence' | 'key' | 'question';

export interface ChatMessage {
  id: string;
  seq: number;
  kind: 'text' | 'attachment' | 'mixed';
  text: string | null;
  created_at: number;
  attachments: AttachmentRef[];
  /** 用户标注的标签（决议/待办/证据/重点/存疑）。 */
  labels?: MessageLabel[];
  /** 链接剪藏来源地址与标题。 */
  source_url?: string | null;
  source_title?: string | null;
}

export interface Topic {
  title: string;
  points: string[];
}

export interface ActionItem {
  task: string;
  owner?: string | null;
  due?: string | null;
}

export interface SummaryContent {
  overview?: string | null;
  topics?: Topic[] | null;
  decisions?: (string | null)[] | null;
  action_items?: (ActionItem | null)[] | null;
  open_questions?: (string | null)[] | null;
  sources?: number[] | null;
}

export type ArtifactKind = 'rolling_draft' | 'manual_edit';

export interface SummaryAnchor {
  kind: string;
  value: string;
  seq?: number | null;
  label?: string | null;
  [key: string]: unknown;
}

export interface SourceRef {
  type?: string;
  seq?: number | null;
  quote?: string | null;
  time?: string | number | null;
  [key: string]: unknown;
}

export interface ArtifactMeta {
  mode?: string;
  reason?: string;
  segments?: number;
  leaf_segments?: number;
  map_calls?: number;
  reduce_calls?: number;
  levels?: number;
  estimated_tokens?: number;
  direct_max_tokens?: number;
  map_max_tokens?: number;
  reduce_max_tokens?: number;
  reduce_fanout?: number;
  anchor_count?: number;
  [key: string]: unknown;
}

export interface Artifact {
  id: string;
  kind: ArtifactKind | string;
  version: number;
  status: string;
  content_json: SummaryContent | null;
  md: string;
  created_at: number;
  covered_to_seq: number | null;
  prompt_version?: string | null;
  covered_from_seq?: number | null;
  parent_id?: string | null;
  anchors?: SummaryAnchor[] | null;
  source_refs?: SourceRef[] | null;
  meta?: ArtifactMeta | null;
  model?: string | null;
}

export interface Minutes {
  id: string;
  status?: string | null;
  title?: string | null;
  version?: number | null;
  created_at?: number | null;
  updated_at?: number | null;
}

export interface MinutesResponse {
  session_status: SessionStatus;
  head_seq: number;
  auto_summary_seconds: number;
  /** 模型是否正在总结（或任务已到点即将开始）。 */
  summarizing?: boolean;
  summary_job_status?: 'queued' | 'running' | string | null;
  /** 当前总结任务详情（不存在时为 null）。 */
  summary_job?: SummaryJob | null;
  minutes: Minutes | null;
  artifact: Artifact | null;
  versions: Artifact[] | null;
}

export interface SummaryJob {
  id?: string;
  status?: string;
  attempts?: number;
  max_attempts?: number;
  scheduled_at?: number | null;
  last_error?: string | null;
}

export interface ExportFile {
  id: string;
  filename: string;
  download_url: string;
}

export interface MessageAttachmentPayload {
  id: string;
  usage_mode: ImageUsageMode;
}

export interface NewMessagePayload {
  text?: string;
  attachment_ids?: string[];
  attachments?: MessageAttachmentPayload[];
  capture_session_id?: string;
}

export interface MessageSendResult {
  message: ChatMessage;
  session: Session | null;
}

export interface CreateSessionPayload {
  title?: string;
  context?: string;
  archive_current?: boolean;
  /** 续会：从指定会话的最后总结/checkpoint 继承背景要点。 */
  continue_from?: string;
}

export interface CheckpointContent {
  goal?: string | null;
  constraints?: string[] | null;
  progress?: {
    done?: string[] | null;
    in_progress?: string[] | null;
    blocked?: string[] | null;
  } | null;
  key_decisions?: string[] | null;
  next_steps?: string[] | null;
  open_questions?: string[] | null;
  critical_context?: string | null;
  sources?: unknown[] | null;
  [key: string]: unknown;
}

export interface Checkpoint {
  id: string;
  session_id?: string;
  covered_to_seq: number;
  content?: CheckpointContent | null;
  md?: string;
  model?: string | null;
  prompt_version?: string | null;
  created_at: number;
}

export interface CreateSessionResponse {
  session: Session;
  checkpoint?: Checkpoint | null;
  warnings?: string[];
}

export interface UpdateSessionPayload {
  title?: string;
  context?: string;
  auto_summary_seconds?: number;
}

export interface PreviewFigure {
  attachment_id: string;
  filename: string;
  caption: string;
  context: string;
  seq: number;
  time: number;
  figure_no: number;
  topic_index: number | null;
  point_index: number | null;
}

export interface RawAttachment {
  id: string;
  filename: string;
  mime: string;
  size: number;
  parse_status?: 'parsed' | 'failed' | 'skipped' | string | null;
  parse_error?: string | null;
  usage_mode?: string | null;
  role?: 'source' | 'illustration' | 'attachment' | string | null;
  caption?: string | null;
  figure_no?: number | null;
  text?: string | null;
  data_url?: string | null;
}

export interface RawMessage {
  id: string;
  seq: number | null;
  kind: string;
  text: string;
  created_at: number;
  attachments: RawAttachment[];
  labels?: MessageLabel[];
  source_url?: string | null;
  source_title?: string | null;
}

export interface DocumentPreview {
  session_id: string;
  session_status: SessionStatus;
  head_seq: number;
  artifact_id: string | null;
  artifact_version: number | null;
  figures: PreviewFigure[];
  raw_messages: RawMessage[];
  counts: { messages: number; illustrations: number };
}

export interface AiDocumentMeta {
  layout: string;
  layout_label: string;
  kicker: string;
  tabs: string[];
  artifact_id: string;
  head_seq: number;
  prompt_version: string;
  model: string | null;
  created_at: number;
  cached: boolean;
}

export interface AiPreviewResponse {
  html: string;
  filename: string;
  document: AiDocumentMeta;
}

export interface RefreshSummaryResult {
  job_id?: string;
  scheduled_at?: number;
  summarizing?: boolean;
  /** 模型正在总结时，本次触发被忽略。 */
  ignored?: boolean;
  /** 已覆盖全部记录后再次手动触发：从头重新总结一份。 */
  refresh_all?: boolean;
  message?: string;
}

export interface LlmSettings {
  base_url: string;
  api_key_masked: string;
  has_api_key: boolean;
  model_fast: string;
  model_strong: string;
  model_vision?: string | null;
  mock: boolean;
  /** 模型能力：true = 文本 + 图片，false = 仅文本。 */
  supports_images: boolean;
  /** 至少多少条记录后才能生成总结。 */
  min_summary_records: number;
  /** 模型上下文窗口（tokens，1024–1,000,000）。 */
  context_window?: number;
  /** 用户级总结偏好（≤2000 字，只影响表达/重点）。 */
  summary_preference?: string;
}

export interface LlmSettingsUpdate {
  base_url?: string;
  api_key?: string;
  model_fast?: string;
  model_strong?: string;
  model_vision?: string;
  mock?: boolean;
  supports_images?: boolean;
  context_window?: number;
  summary_preference?: string;
}

export interface LlmTestResult {
  ok: boolean;
  model?: string;
  latency_ms?: number;
  error?: string;
}

export interface LlmInfo {
  model_fast?: string | null;
  model_strong?: string | null;
  mock?: boolean;
  configured?: boolean;
  context_window?: number | null;
}

export interface AppConfig {
  version?: string;
  llm?: LlmInfo | null;
  limits?: { max_upload_mb?: number | null } | null;
  capabilities?: {
    supports_images?: boolean | null;
    url_import?: boolean | null;
    document_extract?: boolean | null;
    labels?: boolean | null;
    jsonl?: boolean | null;
    sse?: boolean | null;
    hierarchical_summary?: boolean | null;
  } | null;
  summary?: {
    min_records?: number;
    default_auto_seconds?: number;
    auto_options?: number[];
    direct_max_tokens?: number;
    map_max_tokens?: number;
    reduce_max_tokens?: number;
    reduce_fanout?: number;
  } | null;
  labels?: {
    options?: { value: string; label: string }[];
  } | null;
  prompt_versions?: Record<string, string> | null;
}

export interface HealthInfo {
  ok: boolean;
  version?: string;
  llm?: { configured?: boolean; mock?: boolean } | null;
}

export interface SessionListResponse {
  items: Session[];
}

export interface MessageListResponse {
  items: ChatMessage[];
}

// ===== v0.5 新增：SSE 事件、诊断、URL 导入、JSONL 导入与运行状态 =====

export type ServerEventType =
  | 'session_created'
  | 'session_updated'
  | 'session_archived'
  | 'message_created'
  | 'labels_updated'
  | 'summary_started'
  | 'summary_progress'
  | 'job_retry'
  | 'summary_ready'
  | 'summary_failed'
  | 'image_ready'
  | 'image_failed'
  | 'export_ready'
  | 'ai_layout_ready'
  | 'session_imported'
  | string;

export interface ServerEvent<T extends Record<string, unknown> = Record<string, unknown>> {
  id: number;
  type: ServerEventType;
  session_id: string | null;
  ts: number;
  data: T;
}

export interface RecentEventsResponse {
  events: ServerEvent[];
  latest_id: number;
}

export type EventStreamState = 'connecting' | 'connected' | 'reconnecting' | 'unauthorized' | 'closed';

export interface SummaryRetryInfo {
  attempt: number;
  maxAttempts: number;
  delaySeconds: number;
  scheduledAt?: number | null;
  errorType?: string;
  message?: string;
}

export interface SummaryProgressInfo {
  stage: 'segment' | 'reduce' | string;
  done: number;
  total: number;
  level?: number;
}

export interface UrlImportSource {
  url: string;
  final_url?: string | null;
  title?: string | null;
  excerpt?: string | null;
  chars?: number;
  truncated?: boolean;
}

export interface UrlImportPayload {
  url: string;
  session_id?: string | null;
  title?: string | null;
}

export interface UrlImportResult {
  message: ChatMessage;
  session: Session | null;
  source: UrlImportSource;
}

export interface JsonlImportStats {
  messages?: number;
  attachments?: number;
  labels?: number;
  summary_artifacts?: number;
  checkpoints?: number;
  ai_documents?: number;
  bytes?: number;
  files_included?: number;
  [key: string]: unknown;
}

export interface JsonlImportResult {
  session: Session;
  stats: JsonlImportStats;
  warnings: string[];
}

export interface JsonlImportOptions {
  activate?: boolean;
  archiveCurrent?: boolean;
}

export type DiagnosticSeverity = 'ok' | 'warn' | 'error' | 'info' | string;

export interface DiagnosticCheck {
  name: string;
  ok: boolean;
  severity?: DiagnosticSeverity;
  message?: string;
  hint?: string | null;
}

export interface Diagnostics {
  version?: string;
  generated_at?: number | string | null;
  ok: boolean;
  checks?: DiagnosticCheck[];
  warnings?: unknown[];
  runtime?: Record<string, unknown>;
  config?: Record<string, unknown>;
}
