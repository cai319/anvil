import { useEffect, useMemo, useState, type KeyboardEvent } from "react";
import { api, isOnboardingRole, type Role } from "../../../../app/api";
import { IntentBriefCard } from "../IntentBriefCard";
import { ClarifyQuestions, parseClarifyQuestions } from "../ClarifyQuestions";
import { DecisionCard } from "../DecisionCard";
import { parseDecisionCard } from "../../model/decisionCard";
import { DraftParticipants } from "../DraftParticipants";
import { DraftWorkflowView } from "../../../workflow/components/DraftWorkflowView";
import { RoleAvatar } from "../../../../shared/ui/RoleAvatar";
import { Icon } from "../../../../shared/ui/Icon";
import { confirmDialog, promptDialog } from "../../../../shared/ui/dialogs";
import { promptReviewFeedback } from "../../model/reviewFeedback";
import { formatClock, formatDuration } from "../../../../shared/ui/time";
import { runStatusLabel } from "../../../../shared/domain/statusPresentation";
import { stripSliceCriteria } from "../../../../shared/domain/internalMarkers";
import { TaskSidePanel } from "./TaskSidePanel";
import {
  MENTION_BOUNDARY, SYSTEM_SENDERS, TL_FILTERS, describe, draftBlockerText,
  mentionChips, parseSystemNotice, renderMentionText,
} from "./taskDetailHelpers";
import type { TaskDetailModel } from "../../hooks/useTaskDetailData";
import {
  TIMELINE_RENDER_WINDOW,
  timelineRenderWindow,
} from "../../model/taskTimelinePage";

/** 直接回复某条 @human：自动路由回发送者，不用用户手写 @。 */
function HumanReplyBox({ taskId, target, requestId, onSent }: {
  taskId: string;
  target: string;
  requestId?: string;
  onSent: () => void;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const send = () => {
    const message = text.trim();
    if (!message || busy) return;
    setBusy(true);
    setError(null);
    void api.mentionTask(
      taskId, target, message, undefined,
      requestId ? { request_id: requestId } : undefined)
      .then(() => { setText(""); onSent(); })
      .catch((e) => setError(String(e)))
      .finally(() => setBusy(false));
  };
  return (
    <div className="human-reply-box">
      <input
        value={text}
        placeholder={`直接回复 ${target}（也可在下方输入框 @ 回复）`}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            send();
          }
        }}
        disabled={busy}
      />
      <button className="small primary" onClick={send}
        disabled={busy || !text.trim()}>回复</button>
      {error && <span className="error small">{error}</span>}
    </div>
  );
}

