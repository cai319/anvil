import { useEffect, useMemo, useRef, useState } from "react";
import { api, type Channel, type Role, type RoleRuntimeStatus, type RunSummary, type TaskListItem, type TaskRoleState, type TaskRoleStatusSummary } from "../../../app/api";
import { queries } from "../../../app/queries";
import { isPageVisible, useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { navigate } from "../../../router";
import { formatClock, parseTime, useNow } from "../../../shared/ui/time";
import { usePanelLayout } from "../../../shared/ui/usePanelLayout";
import { NewTaskModal } from "./NewTaskModal";
import { KanbanColumn } from "./lobby/KanbanColumn";
import { TaskCard } from "./lobby/TaskCard";
import {
  DEFAULT_COLLAPSED_COLUMNS,
  columnMeta,
  resolveCollapsed,
} from "./lobby/lobbyBoard";
import { RoleAvatar } from "../../../shared/ui/RoleAvatar";
import { Icon } from "../../../shared/ui/Icon";
import { promptReviewFeedback } from "../model/reviewFeedback";
import { PageHeader } from "../../../shared/ui/ui";
import { globalRoleState, type StatusTone } from "../../../shared/domain/roleStatus";
import { TASK_STATUS_META, runStatusLabel } from "../../../shared/domain/statusPresentation";
import { isTaskCardDraggable, lobbyColumnFor } from "../model/awaitingHuman";
import { isTaskReviewStateConflict } from "../../../shared/api/errors";
import { classifyActionFailure } from "../../../shared/domain/actionOutcomes";
import { createMutationGate } from "../../../shared/data/mutationGuard";
import { createRequestScope } from "../../../shared/data/requestScope";
import {
  TASK_STATUSES,
  type RunStatus,
  type TaskStatus,
} from "../../../generated/statusVocabulary";
import { loadPhase } from "../../../shared/data/loadState";
import {
  DEFAULT_LIST_LIMIT,
  DEFAULT_LIST_STEP,
  growWindowLimit,
} from "../../../shared/data/listWindow";
import {
  LOBBY_PAGE_SIZE,
  LOBBY_VIEWS,
  LOBBY_VIEW_META,
  lobbyPageParams,
  mergeTaskPage,
  refreshLobbyLimit,
  visibleLobbyTaskIds,
  type LobbyView,
} from "./lobby/lobbyWindow";

const COLLAPSED_COLUMNS_KEY = "anvil.lobby.collapsedColumns";

function loadCollapsedColumns(): Set<TaskStatus> {
  try {
    return new Set(resolveCollapsed(localStorage.getItem(COLLAPSED_COLUMNS_KEY)));
  } catch {
    return new Set(DEFAULT_COLLAPSED_COLUMNS);
  }
}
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

async function moveTask(task: TaskListItem, target: TaskStatus,
                        opts?: { feedback?: string }): Promise<unknown> {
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
  if (s === "in_review" && target === "in_progress") {
    return api.reviewTask(task.id, false, opts);
  }
  if (s === "in_progress" && target === "todo") return api.unclaimTask(task.id);
  throw new Error(`不支持 ${s} -> ${target}`);
}

export function Lobby() {
  const [tasks, setTasks] = useState<TaskListItem[]>([]);
  const tasksRef = useRef<TaskListItem[]>([]);
  const [view, setView] = useState<LobbyView>("all");
  const viewRef = useRef<LobbyView>("all");
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [total, setTotal] = useState(0);
  const [loadingMore, setLoadingMore] = useState(false);
  const [detailEpoch, setDetailEpoch] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [roles, setRoles] = useState<Role[]>([]);
  const [channels, setChannels] = useState<Channel[]>([]);
  const [runs, setRuns] = useState<RunSummary[]>([]);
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
  const [channelsError, setChannelsError] = useState<string | null>(null);
  const [roleRuntimesError, setRoleRuntimesError] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [activityError, setActivityError] = useState<string | null>(null);
  const mutationGuardRef = useRef(createMutationGate());
  const [busy, setBusy] = useState<string | null>(null);
  const [dragId, setDragId] = useState<string | null>(null);
  const [cardLimit, setCardLimit] = useState(DEFAULT_LIST_LIMIT);
  const [collapsedColumns, setCollapsedColumns] = useState<Set<TaskStatus>>(loadCollapsedColumns);
  const [dragAutoExpand, setDragAutoExpand] = useState<TaskStatus | null>(null);
  const panel = usePanelLayout({ storageKey: "lobby" });
  const now = useNow(30_000); // 运行时长按系统当前时间刷新
  viewRef.current = view;
  tasksRef.current = tasks;

  useEffect(() => {
    try {
      localStorage.setItem(COLLAPSED_COLUMNS_KEY, JSON.stringify([...collapsedColumns]));
    } catch {
      // localStorage 不可用时忽略；折叠状态仍在本会话生效。
    }
  }, [collapsedColumns]);

  const runtimeByRole = useMemo(
    () => new Map(roleRuntimes.map((rt) => [rt.role_slug, rt])),
    [roleRuntimes],
  );
  const activeRoles = useMemo(
    () => roles.filter((role) => !role.deleted), [roles]);
  // 一个角色同一时刻只保留一个实时会话：优先当前上下文任务，其次最近创建的 run。
  // 已完成任务遗留的 suspended run 仍会留在数据库，但不再重复占据实时面板。
  const visibleRuns = useMemo(() => {
    const startedAt = (run: RunSummary) => new Date(run.started_at ?? 0).getTime();
    const byRole = new Map<string, RunSummary>();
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
      const currentView = viewRef.current;
      const [page, r, n, channelsResult, runtimesResult] = await Promise.all([
        queries.tasksPage(lobbyPageParams(currentView, {
          limit: refreshLobbyLimit(tasksRef.current.length),
        })),
        queries.roles({ includeDeleted: true }),
        queries.activeRuns(),
        queries.channels().then(
          (value) => ({ value, error: null as string | null }),
          (err) => ({ value: [] as Channel[], error: String(err) }),
        ),
        queries.roleRuntimes().then(
          (value) => ({ value, error: null as string | null }),
          (err) => ({ value: [] as RoleRuntimeStatus[], error: String(err) }),
        ),
      ]);
      // A view switch during the request wins; stale data must not overwrite it.
      if (viewRef.current !== currentView) return;
      tasksRef.current = page.items;
      setTasks(page.items);
      setNextCursor(page.next_cursor);
      setHasMore(page.has_more);
      setTotal(page.total);
      setRoles(r);
      // 任务列表成功返回后才允许展示空态；同时清掉上一次的瞬时错误。
      setLoaded(true);
      setError(null);
      const activeSlugs = new Set(r.filter((role) => !role.deleted).map((role) => role.slug));
      setRuns(n.filter((run) => activeSlugs.has(run.role_slug)));
      setChannels(channelsResult.value);
      setChannelsError(channelsResult.error);
      setRoleRuntimes(runtimesResult.value);
      setRoleRuntimesError(runtimesResult.error);
      setDetailEpoch((epoch) => epoch + 1);
    } catch (e) {
      setError(String(e));
    }
  };

  // 角色状态与状态摘要只请求当前渲染在列窗口内的任务 ID；历史/窗口外任务不拉。
  const visibleTaskIds = useMemo(
    () => visibleLobbyTaskIds(tasks, cardLimit),
    [tasks, cardLimit],
  );
  const visibleTaskIdsKey = visibleTaskIds.join(",");
  useEffect(() => {
    if (!loaded) return undefined;
    if (visibleTaskIds.length === 0) {
      setTaskSummaries(new Map());
      setTaskRoleStates(new Map());
      return undefined;
    }
    const ids = visibleTaskIds;
    const chunks: string[][] = [];
    for (let i = 0; i < ids.length; i += 200) chunks.push(ids.slice(i, i + 200));
    const scope = createRequestScope();
    const request = scope.begin();
    const requests = [
      ...chunks.map((chunk) => api.getTaskStatusSummaries(chunk)),
      ...chunks.map((chunk) => api.getTaskRoleStatesBatch(chunk)),
    ];
    Promise.allSettled(requests).then((results) => {
      if (!request.isCurrent()) return;
      const failures = results.filter(
        (result): result is PromiseRejectedResult => result.status === "rejected",
      );
      setDetailError(failures.length
        ? `任务状态摘要加载失败：${String(failures[0].reason)}`
        : null);
      const allowed = new Set(ids);
      const summaries = results
        .slice(0, chunks.length)
        .flatMap((result) => result.status === "fulfilled"
          ? result.value as import("../../../app/api").TaskRoleStatusSummary[]
          : []);
      const roleStateTasks: Record<string, TaskRoleState[]> = {};
      for (const result of results.slice(chunks.length)) {
        if (result.status !== "fulfilled") continue;
        Object.assign(roleStateTasks,
          (result.value as { tasks: Record<string, TaskRoleState[]> }).tasks);
      }
      setTaskSummaries(new Map(
        summaries
          .filter((summary) => allowed.has(summary.task_id))
          .map((summary) => [summary.task_id, summary]),
      ));
      setTaskRoleStates(new Map(
        Object.entries(roleStateTasks)
          .filter(([tid]) => allowed.has(tid))
          .map(([tid, rows]) => [
            tid, Object.fromEntries(rows.map((row) => [row.role_slug, row])),
          ]),
      ));
    });
    return () => {
      scope.cancel();
    };
    // visibleTaskIdsKey captures the id-set change; detailEpoch forces SSE refresh.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, visibleTaskIdsKey, detailEpoch]);

  const selectView = (next: LobbyView) => {
    if (next === view) return;
    viewRef.current = next;
    tasksRef.current = [];
    setView(next);
    setTasks([]);
    setLoaded(false);
    setNextCursor(null);
    setHasMore(false);
    setTotal(0);
    setCardLimit(DEFAULT_LIST_LIMIT);
    setError(null);
    if (next !== "active") {
      // History/archive views open the terminal columns so tasks are visible.
      setCollapsedColumns((prev) => {
        const opened = new Set(prev);
        opened.delete("done");
        opened.delete("closed");
        return opened;
      });
    }
    void refresh();
  };

  const loadMore = async () => {
    if (!nextCursor || loadingMore) return;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await queries.tasksPage(lobbyPageParams(viewRef.current, {
        limit: LOBBY_PAGE_SIZE,
        cursor: nextCursor,
      }));
      const merged = mergeTaskPage(tasksRef.current, page);
      tasksRef.current = merged;
      setTasks(merged);
      setNextCursor(page.next_cursor);
      setHasMore(page.has_more);
      setTotal(page.total);
      setDetailEpoch((epoch) => epoch + 1);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoadingMore(false);
    }
  };

  const refreshActivity = () =>
    api.listAudit({ limit: 200 })
      .then((a) => {
        setActivity((a as Record<string, unknown>[]).map(describe));
        setActivityError(null);
      })
      .catch((err) => setActivityError(String(err)));

  useEffect(() => {
    // Hidden tabs do not fetch; the coordinator's visibility restore pulls once
    // when the page becomes visible again (#450).
    if (!isPageVisible()) return;
    refresh();
    refreshActivity();
  }, []);

  useLiveRefresh(refresh, {
    scope: "page:lobby",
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
    if (!mutationGuardRef.current.begin(`lobby:${id}`)) return;
    setBusy(id);
    setError(null);
    try {
      await fn();
      await refresh();
    } catch (e) {
      if (isTaskReviewStateConflict(e)) {
        await refresh();
      } else {
        const failure = classifyActionFailure(e, { taskId: id });
        if (failure.severity !== "silent") setError(failure.message);
      }
    } finally {
      mutationGuardRef.current.end(`lobby:${id}`);
      setBusy(null);
    }
  };

  const onDrop = async (target: TaskStatus) => {
    if (!dragId) return;
    const task = tasks.find((t) => t.id === dragId);
    setDragId(null);
    setDragAutoExpand(null);
    if (!task || task.status === target) return;
    if (task.status === "in_review" && target === "in_progress") {
      const feedback = await promptReviewFeedback();
      if (feedback === null) return;
      await act(task.id, () => moveTask(task, target, { feedback }));
      return;
    }
    await act(task.id, () => moveTask(task, target));
  };

  // 大厅固定展示全部未归档任务（归档由后端默认过滤）；频道内任务在频道页查看。
  // workflow 步骤不是 task，这里只展示高层任务。
  const boardTasksByStatus = useMemo(() => {
    const grouped = Object.fromEntries(
      TASK_STATUSES.map((status) => [status, [] as TaskListItem[]]),
    ) as Record<TaskStatus, TaskListItem[]>;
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

  const columnMetas = useMemo(() => {
    const out = {} as Record<TaskStatus, ReturnType<typeof columnMeta>>;
    for (const status of TASK_STATUSES) {
      out[status] = columnMeta(boardTasksByStatus[status], now);
    }
    return out;
  }, [boardTasksByStatus, now]);

  const toggleColumn = (status: TaskStatus) => {
    setCollapsedColumns((prev) => {
      const next = new Set(prev);
      if (next.has(status)) next.delete(status);
      else next.add(status);
      return next;
    });
  };

  const onCardAction = (
    task: TaskListItem,
    action: "start" | "submit" | "approve" | "reject",
  ) => {
    if (action === "start") {
      act(task.id, () => moveTask(task, "in_progress"));
      return;
    }
    if (action === "submit") {
      act(task.id, () => api.submitTask(task.id));
      return;
    }
    if (action === "reject") {
      void (async () => {
        const feedback = await promptReviewFeedback();
        if (feedback === null) return;
        await act(task.id, () => api.reviewTask(task.id, false, { feedback }));
      })();
      return;
    }
    act(task.id, () => api.reviewTask(task.id, true));
  };

  const renderCard = (task: TaskListItem) => (
    <TaskCard
      key={task.id}
      task={task}
      busy={busy === task.id}
      draggable={isTaskCardDraggable(task)}
      context={{
        roles,
        runtimeByRole,
        relatedTaskIds: relatedTaskIds.get(task.id) ?? [task.id],
        summary: taskSummaries.get(task.id),
        runStatusByTaskRole,
        serverStates: taskRoleStates.get(task.id),
        now,
        channelLabel: channelName(task.workspace_id),
      }}
      onAction={onCardAction}
      onDragStart={() => setDragId(task.id)}
      onDragEnd={() => {
        setDragId(null);
        setDragAutoExpand(null);
      }}
    />
  );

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
      <div className="lobby-views" role="group" aria-label="任务视图">
        {LOBBY_VIEWS.map((option) => (
          <button
            key={option}
            type="button"
            className={`small${view === option ? " primary" : ""}`}
            aria-pressed={view === option}
            onClick={() => selectView(option)}
          >
            {LOBBY_VIEW_META[option].label}
          </button>
        ))}
      </div>
      <p className="muted lobby-hint">{LOBBY_VIEW_META[view].hint}</p>

      {error && <p className="error">{error}</p>}
      {channelsError && <p className="error">频道加载失败：{channelsError}</p>}
      {roleRuntimesError && <p className="error">角色运行时加载失败：{roleRuntimesError}</p>}
      {detailError && <p className="error">{detailError}</p>}
      {activityError && <p className="error">活动记录加载失败：{activityError}</p>}

      <div
        className={`lobby ${panel.collapsed ? "panel-collapsed" : ""}`}
        style={panel.style}
      >
        {/* 中栏：任务看板 */}
        <section className="lobby-main">
          <div className="kanban">
            {TASK_STATUSES.map((status) => (
              <KanbanColumn
                key={status}
                status={status}
                tasks={boardTasksByStatus[status]}
                collapsed={collapsedColumns.has(status) && dragAutoExpand !== status}
                meta={columnMetas[status]}
                cardLimit={cardLimit}
                loading={tasksPhase === "loading"}
                onToggle={() => toggleColumn(status)}
                onShowMore={() => setCardLimit(growWindowLimit(
                  cardLimit,
                  Math.max(...TASK_STATUSES.map((s) => boardTasksByStatus[s].length)),
                  DEFAULT_LIST_STEP,
                ))}
                onDragEnterColumn={() => {
                  if (dragId && status === "done" && collapsedColumns.has("done")) {
                    setDragAutoExpand("done");
                  }
                }}
                onDrop={() => onDrop(status)}
                renderCard={renderCard}
              />
            ))}
          </div>
          {hasMore && (
            <div className="lobby-load-more">
              <button
                type="button"
                className="small"
                disabled={loadingMore}
                onClick={loadMore}
              >
                {loadingMore
                  ? "加载中…"
                  : `加载更多（已加载 ${tasks.length} / ${total}）`}
              </button>
            </div>
          )}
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
