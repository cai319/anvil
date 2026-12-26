import { useEffect, useState } from "react";
import { api, type BoardDraft, type DraftReviewItem } from "../../../app/api";
import { confirmDialog, promptDialog } from "../../../shared/ui/dialogs";
import { WORKFLOW_RESTART_CONFIRMATION, WORKFLOW_RESTART_REASON } from "../../../shared/domain/workflowRestart";
import { DraftWorkflowView } from "../../workflow/components/DraftWorkflowView";
import { draftBlockerText } from "./taskDetail/taskDetailHelpers";
import { DraftParticipants } from "./DraftParticipants";
import { DraftReviewPlan } from "./DraftReviewPlan";

export function focusDraft(id: string) {
  const card = document.getElementById("proposal-" + id);
  card?.focus({ preventScroll: true });
  card?.scrollIntoView?.({ block: "start" });
}

export function DraftApprovalCard({
  draft: d, busy, running, act, refreshDrafts, refreshWorkflow, displayNameFor: name,
}: {
  draft: BoardDraft;
  busy: boolean;
  running: boolean;
  act: (fn: () => Promise<unknown>) => Promise<void>;
  refreshDrafts: () => Promise<unknown>;
  refreshWorkflow: () => Promise<unknown>;
  displayNameFor: (slug: string) => string;
}) {
  const workflow = d.kind === "workflow";
  const [edit, setEdit] = useState<{ revision: string; items: DraftReviewItem[] } | null>(null);
  const plan = workflow ? edit?.items ?? d.tree?.quality_review_plan ?? [] : [];
  const stale = !!edit && edit.revision !== d.draft_revision;
  const invalid = stale || plan.some(item => !item.title.trim() || !item.scope.trim() || !item.owner_role)
    || (plan.length > 0 && !d.draft_revision);
  const change = (items: DraftReviewItem[] | null) =>
    setEdit(items && d.draft_revision ? { revision: d.draft_revision, items } : null);
  const approval = workflow && d.draft_revision ? {
    expected_draft_revision: d.draft_revision,
    quality_review_plan: plan,
  } : undefined;
  useEffect(() => {
    if (new URLSearchParams(window.location.search).get("draft") === d.id) focusDraft(d.id);
  }, [d.id]);

  return (
    <div id={"proposal-" + d.id} tabIndex={-1} className="card" style={{ marginBottom: 8 }}>
      <strong>{d.goal}</strong>
      <div className="muted">
        by {d.created_by}
        {d.tree?.leader && <> · leader：{d.tree.leader}</>}
        {d.tree?.steps?.length
          ? <> · {d.tree.steps.length} 个步骤</>
          : d.tree?.children
            ? <> · {d.tree.children.length} 个子任务</>
            : null}
      </div>
      {workflow && (
        <DraftParticipants draftId={d.id} revision={d.draft_revision}>
          {roles => <DraftReviewPlan draft={d} roles={roles} name={name} busy={busy}
            value={plan} setValue={change} changed={!!edit} stale={stale} />}
        </DraftParticipants>
      )}
      {d.kind === "workflow_revision" && d.tree?.impact && (
        <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
          <strong>{d.tree.impact.classification}</strong>
          {" · "}{d.tree.impact.summary}
          {(d.tree.impact.blocked_by?.length ?? 0) > 0 && (
            <> · 阻塞：{d.tree.impact.blocked_by!
              .map((b) => `${b.step_id || "?"}(${b.status || "?"})`).join("、")}</>
          )}
        </div>
      )}
      <details className="draft-details">
        <summary>
          查看草稿详情
          {d.tree?.steps?.length
            ? `（${d.tree.steps.length} 个步骤）`
            : d.tree?.children?.length
              ? `（${d.tree.children.length} 个子任务）`
              : ""}
        </summary>
        <DraftWorkflowView tree={d.tree} matrix={d.evidence_coverage_matrix} />
        {d.tree?.feedback_rules?.length ? (
          <div className="muted">反馈路径：{d.tree.feedback_rules.join("；")}</div>
        ) : null}
      </details>
      {(d.role_suggestion_blockers?.length ?? 0) > 0 && (
        <div className="inbox-blocker">
          {draftBlockerText(d.role_suggestion_blockers)}
        </div>
      )}
      <div className="card-actions">
        {d.kind === "workflow" && (
          <a className="small button-like" href={`/templates?draft=${encodeURIComponent(d.id)}`}>
            在模板工作台编辑
          </a>
        )}
        <button
          className="primary small"
          disabled={busy || invalid || (d.role_suggestion_blockers?.length ?? 0) > 0}
          title={(d.role_suggestion_blockers?.length ?? 0) > 0
            ? draftBlockerText(d.role_suggestion_blockers) : undefined}
          onClick={() => act(async () => {
            if (d.kind === "workflow_revision") {
              const rerunNote = d.tree?.impact?.classification === "safe_external"
                ? "\n旁路节点完成后，目标步骤会等待其结果再继续或重跑。"
                : "";
              const ok = await confirmDialog({
                title: "应用工作流增量修订？",
                message: `${d.tree?.impact?.summary || ""}\n`
                  + "当前执行会继续，不会终止或从头重跑。"
                  + rerunNote,
                confirmLabel: "应用修订",
              });
              if (!ok) return;
              await api.approveDraft([d.id]);
            } else if (d.kind === "workflow" && running) {
              const ok = await confirmDialog(WORKFLOW_RESTART_CONFIRMATION);
              if (!ok) return;
              const reason = await promptDialog(WORKFLOW_RESTART_REASON);
              if (reason === null) return;
              await api.approveDraft([d.id], {
                ...approval,
                restart_running: true,
                restart_reason: reason.trim() || undefined,
              });
            } else if (approval) {
              await api.approveDraft([d.id], approval);
            } else {
              await api.approveDraft([d.id]);
            }
            await Promise.all([refreshWorkflow(), refreshDrafts()]);
          })}
        >{(d.role_suggestion_blockers?.length ?? 0) > 0 ? "先处理角色建议"
          : d.kind === "workflow_revision" ? "应用修订（不重启）"
            : d.kind === "workflow" ? (plan.length ? "批准工作流及 " + plan.length + " 项安排" : "批准并启动工作流")
              : "批准并落板（步骤按依赖自动启动）"}</button>
      </div>
    </div>
  );
}
