// 安排 → 任务：筛选（今天/接下来/我答应/我在等/已完成）、新建/编辑/完成/取消/重开/删除。
import { useCallback, useEffect, useState } from 'react';
import { api, errorMessage } from '../../api';
import type { EventStreamState, NotifyFn, Task, TaskInput, TaskPatch } from '../../types';
import { useAutoReload } from '../../components/useAutoReload';
import { Icon } from '../../components/Icon';
import { Modal, Spinner } from '../../components/common';
import { V06Chip, V06Empty, V06Error, V06Loading, V06Notice, V06Tabs, type V06TabItem } from '../../components/v06';
import { fromDatetimeInput, friendlyDateTime, toDatetimeInput } from '../date';
import { taskKindLabel, taskKindTone } from '../lifeLabels';

type TaskView = 'today' | 'upcoming' | 'promise' | 'waiting' | 'done';

const TASK_VIEWS: V06TabItem<TaskView>[] = [
  { key: 'today', label: '今天', title: '今天到期的任务' },
  { key: 'upcoming', label: '接下来', title: '接下来到期的任务' },
  { key: 'promise', label: '我答应', title: '我答应别人的事' },
  { key: 'waiting', label: '我在等', title: '我在等别人做的事' },
  { key: 'done', label: '已完成', title: '已完成的任务' },
];

interface TaskFormValues {
  title: string;
  detail: string;
  kind: string;
  priority: string;
  due: string;
  counterparty: string;
  project: string;
  remindAt: string;
}

function filterTasks(items: unknown, view: TaskView): Task[] {
  const list = Array.isArray(items) ? (items as Task[]) : [];
  const valid = list.filter((item) => Boolean(item && typeof item === 'object' && typeof item.id === 'string'));
  if (view === 'done') {
    return valid
      .filter((task) => task.status === 'done')
      .sort((a, b) => (b.completed_at ?? 0) - (a.completed_at ?? 0));
  }
  const active = valid.filter((task) => task.status !== 'done' && task.status !== 'cancelled');
  if (view === 'promise') return active.filter((task) => task.kind === 'promise');
  if (view === 'waiting') return active.filter((task) => task.kind === 'waiting');
  return active;
}

interface TaskFormModalProps {
  task: Task | null;
  saving: boolean;
  error: string | null;
  onClose: () => void;
  onSubmit: (values: TaskFormValues) => void;
}

