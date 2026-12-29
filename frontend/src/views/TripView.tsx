// 行程工作台（StayOrRun TripWorkspace 移植）：
// 行程列表 + 新建/编辑 brief + 规划中轮询/SSE + 逐日时间线 + 天气/路线/警告 + 候选地点
// + 对话调整 + 撤销/恢复版本 + 加入日历（pending change_set 确认）+ 导出 ics/html/md + 可选高德地图。
// 仅使用 frontend/src/trip/** 与共享 lib/events（可选 SSE 进度），不修改共享壳文件。
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import '../trip/trip.css';
import { subscribeEvents } from '../lib/events';
import { MarkdownText } from '../trip/MarkdownText';
import { TripBriefForm, type TripBriefSubmitPayload } from '../trip/TripBriefForm';
import { TripBriefSummary } from '../trip/TripBriefSummary';
import { TripChangeCard } from '../trip/TripChangeCard';
import { TripIcon, travelModeIcon } from '../trip/TripIcons';
import { TripItineraryView } from '../trip/TripItineraryView';
import { TripVersionHistory } from '../trip/TripVersionHistory';
import {
  applyTripToCalendar,
  archiveTrip,
  chatTrip,
  confirmChange,
  createTrip,
  exportTrip,
  getAmapStatus,
  getTripDetail,
  getTripThreadMessages,
  listChanges,
  listTrips,
  rejectChange,
  restoreTrip,
  retryTripPlan,
  tripErrorMessage,
  undoChange,
  undoTrip,
  updateTrip,
  type TripExportFormat,
} from '../trip/trip-api';
import {
  asRecord,
  changeBelongsToTrip,
  describeOperation,
  formatDateTime,
  getTripBrief,
  getTripDays,
  getTripTitle,
  isAbortError,
  paceLabel,
  textOf,
  travelModeLabel,
  tripDateSummary,
  tripStatusMeta,
} from '../trip/trip-utils';
import type {
  ChangeSet,
  Trip,
  TripChatMessage,
  TripDetail,
  TripMutationResponse,
  TripThreadMessage,
  TripVersion,
} from '../trip/trip-types';

const QUICK_ACTIONS: { label: string; text: string }[] = [
  { label: '雨天改室内', text: '下雨了，下午换室内' },
  { label: '步行≤5km', text: '每天步行不超过 5 公里' },
  { label: '均衡节奏', text: '改成均衡节奏' },
  { label: '重新规划', text: '重新规划' },
];

const LIST_FILTERS: { key: 'active' | 'all' | 'archived'; label: string }[] = [
  { key: 'active', label: '进行中' },
  { key: 'all', label: '全部' },
  { key: 'archived', label: '归档' },
];

let chatSeq = 0;
function newChatId(prefix: string): string {
  chatSeq += 1;
  return prefix + '-' + Date.now().toString(36) + '-' + chatSeq;
}

function mergeChanges(existing: ChangeSet[], incoming: ChangeSet[]): ChangeSet[] {
  const map = new Map<string, ChangeSet>();
  for (const change of existing) map.set(change.id, change);
  for (const change of incoming) {
    const previous = map.get(change.id);
    if (previous) {
      map.set(change.id, {
        ...previous,
        ...change,
        items: change.items && change.items.length > 0 ? change.items : previous.items,
      });
    } else {
      map.set(change.id, change);
    }
  }
  return Array.from(map.values());
}

function orderChanges(changes: ChangeSet[]): ChangeSet[] {
  const rank = (change: ChangeSet): number => {
    const status = change.status || 'pending';
    if (status === 'pending') return 0;
    if (status === 'applied') return 1;
    return 2;
  };
  return [...changes].sort((a, b) => rank(a) - rank(b));
}

function seedChatFromVersions(tripId: string, versions: TripVersion[]): TripChatMessage[] {
  const sorted = [...versions].sort((a, b) => a.version - b.version);
  const messages: TripChatMessage[] = [];
  for (const version of sorted) {
    const message = textOf(version.message);
    if (message) {
      messages.push({ id: 'seed-' + tripId + '-' + version.version + '-u', role: 'user', text: message });
    }
    const reply =
      textOf(version.reply_md) || (version.version === 1 ? '已生成第 1 版行程草稿。' : '已生成第 ' + version.version + ' 版行程。');
    messages.push({
      id: 'seed-' + tripId + '-' + version.version + '-a',
      role: 'assistant',
      text: reply,
      version: version.version,
    });
  }
  return messages;
}

function mapThreadMessages(tripId: string, raw: TripThreadMessage[]): TripChatMessage[] {
  const messages: TripChatMessage[] = [];
  raw.forEach((entry, index) => {
    if (entry.role !== 'user' && entry.role !== 'assistant') return;
    const text = textOf(entry.content_md) || textOf(entry.content);
    if (!text) return;
    messages.push({
      id: 'thread-' + tripId + '-' + (textOf(entry.id) || String(index)),
      role: entry.role,
      text,
    });
  });
  return messages;
}

function filterDuplicateNotes(reply: string, notes: string[]): string[] {
  const seen = new Set<string>();
  return notes.filter((note) => {
    const text = note.trim();
    if (!text || seen.has(text) || reply.includes(text)) return false;
    seen.add(text);
    return true;
  });
}

interface AgentEventView {
  id: string;
  kind: string;
  text: string;
}

function normalizeAgentEvent(data: Record<string, unknown>, seq: number): AgentEventView | null {
  const nested = asRecord(data.event);
  const rec: Record<string, unknown> = { ...nested, ...data };
  const kind = textOf(rec.type) || textOf(rec.event_type) || textOf(rec.kind) || 'event';
  if (kind === 'trip_plan_started' || kind === 'trip_version_ready' || kind === 'trip_plan_failed') return null;
  const tool = textOf(rec.tool_name) || textOf(rec.name) || textOf(rec.tool);
  const summary =
    textOf(rec.summary) ||
    textOf(rec.message) ||
    textOf(rec.content) ||
    textOf(rec.label) ||
    textOf(rec.text) ||
    textOf(rec.event);
  let text = summary;
  if (!text && tool) text = '调用工具：' + tool;
  if (!text && kind === 'model_turn') text = '模型判断（第 ' + String(rec.turn ?? '?') + ' 轮）';
  if (!text && kind === 'model_turn_complete') text = '模型完成一轮判断';
  if (!text && kind === 'tool_result') text = '工具执行完成';
  if (!text) return null;
  return {
    id: 'evt-' + Date.now().toString(36) + '-' + seq,
    kind,
    text: text.length > 170 ? text.slice(0, 170) + '…' : text,
  };
}

interface TripViewProps {
  // 与共享 NotifyFn（tone?: ToastTone）结构兼容；同时兼容契约里的 (text, tone?: string)。
  notify?: (text: string, tone?: 'info' | 'success' | 'error') => void;
}

