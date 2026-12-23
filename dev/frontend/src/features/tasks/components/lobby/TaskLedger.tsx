import { memo } from "react";
import type { TaskListItem } from "../../../../app/api";
import { TASK_STATUSES, type TaskStatus } from "../../../../generated/statusVocabulary";
import { headWindow } from "../../../../shared/data/listWindow";
import { TASK_STATUS_META } from "../../../../shared/domain/statusPresentation";
import { Icon } from "../../../../shared/ui/Icon";
import { formatDateTime } from "../../../../shared/ui/time";
import { cardSignal, compactAge } from "./lobbyBoard";
import { taskAssignees, TaskRoleAvatar, type LobbyCardContext } from "./TaskCard";

type RowProps = {
  task: TaskListItem;
  selected: boolean;
  context: LobbyCardContext;
  select: (id: string) => void;
};

const LedgerRow = memo(function LedgerRow({ task, selected, context, select }: RowProps) {
  const signal = cardSignal(task, context.summary);
  const roles = taskAssignees(task);
  return <li className="ledger-row" data-selected={selected}>
    <button type="button" className="ledger-select" aria-pressed={selected}
      aria-label={"预览 " + task.title}
      aria-description={roles.map(slug => context.roleBySlug.get(slug)?.display_name ?? slug).join("、") || "未指派"}
      onClick={() => select(task.id)}>
      <code title={task.id}>{task.id.slice(0, 8)}</code>
      <strong>{task.title}</strong>
      <span className="ledger-signal" data-kind={signal.kind}>{signal.label}</span>
      <span className="ledger-roles">
        {roles.map(slug => <TaskRoleAvatar key={slug} task={task} slug={slug} context={context} />)}
        {!roles.length && "未指派"}
      </span>
      <time title={formatDateTime(task.updated_at)} dateTime={task.updated_at}>
        {compactAge(task.updated_at, context.now) ?? "—"}
      </time>
    </button>
    <a className="ledger-open" href={"/tasks/" + task.id} title="打开任务"
      aria-label={"打开 " + task.title}><Icon name="chevron-right" size={16} /></a>
  </li>;
});

export function TaskLedger({ groups, contexts, selected, limit, select, more, loading }: {
  groups: Record<TaskStatus, TaskListItem[]>;
  contexts: Map<string, LobbyCardContext>;
  selected?: string;
  limit: number;
  select: RowProps["select"];
  more: () => void;
  loading: boolean;
}) {
  if (loading) return <p role="status">正在加载任务…</p>;
  if (!contexts.size) return <p className="muted">当前视图没有任务。</p>;
  return <div className="task-ledger" aria-label="任务清单">
    {TASK_STATUSES.map((status) => {
      const tasks = groups[status];
      if (!tasks.length) return null;
      const { visible, hidden } = headWindow(tasks, limit);
      return <section className="ledger-section" key={status} data-status={status}>
        <h2>{TASK_STATUS_META[status].label} <span>{tasks.length}</span></h2>
        <ul>
          {visible.map((task) => <LedgerRow key={task.id} task={task}
            selected={task.id === selected} select={select} context={contexts.get(task.id)!} />)}
        </ul>
        {hidden > 0 && <button className="small" onClick={more}>显示更多（剩余 {hidden}）</button>}
      </section>;
    })}
  </div>;
}
