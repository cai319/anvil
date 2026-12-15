import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import type { Role, TaskChild, Workflow, WorkflowStep } from "../api/client";
import {
  STATUS_META, WAITING_HUMAN_META, WAITING_WAKE_META, displayStepMeta,
  stepWaitingHuman, stepWaitingWake,
  isDynamicStep,
  slicePhases,
  summarizeLoops,
  type LoopSummary,
} from "../workflowGroups";
import { CYCLE_TERM, LOOP_TERM, SLICE_TERM } from "../sliceModel";
import { TONE_COLOR, type StatusTone } from "../roleStatus";
import { childState } from "../components/ChildTaskCard";
import {
  loopConcurrencyEntries,
  loopKindLabel,
  type LoopKind,
  type WorkflowView,
} from "../workflowView";
import { Icon } from "../components/Icon";
import { formatDateTime } from "../time";
import { layoutReworkEdges, type ReworkEdgeGeometry } from "../workflowGraphLayout";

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
  | { id: string; kind: "step"; step: WorkflowStep; deps: string[] }
  | { id: string; kind: "loop"; loop: LoopSummary; deps: string[] };

/** 把真实步骤折叠成「静态步骤 + 每个 plan_slices 一个循环节点」。 */
function buildVisualModel(workflow: Workflow): VisualNode[] {
  const stepById = new Map(workflow.steps.map((s) => [s.step_id, s]));
  const visualId = (stepId: string): string => {
    const s = stepById.get(stepId);
    if (!s) return `step:${stepId}`;
    // loop-mode：header 与 body 都归属同一个循环节点。
    if (s.loop_item_id) return `loop:${s.loop_item_id}`;
    return isDynamicStep(s) ? `loop:${s.source_step_id}` : `step:${s.step_id}`;
  };

  const nodes: VisualNode[] = [];
  for (const step of workflow.steps) {
    // loop header 是聚合节点，不在图谱里画成独立块。
    if (step.slice_kind === "loop_header") continue;
    if (isDynamicStep(step)) continue;
    const id = `step:${step.step_id}`;
    const deps = [...new Set(step.depends_on.map(visualId))].filter((d) => d !== id);
    nodes.push({ id, kind: "step", step, deps });
  }
  for (const loop of summarizeLoops(workflow.steps)) {
    const selfId = `loop:${loop.sourceStepId}`;
    const sourceVisual = visualId(loop.sourceStepId);
    const deps = new Set<string>(
      sourceVisual && sourceVisual !== selfId ? [sourceVisual] : []);
    // loop 节点代表 header 步骤本身；它自己的 depends_on（如 S1）必须连进来，
    // 否则 visualId(header) 会解析成自身，图上看不到 S1 → S2。
    for (const dep of stepById.get(loop.sourceStepId)?.depends_on ?? []) {
      const depVisual = visualId(dep);
      if (depVisual !== selfId) deps.add(depVisual);
    }
    // 嵌套 loop：从外层 loop 连到内层 loop，展示层级归属。
    if (loop.parentSourceStepId) deps.add(`loop:${loop.parentSourceStepId}`);
    // 旁路验证节点回链到某个迭代时，把它作为循环节点的上游画出来。
    for (const step of workflow.steps) {
      if (step.source_step_id !== loop.sourceStepId) continue;
      for (const depId of step.depends_on) {
        if (stepById.get(depId)?.kind === "external") {
          deps.add(`step:${depId}`);
        }
      }
    }
    nodes.push({
      id: `loop:${loop.sourceStepId}`,
      kind: "loop",
      loop,
      deps: [...deps],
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

export function WorkflowGraph({ workflow, view, roles, busy, readOnly = false, suspendedStepIds, childTasks, onOpenReview, onRetry, onOpenRoleContext }: {
  workflow: Workflow;
  /** slices 读模型视图；为空时回退到 workflow.steps。 */
  view?: WorkflowView | null;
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
  const visualNodes = useMemo(() => buildVisualModel(workflow), [workflow]);
  // 并发方式来自 slices 读模型；为空时回退为串行。
  const loopConcurrency = useMemo(
    () => new Map((view ? loopConcurrencyEntries(view) : [])
      .map((entry) => [entry.loop_id, entry])),
    [view],
  );
  // 循环类型来自 slices 读模型；旧 workflow 缺失时为 null，不渲染标签。
  const loopKinds = useMemo(
    () => new Map<string, LoopKind | null>(
      (view ? view.loops : []).map((loop) => [loop.loop_id, loop.kind]),
    ),
    [view],
  );
  const parallelLoops = useMemo(
    () => [...loopConcurrency.values()].filter((entry) => entry.parallel),
    [loopConcurrency],
  );
  const selectedNode = visualNodes.find((n) => n.id === selected) ?? null;
  const selectedStep = selectedNode?.kind === "step" ? selectedNode.step : null;
  const selectedLoop = selectedNode?.kind === "loop" ? selectedNode.loop : null;
  // 点击循环节点默认展开“当前迭代”；也可以在迭代列表里切换查看任意一个。
  const activeGroup = selectedLoop
    ? (selectedLoop.groups.find((g) => g.key === selectedSliceKey)
      ?? selectedLoop.currentGroup
      ?? selectedLoop.groups[0]
      ?? null)
    : null;
  const activePhases = activeGroup ? slicePhases(activeGroup) : [];
  const activeStep = activeGroup?.active ?? null;
  const activeGroupMeta = activeGroup && stepWaitingHuman(activeStep)
    ? WAITING_HUMAN_META
    : activeGroup && stepWaitingWake(activeStep, suspendedStepIds)
      ? WAITING_WAKE_META : STATUS_META[activeGroup?.status ?? "pending"];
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
      n.kind === "step" && n.step.kind === "decision" && (n.step.on_reject?.length ?? 0) > 0);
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
    const stepById = new Map(workflow.steps.map((s) => [s.step_id, s]));
    const rs: ReworkEdgeGeometry[] = [];
    for (const node of visualNodes) {
      if (node.kind !== "step" || node.step.kind !== "decision") continue;
      const p2 = pos.get(node.id);
      if (!p2) continue;
      const targets: { x: number; y: number }[] = [];
      for (const target of node.step.on_reject ?? []) {
        const targetStep = stepById.get(target);
        const targetId = targetStep
          ? (isDynamicStep(targetStep) ? `loop:${targetStep.source_step_id}` : `step:${targetStep.step_id}`)
          : `step:${target}`;
        if (targetId === node.id) continue;
        const p1 = pos.get(targetId);
        if (!p1) continue;
        targets.push(p1);
      }
      rs.push(...layoutReworkEdges(p2, targets, NODE_W));
    }
    // 运行期委派子任务：不进入 DAG 依赖，只在父步骤下方派生一个小块。
    const stepVisualId = new Map<string, string>();
    for (const step of workflow.steps) {
      if (step.loop_item_id) {
        stepVisualId.set(step.step_id, `loop:${step.loop_item_id}`);
        continue;
      }
      stepVisualId.set(step.step_id,
        isDynamicStep(step) ? `loop:${step.source_step_id}` : `step:${step.step_id}`);
    }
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
  }, [visualNodes, workflow.steps, childTasks]);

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
              const concurrency = loopConcurrency.get(loop.sourceStepId);
              const kindLabel = loopKindLabel(loopKinds.get(loop.sourceStepId));
              const meta = stepWaitingHuman(loop.currentStep)
                ? WAITING_HUMAN_META
                : stepWaitingWake(loop.currentStep, suspendedStepIds)
                  ? WAITING_WAKE_META : STATUS_META[loop.status];
              // 进度条表达“当前迭代的闭环进度”；整体迭代数/块数在标题里。
              const pct = loop.currentGroup
                ? Math.round((loop.currentGroup.done
                    / Math.max(1, loop.currentGroup.total)) * 100)
                : 100;
              const current = loop.currentGroup
                ? `${loop.currentGroup.title} · ${loop.currentPhase}（${loop.currentProgress}）`
                : "全部完成";
              return (
                <button
                  key={node.id}
                  className={`wf-node wf-loop-node ${selected === node.id ? "selected" : ""}`}
                  style={{ left: p.x, top: p.y, width: NODE_W, height: NODE_H,
                    borderColor: meta.color, background: meta.bg }}
                  onClick={() => setSelected(selected === node.id ? null : node.id)}
                  title={`${LOOP_TERM}${kindLabel ? ` · ${kindLabel}` : ""} · ${meta.label} · ${loop.totalSlices} 个${CYCLE_TERM} / ${loop.totalSteps} 个${SLICE_TERM}`}
                >
                  <span className="wf-node-top">
                    <span className="wf-node-id mono"><Icon name="refresh" size={12} /> {LOOP_TERM}</span>
                    {kindLabel && (
                      <span className="wf-node-kind" title={`循环类型：${kindLabel}`}>
                        {kindLabel}
                      </span>
                    )}
                    {concurrency && (
                      <span
                        className={`wf-node-concurrency is-${concurrency.concurrency}`}
                        title={concurrency.parallel
                          ? `后端声明该${LOOP_TERM}内 cycle 可并行：未阻塞的 cycle 可同时推进`
                          : `后端声明该${LOOP_TERM}内 cycle 串行推进`}
                      >{concurrency.label}</span>
                    )}
                    <span className="wf-node-status" style={{ color: meta.color }}>{meta.label}</span>
                  </span>
                  <span className="wf-node-title">
                    {loop.totalSlices} 个{CYCLE_TERM} · {loop.totalSteps} 个{SLICE_TERM}
                    {" "}· 完成 {loop.doneSlices}/{loop.totalSlices}
                  </span>
                  <span className="wf-node-role wf-loop-current" title={current}>{current}</span>
                  <span className="wf-loop-progress"
                    title={loop.currentGroup
                      ? `本${CYCLE_TERM}进度 ${loop.currentGroup.done}/${loop.currentGroup.total} · 总计 ${loop.doneSteps}/${loop.totalSteps}`
                      : `全部完成 ${loop.doneSteps}/${loop.totalSteps}`}>
                    <i style={{ width: `${pct}%`, background: meta.color }} />
                  </span>
                </button>
              );
            }
            const s = node.step;
            const meta = displayStepMeta(s, suspendedStepIds);
            const nodeTags = [
              s.gate ? "审核门" : "",
              s.kind === "decision"
                ? (s.decision_authority === "human" ? "人工决策"
                  : s.decision_authority === "joint" ? "联合决策" : "决策")
                : "",
              s.evidence_required ? "证据" : "",
              s.kind === "plan_slices" ? `${LOOP_TERM}计划` : "",
            ].filter(Boolean);
            return (
              <button
                key={node.id}
                className={`wf-node ${selected === node.id ? "selected" : ""}`}
                style={{ left: p.x, top: p.y, width: NODE_W, height: NODE_H,
                  borderColor: meta.color, background: meta.bg }}
                onClick={() => setSelected(selected === node.id ? null : node.id)}
                aria-label={`${s.step_id} ${s.title} · ${meta.label}`}
                title={`${s.step_id} ${s.title} · ${meta.label}${s.gate ? " · 审核门" : ""}${s.kind === "decision" ? " · 决策" : ""}${s.kind === "external" ? " · 旁路验证" : ""}`}
              >
                <span className="wf-node-top">
                  <span className="wf-node-id mono">{s.step_id}</span>
                  {nodeTags.length > 0 && (
                    <span className="wf-node-tags" title={nodeTags.join(" · ")}>
                      {nodeTags.join(" · ")}
                    </span>
                  )}
                  <span className="wf-node-status" style={{ color: meta.color }}>{meta.label}</span>
                </span>
                <span className={`wf-node-title ${nodeTitleClass(s.title)}`} title={s.title}>
                  {fitNodeTitle(s.title)}
                </span>
                <span className="wf-node-role" title={roleName(s.role_slug)}>{roleName(s.role_slug)}</span>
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
      {selectedLoop && activeGroup && (
        <div className="wf-detail card">
          <div className="wf-detail-head">
            <strong>
              <Icon name="refresh" size={12} /> {LOOP_TERM}
              {loopKindLabel(loopKinds.get(selectedLoop.sourceStepId))
                ? ` · ${loopKindLabel(loopKinds.get(selectedLoop.sourceStepId))}` : ""}
              {" · "}{activeGroup.title}
            </strong>
            <span className="muted">
              第 {selectedLoop.groups.findIndex((g) => g.key === activeGroup.key) + 1}/{selectedLoop.totalSlices} 个{CYCLE_TERM}
              {" · "}本{CYCLE_TERM} {activeGroup.done}/{activeGroup.total} {SLICE_TERM}
            </span>
            <span className="status" style={{ color: activeGroupMeta.color }}>
              {activeGroupMeta.label}
            </span>
          </div>
          <div className="muted">
            整体进度：{selectedLoop.doneSlices}/{selectedLoop.totalSlices} 个{CYCLE_TERM}，
            {" "}{selectedLoop.doneSteps}/{selectedLoop.totalSteps} 个{SLICE_TERM}
          </div>
          {selectedLoop.currentGroup && selectedLoop.currentGroup.key !== activeGroup.key && (
            <button className="small" onClick={() => setSelectedSliceKey(selectedLoop.currentGroup!.key)}>
              回到当前{CYCLE_TERM}：{selectedLoop.currentGroup.title}
            </button>
          )}

          {/* 单一循环流程：scope -> execute -> verify -> fix -> verify2 -> decide */}
          <div className="wf-loop-flow">
            {activePhases.map((phase, i) => {
              const meta = phase.status === "running"
                && phase.steps.some((s) => stepWaitingHuman(s))
                ? WAITING_HUMAN_META
                : phase.status === "running"
                  && phase.steps.some((s) => stepWaitingWake(s, suspendedStepIds))
                  ? WAITING_WAKE_META : STATUS_META[phase.status];
              const isCurrent = Boolean(activeStep
                && phase.steps.some((s) => s.step_id === activeStep.step_id));
              return (
                <Fragment key={phase.key}>
                  {i > 0 && <span className="wf-flow-arrow"><Icon name="chevron-right" size={12} /></span>}
                  <div
                    className={`wf-flow-phase ${isCurrent ? "active" : ""}`}
                    style={{ borderColor: meta.color, background: meta.bg }}
                    title={phase.steps.map((s) => s.title).join(" / ")}
                  >
                    <div className="wf-flow-phase-head">
                      <span className="wf-flow-phase-label">
                        {phase.label}
                        {phase.subagentCount > 0 && (
                          <span className="wf-subagent-mark"
                            title="该阶段允许使用运行时只读子代理（不独立验收）">
                            <Icon name="network" size={12} />
                          </span>
                        )}
                      </span>
                      <span className="wf-flow-phase-count">{phase.done}/{phase.total}</span>
                    </div>
                    <div className="wf-flow-phase-role">{roleName(phase.roleSlug)}</div>
                    {phase.total > 1 && <div className="wf-flow-phase-sub">{phase.total} {SLICE_TERM}</div>}
                    {isCurrent && <span className="wf-flow-current">当前</span>}
                  </div>
                </Fragment>
              );
            })}
          </div>

          {activeStep ? (
            <div className="muted wf-loop-current-step">
              当前步骤：{activeStep.step_id} · {activeStep.title}
              {" "}· {roleName(activeStep.role_slug)}
              {activeStep.run_id && (
                <> · <a href={`/runs/${activeStep.run_id}`}>查看会话</a></>
              )}
            </div>
          ) : activeGroup.current ? (
            <div className="muted wf-loop-current-step">
              下一步骤：{activeGroup.current.step_id} · {activeGroup.current.title}
              {" "}· {roleName(activeGroup.current.role_slug)}
            </div>
          ) : null}
          {onOpenRoleContext && (activeStep?.role_slug || activeGroup.roleSlug) && (
            <button className="small"
              onClick={() => onOpenRoleContext(
                activeStep?.role_slug || activeGroup.roleSlug,
                activeGroup.sliceKey,
                activeStep?.run_id ?? activeGroup.current?.run_id ?? null,
              )}>查看角色上下文</button>
          )}
          {!readOnly && activeStep
            && (activeStep.status === "failed" || activeStep.status === "rejected") && (
            <button className="small" disabled={busy}
              onClick={() => onRetry(activeStep)}>重试当前步骤</button>
          )}

          <details open className="wf-slice-steps">
            <summary>本{CYCLE_TERM}的{SLICE_TERM}（{activeGroup.done}/{activeGroup.total}）</summary>
            <div className="wf-slice-step-list">
              {activeGroup.steps.map((s) => {
                const meta = displayStepMeta(s, suspendedStepIds);
                return (
                  <div
                    key={s.step_id}
                    className={`wf-slice-step ${s.step_id === activeStep?.step_id ? "active" : ""}`}
                  >
                    <i className="wf-slice-dot" style={{ background: meta.color }} />
                    <span className="mono wf-slice-step-id">{s.step_id}</span>
                    <span className="wf-slice-step-title" title={s.title}>
                      {s.title}
                      {s.subagent_hint && (
                        <span className="wf-subagent-mark"
                          title="该步骤允许使用运行时只读子代理（不独立验收）">
                          <Icon name="network" size={12} />
                        </span>
                      )}
                    </span>
                    <span className="muted wf-slice-step-role">{roleName(s.role_slug)}</span>
                    <span style={{ color: meta.color }}>{meta.label}</span>
                    {s.run_id && <a href={`/runs/${s.run_id}`}>会话</a>}
                  </div>
                );
              })}
            </div>
          </details>

          <details className="wf-slice-details">
            <summary>切换{CYCLE_TERM}（{selectedLoop.totalSlices}）</summary>
            <div className="wf-slice-list">
              {selectedLoop.groups.map((g, idx) => (
                <div
                  key={g.key}
                  className={`wf-slice-row ${g.key === activeGroup.key ? "active" : ""}`}
                >
                  <button
                    type="button"
                    className="wf-slice-row-btn"
                    onClick={() => setSelectedSliceKey(g.key)}
                  >
                    <i className="wf-slice-dot" style={{
                      background: stepWaitingHuman(g.active)
                        ? WAITING_HUMAN_META.color
                        : stepWaitingWake(g.active, suspendedStepIds)
                          ? WAITING_WAKE_META.color : STATUS_META[g.status].color,
                    }} />
                    <span className="wf-slice-name" title={g.title}>{idx + 1}. {g.title}</span>
                    <span className="muted">{g.done}/{g.total} {SLICE_TERM}</span>
                    <span className="muted">{g.phase}</span>
                  </button>
                  {onOpenRoleContext && (g.current?.role_slug || g.roleSlug) && (
                    <button
                      type="button"
                      className="small wf-slice-context"
                      title={`查看该${CYCLE_TERM}对应角色执行上下文`}
                      onClick={() => onOpenRoleContext(
                        g.current?.role_slug || g.roleSlug,
                        g.sliceKey,
                        g.current?.run_id ?? g.active?.run_id ?? null,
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
            <span className="status" style={{ color: displayStepMeta(selectedStep, suspendedStepIds).color }}>
              {displayStepMeta(selectedStep, suspendedStepIds).label}
            </span>
          </div>

          <div className="wf-step-facts">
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
              决策步骤（{selectedStep.decision_authority === "human" ? "人工"
                : selectedStep.decision_authority === "joint" ? "联合" : "AI"}）：通过后解锁下一{CYCLE_TERM}；打回 fix/verify2 重做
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
            {!readOnly && (selectedStep.status === "failed" || selectedStep.status === "rejected") && (
              <button className="small" disabled={busy} onClick={() => onRetry(selectedStep)}>重试</button>
            )}
          </div>
        </div>
      )}
      </div>
    </div>
  );
}
