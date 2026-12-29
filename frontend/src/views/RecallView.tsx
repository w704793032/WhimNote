// 回忆：带引用搜索 / 长期记忆管理 / 每日简报与周回顾。
import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage } from '../api';
import type {
  EventStreamState,
  MemoryItem,
  NotifyFn,
  RecallPayload,
  RecallResult,
  SearchStats,
} from '../types';
import { useServerEvent } from '../components/appBus';
import { useAutoReload } from '../components/useAutoReload';
import { SimpleMarkdown } from '../components/SimpleMarkdown';
import { Icon } from '../components/Icon';
import { Modal, Spinner } from '../components/common';
import {
  V06Chip,
  V06Empty,
  V06Error,
  V06Loading,
  V06Notice,
  V06PageHead,
  V06Tabs,
  type V06TabItem,
} from '../components/v06';
import { dateKeyFullLabel, friendlyDateTime, todayDateKey } from './date';
import { docTypeLabel, memoryKindLabel } from './lifeLabels';

type RecallTab = 'search' | 'memory' | 'review';

const RECALL_TABS: V06TabItem<RecallTab>[] = [
  { key: 'search', label: '搜索', title: '带引用的回忆搜索' },
  { key: 'memory', label: '记忆', title: '长期记忆管理' },
  { key: 'review', label: '回顾', title: '每日简报与周回顾' },
];

const ALL_DOC_TYPES = ['message', 'summary', 'memory', 'agent', 'trip'];
const SEARCH_EXAMPLES = ['上次答应老王什么？', '我之前说过关于报价的想法', '我对什么忌口？'];

function normalizeRecall(raw: RecallResult | null | undefined, fallbackQuery: string): RecallResult {
  const record = raw && typeof raw === 'object' ? raw : {};
  const citations = Array.isArray(record.citations)
    ? record.citations.filter((item) => Boolean(item && typeof item === 'object'))
    : [];
  return {
    query: typeof record.query === 'string' ? record.query : fallbackQuery,
    answer: typeof record.answer === 'string' ? record.answer : '',
    found: Boolean(record.found),
    citations,
    evidence_count: typeof record.evidence_count === 'number' ? record.evidence_count : citations.length,
  };
}

function formatDocs(docs: SearchStats['docs']): string {
  if (typeof docs === 'number') return `${docs} 篇文档`;
  if (docs && typeof docs === 'object') {
    const entries = Object.entries(docs).filter((entry) => typeof entry[1] === 'number');
    const total = entries.reduce((sum, entry) => sum + Number(entry[1] || 0), 0);
    if (entries.length === 0) return '0 篇文档';
    return `${total} 篇文档（${entries.map(([key, value]) => `${docTypeLabel(key)} ${value}`).join('、')}）`;
  }
  return '数量未知';
}

// ------------------------------ 搜索 ------------------------------

