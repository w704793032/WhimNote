// 新建 / 编辑行程 brief 表单（弹层）。字段对齐 docs/v06 设计 §8.3 的 brief_json。
import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { TripIcon } from './TripIcons';
import { tripErrorMessage } from './trip-api';
import {
  PACE_LABELS,
  TRAVEL_MODE_LABELS,
  budgetNumber,
  getTripBrief,
  localDateOffset,
  parseDateOnly,
  splitList,
  textOf,
} from './trip-utils';
import type { TravelMode, Trip, TripBrief } from './trip-types';

interface FormValues {
  title: string;
  destination: string;
  departure_city: string;
  start_date: string;
  days: string;
  pace: string;
  travel_modes: string[];
  max_walking_km: string;
  travelers: string;
  budget: string;
  preferences: string;
  constraints: string;
  lodging_area: string;
  start_time: string;
  end_time: string;
  notes: string;
  auto_start: boolean;
}

const MANAGED_KEYS = [
  'destination',
  'departure_city',
  'start_date',
  'days',
  'travelers',
  'budget',
  'preferences',
  'constraints',
  'pace',
  'max_walking_km',
  'travel_modes',
  'start_time',
  'end_time',
  'lodging_area',
  'notes',
];

function initialValues(trip?: Trip | null): FormValues {
  const brief = getTripBrief(trip);
  const startDate = textOf(brief.start_date) || textOf(trip?.start_date) || localDateOffset(1);
  const daysValue = brief.days ?? trip?.days ?? 3;
  return {
    title: textOf(trip?.title),
    destination: textOf(brief.destination) || textOf(trip?.destination),
    departure_city: textOf(brief.departure_city) || textOf(trip?.departure_city),
    start_date: startDate,
    days: String(daysValue),
    pace: textOf(brief.pace) || 'balanced',
    travel_modes: (() => {
      const raw = Array.isArray(brief.travel_modes) ? brief.travel_modes.filter((mode): mode is TravelMode => ['walking', 'driving', 'bicycling', 'transit'].includes(String(mode))) : [];
      if (raw.length > 0) return raw.map((mode) => String(mode));
      return [textOf(brief.travel_mode) || 'transit'];
    })(),
    max_walking_km:
      brief.max_walking_km !== undefined && brief.max_walking_km !== null && Number.isFinite(Number(brief.max_walking_km))
        ? String(brief.max_walking_km)
        : '5',
    travelers: splitList(brief.travelers).join('、'),
    budget: budgetNumber(brief.budget),
    preferences: splitList(brief.preferences).join('\n'),
    constraints: splitList(brief.constraints).join('\n'),
    lodging_area: textOf(brief.lodging_area),
    start_time: textOf(brief.start_time) || '09:00',
    end_time: textOf(brief.end_time) || '21:00',
    notes: textOf(brief.notes),
    auto_start: true,
  };
}

export interface TripBriefSubmitPayload {
  title: string;
  brief: TripBrief;
  auto_start: boolean;
}

interface TripBriefFormProps {
  mode: 'create' | 'edit';
  trip?: Trip | null;
  onClose: () => void;
  onSubmit: (payload: TripBriefSubmitPayload) => Promise<void>;
}

