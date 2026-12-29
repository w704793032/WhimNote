import { useEffect, useState } from 'react';
import type {
  ActionItem,
  AppConfig,
  Artifact,
  DocumentPreview,
  MinutesResponse,
  PreviewFigure,
  RawMessage,
  Session,
  SourceRef,
  SummaryAnchor,
  SummaryContent,
  SummaryProgressInfo,
  SummaryRetryInfo,
  Topic,
} from '../types';
import {
  errorTypeLabel,
  formatClock,
  formatDateTime,
  formatRelative,
  formatSize,
  sessionStatusMeta,
} from '../lib/format';
import { labelMeta } from '../lib/labels';
import { asActionItems, asStringArray, asTopics } from '../lib/markdown';
import { EmptyState, ErrorState, Spinner, StatusBadge, SummarySkeleton } from './common';
import { Icon } from './Icon';
import { ImagePreview } from './ImagePreview';
import { LabelChips } from './LabelChips';
import { SourceLinkCard, safeHttpUrl } from './SourceLinkCard';

type AutoMode = '0' | '30' | '60' | '120' | '600';
type PreviewTab = 'minutes' | 'gallery' | 'raw';

// 模型总结需要时间，自动总结只提供 30 秒及以上的档位。
const AUTO_OPTIONS: { value: AutoMode; label: string }[] = [
  { value: '0', label: '不自动' },
  { value: '30', label: '30 秒' },
  { value: '60', label: '60 秒' },
  { value: '120', label: '120 秒（2 分钟）' },
  { value: '600', label: '600 秒（10 分钟）' },
];

const MIN_SUMMARY_RECORDS = 3;

function resolveMode(seconds: number): AutoMode {
  if (!Number.isFinite(seconds) || seconds <= 0) return '0';
  if (seconds <= 30) return '30';
  if (seconds <= 60) return '60';
  if (seconds <= 120) return '120';
  return '600';
}

interface SummaryPanelProps {
  session: Session | null;
  minutesData: MinutesResponse | null;
  preview: DocumentPreview | null;
  previewLoading: boolean;
  loading: boolean;
  error: string | null;
  config: AppConfig;
  refreshing: boolean;
  exporting: boolean;
  aiComposing: boolean;
  savingConfig: boolean;
  backingUp: boolean;
  onImportActions?: () => void;
  importingActions?: boolean;
  /** SSE job_retry 记录（仅当前会话，重试等待期间显示）。 */
  summaryRetry: SummaryRetryInfo | null;
  /** SSE summary_progress 记录（分段/归并进度）。 */
  summaryProgress: SummaryProgressInfo | null;
  onRefresh: () => void;
  onRetry: () => void;
  onExport: () => void;
  onBackupJsonl: () => void;
  onAiCompose: () => void;
  onSaveAutoSummary: (seconds: number) => void;
}

function IdleView() {
  return (
    <>
      <EmptyState
        icon="sparkle"
        title="还没有进行中的纪要"
        description="开始记录后，AI 会持续整理纪要；达到 3 条记录即可生成总结，可手动触发，也能按间隔自动更新，并随时导出 HTML（含插图）。"
      />
      <ul className="idle-hints">
        <li>
          <Icon name="plus" size={13} />
          点右上角「开始记录」新建一次纪要
        </li>
        <li>
          <Icon name="clock" size={13} />
          累计 3 条记录后启用总结
        </li>
        <li>
          <Icon name="download" size={13} />
          随时手动总结、导出 HTML
        </li>
      </ul>
    </>
  );
}

const ANCHOR_GROUPS: { kinds: string[]; label: string }[] = [
  { kinds: ['message'], label: '消息' },
  { kinds: ['file'], label: '文件' },
  { kinds: ['url'], label: '链接' },
  { kinds: ['source'], label: '来源' },
  { kinds: ['label'], label: '标签' },
];
const MAX_ANCHORS_PER_GROUP = 8;

