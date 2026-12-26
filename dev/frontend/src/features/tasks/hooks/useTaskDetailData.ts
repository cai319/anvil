import {
  useCallback, useEffect, useMemo, useRef, useState,
} from "react";
import { api, type WorkflowStep } from "../../../app/api";
import { classifyActionFailure } from "../../../shared/domain/actionOutcomes";
import { isAbortError } from "../../../shared/api/requestControl";
import { createMutationGate } from "../../../shared/data/mutationGuard";
import { useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { matchesTaskEvent } from "../../../shared/live/refreshCoordinator";
import { useRoleRuntimes } from "../../roles-runtime/hooks/useRoleRuntimes";
import { usePanelLayout } from "../../../shared/ui/usePanelLayout";
import type { TaskTab } from "../../../shared/domain/taskTab";
import {
  buildTaskRefreshPlan, isTerminalTaskStatus, refreshCadence,
  type TaskRefreshPlan,
} from "../model/taskRefreshPlan";
import { buildDecisionsById, buildRelatedTaskIds } from "../model/taskDetailSelectors";
import { buildTaskRoleLive } from "../model/taskRoleLive";
import {
  DEFAULT_TL_KIND, type TimelineFilter,
} from "../components/taskDetail/taskDetailHelpers";
import type {
  TaskDetailHeaderModel,
  TaskDetailSideModel,
  TaskRoleLive,
} from "../model/taskDetailModels";
import { useTaskDetailCore } from "./useTaskDetailCore";
import { useTaskDetailChatTab } from "./useTaskDetailChatTab";
import { useTaskDetailWorkflowTab } from "./useTaskDetailWorkflowTab";
import { useTaskDetailArtifactsTab } from "./useTaskDetailArtifactsTab";

function readHighlightKey(): string | null {
  try {
    return new URLSearchParams(window.location.search).get("highlight");
  } catch {
    return null;
  }
}

/**
 * Task-detail controller composition.
 *
 * Per-tab data lives in dedicated hooks (`useTaskDetailChatTab`,
 * `useTaskDetailWorkflowTab`, `useTaskDetailArtifactsTab`); shared shell state
 * lives in `useTaskDetailCore`. This hook only composes them, owns the shared
 * refresh plan + live coordinator and UI interaction state (composer/scroll).
 */
export function useTaskDetailData(id: string) {
  const core = useTaskDetailCore(id);
  const {
    initialRoute, tab, setTab, task, setTask, error, setError, revisionNotice,
    setRevisionNotice, gone, setGone, busy, setBusy, roles, setRoles,
    rolesError, refreshRoles, loadTask,
  } = core;

  const chat = useTaskDetailChatTab({ id, task, roles });
  const workflow = useTaskDetailWorkflowTab({ id, tab, gone });
  const artifacts = useTaskDetailArtifactsTab({ id, task });

  const [assignee, setAssignee] = useState("");
  const [comment, setComment] = useState("");
  const [descOpen, setDescOpen] = useState(false);
  const [descOverflow, setDescOverflow] = useState(false);
  const [mention, setMention] = useState<{ start: number; query: string } | null>(null);
  const [mentionIndex, setMentionIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const blurTimerRef = useRef<number | null>(null);
  useEffect(() => () => {
    if (blurTimerRef.current != null) window.clearTimeout(blurTimerRef.current);
  }, []);
  const descRef = useRef<HTMLDivElement>(null);
  const [dispatchNote, setDispatchNote] = useState<string | null>(null);
  const [runtimeFocus, setRuntimeFocus] = useState<{ role: string; sliceKey: string | null; runId?: string | null; sliceId?: string | null } | null>(null);
  const [tlKind, setTlKind] = useState<TimelineFilter>(DEFAULT_TL_KIND);
  const threadRef = useRef<HTMLElement>(null);
  const [highlightKey, setHighlightKey] = useState<string | null>(readHighlightKey);
  const highlightRequested = highlightKey !== null;
  const highlightKeyRef = useRef(highlightKey);
  const pinnedRef = useRef(!highlightRequested);
  const initialScrollRef = useRef(!highlightRequested);
  const autoScrollingRef = useRef(false);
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
      pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    }
    initialScrollRef.current = false;
    setHighlightKey(null);
  }, []);
  const [reserveInput, setReserveInput] = useState("");
  const [reviewStep, setReviewStep] = useState<WorkflowStep | null>(null);
  const {
    slugs: liveSlugs, runtimes: roleRuntimes, error: roleRuntimesError,
  } = useRoleRuntimes(task, {
    enabled: tab === "chat",
    terminal: isTerminalTaskStatus(task?.status),
  });
  const panel = usePanelLayout({ storageKey: "task" });
  const tabRef = useRef(tab);
  tabRef.current = tab;
  const taskRef = useRef(task);
  taskRef.current = task;
  const bootstrapPendingRef = useRef(true);

  const displayWorkflow = workflow.displayWorkflow;
  const workflowHeader = workflow.workflowHeader;
  const workflowViewModel = workflow.workflowViewModel;

  const runRefresh = useCallback((plan: TaskRefreshPlan, signal?: AbortSignal) => (
    loadTask(signal).then(async (t) => {
      if (!t) return null;
      const jobs: Promise<unknown>[] = [];
      if (plan.chat) jobs.push(chat.refreshChat(signal));
      if (plan.workflow) {
        jobs.push(workflow.refreshWorkflowSummary(signal).then(() => (
          plan.workflowDetails ? workflow.refreshWorkflowOnDemand(false, signal) : undefined
        )));
      } else if (plan.workflowDetails) {
        jobs.push(workflow.refreshWorkflowOnDemand(false, signal));
      }
      if (plan.deliverables) jobs.push(artifacts.refreshDeliverables(signal));
      if (plan.children) jobs.push(artifacts.refreshChildren(signal));
      if (plan.roleStates) jobs.push(artifacts.refreshRoleStates(signal));
      if (plan.findings) jobs.push(artifacts.refreshFindingSummary(signal, t.issue_board_enabled));
      await Promise.all(jobs);
      return t;
    })
  ), [
    loadTask, chat.refreshChat, workflow.refreshWorkflowSummary,
    workflow.refreshWorkflowOnDemand, artifacts.refreshDeliverables,
    artifacts.refreshChildren, artifacts.refreshRoleStates,
    artifacts.refreshFindingSummary,
  ]);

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
    pinnedRef.current = false;
    autoScrollingRef.current = true;
    el.scrollTo({ top: 0, behavior: "smooth" });
    window.setTimeout(() => { autoScrollingRef.current = false; }, 500);
  }, []);

  const doRefresh = useCallback((ctx?: { signal?: AbortSignal }) => {
    const bootstrap = bootstrapPendingRef.current;
    if (bootstrap) bootstrapPendingRef.current = false;
    const jobs: Promise<unknown>[] = [runRefresh(buildTaskRefreshPlan({
      tab: tabRef.current,
      bootstrap,
      issueBoardEnabled: taskRef.current?.issue_board_enabled,
    }), ctx?.signal)];
    if (bootstrap) jobs.push(refreshRoles(ctx?.signal));
    return Promise.all(jobs);
  }, [runRefresh, refreshRoles]);

  const cadence = refreshCadence(task?.status);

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

  // Deep link (?highlight=...) may target an event older than the latest page.
  useEffect(() => {
    if (!highlightKey) return;
    if (chat.timeline.some((ev) => ev.key === highlightKey)) return;
    if (!chat.timelineHasMore) return;
    void chat.loadEarlierTimeline();
  }, [highlightKey, chat.timeline, chat.timelineHasMore, chat.loadEarlierTimeline]);

  // 打开任务、切回「会话」或切换筛选时，默认显示最后一条消息。
  useEffect(() => {
    if (highlightKeyRef.current) return;
    pinnedRef.current = true;
    initialScrollRef.current = true;
    if (tab === "chat") {
      scrollToBottom("auto");
      if (threadRef.current) initialScrollRef.current = false;
    } else {
      setMention(null);
    }
  }, [id, tab, tlKind, scrollToBottom]);

  const selectTab = useCallback((next: TaskTab) => {
    setTab(next);
    tabRef.current = next;
    const bootstrap = bootstrapPendingRef.current;
    bootstrapPendingRef.current = false;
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
      url.searchParams.delete("review");
      window.history.replaceState({}, "", url);
    } catch {
      // 地址栏同步失败不影响页签切换
    }
  }, [runRefresh, setTab]);

  // 问题板被关闭或任务未启用时，深链到 findings 的回退。
  useEffect(() => {
    if (tab === "findings" && task && !task.issue_board_enabled) setTab("chat");
  }, [tab, task?.issue_board_enabled, setTab]);

  // 新消息到达时的滚动跟随。
  useEffect(() => {
    if (tab !== "chat" || !task || task.id !== id) return;
    if (chat.timeline.length === 0 || highlightKeyRef.current) return;
    if (initialScrollRef.current) {
      initialScrollRef.current = false;
      scrollToBottom("auto");
    } else if (pinnedRef.current) {
      scrollToBottom("smooth");
    }
  }, [chat.timeline.length, tab, task?.id, id, scrollToBottom]);

  const onThreadScroll = useCallback(() => {
    if (autoScrollingRef.current) return;
    const el = threadRef.current;
    if (!el) return;
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  }, []);

  useEffect(() => {
    if (tab !== "chat") return;
    const el = threadRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (highlightKeyRef.current) return;
      if (initialScrollRef.current || pinnedRef.current) {
        el.scrollTop = el.scrollHeight;
        initialScrollRef.current = false;
      }
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [tab, task?.id]);

  // 描述被 6 行截断时显示“展开全文”。
  useEffect(() => {
    if (tab !== "chat" || !task?.description) {
      if (!task?.description) setDescOverflow(false);
      return;
    }
    const el = descRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    let frame = 0;
    let alive = true;
    const check = () => {
      const node = descRef.current;
      if (!node) return;
      if (node.clientHeight === 0 && node.scrollHeight === 0) return;
      setDescOverflow(node.scrollHeight > node.clientHeight + 1);
    };
    check();
    frame = window.requestAnimationFrame(check);
    document.fonts?.ready.then(() => { if (alive) check(); }).catch(() => undefined);
    const observer = new ResizeObserver(check);
    observer.observe(el);
    return () => {
      alive = false;
      window.cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [task?.description, descOpen, tab, panel.collapsed]);

  const mutationGateRef = useRef(createMutationGate());
  const act = useCallback(async (fn: () => Promise<unknown>) => {
    if (!mutationGateRef.current.begin("task-act")) return;
    setBusy(true);
    setError(null);
    setRevisionNotice(null);
    try {
      await fn();
      await refresh();
    } catch (e) {
      if (!isAbortError(e)) {
        const failure = classifyActionFailure(e, { taskId: id });
        if (failure.severity === "silent") {
          // user cancelled: no error/notice
        } else if (failure.notice) {
          setRevisionNotice(failure.notice);
          await Promise.all([
            refresh(), chat.refreshDrafts(), workflow.refreshWorkflow(),
          ]);
        } else {
          setError(failure.message);
        }
      }
    } finally {
      mutationGateRef.current.end("task-act");
      setBusy(false);
    }
  }, [
    refresh, chat.refreshDrafts, workflow.refreshWorkflow, id,
    setBusy, setError, setRevisionNotice,
  ]);

  const decisionsById = useMemo(
    () => buildDecisionsById(chat.decisions),
    [chat.decisions],
  );
  const answerDecision = useCallback((
    decisionId: string, answer: unknown, message: string, targetFallback?: string,
  ) => {
    const target = decisionsById[decisionId]?.role_slug || targetFallback;
    if (!target) return;
    void act(() => api.answerDecision(id, target, decisionId, message, answer));
  }, [decisionsById, act, id]);

  const relatedTaskIds = useMemo(
    () => (task
      ? buildRelatedTaskIds(
        task.id,
        artifacts.delegations.map((delegation) => delegation.id),
        artifacts.dispatches.map((dispatch) => dispatch.target_task_id),
      )
      : []),
    [task, artifacts.delegations, artifacts.dispatches],
  );

  const roleLiveFor = useCallback((slug: string): TaskRoleLive => {
    const rt = roleRuntimes[slug];
    if (!task) {
      const state = {
        key: "loading", label: "加载中", tone: "gray" as const,
        detail: "状态加载中…", title: "加载中 · 状态加载中…",
        queued: 0, workingHere: false, busyElsewhere: false,
      };
      return {
        slug, rt, claim: undefined, state, queued: 0, activeSubagents: 0,
        detail: state.detail, title: `${slug}：${state.title}`,
      };
    }
    return buildTaskRoleLive({
      task,
      slug,
      runtime: rt,
      workflow: workflowHeader,
      relatedTaskIds,
      runs: chat.runs,
      dispatches: artifacts.dispatches,
      roleStates: artifacts.roleStates,
      roles,
    });
  }, [
    task, roleRuntimes, workflowHeader, relatedTaskIds, chat.runs,
    artifacts.dispatches, artifacts.roleStates, roles,
  ]);

  const headerModel = useMemo<TaskDetailHeaderModel>(() => ({
    id, task, busy, act, timeline: chat.timeline, workflow: workflowHeader,
    findingSummary: artifacts.findingSummary, children: artifacts.children,
    deliverables: artifacts.deliverables, panel, tab, selectTab, setError, setBusy,
  }), [
    id, task, busy, act, chat.timeline, workflowHeader,
    artifacts.findingSummary, artifacts.children, artifacts.deliverables,
    panel, tab, selectTab, setError, setBusy,
  ]);

  const sideModel = useMemo<TaskDetailSideModel>(() => ({
    task, findingSummary: artifacts.findingSummary, roles, roleLiveFor, panel,
    descRef, descOpen, descOverflow, setDescOpen, liveSlugs, refresh, setTask,
    selectTab,
  }), [
    task, artifacts.findingSummary, roles, roleLiveFor, panel, descRef,
    descOpen, descOverflow, liveSlugs, refresh, setTask, selectTab,
  ]);

  useEffect(() => {
    setDescOpen(false);
    setDescOverflow(false);
    bootstrapPendingRef.current = true;
  }, [id]);

  return {
    id,
    initialRoute,
    task, setTask,
    clarification: chat.clarification,
    setClarification: chat.setClarification,
    timeline: chat.timeline,
    setTimeline: chat.setTimeline,
    timelineHasMore: chat.timelineHasMore,
    timelineLoadingEarlier: chat.timelineLoadingEarlier,
    timelineError: chat.timelineError,
    timelineLoading: chat.timelineLoading,
    timelineEarlierError: chat.timelineEarlierError,
    loadEarlierTimeline: chat.loadEarlierTimeline,
    roles, setRoles,
    rolesError,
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
    drafts: chat.drafts,
    setDrafts: chat.setDrafts,
    draftsError: chat.draftsError,
    clarificationError: chat.clarificationError,
    decisionsError: chat.decisionsError,
    runsError: chat.runsError,
    dispatchNote, setDispatchNote,
    tab, setTab,
    runtimeFocus, setRuntimeFocus,
    findingSummary: artifacts.findingSummary,
    setFindingSummary: artifacts.setFindingSummary,
    findingSummaryError: artifacts.findingSummaryError,
    tlKind, setTlKind,
    threadRef,
    highlightKey,
    finishHighlight,
    pinnedRef,
    initialScrollRef,
    autoScrollingRef,
    workflow: workflow.workflow,
    workflowSummary: workflow.workflowSummary,
    workflowHeader,
    setWorkflow: workflow.setWorkflow,
    workflowHistory: workflow.workflowHistory,
    setWorkflowHistory: workflow.setWorkflowHistory,
    viewingWorkflow: workflow.viewingWorkflow,
    setViewingWorkflow: workflow.setViewingWorkflow,
    workflowLoaded: workflow.workflowLoaded,
    setWorkflowLoaded: workflow.setWorkflowLoaded,
    workflowError: workflow.workflowError,
    setWorkflowError: workflow.setWorkflowError,
    workflowHistoryError: workflow.workflowHistoryError,
    workflowMetrics: workflow.workflowMetrics,
    setWorkflowMetrics: workflow.setWorkflowMetrics,
    workflowMetricsError: workflow.workflowMetricsError,
    graphDiff: workflow.graphDiff,
    setGraphDiff: workflow.setGraphDiff,
    graphDiffError: workflow.graphDiffError,
    workflowSlices: workflow.workflowSlices,
    workflowSlicesError: workflow.workflowSlicesError,
    taskLeases: workflow.taskLeases,
    setTaskLeases: workflow.setTaskLeases,
    taskLeasesError: workflow.taskLeasesError,
    reserveInput, setReserveInput,
    reviewStep, setReviewStep,
    delegations: artifacts.delegations,
    dispatches: artifacts.dispatches,
    children: artifacts.children,
    setChildren: artifacts.setChildren,
    childrenError: artifacts.childrenError,
    deliverables: artifacts.deliverables,
    setDeliverables: artifacts.setDeliverables,
    deliverablesLoaded: artifacts.deliverablesLoaded,
    deliverablesError: artifacts.deliverablesError,
    plannerActive: chat.plannerActive,
    planningActive: chat.planningActive,
    runs: chat.runs,
    wfView: workflow.wfView,
    setWfView: workflow.setWfView,
    roleStates: artifacts.roleStates,
    setRoleStates: artifacts.setRoleStates,
    roleStatesError: artifacts.roleStatesError,
    decisions: chat.decisions,
    setDecisions: chat.setDecisions,
    busy, setBusy,
    liveSlugs, roleRuntimes, roleRuntimesError,
    panel,
    displayWorkflow,
    isViewingHistory: workflow.isViewingHistory,
    workflowViewModel,
    executionLoading: workflow.executionLoading,
    executionError: workflow.executionError,
    refreshExecution: workflow.refreshExecution,
    refreshWorkflow: workflow.refreshWorkflow,
    refreshWorkflowAux: workflow.refreshWorkflowAux,
    refreshWorkflowHistory: workflow.refreshWorkflowHistory,
    refreshChildren: artifacts.refreshChildren,
    refreshDeliverables: artifacts.refreshDeliverables,
    refreshDrafts: chat.refreshDrafts,
    refreshRoleStates: artifacts.refreshRoleStates,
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
