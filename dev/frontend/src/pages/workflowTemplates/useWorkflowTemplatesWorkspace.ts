import { useEffect, useMemo, useRef, useState } from "react";
import {
  useEdgesState,
  useNodesState,
  type Connection,
  type Edge,
  type ReactFlowInstance,
} from "@xyflow/react";
import {
  api,
  type BoardDraft,
  type Role,
  type TemplateStep,
  type TemplateValidationIssue,
  type WorkflowTemplate,
  type WorkflowTemplateDefinition,
} from "../../api/client";
import { queries } from "../../queries";
import { confirmDialog } from "../../components/dialogs";
import {
  addLoop,
  addStep,
  autoLayout,
  blankDefinition,
  cloneDefinition,
  connectStep,
  disconnectStep,
  meepleKey,
  removeStep,
  usedSlots,
  type TemplateLayout,
} from "../../templates/editorModel";
import { draftWorkbenchReadOnly } from "../../templates/draftView";
import { concreteToV2Definition } from "../../templates/concreteToV2";
import {
  makeEdges,
  makeNodes,
  type DraftMeta,
  type FlowNode,
  type Snap,
} from "./workflowView";
import {
  blankV2Definition,
  isV2Definition,
  validateV2Definition,
} from "../../templates/v2EditorModel";
import {
  canMigrateTemplate,
  isLegacyTemplate,
  migrationNotice,
} from "../../templates/legacyTemplate";

/**
 * 工作流模板页的数据与动作状态。
 *
 * 状态、副作用与 API 调用全部集中在这里，保证拆分视图模块后调用序列不变。
 */
