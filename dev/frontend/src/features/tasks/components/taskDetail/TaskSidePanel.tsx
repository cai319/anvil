import { memo, type ReactNode } from "react";
import { RoleAvatar } from "../../../../shared/ui/RoleAvatar";
import { Icon, type IconName } from "../../../../shared/ui/Icon";
import {
  ChannelKnowledgePanel, KNOWLEDGE_MODE_LABEL, KnowledgeRepoPanel,
  TaskKnowledgePanel,
} from "../../../knowledge/components/TaskKnowledgePanels";
import { UNBOUND_CHANNEL_VIEW, channelTabHref } from "../../model/channelView";
import { TaskIssueBoardPanel } from "./TaskIssueBoardPanel";
import type { TaskDetailSideModel } from "../../model/taskDetailModels";

function SideSection({
  icon, title, children,
}: {
  icon: IconName;
  title: string;
  children: ReactNode;
}) {
  return (
    <section className="side-section">
      <header className="side-section-head">
        <Icon name={icon} size={14} className="side-section-icon" />
        <h3 className="side-section-title">{title}</h3>
      </header>
      <div className="side-section-body">{children}</div>
    </section>
  );
}

function TaskSidePanelImpl({ model }: { model: TaskDetailSideModel }) {
  const task = model.task;
  if (!task) return null;
  const {
    roles, roleLiveFor, panel, descRef, descOpen, descOverflow, setDescOpen,
    liveSlugs, refresh,
  } = model;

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

      <dl className="side-props side-props-top">
        <dt>领队</dt>
        <dd>
          {task.assignee ? (
            <span className="side-prop-role">
              <RoleAvatar
                slug={task.assignee}
                name={lead?.display_name ?? task.assignee}
                avatar={lead?.avatar}
                color={lead?.avatar_color}
                size={18}
              />
              <span className="mono">@{task.assignee}</span>
            </span>
          ) : (
            <span className="muted">
              {task.assignees?.length ? "待认领" : "未指派"}
            </span>
          )}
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
        <dt>标签</dt>
        <dd>
          {tags.length > 0 ? (
            <span className="side-tags">
              {tags.map((tag) => <span key={tag} className="side-tag">#{tag}</span>)}
            </span>
          ) : "—"}
        </dd>
      </dl>

      <SideSection icon="file-text" title="任务内容">
        {task.description && (
          <div className="side-block">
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
        <div className="side-block">
          <div className="side-subhead-row">
            <span className="side-subhead">验收标准</span>
            <span className="side-count">{acceptance.length}</span>
          </div>
          <ul className="side-list">
            {acceptance.length === 0 && <li className="muted">（无）</li>}
            {acceptance.map((item, index) => <li key={index}>{item}</li>)}
          </ul>
        </div>
        <div className="side-block">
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

      <SideSection icon="users" title="协作">
        <TaskIssueBoardPanel model={model} />
        <div className="side-block">
          <div className="side-subhead-row">
            <span className="side-subhead">参与角色</span>
            <span className="side-count">{liveSlugs.length}</span>
          </div>
          <ul className="side-roles">
            {liveSlugs.length === 0 && <li className="muted">（未指派角色）</li>}
            {liveSlugs.map((slug) => {
              const live = roleLiveFor(slug);
              const role = roles.find((item) => item.slug === slug);
              return (
                <li key={slug} className="side-role">
                  <RoleAvatar
                    slug={slug}
                    name={role?.display_name ?? slug}
                    avatar={role?.avatar}
                    color={role?.avatar_color}
                    size={22}
                    tone={live.state.tone}
                  />
                  <div className="side-role-body">
                    <div className="side-role-line">
                      <span className="side-role-name">{slug}</span>
                      <span className={`status tone-${live.state.tone} side-role-state`}>
                        {live.state.label}
                      </span>
                      {(live.rt?.active_subagents?.length ?? 0) > 0 && (
                        <span className="chip" title="运行时原生子代理，不是 Anvil 任务">
                          子代理 {live.rt?.active_subagents?.length}
                        </span>
                      )}
                      {live.queued > 0 && (
                        <span className="side-role-queue">待处理 {live.queued}</span>
                      )}
                    </div>
                    {live.detail && (
                      live.detail !== live.state.detail
                      || live.state.key === "working"
                      || live.state.key === "busy_other_cycle"
                    ) && (
                      <div className="side-role-detail muted">{live.detail}</div>
                    )}
                    {live.claim?.summary && (
                      <div className="side-role-summary muted">{live.claim.summary}</div>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      </SideSection>

      <SideSection icon="book" title="知识">
        <KnowledgeRepoPanel task={task} onChanged={refresh} />
        <ChannelKnowledgePanel task={task} onChanged={refresh} />
        <TaskKnowledgePanel task={task} />
      </SideSection>

      <SideSection icon="hash" title="元数据">
        <dl className="side-props side-props-meta">
          <dt>知识库</dt>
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
          <dt>ID</dt>
          <dd className="side-id-value" title={task.id}>
            <span className="mono">{task.id}</span>
          </dd>
          {task.archived_at && (
            <>
              <dt>归档</dt>
              <dd>
                <a href={channelTabHref(task.workspace?.id ?? task.workspace_id, "tasks")}>
                  {task.archived_at.slice(0, 10)} · 查看归档
                </a>
              </dd>
            </>
          )}
        </dl>
      </SideSection>
    </aside>
  );
}

/** 面板边界 memo：会话输入等无关状态变化不会重渲染任务档案。 */
export const TaskSidePanel = memo(TaskSidePanelImpl);