export function TaskChatPanel({ model }: { model: TaskDetailModel }) {
  // 父级已保证 task 非空（否则不会渲染本面板）；这里用断言避免在 hooks 之前提前返回。
  const task = model.task!;
  const {
    id, clarification, timeline, roles, assignee, setAssignee, comment, setComment,
    mention, setMention, mentionIndex, setMentionIndex, inputRef, blurTimerRef,
    drafts, setDrafts, dispatchNote, setDispatchNote, tlKind, setTlKind,
    workflowHeader: workflow, plannerActive, planningActive, refresh, refreshWorkflow, act,
    busy, decisionsById, answerDecision, panel, scrollToBottom, scrollToTop,
    onThreadScroll, threadRef, pinnedRef, highlightKey, finishHighlight,
    autoScrollingRef, timelineHasMore, timelineLoadingEarlier, loadEarlierTimeline,
  } = model;

  const assignableRoles = roles.filter((r) => !r.deleted && !isOnboardingRole(r));
  const pendingDrafts = drafts.filter((d) => d.status === "pending");
  const timelineIndex = useMemo(
    () => new Map(timeline.map((ev, index) => [ev.key, index])),
    [timeline]);
  // 与收件箱同一口径：该 @human 之后出现 human 的评论/定向 mention 即视为已处理，
  // 避免会话里还保留一个可点击的快速回复框。
  const humanReplyAfter = (key: string, sender: string): boolean => {
    const index = timelineIndex.get(key);
    if (index === undefined) return false;
    return timeline.slice(index + 1).some((ev) => {
      if (ev.role !== "human") return false;
      if (ev.kind === "comment") return true;
      if (ev.kind !== "mention") return false;
      const payload = ev.payload as Record<string, unknown>;
      return String(payload.target ?? "") === sender
        || Boolean(payload.reply_to);
    });
  };

  // 优先联想任务参与角色；Cindy（onboarding 助理）和 task.planner 指向的真实角色始终加入：
  // 系统 @human 通知由它们发出，human 需要能直接 @ 回去答复。
  const assignedToTask = new Set(task.assignees ?? []);
  const baseMentionRoles = assignedToTask.size
    ? assignableRoles.filter((r) => assignedToTask.has(r.slug))
    : assignableRoles;
  const onboardingAssistant = roles.find((r) => isOnboardingRole(r));
  const plannerRole = task.planner
    ? roles.find((r) => r.slug === task.planner)
    : undefined;
  const extraSeen = new Set<string>();
  const extraMentionRoles = [onboardingAssistant, plannerRole]
    .filter((r): r is Role => r !== undefined && !r.deleted)
    .filter((r) => {
      if (baseMentionRoles.some((x) => x.slug === r.slug)
          || extraSeen.has(r.slug)) return false;
      extraSeen.add(r.slug);
      return true;
    });
  // Cindy/planner 放前面：候选最多只显示 10 条，不能让它们被大量任务成员挤出。
  const mentionRoles = [...extraMentionRoles, ...baseMentionRoles];

  // slug 是后台身份；display_name 是界面昵称。两者都注册为 token，
  // 发送时统一解析回 slug，保证消息正文可显示昵称、后台仍按 slug 激活角色。
  const roleTokens = new Map<string, string>();
  mentionRoles.forEach((r) => {
    roleTokens.set(r.slug.toLowerCase(), r.slug);
    if (r.display_name) roleTokens.set(r.display_name.toLowerCase(), r.slug);
  });

  // human 是自然人身份，后台 slug 固定为 human，界面统一显示「你（自然人）」。
  roleTokens.set("human", "human");
  roleTokens.set("你（自然人）", "human");
  const displayNameFor = (slug: string) =>
    slug === "human"
      ? "你（自然人）"
      : (roles.find((r) => r.slug === slug)?.display_name || slug);

  const mentionQuery = (mention?.query || "").toLowerCase();
  const seenMentionSlugs = new Set<string>();
  const mentionCandidates = mentionRoles.filter((r) => {
    if (seenMentionSlugs.has(r.slug)) return false;
    seenMentionSlugs.add(r.slug);
    const name = r.display_name || r.slug;
    return !mentionQuery
      || r.slug.toLowerCase().includes(mentionQuery)
      || name.toLowerCase().includes(mentionQuery);
  }).map((r) => ({ slug: r.slug, name: r.display_name || r.slug })).slice(0, 10);

  // 从光标位置向前找 @token；只有 @ 位于开头/空白/标点后才触发联想。
  const syncMention = (value: string, caret: number | null) => {
    const pos = caret ?? value.length;
    const before = value.slice(0, pos);
    const at = before.lastIndexOf("@");
    if (at < 0) {
      setMention(null);
      return;
    }
    const prev = at > 0 ? before[at - 1] : "";
    if (prev && !MENTION_BOUNDARY.test(prev)) {
      setMention(null);
      return;
    }
    const query = before.slice(at + 1);
    if (/\s/.test(query)) {
      setMention(null);
      return;
    }
    setMention({ start: at, query });
    setMentionIndex(0);
  };

  const insertMention = () => {
    if (blurTimerRef.current != null) {
      window.clearTimeout(blurTimerRef.current);
      blurTimerRef.current = null;
    }
    const el = inputRef.current;
    const focused = el != null && document.activeElement === el;
    const start = focused && el.selectionStart != null ? el.selectionStart : comment.length;
    const end = focused && el.selectionEnd != null ? el.selectionEnd : start;
    const before = comment.slice(0, start);
    const token = before && !MENTION_BOUNDARY.test(before.slice(-1)) ? " @" : "@";
    const next = comment.slice(0, start) + token + comment.slice(end);
    setComment(next);
    const caret = start + token.length;
    syncMention(next, caret);
    requestAnimationFrame(() => {
      el?.focus();
      el?.setSelectionRange(caret, caret);
    });
  };

  const chooseMention = (candidate: { slug: string; name: string }) => {
    const input = inputRef.current;
    if (!input || !mention) return;
    const caret = input.selectionStart ?? comment.length;
    let after = comment.slice(caret);
    if (after.startsWith(" ")) after = after.slice(1);
    // 输入框显示昵称，真正发送时再解析回 slug；后台数据和激活都只用 slug。
    const next = comment.slice(0, mention.start)
      + "@" + candidate.name + " " + after;
    setComment(next);
    setMention(null);
    const pos = mention.start + candidate.name.length + 2; // @ + 昵称 + space
    requestAnimationFrame(() => {
      input.focus();
      input.setSelectionRange(pos, pos);
    });
  };

  const onComposerKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    // 中文输入法组合期间的 Enter 用于上屏，不触发联想选择/发送
    if (e.nativeEvent.isComposing) return;
    if (mention && mentionCandidates.length > 0) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setMentionIndex((i) => (i + 1) % mentionCandidates.length);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setMentionIndex((i) =>
          (i - 1 + mentionCandidates.length) % mentionCandidates.length);
        return;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        e.preventDefault();
        chooseMention(mentionCandidates[mentionIndex] ?? mentionCandidates[0]);
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setMention(null);
        return;
      }
    }
    if (e.key === "Enter") send();
  };

  const send = async () => {
    const text = comment.trim();
    if (!text) return;
    setMention(null);
    // 自动解析消息中的 @角色（slug 或显示名），命中参与角色/Cindy/planner
    // 即走 mention（唤醒 + 时间线标黄）
    // 消息正文可以写昵称或 slug；这里统一解析回 slug 作为 mention target。
    // 例：输入框显示「@产品经理」，发送时 target=「pm」，正文保留昵称。
    const lower = text.toLowerCase();
    const hasToken = (token: string) => {
      const needle = "@" + token.toLowerCase();
      let at = lower.indexOf(needle);
      while (at >= 0) {
        const next = text[at + needle.length];
        if (!next || /[\s，。；;:：,.!?！？、）)]/.test(next)) return true;
        at = lower.indexOf(needle, at + 1);
      }
      return false;
    };
    const targets = [...new Set(mentionRoles
      .filter((r) => hasToken(r.slug) || (r.display_name ? hasToken(r.display_name) : false))
      .map((r) => r.slug))];
    const clarifying = clarification?.status === "in_progress";
    await act(async () => {
      if (targets.length) {
        // 一条消息 @ 多个角色：只发一次请求，服务端写一条 activity + N 条投递。
        await api.mentionTask(id, targets, text);
      } else if (clarifying) {
        // 澄清期间不强制用户手动 @：直接回复就是给 Cindy 的答案，进入下一轮。
        await api.mentionTask(id, task?.planner || "cindy", text);
      } else {
        await api.commentTask(id, text);
      }
      setComment("");
    });
    // 发送后把自己刚发的消息带进视野
    pinnedRef.current = true;
    scrollToBottom("smooth");
  };

  const filteredTimeline = useMemo(() => timeline.filter((ev) => {
    if (tlKind === "all") return true;
    if (tlKind === "dialog") return ev.kind === "comment" || ev.kind === "mention";
    if (tlKind === "step") return ev.kind === "step" || ev.kind === "delegation";
    return ev.kind === tlKind;
  }), [timeline, tlKind]);
  const [timelineLimit, setTimelineLimit] = useState(TIMELINE_RENDER_WINDOW);
  useEffect(() => {
    setTimelineLimit(TIMELINE_RENDER_WINDOW);
  }, [task.id, tlKind]);
  // 只渲染最近窗口；用户显式展开/深链高亮时才渲染更早的已加载行。
  const timelineWindow = useMemo(() => timelineRenderWindow(
    filteredTimeline, timelineLimit, highlightKey),
  [filteredTimeline, timelineLimit, highlightKey]);
  // Inbox「去回复」带 ?highlight=activity-<id>：先把目标消息纳入窗口，再滚动高亮。
  // 逐页加载更早历史由 hook 的游标分页负责，不再一次性扩充本地窗口。
  useEffect(() => {
    if (highlightKey) setTlKind("all");
  }, [highlightKey, setTlKind]);
  useEffect(() => {
    if (!highlightKey) return;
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
      window.setTimeout(
        () => el.classList.remove("is-highlighted"), 3000);
      // 高亮保留，但清掉 URL 与滚动抑制，恢复后续自动跟随。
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
      else finishHighlight();  // 目标已不存在：释放滚动抑制
    };
    tick();

    return () => {
      cancelled = true;
      if (poll !== undefined) window.clearTimeout(poll);
      if (settle !== undefined) window.clearTimeout(settle);
      // clearTimer 故意不取消：finishHighlight 会触发本 cleanup，但高亮应保留 3 秒。
      if (retryTimer !== undefined) window.clearTimeout(retryTimer);
      window.cancelAnimationFrame(raf);
      autoScrollingRef.current = false;
    };
  }, [highlightKey, finishHighlight, autoScrollingRef, threadRef]);
  // 后端已把 waiting_for_human 置真（mention 已落库），但问题消息要等下一次刷新
  // 才进入 timeline。这段空窗期继续显示沙漏，避免误以为 Cindy 已说完、轮到自己输入。
  const cindyMentionVisible = useMemo(() => {
    const planner = task?.planner || "cindy";
    let lastHuman = -1;
    timeline.forEach((ev, index) => {
      if (ev.role === "human") lastHuman = index;
    });
    return timeline.slice(lastHuman + 1).some((ev) => ev.kind === "mention"
      && (ev.role === "cindy" || ev.role === planner));
  }, [task?.planner, timeline]);
  const pendingQuestionCount = clarification?.questions
    ? clarification.questions.blocking.length + clarification.questions.open.length
    : (clarification?.blocking_open_questions?.length ?? 0)
      + (clarification?.legacy_open_questions?.length ?? 0);
  const awaitingQuestionMessage = Boolean(
    clarification?.status === "in_progress"
    && clarification.waiting_for_human
    && pendingQuestionCount > 0
    && !cindyMentionVisible);
  const cindyPending = Boolean(clarification?.thinking) || awaitingQuestionMessage;

  return (
    <>
      <IntentBriefCard taskId={id} state={clarification}
        planningActive={planningActive}
        draftPending={drafts.some((d) => d.status === "pending")}
        hasWorkflow={Boolean(workflow)}
        pendingQuestions={awaitingQuestionMessage}
        onChanged={() => { void refresh(); }}
        onStateUpdated={model.setClarification} />
      <div
        className={`task-layout ${panel.collapsed ? "panel-collapsed" : ""}`}
        style={panel.style}
      >
        {/* 左：会话流 */}
        <div className="task-main">
          <div className="session-actions">
            {task.status === "todo" && !task.plan_first && !workflow
              && !drafts.some((d) => d.status === "pending") && (task.assignees?.length ?? 0) === 0
              && !plannerActive && (
              <>
                <select value={assignee} onChange={(e) => setAssignee(e.target.value)} title="选择要指派的角色">
                  <option value="">选择角色…</option>
                  {assignableRoles.map((r) => (
                    <option key={r.slug} value={r.slug}>{r.display_name}</option>
                  ))}
                </select>
                <button
                  className="primary"
                  onClick={() => act(async () => {
                    // 先写入参与角色（让 @拉入 / 下游交接生效），再拉起 run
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
            {task.status === "in_progress" && (
              <>
                <button onClick={() => act(() => api.unclaimTask(id))} disabled={busy}>放弃</button>
                <button className="primary" disabled={busy} onClick={() => act(async () => {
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
              <button onClick={() => act(() => api.reopenTask(id))} disabled={busy}>重新打开</button>
            )}
          </div>

          {dispatchNote && <p className="muted">{dispatchNote}</p>}

          {drafts.filter((d) => d.status === "pending" && d.kind === "role_suggestion").map((d) => {
            const mode = d.tree?.apply_mode === "authorize" ? "authorize" : "create_bind";
            const roles = d.tree?.requested_assignees?.length
              ? d.tree.requested_assignees
              : (d.tree?.suggested_roles || []).map((r) => r.slug);
            return (
              <p className="muted" key={d.id}>
                {mode === "authorize" ? "角色追加授权待审批" : "角色建议待审批"}
                （{roles.join("、") || "无角色"}）。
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
                    <DraftWorkflowView tree={d.tree} />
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
                        await Promise.all([
                          refreshWorkflow(),
                          api.listDrafts(id).then(setDrafts).catch(() => {}),
                        ]);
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
              <h2 className="pane-title">会话 · {filteredTimeline.length} 条</h2>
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
            {timelineHasMore && (
              <button className="small load-earlier"
                disabled={timelineLoadingEarlier}
                onClick={() => { void loadEarlierTimeline(); }}>
                {timelineLoadingEarlier ? "加载中…" : "加载更早消息"}
              </button>
            )}
            {filteredTimeline.length === 0 && (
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
            {timelineWindow.visible.map((ev) => {
              const d = describe(ev, displayNameFor);
              const clarifyParsed = d.mention ? parseClarifyQuestions(d.text) : null;
              const decisionCard = d.decisionId
                ? parseDecisionCard(d.text, d.decisionId) : null;
              const p = ev.payload as Record<string, unknown>;
              const noteBody = ev.kind === "comment"
                ? stripSliceCriteria(String(p.body ?? "")) : "";
              const noteAuthor = typeof p.author === "string" && p.author ? p.author : null;
              // 系统备注（context note）以 role_slug=NULL 存储，不能 fallback 成自然人。
              const isSystemNote = !ev.role && ev.kind === "comment"
                && (noteAuthor !== null || noteBody.startsWith("系统备注"));
              const noteStep = typeof p.for_step === "string" ? p.for_step : null;
              const role = ev.role ?? (isSystemNote ? "system" : "human");
              // 决策消息由 DecisionCard 呈现，避免同一问题块重复渲染两套卡。
              // 新消息带 clarify 标记；旧数据没有标记时，只要澄清仍在进行中
              // 就按澄清问题处理（发送者不再限定为 planner/Cindy）。
              const isClarifyMessage = d.clarify === true
                || (d.clarify === undefined
                    && clarification?.status === "in_progress");
              const hasQuestions = Boolean(
                clarifyParsed && clarifyParsed.questions.length > 0);
              const questionCard = Boolean(
                hasQuestions && !decisionCard && d.mention === "human"
                && role !== "human" && !SYSTEM_SENDERS[role]);
              const showClarify = Boolean(questionCard && isClarifyMessage);
              const showQuestions = Boolean(questionCard && !showClarify);
              // backend resolved flag is the single source of truth (v1.82);
              // the UI never infers reply semantics from payload shape.
              const replyRequired = d.replyRequired === true;
              const questionTerminal = Boolean(
                task?.status === "done" || task?.status === "closed"
                || task?.archived_at);
              const isHuman = role === "human";
              const systemLabel = SYSTEM_SENDERS[role];
              // 聊天框用户名显示昵称；后台仍保留 slug 作为身份。
              const displayRole = isSystemNote
                ? "系统"
                : isHuman
                  ? "你（自然人）"
                  : (systemLabel ?? displayNameFor(role));
              const roleInfo = roles.find((r) => r.slug === role);
              const liveRole = !isHuman && !systemLabel && !isSystemNote
                ? model.roleLiveFor(role) : null;
              const noteScope = noteStep ?? "全任务";
              const metaTitle = isSystemNote
                ? `系统备注 · 作者 ${noteAuthor ?? "系统"} · 作用范围 ${noteScope}`
                : isHuman ? "human" : `${displayRole}（${role}）`;
              const noteText = isSystemNote
                ? d.text.replace(/^系统备注(?:（给 [^）]+）)?：\s*/, "")
                : d.text;
              // 系统通知常在正文里塞一整段机器文本；能结构化就按字段排版。
              const systemNotice = systemLabel && !isSystemNote
                ? parseSystemNotice(d.text) : null;
              const systemAlert = systemNotice?.kind === "delegation_blocked"
                ? systemNotice : null;
              return (
                <div
                  id={ev.key}
                  className={`thread-item ${ev.kind === "comment" ? "is-message" : ""} ${d.mention ? "is-mention" : ""} ${isHuman ? "is-human" : ""} ${isSystemNote ? "is-system-note" : ""} ${systemLabel && !isSystemNote ? "is-system-event" : ""} ${systemAlert ? "is-system-alert" : ""}`}
                  key={ev.key}
                >
                  {isSystemNote ? (
                    <span className="thread-avatar system-avatar" title="系统备注">
                      <Icon name="cpu" size={16} />
                    </span>
                  ) : systemAlert ? (
                    <span className="thread-avatar system-avatar" title={systemAlert.tag}>
                      <Icon name="alert" size={16} />
                    </span>
                  ) : d.mention ? (
                    <span className="thread-avatar mention-avatar">@</span>
                  ) : isHuman ? (
                    <span className="thread-avatar human-avatar">人</span>
                  ) : systemLabel ? null : (
                    <RoleAvatar
                      slug={role}
                      name={displayRole}
                      avatar={roleInfo?.avatar}
                      color={roleInfo?.avatar_color}
                      size={32}
                      className="thread-role-avatar"
                      tone={liveRole?.state.tone}
                    />
                  )}
                  <div className="thread-body">
                    <div className="thread-meta">
                      <strong title={metaTitle}>
                        {displayRole}
                      </strong>
                      {isSystemNote && (
                        <span className="thread-note-badge">系统备注</span>
                      )}
                      <span className="muted mono">{formatClock(ev.ts)}</span>
                      {ev.step_id && (
                        <span className="muted mono" title="执行号 / 步骤">
                          {ev.execution_no ? `E${ev.execution_no} ` : ""}{ev.step_id}
                        </span>
                      )}
                      {systemLabel && d.mention && (
                        <span className="thread-delivery">
                          <span>发给</span>
                          <span className="mention-tag">@{displayNameFor(d.mention)}</span>
                        </span>
                      )}
                      {d.replyTo && (
                        <span className="muted mono"
                          title={`回复消息 #${d.replyTo}`}>
                          ↳ 回复 #{d.replyTo.slice(-6)}
                        </span>
                      )}
                      {isSystemNote && (
                        <>
                          {noteAuthor && (
                            <span className="muted">作者 {displayNameFor(noteAuthor)}</span>
                          )}
                          <span className="thread-scope-tag" title="系统备注作用范围">
                            作用范围 · {noteScope}
                          </span>
                        </>
                      )}
                      {d.runStatus && <span className={`status status-${d.runStatus}`}>{runStatusLabel(d.runStatus)}</span>}
                      {d.mention === "human" && !replyRequired
                        && !SYSTEM_SENDERS[role] && role !== "human" && (
                        <span className="thread-notify-badge"
                          title="默认仅通知，不需要回复；如需回复请在下方输入框 @ 该角色">
                          仅通知
                        </span>
                      )}
                    </div>
                    <div className="thread-text">
                      {systemAlert ? (
                        <div className="sys-alert">
                          <div className="sys-alert-title">
                            <Icon name="alert" size={15} />
                            <span>{systemAlert.tag}</span>
                          </div>
                          <div className="sys-alert-task">
                            子任务《{systemAlert.childTitle || "未命名子任务"}》
                            <code title={systemAlert.childTaskId}>
                              {systemAlert.childTaskId.slice(0, 8)}
                            </code>
                          </div>
                          <div className="sys-alert-facts">
                            <span><em>父步骤</em><strong>{systemAlert.parentStep}</strong></span>
                            <span>
                              <em>已等待</em>
                              <strong>{formatDuration(systemAlert.blockedSeconds)}</strong>
                            </span>
                          </div>
                          <div className="sys-alert-reason">
                            <span className="sys-alert-label">原因</span>
                            <code title={systemAlert.rawReason}>{systemAlert.reason}</code>
                          </div>
                          {systemAlert.advice && (
                            <div className="sys-alert-advice">{systemAlert.advice}</div>
                          )}
                        </div>
                      ) : d.mention ? (
                        systemNotice?.kind === "tagged" ? (
                          <>
                            <span className="thread-notice-tag">[{systemNotice.tag}]</span>{" "}
                            {renderMentionText(systemNotice.body, roleTokens)}
                          </>
                        ) : (
                          <>
                            {!systemNotice && (
                              <>
                                {mentionChips(d, displayNameFor).map((chip) => (
                                  <span
                                    key={chip.slug}
                                    className={`mention-tag${chip.undelivered ? " is-undelivered" : ""}`}
                                    title={chip.undelivered
                                      ? `未送达：${chip.label}` : undefined}
                                  >
                                    @{chip.label}
                                    {chip.undelivered && (
                                      <span className="mention-undelivered">未送达</span>
                                    )}
                                  </span>
                                ))}
                                {" "}
                              </>
                            )}
                            {renderMentionText(
                              decisionCard
                                ? decisionCard.text
                                : clarifyParsed ? clarifyParsed.text
                                  : stripSliceCriteria(d.text),
                              roleTokens)}
                          </>
                        )
                      ) : systemNotice?.kind === "tagged" ? (
                        <>
                          <span className="thread-notice-tag">[{systemNotice.tag}]</span>{" "}
                          {renderMentionText(systemNotice.body, roleTokens)}
                        </>
                      ) : (
                        renderMentionText(noteText, roleTokens)
                      )}
                    </div>
                    {d.mention === "human" && d.invalidQuestion && (
                      <div className="thread-invalid-question" role="alert">
                        <strong>问题块格式无效</strong>
                        <div className="thread-invalid-question-diagnostic">
                          {d.invalidQuestion}
                        </div>
                        <div>
                          可直接文字回复，或让发送者重发合法问题块
                        </div>
                      </div>
                    )}
                    {(showClarify || showQuestions) && clarifyParsed && (
                      <ClarifyQuestions
                        taskId={id}
                        target={role}
                        targetLabel={displayRole}
                        requestId={d.requestId}
                        title={showClarify ? "澄清问题" : "需要你选择"}
                        questions={clarifyParsed.questions}
                        answered={Boolean(d.mentionState && d.mentionState !== "live")}
                        clarifyStatus={clarification?.status ?? "none"}
                        mode={showClarify ? "clarify" : "question"}
                        terminal={questionTerminal}
                        onAnswered={() => { void refresh(); }}
                      />
                    )}
                    {decisionCard && (() => {
                      const record = decisionsById[decisionCard.decisionId];
                      return (
                        <DecisionCard
                          card={decisionCard}
                          state={record?.state}
                          onAnswer={(answer, message) =>
                            answerDecision(decisionCard.decisionId, answer, message, role)}
                        />
                      );
                    })()}
                    {d.mention === "human" && replyRequired && !decisionCard
                      && !questionCard && !SYSTEM_SENDERS[role] && role !== "human"
                      && !humanReplyAfter(ev.key, role) && (
                      <HumanReplyBox taskId={id} target={role}
                        requestId={d.requestId}
                        onSent={() => { void refresh(); }} />
                    )}
                  </div>
                </div>
              );
            })}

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
                          await Promise.all([
                            refresh(), refreshWorkflow(),
                            api.listDrafts(id).then(setDrafts).catch(() => {}),
                          ]);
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
                              await Promise.all([
                                refresh(),
                                api.listDrafts(id).then(setDrafts).catch(() => {}),
                              ]);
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

          {/* 评论 / @提及 框 */}
          <div className="session-compose">
            <button
              type="button"
              className="compose-at"
              onMouseDown={(event) => event.preventDefault()}
              onClick={insertMention}
              aria-label="提及角色"
              title="提及角色"
            >
              <Icon name="at-sign" />
            </button>
            <div className="mention-input-wrap">
              <input
                ref={inputRef}
                value={comment}
                onChange={(e) => {
                  const value = e.target.value;
                  setComment(value);
                  syncMention(value, e.target.selectionStart);
                }}
                onKeyDown={onComposerKeyDown}
                onKeyUp={(e) => {
                  if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) {
                    syncMention(comment, e.currentTarget.selectionStart);
                  }
                }}
                onClick={(e) => syncMention(comment, e.currentTarget.selectionStart)}
                onBlur={() => {
                  if (blurTimerRef.current != null) {
                    window.clearTimeout(blurTimerRef.current);
                  }
                  blurTimerRef.current = window.setTimeout(() => setMention(null), 150);
                }}
                placeholder={clarification?.status === "in_progress"
                  ? cindyPending
                    ? "Cindy 正在整理问题，问题卡出现后再回答；直接发送会提前进入下一轮"
                    : "输入你的回答，发送后进入下一轮澄清（自动 @Cindy）"
                  : "输入消息；@ 选择角色（↑↓ 选择，Enter 发送；会唤醒角色）"}
              />
              {mention && mentionCandidates.length > 0 && (
                <div className="mention-menu" role="listbox" aria-label="选择要 @ 的角色">
                  {mentionCandidates.map((c, i) => (
                    <button
                      key={c.slug}
                      type="button"
                      role="option"
                      aria-selected={i === mentionIndex}
                      className={`mention-item ${i === mentionIndex ? "active" : ""}`}
                      onMouseDown={(e) => e.preventDefault()}
                      onMouseEnter={() => setMentionIndex(i)}
                      onClick={() => chooseMention(c)}
                    >
                      <span className="mention-item-name">
                        {c.name !== c.slug ? `${c.name}（${c.slug}）` : c.slug}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>
            <button className="primary" onClick={send} disabled={busy || !comment.trim()}>
              {clarification?.status === "in_progress" ? "发送给 Cindy（下一轮）" : "发送"}
            </button>
          </div>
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
