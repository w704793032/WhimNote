// 安排：任务 / 日程 / 提醒 三个 tab。
import type { ArrangementTab, EventStreamState, NotifyFn } from '../types';
import { V06PageHead, V06Tabs, type V06TabItem } from '../components/v06';
import { CalendarPanel } from './arrangement/CalendarPanel';
import { ReminderPanel } from './arrangement/ReminderPanel';
import { TaskPanel } from './arrangement/TaskPanel';

const ARR_TABS: V06TabItem<ArrangementTab>[] = [
  { key: 'tasks', label: '任务', title: '任务与承诺' },
  { key: 'calendar', label: '日程', title: '日程周视图' },
  { key: 'reminders', label: '提醒', title: '提醒管理' },
];

interface ArrangementViewProps {
  notify: NotifyFn;
  eventState: EventStreamState;
  tab: ArrangementTab;
  onTabChange: (tab: ArrangementTab) => void;
}

export function ArrangementView({ notify, eventState, tab, onTabChange }: ArrangementViewProps) {
  return (
    <div className="v06-view arr-view">
      <div className="v06-page">
        <V06PageHead
          title="安排"
          subtitle="任务、承诺、日程与提醒都在这里；改动会即时同步到今日，助理创建的变更确认后也会出现在这里。"
        />
        <V06Tabs items={ARR_TABS} active={tab} onChange={onTabChange} ariaLabel="安排分类" className="arr-main-tabs" />
        {tab === 'tasks' ? <TaskPanel notify={notify} eventState={eventState} /> : null}
        {tab === 'calendar' ? <CalendarPanel notify={notify} eventState={eventState} /> : null}
        {tab === 'reminders' ? <ReminderPanel notify={notify} eventState={eventState} /> : null}
      </div>
    </div>
  );
}