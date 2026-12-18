import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import type { Role, TaskChild, WorkflowStep } from "../../../app/api";
import {
  STATUS_META,
  cycleDisplayMeta,
  displayStepMeta,
  loopDisplayMeta,
  phaseDisplayMeta,
  waitingFactTitle,
  type WorkflowViewModel,
  type WorkflowViewModelLoop,
  type WorkflowViewModelSlice,
} from "../model/workflowViewModel";
import { CYCLE_TERM, LOOP_TERM, SLICE_TERM } from "../model/sliceModel";
import { TONE_COLOR, type StatusTone } from "../../../shared/domain/roleStatus";
import { childState } from "../../tasks/components/ChildTaskCard";
import { Icon } from "../../../shared/ui/Icon";
import { formatDateTime } from "../../../shared/ui/time";
import { layoutReworkEdges, type ReworkEdgeGeometry } from "../model/workflowGraphLayout";
import {
  decisionAuthorityLabel,
  decisionAuthorityShortLabel,
  resolveDecisionAuthority,
} from "../../../shared/domain/decisions";
import { isFailedSliceStatus } from "../../../shared/domain/transitions";

/**
 * 工作流 DAG 图谱（纯 SVG，无第三方依赖）。
 *
 * 图谱表达 workflow 的逻辑与架构：
 * - 静态步骤按依赖分层；
 * - 运行期每个 cycle 的小闭环折叠成一个「循环」节点，
 *   节点上实时显示当前迭代 / 块 / 完成计数，不展开全部步骤；
 * - 执行期派生的委派子任务画在图形底部的独立泳道：虚线从小块连回
 *   父步骤，无父步骤的收在「未关联」分组。子任务不进入模板。
 */

const NODE_W = 240;
const NODE_H = 112;
const GAP_X = 64;
const GAP_Y = 24;
const PAD_X = 32;
const PAD_TOP = 88;
const PAD_BOTTOM = 32;
const NODE_TITLE_MAX = 56;

/**
 * 运行期委派子任务的图形语言：
 * - 小块（chip）与步骤节点区分：虚线边框、fork 图标、无步骤 ID；
 * - 位置由父步骤决定：虚线从父节点底部派生到 chip；无父步骤的收在
 *   「未关联」分组，只用点线边框，不画派生连线；
 * - 这一层只存在于执行期，不进入工作流模板。
 */
const CHIP_W = 188;
const CHIP_H = 40;
const CHIP_GAP_X = 10;
const CHIP_GAP_Y = 8;
const LANE_GAP = 36;
const LANE_TITLE_H = 22;

const CHILD_TONE: Record<string, StatusTone> = {
  done: "green",
  closed: "gray",
  in_review: "yellow",
  in_progress: "orange",
  todo: "gray",
};

type DelegationChip = {
  child: TaskChild;
  x: number;
  y: number;
  /** 父步骤对应的可视化节点；null = 无父步骤或父步骤不在当前执行里。 */
  parentVisualId: string | null;
  tone: StatusTone;
  stateLabel: string;
};

function fitNodeTitle(title: string): string {
  const chars = Array.from(title);
  return chars.length > NODE_TITLE_MAX
    ? `${chars.slice(0, NODE_TITLE_MAX).join("")}…`
    : title;
}

function nodeTitleClass(title: string): string {
  const length = Array.from(title).length;
  if (length > 46) return "is-compact";
  if (length > 34) return "is-medium";
  return "";
}

type VisualNode =
  | { id: string; kind: "step"; slice: WorkflowViewModelSlice; deps: string[] }
  | { id: string; kind: "loop"; loop: WorkflowViewModelLoop; deps: string[] };

function visualIdMap(viewModel: WorkflowViewModel): Map<string, string> {
  const map = new Map<string, string>();
  for (const loop of viewModel.loops) {
    map.set(loop.loop_id, `loop:${loop.loop_id}`);
  }
  for (const slice of viewModel.slices) {
    if (slice.slice_kind === "loop_header") {
      map.set(slice.step_id, `loop:${slice.loop_id ?? slice.step_id}`);
    } else if (slice.loop_id) {
      map.set(slice.step_id, `loop:${slice.loop_id}`);
    } else {
      map.set(slice.step_id, `step:${slice.step_id}`);
    }
  }
  return map;
}

/** 把 ViewModel 的静态步骤与循环折叠成图谱节点。 */
function buildVisualModel(viewModel: WorkflowViewModel): VisualNode[] {
  const visualIds = visualIdMap(viewModel);
  const visualId = (stepId: string): string => (
    visualIds.get(stepId) ?? `step:${stepId}`
  );

  const nodes: VisualNode[] = [];
  for (const slice of viewModel.standalone) {
    if (slice.slice_kind === "loop_header") continue;
    const id = `step:${slice.step_id}`;
    const deps = [...new Set(
      (slice.step?.depends_on ?? []).map(visualId),
    )].filter((d) => d !== id);
    nodes.push({ id, kind: "step", slice, deps });
  }
  for (const loop of viewModel.loops) {
    nodes.push({
      id: `loop:${loop.loop_id}`,
      kind: "loop",
      loop,
      deps: [...new Set(loop.graph_deps)],
    });
  }
  return nodes;
}

