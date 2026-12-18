import { Hint } from "../../../../shared/ui/Hint";
import { issueBoardSideHint, issueBoardSideState } from "../../model/issueBoard";
import type { TaskIssueBoardModel } from "../../model/taskDetailModels";

const REVIEWER_HINT =
  "由 Cindy 根据任务角色选择审查角色（审查者独立于实现者/发现问题者）。";

/**
 * 任务档案「协作」区的问题板块（issue #108）。
 *
 * - 已启用：状态行 + 审查者 chips + 自动放行/H6/人工结单提示；主操作「打开问题板」。
 * - 未启用：面板隐藏（问题板只在创建任务时决定启用）。
 */
export function TaskIssueBoardPanel({ model }: { model: TaskIssueBoardModel }) {
  const task = model.task;
  if (!task) return null;
  const state = issueBoardSideState(task);
  if (!state.canOpen) return null;

  const summary = model.findingSummary;
  const reviewers = task.board_reviewer_roles ?? task.reviewer_roles
    ?? summary?.board_reviewer_roles ?? summary?.reviewers ?? [];
  const hasReviewers = reviewers.length > 0 || Boolean(summary?.has_reviewers);
  // 无 reviewer 且摘要尚未加载时，仍可能处于 Cindy 选择审查角色阶段。
  const selectingReviewer = !hasReviewers && !summary;
  const autoPassed = Boolean(summary?.auto_passed);
  const completed = summary?.board?.status === "completed";
  const hint = issueBoardSideHint(summary);
  const healthy = hasReviewers || completed || autoPassed
    || Boolean(summary?.human_can_complete);
  const statusText = hasReviewers
    ? "审查者"
    : selectingReviewer
      ? "Cindy 正在选择审查角色"
      : autoPassed
        ? "未绑定审查者 · 空问题板自动放行"
        : summary?.human_can_complete
          ? "未绑定审查者 · 可由人工结单"
          : completed
            ? "未绑定审查者 · 已完成"
            : "未绑定审查者";
  return (
    <section className="side-issue-board">
      <header className="side-block-head">
        <span className="side-block-title">问题板</span>
        <Hint text={REVIEWER_HINT} />
      </header>

      <div className="side-status-line">
        <span className={`role-live-dot ${healthy ? "green" : "orange"}`} />
        <span>{statusText}</span>
        {hasReviewers && (
          <span className="side-chips">
            {reviewers.map((role) => (
              <span key={role} className="chip">{role}</span>
            ))}
          </span>
        )}
      </div>
      {selectingReviewer && (
        <p className="side-hint">完成后刷新页面；Cindy 没有响应时可再次刷新。</p>
      )}
      {!selectingReviewer && hint && (
        <p className="side-hint">{hint}</p>
      )}

      <div className="side-actions">
        {selectingReviewer && (
          <button
            type="button"
            className="side-link"
            onClick={() => { void model.refresh(); }}
          >
            刷新
          </button>
        )}
        <button
          type="button"
          className="small primary"
          onClick={() => model.selectTab("findings")}
        >
          打开问题板
        </button>
      </div>
    </section>
  );
}