function TaskFormModal({ task, saving, error, onClose, onSubmit }: TaskFormModalProps) {
  const [title, setTitle] = useState(task?.title ?? '');
  const [detail, setDetail] = useState(task?.detail ?? '');
  const [kind, setKind] = useState<string>(task?.kind || 'task');
  const [priority, setPriority] = useState<string>(String(task?.priority ?? 1));
  const [due, setDue] = useState(toDatetimeInput(task?.due_at));
  const [counterparty, setCounterparty] = useState(task?.counterparty ?? '');
  const [project, setProject] = useState(task?.project ?? '');
  const [remindAt, setRemindAt] = useState('');
  const [localError, setLocalError] = useState<string | null>(null);
  const editing = task !== null;

  const handleSubmit = () => {
    if (saving) return;
    if (!title.trim()) {
      setLocalError('请填写任务标题。');
      return;
    }
    if (due.trim() && fromDatetimeInput(due) === null) {
      setLocalError('截止时间格式不正确，请重新选择。');
      return;
    }
    if (!editing && remindAt.trim() && fromDatetimeInput(remindAt) === null) {
      setLocalError('提醒时间格式不正确，请重新选择。');
      return;
    }
    setLocalError(null);
    onSubmit({ title, detail, kind, priority, due, counterparty, project, remindAt });
  };

  return (
    <Modal
      title={editing ? '编辑任务' : '新建任务'}
      description={editing ? '修改会立即保存到任务列表。' : '创建后会出现在对应的任务分组里；也可以顺手加一条提醒。'}
      closable={!saving}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={saving}>
            取消
          </button>
          <button type="button" className="btn btn-primary" onClick={handleSubmit} disabled={saving}>
            {saving ? <Spinner size={13} /> : <Icon name="check" size={14} />}
            {saving ? '保存中…' : editing ? '保存修改' : '创建任务'}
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
        {localError || error ? (
          <V06Notice tone="error">{localError || error}</V06Notice>
        ) : null}
        <label className="field-label" htmlFor="arr-task-title">标题 *</label>
        <input
          id="arr-task-title"
          className="input"
          value={title}
          maxLength={200}
          autoFocus
          disabled={saving}
          placeholder="例如：给老王发报价单"
          onChange={(event) => setTitle(event.target.value)}
        />
        <div className="v06-form-grid">
          <div className="v06-field">
            <label className="field-label" htmlFor="arr-task-kind">类型</label>
            <select
              id="arr-task-kind"
              className="input select"
              value={kind}
              disabled={saving}
              onChange={(event) => setKind(event.target.value)}
            >
              <option value="task">任务（我要做的）</option>
              <option value="promise">我答应（答应别人的）</option>
              <option value="waiting">我在等（等别人反馈）</option>
            </select>
          </div>
          <div className="v06-field">
            <label className="field-label" htmlFor="arr-task-priority">优先级</label>
            <select
              id="arr-task-priority"
              className="input select"
              value={priority}
              disabled={saving}
              onChange={(event) => setPriority(event.target.value)}
            >
              <option value="2">高</option>
              <option value="1">中</option>
              <option value="0">低</option>
            </select>
          </div>
        </div>
        <div className="v06-form-grid">
          <div className="v06-field">
            <label className="field-label" htmlFor="arr-task-due">截止时间（可选）</label>
            <input
              id="arr-task-due"
              className="input"
              type="datetime-local"
              value={due}
              disabled={saving}
              onChange={(event) => setDue(event.target.value)}
            />
          </div>
          <div className="v06-field">
            <label className="field-label" htmlFor="arr-task-counterparty">对方 / 相关人（可选）</label>
            <input
              id="arr-task-counterparty"
              className="input"
              value={counterparty}
              maxLength={80}
              disabled={saving}
              placeholder="例如：老王"
              onChange={(event) => setCounterparty(event.target.value)}
            />
          </div>
        </div>
        <div className="v06-form-grid">
          <div className="v06-field">
            <label className="field-label" htmlFor="arr-task-project">项目 / 主题（可选）</label>
            <input
              id="arr-task-project"
              className="input"
              value={project}
              maxLength={80}
              disabled={saving}
              placeholder="例如：报价 / 网站改版"
              onChange={(event) => setProject(event.target.value)}
            />
          </div>
          {!editing ? (
            <div className="v06-field">
              <label className="field-label" htmlFor="arr-task-remind">同时创建提醒（可选）</label>
              <input
                id="arr-task-remind"
                className="input"
                type="datetime-local"
                value={remindAt}
                disabled={saving}
                onChange={(event) => setRemindAt(event.target.value)}
              />
            </div>
          ) : null}
        </div>
        {!editing ? (
          <p className="v06-hint">
            填写提醒时间后，会在创建任务的同时生成一条关联提醒；填写的时间会按本地时区展示。
          </p>
        ) : null}
        <label className="field-label" htmlFor="arr-task-detail">详情（可选）</label>
        <textarea
          id="arr-task-detail"
          className="textarea"
          rows={3}
          maxLength={2000}
          value={detail}
          disabled={saving}
          placeholder="补充背景、下一步或验收标准…"
          onChange={(event) => setDetail(event.target.value)}
        />
        <button type="submit" className="visually-hidden" tabIndex={-1} aria-hidden="true">保存</button>
      </form>
    </Modal>
  );
}

