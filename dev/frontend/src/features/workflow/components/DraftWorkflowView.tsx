import { EvidenceCoverageMatrixSection } from "./EvidenceCoverageMatrixSection";
import type { EvidenceCoverageMatrix } from "../../../shared/domain/evidenceCoverage";
import { CYCLE_TERM } from "../model/sliceModel";
import { cyclePhaseOf } from "../model/workflowViewModel";
import {
  draftStepViews,
  draftSummaryNote,
  isTemplateDraftTree,
  meepleBindingRows,
  type DraftLoopView,
} from "../../templates/model/draftView";

function LoopBody({ loop }: { loop: DraftLoopView }) {
  return (
    <div className="draft-loop-body-wrap">
      <div className="muted">
        {loop.cycles.label} · {loop.cycles.note}
      </div>
      {loop.entry.length > 0 && (
        <div className="muted" style={{ margin: "2px 0" }}>
          Loop 级入口：{loop.entry.join("；")}
        </div>
      )}
      {loop.acceptance.length > 0 && (
        <div className="muted" style={{ margin: "2px 0" }}>
          Loop 级验收：{loop.acceptance.join("；")}
        </div>
      )}
      {loop.kind === "refactor" && (
        <div className="muted" style={{ margin: "2px 0" }}>
          重构阶段：expand → migrate → contract
        </div>
      )}
      {loop.body.length > 0 ? (
        <ul className="draft-loop-body" style={{ margin: "3px 0 0", paddingLeft: 16 }}>
          {loop.body.map((step) => (
            <li key={step.id}>
              <strong>{step.id}</strong> · {step.title} · {step.assignment}
              {step.dependsOn.length > 0 && (
                <span className="muted">（依赖 {step.dependsOn.join("、")}）</span>
              )}
              {step.entry.length > 0 && (
                <div className="muted" style={{ margin: "1px 0" }}>
                  入口：{step.entry.join("；")}
                </div>
              )}
              {step.acceptance.length > 0 && (
                <div className="muted" style={{ margin: "1px 0" }}>
                  验收：{step.acceptance.join("；")}
                </div>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <div className="muted" style={{ margin: "2px 0" }}>
          草案未定义该步骤的 loop.body；请以审批时的实际 Logical Step 为准。
        </div>
      )}
      {loop.cycles.kind === "literal" && loop.cycles.specs.length > 0 && (
        <ul className="draft-cycle-specs" style={{ margin: "2px 0 0", paddingLeft: 16 }}>
          {loop.cycles.specs.map((spec) => {
            const phase = cyclePhaseOf(spec.phase);
            const details = [
              spec.delivers.length ? `交付：${spec.delivers.join("；")}` : "",
              spec.acceptance.length ? `验收：${spec.acceptance.join("；")}` : "",
              spec.blockedBy.length ? `阻塞：${spec.blockedBy.join("、")}` : "",
            ].filter(Boolean);
            return (
              <li key={spec.key}>
                {CYCLE_TERM} {spec.title}
                {phase && <span className="muted"> · 阶段 {phase}</span>}
                {details.length > 0 && (
                  <span className="muted"> · {details.join(" · ")}</span>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** 待审 workflow 草案的只读视图：任务审批页和模板工作台共用。 */
export function DraftWorkflowView({
  tree, matrix,
}: {
  tree: unknown;
  matrix?: EvidenceCoverageMatrix | null;
}) {
  const steps = draftStepViews(tree);
  const note = draftSummaryNote(tree);
  const templateMode = isTemplateDraftTree(tree);
  const meepleRows = meepleBindingRows(tree);
  return (
    <div className="draft-workflow-view">
      {note && <div className="muted" style={{ margin: "4px 0" }}>{note}</div>}
      {matrix && <EvidenceCoverageMatrixSection matrix={matrix} />}
      {templateMode && (
        <div className="draft-meeple-binding" data-testid="draft-meeple-binding"
          style={{ margin: "4px 0 8px" }}>
          <div className="muted" style={{ marginBottom: 2 }}>
            模板层 · Meeple → Role 绑定（唯一可写映射；步骤中的角色是只读投影）
          </div>
          {meepleRows.length > 0 ? (
            <ul style={{ margin: 0, paddingLeft: 16 }}>
              {meepleRows.map((row) => (
                <li key={row.meepleKey}>
                  <code>{row.meepleKey}</code> · {row.label} →{" "}
                  <strong>{row.roleSlug || "未绑定"}</strong>
                </li>
              ))}
            </ul>
          ) : (
            <div className="muted">该 Template 还没有声明 Meeple。</div>
          )}
        </div>
      )}
      {steps.length > 0 ? (
        <ul className="draft-step-list">
          {steps.map((step) => {
            const tags = [
              step.kind === "plan_slices" || step.kind === "split_plan" ? "切片计划" : "",
              step.kind === "decision" ? "决策" : "",
              step.dependsOn.length > 0 ? `依赖 ${step.dependsOn.join("、")}` : "",
            ].filter(Boolean);
            const counts = [
              step.entry.length > 0 ? `入口 ${step.entry.length}` : "",
              step.acceptance.length > 0 ? `验收 ${step.acceptance.length}` : "",
              step.loop?.body.length ? `body ${step.loop.body.length}` : "",
            ].filter(Boolean);
            return (
              <li key={step.id}>
                <details className="draft-step">
                  <summary title="展开查看入口准则、验收标准与 loop 细节">
                    <span className="draft-step-head">
                      <span className="draft-step-id mono">{step.id}</span>
                      <span className="draft-step-title">{step.title}</span>
                      <span className="draft-step-role">{step.assignment}</span>
                      {tags.map((tag) => (
                        <span className="draft-step-tag" key={tag}>{tag}</span>
                      ))}
                    </span>
                    <span className="draft-step-counts">
                      {counts.length > 0 ? counts.join(" · ") : "无准则"}
                    </span>
                  </summary>
                  <div className="draft-step-body">
                    {step.entry.length > 0 && (
                      <div className="muted">
                        入口：{step.entry.join("；")}
                      </div>
                    )}
                    {step.acceptance.length > 0 && (
                      <div className="muted">
                        验收：{step.acceptance.join("；")}
                      </div>
                    )}
                    {step.loop && <LoopBody loop={step.loop} />}
                  </div>
                </details>
              </li>
            );
          })}
        </ul>
      ) : null}
    </div>
  );
}
