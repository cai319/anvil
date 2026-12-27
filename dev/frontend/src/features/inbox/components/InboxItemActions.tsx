import {
  api,
  type InboxItem,
} from "../../../app/api";
import { confirmDialog, promptDialog } from "../../../shared/ui/dialogs";
import { promptReviewFeedback } from "../../tasks/model/reviewFeedback";
import { taskDeliverablesHref, taskTabHref } from "../../../shared/domain/taskTab";
import { toolingHref } from "../../../shared/domain/toolingRoute";
import type { InboxController } from "../hooks/useInboxController";
import {
  blockerCardView,
  findingBoardCardView,
} from "../model/inboxLayout";
import {
  autoRemediationBlockerText,
  forbiddenContextBlockerText,
  isForbiddenContextBlocker,
  draftApproveLabel,
  isAutoRemediationBlocker,
  isLessonClusterItem,
} from "../model/inboxRules";
import { roleBlockerText } from "../../roles-runtime/model/roleBlockerText";

const recoveryActions = {
  retry_slice: ["重试该 Slice", "将此步骤重新排队，按依赖恢复后续步骤。"],
  retry_cycle: ["重试整 Cycle", "只重新排队本轮失败或被驳回的步骤，已通过的步骤保留。"],
  revise_with_cindy: ["@Cindy 修订", "向 Cindy 发送修订请求并关闭此待办。工作流仍需等待修订。"],
  skip_slice: ["跳过该 Slice", "此步骤将标记为跳过，后续步骤可能继续执行。请确认无需此步骤的产出。"],
} as const;

export function InboxItemActions({
  item: it,
  disabled,
  act,
  approveDraftItem,
  rejectDraftItem,
  openLesson,
  setReviewTarget,
}: {
  item: InboxItem;
  disabled: boolean;
  act: InboxController["act"];
  approveDraftItem: InboxController["approveDraftItem"];
  rejectDraftItem: InboxController["rejectDraftItem"];
  openLesson: InboxController["openLesson"];
  setReviewTarget: InboxController["setReviewTarget"];
}) {
  const raw = it.id.split(":", 2)[1];
  switch (it.kind) {
    case "quality_review": {
      if (!it.task_id) return null;
      const review = it.meta?.review_id;
      const href = taskTabHref(it.task_id, "reviews") + (review ? "&review=" + encodeURIComponent(review) : "");
      return <a className="primary small button-like" href={href}>处理决策与复核</a>;
    }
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
      const blockers = it.meta?.role_suggestion_blockers || [];
      const blocked = blockers.length > 0;
      return (
        <>
          {it.meta?.draft_kind === "workflow" && it.task_id ? (
            <a className="button-like primary small"
              href={taskTabHref(it.task_id, "chat") + "&draft=" + encodeURIComponent(raw)}>
              评审并批准
            </a>
          ) : (
            <button className="primary small" disabled={disabled || blocked || it.meta?.draft_kind === "workflow"}
              title={blocked ? roleBlockerText(blockers) : undefined}
              onClick={() => { void approveDraftItem(it, raw); }}>
              {draftApproveLabel(it.meta)}
            </button>
          )}
          <button className="small danger" disabled={disabled}
            onClick={() => { void rejectDraftItem(it, raw); }}>驳回</button>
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
      if (isLessonClusterItem(it)) {
        const cluster = it.meta!.cluster!;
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
    case "delegation_request":
      return (
        <>
          {it.task_id && (
            <a className="primary small button-like"
              href={taskTabHref(it.task_id, "workflow")}>查看父步骤</a>
          )}
          {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
        </>
      );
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
    case "finding_board":
    case "finding": {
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
      const view = blockerCardView(it);
      if (view?.readOnlyAutoRemediation) {
        return (
          <>
            <span
              className="inbox-auto-remediation"
              data-testid="inbox-auto-remediation"
              data-auto-remediation
            >
              <span className="inbox-meta-chip">{view.autoRemediationText}</span>
              {view.autoRemediationRound > 0
                && !view.autoRemediationText.includes(`第 ${view.autoRemediationRound} 轮`) && (
                <span className="inbox-meta-chip">第 {view.autoRemediationRound} 轮</span>
              )}
              {view.autoRemediationTargets.length > 0 && (
                <span className="inbox-meta-chip">
                  目标 Slice {view.autoRemediationTargets.join("、")}
                </span>
              )}
              {view.autoRemediationNextAt && (
                <span className="inbox-meta-muted">
                  下次自动重试 {view.autoRemediationNextAt}
                </span>
              )}
            </span>
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
          </>
        );
      }
      if (isForbiddenContextBlocker(it)) {
        return (
          <>
            <span className="muted" data-context-forbidden>
              {forbiddenContextBlockerText(it)}
            </span>
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
          </>
        );
      }
      if (isAutoRemediationBlocker(it)) {
        return (
          <>
            <span className="muted" data-auto-remediation>
              {autoRemediationBlockerText(it)}
            </span>
            {it.task_id && <a className="small" href={`/tasks/${it.task_id}`}>看任务</a>}
          </>
        );
      }
      const { todo_id: todoId, step_id, todo_updated_at: updated_at,
        recovery_options: options } = it.meta ?? {};
      return (
        <>
          {view?.canResumeAndRetry && (
            <button className="primary small" disabled={disabled}
              onClick={() => act(it.id, () => api.resumeRuntimeCircuit(
                view.resumeRuntimeId, {
                  reason: "inbox_resume_and_retry",
                  retry: {
                    workflow_id: view.retryWorkflowId,
                    step_id: view.retryStepId,
                  },
                }))}>恢复运行时并重试</button>
          )}
          {view?.canResume && (
            <button className="small" disabled={disabled}
              onClick={() => act(it.id, () => api.resumeRuntimeCircuit(
                view.resumeRuntimeId, {
                  reason: "inbox_resume",
                }))}>恢复运行时</button>
          )}
          {todoId && step_id && updated_at && options?.map((option) => {
            if (!Object.prototype.hasOwnProperty.call(recoveryActions, option)) return null;
            const [label, description] = recoveryActions[option];
            return (
              <button key={option} disabled={disabled} title={description}
                className={option === "skip_slice" ? "small danger" : "small"}
                onClick={async () => {
                  if (await confirmDialog({
                    title: label, confirmLabel: label,
                    message: [it.title, step_id, description].join("\n"),
                  })) {
                    await act(it.id, () => api.recoverHumanTodo(todoId, {
                      option, step_id, updated_at,
                    }));
                  }
                }}>{label}</button>
            );
          })}
          {todoId && view?.canDismiss && (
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
    default:
      return null;
  }
}
