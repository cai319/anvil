import { useEffect, useState } from "react";
import {
  api,
  type InboxDraftMeta,
  type InboxItem,
  type Lesson,
  type Role,
  type RoleSuggestionOutcome,
} from "../api/client";
import { queries } from "../queries";
import { isIssueBoardConflict, parseRevisionConflict } from "../api/errors";
import { loadPhase } from "../loadState";
import { useLiveRefresh } from "../useLiveRefresh";
import { completionLabel } from "../knowledgeCard";
import { formatDateTime } from "../time";
import { taskDeliverablesHref, taskTabHref } from "../taskTab";
import { toolingHref } from "./tooling/toolingRoute";
import { PageHeader } from "../components/ui";
import { GateReviewDrawer } from "../components/GateReviewDrawer";
import { confirmDialog, promptDialog } from "../components/dialogs";
import {
  LessonDetailModal,
  normalizeLesson,
} from "./knowledge/LessonDetail";

/** Inbox（信息架构重构）：四类人机决策点统一入口，action card 式就地操作。 */

const KIND_LABEL: Record<InboxItem["kind"], string> = {
  review: "评审",
  delegation: "委派验收",
  delegation_request: "待创建委派",
  mention: "@我",
  draft: "草案",
  lesson: "经验",
  proposal: "提案",
  gate: "审核门",
  decision: "决策",
  slice_decision: "待决策",
  action: "操作申请",
  finding: "问题板",
  rsi_candidate: "角色演化",
  runtime_proposal: "运行时提案",
  poc_job: "PoC 审批",
};

type Tab = "all" | InboxItem["kind"];

const TABS: { key: Tab; label: string }[] = [
  { key: "all", label: "全部" },
  { key: "review", label: "评审" },
  { key: "delegation", label: "委派验收" },
  { key: "delegation_request", label: "待创建委派" },
  { key: "mention", label: "@我" },
  { key: "draft", label: "草案" },
  { key: "lesson", label: "经验" },
  { key: "proposal", label: "提案" },
  { key: "gate", label: "审核门" },
  { key: "decision", label: "决策" },
  { key: "slice_decision", label: "待决策" },
  { key: "action", label: "操作申请" },
  { key: "finding", label: "问题板" },
  { key: "rsi_candidate", label: "角色演化" },
  { key: "runtime_proposal", label: "运行时提案" },
  { key: "poc_job", label: "PoC 审批" },
];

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
  const [tab, setTab] = useState<Tab>("all");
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
      } else {
        setError(String(e));
      }
      return undefined;
    } finally {
      setBusyId(null);
    }
  };

  const shown = tab === "all" ? items : items.filter((i) => i.kind === tab);
  const inboxPhase = loadPhase({ loaded, error, count: shown.length });
  const countOf = (k: Tab) => (k === "all" ? items.length : items.filter((i) => i.kind === k).length);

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
              onClick={() => act(it.id, () => api.reviewTask(it.task_id!, false))}>驳回</button>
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
            去回复（定位到该条 @）
          </a>
        );
      }
      case "slice_decision":
        return (
          <>
            {it.meta?.group && (
              <span className="muted small">分组：{it.meta.group}</span>
            )}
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
        const step = it.meta?.step_title || it.meta?.parent_step_id || "父步骤";
        return (
          <>
            {it.task_id && (
              <a className="primary small button-like"
                href={taskTabHref(it.task_id, "workflow")}>查看父步骤</a>
            )}
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
            <span className="muted">
              等待 {it.meta?.assignee || "负责角色"} 在「{step}」创建委派；可在任务工作流查看阻塞关系。
            </span>
          </>
        );
      }
      case "rsi_candidate":
        return (
          <>
            <a className="primary small button-like" href="/roles">去角色工坊</a>
            <span className="muted">在角色详情「演化」页查看候选、层级与评估状态。</span>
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
      case "finding":
        return (
          <>
            <a className="primary small button-like"
              href={`/tasks/${it.task_id}?tab=findings`}>逐条确认 finding</a>
            <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>
          </>
        );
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
    }
  };

  return (
    <div className="session">
      <PageHeader
        kicker="INBOX"
        title={<>收件箱 · 待我处理 {items.length > 0 && <span className="badge badge-in_progress">{items.length}</span>}</>}
      />

      {error && <p className="error">{error}</p>}
      {notice && <p className="inbox-notice">{notice}</p>}
      {boardBlock && (
        <p className="inbox-notice">
          该任务的问题板尚未完成，请先
          <a href={taskTabHref(boardBlock, "findings")}>打开问题板</a>
          完成并结单后再通过。
        </p>
      )}

      <div className="tabs tabs-scroll" role="tablist" aria-label="收件箱筛选">
        {TABS.map((t) => {
          const count = countOf(t.key);
          return (
            <button key={t.key} role="tab" aria-selected={tab === t.key}
              className={`tab ${tab === t.key ? "active" : ""}`}
              onClick={() => setTab(t.key)}>
              {t.label}{count > 0 ? <span className="tab-count">{count}</span> : null}
            </button>
          );
        })}
      </div>

      {inboxPhase === "loading" && <p className="muted">加载中…</p>}
      {inboxPhase === "empty" && <p className="muted">没有待处理的事项 —— 所有 agent 各自运转中。</p>}

      {shown.map((it) => (
        <div key={it.id} className={`card inbox-item inbox-kind-${it.kind}`}>
          <div className="inbox-head">
            <span className="badge inbox-kind-badge">
              {KIND_LABEL[it.kind]}
            </span>
            <span className="inbox-title-wrap">
              <strong className="inbox-title" title={it.title}>{it.title}</strong>
              {it.kind === "lesson" && it.meta?.lesson?.ready === false && (
                <span className="inbox-gate-flag"
                  title={(it.meta.lesson.submission_errors || []).join("；")}>
                  未达入库标准
                </span>
              )}
              {it.kind === "lesson" && it.meta?.lesson?.ready === true
                && !it.meta.lesson.completion && (
                <span className="inbox-gate-flag is-ready">可入库</span>
              )}
              {it.kind === "lesson" && it.meta?.lesson?.completion && (
                <span className={`inbox-gate-flag ${
                  it.meta.lesson.completion.state === "failed"
                    ? "is-error"
                    : it.meta.lesson.completion.state === "completed"
                      ? "is-ready" : "is-completion"
                }`}>
                  {completionLabel(it.meta.lesson.completion)}
                </span>
              )}
            </span>
            <span className="muted mono">{formatDateTime(it.created_at)}</span>
          </div>
          {it.kind !== "lesson" && (
            <div className="muted inbox-detail" title={it.detail}>{it.detail}</div>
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
          <div className="card-actions" style={{ gap: 6 }}>{renderActions(it)}</div>
        </div>
      ))}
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
