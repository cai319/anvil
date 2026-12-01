import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api, isOnboardingRole,
  type BoardDraft, type ClarificationState, type Delegation, type FindingSummary,
  type Role, type Run, type Task, type TaskChild, type TaskDecision, type TaskDeliverables,
  type TaskDispatch, type TaskLeases, type TaskRoleState, type TimelineEvent, type Workflow,
  type WorkflowGraphResponse, type WorkflowHistoryItem, type WorkflowMetrics,
  type WorkflowSlices, type WorkflowStep, type WorkflowTemplate,
} from "../../api/client";
import { isNotFound, parseRevisionConflict } from "../../api/errors";
import { useLiveRefresh } from "../../useLiveRefresh";
import { roleStatusFromServer, taskRoleState } from "../../roleStatus";
import { useRoleRuntimes } from "../../useRoleRuntimes";
import { usePanelLayout } from "../../usePanelLayout";
import { childFromDelegation, childFromDispatch } from "../../components/ChildTaskCard";
import { CYCLE_TERM } from "../../sliceModel";
import { loopConcurrencyEntries, toWorkflowView } from "../../workflowView";
import {
  DEFAULT_TL_KIND, readInitialTaskRoute,
  type TaskTab, type TimelineFilter,
} from "./taskDetailHelpers";
import { buildDecisionsById, buildRelatedTaskIds } from "./taskDetailSelectors";
import type {
  TaskDetailHeaderModel,
  TaskDetailSideModel,
  TaskRoleLive,
} from "./taskDetailModels";

