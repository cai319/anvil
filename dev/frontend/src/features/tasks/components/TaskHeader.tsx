import type { Task } from "../../../app/api";
import { UNBOUND_CHANNEL_VIEW } from "../model/channelView";
import { awaitingHumanBadge, isDerivedWaiting } from "../model/awaitingHuman";
import { DISPATCH_STATUS_META, TASK_STATUS_META } from "../../../shared/domain/statusPresentation";
import { Icon } from "../../../shared/ui/Icon";
import { normalizeRemediations } from "../../workflow/model/workflowViewModel";
import { RemediationBadges } from "../../workflow/components/RemediationStatus";

export function TaskHeader({ task }: { task: Task }) {
  const assignees = task.assignees ?? [];
  // 派生等待态与大厅一致；tasks.status 本身不变。
  const derived = isDerivedWaiting(task);
  const remediations = normalizeRemediations(task);
  // assignee 通常也在 assignees 里；重复渲染会让领队名字出现两次。
  const rosterHasLead = Boolean(task.assignee && assignees.includes(task.assignee));
  return (
    <div className="session-head">
      <div className="session-title">
        <h1>{task.title}</h1>
        <span className={`status status-${derived ? "in_review" : task.status}`}
          title={derived ? "工作流仍在运行，正在等待人工确认" : undefined}>
          {derived
            ? awaitingHumanBadge(task.awaiting_human_reason)
            : TASK_STATUS_META[task.status].label}
        </span>
        {task.archived_at && <span className="chip">已归档</span>}
        {remediations.length > 0 && (
          <RemediationBadges items={remediations}
            className="wf-summary-remediation" />
        )}
        {task.source_task_id && (
          <a className="chip" href={`/tasks/${task.source_task_id}`}
            title="派遣子任务的来源任务（parent_id 指向来源 task）">
            来自任务 {task.source_task_id.slice(0, 8)}
            {task.source_cycle_key
              ? ` / 迭代 ${task.source_cycle_key}` : ""}
          </a>
        )}
        {task.dispatch_status && task.dispatch_status !== "none" && (
          <span className="chip">
            {DISPATCH_STATUS_META[task.dispatch_status]?.label ?? task.dispatch_status}
          </span>
        )}
      </div>
      <div className="session-meta">
        {task.workspace ? (
          <a className="session-meta-item"
            href={`/channels?channel=${encodeURIComponent(task.workspace.id)}&tab=knowledge`}
            title="打开频道知识">
            <Icon name="hash" /> {task.workspace.name}
          </a>
        ) : (
          <a className="session-meta-item"
            href={`/channels?channel=${UNBOUND_CHANNEL_VIEW}`}
            title="查看未绑定频道的任务">
            <Icon name="hash" /> 未归属频道
          </a>
        )}
        {task.assignee && !rosterHasLead && (
          <span className="session-meta-item"><Icon name="user" /> {task.assignee}</span>
        )}
        {assignees.length > 0 ? (
          <span className="session-meta-item" title={assignees.join("、")}><Icon name="users" /> {assignees.length} 位参与角色</span>
        ) : !task.assignee ? (
          <span className="muted">未指派</span>
        ) : null}
        {task.tags?.length > 0 && <span className="muted">#{task.tags.join(" #")}</span>}
        <span className="muted mono" title={task.id}>{task.id.slice(0, 8)}</span>
      </div>
    </div>
  );
}
