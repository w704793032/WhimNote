// 记录 → 收件箱：原文 + 建议 change_set 卡片；接受(confirm)/拒绝(reject) + keep/archive。
import { useCallback, useEffect, useRef, useState } from 'react';
import { api, errorMessage } from '../api';
import type { EventStreamState, InboxItem, NotifyFn } from '../types';
import { useAutoReload } from '../components/useAutoReload';
import { ChangeCard } from '../components/ChangeCard';
import { Icon } from '../components/Icon';
import { Spinner } from '../components/common';
import {
  V06Chip,
  V06ClampText,
  V06Empty,
  V06Error,
  V06Loading,
  V06Notice,
  V06PageHead,
} from '../components/v06';
import { friendlyDateTime } from './date';

interface InboxPanelProps {
  notify: NotifyFn;
  eventState: EventStreamState;
  onInboxCount?: (count: number) => void;
}

function safeHttpUrl(value?: string | null): string | null {
  const text = (value || '').trim();
  return /^https?:\/\//i.test(text) ? text : null;
}

function normalizeInbox(raw: { items?: InboxItem[] | null } | null | undefined): InboxItem[] {
  const list = raw && Array.isArray(raw.items) ? raw.items : [];
  return list
    .filter((item): item is InboxItem => Boolean(item && typeof item === 'object' && item.message && typeof item.message === 'object'))
    .map((item) => ({ message: item.message, changes: Array.isArray(item.changes) ? item.changes : [] }));
}

