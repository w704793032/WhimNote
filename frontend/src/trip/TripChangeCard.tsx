// change_set 卡片：行程「加入日历」生成的 pending change_set 预览 / 确认 / 拒绝 / 撤销。
import { MarkdownText } from './MarkdownText';
import { TripIcon } from './TripIcons';
import {
  asRecord,
  changeStatusMeta,
  describeChangeItem,
  formatDateTime,
  textOf,
} from './trip-utils';
import type { ChangeSet } from './trip-types';

interface TripChangeCardProps {
  change: ChangeSet;
  busy?: boolean;
  error?: string | null;
  onConfirm: (id: string) => void;
  onReject: (id: string) => void;
  onUndo: (id: string) => void;
  highlight?: boolean;
}

export function TripChangeCard({
  change,
  busy = false,
  error,
  onConfirm,
  onReject,
  onUndo,
  highlight = false,
}: TripChangeCardProps) {
  const items = Array.isArray(change.items) ? change.items : [];
  const status = textOf(change.status) || 'pending';
  const meta = changeStatusMeta(status);
  const title = textOf(change.title) || '加入日历';
  const summary = textOf(change.summary_md);
  const created = formatDateTime(change.created_at);
  const isPending = status === 'pending';
  const isApplied = status === 'applied';
  const statusIcon =
    isPending ? 'clock' : isApplied ? 'check' : status === 'undone' || status === 'reverted' ? 'undo' : 'close';

  return (
    <section
      className={
        'trip-change' +
        (highlight ? ' is-highlight' : '') +
        ' trip-change-' + (meta.tone || 'muted')
      }
      aria-label={title}
      aria-busy={busy || undefined}
    >
      <header className="trip-change-head">
        <span className="trip-change-icon">
          <TripIcon name="calendar" size={16} />
        </span>
        <div className="trip-change-title-wrap">
          <div className="trip-change-title-row">
            <h3 className="trip-change-title">{title}</h3>
            <span className={'trip-pill trip-pill-' + meta.tone}>
              <TripIcon name={statusIcon} size={11} />
              {meta.label}
            </span>
          </div>
          <div className="trip-change-meta">
            <span>
              共 {items.length} 项{isPending ? '待写入日程' : '变更'}
            </span>
            {created !== '—' && <span>生成于 {created}</span>}
            {change.origin === 'assistant' && <span>由助理生成</span>}
          </div>
        </div>
      </header>

      {summary ? (
        <div className="trip-change-summary">
          <MarkdownText text={summary} />
        </div>
      ) : isPending ? (
        <p className="trip-change-summary-text">以下日程尚未写入日历。确认后才会生效；也可以先拒绝或关闭，不会改动现有日程。</p>
      ) : null}

      {items.length > 0 ? (
        <ul className="trip-change-items">
          {items.map((item, index) => {
            const view = describeChangeItem(item);
            return (
              <li className="trip-change-item" key={index}>
                <div className="trip-change-item-head">
                  <span className={'trip-change-action trip-change-action-' + view.action}>{view.actionLabel}</span>
                  <span className="trip-change-object">{view.objectLabel}</span>
                  <strong className="trip-change-item-title">{view.title}</strong>
                </div>
                {view.timeText && (
                  <div className="trip-change-item-row">
                    <TripIcon name="clock" size={13} />
                    <span>{view.timeText}</span>
                  </div>
                )}
                {view.location && (
                  <div className="trip-change-item-row">
                    <TripIcon name="map-pin" size={13} />
                    <span>{view.location}</span>
                  </div>
                )}
                {view.notes && (
                  <div className="trip-change-item-row trip-change-item-notes">
                    <TripIcon name="info" size={13} />
                    <span title={view.notes}>{view.notes.length > 140 ? view.notes.slice(0, 140) + '…' : view.notes}</span>
                  </div>
                )}
                {(view.action === 'update' || view.action === 'delete') &&
                  (view.beforeTitle || view.beforeTimeText || view.beforeLocation) && (
                    <div className="trip-change-before">
                      <span className="trip-change-before-label">变更前</span>
                      <span>
                        {[view.beforeTitle, view.beforeTimeText, view.beforeLocation].filter(Boolean).join(' · ')}
                      </span>
                    </div>
                  )}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="trip-change-summary-text">该变更单没有明细项。</p>
      )}

      {error && (
        <div className="trip-change-error" role="alert">
          <TripIcon name="alert" size={14} />
          <span>{error}</span>
        </div>
      )}

      {(isPending || isApplied) && (
        <footer className="trip-change-foot">
          {isPending && (
            <>
              <button
                type="button"
                className="trip-btn trip-btn-primary trip-btn-sm"
                onClick={() => onConfirm(change.id)}
                disabled={busy}
              >
                {busy ? (
                  <span className="trip-spinner trip-spinner-sm" aria-hidden="true" />
                ) : (
                  <TripIcon name="check" size={14} />
                )}
                {items.length > 0 ? '确认写入日历（' + items.length + ' 项）' : '确认写入日历'}
              </button>
              <button
                type="button"
                className="trip-btn trip-btn-ghost trip-btn-sm"
                onClick={() => onReject(change.id)}
                disabled={busy}
              >
                暂不加入
              </button>
            </>
          )}
          {isApplied && (
            <button
              type="button"
              className="trip-btn trip-btn-ghost trip-btn-sm"
              onClick={() => onUndo(change.id)}
              disabled={busy}
            >
              {busy ? (
                <span className="trip-spinner trip-spinner-sm" aria-hidden="true" />
              ) : (
                <TripIcon name="undo" size={14} />
              )}
              撤销此次加入
            </button>
          )}
          <span className="trip-change-foot-note">
            {isPending ? '确认前不会写入日历；写入后可在此撤销。' : '只撤销这次加入的日程。'}
          </span>
        </footer>
      )}
      {!isPending && !isApplied && status !== 'pending' && status !== 'applied' && (
        <div className="trip-change-closed-note">
          <TripIcon name="info" size={13} />
          <span>
            {meta.label}
            {change.resolved_at ? ' · ' + formatDateTime(change.resolved_at) : ''}
            {textOf(asRecord(change).error) ? ' · ' + textOf(asRecord(change).error) : ''}
          </span>
        </div>
      )}
    </section>
  );
}
