import type { ReactNode } from "react";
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

function SideSection({
  title, meta, children,
}: { title: string; meta?: ReactNode; children: ReactNode }) {
  return (
    <section className="side-section">
      <header className="side-section-head">
        <h3 className="side-section-title">{title}</h3>
        {meta && <span className="side-section-meta">{meta}</span>}
      </header>
      {children}
    </section>
  );
}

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

  const lead = task.assignee
    ? roles.find((role) => role.slug === task.assignee)
    : undefined;
  const acceptance = task.acceptance ?? [];
  const scope = task.scope_paths ?? [];
  const tags = task.tags ?? [];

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

      <div className="side-overview">
        <div className="side-overview-main">
          <span className={`status status-${task.status}`}>
            {TASK_STATUS_META[task.status].label}
          </span>
          <span className="side-overview-lead">
            {task.assignee ? (
              <>
                <RoleAvatar
                  slug={task.assignee}
                  name={lead?.display_name ?? task.assignee}
                  avatar={lead?.avatar}
                  color={lead?.avatar_color}
                  size={18}
                />
                <span className="mono">@{task.assignee}</span>
              </>
            ) : (
              <span className="muted">
                {task.assignees?.length ? "待认领" : "未指派"}
              </span>
            )}
          </span>
          <span className="side-overview-channel">
            {task.workspace ? (
              <a href={`/channels?channel=${encodeURIComponent(task.workspace.id)}&tab=knowledge`}>
                {task.workspace.name}
              </a>
            ) : task.workspace_id ? (
              <span className="mono">{task.workspace_id}</span>
            ) : (
              <a href={`/channels?channel=${UNBOUND_CHANNEL_VIEW}`}># 无主题</a>
            )}
          </span>
        </div>
        {(task.type || tags.length > 0) && (
          <div className="side-overview-meta">
            {task.type && (
              <span className="side-overview-chip">类型 {task.type}</span>
            )}
            {tags.map((tag) => (
              <span key={tag} className="side-overview-chip">#{tag}</span>
            ))}
          </div>
        )}
      </div>

      <SideSection title="任务内容">
        {task.description && (
          <div className="side-content-block">
            <div className="side-subhead-row">
              <span className="side-subhead">描述</span>
              {(descOpen || descOverflow) && (
                <button
                  type="button"
                  className="side-link"
                  onClick={() => setDescOpen((value) => !value)}
                >
                  {descOpen ? "收起" : "展开全文"}
                </button>
              )}
            </div>
            <div ref={descRef} className={`side-desc ${descOpen ? "expanded" : ""}`}>
              {task.description}
            </div>
          </div>
        )}
        <div className="side-content-block">
          <div className="side-subhead-row">
            <span className="side-subhead">验收标准</span>
            <span className="side-count">{acceptance.length}</span>
          </div>
          <ul className="side-list">
            {acceptance.length === 0 && <li className="muted">（无）</li>}
            {acceptance.map((item, index) => <li key={index}>{item}</li>)}
          </ul>
        </div>
        <div className="side-content-block">
          <div className="side-subhead-row">
            <span className="side-subhead">作用域</span>
            <span className="side-count">{scope.length}</span>
          </div>
          <ul className="side-list">
            {scope.length === 0 && <li className="muted">（未限制）</li>}
            {scope.map((path, index) => <li key={index} className="mono">{path}</li>)}
          </ul>
        </div>
      </SideSection>

      <SideSection title="协作" meta={`${liveSlugs.length} 个角色`}>
        <TaskIssueBoardPanel model={model} />
        <div className="side-content-block">
          <div className="side-subhead-row">
            <span className="side-subhead">参与角色</span>
          </div>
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
        </div>
      </SideSection>

      <SideSection title="知识" meta="主题 · 频道 · 任务">
        <KnowledgeRepoPanel task={task} onChanged={refresh} />
        <ChannelKnowledgePanel task={task} onChanged={refresh} />
        <TaskKnowledgePanel task={task} />
      </SideSection>

      <SideSection title="元数据">
        <dl className="task-meta side-meta">
          <dt>知识主题</dt>
          <dd>
            <span className="mono">{task.repo || "临时知识空间"}</span>
            {task.knowledge_mode && (
              <span className="muted">
                {" "}· {KNOWLEDGE_MODE_LABEL[task.knowledge_mode] ?? task.knowledge_mode}
              </span>
            )}
          </dd>
          <dt>工作空间</dt>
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
          <dt>ID</dt><dd className="mono">{task.id}</dd>
          {task.archived_at && (
            <>
              <dt>归档</dt>
              <dd><a href="/archive">{task.archived_at.slice(0, 10)} · 查看归档</a></dd>
            </>
          )}
        </dl>
      </SideSection>
    </aside>
  );
}