export function useTaskDetailData(id: string) {
  const initialRoute = useRef(readInitialTaskRoute()).current;
  const [task, setTask] = useState<Task | null>(null);
  const [clarification, setClarification] = useState<ClarificationState | null>(null);
  const [timeline, setTimeline] = useState<TimelineEvent[]>([]);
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
  const [tlLimit, setTlLimit] = useState(40);
  const threadRef = useRef<HTMLElement>(null);
  const pinnedRef = useRef(true);          // 用户是否停留在底部
  const initialScrollRef = useRef(true);   // 刚打开任务/切回会话时强制滚到底
  const autoScrollingRef = useRef(false);  // 程序化滚动期间忽略 onScroll 的“用户滚动”判定
  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [workflowHistory, setWorkflowHistory] = useState<WorkflowHistoryItem[]>([]);
  const [viewingWorkflow, setViewingWorkflow] = useState<Workflow | null>(null);
  const [workflowLoaded, setWorkflowLoaded] = useState(false);
  const [workflowError, setWorkflowError] = useState<string | null>(null);
  const [workflowMetrics, setWorkflowMetrics] = useState<WorkflowMetrics | null>(null);
  const [workflowSlices, setWorkflowSlices] = useState<WorkflowSlices | null>(null);
  const [graphDiff, setGraphDiff] = useState<WorkflowGraphResponse | null>(null);
  const [taskLeases, setTaskLeases] = useState<TaskLeases | null>(null);
  const workflowReqRef = useRef(0);
  const [reserveInput, setReserveInput] = useState("");
  const [showWeight, setShowWeight] = useState(false);
  const [dossierBusy, setDossierBusy] = useState(false);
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
  const [runs, setRuns] = useState<Run[]>([]);
  const [wfView, setWfView] = useState<"graph" | "list">("graph");
  const [seedTemplates, setSeedTemplates] = useState<WorkflowTemplate[]>([]);
  const [seedId, setSeedId] = useState("");
  const [roleStates, setRoleStates] = useState<Record<string, TaskRoleState>>({});
  const [decisions, setDecisions] = useState<TaskDecision[]>([]);
  const [busy, setBusy] = useState(false);
  const { slugs: liveSlugs, runtimes: roleRuntimes } = useRoleRuntimes(task);
  const panel = usePanelLayout({ storageKey: "task" });

  const displayWorkflow = viewingWorkflow ?? workflow;
  const isViewingHistory = Boolean(viewingWorkflow);
  // 工作流页直接消费 slices 读模型；读模型为空时 toWorkflowView 回退到 workflow.steps。
  const workflowView = useMemo(() => {
    if (!displayWorkflow) return null;
    const slices = workflowSlices?.workflow_id === displayWorkflow.id ? workflowSlices : null;
    return toWorkflowView(slices, displayWorkflow);
  }, [workflowSlices, displayWorkflow]);
  const loopConcurrency = useMemo(
    () => new Map((workflowView ? loopConcurrencyEntries(workflowView) : [])
      .map((entry) => [entry.loop_id, entry])),
    [workflowView],
  );

  const refreshWorkflow = useCallback(() => {
    const req = ++workflowReqRef.current;
    const current = api.getTaskWorkflow(id)
      .then((wf) => {
        if (req !== workflowReqRef.current) return;
        setWorkflow(wf);
        setWorkflowLoaded(true);
        setWorkflowError(null);
      })
      .catch((e) => {
        if (req !== workflowReqRef.current) return;
        setWorkflowLoaded(true);
        if (isNotFound(e)) {
          setWorkflow(null);
          setWorkflowError(null);
        } else {
          setWorkflowError(String(e));
        }
      });
    return Promise.all([
      current,
      api.listTaskWorkflows(id).then((items) => {
        if (req === workflowReqRef.current) setWorkflowHistory(items);
      }).catch(() => {
        if (req === workflowReqRef.current) setWorkflowHistory([]);
      }),
      api.listTaskLeases(id).then((leases) => {
        if (req === workflowReqRef.current) setTaskLeases(leases);
      }).catch(() => {
        if (req === workflowReqRef.current) setTaskLeases(null);
      }),
    ]);
  }, [id]);

  useEffect(() => {
    api.listTaskLeases(id).then(setTaskLeases).catch(() => setTaskLeases(null));
  }, [id]);

  useEffect(() => {
    if (!displayWorkflow) {
      setWorkflowMetrics(null);
      setGraphDiff(null);
      setWorkflowSlices(null);
      return;
    }
    let alive = true;
    api.getWorkflowMetrics(displayWorkflow.id)
      .then((m) => alive && setWorkflowMetrics(m))
      .catch(() => alive && setWorkflowMetrics(null));
    api.getWorkflowGraph(displayWorkflow.id, "diff")
      .then((d) => alive && setGraphDiff(d))
      .catch(() => alive && setGraphDiff(null));
    api.getWorkflowSlices(displayWorkflow.id)
      .then((s) => alive && setWorkflowSlices(s))
      .catch(() => alive && setWorkflowSlices(null));
    return () => { alive = false; };
  }, [displayWorkflow?.id, displayWorkflow?.updated_at]);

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
    () => api.getTaskRoleStates(id).then((res) => {
      setRoleStates(Object.fromEntries(res.roles.map((r) => [r.role_slug, r])));
    }).catch(() => setRoleStates({})),
    [id],
  );

  const refresh = useCallback(
    () => Promise.all([api.getTask(id), api.getTaskTimeline(id), api.listTaskRuns(id),
      api.getClarification(id).catch(() => null),
      api.listTaskDecisions(id).catch(() => [])])
      .then(([t, tl, runs, clar, decs]) => {
        setTask(t);
        setTimeline(tl);
        setRuns(runs);
        setClarification(clar);
        setDecisions(decs);
        // 一次成功的加载必须清掉旧的瞬时错误，页面不能永久停在错误态。
        setError(null);
        const active = new Set([
          "created", "projecting", "running", "submitted", "reviewing", "suspended",
        ]);
        const onboarding = new Set(roles.filter(isOnboardingRole).map((r) => r.slug));
        setPlannerActive(runs.some((r) => active.has(r.status)
          && (r.role_slug === t.planner || r.role_slug === "cindy"
            || onboarding.has(r.role_slug))));
        // suspended 的 planner run 通常已经产出草案、在等人工审批；
        // 不能继续把简报卡显示成「Cindy 正在规划」。
        const planningNow = new Set(["created", "projecting", "running"]);
        setPlanningActive(runs.some((r) => planningNow.has(r.status)
          && r.origin !== "clarify"
          && (r.role_slug === t.planner || r.role_slug === "cindy"
            || onboarding.has(r.role_slug))));
        setGone(false);
        if (t.issue_board_enabled) {
          api.getFindingSummary(id).then(setFindingSummary)
            .catch(() => setFindingSummary(null));
        } else {
          setFindingSummary(null);
        }
      })
      .catch((e) => {
        // 任务被删除：停止轮询（不再被 SSE tick 唤醒），给出可返回大厅的提示
        if (isNotFound(e)) setGone(true);
        else setError(String(e));
      }),
    [id, roles],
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

  useEffect(() => {
    if (gone) return; // 任务已删除：不再刷新、不再订阅事件
    // 切换任务时丢弃上一个任务的 workflow 状态和未完成的旧请求。
    workflowReqRef.current += 1;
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
    refresh();
    refreshWorkflow();
    refreshChildren();
    refreshDeliverables();
    refreshRoleStates();
    api.listRoles({ includeDeleted: true }).then(setRoles).catch(() => {});
    api.listWorkflowTemplates(undefined, "active").then((list) => {
      setSeedTemplates(list.filter((item) => item.published_version
        && (item.use_mode === "seed" || item.use_mode === "both")));
    }).catch(() => setSeedTemplates([]));
    refreshDrafts();
  }, [id, gone]);

  useLiveRefresh(
    () => Promise.all([
      refresh(), refreshWorkflow(), refreshChildren(), refreshDeliverables(),
      refreshDrafts(), refreshRoleStates(),
    ]),
    {
      enabled: !gone,
      initial: false,
      match: (ev) => ev.topic === "tick"
        || (ev.topic === "task" && ev.payload.id === id),
      tickMinGapMs: 10_000,
      pollMs: 45_000,
    },
  );

  useEffect(() => {
    setSeedId(task?.plan_seed?.template_id || seedTemplates[0]?.id || "");
  }, [task?.plan_seed?.template_id, seedTemplates]);

  // 打开任务、切回「会话」或切换筛选时，默认显示最后一条消息。
  useEffect(() => {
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
    if (next === "workflow") void refreshWorkflow();
    try {
      const url = new URL(window.location.href);
      if (next === "chat") url.searchParams.delete("tab");
      else url.searchParams.set("tab", next);
      url.searchParams.delete("finding");
      window.history.replaceState({}, "", url);
    } catch {
      // 地址栏同步失败不影响页签切换
    }
  }, [refreshWorkflow]);

  // 问题板被关闭或任务未启用时，深链到 findings 的回退。
  useEffect(() => {
    if (tab === "findings" && task && !task.issue_board_enabled) setTab("chat");
  }, [tab, task?.issue_board_enabled]);

  // 新消息到达：只有用户本来就在底部（或首次加载）时才跟随滚动；
  // 用户主动向上翻看历史时不打断。
  useEffect(() => {
    if (tab !== "chat" || !task || task.id !== id) return;
    if (timeline.length === 0) return;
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
  const answerDecision = useCallback((decisionId: string, answer: unknown, message: string) => {
    const decision = decisionsById[decisionId];
    const target = decision?.role_slug;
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
          workflow,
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
  }, [task, roleRuntimes, runs, dispatches, roleStates, workflow,
    relatedTaskIds, roles]);

  // 面板边界模型：依赖刻意收窄到各面板真正读取的字段，
  // 输入框草稿等局部状态变化不会让头部/侧栏重新渲染。
  const headerModel = useMemo<TaskDetailHeaderModel>(() => ({
    id, task, busy, act, timeline, workflow, findingSummary, children,
    deliverables, panel, tab, selectTab, setError, setBusy,
  }), [id, task, busy, act, timeline, workflow, findingSummary, children,
    deliverables, panel, tab, selectTab]);

  const sideModel = useMemo<TaskDetailSideModel>(() => ({
    task, roles, roleLiveFor, panel, descRef, descOpen, descOverflow,
    setDescOpen, liveSlugs, refresh, setTask, selectTab,
  }), [task, roles, roleLiveFor, panel, descRef, descOpen, descOverflow,
    liveSlugs, refresh, selectTab]);

  return {
    id,
    initialRoute,
    task, setTask,
    clarification, setClarification,
    timeline, setTimeline,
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
    tlLimit, setTlLimit,
    threadRef,
    pinnedRef,
    initialScrollRef,
    autoScrollingRef,
    workflow, setWorkflow,
    workflowHistory, setWorkflowHistory,
    viewingWorkflow, setViewingWorkflow,
    workflowLoaded, setWorkflowLoaded,
    workflowError, setWorkflowError,
    workflowMetrics, setWorkflowMetrics,
    graphDiff, setGraphDiff,
    taskLeases, setTaskLeases,
    reserveInput, setReserveInput,
    showWeight, setShowWeight,
    dossierBusy, setDossierBusy,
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
    seedTemplates, setSeedTemplates,
    seedId, setSeedId,
    roleStates, setRoleStates,
    decisions, setDecisions,
    busy, setBusy,
    liveSlugs, roleRuntimes,
    panel,
    displayWorkflow,
    isViewingHistory,
    workflowView,
    loopConcurrency,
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