function ArtifactAnchors({ anchors }: { anchors: SummaryAnchor[] }) {
  const valid = anchors.filter(
    (item): item is SummaryAnchor => Boolean(item) && typeof item === 'object',
  );
  if (valid.length === 0) return null;

  const known = new Set(ANCHOR_GROUPS.flatMap((group) => group.kinds));
  const groups: { key: string; label: string; items: SummaryAnchor[] }[] = [];
  for (const group of ANCHOR_GROUPS) {
    const items = valid.filter((anchor) => group.kinds.includes(anchor.kind));
    if (items.length > 0) groups.push({ key: group.kinds[0] ?? group.label, label: group.label, items });
  }
  const others = valid.filter((anchor) => !known.has(anchor.kind));
  if (others.length > 0) groups.push({ key: 'other', label: '其他', items: others });

  return (
    <details className="anchor-panel">
      <summary className="anchor-summary">
        <span className="anchor-summary-label">
          <Icon name="link" size={13} />
          来源锚点
        </span>
        <span className="anchor-count">{valid.length}</span>
        <span className="anchor-summary-hint">文件 / 链接 / 标签等可回溯线索</span>
      </summary>
      <div className="anchor-body">
        {groups.map((group) => (
          <div className="anchor-group" key={group.key}>
            <span className="anchor-kind">{group.label}</span>
            <div className="anchor-items">
              {group.items.slice(0, MAX_ANCHORS_PER_GROUP).map((anchor, index) => {
                const rawText = String(anchor.value ?? anchor.label ?? '');
                const text = anchor.kind === 'label' ? anchor.label || labelMeta(rawText).label : rawText;
                const seq =
                  typeof anchor.seq === 'number' && anchor.seq > 0 && anchor.kind !== 'message'
                    ? `#${anchor.seq}`
                    : '';
                const key = `${anchor.kind}-${rawText}-${seq}-${index}`;
                if (anchor.kind === 'url') {
                  const href = safeHttpUrl(rawText);
                  if (href) {
                    return (
                      <a
                        className="anchor-item is-link"
                        key={key}
                        href={href}
                        target="_blank"
                        rel="noopener noreferrer"
                        title={href}
                      >
                        <Icon name="link" size={11} />
                        <span>{text}</span>
                      </a>
                    );
                  }
                }
                return (
                  <span className={`anchor-item${anchor.kind === 'label' ? ' is-label' : ''}`} key={key} title={text}>
                    {anchor.kind === 'label' ? (
                      <span className={`label-chip label-chip-${labelMeta(rawText).tone}`}>{text}</span>
                    ) : (
                      <span>{text}</span>
                    )}
                    {seq && <span className="anchor-seq">{seq}</span>}
                  </span>
                );
              })}
              {group.items.length > MAX_ANCHORS_PER_GROUP && (
                <span className="anchor-more">另有 {group.items.length - MAX_ANCHORS_PER_GROUP} 个</span>
              )}
            </div>
          </div>
        ))}
      </div>
    </details>
  );
}

function RunningHints({
  retry,
  progress,
}: {
  retry: SummaryRetryInfo | null;
  progress: SummaryProgressInfo | null;
}) {
  const hasProgress = Boolean(progress && progress.total > 0);
  if (!retry && !hasProgress) return null;
  return (
    <span className="summary-run-notes">
      {retry && (
        <span className="summary-run-note is-retry">
          <Icon name="clock" size={11} />
          第 {Math.max(1, retry.attempt)}/{retry.maxAttempts > 0 ? retry.maxAttempts : '?'} 次尝试未成功
          {retry.errorType ? `（${errorTypeLabel(retry.errorType)}）` : ''}
          {retry.delaySeconds > 0
            ? `，约 ${Math.round(retry.delaySeconds)} 秒后自动重试`
            : '，稍后自动重试'}
        </span>
      )}
      {hasProgress && progress && (
        <span className="summary-run-note">
          <Icon name="sparkle" size={11} />
          {progress.stage === 'reduce'
            ? `归并第 ${typeof progress.level === 'number' ? progress.level : 2} 层摘要`
            : '分段摘要'}
          ：{progress.done}/{progress.total}
        </span>
      )}
    </span>
  );
}

function PreviewFigureCard({ figure }: { figure: PreviewFigure }) {
  const caption = figure.caption || figure.filename || `图 ${figure.figure_no}`;
  const context = figure.context.trim();
  const showContext = context.length > 0 && context !== caption && !caption.includes(context);
  return (
    <figure className="preview-figure" id={`preview-fig-${figure.figure_no}`}>
      <ImagePreview attachmentId={figure.attachment_id} alt={caption} size="lg" />
      <figcaption>
        <div className="preview-fig-title">
          <span className="preview-fig-no">图 {figure.figure_no}</span>
          <span>{caption}</span>
        </div>
        {(showContext || figure.seq > 0) && (
          <div className="preview-fig-meta">
            {showContext && <span>对应记录：{context.slice(0, 60)}</span>}
            {figure.seq > 0 && (
              <span>
                消息 #{figure.seq}
                {figure.time > 0 ? ` · ${formatClock(figure.time)}` : ''}
              </span>
            )}
          </div>
        )}
      </figcaption>
    </figure>
  );
}

