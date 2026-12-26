import { lazy, Suspense, useState } from "react";
import { Icon } from "../../../shared/ui/Icon";
import { ErrorNotice } from "../../../shared/ui/ErrorNotice";
import { RoleSessions } from "../../roles-runtime/components/RoleSessions";
import { TaskFindingBoard } from "./TaskFindingBoard";
import { SubtasksPanel } from "./SubtasksPanel";
import { CheckJobsPanel } from "./CheckJobsPanel";
import { GateReviewDrawer } from "./GateReviewDrawer";
import { TaskDetailHeader } from "./taskDetail/TaskDetailHeader";
import { TaskChatPanel } from "./taskDetail/TaskChatPanel";
import { TaskDeliverablesPanel } from "./taskDetail/TaskDeliverablesPanel";
import { TaskEvaluationCard } from "./taskDetail/TaskEvaluationCard";
import { TaskWorkflowPanel } from "./taskDetail/TaskWorkflowPanel";
import { useTaskDetailData } from "../hooks/useTaskDetailData";
import { isTerminalTaskStatus } from "../model/taskRefreshPlan";
import { BackgroundJobBanner } from "./BackgroundJobBanner";
import type { BackgroundJob } from "../../../shared/api/jobs";

const QualityReviews = lazy(() => import("./QualityReviews"));

export function TaskDetail({ id }: { id: string }) {
  const model = useTaskDetailData(id);
  const { gone, error, revisionNotice, task, tab } = model;
  const [cleanupJob, setCleanupJob] = useState<BackgroundJob | null>(null);

  if (gone)
    return (
      <div className="session">
        <p className="error">任务不存在或已被删除。</p>
        {cleanupJob && (
          <BackgroundJobBanner initialJob={cleanupJob} label="后台清理" />
        )}
        <p><a href="/"><Icon name="chevron-left" /> 返回任务大厅</a></p>
      </div>
    );
  // 瞬时故障保留外壳：错误以可重试的提示条展示，成功的下一次加载会清掉它。
  if (!task) {
    return (
      <div className="session task-page">
        <p className="session-back"><a href="/"><Icon name="chevron-left" /> 任务大厅</a></p>
        {error
          ? <ErrorNotice message={error} onRetry={() => { model.setError(null); void model.refresh(); }} />
          : <p className="muted">加载中…</p>}
      </div>
    );
  }

  return (
    <div className="session task-page">
      {error && (
        <ErrorNotice message={error} onRetry={() => { model.setError(null); void model.refresh(); }} />
      )}
      <TaskDetailHeader model={model.headerModel} onCleanupJob={setCleanupJob} />
      {cleanupJob && (
        <BackgroundJobBanner initialJob={cleanupJob} label="后台清理" />
      )}
      {revisionNotice && <p className="error task-inline-error">{revisionNotice}</p>}

      {isTerminalTaskStatus(task.status) && (
        <TaskEvaluationCard taskId={id} roles={model.roles} status={task.status} />
      )}

      <div className={`task-tab-body ${tab === "chat" ? "is-chat" : ""} ${tab === "workflow" ? "is-workflow" : ""} ${tab === "findings" ? "is-findings" : ""} ${tab === "deliverables" ? "is-deliverables" : ""}`}>
      {tab === "reviews" && (
        <Suspense fallback={<p className="muted">正在加载决策与复核…</p>}>
          <QualityReviews key={id} taskId={id} roles={model.roles}
            boardEnabled={Boolean(task.issue_board_enabled)}
            initialReviewId={model.initialRoute.review}
            initialFindingId={model.initialRoute.tab === "reviews" ? model.initialRoute.finding : null}
            terminal={isTerminalTaskStatus(task.status)} />
        </Suspense>
      )}
      {tab === "findings" && task.issue_board_enabled && (
        <TaskFindingBoard
          taskId={id}
          taskVersion={task.updated_at ?? null}
          onChanged={() => { void model.refresh(); }}
          initialFindingId={model.initialRoute.finding}
          onSummary={model.setFindingSummary}
          terminal={isTerminalTaskStatus(task.status)}
        />
      )}
      {tab === "chat" && <TaskChatPanel model={model} />}
      {tab === "workflow" && <TaskWorkflowPanel model={model} />}
      {tab === "deliverables" && (
        <TaskDeliverablesPanel
          taskId={id}
          deliverables={model.deliverables}
          loading={!model.deliverablesLoaded}
          loadError={model.deliverablesError}
          onRefresh={() => { void model.refreshDeliverables(); }}
        />
      )}
      {tab === "subtasks" && (
        <SubtasksPanel
          items={model.children}
          error={model.childrenError}
          onChanged={() => { void model.refreshChildren(); }}
          onRetry={() => { void model.refreshChildren(); }}
        />
      )}
      {tab === "runtime" && (
        <div className="task-runtime-tab">
          <RoleSessions task={task} roles={model.roles} workflow={model.workflowHeader} dispatches={model.dispatches} relatedTaskIds={model.relatedTaskIds} roleStates={model.roleStates} focus={model.runtimeFocus} />
          <CheckJobsPanel taskId={task.id} />
        </div>
      )}
      </div>
      {model.reviewStep && model.workflow && (
        <GateReviewDrawer
          wid={model.workflow.id}
          sid={model.reviewStep.step_id}
          taskId={id}
          onClose={() => model.setReviewStep(null)}
          onDone={(wf) => { model.setWorkflow(wf); model.refreshWorkflow(); }}
        />
      )}
    </div>
  );
}
