import { useState } from "react";
import { api } from "../../api/client";
import { Hint } from "../../components/Hint";
import { Icon } from "../../components/Icon";
import { issueBoardSideState } from "../../issueBoard";
import type { TaskIssueBoardModel } from "./taskDetailModels";

const REVIEWER_HINT =
  "启用后由 Cindy 根据任务角色选择审查角色（审查者独立于实现者/发现问题者）。";

/**
 * 任务档案「协作」区的问题板块（issue #108）。
 *
 * - 已启用：状态行 + 审查者 chips；主操作「打开问题板」右对齐。
 * - Cindy 选 reviewer 期间：橙色状态点 + 次级「刷新 / 重新选择」。
 * - 未启用：标题旁仅小盾牌图标，主操作「启用问题板」右对齐。
 * 前端目前只做 human token 登录，因此 isHuman 固定为 true。
 */
export function TaskIssueBoardPanel({ model }: { model: TaskIssueBoardModel }) {
  const task = model.task;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!task) return null;
  const state = issueBoardSideState(task, true);
  if (!state.canOpen && !state.canEnable) return null;

  const requestReviewers = async (openBoard: boolean) => {
    setBusy(true);
    setError(null);
    try {
      const summary = await api.enableIssueBoard(task.id);
      // 同步置 enabled 后再切页签，避免深链回退 effect 把 findings 弹回会话。
      model.setTask({
        ...task,
        issue_board_enabled: true,
        reviewer_roles: summary.board_reviewer_roles ?? summary.reviewers,
      });
      if (openBoard) model.selectTab("findings");
      void model.refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const reviewers = task.board_reviewer_roles ?? task.reviewer_roles ?? [];
  const pending = state.canOpen && reviewers.length === 0;
  return (
    <section className="side-issue-board">
      <header className="side-block-head">
        <span className="side-block-title">问题板</span>
        <Hint text={REVIEWER_HINT} />
        {!state.canOpen && (
          <span className="side-icon-state" title="未启用" aria-label="未启用">
            <Icon name="shield" size={13} />
          </span>
        )}
      </header>

      {state.canOpen && (
        <>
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
            <p className="side-hint">完成后刷新；Cindy 没有响应时可重新请求。</p>
          )}
          {!pending && model.findingSummary?.board?.status !== "completed" && (
            <p className="side-hint">
              问题板尚未完成：审查者需处理 findings 并结单后，最终评审才能通过。
            </p>
          )}
        </>
      )}

      {error && <p className="side-hint is-error">{error}</p>}

      <div className="side-actions">
        {state.canOpen ? (
          <>
            {pending && (
              <>
                <button
                  type="button"
                  className="side-link"
                  onClick={() => { void model.refresh(); }}
                >
                  刷新
                </button>
                <button
                  type="button"
                  className="side-link"
                  disabled={busy}
                  onClick={() => { void requestReviewers(false); }}
                >
                  {busy ? "请求中…" : "重新选择"}
                </button>
              </>
            )}
            <button
              type="button"
              className="small primary"
              onClick={() => model.selectTab("findings")}
            >
              打开问题板
            </button>
          </>
        ) : (
          <button
            type="button"
            className="small primary"
            disabled={busy}
            onClick={() => { void requestReviewers(true); }}
          >
            {busy ? "启用中…" : "启用问题板"}
          </button>
        )}
      </div>
    </section>
  );
}
