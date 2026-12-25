import { SubagentHint } from "./SubagentHint";
import type { Ref } from "react";
import { Icon } from "../../../shared/ui/Icon";
import { TONE_COLOR } from "../../../shared/domain/roleStatus";
import {
  decisionAuthorityLabel, resolveDecisionAuthority,
} from "../../../shared/domain/decisions";
import {
  attentionCycleInline, cycleAttentionTitle, cycleCurrentText,
  displayStepMeta, loopBlockedSummary, loopConcurrencyTitle, loopDisplayMeta,
  loopProgressText, loopReference, loopTitleText, reworkProgressLabel,
  stepStatusTitle, waitingFactTitle,
} from "../model/workflowViewModel";
import { ATTENTION_LABELS } from "../model/workflowDisplay";
import { CYCLE_TERM, LOOP_TERM } from "../model/sliceModel";
import {
  remediationInlineOf, remediationTitleOf,
} from "./RemediationStatus";
import {
  CHIP_H, CHIP_W, NODE_W, PAD_X,
  fitNodeTitle, nodeHeight, nodeTitleClass,
  type DelegationChip, type VisualNode, type WorkflowGraphEdge,
} from "../model/workflowGraphModel";
import type { ReworkEdgeGeometry } from "../model/workflowGraphLayout";

