import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api, isOnboardingRole,
  type BoardDraft, type ClarificationState, type Delegation, type FindingSummary,
  type Role, type RunSummary, type Task, type TaskChild, type TaskDecision, type TaskDeliverables,
  type TaskDispatch, type TaskLeases, type TaskRoleState, type TimelineEvent, type Workflow,
  type WorkflowGraphResponse, type WorkflowHeaderInput, type WorkflowHistoryItem,
  type WorkflowMetrics, type WorkflowSlices, type WorkflowStep, type WorkflowSummary,
} from "../../../app/api";
import type {
  ExecutionCyclesResponse,
  ExecutionSlicesResponse,
} from "../../workflow/api/workflows";
import {
  shouldLoadWorkflowDetail, workflowSummaryFingerprint,
} from "../model/taskWorkflowRefresh";
import { queries } from "../../../app/queries";
import {
  isNotFound,
  isTaskReviewStateConflict,
  parseRevisionConflict,
} from "../../../shared/api/errors";
import { useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { matchesTaskEvent } from "../../../shared/live/refreshCoordinator";
import { isAbortError } from "../../../shared/api/requestControl";
import {
  buildTaskRefreshPlan, isTerminalTaskStatus, refreshCadence,
  type TaskRefreshPlan,
} from "../model/taskRefreshPlan";
import { roleStatusFromServer, taskRoleState } from "../../../shared/domain/roleStatus";
import type { RunStatus } from "../../../generated/statusVocabulary";
import { useRoleRuntimes } from "../../roles-runtime/hooks/useRoleRuntimes";
import { usePanelLayout } from "../../../shared/ui/usePanelLayout";
import { childFromDelegation, childFromDispatch } from "../components/ChildTaskCard";
import { CYCLE_TERM } from "../../workflow/model/sliceModel";
import { buildTaskDetailWorkflowViewModel } from "../model/taskWorkflowViewModel";
import {
  DEFAULT_TL_KIND, readInitialTaskRoute,
  type TaskTab, type TimelineFilter,
} from "../components/taskDetail/taskDetailHelpers";
import {
  EMPTY_TIMELINE_PAGE_STATE, TIMELINE_PAGE_SIZE,
  applyEarlierTimelinePage, applyLatestTimelinePage,
  applyTimelineDeltaPage, latestTimelineEventKey,
  type TimelinePageState,
} from "../model/taskTimelinePage";
import { buildDecisionsById, buildRelatedTaskIds } from "../model/taskDetailSelectors";
import type {
  TaskDetailHeaderModel,
  TaskDetailSideModel,
  TaskRoleLive,
} from "../model/taskDetailModels";

function readHighlightKey(): string | null {
  try {
    return new URLSearchParams(window.location.search).get("highlight");
  } catch {
    return null;
  }
}

export function useTaskDetailData(id: string) {
  const initialRoute = useRef(readInitialTaskRoute()).current;
  const [task, setTask] = useState<Task | null>(null);
  const [clarification, setClarification] = useState<ClarificationState | null>(null);
  const [timeline, setTimeline] = useState<TimelineEvent[]>([]);
  const [timelinePaging, setTimelinePaging] = useState<{
    nextCursor: string | null; hasMore: boolean; loadingEarlier: boolean;
  }>({ nextCursor: null, hasMore: false, loadingEarlier: false });
  const timelineStateRef = useRef<TimelinePageState>(EMPTY_TIMELINE_PAGE_STATE);
  const timelineIdRef = useRef(id);
  timelineIdRef.current = id;
  const timelineLoadingRef = useRef(false);
  const applyTimelineState = useCallback((next: TimelinePageState) => {
    timelineStateRef.current = next;
    setTimeline(next.events);
    setTimelinePaging({
      nextCursor: next.nextCursor,
      hasMore: next.hasMore,
      loadingEarlier: false,
    });
  }, []);
  const [roles, setRoles] = useState<Role[]>([]);
  const [assignee, setAssignee] = useState("");
  const [comment, setComment] = useState("");
  const [descOpen, setDescOpen] = useState(false);
  const [descOverflow, setDescOverflow] = useState(false);
  const [mention, setMention] = useState<{ start: number; query: string } | null>(null);
  const [mentionIndex, setMentionIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const blurTimerRef = useRef<number | null>(null);
  useEffect(() => {
    return () => {
      if (blurTimerRef.current != null) window.clearTimeout(blurTimerRef.current);
    };
  }, []);
  const descRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<string | null>(null);
  const [revisionNotice, setRevisionNotice] = useState<string | null>(null);
  const [gone, setGone] = useState(false);
  const [drafts, setDrafts] = useState<BoardDraft[]>([]);
  const [dispatchNote, setDispatchNote] = useState<string | null>(null);
  const [tab, setTab] = useState<TaskTab>(initialRoute.tab);
  const [runtimeFocus, setRuntimeFocus] = useState<{ role: string; sliceKey: string | null } | null>(null);
  const [findingSummary, setFindingSummary] = useState<FindingSummary | null>(null);
  const [tlKind, setTlKind] = useState<TimelineFilter>(DEFAULT_TL_KIND);
  const threadRef = useRef<HTMLElement>(null);
  // ?highlight=activity-<id> 从收件箱深链进入：不要先滚到底，否则会把
  // 目标 @human 消息顶走，导致定位不准确。
  const [highlightKey, setHighlightKey] = useState<string | null>(
    readHighlightKey);
  const highlightRequested = highlightKey !== null;
  const highlightKeyRef = useRef(highlightKey);
  const pinnedRef = useRef(!highlightRequested);          // 用户是否停留在底部
  const initialScrollRef = useRef(!highlightRequested);   // 刚打开任务/切回会话时强制滚到底
  const autoScrollingRef = useRef(false);  // 程序化滚动期间忽略 onScroll 的“用户滚动”判定
  useEffect(() => {
    highlightKeyRef.current = highlightKey;
  }, [highlightKey]);
  useEffect(() => {
    const onPop = () => setHighlightKey(readHighlightKey());
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);
  const finishHighlight = useCallback(() => {
    try {
      const url = new URL(window.location.href);
      url.searchParams.delete("highlight");
      window.history.replaceState({}, "", url);
    } catch {
      // 地址栏同步失败不影响定位结果
    }
    const el = threadRef.current;
    if (el) {
      pinnedRef.current =
        el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    }
    initialScrollRef.current = false;
    setHighlightKey(null);
  }, []);
  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [workflowSummary, setWorkflowSummary] = useState<WorkflowSummary | null>(null);
  const [workflowHistory, setWorkflowHistory] = useState<WorkflowHistoryItem[]>([]);
  const [viewingWorkflow, setViewingWorkflow] = useState<Workflow | null>(null);
  const [workflowLoaded, setWorkflowLoaded] = useState(false);
  const [workflowError, setWorkflowError] = useState<string | null>(null);
  const [workflowMetrics, setWorkflowMetrics] = useState<WorkflowMetrics | null>(null);
  const [workflowSlices, setWorkflowSlices] = useState<WorkflowSlices | null>(null);
  const [executionCycles, setExecutionCycles] = useState<ExecutionCyclesResponse | null>(null);
  const [executionSlices, setExecutionSlices] = useState<ExecutionSlicesResponse | null>(null);
  const [executionLoading, setExecutionLoading] = useState(false);
  const [executionError, setExecutionError] = useState<string | null>(null);
  const executionReqRef = useRef(0);
  const [graphDiff, setGraphDiff] = useState<WorkflowGraphResponse | null>(null);
  const [taskLeases, setTaskLeases] = useState<TaskLeases | null>(null);
  const workflowReqRef = useRef(0);
  const workflowDetailReqRef = useRef(0);
  const workflowDetailsReqRef = useRef(0);
  const workflowSummaryRef = useRef<WorkflowSummary | null>(null);
  const workflowDetailFpRef = useRef<string | null>(null);
  const viewingWorkflowRef = useRef<Workflow | null>(null);
  const workflowOnDemandRef = useRef<{ key: string; promise: Promise<void> } | null>(null);
  const [reserveInput, setReserveInput] = useState("");
  const [reviewStep, setReviewStep] = useState<WorkflowStep | null>(null);
  const [delegations, setDelegations] = useState<Delegation[]>([]);
  const [dispatches, setDispatches] = useState<TaskDispatch[]>([]);
  const [children, setChildren] = useState<TaskChild[]>([]);
  const [deliverables, setDeliverables] = useState<TaskDeliverables | null>(null);
  // 交付件单独的三态：null 既可能是“还没加载”，也可能是“加载失败”，
  // 必须用 loaded/error 区分，避免把加载中误显示成空态。
  const [deliverablesLoaded, setDeliverablesLoaded] = useState(false);
  const [deliverablesError, setDeliverablesError] = useState<string | null>(null);
  const [plannerActive, setPlannerActive] = useState(false);
  const [planningActive, setPlanningActive] = useState(false);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [wfView, setWfView] = useState<"graph" | "list" | "exec">("graph");
  const [roleStates, setRoleStates] = useState<Record<string, TaskRoleState>>({});
  const [decisions, setDecisions] = useState<TaskDecision[]>([]);
  const [busy, setBusy] = useState(false);
  // 角色运行时只服务于会话页侧栏；其它页签不拉取，运行时页由 RoleSessions 自己拉。
  const { slugs: liveSlugs, runtimes: roleRuntimes } = useRoleRuntimes(task, {
    enabled: tab === "chat",
    terminal: isTerminalTaskStatus(task?.status),
  });
  const panel = usePanelLayout({ storageKey: "task" });

  // 刷新计划读取“当前”页签与任务状态，但不必因此重建 SSE 订阅。
  const tabRef = useRef(tab);
  tabRef.current = tab;
  const taskRef = useRef(task);
  taskRef.current = task;
  const rolesRef = useRef(roles);
  rolesRef.current = roles;
  // 首次可见加载补齐所有页签徽标数据；之后只按当前页签刷新。
  const bootstrapPendingRef = useRef(true);

  workflowSummaryRef.current = workflowSummary;
  viewingWorkflowRef.current = viewingWorkflow;
  const currentWorkflow = workflow
    && (!workflowSummary || workflow.id === workflowSummary.id)
    ? workflow : null;
  const displayWorkflow = viewingWorkflow ?? currentWorkflow;
  const isViewingHistory = Boolean(viewingWorkflow);
  const displayWorkflowId = displayWorkflow?.id ?? "";
  const workflowHeader: WorkflowHeaderInput | null = workflowSummary ?? workflow;
  const workflowSummaryVersion = workflowSummaryFingerprint(workflowSummary);
  const currentWorkflowVersion = isViewingHistory ? "" : workflowSummaryVersion;
  // 唯一工作流视图模型（#436/#437）：slices 优先，内部 legacy fallback；
  // 执行看板读模型只作为同一 ViewModel 的 execution 段并入。
  const workflowViewModel = useMemo(
    () => buildTaskDetailWorkflowViewModel(
      displayWorkflow, workflowSlices,
      { cycles: executionCycles, slices: executionSlices },
    ),
    [workflowSlices, displayWorkflow, executionCycles, executionSlices],
  );

  const refreshExecution = useCallback(async (signal?: AbortSignal): Promise<void> => {
    const wid = displayWorkflowId;
    if (!wid) return;
    const req = ++executionReqRef.current;
    setExecutionLoading(true);
    setExecutionError(null);
    try {
      const [cycleRows, sliceRows] = await Promise.all([
        queries.executionCycles(id, wid, undefined, { signal }),
        queries.executionSlices(id, wid, undefined, { signal }),
      ]);
      if (req !== executionReqRef.current) return;
      setExecutionCycles(cycleRows);
      setExecutionSlices(sliceRows);
    } catch (err) {
      if (req !== executionReqRef.current || isAbortError(err)) return;
      setExecutionError(String(err));
    } finally {
      if (req === executionReqRef.current) setExecutionLoading(false);
    }
  }, [displayWorkflowId, id]);

  // 执行看板只在看板视图激活时加载；切走/换工作流或摘要变化时刷新。
  useEffect(() => {
    executionReqRef.current += 1;
    setExecutionCycles(null);
    setExecutionSlices(null);
    setExecutionError(null);
    setExecutionLoading(false);
    if (!displayWorkflowId || tab !== "workflow" || wfView !== "exec") return undefined;
    const controller = new AbortController();
    void refreshExecution(controller.signal);
    return () => controller.abort();
  }, [displayWorkflowId, currentWorkflowVersion, tab, wfView, refreshExecution]);

  // #448：轮询只拉紧凑摘要；完整定义、历史/租约与切片按需加载。
  const refreshWorkflowSummary = useCallback((signal?: AbortSignal) => {
    const req = ++workflowReqRef.current;
    return queries.taskWorkflowSummary(id, { signal })
      .then((summary) => {
        if (req !== workflowReqRef.current) return;
        const previous = workflowSummaryRef.current;
        workflowSummaryRef.current = summary;
        setWorkflowSummary(summary);
        setWorkflowLoaded(true);
        setWorkflowError(null);
        if (!previous || previous.id !== summary.id) {
          // 新执行替换旧执行：旧的完整详情已不对应当前 workflow。
          workflowDetailFpRef.current = null;
          setWorkflow((prev) => (prev && prev.id !== summary.id ? null : prev));
        }
      })
      .catch((e) => {
        if (req !== workflowReqRef.current) return;
        if (isAbortError(e)) return;
        setWorkflowLoaded(true);
        if (isNotFound(e)) {
          workflowSummaryRef.current = null;
          workflowDetailFpRef.current = null;
          setWorkflowSummary(null);
          setWorkflow(null);
          setWorkflowError(null);
        } else {
          setWorkflowError(String(e));
        }
      });
  }, [id]);

  const refreshWorkflowDetail = useCallback((signal?: AbortSignal, force = false) => {
    const req = ++workflowDetailReqRef.current;
    const fp = workflowSummaryFingerprint(workflowSummaryRef.current);
    return queries.taskWorkflowDetail(id, {
      signal, maxAgeMs: force ? -1 : undefined,
    })
      .then((wf) => {
        if (req !== workflowDetailReqRef.current) return;
        const summary = workflowSummaryRef.current;
        if (summary && summary.id !== wf.id) return;
        setWorkflow(wf);
        workflowDetailFpRef.current = fp || null;
        setWorkflowError(null);
      })
      .catch((e) => {
        if (req !== workflowDetailReqRef.current || isAbortError(e)) return;
        if (isNotFound(e)) {
          workflowDetailFpRef.current = null;
          setWorkflow(null);
        } else {
          setWorkflowError(String(e));
        }
      });
  }, [id]);

  const refreshWorkflowHistory = useCallback((signal?: AbortSignal, force = false) => {
    const req = ++workflowDetailsReqRef.current;
    const read = { signal, maxAgeMs: force ? -1 : undefined };
    return Promise.all([
      queries.taskWorkflowHistory(id, read).then((items) => {
        if (req === workflowDetailsReqRef.current) setWorkflowHistory(items);
      }).catch((e) => {
        if (isAbortError(e)) return;
        if (req === workflowDetailsReqRef.current) setWorkflowHistory([]);
      }),
      queries.taskLeases(id, read).then((leases) => {
        if (req === workflowDetailsReqRef.current) setTaskLeases(leases);
      }).catch((e) => {
        if (isAbortError(e)) return;
        if (req === workflowDetailsReqRef.current) setTaskLeases(null);
      }),
    ]);
  }, [id]);

  const refreshWorkflowOnDemand = useCallback((force = false, signal?: AbortSignal): Promise<void> => {
    const summary = workflowSummaryRef.current;
    if (!shouldLoadWorkflowDetail({
      summary,
      loadedFingerprint: workflowDetailFpRef.current,
      tab: tabRef.current,
      isViewingHistory: Boolean(viewingWorkflowRef.current),
      force,
    })) return Promise.resolve();
    const fp = workflowSummaryFingerprint(summary);
    const key = `${force ? "force:" : ""}${fp}`;
    const inFlight = workflowOnDemandRef.current;
    if (inFlight && inFlight.key === key) return inFlight.promise;
    const promise = Promise.all([
      refreshWorkflowDetail(signal, force),
      refreshWorkflowHistory(signal, force),
    ]).then(() => undefined).finally(() => {
      if (workflowOnDemandRef.current?.promise === promise) {
        workflowOnDemandRef.current = null;
      }
    });
    workflowOnDemandRef.current = { key, promise };
    return promise;
  }, [refreshWorkflowDetail, refreshWorkflowHistory]);

  // 供用户动作/评审抽屉复用：先刷新摘要，再在需要时强制加载完整详情。
  const refreshWorkflow = useCallback(
    (): Promise<void> => refreshWorkflowSummary()
      .then(() => refreshWorkflowOnDemand(true)),
    [refreshWorkflowSummary, refreshWorkflowOnDemand],
  );

  useEffect(() => {
    if (!displayWorkflow) {
      setWorkflowMetrics(null);
      setGraphDiff(null);
      setWorkflowSlices(null);
      return;
    }
    // 指标/图/切片只服务工作流页签与历史查看；其它页签不挂载这些请求。
    if (tab !== "workflow" && !isViewingHistory) return;
    let alive = true;
    const controller = new AbortController();
    const { signal } = controller;
    const wid = displayWorkflow.id;
    queries.workflowMetrics(id, wid, { signal })
      .then((m) => alive && setWorkflowMetrics(m))
      .catch((e) => { if (alive && !isAbortError(e)) setWorkflowMetrics(null); });
    queries.workflowGraph(id, wid, "diff", { signal })
      .then((d) => alive && setGraphDiff(d))
      .catch((e) => { if (alive && !isAbortError(e)) setGraphDiff(null); });
    queries.workflowSlices(id, wid, { signal })
      .then((s) => alive && setWorkflowSlices(s))
      .catch((e) => { if (alive && !isAbortError(e)) setWorkflowSlices(null); });
    return () => { alive = false; controller.abort(); };
  }, [id, displayWorkflow?.id, displayWorkflow?.updated_at, tab, isViewingHistory,
      currentWorkflowVersion]);

  // 进入工作流页签、摘要变化或从历史执行返回当前执行时，按需补拉完整详情。
  useEffect(() => {
    if (gone || tab !== "workflow" || viewingWorkflow) return;
    if (!workflowSummaryRef.current) return;
    void refreshWorkflowOnDemand();
  }, [tab, viewingWorkflow, workflowSummaryVersion, gone,
      refreshWorkflowOnDemand]);

  /** 统一子任务投影；旧后端无 /children 时回退到两个旧端点。 */
  const refreshChildren = useCallback(() => {
    const apply = (items: TaskChild[]) => {
      setChildren(items);
      setDelegations(items
        .filter((c) => c.relation_type === "delegation")
        .map((c) => c.raw as Delegation));
      setDispatches(items
        .filter((c) => c.relation_type === "dispatch")
        .map((c) => c.raw as TaskDispatch));
    };
    return api.listTaskChildrenUnified(id)
      .then((res) => apply(res.items))
      .catch(() => Promise.all([
        api.listTaskDelegations(id).catch(() => []),
        api.listDispatches(id).catch(() => []),
      ]).then(([delegationRows, dispatchRows]) => {
        setDelegations(delegationRows);
        setDispatches(dispatchRows);
        setChildren([
          ...delegationRows.map(childFromDelegation),
          ...dispatchRows.map(childFromDispatch),
        ]);
      }));
  }, [id]);

  const refreshDrafts = useCallback(
    () => api.listDrafts(id).then(setDrafts).catch(() => setDrafts([])),
    [id],
  );

  const refreshDeliverables = useCallback(
    () => api.getTaskDeliverables(id)
      .then((next) => {
        setDeliverables(next);
        setDeliverablesLoaded(true);
        setDeliverablesError(null);
      })
      .catch((e) => {
        // 失败时保留上一次成功的数据，只记录错误；首次失败仍保持 loaded=false，
        // 交给界面展示错误态而不是空态。
        setDeliverablesError(String(e));
      }),
    [id],
  );

  const refreshRoleStates = useCallback(
    (signal?: AbortSignal) => queries.taskRoleStates(id, { signal }).then((res) => {
      setRoleStates(Object.fromEntries(res.roles.map((r) => [r.role_slug, r])));
    }).catch((e) => {
      if (!isAbortError(e)) setRoleStates({});
    }),
    [id],
  );

  /** 由 runs 派生“规划中/规划已暂停”状态；与任务本体分开，便于按页签取数。 */
  const applyRuns = useCallback((t: Task, nextRuns: RunSummary[]) => {
    setRuns(nextRuns);
    const active = new Set<RunStatus>([
      "created", "projecting", "running", "submitted", "reviewing", "suspended",
    ]);
    const rolesNow = rolesRef.current;
    const onboarding = new Set(rolesNow.filter(isOnboardingRole).map((r) => r.slug));
    setPlannerActive(nextRuns.some((r) => active.has(r.status)
      && (r.role_slug === t.planner || r.role_slug === "cindy"
        || onboarding.has(r.role_slug))));
    // suspended 的 planner run 通常已经产出草案、在等人工审批；
    // 不能继续把简报卡显示成「Cindy 正在规划」。
    const planningNow = new Set<RunStatus>(["created", "projecting", "running"]);
    setPlanningActive(nextRuns.some((r) => planningNow.has(r.status)
      && r.origin !== "clarify"
      && (r.role_slug === t.planner || r.role_slug === "cindy"
        || onboarding.has(r.role_slug))));
  }, []);

  /**
   * 会话页数据：时间线增量（after_id，溢出时回退最近一页）、runs 摘要、
   * 澄清、决策与草稿。时间线请求可随 signal 取消，过期结果不会覆盖新任务。
   */
  const refreshChat = useCallback((t: Task, signal?: AbortSignal) => {
    const current = timelineStateRef.current;
    const anchor = latestTimelineEventKey(current.events);
    const loadTimeline = async (): Promise<{
      page: Awaited<ReturnType<typeof api.getTaskTimeline>>;
      incremental: boolean;
    }> => {
      if (!anchor) {
        const page = await queries.taskTimeline(id, {
          limit: TIMELINE_PAGE_SIZE, signal,
        });
        return { page, incremental: false };
      }
      const delta = await queries.taskTimeline(id, {
        limit: TIMELINE_PAGE_SIZE, after_id: anchor, signal,
      });
      if (!delta.has_more) return { page: delta, incremental: true };
      // More newer rows than one delta page: refetch the latest page so no
      // rows are skipped and the older-history cursor stays truthful.
      const latest = await queries.taskTimeline(id, {
        limit: TIMELINE_PAGE_SIZE, signal,
      });
      return { page: latest, incremental: false };
    };
    // 每个资源独立落地：大时间线/慢请求不会阻塞简报、runs、决策各自先渲染。
    const expectedId = timelineIdRef.current;
    return Promise.all([
      loadTimeline().then((timelineResult) => {
        if (timelineIdRef.current !== expectedId) return;
        applyTimelineState(timelineResult.incremental
          ? applyTimelineDeltaPage(timelineStateRef.current, timelineResult.page)
          : applyLatestTimelinePage(timelineStateRef.current, timelineResult.page));
      }),
      queries.taskRuns(id, { signal }).then((nextRuns) => {
        if (timelineIdRef.current !== expectedId) return;
        applyRuns(t, nextRuns);
      }),
      api.getClarification(id).then((clarificationState) => {
        if (timelineIdRef.current === expectedId) setClarification(clarificationState);
      }).catch(() => {
        if (timelineIdRef.current === expectedId) setClarification(null);
      }),
      api.listTaskDecisions(id).then((decisionsState) => {
        if (timelineIdRef.current === expectedId) setDecisions(decisionsState);
      }).catch(() => {
        if (timelineIdRef.current === expectedId) setDecisions([]);
      }),
      refreshDrafts(),
    ]).then(() => undefined);
  }, [id, applyRuns, refreshDrafts, applyTimelineState]);

  /** 向更早加载一页时间线（按游标；不重拉完整历史）。 */
  const loadEarlierTimeline = useCallback(async () => {
    const targetId = id;
    const current = timelineStateRef.current;
    if (!current.hasMore || !current.nextCursor || timelineLoadingRef.current) return;
    timelineLoadingRef.current = true;
    setTimelinePaging((prev) => ({ ...prev, loadingEarlier: true }));
    try {
      const earlier = await api.getTaskTimeline(targetId, {
        limit: TIMELINE_PAGE_SIZE, cursor: current.nextCursor,
      });
      if (timelineIdRef.current !== targetId) return;
      applyTimelineState(
        applyEarlierTimelinePage(timelineStateRef.current, earlier));
    } finally {
      timelineLoadingRef.current = false;
      if (timelineIdRef.current === targetId) {
        setTimelinePaging((prev) => ({ ...prev, loadingEarlier: false }));
      }
    }
  }, [id, applyTimelineState]);

  /** 问题板 summary：未启用时清空，避免残留旧徽标。 */
  const refreshFindingSummary = useCallback((t: Task) => {
    if (!t.issue_board_enabled) {
      setFindingSummary(null);
      return Promise.resolve();
    }
    return api.getFindingSummary(id).then(setFindingSummary)
      .catch(() => setFindingSummary(null));
  }, [id]);

  /**
   * 执行一个刷新计划：任务本体总是拉，其余分组按计划合并进同一个 Promise.all。
   * 这样一次刷新只发当前页签真正需要的请求，且同一数据不会被重复请求。
   */
  const runRefresh = useCallback((plan: TaskRefreshPlan, signal?: AbortSignal) => api.getTask(id)
    .then((t) => {
      setTask(t);
      // 一次成功的加载必须清掉旧的瞬时错误，页面不能永久停在错误态。
      setError(null);
      setGone(false);
      const jobs: Promise<unknown>[] = [];
      if (plan.chat) jobs.push(refreshChat(t, signal));
      if (plan.workflow) {
        // 轮询先拿紧凑摘要；完整详情只在工作流页签且摘要变化/首次查看时按需拉取。
        jobs.push(refreshWorkflowSummary(signal).then(() => (
          plan.workflowDetails ? refreshWorkflowOnDemand(false, signal) : undefined
        )));
      } else if (plan.workflowDetails) {
        jobs.push(refreshWorkflowOnDemand(false, signal));
      }
      if (plan.deliverables) jobs.push(refreshDeliverables());
      if (plan.children) jobs.push(refreshChildren());
      if (plan.roleStates) jobs.push(refreshRoleStates(signal));
      if (plan.findings) jobs.push(refreshFindingSummary(t));
      return Promise.all(jobs).then(() => t);
    })
    .catch((e) => {
      if (isAbortError(e)) return null; // 过期/被取消的请求直接丢弃
      // 任务被删除：停止轮询（不再被 SSE tick 唤醒），给出可返回大厅的提示
      if (isNotFound(e)) setGone(true);
      else setError(String(e));
      return null;
    }),
  [id, refreshChat, refreshWorkflowSummary, refreshWorkflowOnDemand,
    refreshDeliverables, refreshChildren, refreshRoleStates, refreshFindingSummary]);

  /** 用户动作后的刷新：任务本体 + 当前页签数据。 */
  const refresh = useCallback(
    () => runRefresh(buildTaskRefreshPlan({
      tab: tabRef.current,
      issueBoardEnabled: taskRef.current?.issue_board_enabled,
    })),
    [runRefresh],
  );

  const scrollToBottom = useCallback((behavior: ScrollBehavior = "auto") => {
    const el = threadRef.current;
    if (!el) return;
    pinnedRef.current = true;
    autoScrollingRef.current = true;
    // 等一帧确保新消息已经完成布局，再滚到容器底部（不滚动整个页面）
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        el.scrollTo({ top: el.scrollHeight, behavior });
        window.setTimeout(() => { autoScrollingRef.current = false; },
                          behavior === "smooth" ? 500 : 80);
      });
    });
  }, []);

  const scrollToTop = useCallback(() => {
    const el = threadRef.current;
    if (!el) return;
    pinnedRef.current = false;  // 人为回到最早：暂停自动跟随，直到用户再次滚到底
    autoScrollingRef.current = true;
    el.scrollTo({ top: 0, behavior: "smooth" });
    window.setTimeout(() => { autoScrollingRef.current = false; }, 500);
  }, []);

  /** 角色列表：随 bootstrap 只拉一次。 */
  const loadMeta = useCallback(() => Promise.all([
    queries.roles({ includeDeleted: true }).then(setRoles).catch(() => {}),
  ]), []);

  /**
   * 可见刷新的唯一入口：
   * - 首次可见加载（bootstrap）补齐全量数据，保证页签徽标与首屏行为不变；
   * - 之后每次只按当前页签取数；
   * - 隐藏页签由 useLiveRefresh 统一拦截，切回前台再补拉。
   */
  const doRefresh = useCallback((ctx?: { signal?: AbortSignal }) => {
    const bootstrap = bootstrapPendingRef.current;
    if (bootstrap) bootstrapPendingRef.current = false;
    const jobs: Promise<unknown>[] = [runRefresh(buildTaskRefreshPlan({
      tab: tabRef.current,
      bootstrap,
      issueBoardEnabled: taskRef.current?.issue_board_enabled,
    }), ctx?.signal)];
    if (bootstrap) jobs.push(loadMeta());
    return Promise.all(jobs);
  }, [runRefresh, loadMeta]);

  const cadence = refreshCadence(task?.status);

  useEffect(() => {
    if (gone) return; // 任务已删除：不再刷新、不再订阅事件
    // 切换任务时丢弃上一个任务的 workflow 状态和未完成的旧请求。
    workflowReqRef.current += 1;
    workflowDetailReqRef.current += 1;
    workflowDetailsReqRef.current += 1;
    workflowSummaryRef.current = null;
    workflowDetailFpRef.current = null;
    viewingWorkflowRef.current = null;
    workflowOnDemandRef.current = null;
    setWorkflowSummary(null);
    setWorkflow(null);
    setViewingWorkflow(null);
    setWorkflowHistory([]);
    setWorkflowLoaded(false);
    setWorkflowError(null);
    setDeliverables(null);
    setDeliverablesLoaded(false);
    setDeliverablesError(null);
    setDescOpen(false);  // 切换任务时收起描述
    setDescOverflow(false);
    timelineLoadingRef.current = false;
    applyTimelineState(EMPTY_TIMELINE_PAGE_STATE);
    // 新任务的下一次刷新要做一次 bootstrap（补齐页签徽标）。
    bootstrapPendingRef.current = true;
  }, [id, gone, applyTimelineState]);

  useLiveRefresh(doRefresh, {
    enabled: !gone,
    initial: true,
    scope: `task:${id}`,
    resetKey: id,
    match: (ev) => {
      if (ev.topic === "task") {
        return matchesTaskEvent(
          { topic: ev.topic, payload: ev.payload as Record<string, unknown> },
          { taskId: id, version: taskRef.current?.updated_at ?? null },
        );
      }
      if (ev.topic === "tick") return !isTerminalTaskStatus(taskRef.current?.status);
      return false;
    },
    tickMinGapMs: cadence.tickMinGapMs,
    pollMs: cadence.pollMs,
  });

  // Deep link (?highlight=...) may target an event older than the latest page:
  // load earlier pages on demand until it is present (or history is exhausted).
  useEffect(() => {
    if (!highlightKey) return;
    if (timeline.some((ev) => ev.key === highlightKey)) return;
    const current = timelineStateRef.current;
    if (!current.hasMore || !current.nextCursor) return;
    void loadEarlierTimeline();
  }, [highlightKey, timeline, loadEarlierTimeline]);

  // 打开任务、切回「会话」或切换筛选时，默认显示最后一条消息。
  useEffect(() => {
    if (highlightKeyRef.current) return;
    pinnedRef.current = true;
    initialScrollRef.current = true;
    if (tab === "chat") {
      scrollToBottom("auto");
      // 线程已挂载时这次就是首次定位；清掉 initial，避免用户随后向上
      // 翻看历史时被下一条新消息强行拉回底部。
      if (threadRef.current) initialScrollRef.current = false;
    } else {
      setMention(null);  // 离开会话页签时关闭联想
    }
  }, [id, tab, tlKind, scrollToBottom]);

  const selectTab = useCallback((next: TaskTab) => {
    setTab(next);
    // 立刻更新，确保下面的请求按新页签取数（setState 要到下一帧才生效）。
    tabRef.current = next;
    const bootstrap = bootstrapPendingRef.current;
    bootstrapPendingRef.current = false;
    // 切换页签即拉该页签数据；未挂载的其它页签不再后台轮询。
    void runRefresh(buildTaskRefreshPlan({
      tab: next,
      bootstrap,
      issueBoardEnabled: taskRef.current?.issue_board_enabled,
    }));
    try {
      const url = new URL(window.location.href);
      if (next === "chat") url.searchParams.delete("tab");
      else url.searchParams.set("tab", next);
      url.searchParams.delete("finding");
      window.history.replaceState({}, "", url);
    } catch {
      // 地址栏同步失败不影响页签切换
    }
  }, [runRefresh]);

  // 问题板被关闭或任务未启用时，深链到 findings 的回退。
  useEffect(() => {
    if (tab === "findings" && task && !task.issue_board_enabled) setTab("chat");
  }, [tab, task?.issue_board_enabled]);

  // 新消息到达：只有用户本来就在底部（或首次加载）时才跟随滚动；
  // 用户主动向上翻看历史时不打断。
  useEffect(() => {
    if (tab !== "chat" || !task || task.id !== id) return;
    if (timeline.length === 0 || highlightKeyRef.current) return;
    if (initialScrollRef.current) {
      initialScrollRef.current = false;
      scrollToBottom("auto");
    } else if (pinnedRef.current) {
      scrollToBottom("smooth");
    }
  }, [timeline.length, tab, task?.id, id, scrollToBottom]);

  const onThreadScroll = useCallback(() => {
    if (autoScrollingRef.current) return;  // 程序化滚动不改写“用户是否在底部”
    const el = threadRef.current;
    if (!el) return;
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }, []);
  // 线程高度由 flex/视口计算，首帧时可能还没有最终高度；ResizeObserver 在拿到
  // 真实 clientHeight 后再滚到底，避免打开任务时停在最旧消息。
  useEffect(() => {
    if (tab !== "chat") return;
    const el = threadRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => {
      if (highlightKeyRef.current) return;
      if (initialScrollRef.current || pinnedRef.current) {
        el.scrollTop = el.scrollHeight;
        initialScrollRef.current = false;
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [tab, task?.id]);


  // 描述被 6 行截断时显示“展开全文”；用实际布局高度判断，避免按字符数误判。
  // 依赖 tab/panel.collapsed：侧栏在非会话页签或折叠时不在 DOM/不可见，
  // 仅在 description 变化时测量会漏掉“之后切回会话页签”的场景。
  useEffect(() => {
    if (tab !== "chat" || !task?.description) {
      if (!task?.description) setDescOverflow(false);
      return;
    }
    const el = descRef.current;
    if (!el) return;
    let frame = 0;
    let alive = true;
    const check = () => {
      const node = descRef.current;
      if (!node) return;
      // 侧栏折叠/尚未布局时保持上一次结果，避免把“看不见”误判成“没有溢出”。
      if (node.clientHeight === 0 && node.scrollHeight === 0) return;
      setDescOverflow(node.scrollHeight > node.clientHeight + 1);
    };
    check();
    // 字体加载/首帧布局可能晚于 effect，再补测一次。
    frame = window.requestAnimationFrame(check);
    document.fonts?.ready.then(() => { if (alive) check(); }).catch(() => {});
    const ro = new ResizeObserver(check);
    ro.observe(el);
    return () => {
      alive = false;
      window.cancelAnimationFrame(frame);
      ro.disconnect();
    };
  }, [task?.description, descOpen, tab, panel.collapsed]);

  const act = useCallback(async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    setRevisionNotice(null);
    try {
      await fn();
      await refresh();
    } catch (e) {
      const notice = parseRevisionConflict(e);
      if (notice) {
        // 修订 409 是页面内可恢复的状态提示；其他错误仍走整页错误。
        setRevisionNotice(notice);
        await Promise.all([refresh(), refreshDrafts(), refreshWorkflow()]);
      } else if (isTaskReviewStateConflict(e)) {
        // 任务已被另一入口通过/收口：刷新页面状态，不把重复评审显示成失败。
        setRevisionNotice("该任务已不在待评审状态，页面已刷新");
        await Promise.all([refresh(), refreshDrafts(), refreshWorkflow()]);
      } else {
        setError(String(e));
      }
    } finally {
      setBusy(false);
    }
  }, [refresh, refreshDrafts, refreshWorkflow]);

  // Slice 级决策：按 decision_id 映射状态与目标角色；答复带 decision_id 精确路由。
  const decisionsById = useMemo(
    () => buildDecisionsById(decisions),
    [decisions],
  );
  const answerDecision = useCallback((
    decisionId: string, answer: unknown, message: string, targetFallback?: string,
  ) => {
    // 决策列表可能尚未加载/请求失败；时间线里的发送角色是可用的兜底 target。
    // 后端仍会校验 decision 是否属于本任务且仍是 pending。
    const target = decisionsById[decisionId]?.role_slug || targetFallback;
    if (!target) return;
    void act(() => api.answerDecision(id, target, decisionId, message, answer));
  }, [decisionsById, act, id]);

  /** 任务信息面板统一取数：点灯、状态徽标、排队数、详情文案。 */
  const relatedTaskIds = useMemo(
    () => (task
      ? buildRelatedTaskIds(
        task.id,
        delegations.map((d) => d.id),
        dispatches.map((d) => d.target_task_id),
      )
      : []),
    [task, delegations, dispatches],
  );
  const roleLiveFor = useCallback((slug: string): TaskRoleLive => {
    const t = task!;
    const rt = roleRuntimes[slug];
    const ctxList = (rt?.contexts ?? []).filter((c) => c.task_id === t.id);
    const ctxHere = ctxList.find(
      (c) => c.context_key && rt?.context_key && c.context_key === rt.context_key,
    ) ?? ctxList.find(
      (c) => (c.cycle_key ?? null)
        === (rt?.context_cycle_key ?? null),
    ) ?? ctxList[0];
    const wfSlice = ctxList.length
      ? (ctxHere?.cycle_key ?? rt?.context_cycle_key ?? null)
      : undefined;
    // 优先展示角色此刻真正执行的 run；排队/尚未投递的新 run 只有启动头。
    const currentRun = rt?.current_run_id && rt.current_task_id === t.id
      ? runs.find((r) => r.id === rt.current_run_id)
      : undefined;
    const latestRun = currentRun
      ?? runs
        .filter((r) => r.role_slug === slug
          && (ctxList.length === 0
            || (r.cycle_key ?? null) === (wfSlice ?? null)))
        .sort((a, b) => String(b.started_at ?? "").localeCompare(String(a.started_at ?? "")))[0]
      ?? runs
        .filter((r) => r.role_slug === slug)
        .sort((a, b) => String(b.started_at ?? "").localeCompare(String(a.started_at ?? "")))[0];
    const returnPending = dispatches.some(
      (d) => d.target_role === slug
        && (d.status === "return_ready" || d.status === "returning"));
    const serverState = roleStates[slug];
    let state = serverState
      ? roleStatusFromServer({
          ...serverState,
          currentStepId: rt?.current_step_id,
        })
      : taskRoleState({
          task: t,
          role: slug,
          runtime: rt,
          workflow: workflowHeader,
          relatedTaskIds,
          sliceKey: wfSlice,
          runStatus: latestRun?.status ?? null,
          returnPending,
        });
    if (!rt) {
      state = {
        ...state, key: "loading", label: "加载中", tone: "gray",
        detail: "状态加载中…", title: "加载中 · 状态加载中…",
      };
    } else if (rt.switching && (state.workingHere || state.queued > 0)) {
      state = {
        ...state, key: "switching", label: "切换上下文", tone: "orange",
        detail: "正在切换到本任务…", title: "切换上下文 · 正在切换到本任务…",
      };
    }
    const display = roles.find((r) => r.slug === slug)?.display_name ?? slug;
    let detail = state.detail;
    const ctxCycle = ctxHere?.cycle_key ?? null;
    if (state.key === "working" && ctxCycle) {
      detail += ` · ${CYCLE_TERM} ${ctxCycle}`;
    } else if (state.key === "queued" && state.queued > 0) {
      detail += ` · 本任务/子任务待处理 ${state.queued} 条`;
    }
    return {
      slug, rt, claim: (t.role_claims ?? []).find((c) => c.role_slug === slug),
      state, queued: state.queued, detail, title: `${display}：${state.title}`,
    };
  }, [task, roleRuntimes, runs, dispatches, roleStates, workflowHeader,
    relatedTaskIds, roles]);

  // 面板边界模型：依赖刻意收窄到各面板真正读取的字段，
  // 输入框草稿等局部状态变化不会让头部/侧栏重新渲染。
  const headerModel = useMemo<TaskDetailHeaderModel>(() => ({
    id, task, busy, act, timeline, workflow: workflowHeader, findingSummary,
    children, deliverables, panel, tab, selectTab, setError, setBusy,
  }), [id, task, busy, act, timeline, workflowHeader, findingSummary, children,
    deliverables, panel, tab, selectTab]);

  const sideModel = useMemo<TaskDetailSideModel>(() => ({
    task, findingSummary, roles, roleLiveFor, panel, descRef, descOpen,
    descOverflow, setDescOpen, liveSlugs, refresh, setTask, selectTab,
  }), [task, findingSummary, roles, roleLiveFor, panel, descRef, descOpen,
    descOverflow, liveSlugs, refresh, selectTab]);

  return {
    id,
    initialRoute,
    task, setTask,
    clarification, setClarification,
    timeline, setTimeline,
    timelineHasMore: timelinePaging.hasMore,
    timelineLoadingEarlier: timelinePaging.loadingEarlier,
    loadEarlierTimeline,
    roles, setRoles,
    assignee, setAssignee,
    comment, setComment,
    descOpen, setDescOpen,
    descOverflow, setDescOverflow,
    mention, setMention,
    mentionIndex, setMentionIndex,
    inputRef,
    blurTimerRef,
    descRef,
    error, setError,
    revisionNotice,
    gone, setGone,
    drafts, setDrafts,
    dispatchNote, setDispatchNote,
    tab, setTab,
    runtimeFocus, setRuntimeFocus,
    findingSummary, setFindingSummary,
    tlKind, setTlKind,
    threadRef,
    highlightKey,
    finishHighlight,
    pinnedRef,
    initialScrollRef,
    autoScrollingRef,
    workflow: currentWorkflow,
    workflowSummary,
    workflowHeader,
    setWorkflow,
    workflowHistory, setWorkflowHistory,
    viewingWorkflow, setViewingWorkflow,
    workflowLoaded, setWorkflowLoaded,
    workflowError, setWorkflowError,
    workflowMetrics, setWorkflowMetrics,
    graphDiff, setGraphDiff,
    taskLeases, setTaskLeases,
    reserveInput, setReserveInput,
    reviewStep, setReviewStep,
    delegations, setDelegations,
    dispatches, setDispatches,
    children, setChildren,
    deliverables, setDeliverables,
    deliverablesLoaded, deliverablesError,
    plannerActive, setPlannerActive,
    planningActive, setPlanningActive,
    runs, setRuns,
    wfView, setWfView,
    roleStates, setRoleStates,
    decisions, setDecisions,
    busy, setBusy,
    liveSlugs, roleRuntimes,
    panel,
    displayWorkflow,
    isViewingHistory,
    workflowViewModel,
    executionLoading,
    executionError,
    refreshExecution,
    refreshWorkflow,
    refreshChildren,
    refreshDeliverables,
    refreshDrafts,
    refreshRoleStates,
    refresh,
    act,
    decisionsById,
    answerDecision,
    selectTab,
    scrollToBottom,
    scrollToTop,
    onThreadScroll,
    relatedTaskIds,
    roleLiveFor,
    headerModel,
    sideModel,
  };
}

export type TaskDetailModel = ReturnType<typeof useTaskDetailData>;
