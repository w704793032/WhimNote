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
}

export type ImageUsageMode = 'auto' | 'source' | 'illustration';

export interface AttachmentRef {
  id: string;
  filename: string;
  mime: string;
  size: number;
  /** 图片用途（非图片附件为 auto）。 */
  usage_mode?: ImageUsageMode | string | null;
  /** 最终判定用途：内容来源 / 纪要插图。 */
  resolved_role?: 'source' | 'illustration' | string | null;
  vision_status?: 'pending' | 'ready' | 'failed' | 'skipped' | string | null;
  /** 图片图注（由视觉分析生成，用于文档配图）。 */
  caption?: string | null;
}

export type UploadAttachment = AttachmentRef & { client_id?: string };

export interface ChatMessage {
  id: string;
  seq: number;
  kind: 'text' | 'attachment' | 'mixed';
  text: string | null;
  created_at: number;
  attachments: AttachmentRef[];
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
  minutes: Minutes | null;
  artifact: Artifact | null;
  versions: Artifact[] | null;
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
  mock: boolean;
  /** 模型能力：true = 文本 + 图片，false = 仅文本。 */
  supports_images: boolean;
  /** 至少多少条记录后才能生成总结。 */
  min_summary_records: number;
}

export interface LlmSettingsUpdate {
  base_url?: string;
  api_key?: string;
  model_fast?: string;
  model_strong?: string;
  mock?: boolean;
  supports_images?: boolean;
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
}

export interface AppConfig {
  llm?: LlmInfo | null;
  limits?: { max_upload_mb?: number | null } | null;
  capabilities?: { supports_images?: boolean | null } | null;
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
