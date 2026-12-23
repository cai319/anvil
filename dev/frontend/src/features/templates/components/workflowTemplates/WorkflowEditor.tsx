import { useRef } from "react";
import {
  Background,
  Controls,
  EdgeLabelRenderer,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  type EdgeProps,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { Icon } from "../../../../shared/ui/Icon";
import { templateViewport, type FlowNode } from "../../model/workflowView";
import type { WorkflowTemplatesWorkspace } from "../../hooks/useWorkflowTemplatesWorkspace";

function TemplateNode({ data, selected }: NodeProps<FlowNode>) {
  const d = data;
  const step = d.step;
  const kind = step.kind || "task";
  const issueTitle = [...d.errors, ...d.warnings].join("\n");
  return (
    <div className={`wft-node ${selected ? "selected" : ""} ${d.errors.length ? "has-error" : ""} ${d.warnings.length ? "has-warning" : ""}`}
      title={issueTitle || undefined}>
      <Handle type="target" position={Position.Left} />
      <div className="wft-node-top">
        <span className="wft-node-id mono">{step.id}</span>
        {kind === "decision" && <span className="wft-node-kind">决策</span>}
        {kind === "plan_slices" && <span className="wft-node-kind">切片计划</span>}
        {step.gate && <span className="wft-node-gate">审核门</span>}
      </div>
      <strong className="wft-node-title" title={step.title}>{step.title || "未命名步骤"}</strong>
      <span className="wft-node-role">{d.slotLabel}</span>
      {d.loop && (
        <span className="wft-node-loop">
          <Icon name="refresh" size={11} /> 循环步骤
          {step.loop?.body?.length ? ` · ${step.loop.body.length} 步` : " · 六阶段"}
        </span>
      )}
      <Handle type="source" position={Position.Right} />
    </div>
  );
}

const nodeTypes = { template: TemplateNode };

/** 打回边从节点下方绕行，避免与同排的依赖边重叠而无法点选。 */
function RejectEdge({ id, sourceX, sourceY, targetX, targetY, markerEnd, style, data }: EdgeProps) {
  const lane = Math.max(0, Number((data as { lane?: number } | undefined)?.lane) || 0);
  const span = Math.abs(sourceX - targetX);
  // 同一决策节点的多条打回边分道绕行，避免曲线重叠后无法点选。
  const drop = 46 + Math.min(120, span * 0.1) + lane * 30;
  const c1x = sourceX + Math.min(90, span * 0.3);
  const c2x = targetX - Math.min(90, span * 0.3);
  const path = `M ${sourceX},${sourceY} C ${c1x},${sourceY + drop} ${c2x},${targetY + drop} ${targetX},${targetY}`;
  return (
    <>
      <path id={id} className="react-flow__edge-path" d={path} fill="none"
        markerEnd={markerEnd} style={style} />
      <path d={path} fill="none" strokeWidth={24} strokeOpacity={0}
        className="react-flow__edge-interaction" />
      <EdgeLabelRenderer>
        <div className="wft-reject-edge-label nodrag nopan"
          style={{
            transform: `translate(-50%, -50%) translate(${(sourceX + targetX) / 2}px, ${Math.max(sourceY, targetY) + drop * 0.78}px)`,
          }}>
          打回
        </div>
      </EdgeLabelRenderer>
    </>
  );
}

const edgeTypes = { reject: RejectEdge };

/** 编辑器/画布：模板工具栏、画布与 React Flow 交互。 */
export function WorkflowEditor({ ws }: { ws: WorkflowTemplatesWorkspace }) {
  const canvas = useRef<HTMLDivElement>(null);
  return (
    <section className="wft-canvas-wrap">
      <div className="wft-toolbar">
        <div className="wft-toolbar-row wft-toolbar-main">
          <textarea rows={2} aria-label="模板名称" className="wft-name" value={ws.meta.name} disabled={!ws.editable}
            title={ws.meta.name || "模板名称"}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing) e.preventDefault();
            }}
            onChange={(e) => ws.changeMeta({ name: e.target.value.replace(/[\r\n]+/g, " ") })}
            placeholder="模板名称" />
          <span className="wft-dirty">
            {ws.draftSource
              ? "草案模式"
              : ws.archived
                ? "已归档 · 只读"
                : ws.legacy ? "v1 · 只读" : ws.dirty ? "未保存" : ws.template?.published_version ? `已发布 v${ws.template.published_version}` : "草稿"}
          </span>
          <span className="wft-toolbar-spacer" />
          {ws.legacy && !ws.archived && (
            <button className="primary small" onClick={ws.migrateLegacy} disabled={ws.busy}>迁移到 v2</button>
          )}
          <button className="small" onClick={ws.onSave} disabled={!ws.editable || ws.busy}>
            {ws.draftSource ? "保存草案" : "保存草稿"}
          </button>
          {ws.draftSource ? (
            <button className="primary small" onClick={ws.saveAsTemplate} disabled={ws.busy}>另存为模板</button>
          ) : (
            <button className="primary small" onClick={ws.onPublish} disabled={!ws.editable || ws.busy}>发布</button>
          )}
          {ws.template && (
            <button className="small danger" onClick={ws.onDeleteTemplate}
              disabled={ws.busy || ws.inUse}
              title={ws.inUse
                ? "仍有运行中 workflow 或未完成任务使用此模板，解除引用后可删除"
                : "永久删除模板及全部版本"}>
              删除模板
            </button>
          )}
        </div>
        <div className="wft-toolbar-row wft-toolbar-tools">
          <button className="small" onClick={ws.undo} disabled={!ws.editable || !ws.past.length} title="撤销"><Icon name="refresh" size={12} />撤销</button>
          <button className="small" onClick={ws.redo} disabled={!ws.editable || !ws.future.length} title="重做"><Icon name="refresh" size={12} />重做</button>
          <button className="small" onClick={() => ws.addNewStep("task")} disabled={!ws.editable}>+ 步骤</button>
          <button className="small" onClick={ws.addNewLoop} disabled={!ws.editable}>+ 循环</button>
          <button className="small" onClick={ws.applyLayout} disabled={!ws.editable}>自动布局</button>
          <button className="small" onClick={ws.fitView} disabled={!ws.hasSelection}>适应视图</button>
          <button className="small" onClick={ws.onValidate} disabled={!ws.template || ws.busy}>校验</button>
          {ws.draftSource && (
            <button className="small" onClick={() => ws.setShowDraftDiff(true)} disabled={!ws.draftOrigin}>
              对比原稿
            </button>
          )}
          <button className="small" onClick={() => ws.setShowVersions(true)} disabled={!ws.template}>版本</button>
        </div>
      </div>
      {ws.notice && <p className="muted wft-notice">{ws.notice}</p>}
      {ws.hasSelection && (
        <p className="muted wft-canvas-hint">
          {ws.archived
            ? "该模板已归档，当前为只读视图；可在右上角删除模板。"
            : ws.legacy ? "旧版模板可预览，迁移到 v2 草稿后可编辑。已发布版本不变。"
            : "拖节点右侧锚点到目标左侧锚点新建依赖；单击连线选中，按 Delete/Backspace 或使用右侧检查器删除；拖动选中连线的端点可改接。橙色虚线是决策节点的打回边。"}
        </p>
      )}
      <div className="wft-canvas" ref={canvas}>
        {!ws.hasSelection ? (
          <p className="muted wft-canvas-empty">选择或新建一个模板。</p>
        ) : (
          <ReactFlow
            key={ws.template?.id || ws.draftSource?.id}
            nodes={ws.nodes}
            edges={ws.edges}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            onInit={(flow) => {
              ws.initFlow(flow);
              const el = canvas.current;
              if (el) void flow.setViewport(templateViewport(ws.viewportNodes, el.clientWidth, el.clientHeight));
            }}
            onNodesChange={ws.onNodesChange}
            onEdgesChange={ws.onEdgesChange}
            onConnect={ws.editable ? ws.onConnect : undefined}
            onReconnect={ws.editable ? ((oldEdge, connection) => {
              if (!connection.source || !connection.target) return;
              ws.changeEdgeEndpoints(oldEdge, { source: connection.source, target: connection.target });
            }) : undefined}
            onNodesDelete={(deleted) => {
              const first = deleted[0];
              if (first) { ws.setSelectedNodeId(first.id); }
            }}
            onEdgesDelete={ws.onEdgesDelete}
            onNodeClick={(_, node) => { ws.setSelectedNodeId(node.id); ws.setSelectedEdge(null); }}
            onEdgeClick={(_, edge) => { ws.setSelectedNodeId(null); ws.setSelectedEdge(edge); }}
            onPaneClick={() => { ws.setSelectedNodeId(null); ws.setSelectedEdge(null); }}
            onNodeDragStop={(_, node) => {
              ws.moveNode(node.id, node.position);
            }}
            nodesDraggable={ws.editable}
            nodesConnectable={ws.editable}
            edgesReconnectable={ws.editable}
            defaultViewport={{ x: 20, y: 20, zoom: 1 }}
            minZoom={0.2}
            maxZoom={1.6}
            deleteKeyCode={null}
            proOptions={{ hideAttribution: true }}
          >
            <Background gap={22} size={1} color="#3a435c" />
            <Controls showInteractive={false} />
            <MiniMap pannable zoomable nodeColor="var(--graph-edge, var(--link-on-paper))" maskColor="rgba(69,55,37,.14)" />
          </ReactFlow>
        )}
      </div>
    </section>
  );
}
