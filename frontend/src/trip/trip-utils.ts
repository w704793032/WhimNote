// 行程工作台：纯函数工具（类型归一、日期、天气、变更单描述、标签）。
import type {
  ChangeItem,
  ChangeSet,
  DayPlan,
  DayWeather,
  Itinerary,
  ItineraryItem,
  ItineraryOperation,
  Pace,
  Place,
  PlaceType,
  Trip,
  TripBrief,
  TripStatus,
  TravelMode,
  WeatherFit,
} from './trip-types';

export function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function isAbortError(error: unknown): boolean {
  return (
    typeof error === 'object' &&
    error !== null &&
    (error as { name?: unknown }).name === 'AbortError'
  );
}

export function textOf(value: unknown): string {
  if (typeof value === 'string') return value.trim();
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return '';
}

/** 把后端/表单里可能是数组或逗号/顿号分隔的字符串统一为字符串数组。 */
export function splitList(value: unknown): string[] {
  if (Array.isArray(value)) {
    const items = value.flatMap((entry) => {
      if (typeof entry === 'string') return [entry];
      if (typeof entry === 'number' && Number.isFinite(entry)) return [String(entry)];
      return [];
    });
    return items.map((entry) => entry.trim()).filter(Boolean);
  }
  if (typeof value === 'string') {
    return value
      .split(/[\n,，、;；]+/)
      .map((entry) => entry.trim())
      .filter(Boolean);
  }
  return [];
}

const pad2 = (value: number): string => String(value).padStart(2, '0');

export interface StatusMeta {
  label: string;
  tone: 'ok' | 'planning' | 'warn' | 'danger' | 'muted';
}

export const TRIP_STATUS_META: Record<string, StatusMeta> = {
  draft: { label: '草稿', tone: 'muted' },
  planning: { label: '规划中', tone: 'planning' },
  planned: { label: '已规划', tone: 'ok' },
  needs_places: { label: '待补地点', tone: 'warn' },
  failed: { label: '规划失败', tone: 'danger' },
  archived: { label: '已归档', tone: 'muted' },
};

export function tripStatusMeta(status?: TripStatus | string | null): StatusMeta {
  const key = typeof status === 'string' ? status : '';
  return TRIP_STATUS_META[key] ?? { label: key || '未知状态', tone: 'muted' };
}

export const PLACE_TYPE_LABELS: Record<string, string> = {
  hotel: '住宿',
  attraction: '景点',
  restaurant: '餐厅',
  shopping: '购物',
  indoor: '室内',
  other: '其他',
};

export function placeTypeLabel(type?: PlaceType | string | null): string {
  return PLACE_TYPE_LABELS[type ?? ''] ?? (type || '地点');
}

export const PACE_LABELS: Record<string, string> = {
  comfortable: '舒适',
  balanced: '均衡',
  special_forces: '特种兵',
};

export function paceLabel(pace?: Pace | string | null): string {
  return PACE_LABELS[pace ?? ''] ?? (pace || '均衡');
}

export const TRAVEL_MODE_LABELS: Record<string, string> = {
  walking: '步行',
  driving: '驾车',
  bicycling: '骑行',
  transit: '公共交通',
};

export function travelModeLabel(mode?: TravelMode | string | null): string {
  return TRAVEL_MODE_LABELS[mode ?? ''] ?? (mode || '—');
}

export function travelModesLabel(modes?: (TravelMode | string)[] | null, fallback?: string | null): string {
  const list = (modes ?? []).filter((mode): mode is TravelMode => Boolean(mode));
  if (list.length === 0 && fallback) list.push(fallback as TravelMode);
  return list.length > 0 ? list.map((mode) => travelModeLabel(mode)).join(' + ') : '—';
}

export const WEATHER_FIT_LABELS: Record<string, string> = {
  good: '适宜',
  caution: '需留意',
  poor: '不宜',
  unavailable: '待确认',
};

export function weatherFitLabel(fit?: WeatherFit | string | null): string {
  return WEATHER_FIT_LABELS[fit ?? ''] ?? '适宜';
}

/* ------------------------------ 行程 brief ------------------------------ */

