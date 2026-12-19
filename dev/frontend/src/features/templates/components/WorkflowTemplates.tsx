import { useEffect, useRef } from "react";
import type { WorkflowTemplate } from "../../../app/api";
import { PageHeader } from "../../../shared/ui/ui";
import { Icon } from "../../../shared/ui/Icon";
import { DraftDiffDialog, ImportDialog, VersionDialog } from "./workflowTemplates/WorkflowDialogs";
import { DraftWorkflowView } from "../../workflow/components/DraftWorkflowView";
import { WorkflowEditor } from "./workflowTemplates/WorkflowEditor";
import { WorkflowInspector } from "./workflowTemplates/WorkflowInspector";
import { useWorkflowTemplatesWorkspace } from "../hooks/useWorkflowTemplatesWorkspace";
import { isTemplateDraftTree } from "../model/draftView";

export function WorkflowTemplates() {
  const ws = useWorkflowTemplatesWorkspace();
  // v2 模板实现已移除；遇到历史/外部 v2 数据时明确拒绝，不静默降级。
  const unsupportedV2 = ws.definition.schema_version === 2
    || ws.template?.schema_version === 2
    || isTemplateDraftTree(ws.draftSource?.tree);
  const inspectorRef = useRef<HTMLDivElement>(null);
  // 只读模板：除了降低视觉权重，还要把整块 inspector 移出键盘 Tab 顺序。
  useEffect(() => {
    inspectorRef.current?.toggleAttribute("inert", !ws.editable && Boolean(ws.template));
  }, [ws.editable, ws.template]);

  const filtered = ws.templates.filter((item) => {
    if (!ws.q.trim()) return true;
    const text = `${item.name} ${item.description}`.toLowerCase();
    return text.includes(ws.q.trim().toLowerCase());
  });
  const renderTemplateItem = (item: WorkflowTemplate) => (
    <button
      key={item.id}
      className={`wft-template-item ${ws.template?.id === item.id ? "active" : ""}`}
      title={item.description ? `${item.name}\n${item.description}` : item.name}
      onClick={() => ws.loadTemplate(item.id).catch((e) => ws.setError(String(e)))}
    >
      <span className="wft-template-name">{item.name}</span>
      <span className="wft-template-meta">
        {item.schema_version === 2 ? "不支持 v2 · " : ""}
        {item.published_version ? `v${item.published_version}` : "未发布"}
        {item.has_draft ? " · 草稿" : ""}
        {item.use_mode === "seed" ? " · 规划种子" : item.use_mode === "manual" ? " · 人工套用" : " · 通用"}
      </span>
      <span className="muted wft-template-desc">{item.description || "无描述"}</span>
    </button>
  );

  return (
    <div className="templates-page">
      <PageHeader
        kicker="TEMPLATES"
        title="工作流模板"
        subtitle="从 Cindy 的 workflow 或草案导入，编辑步骤/依赖/loop，发布后用于任务规划或人工套用。"
      />
      {ws.error && (
        <p className="error" role="alert">
          {ws.error}{" "}
          <button
            type="button"
            className="small"
            onClick={() => {
              ws.setError(null);
              void ws.reloadRoles();
              void ws.refresh().catch((e) => ws.setError(String(e)));
            }}
          >
            重试
          </button>
        </p>
      )}
      <div className="templates-studio">
        <aside className="wft-library">
          <div className="wft-library-head">
            <div className="wft-search">
              <Icon name="search" size={13} />
              <input value={ws.q} onChange={(e) => ws.setQ(e.target.value)}
                placeholder="搜索模板…" aria-label="搜索模板" />
              {ws.q && (
                <button type="button" className="wft-search-clear"
                  onClick={() => ws.setQ("")} aria-label="清除搜索" title="清除搜索">
                  <Icon name="x" size={11} />
                </button>
              )}
            </div>
            <div className="wft-library-actions">
              <button type="button" className="wft-action" onClick={ws.createBlank}
                disabled={ws.busy} title="新建模板">
                <Icon name="plus" size={13} /><span>新建</span>
              </button>
              <button type="button" className="wft-action" onClick={() => ws.setShowImport(true)}
                disabled={ws.busy} title="导入模板">
                <Icon name="file-text" size={13} /><span>导入</span>
              </button>
            </div>
          </div>
          <div className="wft-template-list">
            {filtered.length === 0 && <p className="muted">暂无模板。新建空白模板，或从任务 workflow / 草案导入。</p>}
            {filtered.map(renderTemplateItem)}
          </div>
        </aside>

        {unsupportedV2 ? (
          <section className="wft-canvas-wrap">
            <div className="wft-canvas" style={{ padding: 24 }}>
              <p className="error">
                该模板使用 schema_version=2（Meeple / Logical Step）；v2 模板在此页只读展示。
              </p>
              <p className="muted">
                请在任务审批页审阅并批准/驳回 Template 草案；v2 数据不会被自动改写。
              </p>
              <div className="card" style={{ marginTop: 12 }}>
                <DraftWorkflowView
                  tree={ws.draftSource?.tree ?? ws.definition}
                  matrix={ws.draftSource?.evidence_coverage_matrix}
                />
              </div>
            </div>
          </section>
        ) : <WorkflowEditor ws={ws} />}

        <aside className="wft-inspector">
          {unsupportedV2 ? (
            <p className="muted" style={{ padding: 12 }}>v2 模板不支持编辑或发布。</p>
          ) : (
            <div ref={inspectorRef}
              style={!ws.editable && ws.template ? { pointerEvents: "none", opacity: 0.62 } : undefined}>
              <WorkflowInspector ws={ws} />
            </div>
          )}
        </aside>
      </div>

      {ws.showImport && (
        <ImportDialog
          onClose={() => ws.setShowImport(false)}
          onImported={async (id, warnings) => {
            ws.setShowImport(false);
            await ws.refresh(id);
            if (warnings?.length) ws.setNotice(`导入提示：${warnings.join("；")}`);
          }}
        />
      )}
      {ws.showVersions && ws.template && (
        <VersionDialog
          template={ws.template}
          onClose={() => ws.setShowVersions(false)}
          onRollback={ws.rollbackVersion}
        />
      )}
      {ws.showDraftDiff && ws.draftOrigin && (
        <DraftDiffDialog
          origin={ws.draftOrigin}
          definition={ws.definition}
          onClose={() => ws.setShowDraftDiff(false)}
        />
      )}
    </div>
  );
}
