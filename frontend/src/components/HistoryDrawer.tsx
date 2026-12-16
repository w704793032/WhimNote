import type { Session } from '../types';
import { formatDateTime, sessionStatusMeta } from '../lib/format';
import { EmptyState, ErrorState, Spinner, StatusBadge } from './common';
import { Icon } from './Icon';

interface HistoryDrawerProps {
  open: boolean;
  sessions: Session[];
  loading: boolean;
  error: string | null;
  currentSessionId: string | null;
  onClose: () => void;
  onRefresh: () => void;
  onSelect: (session: Session) => void;
  onHome: () => void;
}

export function HistoryDrawer({
  open,
  sessions,
  loading,
  error,
  currentSessionId,
  onClose,
  onRefresh,
  onSelect,
  onHome,
}: HistoryDrawerProps) {
  if (!open) return null;

  return (
    <div className="drawer-layer">
      <div className="drawer-backdrop" onClick={onClose} aria-hidden="true" />
      <aside className="drawer" role="dialog" aria-modal="true" aria-label="历史会话">
        <header className="drawer-head">
          <div className="drawer-head-text">
            <h2 className="drawer-title">历史会话</h2>
            <p className="drawer-subtitle">查看归档纪要的最后一次总结，随时导出 HTML</p>
          </div>
          <div className="drawer-head-actions">
            <button
              type="button"
              className="icon-btn"
              onClick={onRefresh}
              disabled={loading}
              aria-label="刷新历史会话"
              title="刷新"
            >
              {loading ? <Spinner size={15} /> : <Icon name="refresh" size={16} />}
            </button>
            <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭">
              <Icon name="close" size={16} />
            </button>
          </div>
        </header>

        <button type="button" className="drawer-home" onClick={onHome}>
          <span className="drawer-home-icon">
            <Icon name="inbox" size={16} />
          </span>
          <span className="drawer-home-text">
            返回随手记录
            <span className="drawer-home-desc">回到进行中的纪要，或回到空白记录页</span>
          </span>
          <Icon name="chevron" size={14} />
        </button>

        <div className="drawer-body">
          {loading ? (
            <div className="skeleton-list" aria-hidden="true">
              {Array.from({ length: 5 }, (_, index) => (
                <div className="skeleton skeleton-history" key={index} />
              ))}
            </div>
          ) : error ? (
            <ErrorState message={error} onRetry={onRefresh} retryLabel="重新加载" />
          ) : sessions.length === 0 ? (
            <EmptyState
              icon="history"
              title="还没有历史会话"
              description="新建的纪要归档后会出现在这里，可随时回来查看最后一次总结并导出 HTML。"
            />
          ) : (
            <div className="history-list">
              {sessions.map((session) => {
                const status = sessionStatusMeta(session.status);
                return (
                  <button
                    type="button"
                    key={session.id}
                    className={`history-item${session.id === currentSessionId ? ' is-current' : ''}`}
                    onClick={() => onSelect(session)}
                  >
                    <span className="history-item-top">
                      <span className="history-title">{session.title || '未命名纪要'}</span>
                      <StatusBadge label={status.label} tone={status.tone} dot={false} />
                    </span>
                    <span className="history-item-meta">
                      <span>{formatDateTime(session.created_at)}</span>
                      <span>{session.head_seq > 0 ? `${session.head_seq} 条记录` : '暂无记录'}</span>
                      {session.status === 'archived' && session.archived_at ? (
                        <span>归档于 {formatDateTime(session.archived_at)}</span>
                      ) : session.status === 'active' ? (
                        <span>开始于 {formatDateTime(session.started_at ?? session.created_at)}</span>
                      ) : null}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        <footer className="drawer-foot">
          共 {sessions.length} 个会话 · 归档纪要可查看和导出
        </footer>
      </aside>
    </div>
  );
}