export function getTripBrief(trip: Trip | null | undefined): TripBrief {
  if (!trip) return {};
  let brief: Record<string, unknown> = {};
  if (trip.brief && typeof trip.brief === 'object' && !Array.isArray(trip.brief)) {
    brief = { ...(trip.brief as Record<string, unknown>) };
  } else if (typeof trip.brief_json === 'string' && trip.brief_json.trim()) {
    try {
      const parsed: unknown = JSON.parse(trip.brief_json);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        brief = { ...(parsed as Record<string, unknown>) };
      }
    } catch {
      brief = {};
    }
  } else if (trip.brief_json && typeof trip.brief_json === 'object' && !Array.isArray(trip.brief_json)) {
    brief = { ...(trip.brief_json as Record<string, unknown>) };
  }
  // 顶层列兜底（PATCH 或老数据可能没有 brief 对象）。
  if (!textOf(brief.destination) && textOf(trip.destination)) brief.destination = textOf(trip.destination);
  if (!textOf(brief.departure_city) && textOf(trip.departure_city)) brief.departure_city = textOf(trip.departure_city);
  if (!textOf(brief.start_date) && textOf(trip.start_date)) brief.start_date = textOf(trip.start_date);
  if ((brief.days === undefined || brief.days === null) && typeof trip.days === 'number') brief.days = trip.days;
  return brief as TripBrief;
}

export function getTripTitle(trip: Trip | null | undefined): string {
  if (!trip) return '未命名行程';
  const title = textOf(trip.title);
  if (title) return title;
  const brief = getTripBrief(trip);
  const destination = textOf(brief.destination) || textOf(trip.destination);
  const days = Number(brief.days ?? trip.days ?? 0);
  if (destination) return days > 0 ? destination + ' ' + days + ' 日行程' : destination + ' 行程';
  return '未命名行程';
}

export function getTripDestination(trip: Trip | null | undefined): string {
  if (!trip) return '';
  return textOf(getTripBrief(trip).destination) || textOf(trip.destination);
}

export function getTripDays(trip: Trip | null | undefined, brief?: TripBrief): number {
  if (!trip) return 0;
  const b = brief ?? getTripBrief(trip);
  const value = Number(b.days ?? trip.days ?? 0);
  return Number.isFinite(value) && value > 0 ? Math.floor(value) : 0;
}

export function budgetText(budget: TripBrief['budget']): string {
  if (budget === null || budget === undefined) return '';
  if (typeof budget === 'number') return Number.isFinite(budget) && budget > 0 ? '¥' + budget : '';
  if (typeof budget === 'string') return budget.trim();
  const rec = asRecord(budget);
  const total = Number(rec.total);
  const note = textOf(rec.note);
  if (!Number.isFinite(total) || total <= 0) return note;
  const currency = textOf(rec.currency);
  const prefix = currency && currency !== 'CNY' ? currency + ' ' : '¥';
  return prefix + total + (note ? '（' + note + '）' : '');
}

export function budgetNumber(budget: TripBrief['budget']): string {
  if (budget === null || budget === undefined) return '';
  if (typeof budget === 'number') return Number.isFinite(budget) ? String(budget) : '';
  if (typeof budget === 'string') {
    const matched = budget.match(/\d+(?:\.\d+)?/);
    return matched ? matched[0] : '';
  }
  const total = Number(asRecord(budget).total);
  return Number.isFinite(total) && total > 0 ? String(total) : '';
}

/* ------------------------------ 日期时间 ------------------------------ */

export function parseDateOnly(value: unknown): Date | null {
  if (typeof value !== 'string') return null;
  const matched = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(value.trim());
  if (!matched) return null;
  const date = new Date(Number(matched[1]), Number(matched[2]) - 1, Number(matched[3]));
  return Number.isNaN(date.getTime()) ? null : date;
}

export function formatYmd(date: Date): string {
  return String(date.getFullYear()) + '-' + pad2(date.getMonth() + 1) + '-' + pad2(date.getDate());
}

/** 本地日期的 YYYY-MM-DD（offset 为相对今天的天数）。 */
export function localDateOffset(offset: number): string {
  const date = new Date();
  date.setHours(12, 0, 0, 0);
  date.setDate(date.getDate() + offset);
  return formatYmd(date);
}

const WEEKDAYS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

