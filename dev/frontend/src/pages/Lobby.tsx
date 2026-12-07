import { useEffect, useMemo, useState } from "react";
import { api, type Channel, type Role, type RoleRuntimeStatus, type Run, type Task, type TaskRoleState, type TaskRoleStatusSummary, type Workflow } from "../api/client";
import { queries } from "../queries";
import { useLiveRefresh } from "../useLiveRefresh";
import { navigate } from "../router";
import { formatClock, formatDateTime, formatRelative, parseTime, useNow } from "../time";
import { usePanelLayout } from "../usePanelLayout";
import { NewTaskModal } from "./NewTaskModal";
import { RoleAvatar } from "../components/RoleAvatar";
import { Icon } from "../components/Icon";
import { PageHeader } from "../components/ui";
import { globalRoleState, roleStatusFromServer, taskRoleState, type StatusTone } from "../roleStatus";
import { TASK_STATUS_META, runStatusLabel } from "../statusPresentation";
import {
  awaitingHumanActionHref,
  awaitingHumanBadge,
  awaitingHumanReasonLabel,
  isDerivedWaiting,
  isTaskCardDraggable,
  lobbyColumnFor,
  showsTaskReviewActions,
  TASK_REVIEW_BADGE,
} from "../awaitingHuman";
import {
  TASK_STATUSES,
  type RunStatus,
  type TaskStatus,
} from "../generated/statusVocabulary";
import { loadPhase } from "../loadState";
import {
  DEFAULT_LIST_LIMIT,
  DEFAULT_LIST_STEP,
  growWindowLimit,
  headWindow,
} from "../listWindow";

const MAX_CARD_TAGS = 2;
interface Activity {
  time: string;
  role: string | null;
  task: string | null;
  action: string;
  detail?: string;
}

const ACTION_LABEL: Record<string, string> = {
  claim: "认领",
  unclaim: "放弃",
  submit: "提交",
  review: "评审",
  heartbeat: "心跳",
  wake: "唤醒",
  starvation: "饥饿升级",
  delete: "删除",
  cancel: "人工终止",
  reopen: "重新打开",
  plan: "规划",
};

/** 任务卡头像：只显示头像，阴影色表示该角色是否投入这张任务。 */
function TaskRoleAvatar({
  task, slug, roles, runtime, relatedTaskIds, workflow, runStatus, serverStates,
}: {
  task: Task;
  slug: string;
  roles: Role[];
  runtime?: RoleRuntimeStatus;
  relatedTaskIds: string[];
  workflow?: Pick<Workflow, "status" | "steps"> | null;
  runStatus?: RunStatus | null;
  serverStates?: Record<string, TaskRoleState>;
}) {
  const role = roles.find((r) => r.slug === slug);
  const serverState = serverStates?.[slug];
  const state = serverState
    ? roleStatusFromServer({ ...serverState, currentStepId: runtime?.current_step_id })
    : taskRoleState({
        task, role: slug, runtime, relatedTaskIds, workflow, runStatus,
      });
  const name = role?.display_name ?? slug;
  return (
    <RoleAvatar
      slug={slug}
      name={name}
      avatar={role?.avatar}
      color={role?.avatar_color}
      size={28}
      tone={state.tone}
      label={`${name} · ${state.label} · ${state.detail}`}
    />
  );
}

