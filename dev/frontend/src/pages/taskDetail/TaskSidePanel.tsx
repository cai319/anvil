import { RoleAvatar } from "../../components/RoleAvatar";
import { Icon } from "../../components/Icon";
import {
  ChannelKnowledgePanel, KNOWLEDGE_MODE_LABEL, KnowledgeRepoPanel,
  TaskKnowledgePanel,
} from "../../components/TaskKnowledgePanels";
import { TASK_STATUS_META } from "../../statusVocabulary";
import { UNBOUND_CHANNEL_VIEW } from "../../channelView";
import { TaskIssueBoardPanel } from "./TaskIssueBoardPanel";
import type { TaskDetailModel } from "./useTaskDetailData";

export function TaskSidePanel({ model }: { model: TaskDetailModel }) {
  const task = model.task;
  if (!task) return null;
  const {
    roles, roleLiveFor, panel, descRef, descOpen, descOverflow, setDescOpen,
    liveSlugs, refresh,
  } = model;

  /** 点灯 -> 状态徽标 -> slug 的统一呈现。 */
  const renderRoleLive = (live: ReturnType<typeof roleLiveFor>) => (
    <span className="role-live-chip" title={live.title}>
      <RoleAvatar
        slug={live.slug}
        name={roles.find((r) => r.slug === live.slug)?.display_name ?? live.slug}
        avatar={roles.find((r) => r.slug === live.slug)?.avatar}
        color={roles.find((r) => r.slug === live.slug)?.avatar_color}
        size={18}
        tone={live.state.tone}
      />
      <i className={`role-live-dot ${live.state.tone}`} aria-label={live.title} />
      <span className={`status tone-${live.state.tone} role-live-state`}>
        {live.state.label}
      </span>
      {(live.rt?.active_subagents?.length ?? 0) > 0 && (
        <span className="chip" title="运行时原生子代理，不是 Anvil 任务">
          子代理 {live.rt?.active_subagents?.length}
        </span>
      )}
      <span className="role-live-name">{live.slug}</span>
      {live.queued > 0 && (
        <span className="role-live-queue" title={`本任务有 ${live.queued} 条消息待处理`}>
          待处理 {live.queued}
        </span>
      )}
    </span>
  );

  return (
    <aside className="task-side">
      <div className="pane-head">
        <h2 className="pane-title">任务档案</h2>
        <button
          type="button"
          className="icon-btn"
          onClick={panel.toggle}
          aria-label="折叠任务信息"
          title="折叠任务信息"
        >
          <Icon name="panel-right" />
        </button>
      </div>
      <dl className="task-meta">
        <dt>状态</dt>
        <dd><span className={`status status-${task.status}`}>{TASK_STATUS_META[task.status].label}</span></dd>
        <dt>领队</dt>
        <dd>
          {task.assignee
            ? renderRoleLive(roleLiveFor(task.assignee))
            : (task.assignees?.length ? "待认领" : "未指派")}
        </dd>
        <dt>频道</dt>
        <dd>
          {task.workspace ? (
            <a href={`/channels?channel=${encodeURIComponent(task.workspace.id)}&tab=knowledge`}>
              {task.workspace.name}
            </a>
          ) : task.workspace_id ? (
            <span className="mono">{task.workspace_id}</span>
          ) : (
            <a href={`/channels?channel=${UNBOUND_CHANNEL_VIEW}`}># 无主题</a>
          )}
        </dd>
        <dt>类型</dt><dd>{task.type ?? "—"}</dd>
        <dt>标签</dt><dd>{task.tags?.length ? task.tags.join(", ") : "—"}</dd>
        <dt>知识主题</dt>
        <dd>
          <span className="mono">{task.repo || "临时知识空间"}</span>
          {task.knowledge_mode && (
            <span className="muted">
              {" "}· {KNOWLEDGE_MODE_LABEL[task.knowledge_mode] ?? task.knowledge_mode}
            </span>
          )}
        </dd>
        <dt>任务工作空间</dt>
        <dd>
          {task.task_workspace?.path ? (
            <span className="mono" title={task.task_workspace.path}>
              {task.task_workspace.path.split("/task-workspaces/").pop()}
            </span>
          ) : "—"}
          {task.source_repo && (
            <span className="muted"> · Git 来源 {task.source_repo}</span>
          )}
        </dd>
        {task.archived_at && (
          <>
            <dt>归档</dt>
            <dd><a href="/archive">{task.archived_at.slice(0, 10)} · 查看归档</a></dd>
          </>
        )}
        <dt>ID</dt><dd className="mono">{task.id}</dd>
      </dl>

      <KnowledgeRepoPanel task={task} onChanged={refresh} />
      <ChannelKnowledgePanel task={task} onChanged={refresh} />
      <TaskKnowledgePanel task={task} />

      <TaskIssueBoardPanel model={model} />

      {task.description && (
        <>
          <h3 className="side-h">描述</h3>
          <div ref={descRef} className={`side-desc ${descOpen ? "expanded" : ""}`}>
            {task.description}
          </div>
          {(descOpen || descOverflow) && (
            <button type="button" className="small side-desc-toggle"
              onClick={() => setDescOpen((v) => !v)}>
              {descOpen ? "收起描述" : "展开全文"}
            </button>
          )}
        </>
      )}

      <h3 className="side-h">参与角色</h3>
      <ul className="side-list side-roles">
        {liveSlugs.length === 0 && <li className="muted">（未指派角色）</li>}
        {liveSlugs.map((slug) => {
          const live = roleLiveFor(slug);
          return (
            <li key={slug} className="side-role">
              {renderRoleLive(live)}
              <div className="side-role-detail muted">{live.detail}</div>
              {live.claim?.summary && (
                <div className="side-role-summary muted">{live.claim.summary}</div>
              )}
            </li>
          );
        })}
      </ul>

      <h3 className="side-h">验收标准</h3>
      <ul className="side-list">
        {(task.acceptance ?? []).length === 0 && <li className="muted">（无）</li>}
        {(task.acceptance ?? []).map((a, i) => <li key={i}>{a}</li>)}
      </ul>

      <h3 className="side-h">作用域 scope</h3>
      <ul className="side-list">
        {(task.scope_paths ?? []).length === 0 && <li className="muted">（未限制）</li>}
        {(task.scope_paths ?? []).map((p, i) => <li key={i} className="mono">{p}</li>)}
      </ul>
    </aside>
  );
}