function SearchPanel() {
  const [query, setQuery] = useState('');
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [types, setTypes] = useState<string[]>(ALL_DOC_TYPES);
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [result, setResult] = useState<RecallResult | null>(null);
  const [searchedQuery, setSearchedQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [stats, setStats] = useState<SearchStats | null>(null);
  const [statsError, setStatsError] = useState<string | null>(null);
  const [statsNonce, setStatsNonce] = useState(0);
  const [rebuilding, setRebuilding] = useState(false);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const loaded = await api.getSearchStats();
        if (!cancelled) {
          setStats(loaded);
          setStatsError(null);
        }
      } catch (failure) {
        if (!cancelled) setStatsError(errorMessage(failure));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [statsNonce]);

  useServerEvent((event) => {
    if (event.type === 'search_index_updated') setStatsNonce((value) => value + 1);
  });

  const toggleType = (type: string) => {
    setTypes((previous) => (previous.includes(type) ? previous.filter((item) => item !== type) : [...previous, type]));
  };

  const runSearch = async () => {
    if (loading) return;
    const q = query.trim();
    if (!q) {
      setError('请输入要回忆的问题或关键词。');
      return;
    }
    if (types.length === 0) {
      setError('至少选择一种来源类型（记录原文 / 纪要总结 / 长期记忆 / 助理对话 / 行程）。');
      return;
    }
    if (dateFrom && dateTo && dateFrom > dateTo) {
      setError('开始日期不能晚于结束日期。');
      return;
    }
    setLoading(true);
    setError(null);
    setResult(null);
    try {
      const payload: RecallPayload = { query: q };
      if (types.length < ALL_DOC_TYPES.length) payload.types = types;
      if (dateFrom) payload.date_from = dateFrom;
      if (dateTo) payload.date_to = dateTo;
      const response = await api.recall(payload);
      setResult(normalizeRecall(response, q));
      setSearchedQuery(q);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setLoading(false);
    }
  };

  const handleRebuild = async () => {
    if (rebuilding) return;
    setRebuilding(true);
    try {
      const response = await api.rebuildSearchIndex();
      const indexed = typeof response?.indexed === 'number' ? response.indexed : null;
      setStatsNonce((value) => value + 1);
      setStatsError(null);
      setError(null);
      if (indexed !== null) setStats({ docs: indexed });
    } catch (failure) {
      setStatsError(errorMessage(failure));
    } finally {
      setRebuilding(false);
    }
  };

  const citations = result?.citations ?? [];

  return (
    <section className="recall-panel" aria-label="回忆搜索">
      <form
        className="recall-search-form"
        onSubmit={(event) => {
          event.preventDefault();
          void runSearch();
        }}
      >
        <div className="recall-query-row">
          <span className="recall-query-icon" aria-hidden="true">
            <Icon name="search" size={17} />
          </span>
          <input
            className="input recall-query"
            value={query}
            autoFocus
            maxLength={500}
            placeholder="问一件你记过的事，例如：上次答应老王什么？"
            aria-label="回忆搜索问题"
            onChange={(event) => setQuery(event.target.value)}
            disabled={loading}
          />
          <button type="submit" className="btn btn-primary recall-submit" disabled={loading || !query.trim()}>
            {loading ? <Spinner size={14} /> : <Icon name="sparkle" size={14} />}
            {loading ? '回忆中…' : '回忆'}
          </button>
        </div>

        <div className="recall-examples">
          <span className="v06-hint">试试：</span>
          {SEARCH_EXAMPLES.map((example) => (
            <button
              type="button"
              key={example}
              className="recall-example"
              disabled={loading}
              onClick={() => setQuery(example)}
            >
              {example}
            </button>
          ))}
        </div>

        <button
          type="button"
          className="recall-filter-toggle"
          aria-expanded={filtersOpen}
          onClick={() => setFiltersOpen((value) => !value)}
        >
          {filtersOpen ? '收起筛选' : '筛选来源 / 日期'}
          <Icon name="chevron" size={12} className={filtersOpen ? 'recall-filter-chevron is-open' : 'recall-filter-chevron'} />
        </button>
        <div className={filtersOpen ? 'recall-filters is-open' : 'recall-filters'}>
          <div className="recall-type-row">
            <span className="recall-filter-label">来源</span>
            {ALL_DOC_TYPES.map((type) => {
              const active = types.includes(type);
              return (
                <button
                  type="button"
                  key={type}
                  className={active ? 'recall-type-chip is-active' : 'recall-type-chip'}
                  aria-pressed={active}
                  onClick={() => toggleType(type)}
                >
                  {docTypeLabel(type)}
                </button>
              );
            })}
          </div>
          <div className="recall-date-row">
            <span className="recall-filter-label">日期（可选）</span>
            <label className="recall-date-field">
              <span>从</span>
              <input
                type="date"
                className="input recall-date-input"
                value={dateFrom}
                aria-label="起始日期"
                onChange={(event) => setDateFrom(event.target.value)}
              />
            </label>
            <label className="recall-date-field">
              <span>到</span>
              <input
                type="date"
                className="input recall-date-input"
                value={dateTo}
                aria-label="结束日期"
                onChange={(event) => setDateTo(event.target.value)}
              />
            </label>
            {dateFrom || dateTo ? (
              <button
                type="button"
                className="v06-linkbtn"
                onClick={() => {
                  setDateFrom('');
                  setDateTo('');
                }}
              >
                清空日期
              </button>
            ) : null}
          </div>
        </div>
      </form>

      <div className="recall-index-bar">
        <span className="v06-hint">
          <Icon name="search" size={12} /> 统一检索索引：
          {statsError ? '状态暂不可用' : stats ? formatDocs(stats.docs) : '正在读取…'}
        </span>
        <button
          type="button"
          className="btn btn-ghost btn-sm"
          disabled={rebuilding}
          title="重新索引全部消息、纪要、记忆、助理用户消息与行程"
          onClick={() => void handleRebuild()}
        >
          {rebuilding ? <Spinner size={12} /> : <Icon name="refresh" size={12} />}
          重建索引
        </button>
        {statsError ? (
          <button type="button" className="v06-linkbtn" onClick={() => setStatsNonce((value) => value + 1)}>
            重试
          </button>
        ) : null}
      </div>

      {loading ? (
        <V06Loading label="正在检索并整理带引用的回答…" />
      ) : error ? (
        <V06Error message={error} onRetry={() => void runSearch()} />
      ) : result ? (
        <div className="recall-result" aria-live="polite">
          <article className="v06-card recall-answer-card">
            <div className="v06-card-head">
              <h2 className="v06-card-title">
                <Icon name="sparkle" size={15} />
                回答
              </h2>
              <div className="v06-card-head-actions">
                <V06Chip label={result.found ? '找到相关记录' : '没有找到相关记录'} tone={result.found ? 'ok' : 'warn'} />
                <span className="v06-card-meta">
                  “{searchedQuery}” · 证据 {result.evidence_count ?? citations.length} 条
                </span>
              </div>
            </div>
            <div className="v06-card-body">
              {result.answer ? (
                <SimpleMarkdown text={result.answer} />
              ) : (
                <p className="v06-muted">没有返回回答文本；可查看下方来源或换个关键词。</p>
              )}
              {!result.found ? (
                <p className="recall-nohit-hint v06-hint">
                  没有找到相关记录，不会凭空编造回答。可以换一个更具体的关键词，或放宽来源类型 / 日期范围再试。
                </p>
              ) : null}
            </div>
          </article>

          {citations.length > 0 ? (
            <section className="recall-citations" aria-label="来源引用">
              <div className="recall-citations-head">
                <h3>来源引用</h3>
                <span className="v06-card-count">{citations.length}</span>
                <span className="v06-hint">回答中的 [n] 对应下列来源</span>
              </div>
              <ol className="recall-citation-list">
                {citations.map((citation, index) => {
                  const num = typeof citation.index === 'number' ? citation.index : index + 1;
                  const refs = Array.isArray(citation.source_refs) ? citation.source_refs : [];
                  return (
                    <li className="recall-citation" key={`${num}-${citation.doc_id || index}`}>
                      <span className="recall-citation-index">[{num}]</span>
                      <div className="recall-citation-main">
                        <div className="recall-citation-head">
                          <V06Chip label={docTypeLabel(citation.doc_type)} tone="accent" />
                          <span className="recall-citation-title">{citation.title || '未命名来源'}</span>
                          {typeof citation.score === 'number' && Number.isFinite(citation.score) ? (
                            <span className="v06-card-meta">相关度 {citation.score.toFixed(2)}</span>
                          ) : null}
                        </div>
                        {citation.quote ? (
                          <blockquote className="recall-citation-quote">{citation.quote}</blockquote>
                        ) : null}
                        <div className="recall-citation-meta">
                          <span>文档 ID：{citation.doc_id || '—'}</span>
                          {refs.length > 0 ? <span>关联来源 {refs.length} 条</span> : null}
                        </div>
                      </div>
                    </li>
                  );
                })}
              </ol>
            </section>
          ) : null}
        </div>
      ) : (
        <V06Empty
          icon="search"
          title="问问你的记录"
          description="回忆会在消息原文、纪要总结、长期记忆、助理对话与行程里检索，给出带 [n] 引用的回答；找不到时会明确说没有找到，不编造。"
        />
      )}
    </section>
  );
}