function fmtElapsed(start: string | null, now = Date.now()): string {
  const d = parseTime(start);
  if (!d) return "";
  const s = Math.max(0, Math.round((now - d.getTime()) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h${Math.floor((s % 3600) / 60)}m`;
}

function describe(a: Record<string, unknown>): Activity {
  const action = String(a.action ?? "event");
  const label = ACTION_LABEL[action] ?? action;
  return {
    time: String(a.created_at ?? ""),
    role: (a.role_slug as string) ?? null,
    task: (a.task_id as string) ?? null,
    action: label,
  };
}

async function moveTask(task: Task, target: TaskStatus): Promise<unknown> {
  const s = task.status;
  if (s === target) return task;
  if (s === "todo" && target === "in_progress") {
    const team = task.assignees ?? [];
    if (team.length) await api.assignRoles(task.id, team);
    // 0 角色时 Cindy 先分析并建议角色；多角色任务默认先由 Cindy 规划；
    // 单角色任务直接启动执行。
    await api.dispatchTask(task.id);
    return task;
  }
  if (s === "in_progress" && target === "in_review") return api.submitTask(task.id);
  if (s === "in_review" && target === "done") return api.reviewTask(task.id, true);
  if (s === "in_review" && target === "in_progress") return api.reviewTask(task.id, false);
  if (s === "in_progress" && target === "todo") return api.unclaimTask(task.id);
  throw new Error(`不支持 ${s} -> ${target}`);
}

export function Lobby() {
  const [tasks, setTasks] = useState<Task[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [roles, setRoles] = useState<Role[]>([]);
  const [channels, setChannels] = useState<Channel[]>([]);
  const [runs, setRuns] = useState<Run[]>([]);
  const [roleRuntimes, setRoleRuntimes] = useState<RoleRuntimeStatus[]>([]);
  const [taskSummaries, setTaskSummaries] = useState<Map<string, TaskRoleStatusSummary>>(
    () => new Map(),
  );
  const [taskRoleStates, setTaskRoleStates] = useState<
    Map<string, Record<string, TaskRoleState>>
  >(() => new Map());
  const [activity, setActivity] = useState<Activity[]>([]);
  const [showNew, setShowNew] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [dragId, setDragId] = useState<string | null>(null);
  const [cardLimit, setCardLimit] = useState(DEFAULT_LIST_LIMIT);
  const panel = usePanelLayout({ storageKey: "lobby" });
  const now = useNow(30_000); // 运行时长按系统当前时间刷新

  const runtimeByRole = useMemo(
    () => new Map(roleRuntimes.map((rt) => [rt.role_slug, rt])),
    [roleRuntimes],
  );
  const activeRoles = useMemo(
    () => roles.filter((role) => !role.deleted), [roles]);
  // 一个角色同一时刻只保留一个实时会话：优先当前上下文任务，其次最近创建的 run。
  // 已完成任务遗留的 suspended run 仍会留在数据库，但不再重复占据实时面板。
  const visibleRuns = useMemo(() => {
    const startedAt = (run: Run) => new Date(run.started_at ?? 0).getTime();
    const byRole = new Map<string, Run>();
    for (const run of runs) {
      const current = byRole.get(run.role_slug);
      if (!current) {
        byRole.set(run.role_slug, run);
        continue;
      }
      const contextTask = runtimeByRole.get(run.role_slug)?.context_task_id;
      const runIsCurrent = Boolean(contextTask && run.task_id === contextTask);
      const currentIsCurrent = Boolean(contextTask && current.task_id === contextTask);
      if (runIsCurrent !== currentIsCurrent) {
        if (runIsCurrent) byRole.set(run.role_slug, run);
      } else if (startedAt(run) > startedAt(current)) {
        byRole.set(run.role_slug, run);
      }
    }
    return [...byRole.values()].sort((a, b) => startedAt(b) - startedAt(a));
  }, [runs, roleRuntimes]);

  // 任务卡的角色状态按“当前任务 + 其委派/派遣子任务”归属队列与上下文。
  const relatedTaskIds = useMemo(() => {
    const children = new Map<string, Set<string>>();
    for (const t of tasks) {
      for (const parent of [t.parent_id, t.source_task_id]) {
        if (!parent) continue;
        const set = children.get(parent) ?? new Set<string>();
        set.add(t.id);
        children.set(parent, set);
      }
    }
    const out = new Map<string, string[]>();
    for (const t of tasks) {
      const ids: string[] = [];
      const walk = (id: string) => {
        if (ids.includes(id)) return;
        ids.push(id);
        for (const child of children.get(id) ?? []) walk(child);
      };
      walk(t.id);
      out.set(t.id, ids);
    }
    return out;
  }, [tasks]);

  const runStatusByTaskRole = useMemo(() => {
    const out = new Map<string, { status: RunStatus; started: string }>();
    for (const r of runs) {
      if (!r.task_id) continue;
      const key = `${r.task_id}:${r.role_slug}`;
      const started = r.started_at ?? "";
      const current = out.get(key);
      if (!current || started > current.started) {
        out.set(key, { status: r.status, started });
      }
    }
    return out;
  }, [runs]);

  // 终态 run 不在 active runs 里；用批量摘要补上“最近一次 run”，大厅才能显示失败/等待人工。
  const latestRunStatusByRole = useMemo(() => {
    const out = new Map<string, { status: RunStatus; started: string }>();
    for (const summary of taskSummaries.values()) {
      for (const [role, info] of Object.entries(summary.run_statuses)) {
        const started = info.started_at ?? "";
        const current = out.get(role);
        if (!current || started > current.started) {
          out.set(role, { status: info.status, started });
        }
      }
    }
    return out;
  }, [taskSummaries]);

  const globalToneByRole = useMemo(() => {
    const out: Record<string, StatusTone> = {};
    for (const role of activeRoles) {
      const visible = visibleRuns.find((r) => r.role_slug === role.slug);
      out[role.slug] = globalRoleState({
        runtime: runtimeByRole.get(role.slug),
        latestRunStatus: latestRunStatusByRole.get(role.slug)?.status
          ?? visible?.status ?? null,
      }).tone;
    }
    return out;
  }, [activeRoles, visibleRuns, roleRuntimes, latestRunStatusByRole]);

  const refresh = async () => {
    try {
      // 先只拉任务卡必需的数据，任务一返回就渲染；角色运行时和逐任务状态
      // 放到第二批异步补齐，避免它们拖慢首屏。
      const [t, r, n, cs] = await Promise.all([
        queries.tasks(),
        queries.roles({ includeDeleted: true }),
        api.listActiveRuns(),
        queries.channels().catch(() => [] as Channel[]),
      ]);
      setTasks(t);
      setRoles(r);
      // 任务列表成功返回后才允许展示空态；同时清掉上一次的瞬时错误。
      setLoaded(true);
      setError(null);
      const activeSlugs = new Set(r.filter((role) => !role.deleted).map((role) => role.slug));
      setRuns(n.filter((run) => activeSlugs.has(run.role_slug)));
      setChannels(cs);
      const ids = t.map((task) => task.id);
      // 两个批量接口服务端上限都是 200；超过时分片并行取，避免 >200 条时
      // role-states 返回 422 被静默吞掉、后面任务卡永远没有角色状态。
      const chunks: string[][] = [];
      for (let i = 0; i < ids.length; i += 200) chunks.push(ids.slice(i, i + 200));
      const [summaryGroups, roleStateGroups, rt] = await Promise.all([
        Promise.all(chunks.map((chunk) =>
          api.getTaskStatusSummaries(chunk).catch(() => []))),
        Promise.all(chunks.map((chunk) =>
          api.getTaskRoleStatesBatch(chunk)
            .catch(() => ({ tasks: {} as Record<string, TaskRoleState[]> })))),
        api.listRoleRuntimes().catch(() => [] as RoleRuntimeStatus[]),
      ]);
      const summaries = summaryGroups.flat();
      const roleStateTasks: Record<string, TaskRoleState[]> = {};
      for (const group of roleStateGroups) Object.assign(roleStateTasks, group.tasks);
      setRoleRuntimes(rt);
      setTaskSummaries(new Map(summaries.map((s) => [s.task_id, s])));
      setTaskRoleStates(new Map(Object.entries(roleStateTasks).map(
        ([tid, rows]) => [tid, Object.fromEntries(rows.map((row) => [row.role_slug, row]))],
      )));
    } catch (e) {
      setError(String(e));
    }
  };

  const refreshActivity = () =>
    api.listAudit({ limit: 200 })
      .then((a) => setActivity((a as Record<string, unknown>[]).map(describe)))
      .catch(() => {});

  useEffect(() => {
    refresh();
    refreshActivity();
  }, []);

  useLiveRefresh(refresh, {
    topics: ["task", "tick", "run"],
    minGapMs: 2_000,
    tickMinGapMs: 15_000,
    pollMs: 30_000,
    initial: false,
    onEvent: (ev) => {
      if (ev.topic !== "task") return;
      const p = ev.payload as Record<string, unknown>;
      setActivity((prev) =>
        [
          { time: ev.at, role: null, task: String(p.id ?? ""), action: `任务 ${TASK_STATUS_META[String(p.status) as TaskStatus]?.label ?? p.status}` },
          ...prev,
        ].slice(0, 100)
      );
    },
  });

  const act = async (id: string, fn: () => Promise<unknown>) => {
    setBusy(id);
    setError(null);
    try {
      await fn();
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  const onDrop = async (target: TaskStatus) => {
    if (!dragId) return;
    const task = tasks.find((t) => t.id === dragId);
    setDragId(null);
    if (!task || task.status === target) return;
    await act(task.id, () => moveTask(task, target));
  };

  // 大厅固定展示全部未归档任务（归档由后端默认过滤）；频道内任务在频道页查看。
  // workflow 步骤不是 task，这里只展示高层任务。
  const boardTasksByStatus = useMemo(() => {
    const grouped = Object.fromEntries(
      TASK_STATUSES.map((status) => [status, [] as Task[]]),
    ) as Record<TaskStatus, Task[]>;
    for (const task of tasks) {
      if (task.parent_id) continue;
      // 派生「待人工确认」卡片进入「待评审」列；tasks.status 不变。
      grouped[lobbyColumnFor(task)]?.push(task);
    }
    return grouped;
  }, [tasks]);
  const tasksPhase = loadPhase({ loaded, error, count: tasks.length });
  const channelName = (id?: string | null) => {
    if (!id) return "未归属频道";
    return channels.find((c) => c.id === id)?.name ?? id.slice(0, 8);
  };

  // 右栏只保留最近 30 分钟的活动，且过滤心跳噪声；完整历史在 /activity。
  const cutoff = Date.now() - 30 * 60 * 1000;
  const recentActivity = activity
    .filter((a) => a.action !== "心跳" && a.action !== "删除"
      && a.time && new Date(a.time).getTime() >= cutoff)
    .slice(0, 20);

  return (
    <div className="lobby-page">
      <PageHeader
        kicker="MISSION BOARD"
        title="任务大厅"
        subtitle={`${activeRoles.length} 个角色 · ${visibleRuns.length} 个活跃会话`}
        actions={
          <>
            {panel.collapsed && (
              <button className="small" onClick={panel.toggle}>显示右栏</button>
            )}
            <button className="small" onClick={() =>
              act("archive-completed", () => api.archiveCompletedTasks())
            }>归档已完成</button>
            <button className="primary new-task-btn" onClick={() => setShowNew(true)}>
              <Icon name="plus" /> 新建任务
            </button>
          </>
        }
      />
      <p className="muted lobby-hint">
        全部未归档任务；选择参与成员后创建，多角色任务先由 Cindy 规划。
      </p>

      {error && <p className="error">{error}</p>}

      <div
        className={`lobby ${panel.collapsed ? "panel-collapsed" : ""}`}
        style={panel.style}
      >
        {/* 中栏：任务看板 */}
        <section className="lobby-main">
          <div className="kanban">
            {TASK_STATUSES.map((status) => {
              const columnTasks = boardTasksByStatus[status];
              const columnWindow = headWindow(columnTasks, cardLimit);
              return (
              <div
                key={status}
                className="kanban-col"
                onDragOver={(e) => e.preventDefault()}
                onDrop={() => onDrop(status)}
              >
                <h2>
                  {TASK_STATUS_META[status].label}
                  <span className="n">{columnTasks.length}</span>
                </h2>
                {columnWindow.visible.map((t) => {
                  const summary = taskSummaries.get(t.id);
                  const derived = isDerivedWaiting(t);
                  const reviewing = showsTaskReviewActions(t);
                  return (
                  <div
                    key={t.id}
                    className="card"
                    // 派生卡片不可拖拽：避免误拖到「完成」触发无效的任务级评审。
                    draggable={isTaskCardDraggable(t)}
                    onDragStart={() => setDragId(t.id)}
                    onDragEnd={() => setDragId(null)}
                  >
                    <a className="card-link" href={`/tasks/${t.id}`} draggable={false}>
                      <strong className="card-title" title={t.title}>{t.title}</strong>
                      <div className="card-meta">
                        {t.assignees?.length ? (
                          <span className="card-roles">
                            {t.assignees.map((slug) => (
                              <TaskRoleAvatar
                                key={slug}
                                task={t}
                                slug={slug}
                                roles={roles}
                                runtime={runtimeByRole.get(slug)}
                                relatedTaskIds={relatedTaskIds.get(t.id) ?? [t.id]}
                                workflow={summary?.workflow}
                                runStatus={summary?.run_statuses?.[slug]?.status
                                  ?? runStatusByTaskRole.get(`${t.id}:${slug}`)?.status}
                                serverStates={taskRoleStates.get(t.id)}
                              />
                            ))}
                          </span>
                        ) : t.assignee ? (
                          <span className="card-roles">
                            <TaskRoleAvatar
                              task={t}
                              slug={t.assignee}
                              roles={roles}
                              runtime={runtimeByRole.get(t.assignee)}
                              relatedTaskIds={relatedTaskIds.get(t.id) ?? [t.id]}
                              workflow={summary?.workflow}
                              runStatus={summary?.run_statuses?.[t.assignee]?.status
                                ?? runStatusByTaskRole.get(`${t.id}:${t.assignee}`)?.status}
                              serverStates={taskRoleStates.get(t.id)}
                            />
                          </span>
                        ) : (
                          <span className="muted">未指派</span>
                        )}
                      </div>
                      {t.tags?.length > 0 && (
                        <div
                          className="card-tags"
                          title={`标签：${t.tags.map((tag) => `#${tag}`).join(" ")}`}
                        >
                          {t.tags.slice(0, MAX_CARD_TAGS).map((tag) => (
                            <span className="card-tag" key={tag}>#{tag}</span>
                          ))}
                          {t.tags.length > MAX_CARD_TAGS && (
                            <span
                              className="card-tag card-tag-more"
                              aria-label={`另外 ${t.tags.length - MAX_CARD_TAGS} 个标签：${t.tags.slice(MAX_CARD_TAGS).join("、")}`}
                            >
                              +{t.tags.length - MAX_CARD_TAGS}
                            </span>
                          )}
                        </div>
                      )}
                      <div className="card-tags">
                        <span className="card-tag" title="所属频道"># {channelName(t.workspace_id)}</span>
                        <span className="card-tag" title={
                          t.knowledge_mode === "local" ? "任务级知识库（工作空间内）"
                            : t.knowledge_mode === "temp" ? "临时知识空间"
                              : "主题知识库"
                        }><Icon name="book" size={11} /> {t.repo || "临时知识"}</span>
                        {t.clarification_status === "in_progress" && (
                          <span className="card-tag" title="Cindy 正在澄清需求">
                            <Icon name="pencil" size={11} /> 澄清中
                          </span>
                        )}
                        {t.clarification_status === "confirmed" && (
                          <span className="card-tag" title="任务简报已确认">
                            <Icon name="check" size={11} /> 简报已确认
                          </span>
                        )}
                        {t.clarification_status === "stale" && (
                          <span className="card-tag" title="任务定义已变更，需重新点击「确认规划」">
                            <Icon name="alert" size={11} /> 简报待确认
                          </span>
                        )}
                      </div>
                      {t.updated_at && (
                        <div className="card-foot">
                          <time
                            dateTime={t.updated_at}
                            title={`${formatDateTime(t.updated_at)} · ${t.id}`}
                          >
                            {formatRelative(t.updated_at, now)}更新
                          </time>
                        </div>
                      )}
                    </a>
                    {reviewing && (
                      <div className="card-meta" style={{ marginTop: 2 }}>
                        <a className="badge review-flag" href="/inbox" draggable={false}
                          title="进入收件箱做任务级评审"><Icon name="clock" /> {TASK_REVIEW_BADGE}</a>
                      </div>
                    )}
                    {derived && (
                      <div className="card-meta" style={{ marginTop: 2, gap: 6, alignItems: "center" }}>
                        <span className="badge review-flag awaiting-human-flag"
                          title={`工作流仍在运行，等待你处理：${awaitingHumanReasonLabel(t.awaiting_human_reason)}`}>
                          <Icon name="clock" /> {awaitingHumanBadge(t.awaiting_human_reason)}
                        </span>
                        <a className="small button-like" href={awaitingHumanActionHref(t)}
                          draggable={false} title="打开待处理项">去确认</a>
                      </div>
                    )}
                    {status === "todo" && (t.assignees?.length ?? 0) > 0 && (
                      t.planning_active
                        || t.clarification_status === "in_progress"
                        || t.clarification_status === "stale" ? (
                        <div className="card-meta" style={{ marginTop: 2 }}>
                          <span className="muted">
                            {t.clarification_status === "in_progress"
                              ? "Cindy 正在澄清需求…"
                              : t.clarification_status === "stale"
                                ? "简报待重新确认"
                                : "Cindy 正在规划工作流…"}
                          </span>
                        </div>
                      ) : (
                        <div className="card-actions">
                          <button
                            className="small"
                            onClick={() => act(t.id, () => moveTask(t, "in_progress"))}
                            disabled={busy === t.id}
                            title={t.assignees.length >= 2
                              ? "先由 Cindy 澄清需求并规划工作流，批准后按依赖执行"
                              : "直接启动该角色执行"}
                          >{t.assignees.length >= 2
                              ? (t.clarification_status === "confirmed"
                                  ? "启动（Cindy 规划）"
                                  : t.clarification_status === "skipped"
                                    ? "启动（直接规划）"
                                    : "启动（Cindy 澄清）")
                              : "启动并执行"}</button>
                        </div>
                      )
                    )}
                    {status === "todo" && (t.assignees?.length ?? 0) === 0 && (
                      <div className="card-actions">
                        <button className="small"
                          onClick={() => act(t.id, () => moveTask(t, "in_progress"))}
                          disabled={busy === t.id}
                          title="0 角色任务先由 Cindy 分析并建议角色；与拖到「进行中」等价"
                        >启动（Cindy 分析）</button>
                      </div>
                    )}
                    {status === "in_progress" && (
                      <div className="card-actions">
                        <button className="small"
                          onClick={() => act(t.id, () => api.submitTask(t.id))}
                          disabled={busy === t.id}
                          title="与拖到「待评审」等价"
                        >提交评审</button>
                      </div>
                    )}
                    {reviewing && (
                      <div className="card-actions">
                        <button className="small" onClick={() => act(t.id, () => api.reviewTask(t.id, true))} disabled={busy === t.id}>通过</button>
                        <button className="small danger" onClick={() => act(t.id, () => api.reviewTask(t.id, false))} disabled={busy === t.id}>驳回</button>
                      </div>
                    )}
                  </div>
                  );
                })}
                {columnWindow.hidden > 0 && (
                  <button type="button" className="small kanban-more"
                    onClick={() => setCardLimit(growWindowLimit(
                      cardLimit, Math.max(...TASK_STATUSES.map(
                        (s) => boardTasksByStatus[s].length)), DEFAULT_LIST_STEP))}>
                    显示更多 {columnWindow.hidden} 张
                  </button>
                )}
                {columnTasks.length === 0 && tasksPhase === "loading" && (
                  <p className="muted kanban-empty">加载中…</p>
                )}
                {columnTasks.length === 0 && tasksPhase === "empty" && (
                  <p className="muted kanban-empty">暂无任务</p>
                )}
              </div>
              );
            })}
          </div>
        </section>

        <div
          className={`splitter ${panel.dragging ? "dragging" : ""}`}
          role="separator"
          aria-orientation="vertical"
          aria-label="调整右栏宽度"
          aria-valuemin={300}
          aria-valuemax={560}
          aria-valuenow={panel.width}
          tabIndex={0}
          onPointerDown={panel.onPointerDown}
          onKeyDown={panel.onKeyDown}
          onDoubleClick={panel.reset}
        />

        {/* 右栏：实时会话 + 最近活动（历史见 /activity） */}
        <section className="lobby-side" aria-hidden={panel.collapsed || undefined}>
          <div className="pane-head">
            <h2 className="pane-title">实时会话 · {visibleRuns.length}</h2>
            <button
              type="button"
              className="icon-btn"
              onClick={panel.toggle}
              aria-label="折叠右栏"
              title="折叠右栏"
            >
              <Icon name="panel-right" />
            </button>
          </div>
          {visibleRuns.length === 0 && (
            <p className="muted">当前没有活跃会话。角色空闲时进程释放，不是故障。</p>
          )}
          {visibleRuns.map((r) => {
            const task = tasks.find((t) => t.id === r.task_id);
            const roleName = roles.find((x) => x.slug === r.role_slug)?.display_name ?? r.role_slug;
            const state = globalRoleState({
              runtime: runtimeByRole.get(r.role_slug),
              latestRunStatus: r.status,
            });
            const live = state.tone === "orange";
            return (
              <a key={r.id} className="run-card" href={`/runs/${r.id}`}
                title={`${state.label} · ${state.detail} · run ${runStatusLabel(r.status)}`}>
                <RoleAvatar
                  slug={r.role_slug}
                  name={roleName}
                  avatar={roles.find((x) => x.slug === r.role_slug)?.avatar}
                  color={roles.find((x) => x.slug === r.role_slug)?.avatar_color}
                  size={36}
                  tone={state.tone}
                  label={`${roleName} · ${state.label}`}
                />
                <div className="run-body">
                  <div className="run-title">
                    {roleName} · <span className={live ? "run-live" : "muted"}>{state.label}</span>
                  </div>
                  <div className="muted run-sub">
                    {task?.title ?? "无任务会话"} · {runStatusLabel(r.status)} · {fmtElapsed(r.started_at, now)}
                  </div>
                </div>
                <span className={`status-light ${state.tone}`} />
              </a>
            );
          })}

          <h2 className="pane-title activity-head">
            <span>最近活动（30 分钟）</span>
            <a className="muted history-link" href="/activity">全部历史 <Icon name="chevron-right" size={12} /></a>
          </h2>
          <ul className="activity">
            {recentActivity.length === 0 && <li className="muted">最近 30 分钟没有新活动。</li>}
            {recentActivity.map((a, i) => (
              <li key={i}>
                <div className="act-meta">
                  <span>{formatClock(a.time)}</span>
                  <span>{a.role ?? ""}</span>
                </div>
                <div className="act-body">
                  <span className={`badge badge-in_progress`}>{a.action}</span>
                  {a.task ? <a href={`/tasks/${a.task}`}>{a.task.slice(0, 8)}</a> : ""}
                </div>
              </li>
            ))}
          </ul>
        </section>
      </div>

      {showNew && (
        <NewTaskModal
          roles={roles}
          channels={channels}
          defaultChannelId={null}
          roleStatus={globalToneByRole}
          onClose={() => setShowNew(false)}
          onCreated={(task) => {
            setShowNew(false);
            refresh();
            navigate(`/tasks/${task.id}`); // 创建后直接进入任务会话
          }}
        />
      )}
    </div>
  );
}