export function TaskPanel({ notify, eventState }: { notify: NotifyFn; eventState: EventStreamState }) {
  const [view, setView] = useState<TaskView>('today');
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<Task | null>(null);
  const [saving, setSaving] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [quickTitle, setQuickTitle] = useState('');
  const [quickBusy, setQuickBusy] = useState(false);

  const bump = useCallback(() => setNonce((value) => value + 1), []);
  useAutoReload(eventState, bump);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    void (async () => {
      try {
        const response = await api.listTasks(view);
        if (cancelled) return;
        setTasks(filterTasks(response?.tasks, view));
      } catch (failure) {
        if (!cancelled) setError(errorMessage(failure));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [view, nonce]);

  const changeView = (next: TaskView) => {
    if (next === view) return;
    setTasks([]);
    setView(next);
  };

  const openNew = () => {
    setEditing(null);
    setFormError(null);
    setModalOpen(true);
  };

  // 快速加一条：不进弹窗；按当前分组决定 kind 与截止日（今天=今天 23:59；接下来=明天 23:59）。
  const handleQuickAdd = async () => {
    const title = quickTitle.trim();
    if (!title || quickBusy) return;
    const endOfDay = (offsetDays: number) => {
      const value = new Date();
      value.setHours(23, 59, 0, 0);
      value.setDate(value.getDate() + offsetDays);
      return Math.floor(value.getTime() / 1000);
    };
    const kind = view === 'promise' ? 'promise' : view === 'waiting' ? 'waiting' : 'task';
    const due_at = view === 'today' ? endOfDay(0) : view === 'upcoming' ? endOfDay(1) : null;
    setQuickBusy(true);
    try {
      await api.createTask({ title, kind, priority: 1, due_at });
      setQuickTitle('');
      notify(`已添加任务：${title}`, 'success');
      bump();
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setQuickBusy(false);
    }
  };

  const openEdit = (task: Task) => {
    setEditing(task);
    setFormError(null);
    setModalOpen(true);
  };

  const closeModal = () => {
    if (saving) return;
    setModalOpen(false);
  };

  const handleSave = async (values: TaskFormValues) => {
    if (saving) return;
    setSaving(true);
    setFormError(null);
    try {
      const title = values.title.trim();
      const due_at = values.due.trim() ? fromDatetimeInput(values.due) : null;
      const payload: TaskInput = {
        title,
        detail: values.detail.trim(),
        kind: values.kind,
        priority: Number(values.priority),
        due_at,
        counterparty: values.counterparty.trim(),
        project: values.project.trim(),
      };
      if (editing) {
        const patch: TaskPatch = { ...payload };
        await api.updateTask(editing.id, patch);
        notify(`已更新任务：${title}`, 'success');
      } else {
        const remindAt = values.remindAt.trim() ? fromDatetimeInput(values.remindAt) : null;
        const response = await api.createTask({ ...payload, remind_at: remindAt });
        if (response?.reminder) {
          notify(`已创建任务「${title}」，并设置了提醒。`, 'success');
        } else {
          notify(`已创建任务：${title}`, 'success');
        }
      }
      setModalOpen(false);
      setEditing(null);
      bump();
    } catch (failure) {
      const message = errorMessage(failure);
      setFormError(message);
    } finally {
      setSaving(false);
    }
  };

  const runAction = async (task: Task, action: 'complete' | 'cancel' | 'reopen' | 'delete') => {
    if (busyId) return;
    if (action === 'delete' && !window.confirm(`确定删除任务「${task.title}」？`)) return;
    setBusyId(task.id);
    try {
      if (action === 'complete') {
        await api.completeTask(task.id);
        notify(`已完成：${task.title}`, 'success');
      } else if (action === 'cancel') {
        await api.updateTask(task.id, { status: 'cancelled' });
        notify(`已取消任务：${task.title}`, 'info');
      } else if (action === 'reopen') {
        await api.updateTask(task.id, { status: 'todo' });
        notify(`已重新打开：${task.title}`, 'success');
      } else {
        await api.deleteTask(task.id);
        notify(`已删除任务：${task.title}`, 'success');
      }
      bump();
    } catch (failure) {
      notify(errorMessage(failure), 'error');
    } finally {
      setBusyId(null);
    }
  };

  const nowSeconds = Math.floor(Date.now() / 1000);
  const viewHint: Record<TaskView, string> = {
    today: '今天到期的任务；逾期任务请到「今日」页查看。',
    upcoming: '接下来到期的任务（按截止时间排序）。',
    promise: '我答应别人的事。',
    waiting: '我在等别人做的事，可设置提醒跟进。',
    done: '已完成的任务，可重新打开。',
  };

  return (
    <section className="arr-panel" aria-label="任务">
      <div className="arr-toolbar">
        <V06Tabs items={TASK_VIEWS} active={view} onChange={changeView} ariaLabel="任务筛选" />
        <button type="button" className="btn btn-primary btn-sm" onClick={openNew}>
          <Icon name="plus" size={14} />
          新建任务
        </button>
      </div>


      {view !== 'done' ? (
        <div className="arr-quick-add">
          <Icon name="plus" size={15} />
          <input
            className="arr-quick-input"
            type="text"
            value={quickTitle}
            disabled={quickBusy}
            aria-label="快速添加任务"
            placeholder={view === 'waiting' ? '快速记下我在等谁、等什么…' : view === 'promise' ? '快速记下我答应了谁、要做什么…' : '快速加一条任务，回车保存…（不填时间也可以）'}
            onChange={(event) => setQuickTitle(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing) {
                event.preventDefault();
                void handleQuickAdd();
              }
            }}
          />
          <button
            type="button"
            className="btn btn-primary btn-sm arr-quick-submit"
            disabled={!quickTitle.trim() || quickBusy}
            onClick={() => void handleQuickAdd()}
          >
            {quickBusy ? <Spinner size={13} /> : null}
            {quickBusy ? '添加中…' : '添加'}
          </button>
        </div>
      ) : null}
      <p className="v06-hint arr-hint">
        {viewHint[view]} 任务、承诺与等待都来自同一个待办列表，可由助理或收件箱建议创建。
      </p>

      {error && tasks.length > 0 ? (
        <V06Notice tone="error" onClose={() => setError(null)}>
          <span>
            任务加载失败：{error}{' '}
            <button type="button" className="v06-linkbtn" onClick={bump}>重试</button>
          </span>
        </V06Notice>
      ) : null}

      {loading && tasks.length === 0 ? (
        <V06Loading label="正在加载任务…" />
      ) : error && tasks.length === 0 ? (
        <V06Error message={error} onRetry={bump} />
      ) : tasks.length === 0 ? (
        <V06Empty
          icon="flag"
          title={view === 'done' ? '还没有完成的任务' : '这个分组里还没有任务'}
          description={view === 'done' ? '完成任务后会出现在这里。' : '在上面的框里直接回车就能添加；需要截止时间、提醒或分类时，再点「新建任务」。'}
          action={
            <button type="button" className="btn btn-soft btn-sm" onClick={openNew}>
              <Icon name="plus" size={13} />
              新建任务
            </button>
          }
        />
      ) : (
        <ul className="arr-task-list">
          {tasks.map((task) => {
            const status = task.status ?? 'todo';
            const active = status !== 'done' && status !== 'cancelled';
            const overdue = active && typeof task.due_at === 'number' && task.due_at > 0 && task.due_at < nowSeconds;
            const busy = busyId === task.id;
            return (
              <li className={`arr-task${active ? '' : ' is-inactive'}${overdue ? ' is-overdue' : ''}`} key={task.id}>
                <div className="arr-task-main">
                  <div className="arr-task-titleline">
                    {task.kind && task.kind !== 'task' ? (
                      <V06Chip label={taskKindLabel(task.kind)} tone={taskKindTone(task.kind)} />
                    ) : null}
                    <span className="arr-task-title">{task.title || '未命名任务'}</span>
                    {status === 'doing' ? <V06Chip label="进行中" tone="info" /> : null}
                    {status === 'done' ? <V06Chip label="已完成" tone="ok" /> : null}
                    {status === 'cancelled' ? <V06Chip label="已取消" tone="neutral" /> : null}
                    {overdue ? <V06Chip label="已逾期" tone="danger" /> : null}
                    {task.priority === 2 && active ? <V06Chip label="高优先级" tone="warn" /> : null}
                  </div>
                  {task.detail ? <p className="arr-task-detail">{task.detail}</p> : null}
                  <div className="arr-task-meta">
                    {task.due_at ? (
                      <span className={overdue ? 'is-danger-text' : undefined}>
                        <Icon name="clock" size={12} /> 截止 {friendlyDateTime(task.due_at)}
                      </span>
                    ) : null}
                    {task.counterparty ? <span>对方：{task.counterparty}</span> : null}
                    {task.project ? <span>项目：{task.project}</span> : null}
                    {task.completed_at ? (
                      <span>
                        <Icon name="check" size={12} /> 完成于 {friendlyDateTime(task.completed_at)}
                      </span>
                    ) : null}
                    {task.source_refs && task.source_refs.length > 0 ? (
                      <span className="v06-chip is-neutral">来源 {task.source_refs.length} 条</span>
                    ) : null}
                  </div>
                </div>
                <div className="arr-task-actions">
                  {busy ? <Spinner size={13} /> : null}
                  {active ? (
                    <button
                      type="button"
                      className="btn btn-soft btn-sm"
                      disabled={busyId !== null}
                      aria-label={`完成任务：${task.title}`}
                      onClick={() => void runAction(task, 'complete')}
                    >
                      <Icon name="check" size={13} />
                      完成
                    </button>
                  ) : null}
                  {active ? (
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm arr-task-cancel"
                      disabled={busyId !== null}
                      onClick={() => void runAction(task, 'cancel')}
                    >
                      取消
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-soft btn-sm"
                      disabled={busyId !== null}
                      onClick={() => void runAction(task, 'reopen')}
                    >
                      <Icon name="refresh" size={13} />
                      重开
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={busyId !== null}
                    onClick={() => openEdit(task)}
                  >
                    <Icon name="edit" size={13} />
                    编辑
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm arr-danger-btn"
                    disabled={busyId !== null}
                    onClick={() => void runAction(task, 'delete')}
                  >
                    <Icon name="trash" size={13} />
                    删除
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {modalOpen ? (
        <TaskFormModal
          key={editing ? editing.id : 'new-task'}
          task={editing}
          saving={saving}
          error={formError}
          onClose={closeModal}
          onSubmit={(values) => void handleSave(values)}
        />
      ) : null}
    </section>
  );
}