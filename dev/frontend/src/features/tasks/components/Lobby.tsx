import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Channel, type Role, type RoleRuntimeStatus, type RunSummary, type TaskListItem, type TaskRoleState, type TaskRoleStatusSummary } from "../../../app/api";
import { queries } from "../../../app/queries";
import { isPageVisible, useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { navigate } from "../../../router";
import { parseTime, useNow } from "../../../shared/ui/time";
import { usePanelLayout } from "../../../shared/ui/usePanelLayout";
import { NewTaskModal } from "./NewTaskModal";
import { KanbanColumn } from "./lobby/KanbanColumn";
import { TaskLedger } from "./lobby/TaskLedger";
import { TaskCard, type LobbyCardContext } from "./lobby/TaskCard";
import {
  DEFAULT_COLLAPSED_COLUMNS,
  columnMeta,
  workflowProgress,
  resolveCollapsed,
} from "./lobby/lobbyBoard";
import type { Appearance } from "../../../shared/ui/AppearanceSettings";
import { RoleAvatar } from "../../../shared/ui/RoleAvatar";
import { Icon } from "../../../shared/ui/Icon";
import { promptReviewFeedback } from "../model/reviewFeedback";
import { PageHeader } from "../../../shared/ui/ui";
import { globalRoleState, type StatusTone } from "../../../shared/domain/roleStatus";
import { runStatusLabel } from "../../../shared/domain/statusPresentation";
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
const layoutKeys = { c: "anvil.lobby.layout", d: "anvil.lobby.layout.d" };
function initialLayout(mode: Appearance) {
  try {
    const saved = localStorage.getItem(layoutKeys[mode]);
    if (saved === "board" || saved === "ledger") return saved === "ledger";
  } catch { /* 在当前页面内保留布局 */ }
  return mode === "c";
}

function fmtElapsed(start: string | null, now = Date.now()): string {
  const d = parseTime(start);
  if (!d) return "";
  const s = Math.max(0, Math.round((now - d.getTime()) / 1000));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  return `${Math.floor(s / 3600)}h${Math.floor((s % 3600) / 60)}m`;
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

export function Lobby({ appearance = "c" }: { appearance?: Appearance }) {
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
  const [layouts, setLayouts] = useState(() => ({ c: initialLayout("c"), d: initialLayout("d") }));
  const ledger = layouts[appearance];
  const preview = ledger || appearance === "d";
  const setLedger = (value: boolean) => {
    setLayouts(prev => ({ ...prev, [appearance]: value }));
    try { localStorage.setItem(layoutKeys[appearance], value ? "ledger" : "board"); }
    catch { /* 当前页面仍可切换 */ }
  };
  const [selectedId, setSelectedId] = useState<string>();
  const side = useRef<HTMLElement>(null);
  const listRequests = useRef(createRequestScope());
  const paging = useRef(false);
  const pendingRefresh = useRef(false);
  useEffect(() => () => listRequests.current.cancel(), []);
  const [showNew, setShowNew] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [channelsError, setChannelsError] = useState<string | null>(null);
  const [roleRuntimesError, setRoleRuntimesError] = useState<string | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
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
  const roleBySlug = useMemo(() => new Map(roles.map((r) => [r.slug, r])), [roles]);
  const taskById = useMemo(() => new Map(tasks.map((t) => [t.id, t])), [tasks]);
  const channelById = useMemo(() => new Map(channels.map((c) => [c.id, c.name])), [channels]);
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
      const ids = new Set([t.id]);
      for (const id of ids) {
        for (const child of children.get(id) ?? []) ids.add(child);
      }
      out.set(t.id, [...ids]);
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
    if (paging.current) {
      pendingRefresh.current = true;
      return;
    }
    const request = listRequests.current.begin();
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
      if (!request.isCurrent()) return;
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
      if (request.isCurrent()) setError(String(e));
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
    paging.current = pendingRefresh.current = false;
    setLoadingMore(false);
    setSelectedId(undefined);
    setDetailError(null);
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
    if (!nextCursor || paging.current) return;
    const request = listRequests.current.begin();
    paging.current = true;
    setLoadingMore(true);
    setError(null);
    try {
      const page = await queries.tasksPage(lobbyPageParams(viewRef.current, {
        limit: LOBBY_PAGE_SIZE,
        cursor: nextCursor,
      }));
      if (!request.isCurrent()) return;
      const merged = mergeTaskPage(tasksRef.current, page);
      tasksRef.current = merged;
      setTasks(merged);
      setNextCursor(page.next_cursor);
      setHasMore(page.has_more);
      setTotal(page.total);
      setDetailEpoch((epoch) => epoch + 1);
    } catch (e) {
      if (request.isCurrent()) setError(String(e));
    } finally {
      if (request.isCurrent()) {
        paging.current = false;
        setLoadingMore(false);
        if (pendingRefresh.current) {
          pendingRefresh.current = false;
          void refresh();
        }
      }
    }
  };

  useEffect(() => {
    // Hidden tabs do not fetch; the coordinator's visibility restore pulls once
    // when the page becomes visible again (#450).
    if (!isPageVisible()) return;
    refresh();
  }, []);

  useLiveRefresh(refresh, {
    scope: "page:lobby",
    topics: ["task", "tick", "run"],
    minGapMs: 2_000,
    tickMinGapMs: 15_000,
    pollMs: 30_000,
    initial: false,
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

  const contexts = useMemo(() => {
    const result = new Map<string, LobbyCardContext>();
    for (const id of visibleTaskIds) {
      const channel = taskById.get(id)?.workspace_id;
      result.set(id, {
        roleBySlug, runtimeByRole, runStatusByTaskRole, now,
        relatedTaskIds: relatedTaskIds.get(id) ?? [id],
        summary: taskSummaries.get(id),
        serverStates: taskRoleStates.get(id),
        channelLabel: channel ? channelById.get(channel) ?? channel.slice(0, 8) : "未归属频道",
      });
    }
    return result;
  }, [visibleTaskIds, taskById, roleBySlug, runtimeByRole, runStatusByTaskRole,
    now, relatedTaskIds, taskSummaries, taskRoleStates, channelById]);

  // Pin the preview. Live reordering must never retarget the action buttons.
  useEffect(() => {
    if (preview && !selectedId && visibleTaskIds.length) setSelectedId(visibleTaskIds[0]);
  }, [preview, selectedId, visibleTaskIds]);
  const selected = selectedId && contexts.has(selectedId) ? taskById.get(selectedId) : undefined;
  const progress = selected && workflowProgress(taskSummaries.get(selected.id));
  const select = useCallback((id: string) => {
    setSelectedId(id);
    if (panel.collapsed) panel.toggle();
    if (side.current) {
      side.current.scrollTop = 0;
      if (window.innerWidth < 1100) side.current.scrollIntoView?.({ block: "start" });
    }
  }, [panel.collapsed, panel.toggle]);
  const more = () => setCardLimit(growWindowLimit(cardLimit,
    Math.max(...TASK_STATUSES.map((s) => boardTasksByStatus[s].length)), DEFAULT_LIST_STEP));
  const renderCard = (task: TaskListItem, inBrief = false) => (
    <TaskCard
      key={task.id}
      task={task}
      busy={busy === task.id}
      draggable={!inBrief && !ledger && isTaskCardDraggable(task)}
      onPreview={!inBrief && appearance === "d" ? select : undefined}
      selected={!inBrief && appearance === "d" && selected?.id === task.id}
      context={contexts.get(task.id)!}
      onAction={onCardAction}
      onDragStart={() => setDragId(task.id)}
      onDragEnd={() => {
        setDragId(null);
        setDragAutoExpand(null);
      }}
    />
  );

  return (
    <div className="lobby-page" data-layout={ledger ? "ledger" : "board"}>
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
        <div className="layout-switch" role="group" aria-label="大厅布局">
          <button className="small" aria-pressed={ledger} onClick={() => setLedger(true)}>清单</button>
          <button className="small" aria-pressed={!ledger} onClick={() => setLedger(false)}>看板</button>
        </div>
      </div>
      <p className="muted lobby-hint">{LOBBY_VIEW_META[view].hint}</p>

      {error && <p className="error">{error}</p>}
      {channelsError && <p className="error">频道加载失败：{channelsError}</p>}
      {roleRuntimesError && <p className="error">角色运行时加载失败：{roleRuntimesError}</p>}
      {detailError && <p className="error">{detailError}</p>}
      <div
        className={`lobby ${panel.collapsed ? "panel-collapsed" : ""}`}
        style={panel.style}
      >
        {/* 中栏：任务看板 */}
        <section className="lobby-main">
          {ledger ? <TaskLedger key={view} groups={boardTasksByStatus} contexts={contexts}
            selected={selected?.id} limit={cardLimit} select={select} more={more}
            loading={tasksPhase === "loading"} /> : <div className="kanban">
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
                onShowMore={more}
                onDragEnterColumn={() => {
                  if (dragId && status === "done" && collapsedColumns.has("done")) {
                    setDragAutoExpand("done");
                  }
                }}
                onDrop={() => onDrop(status)}
                renderCard={task => renderCard(task)}
              />
            ))}
          </div>}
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

        <section ref={side} className="lobby-side" aria-hidden={panel.collapsed || undefined}>
          {preview && selectedId && !selected && loaded && (
            <p className="muted">所选任务已离开当前清单，请重新选择。</p>
          )}
          {preview && selected && !panel.collapsed && (
            <section className="task-brief" aria-label="任务摘录">
              <h2>任务摘录 <code title={selected.id}>{selected.id.slice(0, 8)}</code></h2>
              {renderCard(selected, true)}
              <div className="brief-links">
                <a href={"/tasks/" + selected.id} className="brief-open">任务详情 ↗</a>
                <a href={"/tasks/" + selected.id + "?tab=workflow"}>工作流 ↗</a>
                {progress && <span>步骤 {progress.done} / {progress.total}</span>}
              </div>
            </section>
          )}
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
            const task = r.task_id ? taskById.get(r.task_id) : undefined;
            const roleName = roleBySlug.get(r.role_slug)?.display_name ?? r.role_slug;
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
                  avatar={roleBySlug.get(r.role_slug)?.avatar}
                  color={roleBySlug.get(r.role_slug)?.avatar_color}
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

          <a className="history-link" href="/activity">运行日志 <Icon name="chevron-right" size={12} /></a>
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