export function useWorkflowTemplatesWorkspace() {
  const [templates, setTemplates] = useState<WorkflowTemplate[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [template, setTemplate] = useState<WorkflowTemplate | null>(null);
  const [definition, setDefinition] = useState<WorkflowTemplateDefinition>(blankDefinition());
  const [layout, setLayout] = useState<TemplateLayout>({});
  const [meta, setMeta] = useState<DraftMeta>({ name: "", description: "", use_mode: "both" });
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<Edge | null>(null);
  const [v2SelectedStepId, setV2SelectedStepId] = useState<string | null>(null);
  const [v2SelectedLogicalStepId, setV2SelectedLogicalStepId] = useState<string | null>(null);
  const [issues, setIssues] = useState<TemplateValidationIssue[]>([]);
  const [past, setPast] = useState<Snap[]>([]);
  const [future, setFuture] = useState<Snap[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [q, setQ] = useState("");
  const [showImport, setShowImport] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [draftSource, setDraftSource] = useState<BoardDraft | null>(null);
  const [draftMapping, setDraftMapping] = useState<Record<string, string>>({});
  const [notice, setNotice] = useState<string | null>(null);
  const [showVersions, setShowVersions] = useState(false);
  const [draftOrigin, setDraftOrigin] = useState<WorkflowTemplateDefinition | null>(null);
  const [showDraftDiff, setShowDraftDiff] = useState(false);
  const flowRef = useRef<ReactFlowInstance<FlowNode, Edge> | null>(null);

  const selectedEdgeId = selectedEdge?.id ?? null;
  const generated = useMemo(() => ({
    nodes: makeNodes(definition, layout, selectedNodeId, issues),
    edges: makeEdges(definition, selectedEdgeId),
  }), [definition, layout, selectedNodeId, issues, selectedEdgeId]);
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>(generated.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(generated.edges);
  // v2 模板用本地校验即时提示；发布仍以服务端校验为准。
  const v2Issues = useMemo(() => (
    isV2Definition(definition) ? validateV2Definition(definition) : []
  ), [definition]);

  useEffect(() => {
    setNodes(generated.nodes);
    setEdges(generated.edges);
  }, [generated, setNodes, setEdges]);

  const clearEditor = () => {
    setTemplate(null);
    setDefinition(blankDefinition());
    setLayout({});
    setMeta({ name: "", description: "", use_mode: "both" });
    setIssues([]);
    setSelectedNodeId(null);
    setSelectedEdge(null);
    setV2SelectedStepId(null);
    setV2SelectedLogicalStepId(null);
    setDraftSource(null);
    setDraftMapping({});
    setDraftOrigin(null);
    setPast([]);
    setFuture([]);
    setDirty(false);
    setShowVersions(false);
    setShowDraftDiff(false);
  };

  const refresh = async (select?: string | null) => {
    const list = await api.listWorkflowTemplates(q || undefined, "active");
    setTemplates(list);
    const target = select === undefined ? template?.id : select;
    if (target && list.some((item) => item.id === target)) {
      await loadTemplate(target);
    } else if (list.length && !select) {
      await loadTemplate(list[0].id);
    } else if (!list.length) {
      clearEditor();
    }
  };

  const loadTemplate = async (id: string) => {
    const data = await api.getWorkflowTemplate(id);
    const version = data.draft || data.published;
    setTemplate(data);
    setDefinition(version?.definition || blankDefinition());
    setLayout(version?.layout || {});
    setIssues(version?.validation || []);
    setMeta({
      name: data.name || "",
      description: data.description || "",
      use_mode: data.use_mode || "both",
    });
    setSelectedNodeId(null);
    setV2SelectedStepId(null);
    setV2SelectedLogicalStepId(null);
    setDraftSource(null);
    setDraftMapping({});
    setPast([]);
    setFuture([]);
    setDirty(false);
    setError(null);
    setNotice(null);
  };

  const loadDraft = async (draftId: string) => {
    const draft = await api.getDraft(draftId);
    if ((draft.kind || "tasks") !== "workflow") {
      throw new Error("该草案不是 workflow 草案");
    }
    // 待审草案是 concrete workflow tree，不能降级成 v1 模板：v1 没有
    // step-level loop.body，保存会覆盖并丢失它。这里只载入只读预览。
    setTemplate(null);
    setDraftSource(draft);
    setDraftOrigin(null);
    setDraftMapping({});
    setDefinition(blankDefinition());
    setLayout({});
    setIssues([]);
    setMeta({ name: draft.goal || "工作流草案", description: "", use_mode: "both" });
    setSelectedNodeId(null);
    setV2SelectedStepId(null);
    setV2SelectedLogicalStepId(null);
    setPast([]);
    setFuture([]);
    setDirty(false);
    setError(null);
    setNotice("草案只读预览：模板工作台不会保存或改写待审草案，请回任务会话审批。");
  };

  useEffect(() => {
    queries.roles().then(setRoles).catch(() => setRoles([]));
    const draftId = new URLSearchParams(window.location.search).get("draft");
    if (draftId) {
      loadDraft(draftId).catch((e) => setError(String(e)));
    } else {
      refresh().catch((e) => setError(String(e)));
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const saveDraftSource = async () => {
    if (!draftSource) return null;
    // 硬守卫：即使 UI 被绕过，也不能用 v1 编辑器写回待审草案。
    const reason = "待审 workflow 草案为只读；请回任务会话审批，模板工作台不会改写草案。";
    setError(reason);
    throw new Error(reason);
  };

  /**
   * 把只读待审草案一次性复制为 v2 模板。
   *
   * 转换只读取 draft.tree，不写回草案；同一 Role 复用同一 Meeple slot。
   * 无法在 v2 表达（artifact cycles/预置 cycle）时明确报错，不降级 v1。
   */
  const copyDraftToV2 = async () => {
    if (!draftSource) return;
    setBusy(true); setError(null);
    try {
      const { definition: v2Definition, warnings } =
        concreteToV2Definition(draftSource.tree);
      const created = await api.createWorkflowTemplate({
        name: `${meta.name || "工作流草案"} · v2 模板`,
        description: meta.description || "",
        definition: v2Definition as unknown as WorkflowTemplateDefinition,
        layout: {},
        use_mode: meta.use_mode,
      });
      await refresh(created.id);
      setNotice(warnings.length
        ? `已复制为 v2 模板；待审草案保持不变。提示：${warnings.join("；")}`
        : "已复制为 v2 模板；待审草案保持不变。");
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };

  const saveAsTemplate = async () => {
    if (draftWorkbenchReadOnly(draftSource)) {
      const reason = "待审 workflow 草案只读，不能另存为 v1 模板；请使用「复制为 v2 模板」。";
      setError(reason);
      throw new Error(reason);
    }
    setBusy(true); setError(null);
    try {
      const created = await api.createWorkflowTemplate({
        name: `${meta.name || "工作流草案"} · 模板`,
        description: meta.description || "",
        definition, layout, use_mode: meta.use_mode,
      });
      await refresh(created.id);
      setNotice("已另存为模板草稿。");
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };

  const snapshot = (): Snap => ({ definition: cloneDefinition(definition), layout: { ...layout } });
  const pushHistory = () => {
    setPast((items) => [...items.slice(-99), snapshot()]);
    setFuture([]);
  };
  const commit = (nextDefinition: WorkflowTemplateDefinition,
                  nextLayout: TemplateLayout = layout) => {
    pushHistory();
    setDefinition(nextDefinition);
    setLayout(nextLayout);
    setSelectedEdge(null);
    setDirty(true);
  };
  const changeDefinition = (next: WorkflowTemplateDefinition) => {
    setDefinition(next);
    setDirty(true);
  };
  const undo = () => {
    const prev = past[past.length - 1];
    if (!prev) return;
    setFuture((items) => [snapshot(), ...items]);
    setPast((items) => items.slice(0, -1));
    setDefinition(prev.definition);
    setLayout(prev.layout);
    setSelectedEdge(null);
    setNotice(null);
    setDirty(true);
  };
  const redo = () => {
    const next = future[0];
    if (!next) return;
    setPast((items) => [...items, snapshot()]);
    setFuture((items) => items.slice(1));
    setDefinition(next.definition);
    setLayout(next.layout);
    setSelectedEdge(null);
    setNotice(null);
    setDirty(true);
  };

  const selectedStep = definition.steps?.find((step) => step.id === selectedNodeId) || null;
  const selectedLoop = selectedStep?.kind === "plan_slices" && definition.loop?.from === selectedStep.id
    ? definition.loop : null;

  const onConnect = (connection: Connection) => {
    if (!connection.source || !connection.target) return;
    connectNodes(connection.source, connection.target);
  };
  const onEdgesDelete = (deleted: Edge[]) => {
    let next = cloneDefinition(definition);
    for (const edge of deleted) {
      const data = edge.data as { kind?: string; source?: string; target?: string } | undefined;
      if (data?.kind === "dependency" && data.source && data.target) {
        next = disconnectStep(next, data.source, data.target);
      } else if (data?.kind === "reject" && data.source && data.target) {
        const step = next.steps.find((item) => item.id === data.source);
        if (step) step.on_reject = (step.on_reject || []).filter((id) => id !== data.target);
      }
    }
    commit(next);
  };

  const addNewStep = (kind: TemplateStep["kind"] = "task") => {
    if (isLegacyTemplate(template)) return;
    const next = addStep(definition, kind);
    const nextLayout = autoLayout(next);
    commit(next, nextLayout);
    setSelectedNodeId(next.steps[next.steps.length - 1]?.id || null);
  };
  const addNewLoop = () => {
    // v1 legacy 模板只读：不再触发「模板只能有一个切片计划节点」等 legacy 限制。
    if (isLegacyTemplate(template)) return;
    try {
      const next = addLoop(definition);
      const plan = next.steps.find((step) => step.kind === "plan_slices");
      commit(next, autoLayout(next));
      setSelectedNodeId(plan?.id || null);
    } catch (e) {
      setError(String(e));
    }
  };
  const deleteEdge = (edge: Edge) => {
    const data = edge.data as { kind?: string; source?: string; target?: string } | undefined;
    if (data?.kind === "dependency" && data.source && data.target) {
      commit(disconnectStep(definition, data.source, data.target));
      return;
    }
    if (data?.kind === "reject" && data.source && data.target) {
      const next = cloneDefinition(definition);
      const step = next.steps.find((item) => item.id === data.source);
      if (step) step.on_reject = (step.on_reject || []).filter((id) => id !== data.target);
      commit(next);
    }
  };

  const deleteSelected = async () => {
    if (!selectedNodeId) return;
    const dependents = (definition.steps || []).filter((step) =>
      (step.depends_on || []).includes(selectedNodeId)
      || (step.on_reject || []).includes(selectedNodeId));
    if (dependents.length) {
      const ok = await confirmDialog({
        title: "删除该节点？",
        message: `该节点被 ${dependents.length} 个节点依赖，确定删除？`,
        confirmLabel: "删除节点",
        danger: true,
      });
      if (!ok) return;
    }
    const next = removeStep(definition, selectedNodeId);
    commit(next, autoLayout(next));
    setSelectedNodeId(null);
  };

  const connectNodes = (source: string, target: string) => {
    const targetStep = definition.steps.find((step) => step.id === target);
    if ((targetStep?.depends_on || []).includes(source)) {
      setNotice(`${target} 已经依赖 ${source}，无需重复连接`);
      return;
    }
    try {
      const next = connectStep(definition, source, target);
      commit(next);
      setNotice(`已建立依赖：${source} → ${target}`);
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    }
  };

  const changeEdgeEndpoints = (edge: Edge, patch: { source?: string; target?: string }) => {
    const data = edge.data as { kind?: string; source?: string; target?: string } | undefined;
    if (!data?.source || !data.target) return;
    const source = patch.source || data.source;
    const target = patch.target || data.target;
    if (source === target) {
      setError("边的起点和终点不能相同");
      return;
    }
    try {
      if (data.kind === "dependency") {
        let next = disconnectStep(definition, data.source, data.target);
        next = connectStep(next, source, target);
        commit(next);
      } else {
        const next = cloneDefinition(definition);
        const oldSource = next.steps.find((step) => step.id === data.source);
        if (oldSource) oldSource.on_reject = (oldSource.on_reject || []).filter((id) => id !== data.target);
        const newSource = next.steps.find((step) => step.id === source);
        if (!newSource) throw new Error("打回边来源节点不存在");
        newSource.on_reject = [...new Set([...(newSource.on_reject || []), target])];
        commit(next);
      }
      setNotice(`已更新连线：${source} → ${target}`);
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    }
  };

  const removeDependency = (source: string, target: string) => {
    commit(disconnectStep(definition, source, target));
  };

  const applyLayout = () => {
    commit(definition, autoLayout(definition));
  };

  // React Flow 的删除键只能整体禁用，否则删除节点会绕过 definition/撤销栈；
  // 这里只接管画布上的 Delete/Backspace，并避开输入控件。
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Delete" && event.key !== "Backspace") return;
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, [contenteditable='true']")) return;
      if (selectedEdge) {
        event.preventDefault();
        deleteEdge(selectedEdge);
      } else if (selectedNodeId) {
        event.preventDefault();
        deleteSelected();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  const saveDraft = async (): Promise<WorkflowTemplate | null> => {
    if (!template) return null;
    const saved = await api.saveWorkflowTemplateDraft(template.id, {
      definition, layout, name: meta.name, description: meta.description,
      use_mode: meta.use_mode, base_revision: template.draft?.revision,
    });
    setTemplate(saved);
    setIssues(saved.draft?.validation || []);
    setDirty(false);
    setTemplates((items) => items.map((item) => item.id === saved.id ? { ...item, name: saved.name, updated_at: saved.updated_at } : item));
    return saved;
  };
  const onSave = async () => {
    if (draftSource) {
      setError("待审 workflow 草案为只读；请回任务会话审批，模板工作台不会改写草案。");
      return;
    }
    setBusy(true); setError(null);
    try {
      await saveDraft();
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  const onValidate = async () => {
    if (!template) return;
    setBusy(true); setError(null);
    try {
      const result = await api.validateWorkflowTemplate(template.id, { definition, layout });
      setIssues(result.issues || []);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  const onPublish = async () => {
    if (!template) return;
    setBusy(true); setError(null);
    try {
      if (dirty) await saveDraft();
      const published = await api.publishWorkflowTemplate(template.id);
      setTemplate(published);
      setIssues(published.published?.validation || []);
      setDirty(false);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  const createBlank = async () => {
    setBusy(true); setError(null);
    try {
      // 新建模板使用 v2（Meeple/Logical Step）；旧模板仍按 schema_version 只读兼容。
      const created = await api.createWorkflowTemplate({
        name: "新工作流模板",
        definition: blankV2Definition() as unknown as WorkflowTemplateDefinition,
      });
      await refresh(created.id);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };

  const hasSelection = Boolean(template || draftSource);
  const archived = template?.status === "archived";
  // v1 legacy 模板只读；迁移到 v2 必须由人显式触发，绝不自动改写。
  const legacy = Boolean(template && !draftSource && isLegacyTemplate(template));
  // 待审草案只读：v1 编辑会降级 concrete tree 并丢失 step.loop.body。
  const editable = Boolean(!draftSource && template && !archived && !legacy);
  const canMigrate = Boolean(
    template && !draftSource && canMigrateTemplate(template));
  const migrateToV2 = async () => {
    if (!template || !canMigrateTemplate(template)) {
      setError("只有 v1 legacy 模板需要迁移到 v2。");
      return;
    }
    const ok = await confirmDialog({
      title: "迁移到 v2 模板？",
      message: "将在当前模板下创建 v2 草稿：legacy role_slots/role_slot 转为 "
        + "Meeple，顶层六阶段 loop 转为 Logical Steps，plan_slices 转为 "
        + "split_plan。已发布 v1 版本保持不变；迁移失败不会修改现有 v1 定义。"
        + "迁移后请检查提示并发布。",
      confirmLabel: "迁移到 v2",
    });
    if (!ok) return;
    setBusy(true); setError(null);
    try {
      const migrated = await api.migrateWorkflowTemplateToV2(
        template.id, template.draft?.revision);
      await loadTemplate(migrated.id);
      setNotice(migrationNotice(migrated.migration_warnings || []));
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  const inUse = Boolean(
    (template?.active_workflow_count ?? 0) + (template?.active_seed_count ?? 0));
  const onDeleteTemplate = async () => {
    if (!template || busy) return;
    const name = template.name;
    const versions = template.versions?.length ?? 0;
    const usage = template.usage_count ?? 0;
    const warnings = [
      `将永久删除「${name}」及其全部 ${versions} 个历史版本。`,
      template.published_version
        ? `已发布 v${template.published_version} 将不能再套用、对比或回滚。` : "",
      template.draft ? `未发布草稿 rev${template.draft.revision} 和当前未保存修改将一并丢弃。` : "",
      usage ? `该模板已被 ${usage} 条历史 workflow 使用；历史 workflow 保留，但模板关联将失效。` : "",
      template.use_mode !== "manual"
        ? "引用该模板作为 Cindy 规划种子的任务将不再读取此骨架。" : "",
      template.source_kind !== "manual"
        ? "该模板由工作流/草案导入，删除后需重新导入来源才能恢复。" : "",
      "此操作不可恢复；正在运行的 workflow 不会被终止。",
    ].filter(Boolean);
    const ok = await confirmDialog({
      title: "删除工作流模板？",
      message: warnings.join("\n"),
      confirmLabel: "删除模板",
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    setError(null);
    try {
      await api.deleteWorkflowTemplate(template.id);
      clearEditor();
      await refresh(null);
      setNotice(`已删除模板「${name}」。`);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const rollbackVersion = async (version: number) => {
    if (!template) return;
    setBusy(true); setError(null);
    try {
      await api.rollbackWorkflowTemplate(template.id, version);
      await loadTemplate(template.id);
      setShowVersions(false);
      setNotice(`已从 v${version} 创建回滚草稿，发布前仍可继续调整。`);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };

  const changeMeta = (patch: Partial<DraftMeta>) => {
    setMeta((m) => ({ ...m, ...patch }));
    setDirty(true);
  };
  const deleteSlot = (key: string) => {
    if (usedSlots(definition).includes(key)) {
      setError(`Meeple ${key} 仍被步骤使用，不能删除`);
      return;
    }
    changeDefinition({
      ...definition,
      role_slots: definition.role_slots.filter((slot) => slot.key !== key),
    });
  };
  const addSlot = (label: string, role: string) => {
    changeDefinition({
      ...definition,
      role_slots: [...definition.role_slots, {
        key: meepleKey(role), label, role,
      }],
    });
  };
  const initFlow = (instance: ReactFlowInstance<FlowNode, Edge>) => {
    flowRef.current = instance;
  };
  const fitView = () => {
    flowRef.current?.fitView({
      padding: 0.12, maxZoom: 1, minZoom: 0.25, duration: 220,
    });
  };
  const moveNode = (id: string, position: { x: number; y: number }) => {
    if (!editable) return;
    setLayout((prev) => ({ ...prev, [id]: { x: position.x, y: position.y } }));
    setDirty(true);
  };

  return {
    templates,
    roles,
    template,
    definition,
    layout,
    meta,
    selectedNodeId,
    setSelectedNodeId,
    selectedEdge,
    setSelectedEdge,
    v2SelectedStepId,
    setV2SelectedStepId,
    v2SelectedLogicalStepId,
    setV2SelectedLogicalStepId,
    v2Issues,
    issues,
    past,
    future,
    error,
    setError,
    busy,
    q,
    setQ,
    showImport,
    setShowImport,
    dirty,
    draftSource,
    draftMapping,
    setDraftMapping,
    notice,
    setNotice,
    showVersions,
    setShowVersions,
    draftOrigin,
    showDraftDiff,
    setShowDraftDiff,
    nodes,
    edges,
    onNodesChange,
    onEdgesChange,
    refresh,
    loadTemplate,
    loadDraft,
    saveDraftSource,
    copyDraftToV2,
    saveAsTemplate,
    commit,
    changeDefinition,
    changeMeta,
    undo,
    redo,
    selectedStep,
    selectedLoop,
    onConnect,
    onEdgesDelete,
    addNewStep,
    addNewLoop,
    deleteEdge,
    deleteSelected,
    connectNodes,
    changeEdgeEndpoints,
    removeDependency,
    applyLayout,
    onSave,
    onValidate,
    onPublish,
    createBlank,
    hasSelection,
    archived,
    legacy,
    canMigrate,
    migrateToV2,
    editable,
    inUse,
    onDeleteTemplate,
    rollbackVersion,
    deleteSlot,
    addSlot,
    initFlow,
    fitView,
    moveNode,
  };
}

export type WorkflowTemplatesWorkspace = ReturnType<typeof useWorkflowTemplatesWorkspace>;