// ------------------------------ 记忆 ------------------------------

interface MemoryFormValues {
  kind: string;
  subject: string;
  content: string;
}

interface MemoryFormModalProps {
  memory: MemoryItem | null;
  saving: boolean;
  error: string | null;
  onClose: () => void;
  onSubmit: (values: MemoryFormValues) => void;
}

function MemoryFormModal({ memory, saving, error, onClose, onSubmit }: MemoryFormModalProps) {
  const editing = memory !== null;
  const [kind, setKind] = useState(memory?.kind === 'preference' ? 'preference' : 'fact');
  const [subject, setSubject] = useState(memory?.subject ?? '');
  const [content, setContent] = useState(memory?.content ?? '');
  const [localError, setLocalError] = useState<string | null>(null);

  const handleSubmit = () => {
    if (saving) return;
    if (!content.trim()) {
      setLocalError('请用一句话写下要记住的内容。');
      return;
    }
    setLocalError(null);
    onSubmit({ kind, subject: subject.trim(), content: content.trim() });
  };

  return (
    <Modal
      title={editing ? '纠正记忆' : '新增记忆'}
      description={
        editing
          ? '修改内容会保留旧版本（标记为已被取代），生成一条新的有效记忆；旧值不会丢。'
          : '只记相对稳定的事实或偏好；一句话尽量能独立理解，例如「对花生过敏」「喜欢靠窗座位」。'
      }
      closable={!saving}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
            取消
          </button>
          <button type="button" className="btn btn-primary" onClick={handleSubmit} disabled={saving}>
            {saving ? <Spinner size={13} /> : <Icon name="check" size={14} />}
            {saving ? '保存中…' : editing ? '保存修改' : '记住这条'}
          </button>
        </>
      }
    >
      <form
        className="v06-form"
        onSubmit={(event) => {
          event.preventDefault();
          handleSubmit();
        }}
      >
        {localError || error ? <V06Notice tone="error">{localError || error}</V06Notice> : null}
        <div className="v06-form-grid">
          <div className="v06-field">
            <label className="field-label" htmlFor="recall-memory-kind">类型</label>
            <select
              id="recall-memory-kind"
              className="input select"
              value={kind}
              disabled={saving}
              onChange={(event) => setKind(event.target.value)}
            >
              <option value="fact">事实（人物 / 日期 / 背景）</option>
              <option value="preference">偏好（喜好 / 忌口 / 习惯）</option>
            </select>
          </div>
          <div className="v06-field">
            <label className="field-label" htmlFor="recall-memory-subject">主题 / 对象（可选）</label>
            <input
              id="recall-memory-subject"
              className="input"
              value={subject}
              maxLength={80}
              disabled={saving}
              placeholder="例如：妈妈 / 老王 / 项目 A"
              onChange={(event) => setSubject(event.target.value)}
            />
          </div>
        </div>
        <label className="field-label" htmlFor="recall-memory-content">内容 *</label>
        <textarea
          id="recall-memory-content"
          className="textarea"
          rows={3}
          maxLength={1000}
          autoFocus
          value={content}
          disabled={saving}
          placeholder="例如：对花生过敏；生日是 3 月 12 日"
          onChange={(event) => setContent(event.target.value)}
        />
        <p className="v06-hint">
          记忆可用「忘记」标记为已删除。助理和收件箱自动抽取的记忆通常带有来源；手动新增可不带来源。
        </p>
        <button type="submit" className="visually-hidden" tabIndex={-1} aria-hidden="true">保存</button>
      </form>
    </Modal>
  );
}

