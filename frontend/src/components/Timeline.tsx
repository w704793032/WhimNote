import { Fragment, useEffect, useRef, useState } from 'react';
import type { ChatMessage, MessageLabel, Session } from '../types';
import { formatClock, formatDateLabel, formatDateTime, formatSize, isSameDay } from '../lib/format';
import { LABEL_OPTIONS, normalizeLabels, toggleLabelValue } from '../lib/labels';
import { EmptyState, ErrorState, Spinner, TimelineSkeleton } from './common';
import { Icon } from './Icon';
import { ImagePreview } from './ImagePreview';
import { LabelChips } from './LabelChips';
import { SourceLinkCard } from './SourceLinkCard';

interface TimelineProps {
  session: Session | null;
  messages: ChatMessage[];
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  /** 保存消息标签：由 Workspace 调 api.setMessageLabels 并更新 messages。 */
  onSaveLabels: (message: ChatMessage, labels: MessageLabel[]) => Promise<boolean>;
}

function emptyStateFor(session: Session | null): { title: string; description: string } {
  if (!session) {
    return {
      title: '还没有任何记录',
      description: '在下方写下第一条随手记。开始一个纪要会话后，新记录会自动归入该会话。',
    };
  }
  if (session.status === 'archived' || session.status === 'discarded') {
    return { title: '这个会话没有留下消息', description: '历史会话中没有可展示的记录内容。' };
  }
  return {
    title: '会话已开始，还没有记录',
    description: '在下方写下想法、进展或待办；累计 3 条记录后，右侧即可生成总结。',
  };
}

