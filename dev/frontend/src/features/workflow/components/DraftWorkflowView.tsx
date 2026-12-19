import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { EvidenceCoverageMatrixSection } from "./EvidenceCoverageMatrixSection";
import type { EvidenceCoverageMatrix } from "../../../shared/domain/evidenceCoverage";
import { Icon } from "../../../shared/ui/Icon";
import {
  draftStepViews,
  draftSummaryNote,
  isTemplateDraftTree,
  meepleBindingRows,
  type DraftLoopView,
  type DraftStepView,
} from "../../templates/model/draftView";
import {
  NODE_H, NODE_W, fitNodeTitle, nodeTitleClass,
} from "../model/workflowGraphModel";
import { draftStepKindLabel, layoutDraftGraph } from "../model/draftGraphModel";

function loopSource(loop: DraftLoopView): string {
  const source = loop.cycles;
  if (source.kind === "from_step") return `切片来自 ${source.stepId}`;
  if (source.kind === "literal") return `${source.specs.length} 个预置迭代`;
  if (source.kind === "artifact") return "legacy artifact";
  return "运行期切片";
}

function StepDetail({ step, onClose }: { step: DraftStepView; onClose: () => void }) {
  const kindLabel = draftStepKindLabel(step.kind);
  return (
    <div className="draft-node-detail card">
      <div className="draft-detail-head">
        <strong>{step.id} · {step.title}</strong>
        <span className="muted">
          {step.assignment}{kindLabel ? ` · ${kindLabel}` : ""}
        </span>
        <button type="button" className="small" onClick={onClose}>收起</button>
      </div>
      {step.dependsOn.length > 0 && (
        <div className="muted">依赖：{step.dependsOn.join("、")}</div>
      )}
      {step.entry.length > 0 && (
        <div className="draft-detail-line">
          <span className="draft-detail-label">入口</span>
          {step.entry.join("；")}
        </div>
      )}
      {step.acceptance.length > 0 && (
        <div className="draft-detail-line">
          <span className="draft-detail-label">验收</span>
          {step.acceptance.join("；")}
        </div>
      )}
      {step.loop && (
        <div className="draft-loop-detail">
          <div className="muted">{step.loop.cycles.label} · {step.loop.cycles.note}</div>
          {step.loop.entry.length > 0 && (
            <div className="draft-detail-line">
              <span className="draft-detail-label">循环入口</span>
              {step.loop.entry.join("；")}
            </div>
          )}
          {step.loop.acceptance.length > 0 && (
            <div className="draft-detail-line">
              <span className="draft-detail-label">循环验收</span>
              {step.loop.acceptance.join("；")}
            </div>
          )}
          {step.loop.body.length > 0 && (
            <>
              <div className="draft-loop-flow">
                {step.loop.body.map((item, index) => (
                  <Fragment key={item.id}>
                    {index > 0 && <span className="draft-flow-arrow">→</span>}
                    <span
                      className="draft-flow-chip"
                      title={`${item.id} · ${item.title} · ${item.assignment}`}
                    >
                      <strong>{item.id}</strong> {item.title}
                      <span className="muted"> · {item.assignment}</span>
                    </span>
                  </Fragment>
                ))}
              </div>
              <div className="draft-logical-details">
                {step.loop.body.map((item) => (
                  <div key={item.id} className="draft-logical-detail">
                    <div>
                      <strong>{item.id}</strong> · {item.title}
                      <span className="muted">
                        {" "}· {item.assignment}
                        {item.dependsOn.length > 0
                          ? ` · 依赖 ${item.dependsOn.join("、")}` : ""}
                      </span>
                    </div>
                    {item.entry.length > 0 && (
                      <div className="muted">入口：{item.entry.join("；")}</div>
                    )}
                    {item.acceptance.length > 0 && (
                      <div className="muted">验收：{item.acceptance.join("；")}</div>
                    )}
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}

/** 待审 workflow 草案的只读视图：任务审批页和模板工作台共用（图形模式）。 */
export function DraftWorkflowView({
  tree, matrix,
}: {
  tree: unknown;
  matrix?: EvidenceCoverageMatrix | null;
}) {
  const steps = useMemo(() => draftStepViews(tree), [tree]);
  const note = useMemo(() => draftSummaryNote(tree), [tree]);
  const templateMode = useMemo(() => isTemplateDraftTree(tree), [tree]);
  const meepleRows = useMemo(() => meepleBindingRows(tree), [tree]);
  const layout = useMemo(() => layoutDraftGraph(steps), [steps]);
  const [selected, setSelected] = useState<string | null>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const [fitScale, setFitScale] = useState(1);
  const [zoom, setZoom] = useState<number | null>(null);
  const scale = zoom ?? fitScale;

  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const update = () => {
      const availableH = Math.max(1, el.clientHeight - 8);
      const availableW = Math.max(1, el.clientWidth - 8);
      const next = Math.min(availableH / layout.height, availableW / layout.width);
      setFitScale(Math.max(0.55, Math.min(1.25, next)));
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [layout.height, layout.width]);

  const selectedStep = steps.find((step) => step.id === selected) ?? null;
  if (steps.length === 0) {
    const hasMeeple = templateMode && meepleRows.length > 0;
    if (!matrix && !hasMeeple) return null;
    return (
      <div className="draft-workflow-view">
        {matrix && <EvidenceCoverageMatrixSection matrix={matrix} />}
        {hasMeeple && (
          <>
            <div className="draft-meeple-binding" data-testid="draft-meeple-binding">
              {meepleRows.map((row) => (
                <span key={row.meepleKey} className="draft-binding-chip">
                  <code>{row.meepleKey}</code> → <strong>{row.roleSlug || "未绑定"}</strong>
                </span>
              ))}
            </div>
            <div className="muted">该 Template 还没有声明步骤。</div>
          </>
        )}
      </div>
    );
  }

  return (
    <div className="draft-workflow-view">
      {note && <div className="muted" style={{ margin: "4px 0" }}>{note}</div>}
      {matrix && <EvidenceCoverageMatrixSection matrix={matrix} />}
      {templateMode && meepleRows.length > 0 && (
        <div
          className="draft-meeple-binding"
          data-testid="draft-meeple-binding"
          style={{ margin: "4px 0 8px" }}
        >
          <span className="draft-meeple-head muted">Meeple → Role</span>
          {meepleRows.map((row) => (
            <span
              key={row.meepleKey}
              className="draft-binding-chip"
              title={row.label}
            >
              <code>{row.meepleKey}</code> → <strong>{row.roleSlug || "未绑定"}</strong>
            </span>
          ))}
        </div>
      )}
      <div className="wf-graph-wrap draft-graph-wrap">
        <div className="wf-legend draft-graph-legend">
          <span className="muted">
            {steps.length} 个顶层步骤 · 同一列可并行 · 箭头向右为依赖 · 点击节点查看准则与循环细节
          </span>
          <span className="wf-zoom">
            <button type="button" className="small" title="缩小"
              onClick={() => setZoom(Math.max(0.3, scale - 0.15))}>
              <Icon name="minus" />
            </button>
            <span className="muted">{Math.round(scale * 100)}%</span>
            <button type="button" className="small" title="放大"
              onClick={() => setZoom(Math.min(1.6, scale + 0.15))}>
              <Icon name="plus" />
            </button>
            <button type="button" className="small" title="按容器适配"
              onClick={() => setZoom(null)}>适应</button>
          </span>
        </div>
        <div className="wf-graph-scroll draft-graph-scroll" ref={wrapRef}>
          <div style={{
            width: Math.ceil(layout.width * scale),
            height: Math.ceil(layout.height * scale),
            position: "relative",
          }}>
            <div
              className="wf-graph draft-graph"
              style={{
                width: layout.width,
                height: layout.height,
                transform: `scale(${scale})`,
                transformOrigin: "top left",
              }}
            >
              <svg width={layout.width} height={layout.height} className="wf-edges">
                <defs>
                  <marker id="draft-wf-arrow" viewBox="0 0 10 10" refX="9" refY="5"
                    markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                    <path d="M 0 0 L 10 5 L 0 10 z" fill="#3a435c" />
                  </marker>
                </defs>
                {layout.edges.map((edge, index) => {
                  const bend = Math.max(36, (edge.x2 - edge.x1) * 0.45);
                  return (
                    <path
                      key={index}
                      d={`M ${edge.x1} ${edge.y1} C ${edge.x1 + bend} ${edge.y1}, ${edge.x2 - bend} ${edge.y2}, ${edge.x2} ${edge.y2}`}
                      fill="none"
                      stroke="#3a435c"
                      strokeWidth="1.5"
                      markerEnd="url(#draft-wf-arrow)"
                    />
                  );
                })}
              </svg>
              {layout.nodes.map(({ step, x, y }) => {
                const kindLabel = draftStepKindLabel(step.kind);
                const kindClass = step.loop
                  ? "is-loop"
                  : step.kind === "decision"
                    ? "is-decision"
                    : kindLabel ? "is-plan" : "is-task";
                const isSelected = selected === step.id;
                return (
                  <button
                    key={step.id}
                    type="button"
                    className={`wf-node draft-node ${kindClass} ${isSelected ? "selected" : ""}`}
                    style={{ left: x, top: y, width: NODE_W, height: NODE_H }}
                    onClick={() => setSelected(isSelected ? null : step.id)}
                    title={`${step.id} · ${step.title} · ${step.assignment}${step.loop ? ` · ${step.loop.body.length} 个逻辑步骤` : ""}`}
                  >
                    <span className="wf-node-top">
                      <span className="wf-node-id mono">{step.id}</span>
                      {kindLabel && (
                        <span className="wf-node-kind">{kindLabel}</span>
                      )}
                    </span>
                    <span className={`wf-node-title ${nodeTitleClass(step.title)}`}>
                      {fitNodeTitle(step.title)}
                    </span>
                    <span className="wf-node-role" title={step.assignment}>
                      {step.assignment}
                    </span>
                    {step.loop && (
                      <span className="wf-node-role draft-loop-meta">
                        {step.loop.body.length} 个逻辑步骤 · {loopSource(step.loop)}
                      </span>
                    )}
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </div>
      {selectedStep && (
        <StepDetail step={selectedStep} onClose={() => setSelected(null)} />
      )}
    </div>
  );
}