function MemoryPanel({ notify, eventState }: { notify: NotifyFn; eventState: EventStreamState }) {
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const [q, setQ] = useState('');
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<MemoryItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);

  const bump = useCallback(() => setNonce((value) => value + 1), []);
  useAutoReload(eventState, bump);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void (async () => {
      try {
        const response = await api.listMemories({ status: 'active' });
        if (cancelled) return;
        const list = Array.isArray(response?.memories) ? response.memories : [];
        setMemories(
          list
            .filter((item): item is MemoryItem => Boolean(item && typeof item === 'object' && typeof item.id === 'string'))
            .sort((a, b) => (b.updated_at ?? b.created_at ?? 0) - (a.updated_at ?? a.created_at ?? 0)),
        );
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

  const openNew = () => {
    setEditing(null);
    setFormError(null);
    setModalOpen(true);
  };

  const openEdit = (memory: MemoryItem) => {
    setEditing(memory);
    setFormError(null);
    setModalOpen(true);
  };

  const closeModal = () => {
    if (saving) return;
    setModalOpen(false);
    setEditing(null);
    setFormError(null);
  };

  const handleSave = async (values: MemoryFormValues) => {
    if (saving) return;
    setSaving(true);
    setFormError(null);
    try {
      if (editing) {
        await api.updateMemory(editing.id, { kind: values.kind, subject: values.subject, content: values.content });
        notify('已纠正记忆；旧内容保留为已被取代的历史版本。', 'success');
      } else {
        await api.createMemory({ kind: values.kind, subject: values.subject, content: values.content });
        notify('已记下这条长期记忆。', 'success');
      }
      setModalOpen(false);
      setEditing(null);
      bump();
    } catch (failure) {
      setFormError(errorMessage(failure));
    } finally {
      setSaving(false);
    }
  };

  const handleForget = async (memory: MemoryItem) => {
    if (busyId) return;
    if (!window.confirm(`忘记这条记忆？「${memory.content}」\n忘记后不再出现在回忆里（软删除）。`)) return;
    setBusyId(memory.id);
    try {
      await api.deleteMemory(memory.id);
      notify('已忘记这条记忆。', 'success');
      bump();
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setBusyId(null);
    }
  };

  const keyword = q.trim().toLowerCase();
  const visible = memories.filter((memory) => {
    if (!keyword) return true;
    return [memory.subject || '', memory.content || '', memoryKindLabel(memory.kind)]
      .join(' ')
      .toLowerCase()
      .includes(keyword);
  });
  const groups = new Map<string, MemoryItem[]>();
  for (const memory of visible) {
    const subject = (memory.subject || '').trim() || '未分组';
    const bucket = groups.get(subject);
    if (bucket) bucket.push(memory);
    else groups.set(subject, [memory]);
  }
  const groupList = Array.from(groups.entries()).sort((a, b) => {
    if (a[0] === '未分组') return 1;
    if (b[0] === '未分组') return -1;
    return a[0].localeCompare(b[0], 'zh-Hans-CN');
  });

  return (
    <section className="recall-panel" aria-label="长期记忆">
      <div className="memory-toolbar">
        <div className="memory-search">
          <Icon name="search" size={14} />
          <input
            className="input memory-search-input"
            value={q}
            placeholder="筛选记忆（主题 / 内容）"
            aria-label="筛选记忆"
            onChange={(event) => setQ(event.target.value)}
          />
        </div>
        <span className="v06-card-meta">
          有效记忆 {memories.length} 条{keyword ? ` · 匹配 ${visible.length} 条` : ''}
        </span>
        <button type="button" className="btn btn-primary btn-sm" onClick={openNew}>
          <Icon name="plus" size={14} />
          新增记忆
        </button>
      </div>
      <p className="v06-hint arr-hint">
        记忆是长期有效、可纠正的事实与偏好；修改内容会生成新版本并取代旧值，「忘记」会软删除。回忆回答和助理会优先使用这里的有效记忆。
      </p>

      {error && memories.length > 0 ? (
        <V06Notice tone="error" onClose={() => setError(null)}>
          <span>
            记忆加载失败：{error}{' '}
            <button type="button" className="v06-linkbtn" onClick={bump}>重试</button>
          </span>
        </V06Notice>
      ) : null}

      {loading && memories.length === 0 ? (
        <V06Loading label="正在加载记忆…" />
      ) : error && memories.length === 0 ? (
        <V06Error message={error} onRetry={bump} />
      ) : memories.length === 0 ? (
        <V06Empty
          icon="note"
          title="还没有长期记忆"
          description="把稳定的事实和偏好记下来（例如「对花生过敏」「喜欢靠窗座位」），以后回忆和助理都能用上。"
          action={
            <button type="button" className="btn btn-soft btn-sm" onClick={openNew}>
              <Icon name="plus" size={13} />
              新增记忆
            </button>
          }
        />
      ) : visible.length === 0 ? (
        <V06Empty
          compact
          icon="search"
          title="没有匹配的记忆"
          description="换个关键词试试，或清空筛选查看全部有效记忆。"
          action={
            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setQ('')}>
              清空筛选
            </button>
          }
        />
      ) : (
        <div className="memory-groups">
          {groupList.map(([subject, items]) => (
            <section className="memory-group" key={subject} aria-label={`${subject} 的记忆`}>
              <h3 className="memory-group-title">
                {subject}
                <span className="v06-card-count">{items.length}</span>
              </h3>
              <ul className="memory-list">
                {items.map((memory) => {
                  const refs = Array.isArray(memory.source_refs) ? memory.source_refs : [];
                  const busy = busyId === memory.id;
                  return (
                    <li className="memory-card" key={memory.id}>
                      <div className="memory-card-main">
                        <div className="memory-card-titleline">
                          <V06Chip
                            label={memoryKindLabel(memory.kind)}
                            tone={memory.kind === 'preference' ? 'accent' : 'info'}
                          />
                          <span className="memory-card-content">{memory.content}</span>
                        </div>
                        <div className="memory-card-meta">
                          <span>更新于 {friendlyDateTime(memory.updated_at ?? memory.created_at)}</span>
                          {memory.valid_from ? <span>生效 {friendlyDateTime(memory.valid_from)}</span> : null}
                          {memory.valid_until ? <span>至 {friendlyDateTime(memory.valid_until)}</span> : null}
                          {refs.length > 0 ? <span>来源 {refs.length} 条</span> : <span>手动记录</span>}
                        </div>
                      </div>
                      <div className="memory-card-actions">
                        {busy ? <Spinner size={13} /> : null}
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm"
                          disabled={busyId !== null}
                          onClick={() => openEdit(memory)}
                        >
                          <Icon name="edit" size={13} />
                          纠正
                        </button>
                        <button
                          type="button"
                          className="btn btn-ghost btn-sm arr-danger-btn"
                          disabled={busyId !== null}
                          onClick={() => void handleForget(memory)}
                        >
                          <Icon name="trash" size={13} />
                          忘记
                        </button>
                      </div>
                    </li>
                  );
                })}
              </ul>
            </section>
          ))}
        </div>
      )}

      {modalOpen ? (
        <MemoryFormModal
          key={editing ? editing.id : 'new-memory'}
          memory={editing}
          saving={saving}
          error={formError}
          onClose={closeModal}
          onSubmit={(values) => void handleSave(values)}
        />
      ) : null}
    </section>
  );
}

// ------------------------------ 回顾 ------------------------------

type ReviewKind = 'all' | 'daily' | 'weekly';

const REVIEW_TABS: V06TabItem<ReviewKind>[] = [
  { key: 'all', label: '全部' },
  { key: 'daily', label: '每日' },
  { key: 'weekly', label: '每周' },
];

function ReviewPanel({ notify, eventState }: { notify: NotifyFn; eventState: EventStreamState }) {
  const [kind, setKind] = useState<ReviewKind>('all');
  const [briefings, setBriefings] = useState<import('../types').Briefing[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const [generating, setGenerating] = useState<'daily' | 'weekly' | null>(null);
  const [generateError, setGenerateError] = useState<string | null>(null);

  const bump = useCallback(() => setNonce((value) => value + 1), []);
  useAutoReload(eventState, bump);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void (async () => {
      try {
        const response = await api.getBriefings(kind === 'all' ? undefined : kind, 30);
        if (cancelled) return;
        const list = Array.isArray(response?.briefings) ? response.briefings : [];
        setBriefings(list.filter((item) => Boolean(item && typeof item === 'object' && typeof item.id === 'string')));
      } catch (failure) {
        if (!cancelled) setError(errorMessage(failure));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [kind, nonce]);

  const changeKind = (next: ReviewKind) => {
    if (next === kind) return;
    setBriefings([]);
    setKind(next);
  };

  const generate = async (target: 'daily' | 'weekly') => {
    if (generating) return;
    setGenerating(target);
    setGenerateError(null);
    try {
      const payload = target === 'daily' ? { kind: 'daily', date: todayDateKey(), force: true } : { kind: 'weekly', force: true };
      await api.createBriefing(payload);
      notify(target === 'daily' ? '已生成今日简报。' : '已生成本周回顾。', 'success');
      bump();
    } catch (failure) {
      const message = errorMessage(failure);
      setGenerateError(message);
      notify(message, 'error');
    } finally {
      setGenerating(null);
    }
  };

  return (
    <section className="recall-panel" aria-label="回顾简报">
      <div className="arr-toolbar">
        <V06Tabs items={REVIEW_TABS} active={kind} onChange={changeKind} ariaLabel="回顾类型" />
        <div className="review-actions">
          <button
            type="button"
            className="btn btn-soft btn-sm"
            disabled={generating !== null}
            onClick={() => void generate('daily')}
          >
            {generating === 'daily' ? <Spinner size={13} /> : <Icon name="sparkle" size={13} />}
            生成今日简报
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={generating !== null}
            onClick={() => void generate('weekly')}
          >
            {generating === 'weekly' ? <Spinner size={13} /> : <Icon name="history" size={13} />}
            生成本周回顾
          </button>
        </div>
      </div>
      <p className="v06-hint arr-hint">
        每日简报由今日日程、到期/逾期任务、等待与待确认汇总；周回顾汇总本周完成、逾期、等待与下周重点。简报只在站内展示，不推送。
      </p>
      {generateError ? (
        <V06Notice tone="error" onClose={() => setGenerateError(null)}>{generateError}</V06Notice>
      ) : null}

      {error && briefings.length > 0 ? (
        <V06Notice tone="error" onClose={() => setError(null)}>
          <span>
            回顾加载失败：{error}{' '}
            <button type="button" className="v06-linkbtn" onClick={bump}>重试</button>
          </span>
        </V06Notice>
      ) : null}

      {loading && briefings.length === 0 ? (
        <V06Loading label="正在加载回顾…" />
      ) : error && briefings.length === 0 ? (
        <V06Error message={error} onRetry={bump} />
      ) : briefings.length === 0 ? (
        <V06Empty
          icon="history"
          title="还没有回顾简报"
          description="点「生成今日简报」或「生成本周回顾」立即生成；每日简报也会在打开「今日」时自动准备好。"
        />
      ) : (
        <ul className="review-list">
          {briefings.map((briefing, index) => {
            const md = typeof briefing.md === 'string' ? briefing.md.trim() : '';
            const isWeekly = briefing.kind === 'weekly';
            const dateText = briefing.date_key ? dateKeyFullLabel(briefing.date_key) : '日期未知';
            return (
              <li className="review-item" key={briefing.id}>
                <details open={index === 0}>
                  <summary className="review-item-summary">
                    <span className={`review-kind ${isWeekly ? 'is-weekly' : 'is-daily'}`}>
                      {isWeekly ? '周回顾' : '每日简报'}
                    </span>
                    <span className="review-date">{dateText}</span>
                    <span className="review-created">生成于 {friendlyDateTime(briefing.created_at)}</span>
                    <span className="review-toggle">
                      <Icon name="chevron" size={13} />
                    </span>
                  </summary>
                  <div className="review-body">
                    {md ? (
                      <SimpleMarkdown text={md} />
                    ) : (
                      <p className="v06-muted">这份简报没有可展示的正文。</p>
                    )}
                  </div>
                </details>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

export function RecallView({ notify, eventState }: { notify: NotifyFn; eventState: EventStreamState }) {
  const [tab, setTab] = useState<RecallTab>('search');
  return (
    <div className="v06-view recall-view">
      <div className="v06-page">
        <V06PageHead
          title="回忆"
          subtitle="带引用的检索、可纠正的长期记忆与每日/每周回顾；找不到就明确说找不到，不编造。"
        />
        <V06Tabs items={RECALL_TABS} active={tab} onChange={setTab} ariaLabel="回忆分类" className="recall-main-tabs" />
        {tab === 'search' ? <SearchPanel /> : null}
        {tab === 'memory' ? <MemoryPanel notify={notify} eventState={eventState} /> : null}
        {tab === 'review' ? <ReviewPanel notify={notify} eventState={eventState} /> : null}
      </div>
    </div>
  );
}