/** 把 YYYY-MM-DD 显示为「8月8日 周六」。 */
export function formatDayDate(value: unknown): string {
  const date = parseDateOnly(value);
  if (!date) return typeof value === 'string' ? value : '';
  return date.getMonth() + 1 + '月' + date.getDate() + '日 ' + WEEKDAYS[date.getDay()];
}

export function tripDateSummary(trip: Trip, brief?: TripBrief): string {
  const b = brief ?? getTripBrief(trip);
  const rawStart = b.start_date || trip.start_date;
  const start = parseDateOnly(rawStart);
  const days = getTripDays(trip, b) || 1;
  if (!start) return typeof rawStart === 'string' ? rawStart : '';
  const end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + Math.max(0, days - 1));
  const startText = start.getFullYear() + '-' + pad2(start.getMonth() + 1) + '-' + pad2(start.getDate());
  const endText = end.getFullYear() + '-' + pad2(end.getMonth() + 1) + '-' + pad2(end.getDate());
  return days > 1 ? startText + ' → ' + endText : startText;
}

function toDateValue(value: unknown): Date | null {
  if (value === null || value === undefined || value === '') return null;
  if (value instanceof Date) return Number.isNaN(value.getTime()) ? null : value;
  if (typeof value === 'number' && Number.isFinite(value)) {
    if (value <= 0) return null;
    const ms = value > 1e12 ? value : value * 1000;
    const date = new Date(ms);
    return Number.isNaN(date.getTime()) ? null : date;
  }
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (!trimmed) return null;
    if (/^\d{10,13}$/.test(trimmed)) return toDateValue(Number(trimmed));
    // 纯日期按本地日期理解，避免 UTC 偏移导致前一天。
    const dateOnly = parseDateOnly(trimmed);
    if (dateOnly && /^\d{4}-\d{2}-\d{2}$/.test(trimmed)) return dateOnly;
    const parsed = new Date(trimmed);
    return Number.isNaN(parsed.getTime()) ? null : parsed;
  }
  return null;
}

/** 展示完整日期时间：YYYY-MM-DD HH:mm（兼容 epoch 秒/毫秒与 ISO 字符串）。 */
export function formatDateTime(value: unknown): string {
  const date = toDateValue(value);
  if (!date) return typeof value === 'string' && value.trim() ? value : '—';
  return (
    date.getFullYear() +
    '-' +
    pad2(date.getMonth() + 1) +
    '-' +
    pad2(date.getDate()) +
    ' ' +
    pad2(date.getHours()) +
    ':' +
    pad2(date.getMinutes())
  );
}

export function formatClock(value: unknown): string {
  const date = toDateValue(value);
  if (!date) return '—';
  return pad2(date.getHours()) + ':' + pad2(date.getMinutes());
}

export function formatDateTimeRange(start: unknown, end: unknown): string {
  const from = toDateValue(start);
  const to = toDateValue(end);
  if (!from && !to) return '时间待定';
  if (from && !to) return formatDateTime(from);
  if (!from && to) return '至 ' + formatDateTime(to);
  if (!from || !to) return '时间待定';
  const sameDay =
    from.getFullYear() === to.getFullYear() &&
    from.getMonth() === to.getMonth() &&
    from.getDate() === to.getDate();
  if (sameDay) return formatDateTime(from) + '–' + pad2(to.getHours()) + ':' + pad2(to.getMinutes());
  return formatDateTime(from) + ' – ' + formatDateTime(to);
}

export function formatMinutes(minutes: number): string {
  const value = Math.max(0, Math.round(Number(minutes) || 0));
  if (value < 60) return value + ' 分钟';
  const hours = Math.floor(value / 60);
  const rest = value % 60;
  return rest ? hours + ' 小时 ' + rest + ' 分' : hours + ' 小时';
}

/* ------------------------------ Itinerary 归一 ------------------------------ */

