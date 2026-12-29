// 行程 brief 展示：目的地/日期/同行人/预算/偏好/约束/住宿/备注等（行程页选中后可见）。
import { TripIcon } from './TripIcons';
import {
  budgetText,
  getTripBrief,
  paceLabel,
  splitList,
  textOf,
  travelModesLabel,
  tripDateSummary,
} from './trip-utils';
import type { Trip } from './trip-types';

interface TripBriefSummaryProps {
  trip: Trip;
  onEdit?: () => void;
  editDisabled?: boolean;
}

function listOrEmpty(value: unknown): string[] {
  return splitList(value);
}

export function TripBriefSummary({ trip, onEdit, editDisabled = false }: TripBriefSummaryProps) {
  const brief = getTripBrief(trip);
  const destination = textOf(brief.destination) || textOf(trip.destination);
  const departure = textOf(brief.departure_city) || textOf(trip.departure_city);
  const days = Number(brief.days ?? trip.days ?? 0) || 0;
  const dateText = tripDateSummary(trip, brief);
  const travelers = listOrEmpty(brief.travelers);
  const preferences = listOrEmpty(brief.preferences);
  const constraints = listOrEmpty(brief.constraints);
  const budget = budgetText(brief.budget);
  const lodging = textOf(brief.lodging_area);
  const notes = textOf(brief.notes);
  const pace = textOf(brief.pace);
  const mode = textOf(brief.travel_mode);
  const modeList = (Array.isArray(brief.travel_modes) ? brief.travel_modes : []).map((m) => String(m)).filter(Boolean);
  const travelModes = modeList.length > 0 ? modeList : (mode ? [mode] : []);
  const walking = brief.max_walking_km;
  const startTime = textOf(brief.start_time);
  const endTime = textOf(brief.end_time);
  const dayWindows = brief.day_windows && typeof brief.day_windows === 'object' ? brief.day_windows : {};
  const windowEntries = Object.entries(dayWindows).filter(([, value]) => value && typeof value === 'object');

  const hasAnything =
    destination || departure || dateText || travelers.length > 0 || preferences.length > 0 || constraints.length > 0;

  return (
    <section className="trip-brief-card" aria-label="行程需求 brief">
      <header className="trip-brief-head">
        <div>
          <span className="trip-eyebrow">BRIEF</span>
          <h3 className="trip-section-title trip-section-title-sm">
            <TripIcon name="note" size={15} />
            行程需求
          </h3>
        </div>
        {onEdit && (
          <button
            type="button"
            className="trip-btn trip-btn-ghost trip-btn-xs"
            onClick={onEdit}
            disabled={editDisabled}
            title="编辑 brief（不会自动重排已生成版本）"
          >
            <TripIcon name="edit" size={13} />
            编辑需求
          </button>
        )}
      </header>
      {!hasAnything ? (
        <p className="trip-brief-empty">尚未填写行程需求；可点「编辑需求」补充目的地与偏好。</p>
      ) : (
        <div className="trip-brief-grid">
          {destination && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">主要活动城市</span>
              <span className="trip-brief-value">{destination}</span>
            </div>
          )}
          {departure && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">出发城市</span>
              <span className="trip-brief-value">{departure}</span>
            </div>
          )}
          {dateText && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">日期</span>
              <span className="trip-brief-value">{dateText}</span>
            </div>
          )}
          {days > 0 && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">天数</span>
              <span className="trip-brief-value">{days} 天</span>
            </div>
          )}
          {travelers.length > 0 && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">同行人</span>
              <span className="trip-brief-value">{travelers.join('、')}</span>
            </div>
          )}
          {budget && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">预算（仅总览，不自动精算）</span>
              <span className="trip-brief-value">{budget}</span>
            </div>
          )}
          {pace && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">节奏</span>
              <span className="trip-brief-value">{paceLabel(pace)}</span>
            </div>
          )}
          {travelModes.length > 0 && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">出行方式</span>
              <span className="trip-brief-value">{travelModesLabel(travelModes, mode)}</span>
            </div>
          )}
          {walking !== undefined && walking !== null && Number.isFinite(Number(walking)) && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">每日步行上限</span>
              <span className="trip-brief-value">{Number(walking)} 公里</span>
            </div>
          )}
          {(startTime || endTime) && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">每日时间窗</span>
              <span className="trip-brief-value">
                {startTime || '09:00'}–{endTime || '21:00'}
              </span>
            </div>
          )}
          {lodging && (
            <div className="trip-brief-item">
              <span className="trip-brief-label">住宿区域</span>
              <span className="trip-brief-value">{lodging}</span>
            </div>
          )}
        </div>
      )}
      {windowEntries.length > 0 && (
        <div className="trip-brief-extra">
          <span className="trip-brief-label">按天时间窗</span>
          <div className="trip-brief-chips">
            {windowEntries.map(([day, value]) => {
              const win = (value ?? {}) as { start_time?: string; end_time?: string };
              return (
                <span className="trip-brief-chip" key={day}>
                  第 {day} 天：{win.start_time || '09:00'}–{win.end_time || '21:00'}
                </span>
              );
            })}
          </div>
        </div>
      )}
      {preferences.length > 0 && (
        <div className="trip-brief-extra">
          <span className="trip-brief-label">偏好（软约束，需人工确认是否合适）</span>
          <div className="trip-brief-chips">
            {preferences.map((item, index) => (
              <span className="trip-brief-chip trip-brief-chip-pref" key={item + '-' + index}>
                {item}
              </span>
            ))}
          </div>
        </div>
      )}
      {constraints.length > 0 && (
        <div className="trip-brief-extra">
          <span className="trip-brief-label">约束</span>
          <div className="trip-brief-chips">
            {constraints.map((item, index) => (
              <span className="trip-brief-chip trip-brief-chip-cons" key={item + '-' + index}>
                {item}
              </span>
            ))}
          </div>
        </div>
      )}
      {notes && (
        <div className="trip-brief-extra">
          <span className="trip-brief-label">备注</span>
          <p className="trip-brief-notes">{notes}</p>
        </div>
      )}
    </section>
  );
}
