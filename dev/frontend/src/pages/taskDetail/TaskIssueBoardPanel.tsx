import { Hint } from "../../components/Hint";
import { issueBoardSideState } from "../../issueBoard";
import type { TaskIssueBoardModel } from "./taskDetailModels";

const REVIEWER_HINT =
  "由 Cindy 根据任务角色选择审查角色（审查者独立于实现者/发现问题者）。";

/**
 * 任务档案「协作」区的问题板块（issue #108；v1.87.7 移除后启用入口）。
 *
 * - 已启用：状态行 + 审查者 chips；主操作「打开问题板」右对齐。
 * - 未启用：面板隐藏（问题板只在创建任务时决定启用）。
 */
export function TaskIssueBoardPanel({ model }: { model: TaskIssueBoardModel }) {
  const task = model.task;
  if (!task) return null;
  const state = issueBoardSideState(task);
  if (!state.canOpen) return null;

  const reviewers = task.board_reviewer_roles ?? task.reviewer_roles ?? [];
  const pending = reviewers.length === 0;
  return (
    <section className="side-issue-board">
      <header className="side-block-head">
        <span className="side-block-title">问题板</span>
        <Hint text={REVIEWER_HINT} />
      </header>

      <div className="side-status-line">
        <span className={`role-live-dot ${pending ? "orange" : "green"}`} />
        <span>{pending ? "Cindy 正在选择审查角色" : "审查者"}</span>
        {!pending && (
          <span className="side-chips">
            {reviewers.map((role) => (
              <span key={role} className="chip">{role}</span>
            ))}
          </span>
        )}
      </div>
      {pending && (
        <p className="side-hint">完成后刷新页面；Cindy 没有响应时可再次刷新。</p>
      )}
      {!pending && model.findingSummary?.board?.status !== "completed" && (
        <p className="side-hint">
          问题板尚未完成：审查者需处理 findings 并结单后，最终评审才能通过。
        </p>
      )}

      <div className="side-actions">
        {pending && (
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
