import { useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import {
  defaultIssueBoardReviewers, issueBoardSideState, selectableReviewerRoles,
} from "../../issueBoard";
import type { TaskDetailModel } from "./useTaskDetailData";

/**
 * 任务档案侧栏的问题板区（issue #108）。
 *
 * - 已启用：直接打开 findings 页签（所有可读用户）。
 * - 未启用：human 选择审查角色后原子启用并打开；默认任务参与角色。
 * - 非 human / 归档任务不显示启用入口（后端还会再次硬校验）。
 * 前端目前只做 human token 登录，因此 isHuman 固定为 true。
 */
export function TaskIssueBoardPanel({ model }: { model: TaskDetailModel }) {
  const task = model.task;
  const { roles } = model;
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const candidates = useMemo(() => selectableReviewerRoles(roles), [roles]);
  const defaults = useMemo(
    () => (task ? defaultIssueBoardReviewers(task, roles) : []),
    [task, roles],
  );
  const defaultKey = defaults.join(",");

  useEffect(() => {
    setSelected(defaults);
    // 任务切换/角色加载/默认参与者变化时重置选择；字符串键避免数组引用抖动。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [task?.id, defaultKey]);

  if (!task) return null;
  const state = issueBoardSideState(task, true);

  if (state.canOpen) {
    return (
      <section className="side-issue-board">
        <h3 className="side-h">问题板</h3>
        <p className="muted">
          已启用
          {task.reviewer_roles?.length
            ? ` · 审查角色 ${task.reviewer_roles.join("、")}`
            : " · 暂无审查角色"}
        </p>
        <button type="button" className="small" onClick={() => model.selectTab("findings")}>
          打开问题板
        </button>
      </section>
    );
  }

  if (!state.canEnable) return null;

  const toggle = (slug: string) => {
    setSelected((prev) => (prev.includes(slug)
      ? prev.filter((item) => item !== slug)
      : [...prev, slug]));
  };

  const enable = async () => {
    if (selected.length === 0) return;
    setBusy(true);
    setError(null);
    try {
      const summary = await api.enableIssueBoard(task.id, selected);
      // 同步置 enabled 后再切页签，避免深链回退 effect 把 findings 弹回会话。
      model.setTask({
        ...task,
        issue_board_enabled: true,
        reviewer_roles: summary.reviewers,
      });
      model.selectTab("findings");
      void model.refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="side-issue-board">
      <h3 className="side-h">问题板</h3>
      <p className="muted">未启用。选择至少一个审查角色后启用并打开。</p>
      <ul className="side-list side-issue-board-roles">
        {candidates.length === 0 && <li className="muted">（没有可用角色）</li>}
        {candidates.map((role) => (
          <li key={role.slug}>
            <label className="side-issue-board-role">
              <input
                type="checkbox"
                checked={selected.includes(role.slug)}
                onChange={() => toggle(role.slug)}
                disabled={busy}
              />
              <span>{role.display_name || role.slug}</span>
            </label>
          </li>
        ))}
      </ul>
      {error && <p className="error">{error}</p>}
      <button
        type="button"
        className="small primary"
        onClick={() => { void enable(); }}
        disabled={busy || selected.length === 0}
        title={selected.length === 0 ? "至少选择一个审查角色" : undefined}
      >
        {busy ? "启用中…" : "启用问题板"}
      </button>
    </section>
  );
}
