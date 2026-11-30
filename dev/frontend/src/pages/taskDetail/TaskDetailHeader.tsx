import { api } from "../../api/client";
import { Icon } from "../../components/Icon";
import { TaskHeader } from "../../components/TaskHeader";
import { confirmDialog } from "../../components/dialogs";
import type { TaskDetailModel } from "./useTaskDetailData";

export function TaskDetailHeader({ model }: { model: TaskDetailModel }) {
  const task = model.task;
  if (!task) return null;
  const {
    id, busy, act, timeline, workflow, findingSummary, children, deliverables, panel, tab,
    selectTab, setError, setBusy,
  } = model;

  return (
    <div className="task-sheet">
    <div className="task-sheet-top">
      <p className="session-back">
        <a href="/"><Icon name="chevron-left" /> 任务大厅</a>
      </p>
      <div className="task-sheet-actions">
        <a className="small button-like replay-link" href={`/tasks/${id}/replay`}
          title="打开任务回放">
          <Icon name="play" size={14} /> 任务回放
        </a>
        {(task.status === "done" || task.status === "closed") && (
          task.archived_at ? (
            <button className="small" disabled={busy}
              onClick={() => act(() => api.unarchiveTask(id))}>取消归档</button>
          ) : (
            <button className="small" disabled={busy}
              onClick={() => act(() => api.archiveTask(id))}>归档任务</button>
          )
        )}
        {["todo", "in_progress", "in_review"].includes(task.status) && (
          <button
            className="small danger"
            disabled={busy}
            onClick={() => {
              void confirmDialog({
                title: "人工终止任务？",
                message: "任务会进入「已终止」状态，可重新打开；运行中的进程与会话会保留。",
                confirmLabel: "终止任务",
                danger: true,
              }).then((ok) => {
                if (ok) void act(() => api.cancelTask(id));
              });
            }}
          >人工终止任务</button>
        )}
        <button
          className="small danger"
          disabled={busy}
          onClick={async () => {
            const ok = await confirmDialog({
              title: "删除任务？",
              message: "会同时删除它的 runs、评论和依赖，且不可恢复。",
              confirmLabel: "删除任务",
              danger: true,
            });
            if (!ok) return;
            setBusy(true);
            try {
              await api.deleteTask(id, true);
              window.location.href = "/";
            } catch (e) {
              setError(String(e));
              setBusy(false);
            }
          }}
        >删除任务</button>
      </div>
    </div>

    {/* 头部 */}
    <TaskHeader task={task} />

    {/* 待评审横幅（HITL 醒目提示） */}
    {task.status === "in_review" && (() => {
      const boardPending = (findingSummary?.counts.submitted || 0)
        + (findingSummary?.counts.changes_requested || 0);
      // 摘要加载失败时不锁死按钮：后端 review 仍会硬校验问题板。
      const boardUnknown = Boolean(task.issue_board_enabled && !findingSummary);
      const boardReady = !task.issue_board_enabled || boardUnknown
        || Boolean(findingSummary?.board.status === "completed" && findingSummary?.all_decided);
      return (
        <div className="review-banner">
          <span className="review-banner-text">
            <Icon name="alert" />
            {boardUnknown
              ? "问题板状态加载中 —— 通过时后端仍会校验问题板"
              : task.issue_board_enabled && !boardReady
                ? (findingSummary?.board.status !== "completed"
                  ? "问题板未完成 —— 审核者需完成问题板后，才能最终评审"
                  : `问题板还有 ${boardPending} 条 finding 待你逐条确认真实/误报`)
                : "待人工评审 —— 请确认产出后「通过」或「驳回」"}
          </span>
          {task.issue_board_enabled && (
            <button className="small" onClick={() => selectTab("findings")}>
              打开问题板
            </button>
          )}
          <button className="primary"
            disabled={busy || !boardReady}
            title={!boardReady ? "请先完成问题板并逐条确认所有 finding" : undefined}
            onClick={() => act(() => api.reviewTask(id, true))}>通过</button>
          <button className="danger" onClick={() => act(() => api.reviewTask(id, false))} disabled={busy}>驳回</button>
        </div>
      );
    })()}

    <div className="detail-tabs">
      <button className={`tab ${tab === "chat" ? "active" : ""}`} onClick={() => selectTab("chat")}>
        会话 {timeline.length > 0 && <span className="tab-count">{timeline.length}</span>}
      </button>
      <button className={`tab ${tab === "workflow" ? "active" : ""}`} onClick={() => selectTab("workflow")}>
        工作流 {workflow && <span className="tab-count">{workflow.steps.filter((s) => s.status === "approved").length}/{workflow.steps.length}</span>}
      </button>
      <button className={`tab ${tab === "deliverables" ? "active" : ""}`} onClick={() => selectTab("deliverables")}>
        交付件 {deliverables && deliverables.count > 0 && <span className="tab-count">{deliverables.count}</span>}
      </button>
      {task.issue_board_enabled && (
        <button className={`tab ${tab === "findings" ? "active" : ""}`} onClick={() => selectTab("findings")}>
          问题板
          {findingSummary && findingSummary.pending > 0 && (
            <span className="tab-count tab-count-alert">{findingSummary.pending}</span>
          )}
        </button>
      )}
      <button className={`tab ${tab === "subtasks" ? "active" : ""}`} onClick={() => selectTab("subtasks")}>
        委派/派遣任务 {(children.length) > 0 && (
          <span className="tab-count">{children.length}</span>
        )}
      </button>
      <button className={`tab ${tab === "runtime" ? "active" : ""}`} onClick={() => selectTab("runtime")}>
        角色运行时 {(task.assignees ?? []).length > 0 && <span className="tab-count">{task.assignees.length}</span>}
      </button>
      {panel.collapsed && (
        <button
          type="button"
          className="small"
          style={{ marginLeft: "auto", alignSelf: "center" }}
          onClick={panel.toggle}
        >
          显示任务信息
        </button>
      )}
    </div>
    </div>
  );
}