function normalizePlace(raw: unknown): Place {
  const rec = asRecord(raw);
  const longitude = Number(rec.longitude);
  const latitude = Number(rec.latitude);
  const name = textOf(rec.name) || '未命名地点';
  return {
    ...rec,
    name,
    type: (textOf(rec.type) || 'other') as PlaceType,
    address: textOf(rec.address),
    longitude:
      rec.longitude === null || rec.longitude === undefined || rec.longitude === '' || !Number.isFinite(longitude)
        ? null
        : longitude,
    latitude:
      rec.latitude === null || rec.latitude === undefined || rec.latitude === '' || !Number.isFinite(latitude)
        ? null
        : latitude,
    duration_minutes: Number.isFinite(Number(rec.duration_minutes)) ? Number(rec.duration_minutes) : 90,
    priority: Number.isFinite(Number(rec.priority)) ? Number(rec.priority) : 3,
    indoor: Boolean(rec.indoor),
    locked: Boolean(rec.locked),
    opening_hours: textOf(rec.opening_hours),
  } as Place;
}

function normalizeItem(raw: unknown, index: number): ItineraryItem {
  const rec = asRecord(raw);
  const num = (value: unknown, fallback = 0): number => {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : fallback;
  };
  const weatherFit = textOf(rec.weather_fit);
  return {
    ...rec,
    id: textOf(rec.id) || 'trip-item-' + index,
    place_id: textOf(rec.place_id),
    place_name: textOf(rec.place_name) || textOf(rec.name) || '未命名地点',
    place_type: (textOf(rec.place_type) || 'other') as PlaceType,
    start_time: textOf(rec.start_time),
    end_time: textOf(rec.end_time),
    duration_minutes: num(rec.duration_minutes),
    travel_minutes_from_previous: num(rec.travel_minutes_from_previous),
    distance_km_from_previous: num(rec.distance_km_from_previous),
    note: textOf(rec.note),
    locked: Boolean(rec.locked),
    weather_fit: (weatherFit || 'good') as WeatherFit,
  } as ItineraryItem;
}

function normalizeDayPlan(raw: unknown, index: number): DayPlan {
  const rec = asRecord(raw);
  const itemsRaw = Array.isArray(rec.items) ? rec.items : [];
  const dayNumber = Number(rec.day);
  return {
    ...rec,
    day: Number.isFinite(dayNumber) && dayNumber > 0 ? Math.floor(dayNumber) : index + 1,
    date: textOf(rec.date),
    weather: rec.weather && typeof rec.weather === 'object' ? (rec.weather as DayWeather) : null,
    items: itemsRaw.map((item, itemIndex) => normalizeItem(item, itemIndex)),
    total_travel_minutes: Number(rec.total_travel_minutes) || 0,
    total_distance_km: Number(rec.total_distance_km) || 0,
    warnings: toTextList(rec.warnings),
  } as DayPlan;
}