export function TripView({ notify }: TripViewProps) {
  const toast = useCallback(
    (text: string, tone: 'info' | 'success' | 'error' = 'info') => {
      notify?.(text, tone);
    },
    [notify],
  );

  const [trips, setTrips] = useState<Trip[]>([]);
  const [listLoading, setListLoading] = useState(true);
  const [listRefreshing, setListRefreshing] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [listFilter, setListFilter] = useState<'active' | 'all' | 'archived'>('active');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  const [detail, setDetail] = useState<TripDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [amap, setAmap] = useState<{ configured: boolean | null; jsKey: string | null }>({
    configured: null,
    jsKey: null,
  });
  const [formMode, setFormMode] = useState<'create' | 'edit' | null>(null);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [actionBusy, setActionBusy] = useState<string | null>(null);
  const [changes, setChanges] = useState<ChangeSet[]>([]);
  const [changeBusyId, setChangeBusyId] = useState<string | null>(null);
  const [changeErrors, setChangeErrors] = useState<Record<string, string>>({});
  const [latestChangeId, setLatestChangeId] = useState<string | null>(null);
  const [chatByTrip, setChatByTrip] = useState<Record<string, TripChatMessage[]>>({});
  const [chatBusy, setChatBusy] = useState(false);
  const [chatText, setChatText] = useState('');
  const [agentEvents, setAgentEvents] = useState<AgentEventView[]>([]);
  const [agentProgress, setAgentProgress] = useState('');
  const [planError, setPlanError] = useState<string | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [sseConnected, setSseConnected] = useState(false);
  const [activeDay, setActiveDay] = useState(1);

  const detailSeqRef = useRef(0);
  const actionSeqRef = useRef(0);
  const eventSeqRef = useRef(0);
  const chatBusyRef = useRef(false);
  const threadHydratedRef = useRef<string | null>(null);
  const chatDirtyRef = useRef<Set<string>>(new Set());
  const chatScrollRef = useRef<HTMLDivElement | null>(null);
  const mainScrollRef = useRef<HTMLDivElement | null>(null);
  const exportMenuRef = useRef<HTMLDetailsElement | null>(null);
  const moreMenuRef = useRef<HTMLDetailsElement | null>(null);
  const prevStatusRef = useRef<string | null>(null);
  const statusRef = useRef<string | null>(null);
  const threadIdRef = useRef<string | null>(null);

  const currentTrip = detail && detail.trip.id === selectedId ? detail.trip : null;
  const itinerary = detail && detail.trip.id === selectedId ? detail.itinerary : null;
  const tripStatus = currentTrip?.status ?? null;
  const isPlanning = tripStatus === 'planning';
  const brief = getTripBrief(currentTrip);
  const currentVersion = itinerary?.version ?? currentTrip?.current_version ?? 0;
  const canUndo = currentVersion > 1;
  const hasDayItems = Boolean(itinerary && itinerary.day_plans.some((plan) => plan.items.length > 0));
  const canApply = hasDayItems && tripStatus !== 'archived' && !isPlanning;
  const canExport = hasDayItems && !isPlanning;
  const canEdit = Boolean(currentTrip) && tripStatus !== 'archived' && !isPlanning;
  const canArchive = Boolean(currentTrip) && tripStatus !== 'archived' && !isPlanning;
  const busy = actionBusy !== null || chatBusy;
  statusRef.current = tripStatus;
  threadIdRef.current = detail?.thread_id ?? null;

  const destination = textOf(brief.destination) || textOf(currentTrip?.destination);
  const departure = textOf(brief.departure_city) || textOf(currentTrip?.departure_city);
  const dateSummary = currentTrip ? tripDateSummary(currentTrip, brief) : '';
  const daysCount = currentTrip ? getTripDays(currentTrip, brief) : 0;
  const pace = itinerary?.pace || brief.pace || 'balanced';
  const mode = itinerary?.travel_mode || brief.travel_mode || 'walking';
  const statusMeta = tripStatusMeta(tripStatus);

  const chatMessages = selectedId ? chatByTrip[selectedId] ?? [] : [];
  const lastMessage = chatMessages.length > 0 ? chatMessages[chatMessages.length - 1] : null;
  const lastMessagePending = Boolean(lastMessage?.pending);

  let chatDisabledReason: string | null = null;
  if (currentTrip) {
    if (chatBusy) chatDisabledReason = '正在处理上一次调整，请稍候…';
    else if (isPlanning) chatDisabledReason = '正在规划中，完成后可继续对话调整。';
    else if (tripStatus === 'archived') chatDisabledReason = '行程已归档，不能再对话调整。';
    else if (!itinerary && tripStatus !== 'needs_places') {
      chatDisabledReason = '尚未生成行程草稿：请先点上方「重试规划 / 开始规划」生成草稿。';
    }
  }
  const canChat = Boolean(currentTrip) && chatDisabledReason === null;
  const chatPlaceholder = chatBusy
    ? '正在处理上一次调整…'
    : isPlanning
      ? '规划中，完成后可以继续调整…'
      : tripStatus === 'archived'
        ? '已归档的行程不可对话'
        : itinerary
          ? '描述想调整的内容，例如：第二天太满，下午换成室内…（Enter 发送）'
          : tripStatus === 'needs_places'
            ? '告诉助理想去的地点，例如：宽窄巷子、人民公园、春熙路附近的酒店…'
            : '先重试规划生成草稿，再描述调整要求…';

  const visibleTrips = useMemo(() => {
    return trips.filter((trip) => {
      if (listFilter === 'all') return true;
      if (listFilter === 'archived') return trip.status === 'archived';
      return trip.status !== 'archived';
    });
  }, [trips, listFilter]);

  const orderedChanges = useMemo(() => orderChanges(changes), [changes]);

  /* ------------------------------ 数据加载 ------------------------------ */

  const loadDetail = useCallback(async (id: string, opts: { silent?: boolean } = {}) => {
    detailSeqRef.current += 1;
    const seq = detailSeqRef.current;
    if (!opts.silent) {
      setDetailLoading(true);
      setDetailError(null);
    }
    try {
      const data = await getTripDetail(id);
      if (detailSeqRef.current !== seq || selectedIdRef.current !== id) return;
      setDetail(data);
      setDetailError(null);
      setDetailLoading(false);
      setPollError(null);
    } catch (error) {
      if (detailSeqRef.current !== seq || selectedIdRef.current !== id) return;
      if (isAbortError(error)) return;
      if (!opts.silent) {
        setDetailError(tripErrorMessage(error));
        setDetailLoading(false);
      }
    }
  }, []);

  const refreshTrips = useCallback(async (): Promise<Trip[] | null> => {
    try {
      const list = await listTrips();
      setTrips(list);
      setListError(null);
      return list;
    } catch (error) {
      if (!isAbortError(error)) setListError(tripErrorMessage(error));
      return null;
    }
  }, []);

  const selectTrip = useCallback(
    (id: string) => {
      if (selectedIdRef.current === id) return;
      actionSeqRef.current += 1;
      selectedIdRef.current = id;
      setSelectedId(id);
      setDetail(null);
      setDetailError(null);
      setDetailLoading(true);
      setActiveDay(1);
      setAgentEvents([]);
      setAgentProgress('');
      setPlanError(null);
      setPollError(null);
      setChatText('');
      setChanges([]);
      setChangeErrors({});
      setChangeBusyId(null);
      setLatestChangeId(null);
      setArchiveOpen(false);
      setFormMode(null);
      setActionBusy(null);
      prevStatusRef.current = null;
      void loadDetail(id);
    },
    [loadDetail],
  );

  /* ------------------------------ 初始加载 ------------------------------ */

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setListLoading(true);
      try {
        const list = await listTrips();
        if (cancelled) return;
        setTrips(list);
        setListError(null);
        if (!selectedIdRef.current) {
          const first = list.find((trip) => trip.status !== 'archived') ?? list[0];
          if (first) selectTrip(first.id);
        }
      } catch (error) {
        if (cancelled || isAbortError(error)) return;
        setListError(tripErrorMessage(error));
      } finally {
        if (!cancelled) setListLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selectTrip]);

  useEffect(() => {
    let cancelled = false;
    getAmapStatus()
      .then((status) => {
        if (!cancelled) setAmap({ configured: status.configured, jsKey: status.js_key ?? null });
      })
      .catch(() => {
        // 地图/状态接口不可用时静默：不阻塞行程，按「未知」处理（不显示误导性的未配置横幅）。
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // 读取该行程相关的 pending change_set（用于刷新后仍能确认/拒绝「加入日历」）。
  useEffect(() => {
    if (!selectedId) return;
    let cancelled = false;
    listChanges({ status: 'pending', limit: 100 })
      .then((list) => {
        if (cancelled || selectedIdRef.current !== selectedId) return;
        const relevant = list.filter((change) => changeBelongsToTrip(change, selectedId));
        if (relevant.length === 0) return;
        setChanges((previous) => {
          const map = new Map(previous.map((change) => [change.id, change]));
          for (const change of relevant) {
            if (!map.has(change.id)) map.set(change.id, change);
          }
          return Array.from(map.values());
        });
      })
      .catch(() => {
        // /api/changes 暂不可用时忽略；不影响行程主体。
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId]);

  // 可选：从 agent thread 读取历史对话；不可用时回退到版本记录。
  useEffect(() => {
    if (!selectedId || !detail || detail.trip.id !== selectedId) return;
    if (threadHydratedRef.current === selectedId || chatDirtyRef.current.has(selectedId)) return;
    const tripId = selectedId;
    let cancelled = false;
    const seed = seedChatFromVersions(tripId, detail.versions);
    const applyMessages = (messages: TripChatMessage[]) => {
      if (cancelled || chatDirtyRef.current.has(tripId)) return;
      threadHydratedRef.current = tripId;
      setChatByTrip((previous) => {
        if (previous[tripId] && previous[tripId].length > 0) return previous;
        return { ...previous, [tripId]: messages };
      });
    };
    if (!detail.thread_id) {
      applyMessages(seed);
      return;
    }
    getTripThreadMessages(detail.thread_id)
      .then((raw) => {
        if (cancelled) return;
        const mapped = raw ? mapThreadMessages(tripId, raw) : [];
        applyMessages(mapped.length > 0 ? mapped : seed);
      })
      .catch(() => {
        applyMessages(seed);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedId, detail]);

  /* ------------------------------ 规划中轮询（1.5s） ------------------------------ */

  useEffect(() => {
    if (!selectedId || !isPlanning) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      if (cancelled) return;
      const id = selectedIdRef.current;
      if (!id || id !== selectedId) return;
      void (async () => {
        try {
          const data = await getTripDetail(id);
          if (cancelled || selectedIdRef.current !== id) return;
          setDetail(data);
          setPollError(null);
          if (data.trip.status !== 'planning') {
            setAgentProgress('');
            void refreshTrips();
          }
        } catch (error) {
          if (cancelled || isAbortError(error)) return;
          setPollError(tripErrorMessage(error));
        }
      })();
    }, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [selectedId, isPlanning, refreshTrips]);

  // 规划状态迁移：刷新列表；保留 agentEvents 供失败场景参考。
  useEffect(() => {
    const previous = prevStatusRef.current;
    prevStatusRef.current = tripStatus;
    if (previous === 'planning' && tripStatus && tripStatus !== 'planning') {
      setAgentProgress('');
      if (tripStatus === 'planned') setPlanError(null);
      void refreshTrips();
    }
  }, [tripStatus, refreshTrips]);

  // 当前天不在新版本的 day_plans 中时回退到第一天。
  useEffect(() => {
    const plans = itinerary?.day_plans ?? [];
    if (plans.length === 0) return;
    if (!plans.some((plan) => plan.day === activeDay)) {
      setActiveDay(plans[0].day);
    }
  }, [itinerary, activeDay]);

  // 可选 SSE：实时显示 trip_agent_event / agent_progress；断线时轮询仍兜底。
  useEffect(() => {
    if (!selectedId) {
      setSseConnected(false);
      return;
    }
    const handle = subscribeEvents({
      onEvent: (event) => {
        const data = asRecord(event.data);
        if (event.type === 'agent_progress') {
          const eventThreadId = textOf(data.thread_id);
          const eventTripId = textOf(data.trip_id);
          const forCurrentTrip =
            (eventTripId && eventTripId === selectedIdRef.current) ||
            (eventThreadId && threadIdRef.current && eventThreadId === threadIdRef.current);
          if (forCurrentTrip) {
            const label = textOf(data.label) || textOf(data.message) || textOf(data.summary);
            if (label) setAgentProgress(label);
          }
          return;
        }
        const tripId = textOf(data.trip_id);
        if (!tripId || tripId !== selectedIdRef.current) return;
        if (event.type === 'trip_plan_started') {
          setAgentEvents([]);
          setAgentProgress('');
          setPlanError(null);
          setDetail((previous) =>
            previous && previous.trip.id === tripId
              ? { ...previous, trip: { ...previous.trip, status: 'planning' } }
              : previous,
          );
          return;
        }
        if (event.type === 'trip_agent_event') {
          eventSeqRef.current += 1;
          const normalized = normalizeAgentEvent(data, eventSeqRef.current);
          if (normalized) setAgentEvents((previous) => [...previous.slice(-11), normalized]);
          return;
        }
        if (event.type === 'trip_version_ready') {
          const wasPlanning = statusRef.current === 'planning';
          void loadDetail(tripId, { silent: true });
          void refreshTrips();
          if (wasPlanning) toast('行程草稿已生成', 'success');
          return;
        }
        if (event.type === 'trip_plan_failed') {
          const status = textOf(data.status);
          const errorText = textOf(data.error) || textOf(data.message) || '规划失败';
          void loadDetail(tripId, { silent: true });
          void refreshTrips();
          if (status === 'needs_places') {
            // needs_places 是缺候选地点的降级态，不是异常失败；页面有专门的引导卡。
            setPlanError(null);
            toast('还没找到候选地点：可在对话里补充想去的地点，或配置后重试规划', 'info');
          } else {
            setPlanError(errorText);
            toast('规划失败：' + errorText, 'error');
          }
          return;
        }
        if (event.type === 'trip_archived') {
          void loadDetail(tripId, { silent: true });
          void refreshTrips();
        }
      },
      onStateChange: (state) => {
        setSseConnected(state === 'connected');
      },
    });
    return () => {
      handle.close();
      setSseConnected(false);
    };
  }, [selectedId, loadDetail, refreshTrips, toast]);

  // 点击菜单外关闭 <details> 菜单。
  useEffect(() => {
    const handleClick = (event: MouseEvent) => {
      const target = event.target instanceof Node ? event.target : null;
      if (!target) return;
      for (const ref of [exportMenuRef, moreMenuRef]) {
        const menu = ref.current;
        if (menu && menu.open && !menu.contains(target)) menu.open = false;
      }
    };
    document.addEventListener('mousedown', handleClick);
    return () => document.removeEventListener('mousedown', handleClick);
  }, []);

  // 归档确认弹层：Esc 关闭。
  useEffect(() => {
    if (!archiveOpen) return;
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && actionBusy !== 'archive') setArchiveOpen(false);
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [archiveOpen, actionBusy]);

  // 聊天区自动滚到底部。
  useEffect(() => {
    const element = chatScrollRef.current;
    if (!element) return;
    element.scrollTop = element.scrollHeight;
  }, [selectedId, chatMessages.length, lastMessage?.id, lastMessagePending, agentProgress]);

  /* ------------------------------ 小工具 ------------------------------ */

  const startAction = (label: string): number => {
    actionSeqRef.current += 1;
    setActionBusy(label);
    return actionSeqRef.current;
  };
  const finishAction = (seq: number) => {
    if (actionSeqRef.current === seq) setActionBusy(null);
  };
  const clearChangeError = (id: string) => {
    setChangeErrors((previous) => {
      if (!(id in previous)) return previous;
      const next = { ...previous };
      delete next[id];
      return next;
    });
  };
  const appendChatMessage = (tripId: string, message: TripChatMessage) => {
    chatDirtyRef.current.add(tripId);
    setChatByTrip((previous) => ({
      ...previous,
      [tripId]: [...(previous[tripId] ?? []), message],
    }));
  };
  const replaceChatMessage = (tripId: string, messageId: string, replacement: TripChatMessage) => {
    setChatByTrip((previous) => {
      const list = previous[tripId] ?? [];
      return {
        ...previous,
        [tripId]: list.map((item) => (item.id === messageId ? replacement : item)),
      };
    });
  };
  const applyMutationToDetail = (
    tripId: string,
    response: TripMutationResponse,
    userMessage?: string,
  ) => {
    setDetail((previous) => {
      if (!previous || previous.trip.id !== tripId) return previous;
      const nextVersion =
        typeof response.version === 'number' && Number.isFinite(response.version) && response.version > 0
          ? response.version
          : null;
      const mergedTrip: Trip = { ...previous.trip, ...(response.trip ?? {}) };
      if (nextVersion !== null) mergedTrip.current_version = nextVersion;
      let versions = previous.versions;
      if (nextVersion !== null && !versions.some((version) => version.version === nextVersion)) {
        versions = [
          {
            version: nextVersion,
            created_at: Math.floor(Date.now() / 1000),
            message: userMessage ?? '',
            reply_md: response.reply ?? '',
          },
          ...versions,
        ];
      }
      return {
        ...previous,
        trip: mergedTrip,
        itinerary: response.itinerary !== undefined ? response.itinerary : previous.itinerary,
        versions,
        thread_id: response.thread_id ?? previous.thread_id,
      };
    });
  };

  /* ------------------------------ 对话 / 版本操作 ------------------------------ */

  async function handleSendChat(rawText?: string) {
    const tripId = selectedIdRef.current;
    const text = (rawText ?? chatText).trim();
    if (!tripId || !text || chatBusyRef.current) return;
    chatBusyRef.current = true;
    chatDirtyRef.current.add(tripId);
    const pendingId = newChatId('a');
    setChatByTrip((previous) => ({
      ...previous,
      [tripId]: [
        ...(previous[tripId] ?? []),
        { id: newChatId('u'), role: 'user', text },
        { id: pendingId, role: 'assistant', text: '正在处理你的调整…', pending: true },
      ],
    }));
    setChatText('');
    setAgentProgress('');
    setChatBusy(true);
    const sameTrip = () => selectedIdRef.current === tripId;
    try {
      const response = await chatTrip(tripId, text);
      const rawNotes =
        response.notes && response.notes.length > 0
          ? response.notes
          : (response.operations ?? []).map((operation) => describeOperation(operation));
      const replyText = (response.reply || '').trim() || (rawNotes.length > 0 ? rawNotes.join('；') : '已完成调整。');
      const notes = filterDuplicateNotes(replyText, rawNotes);
      replaceChatMessage(tripId, pendingId, {
        id: pendingId,
        role: 'assistant',
        text: replyText,
        notes,
        operations: response.operations,
        changeSets: response.change_sets,
        version: response.version ?? response.itinerary?.version ?? null,
      });
      if (!sameTrip()) return;
      applyMutationToDetail(tripId, response, text);
      if (response.change_sets && response.change_sets.length > 0) {
        setChanges((previous) => mergeChanges(previous, response.change_sets ?? []));
      }
      void loadDetail(tripId, { silent: true });
      void refreshTrips();
    } catch (error) {
      const message = tripErrorMessage(error);
      replaceChatMessage(tripId, pendingId, {
        id: pendingId,
        role: 'assistant',
        text: '调整失败：' + message,
        error: true,
      });
      if (sameTrip()) {
        setChatText((current) => (current ? current : text));
        toast('对话调整失败：' + message, 'error');
        void refreshTrips();
      }
    } finally {
      chatBusyRef.current = false;
      setChatBusy(false);
      if (sameTrip()) setAgentProgress('');
    }
  }

  async function handleUndo() {
    const tripId = selectedIdRef.current;
    if (!tripId || actionBusy !== null || chatBusyRef.current || !canUndo) return;
    const seq = startAction('undo');
    try {
      const response = await undoTrip(tripId);
      const nextVersion = response.version ?? response.itinerary?.version ?? null;
      const reply =
        (response.reply || '').trim() ||
        (nextVersion ? '已撤销上一次调整，当前为 v' + nextVersion + '。' : '已撤销上一次调整。');
      chatDirtyRef.current.add(tripId);
      appendChatMessage(tripId, {
        id: newChatId('a'),
        role: 'assistant',
        text: reply,
        notes: filterDuplicateNotes(reply, response.notes ?? []),
        version: nextVersion,
      });
      applyMutationToDetail(tripId, response, '撤销上一次调整');
      if (selectedIdRef.current === tripId) {
        void loadDetail(tripId, { silent: true });
        void refreshTrips();
        toast('已撤销上一次调整', 'success');
      }
    } catch (error) {
      const message = tripErrorMessage(error);
      if (selectedIdRef.current === tripId) {
        chatDirtyRef.current.add(tripId);
        appendChatMessage(tripId, {
          id: newChatId('a'),
          role: 'assistant',
          text: '撤销失败：' + message,
          error: true,
        });
        toast('撤销失败：' + message, 'error');
      }
    } finally {
      finishAction(seq);
    }
  }

  async function handleRestore(version: number) {
    const tripId = selectedIdRef.current;
    if (!tripId || actionBusy !== null || chatBusyRef.current) return;
    const seq = startAction('restore:' + version);
    try {
      const response = await restoreTrip(tripId, version);
      const nextVersion = response.version ?? response.itinerary?.version ?? null;
      const reply =
        (response.reply || '').trim() ||
        '已恢复到 v' + version + ' 的安排' + (nextVersion ? '，并保存为 v' + nextVersion : '') + '。';
      chatDirtyRef.current.add(tripId);
      appendChatMessage(tripId, {
        id: newChatId('a'),
        role: 'assistant',
        text: reply,
        notes: filterDuplicateNotes(reply, response.notes ?? []),
        version: nextVersion,
      });
      applyMutationToDetail(tripId, response, '恢复到 v' + version);
      if (selectedIdRef.current === tripId) {
        void loadDetail(tripId, { silent: true });
        void refreshTrips();
        toast('已恢复 v' + version + ' 的安排', 'success');
      }
    } catch (error) {
      const message = tripErrorMessage(error);
      if (selectedIdRef.current === tripId) {
        chatDirtyRef.current.add(tripId);
        appendChatMessage(tripId, {
          id: newChatId('a'),
          role: 'assistant',
          text: '恢复 v' + version + ' 失败：' + message,
          error: true,
        });
        toast('恢复版本失败：' + message, 'error');
      }
    } finally {
      finishAction(seq);
    }
  }

  /* ------------------------------ 加入日历 / change_set ------------------------------ */

  async function handleApplyCalendar() {
    const tripId = selectedIdRef.current;
    if (!tripId || actionBusy !== null || chatBusyRef.current || !canApply) return;
    const seq = startAction('apply');
    try {
      const change = await applyTripToCalendar(tripId, currentVersion > 0 ? { version: currentVersion } : {});
      if (selectedIdRef.current !== tripId) return;
      // 后端在「日历已与当前版本一致」时返回 {id: null, status: 'applied', items: []} 的虚拟 no-op 变更单。
      if (!change.id) {
        toast(textOf(change.summary_md) || '日历中已存在一致的事件，无需变更', 'info');
        void loadDetail(tripId, { silent: true });
        void refreshTrips();
        return;
      }
      setChanges((previous) => mergeChanges([change], previous));
      setLatestChangeId(change.id);
      clearChangeError(change.id);
      if (textOf(change.status) === 'pending' || !change.status) {
        toast('已生成待确认的日历变更，请在「日历变更」中确认写入', 'info');
      } else {
        const summary = textOf(change.summary_md);
        toast(summary.length > 110 ? summary.slice(0, 110) + '…' : summary || '日历中已是最新，无需变更', 'info');
      }
      void loadDetail(tripId, { silent: true });
      void refreshTrips();
      window.setTimeout(() => mainScrollRef.current?.scrollTo({ top: 0, behavior: 'smooth' }), 60);
    } catch (error) {
      if (selectedIdRef.current === tripId) toast('加入日历失败：' + tripErrorMessage(error), 'error');
    } finally {
      finishAction(seq);
    }
  }

  async function handleConfirmChange(id: string) {
    const tripId = selectedIdRef.current;
    if (!tripId || changeBusyId !== null) return;
    setChangeBusyId(id);
    clearChangeError(id);
    try {
      const updated = await confirmChange(id);
      if (selectedIdRef.current !== tripId) return;
      setChanges((previous) =>
        previous.map((change) =>
          change.id === id
            ? {
                ...change,
                ...updated,
                items: updated.items && updated.items.length > 0 ? updated.items : change.items,
              }
            : change,
        ),
      );
      setLatestChangeId(id);
      toast('已写入日历', 'success');
      void loadDetail(tripId, { silent: true });
      void refreshTrips();
    } catch (error) {
      const message = tripErrorMessage(error);
      if (selectedIdRef.current === tripId) {
        setChangeErrors((previous) => ({ ...previous, [id]: message }));
        toast('确认写入失败：' + message, 'error');
      }
    } finally {
      setChangeBusyId(null);
    }
  }

  async function handleRejectChange(id: string) {
    const tripId = selectedIdRef.current;
    if (!tripId || changeBusyId !== null) return;
    setChangeBusyId(id);
    clearChangeError(id);
    try {
      const updated = await rejectChange(id);
      if (selectedIdRef.current !== tripId) return;
      setChanges((previous) =>
        previous.map((change) =>
          change.id === id
            ? {
                ...change,
                ...updated,
                items: updated.items && updated.items.length > 0 ? updated.items : change.items,
              }
            : change,
        ),
      );
      setLatestChangeId(id);
      toast('已忽略此次日历变更，未写入日历', 'info');
    } catch (error) {
      const message = tripErrorMessage(error);
      if (selectedIdRef.current === tripId) {
        setChangeErrors((previous) => ({ ...previous, [id]: message }));
        toast('取消失败：' + message, 'error');
      }
    } finally {
      setChangeBusyId(null);
    }
  }

  async function handleUndoChange(id: string) {
    const tripId = selectedIdRef.current;
    if (!tripId || changeBusyId !== null) return;
    setChangeBusyId(id);
    clearChangeError(id);
    try {
      const updated = await undoChange(id);
      if (selectedIdRef.current !== tripId) return;
      setChanges((previous) =>
        previous.map((change) =>
          change.id === id
            ? {
                ...change,
                ...updated,
                items: updated.items && updated.items.length > 0 ? updated.items : change.items,
              }
            : change,
        ),
      );
      setLatestChangeId(id);
      toast('已撤销此次加入的日历', 'success');
      void loadDetail(tripId, { silent: true });
      void refreshTrips();
    } catch (error) {
      const message = tripErrorMessage(error);
      if (selectedIdRef.current === tripId) {
        setChangeErrors((previous) => ({ ...previous, [id]: message }));
        toast('撤销失败：' + message, 'error');
      }
    } finally {
      setChangeBusyId(null);
    }
  }

  /* ------------------------------ 规划 / 归档 / 导出 / 表单 ------------------------------ */

  async function handleRetryPlan() {
    const tripId = selectedIdRef.current;
    if (!tripId || actionBusy !== null || chatBusyRef.current) return;
    const seq = startAction('retry');
    try {
      const response = await retryTripPlan(tripId);
      setPlanError(null);
      setAgentEvents([]);
      setAgentProgress('');
      setPollError(null);
      setDetail((previous) =>
        previous && previous.trip.id === tripId
          ? { ...previous, trip: { ...previous.trip, ...response.trip, status: 'planning' } }
          : previous,
      );
      setTrips((previous) =>
        previous.map((trip) =>
          trip.id === tripId ? { ...trip, ...response.trip, status: 'planning' } : trip,
        ),
      );
      if (selectedIdRef.current === tripId) toast('已开始规划，状态会自动刷新', 'info');
    } catch (error) {
      if (selectedIdRef.current === tripId) toast('启动规划失败：' + tripErrorMessage(error), 'error');
    } finally {
      finishAction(seq);
    }
  }

  async function handleArchive() {
    const tripId = selectedIdRef.current;
    if (!tripId || actionBusy !== null) return;
    const seq = startAction('archive');
    try {
      const archived = await archiveTrip(tripId);
      setTrips((previous) => previous.map((trip) => (trip.id === tripId ? { ...trip, ...archived } : trip)));
      setDetail((previous) =>
        previous && previous.trip.id === tripId
          ? { ...previous, trip: { ...previous.trip, ...archived } }
          : previous,
      );
      setArchiveOpen(false);
      setListFilter((previous) => (previous === 'active' ? 'all' : previous));
      if (selectedIdRef.current === tripId) toast('行程已归档，版本与对话均已保留', 'success');
      void refreshTrips();
    } catch (error) {
      if (selectedIdRef.current === tripId) toast('归档失败：' + tripErrorMessage(error), 'error');
    } finally {
      finishAction(seq);
    }
  }

  async function handleExport(format: TripExportFormat) {
    const tripId = selectedIdRef.current;
    if (!tripId || actionBusy !== null) return;
    const seq = startAction('export:' + format);
    try {
      const filename = await exportTrip(tripId, format);
      if (exportMenuRef.current) exportMenuRef.current.open = false;
      if (selectedIdRef.current === tripId) toast('已导出：' + filename, 'success');
    } catch (error) {
      if (selectedIdRef.current === tripId) toast('导出失败：' + tripErrorMessage(error), 'error');
    } finally {
      finishAction(seq);
    }
  }

  async function handleFormSubmit(payload: TripBriefSubmitPayload) {
    if (formMode === 'create') {
      const response = await createTrip({
        title: payload.title || undefined,
        brief: payload.brief,
        auto_start: payload.auto_start,
      });
      const newTrip = response.trip;
      setFormMode(null);
      setTrips((previous) => [newTrip, ...previous.filter((trip) => trip.id !== newTrip.id)]);
      setListFilter((previous) => (previous === 'archived' ? 'all' : previous));
      selectTrip(newTrip.id);
      toast(payload.auto_start ? '行程已创建，正在后台规划…' : '行程草稿已创建', 'success');
      return;
    }
    const tripId = selectedIdRef.current;
    if (!tripId) throw new Error('当前没有选中的行程');
    // 后端不允许空标题；编辑时留空表示保留当前标题（仅提交 brief）。
    const patch: { title?: string; brief: TripBriefSubmitPayload['brief'] } = { brief: payload.brief };
    if (payload.title.trim()) patch.title = payload.title.trim();
    const updated = await updateTrip(tripId, patch);
    setFormMode(null);
    setDetail((previous) =>
      previous && previous.trip.id === tripId ? { ...previous, trip: { ...previous.trip, ...updated } } : previous,
    );
    setTrips((previous) => previous.map((trip) => (trip.id === tripId ? { ...trip, ...updated } : trip)));
    toast('行程需求已保存', 'success');
    void loadDetail(tripId, { silent: true });
    void refreshTrips();
  }

  function reloadList() {
    setListRefreshing(true);
    void refreshTrips().finally(() => setListRefreshing(false));
  }

  /* ------------------------------ 渲染 ------------------------------ */

  const welcomeMode = trips.length === 0 && !selectedId && !listError;

  return (
    <div className="trip-root">
      {/* 手机端面板开关（纯 CSS checkbox）：默认只看逐日行程，其余内容按需展开 */}
      <input type="checkbox" id="trip-mobile-list-toggle" className="trip-mobile-toggle-input" aria-hidden="true" />
      <input type="checkbox" id="trip-mobile-details-toggle" className="trip-mobile-toggle-input" aria-hidden="true" />
      <input type="checkbox" id="trip-mobile-chat-toggle" className="trip-mobile-toggle-input" aria-hidden="true" />
      {selectedId ? (
        <div className="trip-mobile-toolbar" role="group" aria-label="手机端行程面板">
          <label htmlFor="trip-mobile-list-toggle" className="trip-mobile-toggle-btn">行程列表</label>
          <label htmlFor="trip-mobile-details-toggle" className="trip-mobile-toggle-btn">完整详情</label>
          <label
            htmlFor="trip-mobile-chat-toggle"
            className="trip-mobile-toggle-btn"
            onClick={() => {
              window.setTimeout(() => {
                const box = document.getElementById('trip-mobile-chat-toggle') as HTMLInputElement | null;
                if (box?.checked) document.querySelector('.trip-chat')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
              }, 80);
            }}
          >
            对话调整
          </label>
        </div>
      ) : null}
      <div className={welcomeMode ? 'trip-shell is-welcome' : selectedId ? 'trip-shell has-selection' : 'trip-shell'}>
        <aside className="trip-panel trip-side" aria-label="行程列表">
          <div className="trip-side-head">
            <div>
              <span className="trip-eyebrow">TRIP STUDIO</span>
              <h2 className="trip-panel-title">
                <TripIcon name="compass" size={17} />
                行程
              </h2>
            </div>
            <div className="trip-side-head-actions">
              <button
                type="button"
                className="trip-icon-btn trip-icon-btn-ghost"
                title="刷新行程列表"
                aria-label="刷新行程列表"
                disabled={listRefreshing}
                onClick={reloadList}
              >
                <TripIcon name="refresh" size={16} className={listRefreshing ? 'trip-spin' : undefined} />
              </button>
              <button type="button" className="trip-btn trip-btn-primary trip-btn-sm" onClick={() => setFormMode('create')}>
                <TripIcon name="plus" size={14} />
                新建行程
              </button>
            </div>
          </div>
          <div className="trip-filter" role="tablist" aria-label="行程筛选">
            {LIST_FILTERS.map((item) => (
              <button
                type="button"
                role="tab"
                key={item.key}
                aria-selected={listFilter === item.key}
                className={listFilter === item.key ? 'trip-filter-btn is-active' : 'trip-filter-btn'}
                onClick={() => setListFilter(item.key)}
              >
                {item.label}
              </button>
            ))}
          </div>
          <div className="trip-side-scroll">
            {listError && trips.length > 0 && (
              <div className="trip-list-note" role="status">
                <TripIcon name="alert" size={12} />
                <span>{listError}</span>
              </div>
            )}
            {listLoading && trips.length === 0 ? (
              <div className="trip-list-skeleton" aria-hidden="true">
                {[0, 1, 2].map((index) => (
                  <div className="trip-skeleton-card" key={index}>
                    <span />
                    <span />
                    <span />
                  </div>
                ))}
              </div>
            ) : visibleTrips.length === 0 ? (
              <div className="trip-list-empty">
                <TripIcon name="map-pin" size={22} />
                <strong>
                  {listError && trips.length === 0
                    ? '行程列表加载失败'
                    : listFilter === 'archived'
                      ? '还没有归档的行程'
                      : '还没有行程'}
                </strong>
                <p>
                  {listError && trips.length === 0
                    ? listError
                    : listFilter === 'archived'
                      ? '归档后的行程会保留在这里。'
                      : '点击「新建行程」，或让助理帮你建一个。'}
                </p>
                {listError && trips.length === 0 ? (
                  <button type="button" className="trip-btn trip-btn-soft trip-btn-sm" onClick={reloadList}>
                    <TripIcon name="refresh" size={13} />
                    重试加载
                  </button>
                ) : (
                  <button type="button" className="trip-btn trip-btn-soft trip-btn-sm" onClick={() => setFormMode('create')}>
                    <TripIcon name="plus" size={13} />
                    新建行程
                  </button>
                )}
              </div>
            ) : (
              <ul className="trip-list">
                {visibleTrips.map((trip) => {
                  const meta = tripStatusMeta(trip.status);
                  const active = selectedId === trip.id;
                  const tripBrief = getTripBrief(trip);
                  const tripDestination = textOf(tripBrief.destination) || textOf(trip.destination);
                  const tripDays = getTripDays(trip, tripBrief);
                  const tripDate = tripDateSummary(trip, tripBrief);
                  const updated = formatDateTime(trip.updated_at);
                  return (
                    <li key={trip.id}>
                      <button
                        type="button"
                        className={active ? 'trip-list-card is-active' : 'trip-list-card'}
                        onClick={() => selectTrip(trip.id)}
                        aria-current={active ? 'true' : undefined}
                      >
                        <span className="trip-list-top">
                          <strong className="trip-list-title">{getTripTitle(trip)}</strong>
                          <span className={'trip-status trip-status-sm trip-status-' + meta.tone}>{meta.label}</span>
                        </span>
                        <span className="trip-list-meta">
                          {tripDestination ? tripDestination : '未填写目的地'}
                          {tripDays > 0 ? ' · ' + tripDays + ' 天' : ''}
                          {tripDate ? ' · ' + tripDate : ''}
                        </span>
                        <span className="trip-list-meta">
                          {trip.current_version ? '当前 v' + trip.current_version : '暂无版本'}
                          {trip.applied_version ? ' · 已加入日历 v' + trip.applied_version : ''}
                        </span>
                        <span className="trip-list-foot">
                          <TripIcon name="clock" size={11} />
                          {updated === '—' ? '时间未知' : updated}
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
          <div className="trip-side-foot">
            <span className={'trip-amap-state' + (amap.configured === true ? ' is-on' : '')}>
              <span className="trip-dot" aria-hidden="true" />
              {amap.configured === null
                ? '高德状态未知'
                : amap.configured
                  ? '高德已连接 · 路线/天气可用'
                  : '高德未配置 · 估算模式'}
            </span>
            <span className="trip-side-foot-note">数据存于本机</span>
          </div>
        </aside>

        <main className="trip-panel trip-main" aria-label="行程工作台">
          {!selectedId ? (
            <div className="trip-main-scroll" ref={mainScrollRef}>
              <div className="trip-welcome">
                <span className="trip-welcome-icon">
                  <TripIcon name="compass" size={30} />
                </span>
                <span className="trip-welcome-eyebrow">TRIP STUDIO</span>
                <h1>{listLoading ? '正在加载行程…' : '把下一趟旅行交给 WhimNote'}</h1>
                <p>
                  {listLoading
                    ? '请稍候。'
                    : '填入目的地、日期和偏好，行程助理会结合高德的真实地点、路线与天气生成逐日草稿；之后可以一路对话调整、撤销或恢复版本、加入日历、导出。'}
                </p>
                {!listLoading && (
                  <>
                    <div className="trip-welcome-actions">
                      <button type="button" className="trip-btn trip-btn-primary trip-welcome-cta" onClick={() => setFormMode('create')}>
                        <TripIcon name="plus" size={16} />
                        新建行程
                      </button>
                      <span className="trip-welcome-hint">也可以对顶部「助理」说：这个周末带爸妈去成都</span>
                    </div>
                    <ul className="trip-welcome-points">
                      <li>
                        <TripIcon name="map-pin" size={17} />
                        <div>
                          <strong>真实地点</strong>
                          <span>高德搜索景点与餐厅，带地址、坐标和人均参考</span>
                        </div>
                      </li>
                      <li>
                        <TripIcon name="route" size={17} />
                        <div>
                          <strong>每日路线</strong>
                          <span>按节奏、步行上限与天气排顺序，少走回头路</span>
                        </div>
                      </li>
                      <li>
                        <TripIcon name="sparkle" size={17} />
                        <div>
                          <strong>随时调整</strong>
                          <span>对话改行程，每次调整存新版本，可撤销、可加入日历</span>
                        </div>
                      </li>
                    </ul>
                  </>
                )}
              </div>
            </div>
          ) : currentTrip && detail ? (
            <>
              <header className="trip-head">
                <div className="trip-head-main">
                  <div className="trip-head-title-row">
                    <h1 className="trip-title">{getTripTitle(currentTrip)}</h1>
                    <span className={'trip-status trip-status-' + statusMeta.tone}>
                      {isPlanning ? (
                        <span className="trip-spinner trip-spinner-xs" aria-hidden="true" />
                      ) : (
                        <span className="trip-status-dot" aria-hidden="true" />
                      )}
                      {statusMeta.label}
                    </span>
                    {currentVersion > 0 && <span className="trip-chip">当前 v{currentVersion}</span>}
                    {(currentTrip.applied_version ?? 0) > 0 && (
                      <span className="trip-chip trip-chip-ok">
                        <TripIcon name="calendar" size={12} />
                        已加入日历 v{currentTrip.applied_version}
                      </span>
                    )}
                  </div>
                  <div className="trip-head-meta">
                    {destination && (
                      <span>
                        <TripIcon name="map-pin" size={13} />
                        {destination}
                        {departure ? ' · 从 ' + departure + ' 出发' : ''}
                      </span>
                    )}
                    {dateSummary && (
                      <span>
                        <TripIcon name="calendar" size={13} />
                        {dateSummary}
                      </span>
                    )}
                    {daysCount > 0 && (
                      <span>
                        <TripIcon name="clock" size={13} />
                        {daysCount} 天
                      </span>
                    )}
                    <span>
                      <TripIcon name={travelModeIcon(mode)} size={13} />
                      {paceLabel(pace)} · {travelModeLabel(mode)}
                    </span>
                  </div>
                </div>
                <div className="trip-head-actions">
                  <button
                    type="button"
                    className="trip-btn trip-btn-ghost trip-btn-sm"
                    onClick={() => setFormMode('edit')}
                    disabled={!canEdit || actionBusy !== null}
                    title={canEdit ? '编辑行程需求 brief' : isPlanning ? '规划中暂不可编辑' : '已归档行程不可编辑'}
                  >
                    <TripIcon name="edit" size={14} />
                    编辑
                  </button>
                  <button
                    type="button"
                    className="trip-btn trip-btn-ghost trip-btn-sm"
                    onClick={() => void handleUndo()}
                    disabled={!canUndo || busy || isPlanning}
                    title={canUndo ? '撤销上一次调整（保存为新版本）' : '暂无可撤销的版本'}
                  >
                    {actionBusy === 'undo' ? (
                      <span className="trip-spinner trip-spinner-xs" aria-hidden="true" />
                    ) : (
                      <TripIcon name="undo" size={14} />
                    )}
                    撤销
                  </button>
                  <button
                    type="button"
                    className="trip-btn trip-btn-primary trip-btn-sm"
                    onClick={() => void handleApplyCalendar()}
                    disabled={!canApply || busy}
                    title={canApply ? '把当前版本转为待确认的日历变更' : '有可用的逐日安排后才能加入日历'}
                  >
                    {actionBusy === 'apply' ? (
                      <span className="trip-spinner trip-spinner-xs" aria-hidden="true" />
                    ) : (
                      <TripIcon name="calendar" size={14} />
                    )}
                    加入日历
                  </button>
                  <details className="trip-menu" ref={exportMenuRef}>
                    <summary
                      className={canExport ? 'trip-btn trip-btn-ghost trip-btn-sm' : 'trip-btn trip-btn-ghost trip-btn-sm is-disabled'}
                      aria-label="导出行程"
                      aria-disabled={canExport ? undefined : true}
                      onClick={(event) => {
                        if (!canExport) {
                          event.preventDefault();
                          toast('生成可用的逐日安排后才能导出', 'info');
                        }
                      }}
                    >
                      <TripIcon name="download" size={14} />
                      导出
                      <TripIcon name="chevron-down" size={12} />
                    </summary>
                    <div className="trip-menu-pop" role="menu">
                      <button
                        type="button"
                        role="menuitem"
                        disabled={actionBusy !== null || !canExport}
                        onClick={() => void handleExport('ics')}
                      >
                        <TripIcon name="calendar" size={14} />
                        <span>
                          <strong>ICS 日历</strong>
                          <small>逐日安排，可导入日历软件</small>
                        </span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        disabled={actionBusy !== null || !canExport}
                        onClick={() => void handleExport('html')}
                      >
                        <TripIcon name="file" size={14} />
                        <span>
                          <strong>HTML 网页</strong>
                          <small>自包含、适合手机查看与打印</small>
                        </span>
                      </button>
                      <button
                        type="button"
                        role="menuitem"
                        disabled={actionBusy !== null || !canExport}
                        onClick={() => void handleExport('md')}
                      >
                        <TripIcon name="note" size={14} />
                        <span>
                          <strong>Markdown</strong>
                          <small>纯文本，便于粘贴与存档</small>
                        </span>
                      </button>
                    </div>
                  </details>
                  <details className="trip-menu" ref={moreMenuRef}>
                    <summary className="trip-btn trip-btn-ghost trip-btn-sm" aria-label="更多操作">
                      更多
                      <TripIcon name="chevron-down" size={12} />
                    </summary>
                    <div className="trip-menu-pop" role="menu">
                      <button
                        type="button"
                        role="menuitem"
                        onClick={() => {
                          if (moreMenuRef.current) moreMenuRef.current.open = false;
                          void loadDetail(currentTrip.id, { silent: true });
                          void refreshTrips();
                        }}
                      >
                        <TripIcon name="refresh" size={14} />
                        <span>
                          <strong>刷新行程</strong>
                          <small>重新读取状态与版本</small>
                        </span>
                      </button>
                      {canArchive && (
                        <button
                          type="button"
                          role="menuitem"
                          className="trip-menu-danger"
                          onClick={() => {
                            if (moreMenuRef.current) moreMenuRef.current.open = false;
                            setArchiveOpen(true);
                          }}
                        >
                          <TripIcon name="archive" size={14} />
                          <span>
                            <strong>归档行程</strong>
                            <small>保留版本与对话，不再出现在进行中</small>
                          </span>
                        </button>
                      )}
                      {tripStatus === 'archived' && <span className="trip-menu-note">行程已归档，只读保留</span>}
                    </div>
                  </details>
                  <button
                    type="button"
                    className="trip-icon-btn trip-icon-btn-ghost"
                    title="刷新当前行程"
                    aria-label="刷新当前行程"
                    onClick={() => {
                      void loadDetail(currentTrip.id, { silent: true });
                      void refreshTrips();
                    }}
                    disabled={detailLoading}
                  >
                    <TripIcon name="refresh" size={16} className={detailLoading ? 'trip-spin' : undefined} />
                  </button>
                </div>
              </header>

              <div className="trip-main-scroll" ref={mainScrollRef}>
                {tripStatus === 'archived' && (
                  <div className="trip-banner trip-banner-muted">
                    <TripIcon name="archive" size={17} />
                    <div>
                      <strong>行程已归档</strong>
                      <span>已归档的行程只读保留：仍可查看逐日安排、版本、导出与日历变更，但不能继续规划或对话调整。</span>
                    </div>
                  </div>
                )}
                {amap.configured === false && tripStatus !== 'archived' && (
                  <div className="trip-banner trip-banner-warn">
                    <TripIcon name="alert" size={17} />
                    <div>
                      <strong>高德未配置：路线/耗时为估算，暂无地点搜索与实时天气</strong>
                      <span>
                        仍可用表单/对话调整行程；配置 AMAP_WEB_SERVICE_KEY 并重启后端后重试规划，可获得更准确的地点与路线。地图未配置时仅显示地点列表。
                      </span>
                    </div>
                  </div>
                )}
                {pollError && isPlanning && (
                  <div className="trip-banner trip-banner-warn">
                    <TripIcon name="alert" size={17} />
                    <div>
                      <strong>状态刷新暂时失败，仍在自动重试</strong>
                      <span>{pollError}</span>
                    </div>
                  </div>
                )}

                {isPlanning && (
                  <section className="trip-planning" aria-live="polite" aria-busy="true">
                    <div className="trip-planning-head">
                      <span className="trip-spinner trip-spinner-lg" aria-hidden="true" />
                      <div>
                        <h2>正在规划行程…</h2>
                        <p>
                          后台任务正在检索地点、估算路线与天气并生成逐日草稿；通常需要十几秒到一分钟。状态每 1.5 秒自动刷新，完成后这里会自动出现草稿。
                        </p>
                      </div>
                      <span
                        className={'trip-sse' + (sseConnected ? ' is-on' : '')}
                        title={sseConnected ? '实时进度已连接' : '实时进度未连接，状态仍会自动刷新'}
                      >
                        {sseConnected ? '实时进度已连接' : '自动刷新中'}
                      </span>
                    </div>
                    {agentEvents.length > 0 ? (
                      <ol className="trip-trace">
                        {agentEvents.map((event) => (
                          <li key={event.id}>
                            <TripIcon
                              name={event.kind === 'tool_call' ? 'sparkle' : event.kind === 'model_turn' ? 'bot' : 'chevron-right'}
                              size={13}
                            />
                            <span>{event.text}</span>
                          </li>
                        ))}
                      </ol>
                    ) : (
                      <p className="trip-planning-hint">
                        等待助理返回进度… 若长时间没有变化，可点右上角刷新，或用「更多 → 刷新行程」后重试规划。
                      </p>
                    )}
                  </section>
                )}

                {tripStatus === 'failed' && (
                  <section className="trip-state-card trip-state-danger">
                    <span className="trip-state-icon">
                      <TripIcon name="alert" size={22} />
                    </span>
                    <div className="trip-state-copy">
                      <strong>本次规划失败</strong>
                      <p>
                        {planError || '助理或高德调用失败，没有生成新版本。已有版本与候选地点均已保留，可稍后重试。'}
                      </p>
                    </div>
                    <button
                      type="button"
                      className="trip-btn trip-btn-primary trip-btn-sm"
                      onClick={() => void handleRetryPlan()}
                      disabled={actionBusy !== null || chatBusy}
                    >
                      {actionBusy === 'retry' ? (
                        <span className="trip-spinner trip-spinner-xs" aria-hidden="true" />
                      ) : (
                        <TripIcon name="refresh" size={14} />
                      )}
                      重试规划
                    </button>
                  </section>
                )}

                {tripStatus === 'needs_places' && (
                  <section className="trip-state-card trip-state-warn">
                    <span className="trip-state-icon">
                      <TripIcon name="map-pin" size={22} />
                    </span>
                    <div className="trip-state-copy">
                      <strong>还没找到候选地点</strong>
                      <p>
                        行程需求已保存，但当前没有可用于规划的候选地点（未配置高德/模型，或检索没有结果）。你可以在下方对话里描述想去的地方，或配置后点「重试规划」。不会编造地点或坐标。
                      </p>
                    </div>
                    <button
                      type="button"
                      className="trip-btn trip-btn-primary trip-btn-sm"
                      onClick={() => void handleRetryPlan()}
                      disabled={actionBusy !== null || chatBusy}
                    >
                      {actionBusy === 'retry' ? (
                        <span className="trip-spinner trip-spinner-xs" aria-hidden="true" />
                      ) : (
                        <TripIcon name="refresh" size={14} />
                      )}
                      重试规划
                    </button>
                  </section>
                )}

                {tripStatus === 'draft' && !itinerary && (
                  <section className="trip-state-card trip-state-info">
                    <span className="trip-state-icon">
                      <TripIcon name="flag" size={22} />
                    </span>
                    <div className="trip-state-copy">
                      <strong>草稿已保存，尚未开始规划</strong>
                      <p>确认 brief 后点「开始规划」，助理会在后台生成逐日草稿；规划中可离开页面，稍后回来查看。</p>
                    </div>
                    <button
                      type="button"
                      className="trip-btn trip-btn-primary trip-btn-sm"
                      onClick={() => void handleRetryPlan()}
                      disabled={actionBusy !== null || chatBusy}
                    >
                      {actionBusy === 'retry' ? (
                        <span className="trip-spinner trip-spinner-xs" aria-hidden="true" />
                      ) : (
                        <TripIcon name="sparkle" size={14} />
                      )}
                      开始规划
                    </button>
                  </section>
                )}

                {!isPlanning &&
                  tripStatus !== 'failed' &&
                  tripStatus !== 'needs_places' &&
                  tripStatus !== 'draft' &&
                  tripStatus !== 'archived' &&
                  !itinerary && (
                    <div className="trip-inline-empty">
                      <TripIcon name="route" size={20} />
                      <div>
                        <strong>还没有逐日草稿</strong>
                        <p>可点右上角刷新，或稍后重试规划。</p>
                      </div>
                    </div>
                  )}

                {orderedChanges.length > 0 && (
                  <section className="trip-changes" aria-label="日历变更">
                    <div className="trip-changes-head">
                      <div>
                        <span className="trip-eyebrow">CALENDAR</span>
                        <h2 className="trip-section-title trip-section-title-sm">
                          <TripIcon name="calendar" size={15} />
                          日历变更
                        </h2>
                      </div>
                      <span className="trip-hint">「加入日历」先生成待确认变更；确认后才写入日历，可再撤销。</span>
                    </div>
                    <div className="trip-changes-list">
                      {orderedChanges.map((change) => (
                        <TripChangeCard
                          key={change.id}
                          change={change}
                          busy={changeBusyId === change.id}
                          error={changeErrors[change.id] ?? null}
                          highlight={latestChangeId === change.id}
                          onConfirm={(id) => void handleConfirmChange(id)}
                          onReject={(id) => void handleRejectChange(id)}
                          onUndo={(id) => void handleUndoChange(id)}
                        />
                      ))}
                    </div>
                  </section>
                )}

                <TripBriefSummary
                  trip={currentTrip}
                  onEdit={canEdit ? () => setFormMode('edit') : undefined}
                  editDisabled={busy || isPlanning}
                />

                {itinerary && (
                  <TripItineraryView
                    itinerary={itinerary}
                    brief={brief}
                    amap={amap}
                    activeDay={activeDay}
                    onActiveDay={setActiveDay}
                  />
                )}

                {itinerary && (
                  <TripVersionHistory
                    versions={detail.versions}
                    currentVersion={currentVersion}
                    restoringVersion={
                      actionBusy && actionBusy.indexOf('restore:') === 0
                        ? Number(actionBusy.slice('restore:'.length))
                        : null
                    }
                    disabled={busy || isPlanning}
                    onRestore={(version) => void handleRestore(version)}
                  />
                )}
              </div>
            </>
          ) : detailError ? (
            <div className="trip-main-scroll">
              <div className="trip-state-card trip-state-danger">
                <span className="trip-state-icon">
                  <TripIcon name="alert" size={22} />
                </span>
                <div className="trip-state-copy">
                  <strong>行程加载失败</strong>
                  <p>{detailError}</p>
                </div>
                <button
                  type="button"
                  className="trip-btn trip-btn-soft trip-btn-sm"
                  onClick={() => selectedId && void loadDetail(selectedId)}
                >
                  <TripIcon name="refresh" size={14} />
                  重试
                </button>
              </div>
            </div>
          ) : (
            <div className="trip-main-scroll">
              <div className="trip-loading-block">
                <span className="trip-spinner trip-spinner-lg" aria-hidden="true" />
                <span>正在加载行程…</span>
              </div>
            </div>
          )}
        </main>

        <aside className="trip-panel trip-chat" aria-label="对话调整">
          <div className="trip-chat-head">
            <div>
              <span className="trip-eyebrow">ADJUST</span>
              <h2 className="trip-panel-title">
                <TripIcon name="bot" size={17} />
                对话调整
              </h2>
            </div>
            {selectedId && currentVersion > 0 && <span className="trip-chip">v{currentVersion}</span>}
          </div>
          {!selectedId ? (
            <div className="trip-chat-empty">
              <span className="trip-chat-intro-icon">
                <TripIcon name="bot" size={22} />
              </span>
              <strong>选中行程后开始对话</strong>
              <p>可以在这里让助理调整已生成的行程：移除/移动/锁定地点、雨天改室内、调整步行上限与节奏，每次调整会生成新版本。</p>
            </div>
          ) : (
            <>
              <div className="trip-chat-scroll" ref={chatScrollRef}>
                {chatMessages.length === 0 ? (
                  <div className="trip-chat-intro">
                    <span className="trip-chat-intro-icon">
                      <TripIcon name="sparkle" size={18} />
                    </span>
                    <strong>{isPlanning ? '行程正在规划中…' : itinerary ? '说说你想怎么调整' : '说说你想去的地方'}</strong>
                    <p>
                      {isPlanning
                        ? '规划完成后，可在这里继续调整地点、节奏与时间。'
                        : '例如：「下雨了，下午换室内」「每天步行不超过 5 公里」「把某个地点移到第三天」「锁定某个景点」。调整会生成新版本，可撤销/恢复。'}
                    </p>
                    {amap.configured === false && <small>高德未配置时，部分调整会退化为规则与估算。</small>}
                  </div>
                ) : (
                  chatMessages.map((message) => {
                    const pending = Boolean(message.pending);
                    const pendingText = pending && agentProgress ? agentProgress : message.text;
                    return (
                      <div
                        className={'trip-chat-msg trip-chat-' + message.role + (message.error ? ' is-error' : '')}
                        key={message.id}
                      >
                        {message.role === 'assistant' && (
                          <span className="trip-chat-avatar">
                            <TripIcon name="bot" size={14} />
                          </span>
                        )}
                        <div className="trip-chat-bubble">
                          {pending ? (
                            <div className="trip-chat-pending">
                              <span className="trip-spinner trip-spinner-xs" aria-hidden="true" />
                              {pendingText}
                            </div>
                          ) : (
                            <MarkdownText text={message.text} />
                          )}
                          {!pending && message.notes && message.notes.length > 0 && (
                            <ul className="trip-chat-notes">
                              {message.notes.map((note, index) => (
                                <li key={index}>{note}</li>
                              ))}
                            </ul>
                          )}
                          {!pending && typeof message.version === 'number' && message.version > 0 && (
                            <span className="trip-chat-version">
                              <TripIcon name="flag" size={11} />
                              版本 v{message.version}
                            </span>
                          )}
                          {!pending && message.changeSets && message.changeSets.length > 0 && (
                            <div className="trip-chat-changes">
                              {message.changeSets.map((change) => (
                                <TripChangeCard
                                  key={change.id}
                                  change={change}
                                  busy={changeBusyId === change.id}
                                  error={changeErrors[change.id] ?? null}
                                  onConfirm={(id) => void handleConfirmChange(id)}
                                  onReject={(id) => void handleRejectChange(id)}
                                  onUndo={(id) => void handleUndoChange(id)}
                                />
                              ))}
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  })
                )}
              </div>

              {itinerary && (
                <div className="trip-quick-actions" aria-label="快捷调整">
                  {QUICK_ACTIONS.map((action) => (
                    <button
                      type="button"
                      key={action.text}
                      className="trip-quick"
                      title={action.text}
                      onClick={() => void handleSendChat(action.text)}
                      disabled={!canChat || !itinerary}
                    >
                      {action.label}
                      <TripIcon name="chevron-right" size={12} />
                    </button>
                  ))}
                </div>
              )}

              {chatDisabledReason && (
                <div className="trip-chat-hint" role="status">
                  <TripIcon name="info" size={13} />
                  <span>{chatDisabledReason}</span>
                </div>
              )}

              <form
                className="trip-chat-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  void handleSendChat();
                }}
              >
                <textarea
                  className="trip-chat-input"
                  value={chatText}
                  onChange={(event) => setChatText(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      void handleSendChat();
                    }
                  }}
                  placeholder={chatPlaceholder}
                  rows={3}
                  disabled={!canChat}
                  aria-label="输入行程调整要求"
                />
                <button
                  type="submit"
                  className="trip-btn trip-btn-primary trip-chat-send"
                  disabled={!canChat || !chatText.trim()}
                  title="发送调整（Enter）"
                >
                  {chatBusy ? (
                    <span className="trip-spinner trip-spinner-sm" aria-hidden="true" />
                  ) : (
                    <TripIcon name="send" size={15} />
                  )}
                  发送
                </button>
              </form>
              <div className="trip-chat-foot">Enter 发送 · Shift+Enter 换行 · 调整会生成新版本，可撤销/恢复</div>
            </>
          )}
        </aside>
      </div>

      {formMode && (
        <TripBriefForm
          key={formMode + ':' + (formMode === 'edit' ? selectedId ?? '' : 'new')}
          mode={formMode}
          trip={formMode === 'edit' ? currentTrip : null}
          onClose={() => setFormMode(null)}
          onSubmit={handleFormSubmit}
        />
      )}

      {archiveOpen && currentTrip && (
        <div
          className="trip-modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget && actionBusy !== 'archive') setArchiveOpen(false);
          }}
        >
          <section className="trip-modal trip-modal-sm" role="alertdialog" aria-modal="true" aria-label="归档行程">
            <header className="trip-modal-head">
              <div className="trip-modal-head-copy">
                <span className="trip-eyebrow">ARCHIVE</span>
                <h2 className="trip-modal-title">归档「{getTripTitle(currentTrip)}」？</h2>
                <p className="trip-modal-desc">
                  归档会保留全部版本与对话记录，但不能再规划或对话调整，也不会出现在「进行中」。可在「归档」筛选中查看。
                </p>
              </div>
            </header>
            <footer className="trip-modal-foot">
              <button
                type="button"
                className="trip-btn trip-btn-ghost"
                onClick={() => setArchiveOpen(false)}
                disabled={actionBusy === 'archive'}
              >
                取消
              </button>
              <button
                type="button"
                className="trip-btn trip-btn-danger"
                onClick={() => void handleArchive()}
                disabled={actionBusy === 'archive'}
              >
                {actionBusy === 'archive' ? (
                  <span className="trip-spinner trip-spinner-sm" aria-hidden="true" />
                ) : (
                  <TripIcon name="archive" size={14} />
                )}
                确认归档
              </button>
            </footer>
          </section>
        </div>
      )}
    </div>
  );
}
