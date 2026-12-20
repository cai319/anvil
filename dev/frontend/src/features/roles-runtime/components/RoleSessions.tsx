import { useEffect, useRef, useState } from "react";
import {
  api,
  type ContextManifest, type Role, type RoleRuntimeStatus, type RunSummary, type SubagentRecord,
  type Task, type TaskDispatch, type TaskRoleState, type TimelineEvent,
} from "../../../app/api";
import type { WorkflowHeaderInput } from "../../workflow/api/workflows";
import { isPageVisible, useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { matchesTaskEvent } from "../../../shared/live/refreshCoordinator";
import { queries } from "../../../app/queries";
import {
  roleLiveDetail, roleStatusFromServer, taskRoleState,
} from "../../../shared/domain/roleStatus";
import { isTerminalTaskStatus, refreshCadence } from "../../tasks/model/taskRefreshPlan";
import { formatClock, formatShort } from "../../../shared/ui/time";
import { stripInternalMarkers } from "../../../shared/domain/internalMarkers";
import { HEADER_ONLY_RUN_LOG_HINT, isHeaderOnlyRunLog } from "../model/runLog";
import { RoleAvatar } from "../../../shared/ui/RoleAvatar";
import { Icon } from "../../../shared/ui/Icon";
import { runStatusLabel } from "../../../shared/domain/statusPresentation";
import { CYCLE_TERM } from "../../workflow/model/sliceModel";
import { isAbortError } from "../../../shared/api/requestControl";
import { createRequestScope } from "../../../shared/data/requestScope";

/** 任务详情「子任务」页签：每个参与角色当前的会话状态 + 执行日志 + 历史上下文。 */

function describeEvent(ev: TimelineEvent): string {
  const p = ev.payload ?? {};
  switch (ev.kind) {
    case "comment": return stripInternalMarkers(String(p.body ?? ""));
    case "mention": {
      const target = p.target === "human" ? "你（自然人）" : (p.target ?? "human");
      return `@${target}：${stripInternalMarkers(String(p.message ?? ""))}`;
    }
    case "submit": return `提交：${p.summary ?? ""}`;
    case "review": return p.approve ? "评审通过" : "评审驳回";
    case "claim": return "认领任务";
    case "run": return `运行状态：${runStatusLabel(String(p.status))}`;
    default: return ev.kind;
  }
}

export function RoleSessions({
  task, roles, workflow, dispatches = [], relatedTaskIds = [], roleStates = {},
  focus = null,
}: {
  task: Task;
  roles: Role[];
  workflow?: WorkflowHeaderInput | null;
  dispatches?: TaskDispatch[];
  relatedTaskIds?: string[];
  roleStates?: Record<string, TaskRoleState>;
  focus?: { role: string; sliceKey: string | null; runId?: string | null; sliceId?: string | null } | null;
}) {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [runsLoaded, setRunsLoaded] = useState(false);
  const [runsError, setRunsError] = useState<string | null>(null);
  const [runtimesError, setRuntimesError] = useState<string | null>(null);
  const [subagentsError, setSubagentsError] = useState<string | null>(null);
  const [timelineErrors, setTimelineErrors] = useState<Record<string, string>>({});
  const [manifestErrors, setManifestErrors] = useState<Record<string, string>>({});
  const loadScopes = useRef({
    runs: createRequestScope(), runtimes: createRequestScope(),
    subagents: createRequestScope(), logs: createRequestScope(),
    timelines: createRequestScope(), manifests: createRequestScope(),
    focus: createRequestScope(),
  }).current;
  const [expanded, setExpanded] = useState<string | null>(null);
  // 没有本任务 run 时仍允许展开运行时上下文（角色可能正在别的 task/slice 工作）。
  const [expandedCtx, setExpandedCtx] = useState<string | null>(null);
  const [subTab, setSubTab] = useState<"log" | "timeline" | "manifest">("log");
  const [logs, setLogs] = useState<Record<string, string>>({});
  const [timelines, setTimelines] = useState<Record<string, TimelineEvent[]>>({});
  const [manifests, setManifests] = useState<Record<string, ContextManifest[]>>({});
  const [subagentHistory, setSubagentHistory] =
    useState<Record<string, SubagentRecord[]>>({});
  const [runtimes, setRuntimes] = useState<Record<string, RoleRuntimeStatus>>({});
  const [focusedLoad, setFocusedLoad] = useState<{
    key: string; states: Record<string, TaskRoleState>;
  }>({ key: "", states: {} });
  // 参与角色 + planner（通常是 Cindy）：planner 也可能同时服务多个任务。
  const slugs = Array.from(new Set([
    ...(task.assignees?.length
      ? task.assignees
      : (task.role_claims ?? []).map((c) => c.role_slug)),
    ...(task.planner ? [task.planner] : []),
    ...((workflow?.steps ?? []).map((s) => s.role_slug)),
  ])).filter((s): s is string => Boolean(s));
  const slugKey = slugs.join(",");

  const lastLogAtRef = useRef(0);
  const cadence = refreshCadence(task.status);
  const terminal = isTerminalTaskStatus(task.status);
  // 一次批量拉取全部角色运行时；通过共享查询缓存与任务详情/大厅去重 (#450)。
  const loadRuntimes = () => {
    const request = loadScopes.runtimes.begin();
    queries.roleRuntimes({ signal: request.signal })
      .then((rows) => {
        if (!request.isCurrent()) return;
        const next: Record<string, RoleRuntimeStatus> = {};
        for (const rt of rows) next[rt.role_slug] = rt;
        setRuntimes((prev) => ({ ...prev, ...next }));
        setRuntimesError(null);
      })
      .catch((error) => {
        if (!request.isCurrent() || isAbortError(error)) return;
        setRuntimesError(String(error));
      });
  };
  const load = () => {
    if (expanded) {
      const request = loadScopes.subagents.begin();
      setSubagentsError(null);
      api.listRunSubagents(expanded, { signal: request.signal })
        .then((rows) => {
          if (!request.isCurrent()) return;
          setSubagentHistory((prev) => ({ ...prev, [expanded]: rows }));
        })
        .catch((error) => {
          if (!request.isCurrent() || isAbortError(error)) return;
          setSubagentsError(String(error));
        });
    }
    const runsRequest = loadScopes.runs.begin();
    queries.taskRuns(task.id, { signal: runsRequest.signal })
      .then((r) => {
        if (!runsRequest.isCurrent()) return;
        setRuns(r);
        setRunsLoaded(true);
        setRunsError(null);
      })
      .catch((error) => {
        if (!runsRequest.isCurrent() || isAbortError(error)) return;
        setRunsLoaded(true);
        setRunsError(String(error));
      });
    // run 列表可能带出被 @ 提到、但不在 assignees 里的角色，批量拉一次覆盖它们。
    loadRuntimes();
  };
  const refreshLog = () => {
    if (!expanded || Date.now() - lastLogAtRef.current <= 3000) return;
    // 后台页签不发请求：切回前台后由 useLiveRefresh 的可见性补拉接管。
    if (!isPageVisible()) return;
    lastLogAtRef.current = Date.now();
    const request = loadScopes.logs.begin();
    api.getRunLog(expanded, { signal: request.signal })
      .then((r) => {
        if (!request.isCurrent()) return;
        setLogs((prev) => ({ ...prev, [expanded]: r.exists ? r.content : "（该会话暂无日志）" }));
      })
      .catch((error) => {
        if (!request.isCurrent() || isAbortError(error)) return;
        setLogs((prev) => ({ ...prev, [expanded]: "（日志读取失败）" }));
      });
  };

  useEffect(() => () => {
    for (const scope of Object.values(loadScopes)) scope.cancel();
  }, [loadScopes]);

  useEffect(() => {
    if (isPageVisible()) load();
  }, [task.id, task.status, slugKey, expanded]);

  const focusKey = focus && (focus.sliceId || focus.sliceKey !== null)
    ? `${task.id}:${focus.role}:${focus.sliceKey}:${focus.sliceId}:${focus.runId}`
    : null;
  // Focus mode asks the server for the per-cycle projection instead of
  // reusing task-level states and appending the wrong cycle detail.
  useEffect(() => {
    const scope = loadScopes.focus;
    if (!focusKey || !focus) {
      scope.cancel();
      setFocusedLoad({ key: "", states: {} });
      return undefined;
    }
    const request = scope.begin();
    const cycleKey = focus.sliceKey;
    api.getTaskRoleStates(task.id, {
      cycleKey, sliceId: focus.sliceId,
      signal: request.signal,
    }).then((res) => {
      if (!request.isCurrent()) return;
      const states: Record<string, TaskRoleState> = {};
      for (const row of res.roles ?? []) states[row.role_slug] = row;
      setFocusedLoad({ key: focusKey, states });
    }).catch((error) => {
      if (!request.isCurrent() || isAbortError(error)) return;
      setFocusedLoad({ key: focusKey, states: {} });
    });
    return () => scope.cancel();
  }, [task.id, focusKey, focus?.sliceKey, loadScopes]);
  const focusedStates = focusedLoad.key === focusKey ? focusedLoad.states : {};

  useLiveRefresh(load, {
    scope: `task:${task.id}`,
    resetKey: task.id,
    match: (ev) => {
      if (ev.topic === "task") {
        return matchesTaskEvent(
          { topic: ev.topic, payload: ev.payload as Record<string, unknown> },
          { taskId: task.id, version: task.updated_at ?? null },
        );
      }
      if (ev.topic === "tick") return !terminal;
      return false;
    },
    tickMinGapMs: cadence.tickMinGapMs,
    pollMs: cadence.pollMs,
    initial: false,
    onEvent: (ev) => {
      if (ev.topic === "tick" && !terminal) refreshLog();
    },
  });

  const latestByRole = new Map<string, RunSummary>();
  for (const r of runs) {
    const cur = latestByRole.get(r.role_slug);
    if (!cur || (r.started_at ?? "") > (cur.started_at ?? "")) latestByRole.set(r.role_slug, r);
  }
  const claims = new Map((task.role_claims ?? []).map((c) => [c.role_slug, c]));
  // 工作流任务优先展示该角色最后一个「步骤 run」，避免被后来的回复 run 干扰
  const stepRunByRole = new Map<string, string>();
  for (const st of workflow?.steps ?? []) {
    if (st.run_id && st.role_slug) stepRunByRole.set(st.role_slug, st.run_id);
  }
  const roleName = (slug: string) => roles.find((r) => r.slug === slug)?.display_name ?? slug;
  const roleFor = (slug: string) => roles.find((r) => r.slug === slug);

  const loadRunContext = (run: RunSummary) => {
    setSubTab("log");
    if (!(run.id in logs)) {
      const request = loadScopes.logs.begin();
      api.getRunLog(run.id, { signal: request.signal })
        .then((r) => {
          if (!request.isCurrent()) return;
          setLogs((prev) => ({ ...prev, [run.id]: r.exists ? r.content : "（该会话暂无日志）" }));
        })
        .catch((error) => {
          if (!request.isCurrent() || isAbortError(error)) return;
          setLogs((prev) => ({ ...prev, [run.id]: "（日志读取失败）" }));
        });
    }
    if (!(run.id in timelines)) {
      const request = loadScopes.timelines.begin();
      api.getRunTimeline(run.id, { signal: request.signal })
        .then((t) => {
          if (!request.isCurrent()) return;
          setTimelines((prev) => ({ ...prev, [run.id]: t }));
          setTimelineErrors((prev) => {
            if (!(run.id in prev)) return prev;
            const next = { ...prev };
            delete next[run.id];
            return next;
          });
        })
        .catch((error) => {
          if (!request.isCurrent() || isAbortError(error)) return;
          setTimelineErrors((prev) => ({ ...prev, [run.id]: String(error) }));
        });
    }
    if (!(run.id in manifests)) {
      const request = loadScopes.manifests.begin();
      api.getRunContextManifest(run.id, undefined, { signal: request.signal })
        .then((m) => {
          if (!request.isCurrent()) return;
          setManifests((prev) => ({ ...prev, [run.id]: m }));
          setManifestErrors((prev) => {
            if (!(run.id in prev)) return prev;
            const next = { ...prev };
            delete next[run.id];
            return next;
          });
        })
        .catch((error) => {
          if (!request.isCurrent() || isAbortError(error)) return;
          setManifestErrors((prev) => ({ ...prev, [run.id]: String(error) }));
        });
    }
  };

  const open = (run: RunSummary | undefined, slug: string) => {
    if (!run) {
      setExpanded(null);
      setExpandedCtx((cur) => (cur === slug ? null : slug));
      return;
    }
    setExpandedCtx(null);
    setExpanded((cur) => (cur === run.id ? null : run.id));
    loadRunContext(run);
  };

  const exactFocus = Boolean(focus?.runId || focus?.sliceId);
  const focusedRun = focus && (exactFocus
    ? runs.find((r) => r.role_slug === focus.role && r.id === focus.runId
        && (!focus.sliceId || r.step_id === focus.sliceId))
    : runs.filter((r) => r.role_slug === focus.role && (r.cycle_key ?? null) === focus.sliceKey)
        .sort((a, b) => String(b.started_at ?? "").localeCompare(String(a.started_at ?? "")))[0]);
  const focusAppliedRef = useRef<{ role: string; sliceKey: string | null; runId?: string | null; sliceId?: string | null } | null>(null);
  useEffect(() => {
    if (!focus || focusAppliedRef.current === focus || !runsLoaded) return;
    const candidate = focusedRun;
    if (candidate) {
      setExpanded(candidate.id);
      setExpandedCtx(null);
      loadRunContext(candidate);
    } else {
      setExpanded(null);
      setExpandedCtx(exactFocus ? null : focus.role);
    }
    if (candidate || !exactFocus) focusAppliedRef.current = focus;
  }, [focus, runsLoaded, runs]);

  // 本任务出现过的所有角色（含被 @ 拉入、但不在 assignees 里的角色）。
  const visibleSlugs = Array.from(new Set([
    ...slugs,
    ...(focus ? [focus.role] : []),
    ...runs.map((r) => r.role_slug),
  ]));

  return (
    <div className="role-sessions">
      {runsError && <p className="error">会话列表加载失败：{runsError}</p>}
      {runtimesError && <p className="error">角色运行时加载失败：{runtimesError}</p>}
      {subagentsError && <p className="error">子代理历史加载失败：{subagentsError}</p>}
      {visibleSlugs.length === 0 && <p className="muted">该任务还没有参与角色。可在新建任务时选择成员。</p>}
      {visibleSlugs.length > 0 && (
        <>
          <p className="muted">每个角色的当前会话状态；点击行展开执行日志与历史上下文。</p>
          <div className="role-live-legend" aria-label="角色状态图例">
            <span><i className="role-live-dot green" />空闲 / 完成</span>
            <span><i className="role-live-dot orange" />进行中 / 切换上下文</span>
            <span><i className="role-live-dot yellow" />等待人工</span>
            <span><i className="role-live-dot red" />排队 / 失败 / 返工</span>
            <span><i className="role-live-dot gray" />未参与 / 待办 / 已结束</span>
          </div>
        </>
      )}
      {visibleSlugs.map((slug) => {
        const claim = claims.get(slug);
        const stepRunId = stepRunByRole.get(slug);
        const rt = runtimes[slug];
        // 同一 task 多切片时，优先展示角色当前切片对应的 run，而不是最后一个 step run。
        const sliceRun = runs
          .filter((r) => r.role_slug === slug
            && (r.cycle_key ?? null)
              === (rt?.context_cycle_key ?? null))
          .sort((a, b) => (b.started_at ?? "").localeCompare(a.started_at ?? ""))[0];
        // 优先展示角色此刻真正执行的 run；排队/尚未投递的新 run 只有启动头。
        const currentRun = rt?.current_run_id && rt.current_task_id === task.id
          ? runs.find((r) => r.id === rt.current_run_id)
          : undefined;
        const run = focus?.role === slug ? focusedRun ?? undefined : currentRun
          || sliceRun
          || (stepRunId && runs.find((r) => r.id === stepRunId))
          || latestByRole.get(slug);
        const ctxList = (rt?.contexts ?? []).filter((c) => c.task_id === task.id);
        const focusCtx = focus?.role === slug
          ? ctxList.find((c) => (c.cycle_key ?? null) === (focus.sliceKey ?? null))
          : undefined;
        const ctxHere = focusCtx ?? ctxList.find(
          (c) => c.context_key && rt?.context_key && c.context_key === rt.context_key,
        ) ?? ctxList.find(
          (c) => (c.cycle_key ?? null)
            === (rt?.context_cycle_key ?? null),
        ) ?? ctxList[0];
        const wfSlice = ctxList.length
          ? (ctxHere?.cycle_key ?? rt?.context_cycle_key ?? null)
          : undefined;
        const queueCtx = rt?.queue_contexts?.find(
          (q) => q.task_id === task.id
            && (q.cycle_key ?? null) === (wfSlice ?? null));
        const queueInfo = rt?.queue_tasks?.find((q) => q.id === task.id);
        const queuedHere = queueCtx?.count ?? queueInfo?.count ?? 0;
        const returnPending = dispatches.some(
          (d) => d.target_role === slug
            && (d.status === "return_ready" || d.status === "returning"));
        const isFocusedRole = focus?.role === slug;
        const serverState = isFocusedRole
          ? focusedStates[slug]
          : roleStates[slug];
        const focusCycleKey = isFocusedRole ? (focus?.sliceKey ?? null) : undefined;
        let state = serverState
          ? roleStatusFromServer({
              ...serverState,
              currentStepId: rt?.current_step_id,
            })
          : taskRoleState({
              task,
              role: slug,
              runtime: rt,
              workflow,
              relatedTaskIds,
              sliceKey: isFocusedRole ? focusCycleKey : wfSlice,
              focusCycleKey,
              runStatus: run?.status ?? null,
              returnPending,
            });
        if (!rt) {
          state = {
            ...state, key: "loading", label: "加载中", tone: "gray",
            detail: "状态加载中…", title: "加载中 · 状态加载中…",
          };
        }
        const subagents = rt?.active_subagents ?? [];
        const runOpen = expanded === run?.id && !!run;
        const missingRun = isFocusedRole && exactFocus && !run;
        const ctxOpen = !missingRun && expandedCtx === slug;
        const isOpen = runOpen || ctxOpen;
        let detail = roleLiveDetail({
          detail: state.detail,
          state,
          serverState,
          runtime: rt,
          cycleTerm: CYCLE_TERM,
        });
        if (state.key === "idle" && ctxHere?.last_active_at) {
          detail += ` · ${formatShort(ctxHere.last_active_at)}`;
        } else if (state.key === "queued" && queuedHere > 0) {
          detail += ` · 当前${CYCLE_TERM} ${wfSlice ?? "task 级"} ${queuedHere} 条`;
        }
        return (
          <div key={slug} className={`rs-row-wrap ${focus?.role === slug ? "is-focused" : ""}`}>
            {missingRun && runsLoaded && <p className="muted">所选会话不可用</p>}
            <button className="rs-row" disabled={missingRun} onClick={() => open(run, slug)}>
              <span
                className={`role-live-dot ${state.tone}`}
                title={state.title}
                aria-label={state.title}
                role="img"
              />
              <span className={`status tone-${state.tone}`}>{state.label}</span>
              {subagents.length > 0 && (
                <span className="chip" title="运行时原生子代理，不是 Anvil 任务">
                  子代理 {subagents.length}
                </span>
              )}
              <RoleAvatar
                slug={slug}
                name={roleName(slug)}
                avatar={roleFor(slug)?.avatar}
                color={roleFor(slug)?.avatar_color}
                size={28}
                tone={state.tone}
              />
              <span className="rs-name">
                {roleName(slug)}
                <small className="muted"> {slug}</small>
              </span>
              {detail ? (
                <span className="rs-run muted">{detail}</span>
              ) : run ? (
                <span className="rs-run muted">
                  {runStatusLabel(run.status)} · {formatClock(run.started_at)}
                </span>
              ) : (
                <span className="rs-run muted">
                  {runsError ? "会话加载失败" : runsLoaded ? "尚无会话" : "加载中…"}
                </span>
              )}
              <span className="rs-chevron">{isOpen ? <Icon name="chevron-down" size={14} /> : <Icon name="chevron-right" size={14} />}</span>
            </button>
            {claim?.summary && <div className="rs-summary muted">提交摘要：{claim.summary}</div>}
            {ctxList.length > 1 && (
              <div className="rs-summary muted">
                {CYCLE_TERM}上下文：
                {ctxList.map((c) => (
                  <span key={c.context_key || c.cycle_key || "task"} className="chip"
                    style={{ marginLeft: 6 }}>
                    {c.cycle_key || "task 级"}
                    {c.has_session ? " · 已保留" : " · 无会话"}
                    {c.context_key && c.context_key === rt?.context_key ? " · 当前" : ""}
                  </span>
                ))}
              </div>
            )}

            {ctxOpen && (
              <div className="rs-detail">
                <div className="rs-detail-meta">
                  <strong>运行时上下文</strong>
                  <span className="muted">本任务暂无可用 run；角色可能正在其他 task/slice 工作</span>
                  {rt?.current_run_id && (
                    <a href={`/runs/${rt.current_run_id}`}>打开当前 run <Icon name="chevron-right" size={12} /></a>
                  )}
                </div>
                {ctxList.length === 0 ? (
                  <p className="muted">本任务还没有上下文槽；首次进入时会新建。</p>
                ) : (
                  <ul className="rs-timeline">
                    {ctxList.map((c) => (
                      <li key={c.context_key || c.cycle_key || "task"}>
                        <span className="mono">{c.cycle_key || "task 级"}</span>
                        <span className="muted">
                          {" · "}{c.has_session ? "已保留会话" : "无 session"}
                          {c.cwd ? ` · ${c.cwd}` : ""}
                        </span>
                        {c.context_key && c.context_key === rt?.context_key && (
                          <span className="chip" style={{ marginLeft: 6 }}>当前</span>
                        )}
                      </li>
                    ))}
                  </ul>
                )}
                <p className="muted">
                  队列：{queuedHere} 条；最近活跃：{ctxHere?.last_active_at ? formatShort(ctxHere.last_active_at) : "—"}
                </p>
                {subagents.length > 0 && (
                  <p className="muted">运行时子代理：{subagents.length} 个运行中</p>
                )}
              </div>
            )}
            {runOpen && run && (
              <div className="rs-detail">
                <div className="rs-detail-meta">
                  <span className="mono">run {run.id.slice(0, 8)}</span>
                  <span className={`status status-${run.status}`}>{runStatusLabel(run.status)}</span>
                  {run.failure_class && (
                    <span className="badge badge-in_progress"
                      title={run.failure_message || "失败分类"}>
                      {run.failure_class === "runtime_env_error"
                        ? "运行时环境错误（修复后可重试）" : run.failure_class}
                    </span>
                  )}
                  <a href={`/runs/${run.id}`}>打开完整会话页 <Icon name="chevron-right" size={12} /></a>
                </div>
                {subagents.length > 0 && (
                  <div className="rs-subagents">
                    <strong>运行时子代理</strong>
                    <ul>
                      {subagents.map((sub) => (
                        <li key={sub.tool_use_id}>
                          <span className="mono">{sub.subagent_type || sub.tool_name || "subagent"}</span>
                          {sub.description ? ` · ${sub.description}` : ""}
                          <span className="muted"> · {sub.status || "running"}</span>
                          {sub.result_summary ? (
                            <div className="muted">{sub.result_summary}</div>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                    <p className="muted">
                      子代理由运行时管理；Anvil 只展示可观测到的状态和结果，不保证完整子上下文。
                    </p>
                  </div>
                )}
                {(subagentHistory[run.id]?.length ?? 0) > 0 && (
                  <div className="rs-subagents">
                    <strong>子代理历史</strong>
                    <span className="muted"> · 运行时管理，Anvil 只观测</span>
                    <ul>
                      {(subagentHistory[run.id] ?? []).map((sub) => (
                        <li key={sub.id}>
                          <span className={`status status-${sub.status}`}>
                            {sub.status === "running" ? "运行中"
                              : sub.status === "completed" ? "已完成"
                                : sub.status === "interrupted" ? "已中断" : sub.status}
                          </span>{" "}
                          <span className="mono">
                            {sub.subagent_type || sub.tool_name || "subagent"}
                          </span>
                          {sub.description ? ` · ${sub.description}` : ""}
                          {sub.step_id ? <span className="muted"> · {sub.step_id}</span> : null}
                          {sub.interrupt_reason ? (
                            <span className="muted"> · {sub.interrupt_reason}</span>
                          ) : null}
                          {sub.result_summary ? (
                            <div className="muted">{sub.result_summary}</div>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                <div className="rs-tabs">
                  <button className={`small ${subTab === "log" ? "primary" : ""}`} onClick={() => setSubTab("log")}>完整交互（上下文 / 模型 / 工具）</button>
                  <button className={`small ${subTab === "timeline" ? "primary" : ""}`} onClick={() => setSubTab("timeline")}>历史上下文（时间线）</button>
                  <button className={`small ${subTab === "manifest" ? "primary" : ""}`} onClick={() => setSubTab("manifest")}>上下文来源</button>
                  <button className="small" onClick={() => {
                    const request = loadScopes.logs.begin();
                    setLogs((prev) => {
                      const next = { ...prev };
                      delete next[run.id];
                      return next;
                    });
                    api.getRunLog(run.id, { signal: request.signal })
                      .then((r) => {
                        if (!request.isCurrent()) return;
                        setLogs((prev) => ({ ...prev, [run.id]: r.exists ? r.content : "（该会话暂无日志）" }));
                      })
                      .catch((error) => {
                        if (!request.isCurrent() || isAbortError(error)) return;
                        setLogs((prev) => ({ ...prev, [run.id]: "（日志读取失败）" }));
                      });
                  }}>刷新日志</button>
                </div>
                {subTab === "log" && (
                  logs[run.id] === undefined ? (
                    <p className="muted">加载中…</p>
                  ) : isHeaderOnlyRunLog(logs[run.id]) ? (
                    <>
                      <p className="muted">{HEADER_ONLY_RUN_LOG_HINT}</p>
                      <pre className="run-log">{logs[run.id]}</pre>
                    </>
                  ) : (
                    <pre className="run-log">{logs[run.id]}</pre>
                  )
                )}
                {subTab === "timeline" && (
                  <ul className="rs-timeline">
                    {timelineErrors[run.id] && (
                      <li className="error">上下文事件加载失败：{timelineErrors[run.id]}</li>
                    )}
                    {!timelineErrors[run.id] && (timelines[run.id] ?? []).length === 0 && (
                      <li className="muted">暂无上下文事件。</li>
                    )}
                    {(timelines[run.id] ?? []).map((ev) => (
                      <li key={ev.key}>
                        <span className="muted mono">{formatClock(ev.ts)}</span>{" "}
                        <strong>{ev.role ?? "system"}</strong>{" "}
                        <span>{describeEvent(ev)}</span>
                      </li>
                    ))}
                  </ul>
                )}
                {subTab === "manifest" && (
                  <div className="rs-manifest">
                    {manifestErrors[run.id] && (
                      <li className="error">上下文清单加载失败：{manifestErrors[run.id]}</li>
                    )}
                    {!manifestErrors[run.id] && (manifests[run.id] ?? []).length === 0 && (
                      <p className="muted">暂无上下文清单（历史 run 可能未记录）。</p>
                    )}
                    {(manifests[run.id] ?? []).map((m) => (
                      <div key={m.id} className="rs-manifest-group">
                        <div className="muted">
                          <strong>{m.kind}</strong> · {m.total_chars} chars · {formatClock(m.created_at)}
                        </div>
                        <ul className="rs-timeline">
                          {m.blocks.map((b, i) => (
                            <li key={`${m.id}-${i}`}>
                              <span className="muted mono">[{b.layer ?? "?"}]</span>{" "}
                              <strong>{b.name ?? b.kind ?? "block"}</strong>{" "}
                              <span className="muted">
                                {b.chars ?? 0} chars · {b.injected ? "注入" : (b.reason ?? "省略")}
                              </span>
                              {b.source_ids?.length ? (
                                <span className="muted mono"> · {b.source_ids.slice(0, 3).join(", ")}</span>
                              ) : null}
                            </li>
                          ))}
                        </ul>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