export function TripBriefForm({ mode, trip, onClose, onSubmit }: TripBriefFormProps) {
  const [values, setValues] = useState<FormValues>(() => initialValues(mode === 'edit' ? trip : null));
  // 新建时默认 transit 只是占位：首次点选另一种方式会替换它，而不是悄悄把 transit 留在组合里。
  const [modeTouched, setModeTouched] = useState(mode === 'edit');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const firstFieldRef = useRef<HTMLInputElement | null>(null);

  const titleText = mode === 'edit' ? '编辑行程需求' : '新建行程';
  const description =
    mode === 'edit'
      ? '保存会更新行程 brief（目的地、日期、天数等同步到行程）。已生成的版本与日历不会自动重排；需要重排请在行程对话里提出。'
      : '填好目的地和偏好，创建后由助理在后台规划逐日草稿。带 * 的为必填项；偏好与约束会带入规划提示，预算仅作总览备注、不会自动精算。';

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !submitting) onClose();
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [onClose, submitting]);

  useEffect(() => {
    const timer = window.setTimeout(() => firstFieldRef.current?.focus(), 60);
    return () => window.clearTimeout(timer);
  }, []);

  const setField = <K extends keyof FormValues>(key: K, value: FormValues[K]) => {
    setValues((previous) => ({ ...previous, [key]: value }));
  };

  const paceOptions = ['comfortable', 'balanced', 'special_forces'];
  const modeOptions = ['walking', 'driving', 'bicycling', 'transit'];
  const toggleMode = (option: string) => {
    const current = values.travel_modes;
    if (!modeTouched) {
      setModeTouched(true);
      setField('travel_modes', [option]);
      return;
    }
    if (current.includes(option)) {
      if (current.length > 1) setField('travel_modes', current.filter((mode) => mode !== option));
    } else {
      setField('travel_modes', [...current, option]);
    }
  };
  const hasItinerary = mode === 'edit' && Boolean(trip?.current_version);

  const errors = useMemo(() => {
    const list: string[] = [];
    if (values.travel_modes.length === 0) list.push('请至少选择一种出行方式');
    if (!values.destination.trim()) list.push('请填写主要活动城市');
    if (!values.start_date) list.push('请选择出发日期');
    else if (!parseDateOnly(values.start_date)) list.push('出发日期格式应为 YYYY-MM-DD');
    const daysNumber = Number(values.days);
    if (!Number.isInteger(daysNumber) || daysNumber < 1 || daysNumber > 14) list.push('天数需为 1–14 的整数');
    const walkNumber = Number(values.max_walking_km);
    if (values.max_walking_km.trim() === '' || !Number.isFinite(walkNumber) || walkNumber < 0 || walkNumber > 80) {
      list.push('每天步行上限需为 0–80 之间的数字');
    }
    if (values.budget.trim() !== '') {
      const budgetVal = Number(values.budget);
      if (!Number.isFinite(budgetVal) || budgetVal < 0) list.push('预算需为非负数字（元）');
    }
    if (values.start_time && values.end_time && values.end_time <= values.start_time) {
      list.push('每日结束时间需晚于开始时间');
    }
    return list;
  }, [values]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    if (errors.length > 0) {
      setError(errors[0]);
      return;
    }
    const brief: TripBrief = {
      destination: values.destination.trim(),
      departure_city: values.departure_city.trim(),
      start_date: values.start_date,
      days: Number(values.days),
      pace: values.pace,
      travel_mode: (values.travel_modes[0] || 'transit') as TravelMode,
      travel_modes: values.travel_modes as TravelMode[],
      max_walking_km: Number(values.max_walking_km),
      start_time: values.start_time || '09:00',
      end_time: values.end_time || '21:00',
    };
    const travelers = splitList(values.travelers);
    if (travelers.length) brief.travelers = travelers;
    const budgetRaw = values.budget.trim();
    if (budgetRaw) brief.budget = { currency: 'CNY', total: Number(budgetRaw) };
    const preferences = splitList(values.preferences);
    if (preferences.length) brief.preferences = preferences;
    const constraints = splitList(values.constraints);
    if (constraints.length) brief.constraints = constraints;
    if (values.lodging_area.trim()) brief.lodging_area = values.lodging_area.trim();
    if (values.notes.trim()) brief.notes = values.notes.trim();

    let finalBrief = brief;
    if (mode === 'edit' && trip) {
      // 保留表单未覆盖的 brief 字段（例如 day_windows / places 等）。
      const existing = getTripBrief(trip);
      const extras: Record<string, unknown> = {};
      for (const key of Object.keys(existing)) {
        if (!MANAGED_KEYS.includes(key)) extras[key] = existing[key];
      }
      finalBrief = { ...extras, ...brief } as TripBrief;
    }

    setSubmitting(true);
    setError(null);
    try {
      await onSubmit({ title: values.title.trim(), brief: finalBrief, auto_start: values.auto_start });
    } catch (submitError) {
      setError(tripErrorMessage(submitError));
      setSubmitting(false);
    }
  }

  return (
    <div
      className="trip-modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !submitting) onClose();
      }}
    >
      <section className="trip-modal" role="dialog" aria-modal="true" aria-label={titleText}>
        <header className="trip-modal-head">
          <div className="trip-modal-head-copy">
            <span className="trip-eyebrow">{mode === 'edit' ? 'TRIP BRIEF' : 'NEW TRIP'}</span>
            <h2 className="trip-modal-title">{titleText}</h2>
            <p className="trip-modal-desc">{description}</p>
          </div>
          <button
            type="button"
            className="trip-icon-btn trip-icon-btn-ghost"
            onClick={onClose}
            disabled={submitting}
            aria-label="关闭表单"
            title="关闭"
          >
            <TripIcon name="close" size={17} />
          </button>
        </header>

        <form className="trip-form" onSubmit={handleSubmit} noValidate>
          <div className="trip-form-scroll">
            <div className="trip-form-section">
              <h3 className="trip-form-section-title">
                <TripIcon name="map-pin" size={14} />
                目的地与时间
              </h3>
              <div className="trip-form-grid">
                <label className="trip-field trip-span-2">
                  <span className="trip-field-label">行程标题（可选）</span>
                  <input
                    ref={firstFieldRef}
                    className="trip-input"
                    value={values.title}
                    onChange={(event) => setField('title', event.target.value)}
                    placeholder={mode === 'edit' ? '留空则保留当前标题' : '例如：成都 3 日 · 带爸妈'}
                    maxLength={120}
                  />
                </label>
                <label className="trip-field">
                  <span className="trip-field-label">
                    主要活动城市 <span className="trip-required">*</span>
                  </span>
                  <input
                    className="trip-input"
                    value={values.destination}
                    onChange={(event) => setField('destination', event.target.value)}
                    placeholder="例如：成都"
                    autoComplete="off"
                    maxLength={160}
                  />
                </label>
                <label className="trip-field">
                  <span className="trip-field-label">从哪出发（可选）</span>
                  <input
                    className="trip-input"
                    value={values.departure_city}
                    onChange={(event) => setField('departure_city', event.target.value)}
                    placeholder="例如：西安"
                    autoComplete="off"
                    maxLength={160}
                  />
                </label>
                <label className="trip-field">
                  <span className="trip-field-label">
                    出发日期 <span className="trip-required">*</span>
                  </span>
                  <input
                    className="trip-input"
                    type="date"
                    value={values.start_date}
                    onChange={(event) => setField('start_date', event.target.value)}
                  />
                </label>
                <label className="trip-field">
                  <span className="trip-field-label">
                    天数 <span className="trip-required">*</span>
                  </span>
                  <input
                    className="trip-input"
                    type="number"
                    min={1}
                    max={14}
                    step={1}
                    value={values.days}
                    onChange={(event) => setField('days', event.target.value)}
                  />
                  <span className="trip-field-hint">1–14 天</span>
                </label>
              </div>
            </div>

            <div className="trip-form-section">
              <h3 className="trip-form-section-title">
                <TripIcon name="route" size={14} />
                节奏与出行方式
              </h3>
              <div className="trip-form-grid">
                <div className="trip-field trip-span-2">
                  <span className="trip-field-label" id="trip-form-pace-label">
                    行程节奏
                  </span>
                  <div className="trip-segmented" role="group" aria-labelledby="trip-form-pace-label">
                    {paceOptions.map((option) => (
                      <button
                        type="button"
                        key={option}
                        className={values.pace === option ? 'trip-seg-btn is-active' : 'trip-seg-btn'}
                        aria-pressed={values.pace === option}
                        onClick={() => setField('pace', option)}
                      >
                        {PACE_LABELS[option]}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="trip-field trip-span-2">
                  <span className="trip-field-label" id="trip-form-mode-label">
                    出行方式
                  </span>
                  <div className="trip-segmented trip-segmented-wrap" role="group" aria-labelledby="trip-form-mode-label">
                    {modeOptions.map((option) => (
                      <button
                        type="button"
                        key={option}
                        className={values.travel_modes.includes(option) ? 'trip-seg-btn is-active' : 'trip-seg-btn'}
                        aria-pressed={values.travel_modes.includes(option)}
                        onClick={() => toggleMode(option)}
                      >
                        <TripIcon
                          name={
                            option === 'walking'
                              ? 'walk'
                              : option === 'driving'
                                ? 'car'
                                : option === 'bicycling'
                                  ? 'bike'
                                  : 'transit'
                          }
                          size={14}
                        />
                        {TRAVEL_MODE_LABELS[option]}
                      </button>
                    ))}
                  </div>
                  <span className="trip-field-hint">可多选（如 驾车 + 步行）；短距离优先步行，其余在已选方式中选最快；至少保留一种。</span>
                </div>
                <label className="trip-field">
                  <span className="trip-field-label">每天步行上限（公里）</span>
                  <input
                    className="trip-input"
                    type="number"
                    min={0}
                    max={80}
                    step={0.5}
                    value={values.max_walking_km}
                    onChange={(event) => setField('max_walking_km', event.target.value)}
                  />
                </label>
                <label className="trip-field">
                  <span className="trip-field-label">预算（元，可选）</span>
                  <input
                    className="trip-input"
                    type="number"
                    min={0}
                    step={100}
                    value={values.budget}
                    onChange={(event) => setField('budget', event.target.value)}
                    placeholder="例如：4000"
                  />
                  <span className="trip-field-hint">仅作总览/备注，不自动精算</span>
                </label>
                <label className="trip-field">
                  <span className="trip-field-label">每天开始时间</span>
                  <input
                    className="trip-input"
                    type="time"
                    value={values.start_time}
                    onChange={(event) => setField('start_time', event.target.value)}
                  />
                </label>
                <label className="trip-field">
                  <span className="trip-field-label">每天结束时间</span>
                  <input
                    className="trip-input"
                    type="time"
                    value={values.end_time}
                    onChange={(event) => setField('end_time', event.target.value)}
                  />
                </label>
              </div>
            </div>

            <div className="trip-form-section">
              <h3 className="trip-form-section-title">
                <TripIcon name="flag" size={14} />
                同行人、偏好与约束
              </h3>
              <div className="trip-form-grid">
                <label className="trip-field">
                  <span className="trip-field-label">同行人（可选）</span>
                  <input
                    className="trip-input"
                    value={values.travelers}
                    onChange={(event) => setField('travelers', event.target.value)}
                    placeholder="例如：我、爸爸、妈妈"
                  />
                </label>
                <label className="trip-field">
                  <span className="trip-field-label">住宿区域（可选）</span>
                  <input
                    className="trip-input"
                    value={values.lodging_area}
                    onChange={(event) => setField('lodging_area', event.target.value)}
                    placeholder="例如：春熙路附近"
                    maxLength={120}
                  />
                </label>
                <label className="trip-field trip-span-2">
                  <span className="trip-field-label">偏好（可选）</span>
                  <textarea
                    className="trip-textarea"
                    rows={2}
                    value={values.preferences}
                    onChange={(event) => setField('preferences', event.target.value)}
                    placeholder="每行一条，例如：喜欢茶馆和公园；少排队"
                  />
                  <span className="trip-field-hint">软约束：会带入规划提示，但仍需你确认是否合适</span>
                </label>
                <label className="trip-field trip-span-2">
                  <span className="trip-field-label">约束（可选）</span>
                  <textarea
                    className="trip-textarea"
                    rows={2}
                    value={values.constraints}
                    onChange={(event) => setField('constraints', event.target.value)}
                    placeholder="每行一条，例如：爸爸不太能吃辣；不爬长坡"
                  />
                </label>
                <label className="trip-field trip-span-2">
                  <span className="trip-field-label">备注（可选）</span>
                  <textarea
                    className="trip-textarea"
                    rows={2}
                    value={values.notes}
                    onChange={(event) => setField('notes', event.target.value)}
                    placeholder="大交通、返程时间、到达时刻等说明；不订票、不付款，班次与票价请人工核实"
                  />
                </label>
              </div>
            </div>

            {mode === 'create' && (
              <label className="trip-check">
                <input
                  type="checkbox"
                  checked={values.auto_start}
                  onChange={(event) => setField('auto_start', event.target.checked)}
                />
                <span>
                  <strong>创建后立即开始规划</strong>
                  <small>
                    后台任务会调用助理与高德检索，通常需要十几秒到一分钟；取消勾选则先保存为草稿，可在行程页手动「重试规划」。
                  </small>
                </span>
              </label>
            )}
            {hasItinerary && (
              <div className="trip-form-notice">
                <TripIcon name="info" size={14} />
                <span>该行程已有 {trip?.current_version ? 'v' + trip.current_version : '历史'} 版本；修改 brief 不会自动重排行程，若需按新条件重排请使用重试规划或在对话里说明。</span>
              </div>
            )}
          </div>

          {error && (
            <div className="trip-form-error" role="alert">
              <TripIcon name="alert" size={14} />
              <span>{error}</span>
            </div>
          )}

          <footer className="trip-modal-foot">
            <button type="button" className="trip-btn trip-btn-ghost" onClick={onClose} disabled={submitting}>
              取消
            </button>
            <button type="submit" className="trip-btn trip-btn-primary" disabled={submitting}>
              {submitting ? (
                <span className="trip-spinner trip-spinner-sm" aria-hidden="true" />
              ) : (
                <TripIcon name={mode === 'edit' ? 'check' : 'sparkle'} size={15} />
              )}
              {submitting ? (mode === 'edit' ? '正在保存…' : '正在创建…') : mode === 'edit' ? '保存修改' : '创建行程'}
            </button>
          </footer>
        </form>
      </section>
    </div>
  );
}
