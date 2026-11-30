import { Icon } from "../components/Icon";
import { RoleSessions } from "./RoleSessions";
import { TaskFindingBoard } from "./TaskFindingBoard";
import { SubtasksPanel } from "../components/SubtasksPanel";
import { CheckJobsPanel } from "../components/CheckJobsPanel";
import { GateReviewDrawer } from "../components/GateReviewDrawer";
import { WorkflowWeightDialog } from "../components/WorkflowWeightDialog";
import { TaskDetailHeader } from "./taskDetail/TaskDetailHeader";
import { TaskChatPanel } from "./taskDetail/TaskChatPanel";
import { TaskDeliverablesPanel } from "./taskDetail/TaskDeliverablesPanel";
import { TaskWorkflowPanel } from "./taskDetail/TaskWorkflowPanel";
import { useTaskDetailData } from "./taskDetail/useTaskDetailData";

export function TaskDetail({ id }: { id: string }) {
  const model = useTaskDetailData(id);
  const { gone, error, task, tab } = model;

  if (gone)
    return (
      <div className="session">
        <p className="error">任务不存在或已被删除。</p>
        <p><a href="/"><Icon name="chevron-left" /> 返回任务大厅</a></p>
      </div>
    );
  // 任务已加载时错误就地显示，避免审批 409 等可恢复错误卸载整个详情页。
  if (error && !task) return <p className="error">{error}</p>;
  if (!task) return <p className="muted">加载中…</p>;

  return (
    <div className="session task-page">
      <TaskDetailHeader model={model} />
      {error && <p className="error task-inline-error">{error}</p>}

      <div className={`task-tab-body ${tab === "chat" ? "is-chat" : ""} ${tab === "workflow" ? "is-workflow" : ""} ${tab === "findings" ? "is-findings" : ""} ${tab === "deliverables" ? "is-deliverables" : ""}`}>
      {tab === "findings" && task.issue_board_enabled && (
        <TaskFindingBoard
          taskId={id}
          onChanged={() => { void model.refresh(); }}
          initialFindingId={model.initialRoute.finding}
        />
      )}
      {tab === "chat" && <TaskChatPanel model={model} />}
      {tab === "workflow" && <TaskWorkflowPanel model={model} />}
      {tab === "deliverables" && (
        <TaskDeliverablesPanel
          taskId={id}
          deliverables={model.deliverables}
          onRefresh={() => { void model.refreshDeliverables(); }}
        />
      )}
      {tab === "subtasks" && (
        <SubtasksPanel items={model.children} onChanged={() => { void model.refreshChildren(); }} />
      )}
      {tab === "runtime" && (
        <div className="task-runtime-tab">
          <RoleSessions task={task} roles={model.roles} workflow={model.workflow} dispatches={model.dispatches} relatedTaskIds={model.relatedTaskIds} roleStates={model.roleStates} focus={model.runtimeFocus} />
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
      {model.showWeight && (
        <WorkflowWeightDialog
          taskId={id}
          current={model.workflow}
          onClose={() => model.setShowWeight(false)}
          onApplied={(wf) => {
            if (wf) model.setWorkflow(wf);
            model.setViewingWorkflow(null);
            model.refreshWorkflow();
          }}
        />
      )}
    </div>
  );
}
