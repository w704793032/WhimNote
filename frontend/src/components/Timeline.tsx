import { Fragment, useEffect, useRef } from 'react';
import type { ChatMessage, Session } from '../types';
import { formatClock, formatDateLabel, formatDateTime, formatSize, isSameDay } from '../lib/format';
import { EmptyState, ErrorState, TimelineSkeleton } from './common';
import { Icon } from './Icon';
import { ImagePreview } from './ImagePreview';

interface TimelineProps {
  session: Session | null;
  messages: ChatMessage[];
  loading: boolean;
  error: string | null;
  onRetry: () => void;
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

export function Timeline({ session, messages, loading, error, onRetry }: TimelineProps) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const lastMessageId = messages.length > 0 ? messages[messages.length - 1].id : '';

  useEffect(() => {
    const element = scrollRef.current;
    if (element) element.scrollTop = element.scrollHeight;
  }, [messages.length, lastMessageId, loading]);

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
                    {attachments.length > 0 && (
                      <div className={`msg-attachments${text.length > 0 ? ' with-text' : ''}`}>
                        {attachments.map((attachment) => {
                          const isImage = attachment.mime?.startsWith('image/');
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
                            <span className="attachment-chip" key={attachment.id} title={attachment.filename}>
                              <Icon name="file" size={13} />
                              <span className="attachment-name">{attachment.filename}</span>
                              <span className="attachment-size">{formatSize(attachment.size)}</span>
                            </span>
                          );
                        })}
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
