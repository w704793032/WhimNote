import { useEffect, useRef, useState, type ChangeEvent } from 'react';
import { api, errorMessage } from '../api';
import type { JsonlImportResult, NotifyFn, Session } from '../types';
import { formatDateTime, formatImportStats, sessionStatusMeta } from '../lib/format';
import { EmptyState, ErrorState, Spinner, StatusBadge } from './common';
import { Icon } from './Icon';

interface HistoryDrawerProps {
  open: boolean;
  sessions: Session[];
  loading: boolean;
  error: string | null;
  currentSessionId: string | null;
  notify: NotifyFn;
  onClose: () => void;
  onRefresh: () => void;
  onSelect: (session: Session) => void;
  onHome: () => void;
  /** 导入成功后刷新会话列表（不切换当前会话）。 */
  onImported: () => Promise<void> | void;
  /** 下载某个会话的 JSONL 备份（含附件）；错误由上层 toast。 */
  onBackup: (session: Session) => Promise<void>;
}

export function HistoryDrawer({
  open,
  sessions,
  loading,
  error,
  currentSessionId,
  notify,
  onClose,
  onRefresh,
  onSelect,
  onHome,
  onImported,
  onBackup,
}: HistoryDrawerProps) {
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const [lastImported, setLastImported] = useState<JsonlImportResult | null>(null);
  const [backupId, setBackupId] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // 关闭抽屉时清掉上次导入的结果与错误，下次打开是干净状态。
  useEffect(() => {
    if (!open) {
      setImportError(null);
      setLastImported(null);
    }
  }, [open]);

  if (!open) return null;

  const openImportPicker = () => {
    if (importing) return;
    setImportError(null);
    fileInputRef.current?.click();
  };

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    event.target.value = '';
    if (!file || importing) return;
    setImporting(true);
    setImportError(null);
    setLastImported(null);
    try {
      let text = '';
      try {
        text = await file.text();
      } catch {
        throw new Error('读取文件失败，请确认文件可访问后重试。');
      }
      if (!text.trim()) throw new Error('文件内容为空，请选择有效的 JSONL 备份文件。');
      const result = await api.importSessionJsonl(text);
      setLastImported(result);
      notify(`已导入 JSONL 备份：${formatImportStats(result.stats)}`, 'success');
      const warnings = Array.isArray(result.warnings)
        ? result.warnings.filter((item) => typeof item === 'string' && item.trim().length > 0)
        : [];
      if (warnings.length > 0) {
        notify(`导入提示：${warnings.slice(0, 2).join('；')}`, 'info');
      }
      await onImported();
    } catch (importFailure) {
      setImportError(errorMessage(importFailure));
    } finally {
      setImporting(false);
    }
  };

  const handleBackup = async (session: Session) => {
    if (backupId || importing) return;
    setBackupId(session.id);
    try {
      await onBackup(session);
    } catch (backupFailure) {
      notify(errorMessage(backupFailure), 'error');
    } finally {
      setBackupId(null);
    }
  };

  return (
    <div className="drawer-layer">
      <div className="drawer-backdrop" onClick={onClose} aria-hidden="true" />
      <aside className="drawer" role="dialog" aria-modal="true" aria-label="历史会话">
        <header className="drawer-head">
          <div className="drawer-head-text">
            <h2 className="drawer-title">历史会话</h2>
            <p className="drawer-subtitle">查看归档纪要的最后一次总结，导出 HTML，或备份 / 恢复 JSONL</p>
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

        <div className="drawer-import-row">
          <input
            ref={fileInputRef}
            type="file"
            accept=".jsonl,.ndjson,.txt,application/x-ndjson"
            className="visually-hidden"
            tabIndex={-1}
            onChange={(event) => void handleFileChange(event)}
          />
          <button
            type="button"
            className="btn btn-soft btn-sm drawer-import-btn"
            onClick={openImportPicker}
            disabled={importing}
            title="导入 WhimNote 会话 JSONL 备份（默认导入为归档会话）"
          >
            {importing ? (
              <>
                <Spinner size={13} />
                导入中…
              </>
            ) : (
              <>
                <Icon name="upload" size={14} />
                导入 JSONL 备份
              </>
            )}
          </button>
          <span className="drawer-import-hint">默认导入为归档会话，不改变当前记录</span>
        </div>

        {importError && (
          <div className="drawer-import-error" role="alert">
            <Icon name="alert" size={13} />
            <span>{importError}</span>
          </div>
        )}

        {lastImported && (
          <div className="drawer-import-success" role="status">
            <div className="drawer-import-success-main">
              <span className="drawer-import-success-icon" aria-hidden="true">
                <Icon name="check" size={14} />
              </span>
              <span className="drawer-import-success-text">
                <strong>已导入「{lastImported.session.title || '未命名纪要'}」</strong>
                <span>{formatImportStats(lastImported.stats)}</span>
              </span>
            </div>
            <button
              type="button"
              className="btn btn-soft btn-sm"
              onClick={() => onSelect(lastImported.session)}
            >
              查看
            </button>
            {Array.isArray(lastImported.warnings) && lastImported.warnings.length > 0 && (
              <p className="drawer-import-warning">
                {lastImported.warnings.slice(0, 2).join('；')}
                {lastImported.warnings.length > 2 ? ` 等 ${lastImported.warnings.length} 条提示` : ''}
              </p>
            )}
          </div>
        )}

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
              description="新建的纪要归档后会出现在这里，可随时回来查看最后一次总结并导出 HTML，或备份 / 恢复 JSONL。"
            />
          ) : (
            <div className="history-list">
              {sessions.map((session) => {
                const status = sessionStatusMeta(session.status);
                const busy = backupId === session.id;
                return (
                  <div
                    key={session.id}
                    className={`history-item${session.id === currentSessionId ? ' is-current' : ''}`}
                  >
                    <button
                      type="button"
                      className="history-item-main"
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
                    <button
                      type="button"
                      className="history-item-backup"
                      title="备份 JSONL（含附件）"
                      aria-label={`备份「${session.title || '未命名纪要'}」的 JSONL`}
                      onClick={() => void handleBackup(session)}
                      disabled={busy || importing}
                    >
                      {busy ? <Spinner size={13} /> : <Icon name="download" size={14} />}
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <footer className="drawer-foot">
          共 {sessions.length} 个会话 · 归档纪要可查看、导出与备份
        </footer>
      </aside>
    </div>
  );
}
