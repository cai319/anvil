import { useCallback, useEffect, useMemo, useRef, useState } from "react";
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
} from "../../../app/api";
import { previewLegacyTemplate } from "../api/workflowTemplates";
import { queries } from "../../../app/queries";
import { confirmDialog } from "../../../shared/ui/dialogs";
import {
  addLoop,
  addStep,
  autoLayout,
  blankDefinition,
  cloneDefinition,
  compileTemplate,
  connectStep,
  definitionFromConcrete,
  disconnectStep,
  meepleKey,
  removeStep,
  usedSlots,
  type TemplateLayout,
} from "../model/editorModel";
import {
  makeEdges,
  makeNodes,
  type DraftMeta,
  type FlowNode,
  type Snap,
} from "../model/workflowView";
import {
  compilePersistedTemplate,
  definitionFromPersistedTemplate,
  isPersistedTemplateRoot,
  normalizeMeepleKey,
} from "../model/templateGraphModel";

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
  // 编辑 Template/Meeple 图形模型时保留持久化根上的扩展字段，保存时原样写回。
  const [templateOriginal, setTemplateOriginal] = useState<Record<string, unknown> | null>(null);
  const flowRef = useRef<ReactFlowInstance<FlowNode, Edge> | null>(null);

  const selectedEdgeId = selectedEdge?.id ?? null;
  const generated = useMemo(() => ({
    nodes: makeNodes(definition, layout, selectedNodeId, issues),
    edges: makeEdges(definition, selectedEdgeId),
  }), [definition, layout, selectedNodeId, issues, selectedEdgeId]);
  const [nodes, setNodes, onNodesChange] = useNodesState<FlowNode>(generated.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(generated.edges);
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
    setDraftSource(null);
    setDraftMapping({});
    setDraftOrigin(null);
    setTemplateOriginal(null);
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
    const rawDefinition = version?.definition;
    const graphDefinition = rawDefinition && isPersistedTemplateRoot(rawDefinition)
      ? definitionFromPersistedTemplate(rawDefinition)
      : null;
    setTemplate(data);
    setDefinition(graphDefinition?.definition
      ?? (rawDefinition ? previewLegacyTemplate(rawDefinition) : blankDefinition()));
    setTemplateOriginal(graphDefinition ? rawDefinition! : null);
    setLayout(version?.layout || {});
    setIssues(version?.validation || []);
    setMeta({
      name: data.name || "",
      description: data.description || "",
      use_mode: data.use_mode || "both",
    });
    setSelectedNodeId(null);
    setSelectedEdge(null);
    setDraftSource(null);
    setDraftMapping(graphDefinition?.mapping || {});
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
    const rawTree = draft.tree as Record<string, unknown>;
    const templateConverted = isPersistedTemplateRoot(rawTree)
      ? definitionFromPersistedTemplate(rawTree)
      : null;
    const converted = templateConverted
      ? { definition: templateConverted.definition, roleMapping: templateConverted.mapping }
      : definitionFromConcrete(draft.tree);
    setTemplate(null);
    setDraftSource(draft);
    setTemplateOriginal(templateConverted ? rawTree : null);
    setDraftOrigin(converted.definition);
    setDraftMapping(converted.roleMapping);
    setDefinition(converted.definition);
    setLayout(autoLayout(converted.definition));
    setIssues([]);
    setMeta({ name: draft.goal || "工作流草案", description: "", use_mode: "both" });
    setSelectedNodeId(null);
    setSelectedEdge(null);
    setPast([]);
    setFuture([]);
    setDirty(false);
    setError(null);
    setNotice("草案模式：保存只更新待审草案，不会直接启动。");
  };

  const reloadRoles = useCallback(
    () => queries.roles()
      .then((rows) => {
        setRoles(rows);
        setError(null);
      })
      .catch((e) => setError(String(e))),
    [],
  );

  useEffect(() => {
    void reloadRoles();
    const draftId = new URLSearchParams(window.location.search).get("draft");
    if (draftId) {
      loadDraft(draftId).catch((e) => setError(String(e)));
    } else {
      refresh().catch((e) => setError(String(e)));
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const exportDefinition = (forDraft = false): Record<string, unknown> => (
    templateOriginal
      ? compilePersistedTemplate(definition, draftMapping, templateOriginal, { forDraft })
      : compileTemplate(definition, draftMapping) as Record<string, unknown>
  );

  const saveDraftSource = async () => {
    if (!draftSource) return null;
    // Preserve task-specific decisions across graph edits, including legacy drafts.
    const { quality_review_plan, quality_review_refs } = draftSource.tree;
    const tree = {
      ...(templateOriginal ? exportDefinition(true) : compileTemplate(definition, draftMapping)),
      ...(quality_review_plan && { quality_review_plan }),
      ...(quality_review_refs && { quality_review_refs }),
    };
    const updated = await api.updateDraft(draftSource.id, { tree });
    setDraftSource(updated);
    if (templateOriginal) setTemplateOriginal(updated.tree as Record<string, unknown>);
    setDirty(false);
    setNotice("草案已更新；仍在收件箱等待人工审批，不会自动启动。");
    return updated;
  };

  const saveAsTemplate = async () => {
    if (!draftSource) return;
    setBusy(true); setError(null);
    try {
      const name = `${meta.name || "工作流草案"} · 模板`;
      if (!templateOriginal && dirty) throw new Error("请先保存工作流草案，再另存为 v2 模板。");
      const templateDefinition = templateOriginal ? exportDefinition(false) : null;
      if (templateDefinition) delete templateDefinition.meeple_role_binding;
      const created = templateDefinition
        ? await api.createWorkflowTemplate({
          name, description: meta.description || "",
          definition: templateDefinition, layout, use_mode: meta.use_mode,
        })
        : await api.importWorkflowTemplate("draft", draftSource.id, name);
      await refresh(created.id);
      setNotice(["已另存为模板草稿。", ...(created.warnings || [])].join(" "));
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };

  const archived = template?.status === "archived";
  const legacy = Boolean(template && !templateOriginal);
  const editable = Boolean(draftSource || (template && !archived && !legacy));
  const migrateLegacy = async () => {
    if (!template || !legacy || archived || busy) return;
    if (!await confirmDialog({
      title: "迁移到 v2 草稿？",
      message: "会新增 v2 草稿，原稿保留在版本历史中。请复核角色、验收及反馈规则后再发布。",
      confirmLabel: "生成 v2 草稿",
    })) return;
    setBusy(true); setError(null);
    try {
      const migrated = await api.migrateWorkflowTemplate(template.id, template.draft?.revision);
      await loadTemplate(template.id);
      setNotice(["已生成 v2 草稿，请核对角色与步骤后再发布。", ...(migrated.migration_warnings || [])].join(" "));
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };

  const snapshot = (): Snap => ({ definition: cloneDefinition(definition), layout: { ...layout } });
  const pushHistory = () => {
    setPast((items) => [...items.slice(-99), snapshot()]);
    setFuture([]);
  };
  const commit = (nextDefinition: WorkflowTemplateDefinition,
                  nextLayout: TemplateLayout = layout) => {
    if (!editable) return;
    pushHistory();
    setDefinition(nextDefinition);
    setLayout(nextLayout);
    setSelectedEdge(null);
    setDirty(true);
  };
  const changeDefinition = (next: WorkflowTemplateDefinition) => {
    if (!editable) return;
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
    const next = addStep(definition, kind);
    const nextLayout = autoLayout(next);
    commit(next, nextLayout);
    setSelectedNodeId(next.steps[next.steps.length - 1]?.id || null);
  };
  const addNewLoop = () => {
    try {
      const next = addLoop(definition);
      const plan = next.steps[next.steps.length - 1];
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
      if (event.key === "Escape" && !event.defaultPrevented && !event.isComposing &&
          !document.querySelector("dialog[open]") &&
          !(event.target as HTMLElement)?.closest?.("input, textarea, select, [contenteditable='true']")) {
        setSelectedNodeId(null);
        setSelectedEdge(null);
        return;
      }
      if (!editable || (event.key !== "Delete" && event.key !== "Backspace")) return;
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
    if (!template || !editable) return null;
    const saved = await api.saveWorkflowTemplateDraft(template.id, {
      definition: exportDefinition(false),
      layout, name: meta.name, description: meta.description,
      use_mode: meta.use_mode, base_revision: template.draft?.revision,
    });
    setTemplate(saved);
    setIssues(saved.draft?.validation || []);
    setDirty(false);
    setTemplates((items) => items.map((item) => item.id === saved.id ? { ...item, name: saved.name, updated_at: saved.updated_at } : item));
    return saved;
  };
  const onSave = async () => {
    setBusy(true); setError(null);
    try {
      if (draftSource) await saveDraftSource();
      else await saveDraft();
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  const onValidate = async () => {
    if (!template) return;
    setBusy(true); setError(null);
    try {
      const result = await api.validateWorkflowTemplate(template.id, {
        definition: legacy ? (template.draft || template.published)?.definition : exportDefinition(false), layout,
      });
      setIssues(result.issues || []);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  const onPublish = async () => {
    if (!template || !editable) return;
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
      const created = await api.createWorkflowTemplate({
        name: "新工作流模板",
        definition: { schema_version: 2, meeple_slots: [], steps: [] },
      });
      await refresh(created.id);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };

  const hasSelection = Boolean(template || draftSource);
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
      slots: definition.slots.filter((slot) => slot.key !== key),
    });
  };
  const addSlot = (label: string, role: string) => {
    const key = templateOriginal ? normalizeMeepleKey(meepleKey(role)) : meepleKey(role);
    if (templateOriginal) {
      setDraftMapping((current) => ({ ...current, [key]: role }));
    }
    changeDefinition({
      ...definition,
      slots: [...definition.slots, {
        key, label, role,
        ...(templateOriginal ? { defaultRole: role } : {}),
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
    viewportNodes: generated.nodes,
    edges,
    onNodesChange,
    onEdgesChange,
    refresh,
    reloadRoles,
    loadTemplate,
    loadDraft,
    saveDraftSource,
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
    migrateLegacy,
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