export function Timeline({ session, messages, loading, error, onRetry, onSaveLabels }: TimelineProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [openLabelId, setOpenLabelId] = useState<string | null>(null);
  const [savingLabelId, setSavingLabelId] = useState<string | null>(null);
  const lastMessageId = messages.length > 0 ? messages[messages.length - 1].id : '';

  // 保留原有自动滚动逻辑：消息数量/最后一条变化时滚到底部。
  useEffect(() => {
    const element = scrollRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [messages.length, lastMessageId, loading]);

  // 切换会话时收起标签面板。
  useEffect(() => {
    setOpenLabelId(null);
  }, [session?.id]);

  // 点击面板外或按 Esc 收起标签菜单；标签按钮/菜单自身用 data-label-ui 标记。
  useEffect(() => {
    if (!openLabelId) return;
    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target;
      if (target instanceof Element && target.closest('[data-label-ui="true"]')) return;
      setOpenLabelId(null);
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpenLabelId(null);
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [openLabelId]);

  const handleToggleLabel = async (
    message: ChatMessage,
    value: MessageLabel,
    current: MessageLabel[],
  ) => {
    if (savingLabelId) return;
    const next = toggleLabelValue(current, value);
    setSavingLabelId(message.id);
    try {
      await onSaveLabels(message, next);
    } catch {
      // Workspace 已 toast 错误；保持面板打开，用户可重试。
    } finally {
      setSavingLabelId(null);
    }
  };

  return (
    <div className="timeline-scroll" ref={scrollRef}>
      {loading ? (
        <TimelineSkeleton />
      ) : error ? (
        <ErrorState message={error} onRetry={onRetry} retryLabel="重新加载" />
      ) : messages.length === 0 ? (
        <EmptyState
          icon={session ? 'note' : 'inbox'}
          title={emptyStateFor(session).title}
          description={emptyStateFor(session).description}
        />
      ) : (
        <div className="timeline-list">
          {messages.map((message, index) => {
            const previous = index > 0 ? messages[index - 1] : null;
            const showDate = !previous || !isSameDay(previous.created_at, message.created_at);
            const attachments = message.attachments ?? [];
            const text = typeof message.text === 'string' ? message.text : '';
            const labels = normalizeLabels(message.labels);
            const labelOpen = openLabelId === message.id;
            const labelBusy = savingLabelId === message.id;
            return (
              <Fragment key={message.id}>
                {showDate && (
                  <div className="date-sep">
                    <span>{formatDateLabel(message.created_at)}</span>
                  </div>
                )}
                <div className="msg-row">
                  <time
                    className="msg-time"
                    title={formatDateTime(message.created_at)}
                  >
                    {formatClock(message.created_at)}
                  </time>
                  <div className="msg-bubble">
                    {text.length > 0 && <div className="msg-text">{text}</div>}
                    <SourceLinkCard url={message.source_url} title={message.source_title} />
                    {attachments.length > 0 && (
                      <div className={`msg-attachments${text.length > 0 ? ' with-text' : ''}`}>
                        {attachments.map((attachment) => {
                          const isImage = attachment.mime?.startsWith('image/');
                          const parseFailed = !isImage && attachment.parse_status === 'failed';
                          const parseError = attachment.parse_error || '文本解析失败，仅保留原件';
                          const roleLabel =
                            attachment.vision_status === 'pending'
                              ? attachment.usage_mode === 'illustration'
                                ? '生成图注中'
                                : '分析中'
                              : attachment.resolved_role === 'source'
                                ? '内容源'
                                : '插图';
                          const roleClass =
                            'attachment-role' +
                            (attachment.vision_status === 'pending' ? ' is-pending' : '') +
                            (attachment.resolved_role === 'source' ? ' is-source' : '');
                          if (isImage) {
                            return (
                              <div className="attachment-image-card" key={attachment.id}>
                                <ImagePreview
                                  attachmentId={attachment.id}
                                  alt={attachment.filename}
                                  size="md"
                                />
                                <div className="attachment-image-meta">
                                  <span className="attachment-name" title={attachment.filename}>
                                    {attachment.filename}
                                  </span>
                                  {attachment.caption && (
                                    <span className="attachment-caption" title={attachment.caption}>
                                      {attachment.caption}
                                    </span>
                                  )}
                                  <span className="attachment-image-sub">
                                    <span className="attachment-size">{formatSize(attachment.size)}</span>
                                    <span className={roleClass}>{roleLabel}</span>
                                  </span>
                                </div>
                              </div>
                            );
                          }
                          return (
                            <span
                              className={`attachment-chip${parseFailed ? ' is-parse-failed' : ''}`}
                              key={attachment.id}
                              title={parseFailed ? `${attachment.filename}\n${parseError}` : attachment.filename}
                            >
                              <Icon name="file" size={13} />
                              <span className="attachment-name">{attachment.filename}</span>
                              <span className="attachment-size">{formatSize(attachment.size)}</span>
                              {parseFailed && (
                                <span className="attachment-parse-hint" title={parseError}>
                                  <Icon name="alert" size={11} />
                                  未解析
                                </span>
                              )}
                            </span>
                          );
                        })}
                      </div>
                    )}
                    <div className="msg-label-row" data-label-ui="true">
                      <LabelChips labels={labels} />
                      <button
                        type="button"
                        className={`msg-label-trigger${labelOpen ? ' is-active' : ''}`}
                        aria-expanded={labelOpen}
                        aria-haspopup="true"
                        aria-label={`标注消息${message.seq > 0 ? ` #${message.seq}` : ''}`}
                        title="给这条消息加标签（决议/待办/证据/重点/存疑）"
                        onClick={() => setOpenLabelId(labelOpen ? null : message.id)}
                        disabled={labelBusy}
                      >
                        <Icon name="tag" size={12} />
                        标注
                      </button>
                    </div>
                    {labelOpen && (
                      <div className="label-menu" role="group" aria-label="消息标签" data-label-ui="true">
                        {LABEL_OPTIONS.map((option) => {
                          const active = labels.includes(option.value);
                          return (
                            <button
                              type="button"
                              key={option.value}
                              className={`label-toggle label-toggle-${option.tone}${active ? ' is-active' : ''}`}
                              aria-pressed={active}
                              title={option.description}
                              disabled={labelBusy}
                              onClick={() => void handleToggleLabel(message, option.value, labels)}
                            >
                              <span className="label-toggle-dot" aria-hidden="true" />
                              {option.label}
                              {active && <Icon name="check" size={11} />}
                            </button>
                          );
                        })}
                        {labelBusy && (
                          <span className="label-menu-saving" role="status">
                            <Spinner size={11} />
                            保存中…
                          </span>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              </Fragment>
            );
          })}
        </div>
      )}
    </div>
  );
}
