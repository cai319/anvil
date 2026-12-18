import { useEffect, useState } from "react";
import {
  api,
  type InboxDraftMeta,
  type InboxItem,
  type Lesson,
  type Role,
  type RoleSuggestionOutcome,
} from "../../../app/api";
import { queries } from "../../../app/queries";
import {
  isIssueBoardConflict,
  isTaskReviewStateConflict,
  parseRevisionConflict,
} from "../../../shared/api/errors";
import { loadPhase } from "../../../shared/data/loadState";
import { useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { avatarColor } from "../../../shared/ui/avatarColor";
import {
  INBOX_BUCKETS,
  INBOX_KIND_META,
  bucketCounts,
  filterInbox,
  findingBoardCardView,
  groupInbox,
  hasExtraDetail,
  plainMarkdown,
  primaryTextOf,
  relatedTaskLabelOf,
  scopeLabelOf,
  secondaryOf,
  signalsOf,
  taskKeyOf,
  taskLabelOf,
  taskTitleOf,
  type InboxBucketKey,
  type InboxEntry,
} from "../model/inboxLayout";
import { formatDateTime, formatRelative, useNow } from "../../../shared/ui/time";
import { taskDeliverablesHref, taskTabHref } from "../../../shared/domain/taskTab";
import { toolingHref } from "../../../shared/domain/toolingRoute";
import { PageHeader } from "../../../shared/ui/ui";
import { GateReviewDrawer } from "../../tasks/components/GateReviewDrawer";
import { confirmDialog, promptDialog } from "../../../shared/ui/dialogs";
import { promptReviewFeedback } from "../../tasks/model/reviewFeedback";
import {
  LessonDetailModal,
  normalizeLesson,
} from "../../knowledge/components/knowledge/LessonDetail";

/** Inbox（信息架构重构）：四类人机决策点统一入口，action card 式就地操作。 */

function roleBlockerText(blockers: InboxDraftMeta["role_suggestion_blockers"]): string {
  if (!blockers?.length) return "";
  return blockers.map((b) => {
    if (b.reason === "pending_role_suggestion") {
      return `先处理角色建议 ${b.draft_id}（${b.requested_assignees.join("、")}）`;
    }
    const missing = b.missing_roles?.length ? `未创建：${b.missing_roles.join("、")}` : "";
    const unbound = b.unbound_roles?.length ? `未绑定：${b.unbound_roles.join("、")}` : "";
    return `角色授权已批准，等待 ${b.planner || "planner"} 创建/绑定`
      + (missing || unbound ? `（${[missing, unbound].filter(Boolean).join("；")}）` : "");
  }).join("；");
}

function roleOutcomeNotice(outcomes: Record<string, RoleSuggestionOutcome> | undefined): string {
  if (!outcomes || Object.keys(outcomes).length === 0) return "";
  return Object.values(outcomes).map((o) => {
    if (o.action === "authorized") {
      const parts = [`已授权 ${o.planner || "planner"}`];
      if (o.needs_creation.length) parts.push(`待创建 ${o.needs_creation.join("、")}`);
      if (o.needs_planner.length) parts.push(`待绑定 ${o.needs_planner.join("、")}`);
      if (o.wake === "started") parts.push("已唤醒 planner");
      else if (o.wake === "skipped" || o.wake === "failed") {
        parts.push(`未唤醒${o.wake_reason ? `：${o.wake_reason}` : ""}`);
      }
      if (o.already_satisfied) parts.push("角色均已创建并绑定，可直接审批工作流");
      return parts.join("；");
    }
    if (o.action === "created_and_bound") {
      return `已创建并绑定：${o.created.join("、") || "无新角色"}`
        + (o.already_bound.length ? `；已存在：${o.already_bound.join("、")}` : "");
    }
    return `已绑定已有角色：${o.bound.join("、") || o.already_bound.join("、") || "无"}`;
  }).join(" | ");
}

export function Inbox() {
  const [items, setItems] = useState<InboxItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [bucket, setBucket] = useState<InboxBucketKey>("all");
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [boardBlock, setBoardBlock] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [reviewTarget, setReviewTarget] = useState<
    { wid: string; sid: string; taskId: string | null } | null
  >(null);
  const [lessonDetail, setLessonDetail] = useState<Lesson | null>(null);
  const [roles, setRoles] = useState<Role[]>([]);

  const refresh = async () => {
    try {
      const [body, pendingLessons] = await Promise.all([
        queries.inbox(),
        api.listLessons("pending").catch(() => [] as Lesson[]),
      ]);
      const byId = new Map(pendingLessons.map((lesson) => [lesson.id, lesson]));
      setItems(body.items.map((item) => {
        if (item.kind !== "lesson") return item;
        // Consolidation exception cards carry a cluster payload, not a lesson
        // card; do not try to resolve a lesson id from the cluster item id.
        if (item.meta?.cluster) return item;
        const lid = item.meta?.lesson_id || item.id.split(":", 2)[1];
        const full = item.meta?.lesson || byId.get(lid);
        if (!full) return item;
        const lesson = normalizeLesson(full);
        return {
          ...item,
          title: lesson.title || item.title,
          detail: lesson.tldr || item.detail,
          meta: { ...item.meta, lesson_id: lid, lesson },
        };
      }));
      // 成功加载后才能判定“空态”；同时清掉上一次的瞬时错误。
      setLoaded(true);
      setError(null);
    } catch (e) {
      setError(String(e));
    }
  };

  useEffect(() => {
    refresh();
    queries.roles().then(setRoles).catch(() => setRoles([]));
  }, []);

  useLiveRefresh(refresh, {
    topics: ["task", "proposal"],
    tickMinGapMs: 5_000,
    pollMs: 30_000,
    initial: false,
  });

  const openLesson = async (item: InboxItem, lid: string) => {
    setError(null);
    // 优先使用收件箱已返回的完整 lesson，避免多一次请求/旧后端缺少详情路由。
    if (item.meta?.lesson) {
      setLessonDetail(item.meta.lesson);
      return;
    }
    try {
      setLessonDetail(await api.getLesson(lid));
    } catch (e) {
      setError(String(e));
    }
  };

  const requestLessonCompletion = async () => {
    if (!lessonDetail) return { status: "already_complete" as const };
    try {
      const result = await api.requestLessonCompletion(lessonDetail.id);
      setLessonDetail({ ...lessonDetail, completion: result.completion });
      await refresh();
      return result;
    } catch (e) {
      setError(String(e));
      throw e;
    }
  };

  const act = async <T,>(id: string, fn: () => Promise<T>,
                         taskId?: string): Promise<T | undefined> => {
    setBusyId(id);
    setError(null);
    setBoardBlock(null);
    try {
      const result = await fn();
      await refresh();
      return result;
    } catch (e) {
      const revisionNotice = parseRevisionConflict(e);
      if (revisionNotice) {
        // 修订 409 是可恢复的状态变化：提示等待/重新预览，并刷新收件箱。
        setNotice(revisionNotice);
        await refresh();
      } else if (taskId && isIssueBoardConflict(e)) {
        // 最终评审被问题板闸门拦住：给出可操作入口，而不是抛原始 409。
        setBoardBlock(taskId);
        await refresh();
      } else if (taskId && isTaskReviewStateConflict(e)) {
        // 任务已被另一入口通过/收口：这是状态推进，刷新收件箱而不是报错。
        setNotice("该任务已不在待评审状态，收件箱已刷新");
        await refresh();
      } else {
        setError(String(e));
      }
      return undefined;
    } finally {
      setBusyId(null);
    }
  };

  const now = useNow(30_000);
  const counts = bucketCounts(items);
  // “待我处理”只算主决策桶；问题板确认独立成桶，不占主待办徽章。
  const actionableCount = counts.decide + counts.respond + counts.follow;
  const shown = filterInbox(items, bucket);
  const sections = groupInbox(shown, now);
  const inboxPhase = loadPhase({ loaded, error, count: shown.length });

  const approveDraftItem = (it: InboxItem, raw: string) => {
    const meta = it.meta;
    const blockers = meta?.role_suggestion_blockers || [];
    if (blockers.length > 0) {
      setNotice(roleBlockerText(blockers));
      return;
    }
    const showResult = async (result: Awaited<ReturnType<typeof api.approveDraft>> | undefined) => {
      if (!result) return;
      const roleNotice = roleOutcomeNotice(result.role_suggestions);
      const warnings = result.warnings?.length ? result.warnings.join("；") : "";
      setNotice([roleNotice, warnings].filter(Boolean).join(" | ") || null);
    };
    if (meta?.draft_kind === "role_suggestion") {
      const mode = meta.apply_mode || "create_bind";
      const roles = meta.requested_assignees?.length
        ? meta.requested_assignees
        : (meta.suggested_roles || []).map((r) => r.slug);
      const roleText = roles.join("、");
      const missing = (meta.suggested_roles || [])
        .filter((r) => r.exists === false).map((r) => r.slug);
      const message = mode === "authorize"
        ? `将授权规划者创建/绑定：${roleText}。`
          + (missing.length ? ` 需要新建：${missing.join("、")}。` : "")
          + " 审批本身不会立即改 Roster；角色创建并绑定前，工作流批准会保持锁定。"
        : `将创建不存在的角色并绑定：${roleText}。`
          + (meta.covered_by_running_workflow === false
            ? " 当前 running workflow 未覆盖这些角色，批准会被拒绝，需先提交工作流修订。"
            : " 批准后工作流即可进入审批。");
      void confirmDialog({
        title: mode === "authorize" ? "批准角色追加授权？" : "批准并创建角色？",
        message,
        confirmLabel: mode === "authorize" ? "批准授权" : "批准并创建",
      }).then(async (ok) => {
        if (!ok) return;
        const result = await act(it.id, () => api.approveDraft([raw]));
        await showResult(result);
      });
      return;
    }
    if (meta?.draft_kind === "workflow_revision") {
      const impact = meta.workflow_revision?.impact;
      const rerunNote = impact?.classification === "safe_external"
        ? "\n旁路节点完成后，目标步骤会等待其结果再继续或重跑。"
        : "";
      void confirmDialog({
        title: "应用工作流增量修订？",
        message: `${impact?.summary || ""}\n当前执行会继续，不会终止或从头重跑。${rerunNote}`,
        confirmLabel: "应用修订",
      }).then(async (ok) => {
        if (!ok) return;
        const result = await act(it.id, () => api.approveDraft([raw]));
        await showResult(result);
      });
      return;
    }
    if (meta?.draft_kind === "workflow" && meta.running_workflow) {
      void (async () => {
        const ok = await confirmDialog({
          title: `终止第 ${meta.running_execution_no || 1} 次执行并重新开始？`,
          message: "批准后将终止当前执行并从头重新开始；旧执行会保留为历史，"
            + "但不会中途替换。",
          confirmLabel: "终止并重跑",
          danger: true,
        });
        if (!ok) return;
        const reason = await promptDialog({
          title: "重新执行原因",
          message: "可留空。原因会写入任务会话，便于追溯。",
          confirmLabel: "继续",
          input: { placeholder: "为什么需要重新执行？" },
        });
        if (reason === null) return;
        const result = await act(it.id, () => api.approveDraft([raw], {
          restart_running: true,
          restart_reason: reason.trim() || undefined,
        }));
        await showResult(result);
      })();
      return;
    }
    void act(it.id, () => api.approveDraft([raw])).then(showResult);
  };

  const renderActions = (it: InboxItem) => {
    const disabled = busyId !== null;
    const raw = it.id.split(":", 2)[1]; // review:T -> T；draft:D -> D；lesson:L -> L；proposal:P -> P
    switch (it.kind) {
      case "review":
        return (
          <>
            <button className="primary small" disabled={disabled}
              onClick={() => act(it.id, () => api.reviewTask(it.task_id!, true),
                it.task_id ?? undefined)}>通过</button>
            <button className="small danger" disabled={disabled}
              onClick={() => {
                void (async () => {
                  const feedback = await promptReviewFeedback();
                  if (feedback === null) return;
                  void act(it.id, () => api.reviewTask(it.task_id!, false, { feedback }),
                    it.task_id ?? undefined);
                })();
              }}>驳回</button>
            <a className="small" href={taskDeliverablesHref(it.task_id!)}>查看交付件</a>
            <a className="small" href={`/tasks/${it.task_id}`}>看详情</a>
          </>
        );
      case "delegation":
        return (
          <>
            <button className="primary small" disabled={disabled}
              onClick={() => act(it.id, () => api.acceptDelegation(it.task_id!))}>通过验收</button>
            <button className="small danger" disabled={disabled}
              onClick={() => {
                void (async () => {
                  const feedback = await promptDialog({
                    title: "打回委派",
                    message: "请说明需要负责人返工的问题。",
                    input: { label: "打回原因", multiline: true },
                    inputRequired: true,
                    confirmLabel: "打回",
                    danger: true,
                  });
                  if (!feedback) return;
                  void act(it.id, () => api.rejectDelegation(it.task_id!, feedback));
                })();
              }}>打回</button>
            <a className="small" href={`/tasks/${it.task_id}`}>看详情</a>
          </>
        );
      case "mention": {
        // inbox id = mention:<task_id>:<activity_id>；活动行在时间线里的 key
        // 是 activity-<id>，带上它才能定位到具体那条 @human。
        const activityId = it.meta?.activity_id
          || it.id.split(":")[2] || "";
        const href = activityId
          ? `/tasks/${it.task_id}?tab=chat&highlight=activity-${activityId}`
          : `/tasks/${it.task_id}`;
        return (
          <a className="small button-like" href={href}>
            去回复
          </a>
        );
      }
      case "clarification":
        return it.task_id ? (
          <a className="small button-like" href={`/tasks/${it.task_id}`}>去确认简报</a>
        ) : null;
      case "slice_decision":
        return (
          <>
            {it.task_id && (
              <a className="small button-like" href={`/tasks/${it.task_id}`}>去答复</a>
            )}
          </>
        );
      case "draft": {
        const isRoleSuggestion = it.meta?.draft_kind === "role_suggestion";
        const blockers = it.meta?.role_suggestion_blockers || [];
        const blocked = blockers.length > 0;
        return (
          <>
            <button className="primary small" disabled={disabled || blocked}
              title={blocked ? roleBlockerText(blockers) : undefined}
              onClick={() => approveDraftItem(it, raw)}>
              {blocked ? "先处理角色建议"
                : isRoleSuggestion
                  ? (it.meta?.apply_mode === "authorize" ? "批准授权" : "批准并创建角色")
                  : it.meta?.draft_kind === "workflow_revision" ? "应用修订（不重启）"
                    : it.meta?.running_workflow ? "终止并重新执行" : "批准落板"}
            </button>
            <button className="small danger" disabled={disabled}
              onClick={() => {
                const editable = it.meta?.draft_kind === "workflow"
                  || it.meta?.draft_kind === "workflow_revision";
                if (!editable) {
                  void act(it.id, () => api.rejectDraftById(raw));
                  return;
                }
                void (async () => {
                  const rawFeedback = await promptDialog({
                    title: "驳回草案",
                    message: "意见会发给 Cindy / planner，用于重新评估。",
                    confirmLabel: "驳回",
                    danger: true,
                    input: { label: "驳回意见", placeholder: "请说明需要调整的地方", multiline: true },
                  });
                  if (rawFeedback === null) return;
                  void act(it.id, () => api.rejectDraftById(
                    raw, rawFeedback.trim() || undefined));
                })();
              }}>驳回</button>
            {it.meta?.draft_kind === "workflow" && (
              <a className="small" href={`/templates?draft=${encodeURIComponent(raw)}`}>
                在模板工作台编辑
              </a>
            )}
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
          </>
        );
      }
      case "lesson": {
        const cluster = it.meta?.cluster;
        if (cluster?.cluster_id) {
          return (
            <>
              {cluster.submission_id && (
                <button className="small" disabled={disabled}
                  onClick={() => { void openLesson(it, cluster.submission_id!); }}>
                  查看提交
                </button>
              )}
              <button className="primary small" disabled={disabled}
                onClick={() => act(it.id, () => api.reviewLessonConsolidation(
                  cluster.cluster_id, "merge"))}>确认合并</button>
              <button className="small" disabled={disabled}
                onClick={() => act(it.id, () => api.reviewLessonConsolidation(
                  cluster.cluster_id, "keep_separate"))}>保留分开</button>
            </>
          );
        }
        const lessonReady = it.meta?.lesson?.ready;
        return (
          <>
            <button className="small" disabled={disabled}
              onClick={() => { void openLesson(it, raw); }}>查看详情</button>
            <button className="primary small"
              disabled={disabled || lessonReady === false}
              title={lessonReady === false
                ? "未达到知识入库标准：请先补全字段/缩短标题"
                : undefined}
              onClick={() => act(it.id, () => api.approveLesson(raw))}>批准</button>
            <button className="small danger" disabled={disabled}
              onClick={() => act(it.id, () => api.rejectLesson(raw))}>拒绝</button>
          </>
        );
      }
      case "proposal":
        return (
          <>
            <button className="primary small" disabled={disabled}
              onClick={() => act(it.id, () => api.approveProposal(raw))}>批准</button>
            <button className="small danger" disabled={disabled}
              onClick={() => act(it.id, () => api.rejectProposal(raw))}>拒绝</button>
          </>
        );
      case "delegation_request": {
        return (
          <>
            {it.task_id && (
              <a className="primary small button-like"
                href={taskTabHref(it.task_id, "workflow")}>查看父步骤</a>
            )}
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
          </>
        );
      }
      case "rsi_candidate":
        return (
          <>
            <a className="primary small button-like" href="/roles">去角色工坊</a>
          </>
        );
      case "runtime_proposal":
        return (
          <>
            <a className="primary small button-like"
              href={toolingHref("proposals", raw)}>去处理</a>
            <a className="small" href={toolingHref("proposals")}>打开工具页</a>
          </>
        );
      case "action": {
        const actionId = it.id.split(":", 2)[1];
        return (
          <>
            <button className="primary small" disabled={disabled}
              onClick={() => {
                void confirmDialog({
                  title: "批准并执行？",
                  message: `批准后将立即执行「${it.title}」。`,
                  confirmLabel: "批准并执行",
                }).then((ok) => {
                  if (ok) void act(it.id, () => api.approveActionCard(actionId));
                });
              }}>批准并执行</button>
            <button className="small danger" disabled={disabled}
              onClick={() => act(it.id, () => api.rejectActionCard(actionId))}>拒绝</button>
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
          </>
        );
      }
      case "poc_job": {
        const jobId = it.meta?.job_id;
        return (
          <>
            <button className="primary small" disabled={disabled || !jobId}
              onClick={() => { if (jobId) void act(it.id, () => api.approvePocJob(jobId)); }}>
              批准
            </button>
            <button className="small danger" disabled={disabled || !jobId}
              onClick={() => { if (jobId) void act(it.id, () => api.rejectPocJob(jobId)); }}>
              驳回
            </button>
            {it.task_id && (
              <a className="small" href={`/tasks/${it.task_id}?tab=findings`}>看 finding</a>
            )}
          </>
        );
      }
      case "finding_board": {
        // 问题板是整任务唯一的人工确认入口；板内 gating finding 仍需逐条确认，
        // 这里只负责把人带到问题板，不自动批量确认。
        if (!it.task_id) return null;
        const boardView = findingBoardCardView(it);
        if (boardView?.legacy) {
          // 遗留无问题板任务没有 findings 页签：避免跳转到不存在的结单入口。
          return (
            <a className="primary small button-like" href={`/tasks/${it.task_id}`}>
              查看任务并确认
            </a>
          );
        }
        return (
          <>
            <a className="primary small button-like"
              href={taskTabHref(it.task_id, "findings")}>打开问题板</a>
            <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>
          </>
        );
      }
      case "finding": {
        if (!it.task_id) return null;
        const boardView = findingBoardCardView(it);
        if (boardView?.legacy) {
          return (
            <a className="primary small button-like" href={`/tasks/${it.task_id}`}>
              查看任务并确认
            </a>
          );
        }
        return (
          <>
            <a className="primary small button-like"
              href={taskTabHref(it.task_id, "findings")}>打开问题板</a>
            <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>
          </>
        );
      }
      case "gate":
      case "decision": {
        const [, wid, sid] = it.id.split(":");
        return (
          <>
            <button className="primary small" disabled={disabled}
              onClick={() => setReviewTarget({ wid, sid, taskId: it.task_id })}>打开审查材料</button>
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看工作流</a>}
          </>
        );
      }
      case "blocker": {
        // P3: the provider-limit escalation card carries the runtime id (and
        // the failing workflow step); the step_failure card carries them
        // directly. One click resumes the runtime and retries the failed step
        // so execution continues from there (approved steps are not rerun).
        const incident = it.meta?.runtime_quota_incident;
        const runtimeId = incident?.runtime_id || it.meta?.runtime_id || "";
        const retryWid = incident?.workflow_id || it.meta?.workflow_id || "";
        const retrySid = incident?.step_id || it.meta?.step_id || "";
        const canRetry = Boolean(runtimeId && retryWid && retrySid);
        const todoId = it.meta?.todo_id || "";
        return (
          <>
            {canRetry && (
              <button className="primary small" disabled={disabled}
                onClick={() => act(it.id, () => api.resumeRuntimeCircuit(runtimeId, {
                  reason: "inbox_resume_and_retry",
                  retry: { workflow_id: retryWid, step_id: retrySid },
                }))}>恢复运行时并重试</button>
            )}
            {runtimeId && !canRetry && (
              <button className="small" disabled={disabled}
                onClick={() => act(it.id, () => api.resumeRuntimeCircuit(runtimeId, {
                  reason: "inbox_resume",
                }))}>恢复运行时</button>
            )}
            {todoId && (
              <button className="small" disabled={disabled}
                onClick={() => act(it.id, () => api.dismissHumanTodo(todoId))}>关闭卡片</button>
            )}
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
          </>
        );
      }
      case "governance_block":
        return (
          <>
            {it.task_id && (
              <a className="primary small button-like"
                href={taskTabHref(it.task_id, "workflow")}>查看父步骤</a>
            )}
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
          </>
        );
    }
  };

  const taskAccent = (it: InboxItem): string => {
    const key = taskKeyOf(it);
    return key ? avatarColor(key) : "#8b8496";
  };

  const detailBlock = (it: InboxItem) => {
    const boardView = findingBoardCardView(it);
    return (
    <div className="inbox-row-detail">
      {boardView && (
        <div className="inbox-lesson-meta">
          <span className="inbox-meta-chip">共 {boardView.total} 条</span>
          {boardView.pending > 0 && (
            <span className="inbox-meta-chip">{boardView.pending} 条待确认</span>
          )}
          {boardView.gatingPending > 0 && (
            <span className="inbox-meta-chip">{boardView.gatingPending} 条阻断</span>
          )}
          <span className="inbox-meta-chip">已确认真实 {boardView.confirmed}</span>
          <span className="inbox-meta-chip">误报 {boardView.falsePositive}</span>
          {boardView.reviewers.map((reviewer) => (
            <span key={reviewer} className="inbox-meta-chip">审查者 {reviewer}</span>
          ))}
          {boardView.humanCanComplete && (
            <span className="inbox-meta-chip">可由人工完成结单</span>
          )}
          {boardView.legacy && <span className="inbox-meta-chip">遗留任务</span>}
        </div>
      )}
      {(it.kind === "gate" || it.kind === "decision" || it.kind === "lesson")
        && it.detail && (
        <p className="inbox-row-detail-text">{it.detail}</p>
      )}
      {it.meta?.invalid_question && (
        <p className="inbox-row-detail-text">
          <span className="inbox-meta-chip">问题块无效</span>{" "}
          {it.meta.invalid_question}
        </p>
      )}
      {it.kind === "runtime_proposal" && (
        <>
          {(it.meta?.related_task_id || it.meta?.related_task_title) && (
            <div className="inbox-lesson-meta">
              <span className="inbox-meta-muted">
                关联任务：
                {it.meta.related_task_title || it.meta.related_task_id}
                {it.meta.related_task_deleted ? "（已删除）" : ""}
              </span>
            </div>
          )}
          {it.meta?.summary && (
            <p className="inbox-row-detail-text">
              {plainMarkdown(it.meta.summary)}
            </p>
          )}
          {it.meta?.proposed_change_md && (
            <div className="inbox-detail-section">
              <strong>建议修改</strong>
              <p className="inbox-row-detail-text">
                {plainMarkdown(it.meta.proposed_change_md)}
              </p>
            </div>
          )}
          <div className="inbox-lesson-meta">
            <span className="inbox-meta-chip">证据 {it.meta?.evidence_count ?? 0}</span>
            {it.actor && <span className="inbox-meta-chip">来源 {it.actor}</span>}
            {it.meta?.component_key && (
              <span className="inbox-meta-chip">
                {it.meta.component_type} · {it.meta.component_key}
              </span>
            )}
          </div>
        </>
      )}
      {it.kind === "delegation" && it.meta?.reason && (
        <div className="inbox-lesson-meta">
          <span className="inbox-meta-muted">说明：{it.meta.reason}</span>
        </div>
      )}
      {it.kind === "poc_job" && (
        <div className="inbox-lesson-meta">
          {it.meta?.profile && (
            <span className="inbox-meta-chip">profile {it.meta.profile}</span>
          )}
          {it.meta?.network && (
            <span className="inbox-meta-chip">network {it.meta.network}</span>
          )}
          {it.meta?.finding_id && (
            <span className="inbox-meta-chip">finding {it.meta.finding_id}</span>
          )}
        </div>
      )}
      {it.kind === "governance_block" && (
        <div className="inbox-lesson-meta">
          {it.meta?.parent_step_id && (
            <span className="inbox-meta-chip">父步骤 {it.meta.parent_step_id}</span>
          )}
          {it.meta?.reason && (
            <span className="inbox-meta-muted">{it.meta.reason}</span>
          )}
        </div>
      )}
      {it.kind === "blocker" && (
        <>
          <div className="inbox-lesson-meta">
            {it.meta?.failure_class && (
              <span className="inbox-meta-chip">{it.meta.failure_class}</span>
            )}
            {(it.meta?.contributors?.length ?? 0) > 0 && (
              <span className="inbox-meta-chip">
                贡献者{" "}
                {it.meta!.contributors!
                  .map((c) => c.sender || "unknown")
                  .join("、")}
              </span>
            )}
            <span className="inbox-meta-chip">
              证据 {it.evidence_refs?.length ?? 0}
            </span>
          </div>
          {it.meta?.reason && (
            <p className="inbox-row-detail-text">{it.meta.reason}</p>
          )}
          {(it.history?.length ?? 0) > 1 && (
            <div className="inbox-detail-section">
              <strong>阻塞历史</strong>
              {it.history!.slice(-5).map((h, i) => (
                <p className="inbox-row-detail-text" key={i}>
                  <span className="inbox-meta-muted">
                    {String(h.at ?? "")}
                  </span>{" "}
                  {String(h.reason ?? "")}
                </p>
              ))}
            </div>
          )}
        </>
      )}
      {it.kind === "delegation_request" && (
        <div className="inbox-lesson-meta">
          <span className="inbox-meta-chip">状态 {it.meta?.status ?? "pending"}</span>
          {it.meta?.lineage && (
            <>
              <span className="inbox-meta-sep">·</span>
              <span className="inbox-meta-muted">{it.meta.lineage}</span>
            </>
          )}
          {it.meta?.reason && (
            <>
              <span className="inbox-meta-sep">·</span>
              <span className="inbox-meta-muted" title={it.meta.reason}>
                {it.meta.reason}
              </span>
            </>
          )}
        </div>
      )}
      {(it.meta?.role_suggestion_blockers?.length ?? 0) > 0 && (
        <div className="inbox-blocker">
          {roleBlockerText(it.meta?.role_suggestion_blockers)}
        </div>
      )}
      {it.kind === "lesson" && (
        <div className="inbox-lesson-meta">
          {it.meta?.tags?.length ? (
            it.meta.tags.map((tag) => (
              <span className="inbox-meta-chip" key={tag}>#{tag}</span>
            ))
          ) : (
            <span className="inbox-meta-muted">无标签</span>
          )}
          <span className="inbox-meta-sep">·</span>
          <span className="inbox-meta-muted">repo={it.meta?.repo || "shared"}</span>
          {it.meta?.source_role && (
            <>
              <span className="inbox-meta-sep">·</span>
              <span className="inbox-meta-muted">提供者 {it.meta.source_role}</span>
            </>
          )}
        </div>
      )}
      {it.meta?.draft_kind === "role_suggestion" && (it.meta.suggested_roles?.length ?? 0) > 0 && (
        <div className="muted" style={{ marginBottom: 8 }}>
          {it.meta.apply_mode === "authorize" ? "请求角色：" : "建议角色："}
          {it.meta.suggested_roles!.map((r) => {
            const state = r.exists === false ? "待创建" : r.bound ? "已绑定" : "已存在待绑定";
            return `${r.display_name || r.slug}（${r.slug} · ${state}）`;
          }).join("、")}
          {it.meta.assessment ? ` · ${it.meta.assessment}` : ""}
        </div>
      )}
      {it.meta?.draft_kind === "workflow" && it.meta.template_mode && (
        <div className="muted" style={{ marginBottom: 8 }} data-testid="inbox-meeple-binding">
          Meeple→Role 绑定：
          {(it.meta.meeple_slots || []).map((slot) => {
            const role = it.meta?.meeple_role_binding?.[slot.meeple_key];
            return `${slot.label || slot.meeple_key}（${slot.meeple_key} → ${role || "未绑定"}）`;
          }).join("、") || "（无 Meeple）"}
        </div>
      )}
      {(it.kind === "gate" || it.kind === "decision") && (
        <div className="repo-draft-meta gate-inbox-meta">
          <span className={`gate-authority is-${it.meta?.authority || "human"}`}>
            {it.meta?.authority === "joint" ? "联合决策"
              : it.meta?.authority === "ai" ? "AI 决策" : "人工决策"}
          </span>
          <span className="muted">证据 {it.meta?.evidence_count ?? 0}</span>
          {(it.meta?.waiting_seconds ?? 0) > 0 && (
            <span className="muted">已等待 {Math.floor((it.meta?.waiting_seconds ?? 0) / 60)} 分钟</span>
          )}
          {it.meta?.recommendation?.decision && (
            <span className="muted">
              AI 建议：{it.meta.recommendation.decision === "approve" ? "通过" : it.meta.recommendation.decision}
            </span>
          )}
        </div>
      )}
      {it.kind === "draft" && it.meta?.draft_kind !== "role_suggestion" && (
        <div className="repo-draft-meta">
          {(it.meta?.tags?.length ?? 0) > 0 && (
            <span className="muted">标签：{it.meta!.tags!.join("、")}</span>
          )}
          {(it.meta?.knowledge_repos?.length ?? 0) > 0 && (
            <span className="repo-chips">
              {it.meta!.knowledge_repos!.map((r) => (
                <span key={r.repo} className="repo-chip repo-applied"
                  title={r.reason ?? undefined}>
                  <span className="repo-chip-name">{r.repo}</span>
                  <span className="repo-chip-meta">Cindy</span>
                </span>
              ))}
            </span>
          )}
          {it.meta?.binding_locked && <span className="repo-lock">已人工固定</span>}
        </div>
      )}
      {it.meta?.workflow_revision?.impact && (
        <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
          <strong>{it.meta.workflow_revision.impact.classification}</strong>
          {" · "}{it.meta.workflow_revision.impact.summary}
          {(it.meta.workflow_revision.impact.blocked_by?.length ?? 0) > 0 && (
            <> · 阻塞：{it.meta.workflow_revision.impact.blocked_by!
              .map((b) => `${b.step_id || "?"}(${b.status || "?"})`).join("、")}</>
          )}
        </div>
      )}
    </div>
    );
  };

  const renderRow = (it: InboxItem, grouped: boolean) => {
    const expandable = hasExtraDetail(it);
    const expanded = expandedId === it.id && expandable;
    const signals = signalsOf(it, now);
    const taskLabel = taskLabelOf(it);
    const taskTitle = taskTitleOf(it);
    const relatedTask = relatedTaskLabelOf(it);
    const secondary = secondaryOf(it);
    const boardView = findingBoardCardView(it);
    const hasTask = taskKeyOf(it) !== null;
    const actorTone = it.actor_kind === "system"
      ? "#8b8496"
      : avatarColor(it.actor || "human");
    return (
      <div key={it.id}
        className={`inbox-row ${grouped ? "is-grouped" : "is-solo"} inbox-kind-${it.kind}${expanded ? " is-expanded" : ""}`}>
        <div className="inbox-row-line1">
          <span className="badge inbox-kind-badge inbox-row-kind">
            {INBOX_KIND_META[it.kind].label}
          </span>
          <strong className="inbox-row-title" title={it.title}>
            {primaryTextOf(it)}
          </strong>
          {signals.map((signal) => (
            <span key={signal.label} className={`inbox-signal is-${signal.tone}`}
              title={signal.title}>
              {signal.label}
            </span>
          ))}
          <time className="inbox-row-time mono" dateTime={it.created_at}
            title={formatDateTime(it.created_at)}>
            {formatRelative(it.created_at, now)}
          </time>
          {expandable && (
            <button type="button" className="inbox-expand"
              aria-expanded={expanded}
              onClick={() => setExpandedId(expanded ? null : it.id)}>
              {expanded ? "收起" : "展开"}
            </button>
          )}
        </div>
        <div className="inbox-row-line2">
          {it.actor && (
            <span className="inbox-actor">
              <i className="inbox-actor-dot" style={{ background: actorTone }} />
              {it.actor}
            </span>
          )}
          {!grouped && taskLabel && (
            <span className="inbox-task-chip"
              title={taskTitle ? `任务：${taskTitle}` : "任务"}>
              <i className="inbox-task-dot" style={{ background: taskAccent(it) }} />
              <span className="inbox-task-chip-label">任务</span>
              <span className="inbox-task-chip-name">{taskLabel}</span>
            </span>
          )}
          {!grouped && !taskLabel && !hasTask && (
            relatedTask ? (
              <span className="inbox-task-chip is-related"
                title={it.meta?.related_task_deleted
                  ? `关联任务（已删除）：${relatedTask}`
                  : `关联任务：${relatedTask}`}>
                <i className="inbox-task-dot"
                  style={{ background: avatarColor(it.meta?.related_task_id || relatedTask) }} />
                <span className="inbox-task-chip-label">关联任务</span>
                <span className="inbox-task-chip-name">{relatedTask}</span>
                {it.meta?.related_task_deleted && (
                  <span className="inbox-task-chip-deleted">已删除</span>
                )}
              </span>
            ) : (
              <span className="inbox-task-chip is-global"
                title="未关联任务；这是运行时/角色/知识库级事项">
                {scopeLabelOf(it)}
              </span>
            )
          )}
          {secondary && (
            <span className="inbox-row-secondary" title={secondary}>{secondary}</span>
          )}
          <div className="card-actions inbox-row-actions">{renderActions(it)}</div>
        </div>
        {boardView?.summary && (
          <p className="inbox-row-board-summary">
            <span className="inbox-meta-chip">最终汇总</span> {boardView.summary}
          </p>
        )}
        {expanded && detailBlock(it)}
      </div>
    );
  };

  const renderEntry = (entry: InboxEntry) => {
    if (entry.type === "row") return renderRow(entry.item, false);
    const newest = entry.items[0];
    return (
      <details className="inbox-group" open key={entry.taskKey}>
        <summary className="inbox-group-head">
          <i className="inbox-group-dot" style={{ background: avatarColor(entry.taskKey) }} />
          <span className="inbox-group-title" title={entry.title}>{entry.title}</span>
          <span className="inbox-group-count">{entry.items.length} 条</span>
          <span className="inbox-group-time mono">
            {formatRelative(newest.created_at, now)}
          </span>
          <svg className="inbox-group-chev" viewBox="0 0 24 24" fill="none"
            stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <polyline points="6 9 12 15 18 9" />
          </svg>
        </summary>
        {entry.items.map((it) => renderRow(it, true))}
      </details>
    );
  };

  return (
    <div className="session inbox-page">
      <PageHeader
        kicker="INBOX"
        title={<>
          收件箱 · 待我处理 {actionableCount > 0 && (
            <span className="badge badge-in_progress">{actionableCount}</span>
          )}
        </>}
      />

      {error && <p className="error">{error}</p>}
      {notice && <p className="inbox-notice">{notice}</p>}
      {boardBlock && (
        <p className="inbox-notice">
          该任务的问题板尚未就绪，请
          <a href={taskTabHref(boardBlock, "findings")}>打开问题板</a>
          查看待确认的 finding 或审查者结单状态（无审查者且全部已确认时可在问题板人工完成结单），就绪后再通过。
        </p>
      )}

      <div className="tabs tabs-scroll inbox-filters" role="tablist" aria-label="收件箱筛选">
        {INBOX_BUCKETS.map((item) => {
          const count = counts[item.key];
          return (
            <button key={item.key} role="tab" aria-selected={bucket === item.key}
              className={`tab ${bucket === item.key ? "active" : ""}`}
              onClick={() => setBucket(item.key)}>
              {item.label}{count > 0 ? <span className="tab-count">{count}</span> : null}
            </button>
          );
        })}
      </div>

      {inboxPhase === "loading" && <p className="muted">加载中…</p>}
      {inboxPhase === "empty" && <p className="muted">没有待处理的事项 —— 所有 agent 各自运转中。</p>}

      <div className="inbox-stream">
        {sections.map((section) => (
          <section className="inbox-section" key={section.key}>
            <h2 className="inbox-section-head">
              <span>{section.label}</span>
              <span className="inbox-section-count">{section.count} 条</span>
            </h2>
            {section.entries.map(renderEntry)}
          </section>
        ))}
      </div>
      {reviewTarget && (
        <GateReviewDrawer
          wid={reviewTarget.wid}
          sid={reviewTarget.sid}
          taskId={reviewTarget.taskId}
          onClose={() => setReviewTarget(null)}
          onDone={() => { setReviewTarget(null); refresh(); }}
        />
      )}
      {lessonDetail && (
        <LessonDetailModal
          lesson={lessonDetail}
          roles={roles}
          error={error}
          onClose={() => setLessonDetail(null)}
          onApprove={(replacesLessonId) => {
            void act(`lesson:${lessonDetail.id}`, async () => {
              await api.approveLesson(lessonDetail.id, replacesLessonId);
              setLessonDetail(null);
            });
          }}
          onKeepInSourceRepo={
            lessonDetail.source_repo
              && lessonDetail.source_repo !== (lessonDetail.repo || "shared")
              ? () => {
                void act(`lesson:${lessonDetail.id}`, async () => {
                  await api.updateLesson(
                    lessonDetail.id, { repo: lessonDetail.source_repo! });
                  await api.approveLesson(lessonDetail.id);
                  setLessonDetail(null);
                });
              }
              : undefined
          }
          onReject={() => {
            void act(`lesson:${lessonDetail.id}`, async () => {
              await api.rejectLesson(lessonDetail.id);
              setLessonDetail(null);
            });
          }}
          onDelete={() => setLessonDetail(null)}
          onRequestCompletion={requestLessonCompletion}
        />
      )}
    </div>
  );
}