function PreviewSections({
  content,
  figures,
  previewLoading,
  onImportActions,
  importingActions = false,
}: {
  content: SummaryContent | null;
  figures: PreviewFigure[];
  previewLoading: boolean;
  onImportActions?: () => void;
  importingActions?: boolean;
}) {
  if (!content) return <p className="summary-empty">暂无结构化内容。</p>;

  const overview = typeof content.overview === 'string' ? content.overview.trim() : '';
  const topics = asTopics(content.topics);
  const decisions = asStringArray(content.decisions);
  const actions = asActionItems(content.action_items);
  const questions = asStringArray(content.open_questions);
  const sources = Array.isArray(content.sources) ? content.sources.filter((seq) => typeof seq === 'number') : [];
  const unmatched = figures.filter((figure) => figure.topic_index === null);
  const isEmpty =
    overview.length === 0 &&
    topics.length === 0 &&
    decisions.length === 0 &&
    actions.length === 0 &&
    questions.length === 0;

  if (isEmpty) {
    return <p className="summary-empty">暂无内容，继续记录后会自动更新。</p>;
  }

  const figuresFor = (topicIndex: number, pointIndex: number | null) =>
    figures
      .filter(
        (figure) =>
          figure.topic_index === topicIndex && (figure.point_index ?? null) === pointIndex,
      )
      .sort((a, b) => a.figure_no - b.figure_no);

  return (
    <div className="summary-content">
      {overview.length > 0 && (
        <section className="summary-section">
          <h3 className="summary-section-title">概览</h3>
          <p className="summary-overview">{overview}</p>
        </section>
      )}

      {topics.length > 0 && (
        <section className="summary-section">
          <h3 className="summary-section-title">主题</h3>
          <div className="topic-list">
            {topics.map((topic: Topic, index: number) => {
              const extras = figuresFor(index, null);
              return (
                <article className="topic-card" key={`${topic.title}-${index}`}>
                  <h4 className="topic-title">{topic.title}</h4>
                  {topic.points.length > 0 ? (
                    <div className="preview-points">
                      {topic.points.map((point: string, pointIndex: number) => {
                        const pointFigures = figuresFor(index, pointIndex);
                        return (
                          <div className="preview-point-block" key={pointIndex}>
                            <div className="preview-point-line">
                              <span className="preview-point-dot" aria-hidden="true" />
                              <span>{point}</span>
                            </div>
                            {pointFigures.map((figure) => (
                              <PreviewFigureCard key={figure.figure_no} figure={figure} />
                            ))}
                          </div>
                        );
                      })}
                      {extras.map((figure) => (
                        <PreviewFigureCard key={figure.figure_no} figure={figure} />
                      ))}
                    </div>
                  ) : (
                    extras.map((figure) => (
                      <PreviewFigureCard key={figure.figure_no} figure={figure} />
                    ))
                  )}
                </article>
              );
            })}
          </div>
        </section>
      )}

      {decisions.length > 0 && (
        <section className="summary-section">
          <h3 className="summary-section-title">决策</h3>
          <ul className="summary-list">
            {decisions.map((decision: string, index: number) => (
              <li key={index}>
                <span className="bullet bullet-decision" aria-hidden="true" />
                <span>{decision}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {actions.length > 0 && (
        <section className="summary-section">
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
            <h3 className="summary-section-title">待办</h3>
            {onImportActions && (
              <button
                type="button"
                className="btn btn-soft btn-sm"
                onClick={onImportActions}
                disabled={importingActions}
                title="把以下待办加入「安排」：负责人是别人 → 我在等；我/未指定 → 我的任务。可撤销。"
              >
                {importingActions ? '正在加入…' : '+ 加入任务'}
              </button>
            )}
          </div>
          <div className="action-list">
            {actions.map((action: ActionItem, index: number) => (
              <div className="action-item" key={index}>
                <span className="action-check" aria-hidden="true" />
                <div className="action-main">
                  <span className="action-task">{action.task}</span>
                  {(action.owner || action.due) && (
                    <div className="action-tags">
                      {action.owner && <span className="tag">负责人 {action.owner}</span>}
                      {action.due && <span className="tag">截止 {action.due}</span>}
                    </div>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {questions.length > 0 && (
        <section className="summary-section">
          <h3 className="summary-section-title">待确认问题</h3>
          <ul className="summary-list">
            {questions.map((question: string, index: number) => (
              <li key={index}>
                <span className="bullet bullet-question" aria-hidden="true" />
                <span>{question}</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {unmatched.length > 0 && (
        <section className="summary-section">
          <h3 className="summary-section-title">其他配图</h3>
          {unmatched.map((figure) => (
            <PreviewFigureCard key={figure.figure_no} figure={figure} />
          ))}
        </section>
      )}

      {sources.length > 0 && (
        <section className="summary-section">
          <h3 className="summary-section-title">来源</h3>
          <div className="preview-sources">
            {sources.map((seq) => (
              <span className="preview-source-chip" key={seq}>
                消息 #{seq}
              </span>
            ))}
          </div>
        </section>
      )}

      {previewLoading && figures.length === 0 && (
        <p className="preview-loading-note">
          <Spinner size={12} /> 正在加载配图预览…
        </p>
      )}
    </div>
  );
}

function PreviewGallery({ figures, loading }: { figures: PreviewFigure[]; loading: boolean }) {
  if (figures.length === 0) {
    return loading ? (
      <p className="preview-loading-note">
        <Spinner size={12} /> 正在加载配图预览…
      </p>
    ) : (
      <EmptyState
        icon="image"
        title="本场纪要还没有插图"
        description="发送图片时选择「纪要插图」，或在自动判断下由模型识别为插图，就会显示在这里。"
      />
    );
  }
  return (
    <div className="preview-gallery">
      <p className="preview-gallery-note">共 {figures.length} 张配图，按文档出现顺序编号；点击图片可放大预览。</p>
      {figures.map((figure) => (
        <PreviewFigureCard key={figure.figure_no} figure={figure} />
      ))}
    </div>
  );
}

function RawRecords({
  messages,
  loading,
  onJumpToFigure,
}: {
  messages: RawMessage[];
  loading: boolean;
  onJumpToFigure: (figureNo: number) => void;
}) {
  if (messages.length === 0) {
    return loading ? (
      <p className="preview-loading-note">
        <Spinner size={12} /> 正在加载原始记录…
      </p>
    ) : (
      <EmptyState
        icon="inbox"
        title="还没有原始记录"
        description="发出的文字、图片和文件都会按时间顺序保留在这里。"
      />
    );
  }
  return (
    <div className="raw-record-list">
      <p className="preview-gallery-note">按时间顺序保留全部用户输入，未做改写。</p>
      {messages.map((message) => {
        const kindLabel =
          message.kind === 'text' ? '文字' : message.kind === 'attachment' ? '附件' : '图文';
        return (
          <article className="raw-record-card" key={message.id}>
            <header className="raw-record-head">
              <span className="raw-record-seq">
                {typeof message.seq === 'number' && message.seq > 0 ? `#${message.seq}` : '随手'}
              </span>
              <time>{formatDateTime(message.created_at)}</time>
              <span className="raw-record-kind">{kindLabel}</span>
            </header>
            <LabelChips labels={message.labels} className="raw-record-labels" />
            {message.source_url && (
              <SourceLinkCard url={message.source_url} title={message.source_title} compact />
            )}
            {message.text && <p className="raw-record-text">{message.text}</p>}
            {message.attachments.length > 0 && (
              <div className="raw-record-attachments">
                {message.attachments.map((attachment) => {
                  const isImage = attachment.mime?.startsWith('image/');
                  if (isImage) {
                    const caption = attachment.caption || attachment.filename;
                    const isSource = attachment.role === 'source';
                    return (
                      <div className="raw-record-image" key={attachment.id}>
                        <ImagePreview attachmentId={attachment.id} alt={caption} size="sm" />
                        <div className="raw-record-image-info">
                          <div className="raw-record-file-line">
                            <span className="raw-record-filename" title={attachment.filename}>
                              {attachment.filename}
                            </span>
                            {typeof attachment.figure_no === 'number' && (
                              <button
                                type="button"
                                className="raw-fig-ref"
                                onClick={() => onJumpToFigure(attachment.figure_no as number)}
                              >
                                见图 {attachment.figure_no}
                              </button>
                            )}
                          </div>
                          {attachment.caption && (
                            <span className="raw-record-caption">{attachment.caption}</span>
                          )}
                          <span
                            className={`preview-role ${isSource ? 'is-source' : 'is-illustration'}`}
                          >
                            {isSource ? '内容源' : '插图'}
                          </span>
                        </div>
                      </div>
                    );
                  }
                  return (
                    <div className="raw-record-file" key={attachment.id}>
                      <div className="raw-record-file-line">
                        <Icon name="file" size={13} />
                        <span className="raw-record-filename" title={attachment.filename}>
                          {attachment.filename}
                        </span>
                        <span className="raw-record-size">{formatSize(attachment.size)}</span>
                        {attachment.parse_status === 'failed' && (
                          <span
                            className="raw-record-parse-hint"
                            title={attachment.parse_error || '文本解析失败，仅保留原件'}
                          >
                            <Icon name="alert" size={11} />
                            未解析
                          </span>
                        )}
                      </div>
                      {attachment.text && (
                        <details className="raw-record-file-text">
                          <summary>查看文本内容（截取）</summary>
                          <pre>{attachment.text}</pre>
                        </details>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
}

function hasStructuredContent(content: SummaryContent | null): boolean {
  if (!content) return false;
  return (
    (typeof content.overview === 'string' && content.overview.trim().length > 0) ||
    asTopics(content.topics).length > 0 ||
    asStringArray(content.decisions).length > 0 ||
    asActionItems(content.action_items).length > 0 ||
    asStringArray(content.open_questions).length > 0
  );
}

function ArtifactBody({
  session,
  artifact,
  headSeq,
  preview,
  previewLoading,
  onImportActions,
  importingActions = false,
}: {
  session: Session;
  artifact: Artifact;
  headSeq: number;
  preview: DocumentPreview | null;
  previewLoading: boolean;
  onImportActions?: () => void;
  importingActions?: boolean;
}) {
  const figures = preview?.figures ?? [];
  const anchors = Array.isArray(artifact.anchors) ? artifact.anchors : [];
  const sourceRefs = Array.isArray(artifact.source_refs)
    ? artifact.source_refs.filter((item): item is SourceRef => Boolean(item) && typeof item === 'object')
    : [];
  const meta = artifact.meta && typeof artifact.meta === 'object' ? artifact.meta : null;
  const hierarchical = meta?.mode === 'hierarchical';
  const segmentCount =
    typeof meta?.segments === 'number'
      ? meta.segments
      : typeof meta?.leaf_segments === 'number'
        ? meta.leaf_segments
        : 0;
  const hierarchyTitle = [
    typeof meta?.map_calls === 'number' ? `分段摘要 ${meta.map_calls} 次` : '',
    typeof meta?.reduce_calls === 'number' ? `归并 ${meta.reduce_calls} 次` : '',
    typeof meta?.levels === 'number' ? `${meta.levels} 层` : '',
    typeof meta?.estimated_tokens === 'number' ? `约 ${meta.estimated_tokens} tokens` : '',
  ]
    .filter(Boolean)
    .join(' · ');
  const refsTitle = sourceRefs
    .slice(0, 6)
    .map((ref) => `#${typeof ref.seq === 'number' ? ref.seq : '?'} ${String(ref.quote ?? '').slice(0, 60)}`)
    .join('\n');
  return (
    <>
      <div className="summary-meta-line">
        {hierarchical && (
          <span
            className="summary-meta-chip is-hierarchy"
            title={hierarchyTitle || '分层总结（分段 map / 归并 reduce）'}
          >
            <Icon name="sparkle" size={11} />
            分层总结 · {segmentCount} 段
          </span>
        )}
        {typeof artifact.covered_to_seq === 'number' && (
          <span>已覆盖至第 {artifact.covered_to_seq} 条</span>
        )}
        <span>共 {headSeq} 条记录</span>
        {figures.length > 0 && <span>{figures.length} 张配图</span>}
        {artifact.kind === 'manual_edit' && <span>手动总结版本</span>}
        {sourceRefs.length > 0 && (
          <span className="summary-meta-chip" title={refsTitle || undefined}>
            <Icon name="note" size={11} />
            {sourceRefs.length} 条引文
          </span>
        )}
      </div>
      {hasStructuredContent(artifact.content_json) ? (
        <PreviewSections
          content={artifact.content_json}
          figures={figures}
          previewLoading={previewLoading}
          onImportActions={onImportActions}
          importingActions={importingActions}
        />
      ) : typeof artifact.md === 'string' && artifact.md.trim().length > 0 ? (
        <pre className="summary-raw">{artifact.md}</pre>
      ) : (
        <p className="summary-empty">暂无内容，继续记录后会自动更新。</p>
      )}
      <ArtifactAnchors anchors={anchors} />
      <p className="panel-tip">
        {session.status === 'active'
          ? '右侧预览与标准导出使用同一套图文排布；点「AI 排版」可让大模型按内容类型重新编排并先预览；原始记录始终附在最后。'
          : '归档纪要仅供查看和导出，无法继续追加记录。'}
      </p>
    </>
  );
}

export function SummaryPanel({
  session,
  minutesData,
  preview,
  previewLoading,
  loading,
  error,
  config,
  refreshing,
  exporting,
  aiComposing,
  savingConfig,
  backingUp,
  onImportActions,
  importingActions = false,
  summaryRetry,
  summaryProgress,
  onRefresh,
  onRetry,
  onExport,
  onBackupJsonl,
  onAiCompose,
  onSaveAutoSummary,
}: SummaryPanelProps) {
  const [mode, setMode] = useState<AutoMode>('0');
  const [previewTab, setPreviewTab] = useState<PreviewTab>('minutes');
  const [mobilePreviewOpen, setMobilePreviewOpen] = useState(false);

  const rawAutoSeconds = session?.auto_summary_seconds;
  const autoSeconds =
    typeof rawAutoSeconds === 'number' && Number.isFinite(rawAutoSeconds) && rawAutoSeconds > 0
      ? rawAutoSeconds
      : 0;

  useEffect(() => {
    setMode(resolveMode(autoSeconds));
  }, [session?.id, autoSeconds]);

  useEffect(() => {
    setPreviewTab('minutes');
  }, [session?.id]);

  const artifact = minutesData?.artifact ?? null;
  const headSeq = typeof session?.head_seq === 'number' ? session.head_seq : 0;
  const remaining = Math.max(0, MIN_SUMMARY_RECORDS - headSeq);
  const isActive = session?.status === 'active';
  const statusMeta = sessionStatusMeta(session?.status);
  const summarizing = Boolean(minutesData?.summarizing);
  const running = summarizing || refreshing || Boolean(summaryRetry) || Boolean(summaryProgress);
  const figures = preview?.figures ?? [];
  const rawMessages = preview?.raw_messages ?? [];

  const pendingSeconds = Number(mode);
  const configDirty = pendingSeconds !== autoSeconds;
  const canSave = isActive && configDirty && !savingConfig;

  const handleSave = () => {
    if (!canSave) return;
    onSaveAutoSummary(pendingSeconds);
  };

  const jumpToFigure = (figureNo: number) => {
    setPreviewTab('minutes');
    window.setTimeout(() => {
      document.getElementById(`preview-fig-${figureNo}`)?.scrollIntoView({
        behavior: 'smooth',
        block: 'center',
      });
    }, 60);
  };

  return (
    <aside className={mobilePreviewOpen ? 'panel summary-panel is-mobile-open' : 'panel summary-panel'}>
      <header className="panel-head summary-head">
        <div className="summary-head-main">
          <div className="summary-title-row">
            <h2 className="panel-title">纪要总结</h2>
            {session && <StatusBadge label={statusMeta.label} tone={statusMeta.tone} />}
            {config.llm?.mock && <span className="meta-tag">Mock 总结</span>}
            {running && (
              <span className="summary-running-chip" role="status" aria-live="polite">
                <Spinner size={11} />
                {summaryRetry ? '等待重试…' : '正在总结…'}
                {summaryProgress && summaryProgress.total > 0
                  ? ` ${summaryProgress.done}/${summaryProgress.total}`
                  : ''}
              </span>
            )}
          </div>
          <div className="panel-meta">
            {artifact ? <span>版本 v{artifact.version}</span> : <span>尚未生成总结</span>}
            {artifact && <span>更新于 {formatRelative(artifact.created_at)}</span>}
            {session && <span>共 {headSeq} 条记录</span>}
          </div>
        </div>
      </header>

      {session && (
        <div className="summary-controls">
          {isActive ? (
            <>
              <div className="summary-config-row">
                <label className="summary-config-label" htmlFor="auto-summary-select">
                  <Icon name="clock" size={13} />
                  自动总结
                </label>
                <select
                  id="auto-summary-select"
                  className="input select summary-select"
                  value={mode}
                  disabled={savingConfig}
                  title="可选：不自动 / 30 / 60 / 120 / 600 秒"
                  onChange={(event) => setMode(event.target.value as AutoMode)}
                >
                  {AUTO_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn btn-soft btn-sm summary-config-save"
                  onClick={handleSave}
                  disabled={!canSave}
                  title={configDirty ? '保存自动总结间隔' : '自动总结间隔未修改'}
                >
                  {savingConfig ? (
                    <>
                      <Spinner size={12} />
                      保存中…
                    </>
                  ) : (
                    '保存'
                  )}
                </button>
              </div>

              <p className="summary-config-hint">
                {autoSeconds > 0
                  ? `每 ${autoSeconds} 秒最多自动更新一次；模型总结需要时间，完成前不会重复触发`
                  : '自动总结已关闭，可随时手动总结。'}
              </p>

              {remaining > 0 && (
                <p className="summary-limit-hint">再发 {remaining} 条记录后启用总结</p>
              )}

              <div className="summary-actions">
                <button
                  type="button"
                  className="btn btn-soft btn-sm"
                  onClick={onRefresh}
                  disabled={headSeq < MIN_SUMMARY_RECORDS || running}
                  title={
                    summarizing
                      ? '模型正在总结，请等待完成'
                      : headSeq < MIN_SUMMARY_RECORDS
                        ? '至少 3 条记录后才能生成总结'
                        : artifact
                          ? '重新总结一份（生成新版本）'
                          : '立即生成一次总结'
                  }
                >
                  {running ? (
                    <>
                      <Spinner size={12} />
                      正在总结…
                    </>
                  ) : (
                    <>
                      <Icon name="sparkle" size={13} />
                      手动总结
                    </>
                  )}
                </button>
                <button
                  type="button"
                  className="btn btn-ai btn-sm"
                  onClick={onAiCompose}
                  disabled={!artifact || running || aiComposing}
                  title={
                    !artifact
                      ? '还没有可排版的总结'
                      : running
                        ? '模型正在总结，完成后再让 AI 排版'
                        : '让大模型按内容类型重新编排 HTML，先预览再下载'
                  }
                >
                  {aiComposing ? (
                    <>
                      <Spinner size={12} />
                      AI 排版中…
                    </>
                  ) : (
                    <>
                      <Icon name="sparkle" size={13} />
                      AI 排版
                    </>
                  )}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  onClick={onExport}
                  disabled={!artifact || exporting}
                  title={!artifact ? '还没有可导出的总结' : '导出 HTML（标准排版：含插图与原始记录）'}
                >
                  {exporting ? (
                    <>
                      <Spinner size={12} />
                      导出中…
                    </>
                  ) : (
                    <>
                      <Icon name="download" size={13} />
                      导出 HTML
                    </>
                  )}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm summary-backup-btn"
                  onClick={onBackupJsonl}
                  disabled={backingUp}
                  title="备份 JSONL（含附件），用于迁移或恢复会话"
                >
                  {backingUp ? (
                    <>
                      <Spinner size={12} />
                      备份中…
                    </>
                  ) : (
                    <>
                      <Icon name="download" size={13} />
                      备份 JSONL
                    </>
                  )}
                </button>
              </div>
            </>
          ) : (
            <>
              <div className="summary-readonly">
                <Icon name={session.status === 'archived' ? 'history' : 'alert'} size={13} />
                <span>
                  {session.status === 'archived'
                    ? '已归档纪要只能查看和导出'
                    : '已丢弃纪要不再更新，仅可查看已有内容'}
                </span>
              </div>
              <div className="summary-actions">
                <button
                  type="button"
                  className="btn btn-ai btn-sm"
                  onClick={onAiCompose}
                  disabled={!artifact || aiComposing}
                  title="让大模型按内容类型重新编排 HTML，先预览再下载"
                >
                  {aiComposing ? (
                    <>
                      <Spinner size={12} />
                      AI 排版中…
                    </>
                  ) : (
                    <>
                      <Icon name="sparkle" size={13} />
                      AI 排版
                    </>
                  )}
                </button>
                <button
                  type="button"
                  className="btn btn-soft btn-sm"
                  onClick={onExport}
                  disabled={!artifact || exporting}
                  title={!artifact ? '还没有可导出的总结' : '导出 HTML（标准排版：含插图与原始记录）'}
                >
                  {exporting ? (
                    <>
                      <Spinner size={12} />
                      导出中…
                    </>
                  ) : (
                    <>
                      <Icon name="download" size={13} />
                      导出 HTML
                    </>
                  )}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm summary-backup-btn"
                  onClick={onBackupJsonl}
                  disabled={backingUp}
                  title="备份 JSONL（含附件），用于迁移或恢复会话"
                >
                  {backingUp ? (
                    <>
                      <Spinner size={12} />
                      备份中…
                    </>
                  ) : (
                    <>
                      <Icon name="download" size={13} />
                      备份 JSONL
                    </>
                  )}
                </button>
              </div>
            </>
          )}
        </div>
      )}

      {session?.context && (
        <div className="summary-context">
          <span className="summary-context-label">背景 / 主题</span>
          <p>{session.context}</p>
        </div>
      )}

      {session?.continued_from_title && (
        <div
          className="summary-inherit"
          title={session.continued_from ? `继承自会话 ${session.continued_from}` : '继承自上一场纪要'}
        >
          <Icon name="history" size={13} />
          <span>继承自《{session.continued_from_title}》</span>
        </div>
      )}

      {session ? (
        <button
          type="button"
          className="summary-mobile-toggle"
          aria-expanded={mobilePreviewOpen}
          onClick={() => setMobilePreviewOpen((value) => !value)}
        >
          <Icon name={mobilePreviewOpen ? 'chevron' : 'note'} size={13} />
          {mobilePreviewOpen ? '收起纪要预览' : '展开纪要预览'}
          <Icon name="chevron" size={12} className={mobilePreviewOpen ? 'summary-mobile-chevron is-open' : 'summary-mobile-chevron'} />
        </button>
      ) : null}

      <div className="panel-body summary-body">
        {loading ? (
          <SummarySkeleton />
        ) : error ? (
          <ErrorState message={error} onRetry={onRetry} retryLabel="重新加载" />
        ) : !session ? (
          <IdleView />
        ) : (
          <>
            {running && artifact && (
              <div className="summary-running-banner" role="status" aria-live="polite">
                <Spinner size={12} />
                <div className="summary-running-banner-body">
                  <span>正在总结，完成后会自动更新为新版本…</span>
                  <RunningHints retry={summaryRetry} progress={summaryProgress} />
                </div>
              </div>
            )}
            <div className="preview-tabs" role="tablist" aria-label="纪要预览视图">
              <button
                type="button"
                role="tab"
                aria-selected={previewTab === 'minutes'}
                className={`preview-tab${previewTab === 'minutes' ? ' is-active' : ''}`}
                onClick={() => setPreviewTab('minutes')}
              >
                <Icon name="note" size={13} />
                纪要
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={previewTab === 'gallery'}
                className={`preview-tab${previewTab === 'gallery' ? ' is-active' : ''}`}
                onClick={() => setPreviewTab('gallery')}
              >
                <Icon name="image" size={13} />
                配图
                <span className="preview-tab-count">{figures.length}</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={previewTab === 'raw'}
                className={`preview-tab${previewTab === 'raw' ? ' is-active' : ''}`}
                onClick={() => setPreviewTab('raw')}
              >
                <Icon name="history" size={13} />
                原始记录
                <span className="preview-tab-count">{rawMessages.length}</span>
              </button>
            </div>

            {previewTab === 'minutes' && (
              running && !artifact ? (
                <div className="summary-running-state" role="status" aria-live="polite">
                  <Spinner size={20} />
                  <div>
                    <strong>正在总结…</strong>
                    <span>模型正在整理记录，完成后会自动显示在这里。</span>
                    <RunningHints retry={summaryRetry} progress={summaryProgress} />
                  </div>
                </div>
              ) : artifact ? (
                <ArtifactBody
                  session={session}
                  artifact={artifact}
                  headSeq={headSeq}
                  preview={preview}
                  previewLoading={previewLoading}
                  onImportActions={onImportActions}
                  importingActions={importingActions}
                />
              ) : session.status === 'archived' ? (
                <EmptyState
                  icon="history"
                  title="这个归档纪要没有总结"
                  description="归档前没有生成过总结，暂时无法导出；仍可在「原始记录」查看全部输入。"
                />
              ) : session.status === 'discarded' ? (
                <EmptyState
                  icon="alert"
                  title="这个纪要已丢弃"
                  description="纪要不再更新，也不会再生成总结。"
                />
              ) : (
                <EmptyState
                  icon="sparkle"
                  title="还没有总结"
                  description={
                    remaining > 0
                      ? `再发 ${remaining} 条记录后即可生成总结；也可以随时手动总结。`
                      : '点击「手动总结」立即生成，或等待自动总结更新。'
                  }
                />
              )
            )}

            {previewTab === 'gallery' && (
              <PreviewGallery figures={figures} loading={previewLoading} />
            )}
            {previewTab === 'raw' && (
              <RawRecords
                messages={rawMessages}
                loading={previewLoading}
                onJumpToFigure={jumpToFigure}
              />
            )}
          </>
        )}
      </div>
    </aside>
  );
}
