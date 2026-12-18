import { useState } from "react";
import {
  cycleAttentionDetail,
  cycleAttentionMeta,
  cycleAttentionTitle,
  type WorkflowViewModelCycle,
} from "../model/workflowViewModel";

export const ATTENTION_CYCLE_LIMIT = 3;

/**
 * #497: all attention Cycles (failed / retrying / Lane queued / rework /
 * active) as readable chips. When there are more than ``limit`` cycles the
 * remaining count stays visible and an explicit toggle expands/collapses it.
 */
export function CycleAttentionList({
  cycles,
  limit = ATTENTION_CYCLE_LIMIT,
  selectedKey = null,
  onSelect,
  className = "",
}: {
  cycles: ReadonlyArray<WorkflowViewModelCycle>;
  limit?: number;
  selectedKey?: string | null;
  onSelect?: (cycle: WorkflowViewModelCycle) => void;
  className?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  if (!cycles || cycles.length === 0) return null;
  const shown = expanded || cycles.length <= limit
    ? cycles
    : cycles.slice(0, limit);
  const remaining = Math.max(0, cycles.length - limit);
  return (
    <div className={`wf-attention-list ${className}`.trim()}>
      {shown.map((cycle, index) => {
        const meta = cycleAttentionMeta(cycle);
        const title = cycleAttentionTitle(cycle);
        const detail = cycleAttentionDetail(cycle);
        const suffix = detail.startsWith(meta.label)
          ? detail.slice(meta.label.length).replace(/^ · /, "")
          : detail;
        const body = (
          <>
            <i className="wf-slice-dot" style={{ background: meta.color }} />
            <span className="wf-attention-name">
              {cycle.title ?? cycle.cycle_key}
            </span>
            <span className="wf-attention-state" style={{ color: meta.color }}>
              {meta.label}
            </span>
            {suffix && (
              <span className="wf-attention-detail">{suffix}</span>
            )}
          </>
        );
        const chipKey = `${cycle.cycle_key}-${index}`;
        if (onSelect) {
          return (
            <button
              key={chipKey}
              type="button"
              className={`wf-attention-chip ${selectedKey === cycle.cycle_key ? "active" : ""}`}
              data-cycle-key={cycle.cycle_key}
              title={title}
              aria-pressed={selectedKey === cycle.cycle_key}
              onClick={() => onSelect(cycle)}
            >
              {body}
            </button>
          );
        }
        return (
          <span key={chipKey} className="wf-attention-chip" title={title}>
            {body}
          </span>
        );
      })}
      {remaining > 0 && (
        <button
          type="button"
          className="small wf-attention-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          {expanded ? "收起" : `还有 ${remaining} 个`}
        </button>
      )}
    </div>
  );
}
