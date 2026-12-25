import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  TaskLeases, Workflow, WorkflowGraphResponse, WorkflowHeaderInput,
  WorkflowHistoryItem, WorkflowMetrics, WorkflowSlices, WorkflowSummary,
} from "../../../app/api";
import { queries } from "../../../app/queries";
import { isAbortError } from "../../../shared/api/requestControl";
import { createRequestScope } from "../../../shared/data/requestScope";
import { isNotFound } from "../../../shared/api/errors";
import type { TaskTab } from "../../../shared/domain/taskTab";
import type {
  ExecutionCyclesResponse,
  ExecutionSlicesResponse,
} from "../../workflow/api/workflows";
import { buildTaskDetailWorkflowViewModel } from "../model/taskWorkflowViewModel";
import {
  shouldLoadWorkflowDetail, workflowSummaryFingerprint,
} from "../model/taskWorkflowRefresh";

export interface TaskWorkflowTabInput {
  id: string;
  tab: TaskTab;
  gone: boolean;
}

/**
 * Workflow-tab data controller: compact summary polling, on-demand detail +
 * history + leases, graph/metrics/slices fetch and execution board read model.
 * Every request has its own abort scope, sequence guard and explicit error.
 */
export function useTaskDetailWorkflowTab({ id, tab, gone }: TaskWorkflowTabInput) {
  const [workflow, setWorkflow] = useState<Workflow | null>(null);
  const [workflowSummary, setWorkflowSummary] = useState<WorkflowSummary | null>(null);
  const [workflowHistory, setWorkflowHistory] = useState<WorkflowHistoryItem[]>([]);
  const [viewingWorkflow, setViewingWorkflow] = useState<Workflow | null>(null);
  const [workflowLoaded, setWorkflowLoaded] = useState(false);
  const [workflowError, setWorkflowError] = useState<string | null>(null);
  const [workflowHistoryError, setWorkflowHistoryError] = useState<string | null>(null);
  const [taskLeases, setTaskLeases] = useState<TaskLeases | null>(null);
  const [taskLeasesError, setTaskLeasesError] = useState<string | null>(null);
  const [workflowMetrics, setWorkflowMetrics] = useState<WorkflowMetrics | null>(null);
  const [workflowMetricsError, setWorkflowMetricsError] = useState<string | null>(null);
  const [graphDiff, setGraphDiff] = useState<WorkflowGraphResponse | null>(null);
  const [graphDiffError, setGraphDiffError] = useState<string | null>(null);
  const [workflowSlices, setWorkflowSlices] = useState<WorkflowSlices | null>(null);
  const [workflowSlicesError, setWorkflowSlicesError] = useState<string | null>(null);
  const [executionCycles, setExecutionCycles] = useState<ExecutionCyclesResponse | null>(null);
  const [executionSlices, setExecutionSlices] = useState<ExecutionSlicesResponse | null>(null);
  const [executionLoading, setExecutionLoading] = useState(false);
  const [executionError, setExecutionError] = useState<string | null>(null);
  const [wfView, setWfView] = useState<"graph" | "list" | "exec">("graph");
  const [viewRefreshKey, setViewRefreshKey] = useState(0);

  const workflowSummaryRef = useRef<WorkflowSummary | null>(null);
  const workflowDetailFpRef = useRef<string | null>(null);
  const viewingWorkflowRef = useRef<Workflow | null>(null);
  const workflowOnDemandRef = useRef<{ key: string; promise: Promise<void> } | null>(null);
  const tabRef = useRef(tab);
  tabRef.current = tab;

  const summaryScope = useRef(createRequestScope());
  const detailScope = useRef(createRequestScope());
  const historyScope = useRef(createRequestScope());
  const leasesScope = useRef(createRequestScope());
  const metricsScope = useRef(createRequestScope());
  const graphScope = useRef(createRequestScope());
  const slicesScope = useRef(createRequestScope());
  const executionScope = useRef(createRequestScope());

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
  // Activity changes independently of workflow versions. Keep it out of
  // the detail fingerprint so no full graph fetch is needed on turn end.
  const liveSummary = isViewingHistory ? null : workflowSummary;
  const workflowViewModel = useMemo(
    () => buildTaskDetailWorkflowViewModel(
      displayWorkflow, workflowSlices,
      { cycles: executionCycles, slices: executionSlices }, liveSummary,
    ),
    [workflowSlices, displayWorkflow, executionCycles, executionSlices, liveSummary],
  );

  const refreshExecution = useCallback(async (): Promise<void> => {
    const wid = displayWorkflowId;
    if (!wid) return;
    const request = executionScope.current.begin();
    setExecutionLoading(true);
    setExecutionError(null);
    try {
      const [cycleRows, sliceRows] = await Promise.all([
        queries.executionCycles(id, wid, undefined, { signal: request.signal }),
        queries.executionSlices(id, wid, undefined, { signal: request.signal }),
      ]);
      if (!request.isCurrent()) return;
      setExecutionCycles(cycleRows);
      setExecutionSlices(sliceRows);
    } catch (error) {
      if (!request.isCurrent() || isAbortError(error)) return;
      setExecutionError(String(error));
    } finally {
      if (request.isCurrent()) setExecutionLoading(false);
    }
  }, [displayWorkflowId, id]);

  // 执行看板只在看板视图激活时加载；切走/换工作流或摘要变化时刷新。
  useEffect(() => {
    executionScope.current.cancel();
    setExecutionCycles(null);
    setExecutionSlices(null);
    setExecutionError(null);
    setExecutionLoading(false);
    if (!displayWorkflowId || tab !== "workflow" || wfView !== "exec") return;
    void refreshExecution();
  }, [displayWorkflowId, currentWorkflowVersion, tab, wfView, refreshExecution]);

  // #448：轮询只拉紧凑摘要；完整定义、历史/租约与切片按需加载。
  const refreshWorkflowSummary = useCallback((signal?: AbortSignal) => {
    const request = summaryScope.current.begin(signal);
    return queries.taskWorkflowSummary(id, { signal: request.signal })
      .then((summary) => {
        if (!request.isCurrent()) return;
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
      .catch((error) => {
        if (!request.isCurrent() || isAbortError(error)) return;
        setWorkflowLoaded(true);
        if (isNotFound(error)) {
          workflowSummaryRef.current = null;
          workflowDetailFpRef.current = null;
          setWorkflowSummary(null);
          setWorkflow(null);
          setWorkflowError(null);
        } else {
          setWorkflowError(String(error));
        }
      });
  }, [id]);

  const refreshWorkflowDetail = useCallback((signal?: AbortSignal, force = false) => {
    const request = detailScope.current.begin(signal);
    const fingerprint = workflowSummaryFingerprint(workflowSummaryRef.current);
    return queries.taskWorkflowDetail(id, {
      signal: request.signal,
      maxAgeMs: force ? -1 : undefined,
    })
      .then((wf) => {
        if (!request.isCurrent()) return;
        const summary = workflowSummaryRef.current;
        if (summary && summary.id !== wf.id) return;
        setWorkflow(wf);
        workflowDetailFpRef.current = fingerprint || null;
        setWorkflowError(null);
      })
      .catch((error) => {
        if (!request.isCurrent() || isAbortError(error)) return;
        if (isNotFound(error)) {
          workflowDetailFpRef.current = null;
          setWorkflow(null);
        } else {
          setWorkflowError(String(error));
        }
      });
  }, [id]);

  const refreshWorkflowHistory = useCallback((signal?: AbortSignal, force = false) => {
    const historyRequest = historyScope.current.begin(signal);
    const leaseRequest = leasesScope.current.begin(signal);
    const read = { signal: historyRequest.signal, maxAgeMs: force ? -1 : undefined };
    const leaseRead = { signal: leaseRequest.signal, maxAgeMs: force ? -1 : undefined };
    const historyJob = queries.taskWorkflowHistory(id, read)
      .then((items) => {
        if (!historyRequest.isCurrent()) return;
        setWorkflowHistory(items);
        setWorkflowHistoryError(null);
      })
      .catch((error) => {
        if (!historyRequest.isCurrent() || isAbortError(error)) return;
        setWorkflowHistoryError(String(error));
      });
    const leaseJob = queries.taskLeases(id, leaseRead)
      .then((leases) => {
        if (!leaseRequest.isCurrent()) return;
        setTaskLeases(leases);
        setTaskLeasesError(null);
      })
      .catch((error) => {
        if (!leaseRequest.isCurrent() || isAbortError(error)) return;
        setTaskLeasesError(String(error));
      });
    return Promise.all([historyJob, leaseJob]).then(() => undefined);
  }, [id]);

  const refreshWorkflowOnDemand = useCallback((
    force = false, signal?: AbortSignal,
  ): Promise<void> => {
    const summary = workflowSummaryRef.current;
    if (!shouldLoadWorkflowDetail({
      summary,
      loadedFingerprint: workflowDetailFpRef.current,
      tab: tabRef.current,
      isViewingHistory: Boolean(viewingWorkflowRef.current),
      force,
    })) return Promise.resolve();
    const fingerprint = workflowSummaryFingerprint(summary);
    const key = `${force ? "force:" : ""}${fingerprint}`;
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
      metricsScope.current.cancel();
      graphScope.current.cancel();
      slicesScope.current.cancel();
      setWorkflowMetrics(null);
      setGraphDiff(null);
      setWorkflowSlices(null);
      setWorkflowMetricsError(null);
      setGraphDiffError(null);
      setWorkflowSlicesError(null);
      return;
    }
    // 指标/图/切片只服务工作流页签与历史查看；其它页签不挂载这些请求。
    if (tab !== "workflow" && !isViewingHistory) {
      metricsScope.current.cancel();
      graphScope.current.cancel();
      slicesScope.current.cancel();
      return;
    }
    const wid = displayWorkflow.id;
    const metricsRequest = metricsScope.current.begin();
    queries.workflowMetrics(id, wid, { signal: metricsRequest.signal })
      .then((metrics) => {
        if (!metricsRequest.isCurrent()) return;
        setWorkflowMetrics(metrics);
        setWorkflowMetricsError(null);
      })
      .catch((error) => {
        if (!metricsRequest.isCurrent() || isAbortError(error)) return;
        setWorkflowMetricsError(String(error));
      });
    const graphRequest = graphScope.current.begin();
    queries.workflowGraph(id, wid, "diff", { signal: graphRequest.signal })
      .then((diff) => {
        if (!graphRequest.isCurrent()) return;
        setGraphDiff(diff);
        setGraphDiffError(null);
      })
      .catch((error) => {
        if (!graphRequest.isCurrent() || isAbortError(error)) return;
        setGraphDiffError(String(error));
      });
    const slicesRequest = slicesScope.current.begin();
    queries.workflowSlices(id, wid, { signal: slicesRequest.signal })
      .then((slices) => {
        if (!slicesRequest.isCurrent()) return;
        setWorkflowSlices(slices);
        setWorkflowSlicesError(null);
      })
      .catch((error) => {
        if (!slicesRequest.isCurrent() || isAbortError(error)) return;
        setWorkflowSlicesError(String(error));
      });
  }, [id, displayWorkflow?.id, displayWorkflow?.updated_at, tab, isViewingHistory,
      currentWorkflowVersion, viewRefreshKey]);

  const refreshWorkflowAux = useCallback(() => {
    setViewRefreshKey((key) => key + 1);
  }, []);

  // 进入工作流页签、摘要变化或从历史执行返回当前执行时，按需补拉完整详情。
  useEffect(() => {
    if (gone || tab !== "workflow" || viewingWorkflow) return;
    if (!workflowSummaryRef.current) return;
    void refreshWorkflowOnDemand();
  }, [tab, viewingWorkflow, workflowSummaryVersion, gone,
      refreshWorkflowOnDemand]);

  useEffect(() => {
    summaryScope.current.cancel();
    detailScope.current.cancel();
    historyScope.current.cancel();
    leasesScope.current.cancel();
    metricsScope.current.cancel();
    graphScope.current.cancel();
    slicesScope.current.cancel();
    executionScope.current.cancel();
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
    setWorkflowHistoryError(null);
    setTaskLeases(null);
    setTaskLeasesError(null);
    setWorkflowMetrics(null);
    setWorkflowMetricsError(null);
    setGraphDiff(null);
    setGraphDiffError(null);
    setWorkflowSlices(null);
    setWorkflowSlicesError(null);
    setExecutionCycles(null);
    setExecutionSlices(null);
    setExecutionLoading(false);
    setExecutionError(null);
  }, [id, gone]);

  useEffect(() => () => {
    summaryScope.current.cancel();
    detailScope.current.cancel();
    historyScope.current.cancel();
    leasesScope.current.cancel();
    metricsScope.current.cancel();
    graphScope.current.cancel();
    slicesScope.current.cancel();
    executionScope.current.cancel();
  }, []);

  return {
    workflow: currentWorkflow,
    workflowSummary,
    workflowHeader,
    setWorkflow,
    workflowHistory,
    setWorkflowHistory,
    viewingWorkflow,
    setViewingWorkflow,
    workflowLoaded,
    setWorkflowLoaded,
    workflowError,
    setWorkflowError,
    workflowHistoryError,
    taskLeases,
    setTaskLeases,
    taskLeasesError,
    workflowMetrics,
    setWorkflowMetrics,
    workflowMetricsError,
    graphDiff,
    setGraphDiff,
    graphDiffError,
    workflowSlices,
    setWorkflowSlices,
    workflowSlicesError,
    executionCycles,
    executionSlices,
    executionLoading,
    executionError,
    refreshExecution,
    refreshWorkflow,
    refreshWorkflowSummary,
    refreshWorkflowDetail,
    refreshWorkflowHistory,
    refreshWorkflowOnDemand,
    refreshWorkflowAux,
    displayWorkflow,
    isViewingHistory,
    workflowViewModel,
    wfView,
    setWfView,
    workflowSummaryVersion,
    currentWorkflowVersion,
  };
}

export type TaskDetailWorkflowTabModel = ReturnType<typeof useTaskDetailWorkflowTab>;
