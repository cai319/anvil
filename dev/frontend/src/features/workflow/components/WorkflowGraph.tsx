import { useEffect, useMemo, useRef, useState } from "react";
import type { Role, TaskChild, WorkflowStep } from "../../../app/api";
import {
  STATUS_META, cycleDisplayMeta, displayStepMeta,
  type WorkflowViewModel,
} from "../model/workflowViewModel";
import { LOOP_TERM } from "../model/sliceModel";
import { Icon } from "../../../shared/ui/Icon";
import { layoutWorkflowGraph } from "../model/workflowGraphModel";
import { WorkflowGraphCanvas } from "./WorkflowGraphCanvas";
import { WorkflowGraphDetail } from "./WorkflowGraphDetail";

/**
 * 工作流 DAG 图谱（纯 SVG，无第三方依赖）。
 *
 * 绘制与布局计算拆分到 workflowGraphModel / WorkflowGraphCanvas /
 * WorkflowGraphDetail；本组件只负责选择、缩放滚动和组合。
 */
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
  onOpenRoleContext?: (role: string, sliceKey: string | null, runId?: string | null, sliceId?: string | null) => void;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  const [selectedSliceKey, setSelectedSliceKey] = useState<string | null>(null);
  const layout = useMemo(
    () => layoutWorkflowGraph(viewModel, childTasks),
    [viewModel, childTasks],
  );
  const {
    visualNodes, positions, edges, rejectEdges, chips, delegEdges, laneTop,
    width, height, parallelLayers,
  } = layout;
  const parallelLoops = useMemo(
    () => viewModel.loops.filter((loop) => loop.parallel),
    [viewModel],
  );
  const selectedNode = visualNodes.find((node) => node.id === selected) ?? null;
  const selectedSlice = selectedNode?.kind === "step" ? selectedNode.slice : null;
  const selectedStep = selectedSlice?.step ?? null;
  const selectedLoop = selectedNode?.kind === "loop" ? selectedNode.loop : null;
  const activeCycle = selectedLoop
    ? (selectedLoop.cycles.find((cycle) => cycle.cycle_key === selectedSliceKey)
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

  useEffect(() => {
    const el = wrapRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    // 横向布局：优先按容器高度适配，但也不超过容器宽度，避免默认视图裁掉
    // 最右侧节点；两侧都装不下时才通过滚轮平移/缩放查看。
    const update = () => {
      const availableH = Math.max(1, el.clientHeight - 8);
      const availableW = Math.max(1, el.clientWidth - 8);
      const next = Math.min(availableH / height, availableW / width);
      setFitScale(Math.max(0.55, Math.min(1.5, next)));
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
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

  const roleName = (slug: string) => roles.find((role) => role.slug === slug)?.display_name ?? slug;

  return (
    <div className="wf-graph-wrap">
      <div className="wf-legend">
        {Object.entries(STATUS_META).map(([key, value]) => (
          <span key={key} className="wf-legend-item">
            <i style={{ background: value.color }} /> {value.label}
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

      <WorkflowGraphCanvas
        wrapRef={wrapRef}
        scale={scale}
        width={width}
        height={height}
        visualNodes={visualNodes}
        positions={positions}
        edges={edges}
        rejectEdges={rejectEdges}
        chips={chips}
        delegEdges={delegEdges}
        laneTop={laneTop}
        selected={selected}
        setSelected={setSelected}
        suspendedStepIds={suspendedStepIds}
        roleName={roleName}
      />

      {parallelLoops.length > 0 && (
        <p className="muted wf-concurrency-note">
          并行{LOOP_TERM}：{parallelLoops.map((entry) => entry.loop_id).join("、")}
          （按就绪/活跃迭代与 Lane/依赖事实可同时推进）
        </p>
      )}

      {parallelLayers.length > 0 && (
        <p className="muted wf-parallel-note">
          可并行阶段：{parallelLayers.map((layer) => `第 ${layer + 1} 列`).join("、")}（同一列的步骤可同时执行）
        </p>
      )}

      <WorkflowGraphDetail
        detailRef={detailRef}
        selectedLoop={selectedLoop}
        activeCycle={activeCycle}
        activePhases={activePhases}
        activeSlice={activeSlice}
        activeStep={activeStep}
        activeGroupMeta={activeGroupMeta}
        selectedSlice={selectedSlice}
        selectedStep={selectedStep}
        selectedSliceMeta={selectedSliceMeta}
        suspendedStepIds={suspendedStepIds}
        busy={busy}
        readOnly={readOnly}
        roleName={roleName}
        setSelectedSliceKey={setSelectedSliceKey}
        onOpenReview={onOpenReview}
        onRetry={onRetry}
        onOpenRoleContext={onOpenRoleContext}
      />
    </div>
  );
}