/** 把后端可能为 null/缺字段的 itinerary 归一为稳定结构；无效则返回 null。 */
export function normalizeItinerary(raw: unknown): Itinerary | null {
  let value = raw;
  if (typeof value === 'string') {
    try {
      value = JSON.parse(value);
    } catch {
      return null;
    }
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const rec = value as Record<string, unknown>;
  const hasShape =
    Array.isArray(rec.day_plans) || Array.isArray(rec.places) || typeof rec.origin === 'string' || typeof rec.version === 'number';
  if (!hasShape) return null;
  const placesRaw = Array.isArray(rec.places)
    ? rec.places
    : Array.isArray(rec.initial_places)
      ? rec.initial_places
      : [];
  const dayPlansRaw = Array.isArray(rec.day_plans) ? rec.day_plans : [];
  const out: Itinerary = {
    ...rec,
    places: placesRaw.map(normalizePlace),
    day_plans: dayPlansRaw.map((day, index) => normalizeDayPlan(day, index)),
    operations: Array.isArray(rec.operations)
      ? (rec.operations as unknown[]).filter(
          (entry): entry is ItineraryOperation => Boolean(entry) && typeof entry === 'object' && !Array.isArray(entry),
        )
      : [],
  } as Itinerary;
  if (Array.isArray(rec.initial_places)) out.initial_places = rec.initial_places.map(normalizePlace);
  return out;
}

export function findPlaceForItem(item: ItineraryItem, places: Place[]): Place | null {
  if (item.place_id) {
    const byId = places.find((place) => textOf(asRecord(place).id) === item.place_id || place.name === item.place_id);
    if (byId) return byId;
  }
  return places.find((place) => place.name === item.place_name) ?? null;
}

/* ------------------------------ 天气与警告 ------------------------------ */

export interface WeatherView {
  label: string;
  temperature: string;
  rain: number | null;
  fit: string;
  source: string;
  unavailable: boolean;
}

export function getWeatherView(weather: DayWeather | null | undefined): WeatherView {
  const rec = asRecord(weather);
  const rawLabel = textOf(rec.label);
  const statusRaw = textOf(rec.weather_status) || textOf(rec.status);
  const fitRaw = textOf(rec.fit);
  const unavailable =
    !weather ||
    !rawLabel ||
    rawLabel.includes('待确认') ||
    rawLabel.includes('未知') ||
    rawLabel.includes('unavailable') ||
    ['unavailable', 'pending', 'unknown', 'no_data'].includes(statusRaw) ||
    fitRaw === 'unavailable';
  const rainNumber = Number(rec.rain_probability);
  return {
    label: unavailable ? '天气待确认' : rawLabel,
    temperature: unavailable ? '' : textOf(rec.temperature),
    rain: !unavailable && Number.isFinite(rainNumber) ? rainNumber : null,
    fit: unavailable ? 'unavailable' : fitRaw || 'good',
    source: textOf(rec.source),
    unavailable,
  };
}

export function toTextList(value: unknown): string[] {
  if (Array.isArray(value)) {
    const out: string[] = [];
    for (const entry of value) {
      if (typeof entry === 'string' && entry.trim()) out.push(entry.trim());
      else if (entry && typeof entry === 'object') {
        const rec = entry as Record<string, unknown>;
        const message = textOf(rec.message) || textOf(rec.detail) || textOf(rec.msg) || textOf(rec.text);
        if (message) out.push(message);
      }
    }
    return out;
  }
  if (typeof value === 'string' && value.trim()) return [value.trim()];
  return [];
}

/** 汇总某天 + itinerary 级别的警告（去重）。 */
export function collectWarnings(day: DayPlan | null | undefined, itinerary: Itinerary | null | undefined): string[] {
  const out: string[] = [];
  const push = (text: string) => {
    const cleaned = text.trim();
    if (cleaned && !out.includes(cleaned)) out.push(cleaned);
  };
  if (day) for (const warning of toTextList(day.warnings)) push(warning);
  const optimization = itinerary ? asRecord(itinerary.optimization) : {};
  for (const issue of toTextList(optimization.validation_issues)) {
    // 规划器的英文校验提示尽量转成可读中文；未知内容原样展示，避免吞掉警告。
    push(humanizeValidationIssue(issue));
  }
  return out;
}

function humanizeValidationIssue(issue: string): string {
  if (issue.startsWith('duplicate place:')) return '存在重复地点：' + issue.slice('duplicate place:'.length).trim();
  if (issue.startsWith('time overlap:')) return '时间安排有重叠：' + issue.slice('time overlap:'.length).trim();
  if (issue.startsWith('opening-hours conflict:')) return '与营业时间冲突：' + issue.slice('opening-hours conflict:'.length).trim();
  if (issue.startsWith('invalid time:')) return '时间格式异常：' + issue.slice('invalid time:'.length).trim();
  if (issue.startsWith('walking limit exceeded:')) return '超出步行上限：' + issue.slice('walking limit exceeded:'.length).trim();
  if (issue === 'possible backtracking') return '路线可能存在回头路';
  if (issue.startsWith('unplanned candidates:')) return '有候选地点未排入：' + issue.slice('unplanned candidates:'.length).trim();
  return issue;
}

/* ------------------------------ 操作与变更单 ------------------------------ */

export function describeOperation(operation: ItineraryOperation): string {
  const type = textOf(operation.type);
  const target = textOf(operation.target);
  switch (type) {
    case 'set_pace':
      return '行程节奏调整为「' + paceLabel(operation.pace) + '」';
    case 'rain_replan':
      return '已按雨天场景重排（优先室内/替代方案）';
    case 'set_max_walking_km':
      return '每日步行上限调整为 ' + String(operation.value ?? '') + ' 公里';
    case 'lock':
      return '已锁定「' + (target || '地点') + '」';
    case 'unlock':
      return '已解除「' + (target || '地点') + '」的锁定';
    case 'remove':
      return '已移除「' + (target || '地点') + '」';
    case 'move':
      return '已将「' + (target || '地点') + '」移到第 ' + String(operation.day ?? '?') + ' 天';
    default:
      return type ? '调整：' + type : '行程调整';
  }
}

export const CHANGE_STATUS_META: Record<string, StatusMeta> = {
  pending: { label: '待确认', tone: 'warn' },
  applied: { label: '已生效', tone: 'ok' },
  rejected: { label: '已拒绝', tone: 'muted' },
  undone: { label: '已撤销', tone: 'muted' },
  reverted: { label: '已撤销', tone: 'muted' },
  cancelled: { label: '已取消', tone: 'muted' },
};

export function changeStatusMeta(status?: string | null): StatusMeta {
  const key = typeof status === 'string' ? status : '';
  return CHANGE_STATUS_META[key] ?? { label: key || '未知', tone: 'muted' };
}

export const CHANGE_OBJECT_LABELS: Record<string, string> = {
  calendar_event: '日程',
  task: '任务',
  reminder: '提醒',
  memory_item: '记忆',
};

export interface ChangeItemView {
  action: string;
  actionLabel: string;
  objectLabel: string;
  title: string;
  timeText: string;
  location: string;
  notes: string;
  beforeTitle: string;
  beforeTimeText: string;
  beforeLocation: string;
}

const ACTION_LABELS: Record<string, string> = { create: '新建', update: '更新', delete: '删除' };

function eventTimeText(rec: Record<string, unknown>, objectType: string): string {
  if (objectType === 'calendar_event' || 'start_at' in rec) {
    if (rec.all_day === true) {
      const day = toDateValue(rec.start_at);
      if (day) {
        const end = toDateValue(rec.end_at);
        const startText = formatYmd(day);
        const endText = end ? formatYmd(end) : '';
        return endText && endText !== startText ? '全天 · ' + startText + ' → ' + endText : '全天 · ' + startText;
      }
    }
    return formatDateTimeRange(rec.start_at, rec.end_at);
  }
  if ('remind_at' in rec) return formatDateTime(rec.remind_at);
  if ('due_at' in rec) return formatDateTime(rec.due_at);
  return '';
}

export function describeChangeItem(item: ChangeItem): ChangeItemView {
  const action = textOf(item.action) || 'create';
  const objectType = textOf(item.object_type);
  const after = asRecord(item.after);
  const before = asRecord(item.before);
  const pickTitle = (rec: Record<string, unknown>): string =>
    textOf(rec.title) || textOf(rec.text) || textOf(rec.content) || textOf(rec.name) || textOf(rec.subject);
  const title = pickTitle(after) || pickTitle(before) || '未命名项目';
  const location = textOf(after.location) || textOf(after.lodging_area) || '';
  const notes = textOf(after.notes) || textOf(after.detail) || textOf(after.note) || '';
  return {
    action,
    actionLabel: ACTION_LABELS[action] ?? action,
    objectLabel: CHANGE_OBJECT_LABELS[objectType] ?? (objectType || '项目'),
    title,
    timeText: eventTimeText(after, objectType),
    location,
    notes,
    beforeTitle: pickTitle(before),
    beforeTimeText: eventTimeText(before, objectType),
    beforeLocation: textOf(before.location),
  };
}

export function changeBelongsToTrip(change: ChangeSet, tripId: string): boolean {
  const items = Array.isArray(change.items) ? change.items : [];
  return items.some((item) => {
    const after = asRecord(item.after);
    const before = asRecord(item.before);
    return textOf(after.trip_id) === tripId || textOf(before.trip_id) === tripId;
  });
}

export function countItineraryItems(itinerary: Itinerary | null | undefined): {
  places: number;
  travelMinutes: number;
  distanceKm: number;
} {
  if (!itinerary) return { places: 0, travelMinutes: 0, distanceKm: 0 };
  let places = 0;
  let travelMinutes = 0;
  let distanceKm = 0;
  for (const day of itinerary.day_plans) {
    places += day.items.length;
    travelMinutes += Number(day.total_travel_minutes) || 0;
    distanceKm += Number(day.total_distance_km) || 0;
  }
  return { places, travelMinutes, distanceKm: Math.round(distanceKm * 10) / 10 };
}
