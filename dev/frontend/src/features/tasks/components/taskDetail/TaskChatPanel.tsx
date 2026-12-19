import { useEffect, useMemo, useState } from "react";
import { api } from "../../../../app/api";
import { IntentBriefCard } from "../IntentBriefCard";
import { DraftParticipants } from "../DraftParticipants";
import { DraftWorkflowView } from "../../../workflow/components/DraftWorkflowView";
import { confirmDialog, promptDialog } from "../../../../shared/ui/dialogs";
import { promptReviewFeedback } from "../../model/reviewFeedback";
import { TaskSidePanel } from "./TaskSidePanel";
import {
  TL_FILTERS, draftBlockerText,
} from "./taskDetailHelpers";
import { ChatComposer } from "./ChatComposer";
import { ChatMessageItem } from "./ChatMessageItem";
import { useChatComposer } from "../../hooks/useChatComposer";
import { assignableRoles } from "../../model/chatMentions";
import {
  deriveChatPending, filterTimelineEvents,
} from "../../model/chatPending";
import type { TaskDetailModel } from "../../hooks/useTaskDetailData";
import {
  TIMELINE_RENDER_WINDOW,
  timelineRenderWindow,
} from "../../model/taskTimelinePage";

export function TaskChatPanel({ model }: { model: TaskDetailModel }) {
  const task = model.task!;
  const {
    id, clarification, timeline, roles, assignee, setAssignee, comment, setComment,
    mention, setMention, mentionIndex, setMentionIndex, inputRef, blurTimerRef,
    drafts, dispatchNote, setDispatchNote, tlKind, setTlKind,
    workflowHeader: workflow, plannerActive, planningActive, refresh, refreshDrafts,
    refreshWorkflow, act, busy, panel, scrollToBottom, scrollToTop,
    onThreadScroll, threadRef, pinnedRef, highlightKey, finishHighlight,
    autoScrollingRef, timelineHasMore, timelineLoadingEarlier, timelineLoading,
    loadEarlierTimeline,
  } = model;

  const composer = useChatComposer({
    id, task, roles, clarification, comment, setComment, mention, setMention,
    mentionIndex, setMentionIndex, inputRef, blurTimerRef, act, pinnedRef,
    scrollToBottom,
  });
  const { roleTokens, displayNameFor } = composer;
  const assignable = assignableRoles(roles);
  const pendingDrafts = drafts.filter((d) => d.status === "pending");

  const filteredTimeline = useMemo(
    () => filterTimelineEvents(timeline, tlKind),
    [timeline, tlKind],
  );
  const [timelineLimit, setTimelineLimit] = useState(TIMELINE_RENDER_WINDOW);
  const [timelineAnchor, setTimelineAnchor] = useState<string | null>(highlightKey);
  useEffect(() => {
    setTimelineLimit(TIMELINE_RENDER_WINDOW);
  }, [task.id, tlKind]);
  useEffect(() => {
    if (highlightKey) setTimelineAnchor(highlightKey);
  }, [highlightKey]);
  // 只渲染最近窗口；用户显式展开/深链高亮时才渲染更早的已加载行。
  // 高亮淡出/URL 清理后仍保留目标行作为窗口锚点，避免回落到最新 120 条时把目标刷掉。
  const timelineWindow = useMemo(() => timelineRenderWindow(
    filteredTimeline, timelineLimit, highlightKey ?? timelineAnchor),
  [filteredTimeline, timelineLimit, highlightKey, timelineAnchor]);
  // Inbox「去回复」带 ?highlight=activity-<id>：先把目标消息纳入窗口，再滚动高亮。
  useEffect(() => {
    if (highlightKey) setTlKind("all");
  }, [highlightKey, setTlKind]);
  const highlightTargetLoaded = Boolean(
    highlightKey && timeline.some((ev) => ev.key === highlightKey));
  // 目标可能早于最新一页：等待更早分页加载完成，不能因为短暂找不到就清掉高亮。
  useEffect(() => {
    if (!highlightKey || highlightTargetLoaded) return;
    if (timelineLoading || timelineLoadingEarlier) return;
    if (timelineHasMore) return;
    if (timeline.length === 0) return;
    finishHighlight();
  }, [highlightKey, highlightTargetLoaded, timelineLoading,
      timelineLoadingEarlier, timelineHasMore, timeline.length, finishHighlight]);
  useEffect(() => {
    if (!highlightKey || !highlightTargetLoaded) return;
    let cancelled = false;
    let tries = 0;
    let poll: number | undefined;
    let settle: number | undefined;
    let raf = 0;
    let retryTimer: number | undefined;

    const scrollInThread = (el: HTMLElement) => {
      const container = threadRef.current;
      if (!container) {
        el.scrollIntoView({ block: "center" });
        return;
      }
      const c = container.getBoundingClientRect();
      const e = el.getBoundingClientRect();
      const top = container.scrollTop + (e.top - c.top)
        - container.clientHeight / 2 + el.offsetHeight / 2;
      container.scrollTo({ top: Math.max(0, top), behavior: "auto" });
    };

    const finish = (el: HTMLElement) => {
      el.classList.add("is-highlighted");
      autoScrollingRef.current = true;
      const scroll = () => {
        if (!cancelled) scrollInThread(el);
      };
      scroll();
      raf = window.requestAnimationFrame(scroll);
      retryTimer = window.setTimeout(scroll, 120);
      window.setTimeout(() => { autoScrollingRef.current = false; }, 300);
      window.setTimeout(() => el.classList.remove("is-highlighted"), 3000);
      settle = window.setTimeout(() => {
        if (!cancelled) finishHighlight();
      }, 600);
    };

    const tick = () => {
      if (cancelled) return;
      const el = document.getElementById(highlightKey);
      if (el) {
        finish(el);
        return;
      }
      tries += 1;
      if (tries < 25) poll = window.setTimeout(tick, 100);
      else finishHighlight();
    };
    tick();

    return () => {
      cancelled = true;
      if (poll !== undefined) window.clearTimeout(poll);
      if (settle !== undefined) window.clearTimeout(settle);
      if (retryTimer !== undefined) window.clearTimeout(retryTimer);
      window.cancelAnimationFrame(raf);
      autoScrollingRef.current = false;
    };
  }, [highlightKey, highlightTargetLoaded, finishHighlight, autoScrollingRef, threadRef]);

  const pending = deriveChatPending(task, clarification, timeline);
  const { awaitingQuestionMessage, cindyPending } = pending;
  const chatErrors = [
    model.timelineError && `时间线加载失败：${model.timelineError}`,
    model.timelineEarlierError && `更早消息加载失败：${model.timelineEarlierError}`,
    model.clarificationError && `澄清状态加载失败：${model.clarificationError}`,
    model.decisionsError && `决策列表加载失败：${model.decisionsError}`,
    model.draftsError && `草案列表加载失败：${model.draftsError}`,
    model.runsError && `运行列表加载失败：${model.runsError}`,
    model.roleRuntimesError && `角色运行时加载失败：${model.roleRuntimesError}`,
  ].filter((message): message is string => Boolean(message));

  return (
    <>
      <IntentBriefCard taskId={id} state={clarification}
        planningActive={planningActive}
        draftPending={drafts.some((d) => d.status === "pending")}
        hasWorkflow={Boolean(workflow)}
        pendingQuestions={awaitingQuestionMessage}
        onChanged={() => { void refresh(); }}
        onStateUpdated={model.setClarification} />
      {chatErrors.length > 0 && (
        <div className="error small" role="alert">
          {chatErrors.join("；")}{" "}
          <button type="button" className="small"
            onClick={() => { void refresh(); }}>重试</button>
        </div>
      )}
      <div
        className={`task-layout ${panel.collapsed ? "panel-collapsed" : ""}`}
        style={panel.style}
      >
        {/* 左：会话流 */}
        <div className="task-main">
          <div className="session-actions">
            <div className="session-actions-primary">
            {task.status === "todo" && !task.plan_first && !workflow
              && !drafts.some((d) => d.status === "pending") && (task.assignees?.length ?? 0) === 0
              && !plannerActive && (
              <>
                <select value={assignee} onChange={(e) => setAssignee(e.target.value)} title="选择要指派的角色">
                  <option value="">选择角色…</option>
                  {assignable.map((r) => (
                    <option key={r.slug} value={r.slug}>{r.display_name}</option>
                  ))}
                </select>
                <button
                  className="primary"
                  onClick={() => act(async () => {
                    await api.assignRoles(id, [assignee]);
                    await api.startRun(assignee, id);
                  })}
                  disabled={busy || !assignee}
                >指派并执行</button>
              </>
            )}
            {task.status === "todo" && clarification?.status !== "in_progress"
              && clarification?.status !== "stale" && planningActive && (
              <span className="muted">Cindy 正在规划工作流，请到收件箱处理草案。</span>
            )}
            {(task.status === "todo" || task.status === "in_progress")
              && !(workflow && workflow.status === "running")
              && clarification?.status !== "in_progress"
              && clarification?.status !== "stale"
              && !planningActive && !drafts.some((d) => d.status === "pending") && (
              <button
                className="primary"
                disabled={busy}
                title="0 角色时 Cindy 会先分析并建议角色；plan_first 或多角色任务先由 planner/Cindy 澄清需求并规划工作流；单角色任务若无标签或知识仓库匹配较弱，也会先由 Cindy 识别知识仓库。草案经你批准后执行。这是启动/规划入口，不是派遣子任务。"
                onClick={() => act(async () => {
                  const res = await api.dispatchTask(id);
                  setDispatchNote(
                    res.mode === "clarifying"
                      ? null
                      : res.mode === "planning"
                        ? (task.assignees?.length
                            ? `规划助理 ${res.planner} 正在分析任务并设计工作流…草案将出现在收件箱，批准后自动启动步骤执行。`
                            : `规划助理 ${res.planner} 正在分析任务与角色缺口；若角色不足，会先提交角色建议等待你审批。`)
                        : res.mode === "pending_review"
                          ? (res.draft_kind === "role_suggestion"
                              ? "已有待审角色建议，请到收件箱审阅批准。"
                              : "已有待审工作流草案，请到收件箱审阅批准。")
                          : "已直接启动参与角色执行。");
                })}
              >{clarification?.status === "none" && clarification?.can_start
                  ? "启动（Cindy 先澄清）"
                  : clarification?.status === "confirmed"
                    ? "启动（Cindy 规划）"
                    : clarification?.status === "skipped"
                      ? "启动（直接规划）"
                      : (task.assignees?.length ?? 0) === 0
                        ? "启动（Cindy 分析并建议角色）"
                        : (task.assignees?.length ?? 0) >= 2
                          ? "启动（先由 Cindy 规划）"
                          : task.plan_first
                            ? "启动（先规划工作流）"
                            : (!task.knowledge_binding_locked
                                && ["needs_cindy", "suggested", "fallback"].includes(
                                  task.knowledge_binding_state ?? ""))
                              ? "启动（Cindy 识别知识仓库）"
                              : "启动并执行"}</button>
            )}
            {clarification?.can_retry && (
              <button
                className="small"
                disabled={busy}
                title="上一次澄清没有继续运行；重新开始一轮澄清"
                onClick={() => act(() => api.startClarification(id))}
              >重新澄清</button>
            )}
            </div>
            {(task.status === "in_progress" || task.status === "done"
              || task.status === "closed") && (
              <div className="session-actions-lifecycle" role="group"
                aria-label="任务收尾操作">
                <span className="session-actions-label">任务收尾</span>
                {task.status === "in_progress" && (
                  <>
                    <button className="small" title="放弃当前认领，任务退回待启动"
                      onClick={() => act(() => api.unclaimTask(id))}
                      disabled={busy}>放弃</button>
                    <button
                      className={workflow?.status === "running" ? "danger" : "primary"}
                      disabled={busy}
                      onClick={() => act(async () => {
                        if (workflow?.status === "running") {
                          const ok = await confirmDialog({
                            title: "终止当前 workflow 并提交评审？",
                            message: "当前工作流仍在执行。提交评审会先终止它，"
                              + "正在跑的步骤和 run 会被放弃。",
                            confirmLabel: "终止并提交",
                            danger: true,
                          });
                          if (!ok) return;
                          await api.submitTask(id, { force_terminate_workflow: true });
                          return;
                        }
                        await api.submitTask(id);
                      })}>
                      {workflow?.status === "running"
                        ? "终止 workflow 并提交评审"
                        : task.assignees?.length > 0 ? "人工收口并提交评审" : "提交评审"}
                    </button>
                  </>
                )}
                {task.status === "done" && <span className="muted">已完成。</span>}
                {task.status === "closed" && (
                  <button className="small" onClick={() => act(() => api.reopenTask(id))}
                    disabled={busy}>重新打开</button>
                )}
              </div>
            )}
          </div>

          {dispatchNote && <p className="muted">{dispatchNote}</p>}

          {drafts.filter((d) => d.status === "pending" && d.kind === "role_suggestion").map((d) => {
            const mode = d.tree?.apply_mode === "authorize" ? "authorize" : "create_bind";
            const suggested = d.tree?.requested_assignees?.length
              ? d.tree.requested_assignees
              : (d.tree?.suggested_roles || []).map((r) => r.slug);
            return (
              <p className="muted" key={d.id}>
                {mode === "authorize" ? "角色追加授权待审批" : "角色建议待审批"}
                （{suggested.join("、") || "无角色"}）。
                {mode === "authorize"
                  ? "批准后由规划者创建/绑定；角色未全部创建并绑定前，工作流不能批准。"
                  : "批准会创建/绑定角色；完成后才能批准工作流。"}
                {" "}<a href="/inbox">去收件箱处理</a>。
              </p>
            );
          })}
          {drafts.filter((d) => d.status === "pending" && d.kind !== "role_suggestion").length > 0 && (
            <section className="session-thread draft-review-panel">
              <h2 className="pane-title">工作流草案 · 待审批</h2>
              {drafts.filter((d) => d.status === "pending" && d.kind !== "role_suggestion").map((d) => (
                <div key={d.id} className="card" style={{ marginBottom: 8 }}>
                  <strong>{d.goal}</strong>
                  <div className="muted">
                    by {d.created_by}
                    {d.tree?.leader && <> · leader：{d.tree.leader}</>}
                    {d.tree?.steps?.length
                      ? <> · {d.tree.steps.length} 个步骤</>
                      : d.tree?.children
                        ? <> · {d.tree.children.length} 个子任务</>
                        : null}
                  </div>
                  {d.kind === "workflow" && <DraftParticipants draftId={d.id} />}
                  {d.kind === "workflow_revision" && d.tree?.impact && (
                    <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                      <strong>{d.tree.impact.classification}</strong>
                      {" · "}{d.tree.impact.summary}
                      {(d.tree.impact.blocked_by?.length ?? 0) > 0 && (
                        <> · 阻塞：{d.tree.impact.blocked_by!
                          .map((b) => `${b.step_id || "?"}(${b.status || "?"})`).join("、")}</>
                      )}
                    </div>
                  )}
                  <details className="draft-details">
                    <summary>
                      查看草稿详情
                      {d.tree?.steps?.length
                        ? `（${d.tree.steps.length} 个步骤）`
                        : d.tree?.children?.length
                          ? `（${d.tree.children.length} 个子任务）`
                          : ""}
                    </summary>
                    <DraftWorkflowView tree={d.tree} matrix={d.evidence_coverage_matrix} />
                    {d.tree?.feedback_rules?.length ? (
                      <div className="muted">反馈路径：{d.tree.feedback_rules.join("；")}</div>
                    ) : null}
                  </details>
                  {(d.role_suggestion_blockers?.length ?? 0) > 0 && (
                    <div className="inbox-blocker">
                      {draftBlockerText(d.role_suggestion_blockers)}
                    </div>
                  )}
                  <div className="card-actions">
                    {d.kind === "workflow" && (
                      <a className="small button-like" href={`/templates?draft=${encodeURIComponent(d.id)}`}>
                        在模板工作台只读预览
                      </a>
                    )}
                    <button
                      className="primary small"
                      disabled={busy || (d.role_suggestion_blockers?.length ?? 0) > 0}
                      title={(d.role_suggestion_blockers?.length ?? 0) > 0
                        ? draftBlockerText(d.role_suggestion_blockers) : undefined}
                      onClick={() => act(async () => {
                        if (d.kind === "workflow_revision") {
                          const rerunNote = d.tree?.impact?.classification === "safe_external"
                            ? "\n旁路节点完成后，目标步骤会等待其结果再继续或重跑。"
                            : "";
                          const ok = await confirmDialog({
                            title: "应用工作流增量修订？",
                            message: `${d.tree?.impact?.summary || ""}\n`
                              + "当前执行会继续，不会终止或从头重跑。"
                              + rerunNote,
                            confirmLabel: "应用修订",
                          });
                          if (!ok) return;
                          await api.approveDraft([d.id]);
                        } else if (d.kind === "workflow" && workflow?.status === "running") {
                          const ok = await confirmDialog({
                            title: "终止当前执行并重新开始？",
                            message: "任务当前有运行中的执行。批准后会终止当前执行并从头"
                              + "重新开始，旧执行保留为历史。",
                            confirmLabel: "终止并重跑",
                            danger: true,
                          });
                          if (!ok) return;
                          const reason = await promptDialog({
                            title: "重新执行原因",
                            message: "可留空；原因会写入任务会话。",
                            confirmLabel: "继续",
                            input: { placeholder: "为什么需要重新执行？" },
                          });
                          if (reason === null) return;
                          await api.approveDraft([d.id], {
                            restart_running: true,
                            restart_reason: reason.trim() || undefined,
                          });
                        } else {
                          await api.approveDraft([d.id]);
                        }
                        await Promise.all([refreshWorkflow(), refreshDrafts()]);
                      })}
                    >{(d.role_suggestion_blockers?.length ?? 0) > 0 ? "先处理角色建议"
                      : d.kind === "workflow_revision" ? "应用修订（不重启）"
                        : d.kind === "workflow" ? "批准并启动工作流"
                          : "批准并落板（步骤按依赖自动启动）"}</button>
                  </div>
                </div>
              ))}
            </section>
          )}

          <section className="session-thread session-thread-main" ref={threadRef} onScroll={onThreadScroll}>
            <div className="thread-head">
              <div className="thread-head-left">
                <h2 className="pane-title">会话 · {filteredTimeline.length} 条</h2>
                {timelineHasMore && (
                  <button className="small thread-load-earlier"
                    disabled={timelineLoadingEarlier}
                    onClick={() => { void loadEarlierTimeline(); }}>
                    {timelineLoadingEarlier ? "加载中…" : "加载更早消息"}
                  </button>
                )}
              </div>
              <div className="thread-head-right">
                <button className="small thread-jump" onClick={scrollToTop}
                  title="跳到最早一条消息">最早</button>
                <button className="small thread-jump"
                  onClick={() => scrollToBottom("smooth")}
                  title="跳到最新一条消息">最新</button>
                <div className="thread-filters">
                  {TL_FILTERS.map((f) => (
                    <button key={f.key} className={`small ${tlKind === f.key ? "primary" : ""}`}
                      title={f.key === "dialog" ? "默认只显示评论与 @提及" : undefined}
                      onClick={() => setTlKind(f.key)}>{f.label}</button>
                  ))}
                </div>
              </div>
            </div>
            {model.timelineLoading && timeline.length === 0 && (
              <p className="muted">正在加载会话…</p>
            )}
            {!model.timelineLoading && !model.timelineError && filteredTimeline.length === 0 && (
              <div className="muted empty">
                <div>
                  当前筛选（{TL_FILTERS.find((f) => f.key === tlKind)?.label ?? tlKind}）下没有交互。
                </div>
                {tlKind === "dialog" && <div>默认只显示评论与 @提及。</div>}
                {tlKind !== "all" && timeline.length > 0 && (
                  <button className="small" style={{ marginTop: 8 }}
                    onClick={() => setTlKind("all")}>
                    查看全部 {timeline.length} 条
                  </button>
                )}
              </div>
            )}
            {timelineWindow.hiddenBefore > 0 && (
              <button
                type="button"
                className="small load-earlier"
                onClick={() => setTimelineLimit((limit) => (
                  limit + TIMELINE_RENDER_WINDOW
                ))}
              >
                显示更早的 {timelineWindow.hiddenBefore} 条（已加载）
              </button>
            )}
            {timelineWindow.visible.map((ev) => (
              <ChatMessageItem
                key={ev.key}
                model={model}
                ev={ev}
                roleTokens={roleTokens}
                displayNameFor={displayNameFor}
              />
            ))}

            {(pendingDrafts.length > 0 || task.status === "in_review") && (
              <div className="chat-human-actions">
                {pendingDrafts.map((draft) => (
                  <div className="chat-action-card" key={draft.id}>
                    <div>
                      <strong>
                        {draft.kind === "role_suggestion"
                          ? "待审批的角色建议"
                          : draft.kind === "workflow_revision"
                            ? "待审批的工作流修订"
                            : "待审批的工作流草案"}
                      </strong>
                      <span className="muted"> · {draft.goal}</span>
                    </div>
                    <div className="card-actions">
                      <button className="small primary" disabled={busy}
                        onClick={() => act(async () => {
                          if (draft.kind === "workflow"
                              && workflow?.status === "running") {
                            const ok = await confirmDialog({
                              title: "终止当前执行并重新开始？",
                              message: "批准后会终止当前执行并从头开始；旧执行保留为历史。",
                              confirmLabel: "终止并重跑",
                              danger: true,
                            });
                            if (!ok) return;
                            await api.approveDraft([draft.id], {
                              restart_running: true,
                              restart_reason: "从任务会话交互卡批准草案",
                            });
                          } else {
                            await api.approveDraft([draft.id]);
                          }
                          await Promise.all([refresh(), refreshWorkflow(), refreshDrafts()]);
                        })}>批准并启动</button>
                      <button className="small danger" disabled={busy}
                        onClick={() => {
                          void (async () => {
                            const ok = await confirmDialog({
                              title: "驳回这份草案？",
                              message: "驳回后 Cindy 会根据任务状态决定是否重新规划。",
                              confirmLabel: "驳回",
                              danger: true,
                            });
                            if (!ok) return;
                            await act(async () => {
                              await api.rejectDraft(draft.id);
                              await Promise.all([refresh(), refreshDrafts()]);
                            });
                          })();
                        }}>驳回</button>
                      <a className="small" href="/inbox">在收件箱处理</a>
                    </div>
                  </div>
                ))}
                {task.status === "in_review" && (
                  <div className="chat-action-card">
                    <div><strong>该任务等待你评审</strong></div>
                    <div className="card-actions">
                      <button className="small primary" disabled={busy}
                        onClick={() => act(() => api.reviewTask(id, true))}>通过</button>
                      <button className="small danger" disabled={busy}
                        onClick={() => {
                          void (async () => {
                            const feedback = await promptReviewFeedback();
                            if (feedback === null) return;
                            void act(() => api.reviewTask(id, false, { feedback }));
                          })();
                        }}>驳回</button>
                      <a className="small" href="/inbox">在收件箱处理</a>
                    </div>
                  </div>
                )}
              </div>
            )}
          </section>

          <ChatComposer model={model} composer={composer} cindyPending={cindyPending} />
        </div>

        {/* 右：任务信息面板 */}
        <div
          className={`splitter ${panel.dragging ? "dragging" : ""}`}
          role="separator"
          aria-orientation="vertical"
          aria-label="调整任务信息面板宽度"
          aria-valuemin={300}
          aria-valuemax={560}
          aria-valuenow={panel.width}
          tabIndex={0}
          onPointerDown={panel.onPointerDown}
          onKeyDown={panel.onKeyDown}
          onDoubleClick={panel.reset}
        />
        <TaskSidePanel model={model.sideModel} />
      </div>
    </>
  );
}