function computeLayers(nodes: VisualNode[]): Map<string, number> {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const layers = new Map<string, number>();
  const visiting = new Set<string>();
  const layerOf = (id: string): number => {
    if (layers.has(id)) return layers.get(id)!;
    if (visiting.has(id)) return 0; // 环保护
    visiting.add(id);
    const deps = (byId.get(id)?.deps ?? []).filter((d) => byId.has(d));
    const value = deps.length ? Math.max(...deps.map((d) => layerOf(d) + 1)) : 0;
    visiting.delete(id);
    layers.set(id, value);
    return value;
  };
  nodes.forEach((n) => layerOf(n.id));
  return layers;
}

export function WorkflowGraph({ viewModel, roles, busy, readOnly = false, suspendedStepIds, childTasks, onOpenReview, onRetry, onOpenRoleContext }: {
  /** 唯一工作流视图模型（图谱只渲染，不做读取/分组/聚合）。 */
  viewModel: WorkflowViewModel;
  roles: Role[];
  /** 运行期子任务（委派/派遣）；图谱只画委派，且不写入模板。 */
  childTasks?: TaskChild[];
  busy: boolean;
  readOnly?: boolean;
  suspendedStepIds?: Set<string>;
  onOpenReview: (step: WorkflowStep) => void;
  onRetry: (step: WorkflowStep) => void;
  onOpenRoleContext?: (role: string, sliceKey: string | null, runId?: string | null) => void;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  const [selectedSliceKey, setSelectedSliceKey] = useState<string | null>(null);
  const visualNodes = useMemo(() => buildVisualModel(viewModel), [viewModel]);
  const parallelLoops = useMemo(
    () => viewModel.loops.filter((loop) => loop.parallel),
    [viewModel],
  );
  const selectedNode = visualNodes.find((n) => n.id === selected) ?? null;
  const selectedSlice = selectedNode?.kind === "step" ? selectedNode.slice : null;
  const selectedStep = selectedSlice?.step ?? null;
  const selectedLoop = selectedNode?.kind === "loop" ? selectedNode.loop : null;
  // 点击循环节点默认展开“当前迭代”；也可以在迭代列表里切换查看任意一个。
  const activeCycle = selectedLoop
    ? (selectedLoop.cycles.find((c) => c.cycle_key === selectedSliceKey)
      ?? selectedLoop.current_cycle
      ?? selectedLoop.cycles[0]
      ?? null)
    : null;
  const activePhases = activeCycle?.phases ?? [];
  const activeSlice = activeCycle?.active_slice ?? null;
  const activeStep = activeSlice?.step ?? null;
  const activeGroupMeta = activeCycle
    ? cycleDisplayMeta(activeCycle, suspendedStepIds)
    : STATUS_META.pending;
  const selectedSliceMeta = selectedSlice
    ? displayStepMeta(selectedSlice, suspendedStepIds)
    : null;
  const wrapRef = useRef<HTMLDivElement>(null);
  const detailRef = useRef<HTMLDivElement>(null);
  const [fitScale, setFitScale] = useState(1);
  const [zoom, setZoom] = useState<number | null>(null);
  const scale = zoom ?? fitScale;

  // 横向布局：层 = 列（从左到右），同层节点纵向并排（可并行）。
  const { positions, edges, rejectEdges, chips, delegEdges, laneTop, width, height } = useMemo(() => {
    const layers = computeLayers(visualNodes);
    const columns: VisualNode[][] = [];
    for (const n of visualNodes) {
      const l = layers.get(n.id) ?? 0;
      (columns[l] ??= []).push(n);
    }
    const columnHeights = columns.map((column) =>
      column.length * NODE_H + Math.max(0, column.length - 1) * GAP_Y);
    const maxColumnHeight = Math.max(NODE_H, ...columnHeights);
    const hasRejectEdge = visualNodes.some((n) =>
      n.kind === "step" && n.slice.step?.kind === "decision"
      && (n.slice.step.on_reject?.length ?? 0) > 0);
    const topPad = hasRejectEdge ? PAD_TOP : PAD_BOTTOM;
    const pos = new Map<string, { x: number; y: number }>();
    columns.forEach((column, li) => {
      column.forEach((n, i) => {
        pos.set(n.id, {
          x: PAD_X + li * (NODE_W + GAP_X),
          y: topPad + i * (NODE_H + GAP_Y),
        });
      });
    });
    const es: { from: string; to: string; x1: number; y1: number; x2: number; y2: number }[] = [];
    for (const node of visualNodes) {
      const p2 = pos.get(node.id);
      if (!p2) continue;
      for (const dep of node.deps) {
        const p1 = pos.get(dep);
        if (!p1) continue;
        es.push({
          from: dep, to: node.id,
          x1: p1.x + NODE_W, y1: p1.y + NODE_H / 2,
          x2: p2.x, y2: p2.y + NODE_H / 2,
        });
      }
    }
    // 静态 decision 步骤的打回回边；动态 decision 已折叠进循环节点，不单独画。
    const stepVisualId = visualIdMap(viewModel);
    const rs: ReworkEdgeGeometry[] = [];
    for (const node of visualNodes) {
      if (node.kind !== "step" || node.slice.step?.kind !== "decision") continue;
      const p2 = pos.get(node.id);
      if (!p2) continue;
      const targets: { x: number; y: number }[] = [];
      for (const target of node.slice.step.on_reject ?? []) {
        const targetId = stepVisualId.get(target) ?? `step:${target}`;
        if (targetId === node.id) continue;
        const p1 = pos.get(targetId);
        if (!p1) continue;
        targets.push(p1);
      }
      rs.push(...layoutReworkEdges(p2, targets, NODE_W));
    }
    // 运行期委派子任务：不进入 DAG 依赖，只在父步骤下方派生一个小块。
    const orderIndex = new Map(visualNodes.map((n, i) => [n.id, i]));
    const byCreated = (a: TaskChild, b: TaskChild) =>
      String(a.created_at ?? "").localeCompare(String(b.created_at ?? ""));
    const anchored: { child: TaskChild; parentId: string }[] = [];
    const unlinked: TaskChild[] = [];
    for (const child of childTasks ?? []) {
      if (child.relation_type !== "delegation") continue;
      const parentId = child.parent_step_id
        ? stepVisualId.get(child.parent_step_id) : undefined;
      if (parentId && pos.has(parentId)) anchored.push({ child, parentId });
      else unlinked.push(child);
    }
    anchored.sort((a, b) => (
      (orderIndex.get(a.parentId) ?? 0) - (orderIndex.get(b.parentId) ?? 0)
      || byCreated(a.child, b.child)));
    unlinked.sort(byCreated);

    // 同一个父步骤的委派横向排成一组；整组找第一条放得下的行。
    const groups: { parentId: string | null; children: TaskChild[] }[] = [];
    for (const item of anchored) {
      const last = groups[groups.length - 1];
      if (last && last.parentId === item.parentId) last.children.push(item.child);
      else groups.push({ parentId: item.parentId, children: [item.child] });
    }
    if (unlinked.length) groups.push({ parentId: null, children: unlinked });

    const laneTop = topPad + maxColumnHeight + LANE_GAP;
    const rowRight: number[] = [];
    const chips: DelegationChip[] = [];
    const delegEdges: { x1: number; y1: number; x2: number; y2: number }[] = [];
    for (const group of groups) {
      const preferredX = group.parentId
        ? Math.max(PAD_X, pos.get(group.parentId)!.x + (NODE_W - CHIP_W) / 2)
        : PAD_X;
      const span = group.children.length * CHIP_W
        + Math.max(0, group.children.length - 1) * CHIP_GAP_X;
      let row = rowRight.findIndex((right) => preferredX >= right + CHIP_GAP_X);
      if (row < 0) {
        row = rowRight.length;
        rowRight.push(preferredX + span);
      } else {
        rowRight[row] = preferredX + span;
      }
      group.children.forEach((child, index) => {
        const x = preferredX + index * (CHIP_W + CHIP_GAP_X);
        const y = laneTop + LANE_TITLE_H + row * (CHIP_H + CHIP_GAP_Y);
        const state = childState(child);
        chips.push({
          child, x, y, parentVisualId: group.parentId,
          tone: CHILD_TONE[state.cls] ?? "gray", stateLabel: state.label,
        });
        if (group.parentId) {
          const p = pos.get(group.parentId)!;
          delegEdges.push({
            x1: p.x + NODE_W / 2, y1: p.y + NODE_H,
            x2: x + CHIP_W / 2, y2: y,
          });
        }
      });
    }
    const laneHeight = chips.length
      ? LANE_TITLE_H + rowRight.length * (CHIP_H + CHIP_GAP_Y) + 4
      : 0;
    const baseHeight = topPad + maxColumnHeight + PAD_BOTTOM;

    return {
      positions: pos, edges: es, rejectEdges: rs,
      chips, delegEdges, laneTop, laneHeight,
      width: PAD_X * 2 + columns.length * NODE_W + Math.max(0, columns.length - 1) * GAP_X,
      height: chips.length ? laneTop + laneHeight + 8 : baseHeight,
    };
  }, [visualNodes, viewModel, childTasks]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    // 横向布局：优先按容器高度适配，但也不超过容器宽度，避免默认视图裁掉
    // 最右侧节点；两侧都装不下时才通过滚轮平移/缩放查看。
    const update = () => {
      const availableH = Math.max(1, el.clientHeight - 8);
      const availableW = Math.max(1, el.clientWidth - 8);
      // 有运行期委派时把泳道算进整体高度：DAG + 子任务一起适配，
      // 不靠内部滚动查看委派。
      const s = Math.min(availableH / height, availableW / width);
      setFitScale(Math.max(0.55, Math.min(1.5, s)));
    };
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, [height, width]);

  // 鼠标纵向滚轮转为图谱横向滚动；触控板横向手势保持原生行为。
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const onWheel = (event: WheelEvent) => {
      if (el.scrollWidth <= el.clientWidth + 1) return;
      if (Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
      const delta = event.deltaMode === 1 ? event.deltaY * 24 : event.deltaY;
      const max = el.scrollWidth - el.clientWidth;
      // 到达左右边界后把滚轮还给页面，避免图谱区域把页面滚动“困住”。
      if ((delta > 0 && el.scrollLeft >= max - 1) || (delta < 0 && el.scrollLeft <= 1)) {
        return;
      }
      event.preventDefault();
      el.scrollLeft = Math.max(0, Math.min(max, el.scrollLeft + delta));
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, []);

  // 点击节点后把详情面板滚入视野，避免“点了没反应”的错觉。
  useEffect(() => {
    if (!selected) return;
    const raf = requestAnimationFrame(() => {
      detailRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    return () => cancelAnimationFrame(raf);
  }, [selected]);

  const roleName = (slug: string) => roles.find((r) => r.slug === slug)?.display_name ?? slug;
  const parallelLayers = useMemo(() => {
    const counts = new Map<number, number>();
    const layers = computeLayers(visualNodes);
    for (const n of layers.values()) counts.set(n, (counts.get(n) ?? 0) + 1);
    return [...counts.entries()].filter(([, n]) => n > 1).map(([l]) => l);
  }, [visualNodes]);

  return (
    <div className="wf-graph-wrap">
      <div className="wf-legend">
        {Object.entries(STATUS_META).map(([k, v]) => (
          <span key={k} className="wf-legend-item">
            <i style={{ background: v.color }} /> {v.label}
          </span>
        ))}
        <span className="wf-legend-item">
          <i style={{ background: "#60a5fa" }} /> <Icon name="refresh" size={12} /> = {LOOP_TERM}（不展开每块）
        </span>
        <span className="wf-legend-item">
          <i style={{ background: "#fb923c" }} /> 虚线 = 决策打回重做
        </span>
        {chips.length > 0 && (
          <span className="wf-legend-item">
            <i className="wf-legend-dash" /> <Icon name="network" size={12} />{" "}
            = 委派子任务（虚线连父步骤）
          </span>
        )}
        <span className="muted">· 同一列 = 可并行；箭头向右 = 依赖；滚轮 = 左右平移</span>
        <span className="wf-zoom">
          {chips.length > 0 && (
            <button className="small" title="滚动到运行期委派子任务"
              onClick={() => wrapRef.current?.scrollTo({
                top: wrapRef.current.scrollHeight, behavior: "smooth",
              })}>
              <Icon name="network" size={12} /> 委派 {chips.length}
            </button>
          )}
          <button className="small" title="缩小" onClick={() => setZoom(Math.max(0.3, scale - 0.15))}><Icon name="minus" /></button>
          <span className="muted">{Math.round(scale * 100)}%</span>
          <button className="small" title="放大" onClick={() => setZoom(Math.min(1.6, scale + 0.15))}><Icon name="plus" /></button>
          <button className="small" title="按容器高度适配（左右滚动查看全图）"
            onClick={() => setZoom(null)}>适应高度</button>
        </span>
      </div>

      <div className="wf-graph-scroll" ref={wrapRef}>
        <div style={{ width: Math.ceil(width * scale), height: Math.ceil(height * scale), position: "relative" }}>
        <div className="wf-graph" style={{ width, height, transform: `scale(${scale})`, transformOrigin: "top left" }}>
          <svg width={width} height={height} className="wf-edges">
            <defs>
              <marker id="wf-arrow" viewBox="0 0 10 10" refX="9" refY="5"
                markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 0 L 10 5 L 0 10 z" fill="#3a435c" />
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
                  fill="none" stroke="#3a435c" strokeWidth="1.5" markerEnd="url(#wf-arrow)" />
              );
            })}
            {rejectEdges.map((e, i) => {
              return (
                <path key={`rework-${i}`}
                  d={`M ${e.x1} ${e.y1} C ${e.x1} ${e.y1 - e.lift}, ${e.x2} ${e.y2 - e.lift}, ${e.x2} ${e.y2}`}
                  fill="none" stroke="#fb923c" strokeWidth="1.4" strokeDasharray="6 4"
                  markerEnd="url(#wf-arrow-rework)" opacity="0.8" />
              );
            })}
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
              const kindLabel = loop.kind_label;
              const meta = loopDisplayMeta(loop, suspendedStepIds);
              const waitTitle = waitingFactTitle(loop)
                ?? waitingFactTitle(currentCycle);
              // 进度条表达“当前迭代的闭环进度”；整体迭代数/块数在标题里。
              const pct = currentCycle
                ? Math.round((currentCycle.done_count
                    / Math.max(1, currentCycle.slice_count)) * 100)
                : 100;
              const current = currentCycle
                ? `${currentCycle.title ?? currentCycle.cycle_key} · ${loop.current_phase}（${loop.current_progress}）${currentCycle.phase ? ` · 阶段 ${currentCycle.phase}` : ""}`
                : "全部完成";
              const pendingNote = loop.pending_decision_count > 0
                ? ` · 待决策 ${loop.pending_decision_count}` : "";
              return (
                <button
                  key={node.id}
                  className={`wf-node wf-loop-node ${selected === node.id ? "selected" : ""}`}
                  style={{ left: p.x, top: p.y, width: NODE_W, height: NODE_H,
                    borderColor: meta.color, background: meta.bg }}
                  onClick={() => setSelected(selected === node.id ? null : node.id)}
                  title={`${LOOP_TERM}${kindLabel ? ` · ${kindLabel}` : ""} · ${meta.label} · ${loop.total_cycles} 个${CYCLE_TERM} / ${loop.total_steps} 个${SLICE_TERM}${pendingNote}${waitTitle ? ` · ${waitTitle}` : ""}`}
                >
                  <span className="wf-node-top">
                    <span className="wf-node-id mono"><Icon name="refresh" size={12} /> {LOOP_TERM}</span>
                    {kindLabel && (
                      <span className="wf-node-kind" title={`循环类型：${kindLabel}`}>
                        {kindLabel}
                      </span>
                    )}
                    <span
                      className={`wf-node-concurrency is-${loop.concurrency}`}
                      title={loop.parallel
                        ? `后端声明该${LOOP_TERM}内 cycle 可并行：未阻塞的 cycle 可同时推进`
                        : `后端声明该${LOOP_TERM}内 cycle 串行推进`}
                    >{loop.concurrency_label}</span>
                    <span className="wf-node-status" style={{ color: meta.color }}
                      title={waitTitle}>{meta.label}</span>
                  </span>
                  <span className="wf-node-title">
                    {loop.total_cycles} 个{CYCLE_TERM} · {loop.total_steps} 个{SLICE_TERM}
                    {" "}· 完成 {loop.done_cycles}/{loop.total_cycles}{pendingNote}
                  </span>
                  <span className="wf-node-role wf-loop-current" title={current}>{current}</span>
                  <span className="wf-loop-progress"
                    title={currentCycle
                      ? `本${CYCLE_TERM}进度 ${currentCycle.done_count}/${currentCycle.slice_count} · 总计 ${loop.done_steps}/${loop.total_steps}`
                      : `全部完成 ${loop.done_steps}/${loop.total_steps}`}>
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
                style={{ left: p.x, top: p.y, width: NODE_W, height: NODE_H,
                  borderColor: meta.color, background: meta.bg }}
                onClick={() => setSelected(selected === node.id ? null : node.id)}
                aria-label={`${stepId} ${title} · ${meta.label}`}
                title={`${stepId} ${title} · ${meta.label}${s?.gate ? " · 审核门" : ""}${s?.kind === "decision" ? " · 决策" : ""}${s?.kind === "external" ? " · 旁路验证" : ""}`}
              >
                <span className="wf-node-top">
                  <span className="wf-node-id mono">{stepId}</span>
                  {nodeTags.length > 0 && (
                    <span className="wf-node-tags" title={nodeTags.join(" · ")}>
                      {nodeTags.join(" · ")}
                    </span>
                  )}
                  <span className="wf-node-status" style={{ color: meta.color }}
                    title={waitingFactTitle(slice)}>{meta.label}</span>
                </span>
                <span className={`wf-node-title ${nodeTitleClass(title)}`} title={title}>
                  {fitNodeTitle(title)}
                </span>
                <span className="wf-node-role" title={roleName(roleSlug)}>{roleName(roleSlug)}</span>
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

      {parallelLoops.length > 0 && (
        <p className="muted wf-concurrency-note">
          并行{LOOP_TERM}：{parallelLoops.map((entry) => entry.loop_id).join("、")}
          （后端声明未阻塞的{CYCLE_TERM}可同时推进）
        </p>
      )}

      {parallelLayers.length > 0 && (
        <p className="muted wf-parallel-note">
          可并行阶段：{parallelLayers.map((l) => `第 ${l + 1} 列`).join("、")}（同一列的步骤可同时执行）
        </p>
      )}

      <div ref={detailRef} className="wf-detail-anchor">
      {selectedLoop && activeCycle && (
        <div className="wf-detail card">
          <div className="wf-detail-head">
            <strong>
              <Icon name="refresh" size={12} /> {LOOP_TERM}
              {selectedLoop.kind_label
                ? ` · ${selectedLoop.kind_label}` : ""}
              {" · "}{activeCycle.title ?? activeCycle.cycle_key}
            </strong>
            <span className="muted">
              第 {selectedLoop.cycles.findIndex((c) => c.cycle_key === activeCycle.cycle_key) + 1}/{selectedLoop.total_cycles} 个{CYCLE_TERM}
              {" · "}本{CYCLE_TERM} {activeCycle.done_count}/{activeCycle.slice_count} {SLICE_TERM}
            </span>
            <span className="status" style={{ color: activeGroupMeta.color }}
              title={waitingFactTitle(activeCycle)}>
              {activeGroupMeta.label}
            </span>
            {activeCycle.phase && (
              <span className="badge wf-gate">阶段 {activeCycle.phase}</span>
            )}
            {activeCycle.pending_decision_count > 0 && (
              <span className="badge wf-gate">
                待决策 {activeCycle.pending_decision_count}
              </span>
            )}
          </div>
          <div className="muted">
            整体进度：{selectedLoop.done_cycles}/{selectedLoop.total_cycles} 个{CYCLE_TERM}，
            {" "}{selectedLoop.done_steps}/{selectedLoop.total_steps} 个{SLICE_TERM}
          </div>
          {selectedLoop.current_cycle
            && selectedLoop.current_cycle.cycle_key !== activeCycle.cycle_key && (
            <button className="small"
              onClick={() => setSelectedSliceKey(selectedLoop.current_cycle!.cycle_key)}>
              回到当前{CYCLE_TERM}：{selectedLoop.current_cycle.title ?? selectedLoop.current_cycle.cycle_key}
            </button>
          )}

          {/* 单一循环流程：scope -> execute -> verify -> fix -> verify2 -> decide */}
          <div className="wf-loop-flow">
            {activePhases.map((phase, i) => {
              const meta = phaseDisplayMeta(phase, suspendedStepIds);
              const isCurrent = Boolean(activeSlice
                && phase.slices.some((s) => s.step_id === activeSlice.step_id));
              return (
                <Fragment key={phase.key}>
                  {i > 0 && <span className="wf-flow-arrow"><Icon name="chevron-right" size={12} /></span>}
                  <div
                    className={`wf-flow-phase ${isCurrent ? "active" : ""}`}
                    style={{ borderColor: meta.color, background: meta.bg }}
                    title={phase.slices.map((s) => s.title ?? s.step_id).join(" / ")}
                  >
                    <div className="wf-flow-phase-head">
                      <span className="wf-flow-phase-label">
                        {phase.label}
                        {phase.subagent_count > 0 && (
                          <span className="wf-subagent-mark"
                            title="该阶段允许使用运行时只读子代理（不独立验收）">
                            <Icon name="network" size={12} />
                          </span>
                        )}
                      </span>
                      <span className="wf-flow-phase-count">{phase.done}/{phase.total}</span>
                    </div>
                    <div className="wf-flow-phase-role">{roleName(phase.role_slug)}</div>
                    {phase.total > 1 && <div className="wf-flow-phase-sub">{phase.total} {SLICE_TERM}</div>}
                    {isCurrent && <span className="wf-flow-current">当前</span>}
                  </div>
                </Fragment>
              );
            })}
          </div>

          {activeSlice ? (
            <div className="muted wf-loop-current-step">
              当前步骤：{activeSlice.step_id} · {activeSlice.title ?? activeStep?.title ?? activeSlice.step_id}
              {" "}· {roleName(activeSlice.role_slug ?? activeStep?.role_slug ?? "")}
              {(activeSlice.run_id ?? activeStep?.run_id) && (
                <> · <a href={`/runs/${activeSlice.run_id ?? activeStep!.run_id}`}>查看会话</a></>
              )}
            </div>
          ) : activeCycle.current_slice ? (
            <div className="muted wf-loop-current-step">
              下一步骤：{activeCycle.current_slice.step_id} · {activeCycle.current_slice.title ?? activeCycle.current_slice.step_id}
              {" "}· {roleName(activeCycle.current_slice.role_slug ?? "")}
            </div>
          ) : null}
          {onOpenRoleContext
            && (activeSlice?.role_slug || activeStep?.role_slug || activeCycle.role_slug) && (
            <button className="small"
              onClick={() => onOpenRoleContext(
                activeSlice?.role_slug || activeStep?.role_slug || activeCycle.role_slug,
                activeCycle.cycle_key,
                activeSlice?.run_id ?? activeStep?.run_id
                  ?? activeCycle.current_slice?.run_id ?? null,
              )}>查看角色上下文</button>
          )}
          {!readOnly && activeStep
            && isFailedSliceStatus(activeSlice?.status) && (
            <button className="small" disabled={busy}
              onClick={() => onRetry(activeStep)}>重试当前步骤</button>
          )}

          <details open className="wf-slice-steps">
            <summary>本{CYCLE_TERM}的{SLICE_TERM}（{activeCycle.done_count}/{activeCycle.slice_count}）</summary>
            <div className="wf-slice-step-list">
              {activeCycle.slices.map((slice) => {
                const meta = displayStepMeta(slice, suspendedStepIds);
                const s = slice.step;
                const title = slice.title ?? s?.title ?? slice.step_id;
                const roleSlug = slice.role_slug ?? s?.role_slug ?? "";
                const runId = slice.run_id ?? s?.run_id;
                return (
                  <div
                    key={slice.step_id}
                    className={`wf-slice-step ${slice.step_id === activeSlice?.step_id ? "active" : ""}`}
                  >
                    <i className="wf-slice-dot" style={{ background: meta.color }} />
                    <span className="mono wf-slice-step-id">{slice.step_id}</span>
                    <span className="wf-slice-step-title" title={title}>
                      {title}
                      {slice.subagent_hint && (
                        <span className="wf-subagent-mark"
                          title="该步骤允许使用运行时只读子代理（不独立验收）">
                          <Icon name="network" size={12} />
                        </span>
                      )}
                    </span>
                    <span className="muted wf-slice-step-role">{roleName(roleSlug)}</span>
                    <span style={{ color: meta.color }}
                      title={waitingFactTitle(slice)}>{meta.label}</span>
                    {runId && <a href={`/runs/${runId}`}>会话</a>}
                  </div>
                );
              })}
            </div>
          </details>

          <details className="wf-slice-details">
            <summary>切换{CYCLE_TERM}（{selectedLoop.total_cycles}）</summary>
            <div className="wf-slice-list">
              {selectedLoop.cycles.map((cycle, idx) => (
                <div
                  key={`${selectedLoop.loop_id}::${cycle.cycle_key}`}
                  className={`wf-slice-row ${cycle.cycle_key === activeCycle.cycle_key ? "active" : ""}`}
                >
                  <button
                    type="button"
                    className="wf-slice-row-btn"
                    onClick={() => setSelectedSliceKey(cycle.cycle_key)}
                  >
                    <i className="wf-slice-dot" style={{
                      background: cycleDisplayMeta(cycle, suspendedStepIds).color,
                    }} />
                    <span className="wf-slice-name" title={cycle.title ?? cycle.cycle_key}>
                      {idx + 1}. {cycle.title ?? cycle.cycle_key}
                    </span>
                    <span className="muted">{cycle.done_count}/{cycle.slice_count} {SLICE_TERM}</span>
                    <span className="muted">{cycle.phase_label}</span>
                    {cycle.phase && (
                      <span className="muted">阶段 {cycle.phase}</span>
                    )}
                    {cycle.pending_decision_count > 0 && (
                      <span className="muted">待决策 {cycle.pending_decision_count}</span>
                    )}
                  </button>
                  {onOpenRoleContext
                    && (cycle.current_slice?.role_slug || cycle.role_slug) && (
                    <button
                      type="button"
                      className="small wf-slice-context"
                      title={`查看该${CYCLE_TERM}对应角色执行上下文`}
                      onClick={() => onOpenRoleContext(
                        cycle.current_slice?.role_slug || cycle.role_slug,
                        cycle.cycle_key,
                        cycle.current_slice?.run_id ?? cycle.active_slice?.run_id ?? null,
                      )}
                    >上下文</button>
                  )}
                </div>
              ))}
            </div>
          </details>

          <div className="wf-loop-phases">
            决策打回时 fix/verify2 重做，通过后进入下一{CYCLE_TERM}。
          </div>
        </div>
      )}

      {selectedStep && (
        <div className="wf-detail wf-step-detail card">
          <div className="wf-detail-head wf-step-head">
            <span className="wf-step-id mono">{selectedStep.step_id}</span>
            <strong className="wf-step-title">{selectedStep.title}</strong>
            <span className="wf-step-role">{roleName(selectedStep.role_slug)}</span>
            <span className="status" style={{ color: selectedSliceMeta?.color }}>
              {selectedSliceMeta?.label}
            </span>
          </div>

          <div className="wf-step-facts">
            {selectedSlice?.waiting_for_human && selectedSlice.waiting_reason && (
              <div className="wf-step-fact is-wide">
                <span className="wf-step-label">等待人工</span>
                <p>
                  {selectedSlice.waiting_reason}
                  {selectedSlice.waiting_since ? ` · 自 ${selectedSlice.waiting_since}` : ""}
                </p>
              </div>
            )}
            {selectedSlice?.pending_decision_id && (
              <div className="wf-step-fact">
                <span className="wf-step-label">待决策</span>
                <strong className="mono">{selectedSlice.pending_decision_id}</strong>
              </div>
            )}
            {(selectedStep.verifier_role ?? selectedStep.reviewer) && (
              <div className="wf-step-fact">
                <span className="wf-step-label">验证者</span>
                <strong>{selectedStep.verifier_role ?? selectedStep.reviewer}</strong>
                <small>执行与复核由不同角色完成</small>
              </div>
            )}
            {selectedStep.lease_holder && (
              <div className="wf-step-fact">
                <span className="wf-step-label">执行租约</span>
                <strong>{selectedStep.lease_holder}</strong>
                <small>
                  {selectedStep.lease_expires_at
                    ? `到期 ${formatDateTime(selectedStep.lease_expires_at)}` : ""}
                  {selectedStep.lease_expires_at && selectedStep.lease_fence ? " · " : ""}
                  {selectedStep.lease_fence ? `fence ${selectedStep.lease_fence}` : ""}
                </small>
              </div>
            )}
            {selectedStep.depends_on.length > 0 && (
              <div className="wf-step-fact">
                <span className="wf-step-label">依赖</span>
                <span className="wf-step-chips">
                  {selectedStep.depends_on.map((dep) => (
                    <span className="wf-step-chip mono" key={dep}>{dep}</span>
                  ))}
                </span>
              </div>
            )}
            {selectedStep.evidence_required
              || (selectedStep.evidence?.length ?? 0) > 0 ? (
              <div className="wf-step-fact">
                <span className="wf-step-label">已提交证据</span>
                <strong>
                  {selectedStep.evidence?.length ?? 0} 条
                  {selectedStep.evidence?.some((e) => !e.fresh) ? " · 含过期" : ""}
                </strong>
                {(selectedStep.evidence?.length ?? 0) === 0 && (
                  <small>尚未提交</small>
                )}
              </div>
            ) : null}
            {selectedStep.kind === "decision"
              && selectedStep.on_reject && selectedStep.on_reject.length > 0 && (
              <div className="wf-step-fact">
                <span className="wf-step-label">打回目标</span>
                <span className="wf-step-chips">
                  {selectedStep.on_reject.map((step) => (
                    <span className="wf-step-chip mono" key={step}>{step}</span>
                  ))}
                </span>
              </div>
            )}
            {selectedStep.feedback && (
              <div className="wf-step-fact is-wide">
                <span className="wf-step-label">最近决策 / 评审反馈</span>
                <p>{selectedStep.feedback}</p>
              </div>
            )}
            {selectedStep.failure_reason && (
              <div className="wf-step-fact is-wide is-danger">
                <span className="wf-step-label">失败归因</span>
                <p>{selectedStep.failure_reason}</p>
              </div>
            )}
          </div>

          {selectedStep.kind === "plan_slices" && (
            <p className="wf-step-note">
              {LOOP_TERM}计划步骤：由该角色盘点项目并产出{CYCLE_TERM}；服务端按 loop 模板为每个{CYCLE_TERM}生成
              {"execute -> verify -> fix -> verify2 -> decide 闭环，每行是一个"}{SLICE_TERM}{"。"}
            </p>
          )}
          {selectedStep.kind === "decision" && (
            <p className="wf-step-note">
              决策步骤（{decisionAuthorityShortLabel(resolveDecisionAuthority(selectedStep))}）：通过后解锁下一{CYCLE_TERM}；打回 fix/verify2 重做
              {typeof selectedStep.rework_count === "number"
                ? (selectedStep.max_rework != null && selectedStep.max_rework < 0
                  ? `（已重做 ${selectedStep.rework_count} 次，不限次数）`
                  : `（已重做 ${selectedStep.rework_count}/${selectedStep.max_rework ?? 0}）`)
                : ""}
            </p>
          )}
          {selectedStep.evidence_required && (
            <p className="wf-step-note">证据要求：提交时必须附可核验证据。</p>
          )}

          {selectedStep.contract && (
            <section className="wf-step-section">
              <h4>契约</h4>
              <p className="wf-step-contract">{selectedStep.contract}</p>
            </section>
          )}

          {selectedStep.instructions && (
            <details className="wf-step-section wf-step-disclosure" open>
              <summary><h4>执行说明</h4></summary>
              <div className="wf-step-prose">{selectedStep.instructions}</div>
            </details>
          )}

          {selectedStep.acceptance.length > 0 && (
            <section className="wf-step-section">
              <h4>验收</h4>
              <ul className="wf-step-acceptance">
                {selectedStep.acceptance.map((item, i) => (
                  <li key={i}>{item}</li>
                ))}
              </ul>
            </section>
          )}

          {selectedStep.summary && (
            <details className="wf-step-section wf-step-disclosure">
              <summary>
                <h4>提交摘要</h4>
                <span className="muted">{selectedStep.summary.length} 字</span>
              </summary>
              <div className="wf-step-prose">{selectedStep.summary}</div>
            </details>
          )}

          <div className="wf-actions">
            {onOpenRoleContext && (
              <button className="small"
                onClick={() => onOpenRoleContext(
                  selectedStep.role_slug,
                  selectedStep.cycle_key ?? null,
                  selectedStep.run_id ?? null)}>查看角色上下文</button>
            )}
            {selectedStep.run_id && <a href={`/runs/${selectedStep.run_id}`}>查看会话</a>}
            {!readOnly && (selectedStep.gate && selectedStep.status === "submitted"
              || selectedStep.kind === "decision"
              && (selectedStep.status === "submitted" || selectedStep.status === "running")) && (
              <button className="small primary" disabled={busy}
                onClick={() => onOpenReview(selectedStep)}>
                {selectedStep.kind === "decision" ? "查看决策材料" : "审查证据"}
              </button>
            )}
            {!readOnly && isFailedSliceStatus(selectedStep.status) && (
              <button className="small" disabled={busy} onClick={() => onRetry(selectedStep)}>重试</button>
            )}
          </div>
        </div>
      )}
      </div>
    </div>
  );
}