export function InboxPanel({ notify, eventState, onInboxCount }: InboxPanelProps) {
  const [items, setItems] = useState<InboxItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const [captureText, setCaptureText] = useState('');
  const [capturing, setCapturing] = useState(false);
  const [captureError, setCaptureError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const onInboxCountRef = useRef(onInboxCount);
  onInboxCountRef.current = onInboxCount;
  const captureTimer = useRef<number | null>(null);

  const bump = useCallback(() => setNonce((value) => value + 1), []);
  useAutoReload(eventState, bump, { pollConnectedMs: 15000, pollOfflineMs: 4000 });

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const response = await api.getInbox('new', 50);
        if (cancelled) return;
        const next = normalizeInbox(response);
        setItems(next);
        setError(null);
        onInboxCountRef.current?.(next.length);
      } catch (failure) {
        if (!cancelled) setError(errorMessage(failure));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [nonce]);

  useEffect(() => {
    return () => {
      if (captureTimer.current !== null) window.clearTimeout(captureTimer.current);
    };
  }, []);

  const handleCapture = async () => {
    const text = captureText.trim();
    if (!text || capturing) return;
    setCapturing(true);
    setCaptureError(null);
    try {
      await api.captureInbox(text);
      setCaptureText('');
      notify('已记到收件箱，正在整理建议…', 'success');
      bump();
      if (captureTimer.current !== null) window.clearTimeout(captureTimer.current);
      captureTimer.current = window.setTimeout(() => {
        captureTimer.current = null;
        bump();
      }, 1600);
    } catch (failure) {
      const message = errorMessage(failure);
      setCaptureError(message);
      notify(message, 'error');
    } finally {
      setCapturing(false);
    }
  };

  const handleState = async (item: InboxItem, action: 'keep' | 'archive') => {
    if (busyId) return;
    setBusyId(item.message.id);
    try {
      if (action === 'keep') await api.keepInbox(item.message.id);
      else await api.archiveInbox(item.message.id);
      notify(action === 'keep' ? '已保留为笔记。' : '已归档该条记录。', 'success');
      bump();
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <>
      <V06PageHead
        title="收件箱"
        subtitle="先收原文；「接受」才会写入任务/日程/提醒/记忆，拒绝或忽略不会产生对象。没有建议的原文可保留为笔记或归档。"
        actions={
          <button type="button" className="btn btn-ghost btn-sm" onClick={bump} disabled={loading && items.length === 0}>
            <Icon name="refresh" size={13} />
            刷新
          </button>
        }
      />

      <section className="v06-card inbox-capture-card" aria-label="快速记录">
        <form
          className="v06-card-body inbox-capture-form"
          onSubmit={(event) => {
            event.preventDefault();
            void handleCapture();
          }}
        >
          <textarea
            className="textarea inbox-capture-input"
            rows={2}
            value={captureText}
            disabled={capturing}
            aria-label="快速记录内容"
            placeholder="记一条新的：想到什么、别人说了什么、答应了什么…"
            onChange={(event) => setCaptureText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
                event.preventDefault();
                void handleCapture();
              }
            }}
          />
          <div className="inbox-capture-row">
            <span className="v06-hint">Ctrl/⌘+Enter 提交。原文先落库，建议稍后出现；不会未经确认写入。</span>
            <button type="submit" className="btn btn-primary btn-sm" disabled={!captureText.trim() || capturing}>
              {capturing ? <Spinner size={13} /> : <Icon name="inbox" size={14} />}
              {capturing ? '记录中…' : '记到收件箱'}
            </button>
          </div>
          {captureError ? (
            <V06Notice tone="error" onClose={() => setCaptureError(null)}>{captureError}</V06Notice>
          ) : null}
        </form>
      </section>

      <div className="inbox-list-head">
        <h2 className="inbox-list-title">
          待处理 <span className="v06-card-count">{items.length}</span>
        </h2>
        <span className="v06-hint">新记录与建议会自动刷新（实时事件 + 兜底轮询）</span>
      </div>

      {error && items.length > 0 ? (
        <V06Notice tone="error" onClose={() => setError(null)}>
          <span>
            收件箱加载失败：{error}{' '}
            <button type="button" className="v06-linkbtn" onClick={bump}>重试</button>
          </span>
        </V06Notice>
      ) : null}

      {loading && items.length === 0 ? (
        <V06Loading label="正在读取收件箱…" />
      ) : error && items.length === 0 ? (
        <V06Error message={error} onRetry={bump} />
      ) : items.length === 0 ? (
        <V06Empty
          icon="inbox"
          title="收件箱是空的"
          description="在上面写一条，或到「今日」快速记录；原文会先进入收件箱，有把握的建议需要你点「接受」才会写入。"
        />
      ) : (
        <div className="inbox-card-list">
          {items.map((item) => {
            const message = item.message;
            const text = (message.text || '').trim();
            const href = safeHttpUrl(message.source_url);
            const busy = busyId === message.id;
                  const pendingChanges = item.changes.filter((change) => String(change.status ?? 'pending') === 'pending');
                  const resolvedChanges = item.changes.filter((change) => String(change.status ?? 'pending') !== 'pending');
                  const pendingCount = pendingChanges.length;
            const resolvedCount = item.changes.length - pendingCount;
            return (
              <article className="inbox-item inbox-card" key={message.id} data-message-id={message.id}>
                <header className="inbox-item-head">
                  <div className="inbox-item-head-left">
                    <span className="inbox-item-time">
                      <Icon name="clock" size={12} /> {friendlyDateTime(message.created_at)}
                    </span>
                    {pendingCount > 0 ? (
                      <V06Chip label={`${pendingCount} 条待确认建议`} tone="warn" />
                    ) : item.changes.length > 0 ? (
                      <V06Chip label={`${resolvedCount} 条建议已处理`} tone="neutral" />
                    ) : (
                      <V06Chip label="暂无建议" tone="neutral" />
                    )}
                  </div>
                  <span className="v06-card-meta">收件箱原文</span>
                </header>

                <div className="inbox-item-content">
                  {text ? (
                    <p className="inbox-item-text">
                      <V06ClampText text={text} limit={360} />
                    </p>
                  ) : (
                    <p className="inbox-item-text v06-muted">（无文字内容，仅有附件）</p>
                  )}
                  {href ? (
                    <a className="inbox-source-link" href={href} target="_blank" rel="noopener noreferrer">
                      <Icon name="link" size={12} /> {message.source_title || href}
                    </a>
                  ) : null}
                  {(message.attachments ?? []).length > 0 ? (
                    <div className="inbox-item-files">
                      {(message.attachments ?? []).map((attachment) => (
                        <span className="inbox-file-chip" key={attachment.id}>
                          <Icon name={attachment.mime?.startsWith('image/') ? 'image' : 'file'} size={12} />
                          {attachment.filename}
                        </span>
                      ))}
                    </div>
                  ) : null}
                </div>

                <div className="inbox-item-suggestions">
                  <div className="inbox-suggestions-head">
                    <span className="inbox-suggestions-title">建议</span>
                    <span className="v06-hint">
                      {item.changes.length === 0
                        ? '后台可能仍在整理；若一直没有建议，可保留为笔记或归档。'
                        : '点「接受」才会写入；「忽略」不会产生对象。已生效的可在卡片上撤销。'}
                    </span>
                  </div>
                  {pendingChanges.length > 0 ? (
                    <div className="chg-list inbox-changes">
                      {pendingChanges.map((change) => (
                        <ChangeCard
                          key={change.id}
                          change={change}
                          notify={notify}
                          onChanged={() => bump()}
                        />
                      ))}
                    </div>
                  ) : item.changes.length === 0 ? (
                    <p className="inbox-no-suggestion v06-muted">
                      <Icon name="clock" size={13} /> 暂无建议：后台抽取完成后会自动出现。
                    </p>
                  ) : (
                    <p className="inbox-no-suggestion v06-muted">
                      <Icon name="check" size={13} /> 这条记录的 {resolvedCount} 条建议已处理，可在下方展开回看/撤销。
                    </p>
                  )}
                  {resolvedChanges.length > 0 ? (
                    <details className="inbox-resolved">
                      <summary>历史建议 {resolvedChanges.length} 条（展开查看/撤销）</summary>
                      <div className="chg-list inbox-changes">
                        {resolvedChanges.map((change) => (
                          <ChangeCard
                            key={change.id}
                            change={change}
                            notify={notify}
                            onChanged={() => bump()}
                          />
                        ))}
                      </div>
                    </details>
                  ) : null}
                </div>

                <footer className="inbox-item-actions">
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={busy}
                    onClick={() => void handleState(item, 'keep')}
                  >
                    <Icon name="note" size={13} />
                    保留为笔记
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={busy}
                    onClick={() => void handleState(item, 'archive')}
                  >
                    <Icon name="inbox" size={13} />
                    归档
                  </button>
                  {busy ? <Spinner size={13} /> : null}
                  <span className="v06-hint inbox-actions-hint">保留/归档只影响这条原始记录在收件箱中的状态，不会写入建议对象。</span>
                </footer>
              </article>
            );
          })}
        </div>
      )}
    </>
  );
}