export function WorkflowGraphCanvas({
  wrapRef, scale, width, height, visualNodes, positions, edges, rejectEdges,
  chips, delegEdges, laneTop, selected, setSelected, suspendedStepIds,
  roleName,
}: {
  wrapRef: Ref<HTMLDivElement>;
  scale: number;
  width: number;
  height: number;
  visualNodes: VisualNode[];
  positions: Map<string, { x: number; y: number }>;
  edges: WorkflowGraphEdge[];
  rejectEdges: ReworkEdgeGeometry[];
  chips: DelegationChip[];
  delegEdges: { x1: number; y1: number; x2: number; y2: number }[];
  laneTop: number;
  selected: string | null;
  setSelected: (updater: string | null | ((prev: string | null) => string | null)) => void;
  suspendedStepIds?: Set<string>;
  roleName: (slug: string) => string;
}) {
  return (
    <div className="wf-graph-scroll" ref={wrapRef}>
      <div style={{ width: Math.ceil(width * scale), height: Math.ceil(height * scale), position: "relative" }}>
        <div className="wf-graph" style={{ width, height, transform: `scale(${scale})`, transformOrigin: "top left" }}>
          <svg width={width} height={height} className="wf-edges">
            <defs>
              <marker id="wf-arrow" viewBox="0 0 10 10" refX="9" refY="5"
                markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="var(--graph-edge, #3a435c)" />
              </marker>
              <marker id="wf-arrow-rework" viewBox="0 0 10 10" refX="9" refY="5"
                markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="#fb923c" />
              </marker>
            </defs>
            {edges.map((e, i) => {
              const bend = Math.max(36, (e.x2 - e.x1) * 0.45);
              return (
                <path key={i}
                  d={`M ${e.x1} ${e.y1} C ${e.x1 + bend} ${e.y1}, ${e.x2 - bend} ${e.y2}, ${e.x2} ${e.y2}`}
                  fill="none" stroke="var(--graph-edge, #3a435c)" strokeWidth="1.5" markerEnd="url(#wf-arrow)" />
              );
            })}
            {rejectEdges.map((e, i) => (
              <path key={`rework-${i}`}
                d={`M ${e.x1} ${e.y1} C ${e.x1} ${e.y1 - e.lift}, ${e.x2} ${e.y2 - e.lift}, ${e.x2} ${e.y2}`}
                fill="none" stroke="#fb923c" strokeWidth="1.4" strokeDasharray="6 4"
                markerEnd="url(#wf-arrow-rework)" opacity="0.8" />
            ))}
            {chips.length > 0 && (
              <g className="wf-deleg-layer">
                <line x1={PAD_X} y1={laneTop - 12} x2={width - PAD_X} y2={laneTop - 12}
                  stroke="var(--ink-line-strong)" strokeDasharray="2 6" />
                {delegEdges.map((e, i) => (
                  <g key={`deleg-edge-${i}`}>
                    <path
                      d={`M ${e.x1} ${e.y1} C ${e.x1} ${e.y1 + 18}, ${e.x2} ${e.y2 - 26}, ${e.x2} ${e.y2}`}
                      fill="none" stroke="var(--text-on-ink-faint)" strokeWidth="1.2"
                      strokeDasharray="4 4" opacity="0.75" />
                    <circle cx={e.x2} cy={e.y2} r="2.5" fill="var(--text-on-ink-faint)" />
                  </g>
                ))}
                <text x={PAD_X} y={laneTop + 12} className="wf-deleg-lane-title">
                  运行期委派子任务 · {chips.length}
                </text>
              </g>
            )}
          </svg>

          {visualNodes.map((node) => {
            const p = positions.get(node.id);
            if (!p) return null;
            if (node.kind === "loop") {
              const loop = node.loop;
              const currentCycle = loop.current_cycle;
              const attentionCycles = loop.attention_cycles ?? [];
              const attentionCount = loop.attention_cycle_count
                ?? attentionCycles.length;
              const kindLabel = loop.kind_label;
              const meta = loopDisplayMeta(loop, suspendedStepIds);
              const waitTitle = waitingFactTitle(loop)
                ?? waitingFactTitle(currentCycle);
              const pct = Math.min(100, Math.round(
                100 * loop.done_steps / Math.max(1, loop.total_steps),
              ));
              const title = loopTitleText(loop, loopReference(loop));
              const loopRef = loopReference(loop);
              const progressText = loopProgressText(loop);
              const allDone = loop.total_cycles > 0
                && loop.done_cycles >= loop.total_cycles;
              const current = currentCycle && !allDone
                ? cycleCurrentText(currentCycle, {
                  phase: loop.current_phase,
                  progress: loop.current_progress,
                })
                : allDone ? "全部完成" : "等待调度";
              const pendingNote = loop.pending_decision_count > 0
                ? ` · 待决策 ${loop.pending_decision_count}` : "";
              const blocked = loopBlockedSummary(loop);
              const currentKind = currentCycle?.attention_kind ?? null;
              const reworkNote = currentKind === "rework"
                ? ` · ${reworkProgressLabel(currentCycle?.rework_round)}`
                : (!currentKind && loop.rework_in_progress_count > 0)
                  ? ` · ${reworkProgressLabel(loop.rework_round)}`
                  : "";
              const attentionTitle = attentionCycles
                .map((cycle) => cycleAttentionTitle(cycle))
                .join("\n");
              // Full retry timestamps stay in the tooltip and detail panel.
              const attentionItems = attentionCycles.slice(0, 2).map((cycle) =>
                attentionCycleInline({ ...cycle, next_retry_at: null },
                  attentionCount > 1 ? null : currentCycle));
              const blockedLabels = blocked && [...new Set(blocked.presentations.map(
                (entry) => entry.reason === "retry_backoff" ? ATTENTION_LABELS.retrying : entry.label,
              ))];
              const remaining = attentionCount - attentionItems.length;
              const attentionNote = attentionCount > 0
                ? ` · 关注${CYCLE_TERM} ${attentionCount}` : "";
              const remediationLabel = remediationInlineOf(loop.remediations);
              const remediationTitle = remediationTitleOf(loop.remediations);
              const remediationNote = remediationLabel
                ? ` · ${remediationLabel}` : "";
              return (
                <button
                  key={node.id}
                  className={`wf-node wf-loop-node ${selected === node.id ? "selected" : ""}`}
                  style={{ left: p.x, top: p.y, width: NODE_W, height: nodeHeight(node),
                    borderColor: meta.color, background: `var(--graph-node, ${meta.bg})` }}
                  onClick={() => setSelected(selected === node.id ? null : node.id)}
                  aria-label={`${title} · ${meta.label} · ${progressText}${loop.subagent_count ? " · 含子代理提示" : ""}${remediationNote}`}
                  title={`${LOOP_TERM} ${loopRef} · ${title}${kindLabel ? ` · ${kindLabel}` : ""} · ${meta.label} · ${progressText}${pendingNote}${reworkNote}${remediationNote}${attentionNote}${blocked ? ` · ${blocked.label}` : ""}${waitTitle ? ` · ${waitTitle}` : ""}${remediationTitle ? `\n${remediationTitle}` : ""}${attentionTitle ? `\n${attentionTitle}` : ""}${blocked ? `\n${blocked.tooltip}` : ""}`}
                >
                  <span className="wf-node-top">
                    <span className="wf-node-id mono" title={`${LOOP_TERM} ${loopRef}`}>
                      <Icon name="refresh" size={12} /> {loopRef}
                    </span>
                    {kindLabel && (
                      <span className="wf-node-kind" title={`循环类型：${kindLabel}`}>
                        {kindLabel}
                      </span>
                    )}
                    <span
                      className={`wf-node-concurrency is-${loop.concurrency}`}
                      title={loopConcurrencyTitle(loop)}
                    >{loop.concurrency_label}</span>
                    <span className="wf-node-status" data-wait={meta.marker} style={meta.marker ? undefined : { color: `var(--graph-label, ${meta.color})` }}
                      title={meta.title ?? waitTitle}>{meta.label}</span>
                  </span>
                  <span className="wf-node-title wf-loop-title" title={title}>
                    {title}
                  </span>
                  <span className="wf-node-role wf-loop-meta"
                    title={`${progressText}${pendingNote}${reworkNote}${remediationNote}`}>
                    {loop.subagent_count > 0 && <SubagentHint count={loop.subagent_count} />}
                    {progressText}{pendingNote}{reworkNote}{remediationNote}
                  </span>
                  {attentionItems.map((text, i) => (
                    <span className="wf-loop-focus" key={attentionCycles[i].cycle_key}
                      title={cycleAttentionTitle(attentionCycles[i])}>
                      <span className="wf-node-role wf-loop-attention">
                        {i ? "" : "关注："}{text}
                      </span>
                      {i === attentionItems.length - 1 && remaining > 0 && (
                        <strong title={attentionTitle}>+{remaining}</strong>
                      )}
                    </span>
                  ))}
                  {blocked && (
                    <span className="wf-node-role wf-loop-blocked"
                      title={blocked.tooltip}>
                      {blockedLabels?.join("、")}
                    </span>
                  )}
                  {!attentionCycles.length && (
                    <span className="wf-node-role wf-loop-current"
                      title={current}>{current}</span>
                  )}
                  <span className="wf-loop-progress" title={progressText}>
                    <i style={{ width: `${pct}%`, background: meta.color }} />
                  </span>
                </button>
              );
            }
            const slice = node.slice;
            const s = slice.step;
            const stepId = slice.step_id;
            const title = slice.title ?? s?.title ?? stepId;
            const roleSlug = slice.role_slug ?? s?.role_slug ?? "";
            const meta = displayStepMeta(slice, suspendedStepIds);
            const statusTitle = stepStatusTitle(slice, suspendedStepIds);
            const remediationLabel = remediationInlineOf(slice.remediations);
            const remediationTitle = remediationTitleOf(slice.remediations);
            const nodeTags = [
              s?.gate ? "审核门" : "",
              s?.kind === "decision"
                ? (() => {
                  const authority = resolveDecisionAuthority(s);
                  return authority === "ai" ? "决策" : decisionAuthorityLabel(authority);
                })()
                : "",
              s?.evidence_required ? "证据" : "",
              s?.kind === "plan_slices" ? `${LOOP_TERM}计划` : "",
            ].filter(Boolean);
            return (
              <button
                key={node.id}
                className={`wf-node ${selected === node.id ? "selected" : ""}`}
                style={{ left: p.x, top: p.y, width: NODE_W, height: nodeHeight(node),
                  borderColor: meta.color, background: `var(--graph-node, ${meta.bg})` }}
                onClick={() => setSelected(selected === node.id ? null : node.id)}
                aria-label={`${stepId} ${title} · ${meta.label}${slice.subagent_hint ? " · 规划可用子代理" : ""}${remediationLabel ? ` · ${remediationLabel}` : ""}`}
                title={`${stepId} ${title} · ${statusTitle ?? meta.label}${s?.gate ? " · 审核门" : ""}${s?.kind === "decision" ? " · 决策" : ""}${s?.kind === "external" ? " · 旁路验证" : ""}${remediationTitle ? `\n${remediationTitle}` : ""}`}
              >
                <span className="wf-node-top">
                  <span className="wf-node-id mono">{stepId}</span>
                  {nodeTags.length > 0 && (
                    <span className="wf-node-tags" title={nodeTags.join(" · ")}>
                      {nodeTags.join(" · ")}
                    </span>
                  )}
                  <span className="wf-node-status" data-wait={meta.marker} style={meta.marker ? undefined : { color: `var(--graph-label, ${meta.color})` }}
                    title={stepStatusTitle(slice, suspendedStepIds)}>{meta.label}</span>
                </span>
                <span className={`wf-node-title ${nodeTitleClass(title)}`} title={title}>
                  {fitNodeTitle(title)}
                </span>
                <span className="wf-node-role" title={roleName(roleSlug)}>
                  {slice.subagent_hint && <SubagentHint />}
                  {roleName(roleSlug)}
                </span>
                {meta.capacity && !remediationLabel && (
                  <span className="wf-node-role wf-wait-capacity" title={meta.title}>{meta.capacity}</span>
                )}
                {remediationLabel && (
                  <span className="wf-node-role wf-slice-remediation"
                    title={remediationTitle}>
                    {remediationLabel}
                  </span>
                )}
              </button>
            );
          })}
          {chips.map((chip) => {
            const child = chip.child;
            const unlinked = chip.parentVisualId === null;
            const assignee = child.assignee ? roleName(child.assignee) : "未指派";
            // 有 parent_step_id 但当前执行里没有该步骤：来自旧执行，不是没有父步骤。
            const parentNote = !unlinked ? ""
              : child.parent_step_id
                ? `父步骤 ${child.parent_step_id}（旧执行）`
                : "未关联父步骤";
            const meta = `${parentNote ? `${parentNote} · ` : ""}${assignee} · ${chip.stateLabel}`;
            return (
              <a
                key={child.task_id}
                className={`wf-deleg-chip ${unlinked ? "is-unlinked" : ""}`}
                href={`/tasks/${child.task_id}`}
                style={{
                  left: chip.x, top: chip.y, width: CHIP_W, height: CHIP_H,
                  borderColor: TONE_COLOR[chip.tone],
                }}
                title={`${child.title} · ${meta}`}
                aria-label={`委派子任务：${child.title}，${meta}`}
              >
                <span className="wf-deleg-icon" style={{ color: TONE_COLOR[chip.tone] }}>
                  <Icon name="network" size={13} />
                </span>
                <span className="wf-deleg-main">
                  <span className="wf-deleg-title">{child.title}</span>
                  <span className="wf-deleg-meta">{meta}</span>
                </span>
              </a>
            );
          })}
        </div>
      </div>
    </div>
  );
}
