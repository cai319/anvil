import { useState } from "react";
import { api } from "../../api/client";
import { Hint } from "../../components/Hint";
import { Icon } from "../../components/Icon";
import { issueBoardSideState } from "../../issueBoard";
import type { TaskDetailModel } from "./useTaskDetailData";

const REVIEWER_HINT =
  "启用后由 Cindy 根据任务角色选择审查角色（审查者独立于实现者/发现问题者）。";

/**
 * 任务档案侧栏的问题板区（issue #108）。
 *
 * - 已启用：直接打开 findings 页签（所有可读用户）；reviewer 未落库时
 *   显示 Cindy 正在选择审查角色的等待态。
 * - 未启用：human 只负责打开问题板，reviewer 由 Cindy（planner）按创建任务
 *   流程选择；未启用状态只用标题旁的小图标提示。
 * - 非 human / 归档任务不显示启用入口（后端还会再次硬校验）。
 * 前端目前只做 human token 登录，因此 isHuman 固定为 true。
 */
export function TaskIssueBoardPanel({ model }: { model: TaskDetailModel }) {
  const task = model.task;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!task) return null;
  const state = issueBoardSideState(task, true);

  const requestReviewers = async (openBoard: boolean) => {
    setBusy(true);
    setError(null);
    try {
      const summary = await api.enableIssueBoard(task.id);
      // 同步置 enabled 后再切页签，避免深链回退 effect 把 findings 弹回会话。
      model.setTask({
        ...task,
        issue_board_enabled: true,
        reviewer_roles: summary.reviewers,
      });
      if (openBoard) model.selectTab("findings");
      void model.refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  if (state.canOpen) {
    const pending = !(task.reviewer_roles?.length);
    return (
      <section className="side-issue-board">
        <h3 className="side-h">问题板 <Hint text={REVIEWER_HINT} /></h3>
        <p className="muted side-issue-board-pending">
          <span className={`role-live-dot ${pending ? "orange" : "green"}`} />
          {pending
            ? "已启用 · Cindy 正在选择审查角色"
            : `已启用 · 审查角色 ${task.reviewer_roles?.join("、")}`}
        </p>
        {pending && (
          <p className="muted">完成后刷新；Cindy 没有响应时可重新请求。</p>
        )}
        {error && <p className="error">{error}</p>}
        <button type="button" className="small" onClick={() => model.selectTab("findings")}>
          打开问题板
        </button>
        {pending && (
          <>
            <button
              type="button"
              className="small"
              onClick={() => { void model.refresh(); }}
            >
              刷新
            </button>
            <button
              type="button"
              className="small"
              disabled={busy}
              onClick={() => { void requestReviewers(false); }}
            >
              {busy ? "请求中…" : "重新选择"}
            </button>
          </>
        )}
      </section>
    );
  }

  if (!state.canEnable) return null;

  return (
    <section className="side-issue-board">
      <h3 className="side-h">
        问题板 <Hint text={REVIEWER_HINT} />
        <span className="side-issue-board-off" title="未启用" aria-label="未启用">
          <Icon name="shield" size={14} />
        </span>
      </h3>
      {error && <p className="error">{error}</p>}
      <button
        type="button"
        className="small primary"
        onClick={() => { void requestReviewers(true); }}
        disabled={busy}
      >
        {busy ? "启用中…" : "启用问题板"}
      </button>
    </section>
  );
}
