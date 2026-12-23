import { memo } from "react";
import { api } from "../../../../app/api";
import {
  awaitingHumanActionHref,
  awaitingHumanBadge,
  isDerivedWaiting,
} from "../../model/awaitingHuman";
import { Icon } from "../../../../shared/ui/Icon";
import { TaskHeader } from "../TaskHeader";
import { confirmDialog } from "../../../../shared/ui/dialogs";
import { promptReviewFeedback } from "../../model/reviewFeedback";
import { TASK_TAB_LABELS, visibleTaskTabs } from "../../../../shared/domain/taskTab";
import { taskReviewReadiness } from "../../model/issueBoard";
import { taskTabBadges } from "../../model/taskDetailSelectors";
import type { BackgroundJob } from "../../../../shared/api/jobs";
import type { TaskDetailHeaderModel } from "../../model/taskDetailModels";

function TaskDetailHeaderImpl({
  model,
  onCleanupJob,
}: {
  model: TaskDetailHeaderModel;
  onCleanupJob?: (job: BackgroundJob) => void;
}) {
  const task = model.task;
  if (!task) return null;
  // Same derived state as the lobby card/header (#287).
  const derived = isDerivedWaiting(task);
  const {
    id, busy, act, timeline, workflow, findingSummary, children, deliverables, panel, tab,
    selectTab, setError, setBusy,
  } = model;
  const badges = taskTabBadges({
    timelineLength: timeline.length,
    workflow,
    deliverables,
    findingSummary,
    childrenCount: children.length,
    assigneeCount: (task.assignees ?? []).length,
  });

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
        <a className="small button-like" href={`/tasks/${id}/dossier`}
          title="打开执行档案（只读快照与导出）">
          <Icon name="file-text" size={14} /> 执行档案
        </a>
        {task.status === "done" && <span className="muted small">已完成</span>}
        {task.status === "closed" && (
          <button className="small" disabled={busy}
            onClick={() => act(() => api.reopenTask(id))}>重新打开</button>
        )}
        {(task.status === "done" || task.status === "closed") && (
          task.archived_at ? (
            <button className="small" disabled={busy}
              onClick={() => act(() => api.unarchiveTask(id))}>取消归档</button>
          ) : (
            <button className="small" disabled={busy}
              onClick={() => act(() => api.archiveTask(id))}>归档任务</button>
          )
        )}
        {task.status === "in_progress" && workflow?.status !== "running" && (
          <button className="small primary" disabled={busy}
            onClick={() => act(() => api.submitTask(id))}>
            {task.assignees?.length > 0 ? "人工收口并提交评审" : "提交评审"}
          </button>
        )}
        <details className="task-more" key={id}
          onPointerDown={e => {
            if (e.target instanceof HTMLButtonElement) e.target.focus();
          }}
          onBlur={e => {
            if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false;
          }}
          onKeyDown={e => {
            if (e.key === "Escape") {
              e.currentTarget.open = false;
              e.currentTarget.querySelector("summary")?.focus();
            }
          }}>
          <summary>更多操作</summary>
          <div onClick={e => {
            if (e.target instanceof HTMLButtonElement) e.currentTarget.closest("details")!.open = false;
          }}>
            {task.status === "in_progress" && (
              <>
                <button className="small" title="放弃当前认领，任务退回待启动"
                  disabled={busy}
                  onClick={() => act(() => api.unclaimTask(id))}>放弃认领</button>
                {workflow?.status === "running" && (
                  <button className="small danger" disabled={busy}
                    onClick={() => act(async () => {
                      const ok = await confirmDialog({
                        title: "终止当前工作流并提交评审？",
                        message: "当前工作流仍在执行。提交评审会先终止它，正在执行的步骤和运行会被放弃。",
                        confirmLabel: "终止并提交",
                        danger: true,
                      });
                      if (ok) await api.submitTask(id, { force_terminate_workflow: true });
                    })}>
                    终止工作流并提交评审
                  </button>
                )}
              </>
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
                  const job = await api.deleteTask(id, true);
                  if (job?.id && onCleanupJob) {
                    onCleanupJob(job);
                    setBusy(false);
                  } else {
                    window.location.href = "/";
                  }
                } catch (e) {
                  setError(String(e));
                  setBusy(false);
                }
              }}
            >删除任务</button>
          </div>
        </details>
      </div>
    </div>

    {/* 头部 */}
    <TaskHeader task={task} />

    {/* 派生「待人工确认」横幅：工作流仍在运行，只提供去确认，无通过/驳回。 */}
    {derived && (
      <div className="review-banner awaiting-human-banner">
        <span className="review-banner-text">
          <Icon name="clock" />
          {awaitingHumanBadge(task.awaiting_human_reason)}
          {" —— 工作流仍在运行，请先处理对应的人工确认项"}
        </span>
        <a className="small button-like" href={awaitingHumanActionHref(task)}
          title="打开待处理项">去确认</a>
      </div>
    )}

    {/* 待任务评审横幅（HITL 醒目提示） */}
    {task.status === "in_review" && (() => {
      // 与后端最终评审门控对齐：空板自动放行、H6 低风险不阻断、
      // reviewer/gating 未就绪才阻断；摘要加载失败时不锁死按钮。
      const readiness = taskReviewReadiness(task, findingSummary);
      return (
        <div className="review-banner">
          <span className="review-banner-text">
            <Icon name="alert" />
            {readiness.message
              ?? (readiness.note
                ? `待任务评审 —— ${readiness.note}；请确认产出后「通过」或「驳回」`
                : "待任务评审 —— 请确认产出后「通过」或「驳回」")}
          </span>
          {readiness.canOpenBoard && (
            <button className="small" onClick={() => selectTab("findings")}>
              {readiness.actionLabel ?? "打开问题板"}
            </button>
          )}
          <button className="primary"
            disabled={busy || !readiness.ready}
            title={!readiness.ready
              ? (readiness.message ?? "请先完成问题板或处理阻断级 finding")
              : undefined}
            onClick={() => act(() => api.reviewTask(id, true))}>通过</button>
          <button className="danger" disabled={busy}
            onClick={() => {
              void (async () => {
                const feedback = await promptReviewFeedback();
                if (feedback === null) return;
                void act(() => api.reviewTask(id, false, { feedback }));
              })();
            }}>驳回</button>
        </div>
      );
    })()}

    <div className="detail-tabs">
      {visibleTaskTabs(Boolean(task.issue_board_enabled)).map((tabKey) => {
        const badge = badges[tabKey];
        return (
          <button key={tabKey} className={`tab ${tab === tabKey ? "active" : ""}`}
            onClick={() => selectTab(tabKey)}>
            {TASK_TAB_LABELS[tabKey]}
            {badge && (
              <> <span className={`tab-count${badge.alert ? " tab-count-alert" : ""}`}>
                {badge.text}
              </span></>
            )}
          </button>
        );
      })}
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

/** 面板边界 memo：只有头部真正消费的字段变化时才重渲染。 */
export const TaskDetailHeader = memo(TaskDetailHeaderImpl);
