import { useLayoutEffect, useRef } from "react";
import type { WorkflowTemplate } from "../../../app/api";
import { PageHeader } from "../../../shared/ui/ui";
import { Icon } from "../../../shared/ui/Icon";
import { DraftDiffDialog, ImportDialog, VersionDialog } from "./workflowTemplates/WorkflowDialogs";
import { WorkflowEditor } from "./workflowTemplates/WorkflowEditor";
import { WorkflowInspector } from "./workflowTemplates/WorkflowInspector";
import { useWorkflowTemplatesWorkspace } from "../hooks/useWorkflowTemplatesWorkspace";

export function WorkflowTemplates() {
  const ws = useWorkflowTemplatesWorkspace();
  const inspectorRef = useRef<HTMLElement>(null);
  const focused = Boolean(ws.selectedStep || ws.selectedEdge);
  useLayoutEffect(() => {
    if (inspectorRef.current) inspectorRef.current.scrollTop = 0;
  }, [ws.template?.id, ws.draftSource?.id, ws.selectedStep?.id, ws.selectedEdge?.id]);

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
        subtitle="选择步骤或连线编辑属性，点击画布空白处返回工作流设置。"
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

        <WorkflowEditor ws={ws} />

        <aside className="wft-inspector" ref={inspectorRef} aria-label="工作流属性">
          {ws.hasSelection ? <>
            <header className="wft-scope">
              <strong>{ws.selectedStep ? "步骤 · " + ws.selectedStep.id : ws.selectedEdge ? "连线属性" : "工作流设置"}</strong>
              {!ws.editable && <span className="muted">只读</span>}
              {focused && <button className="small" onClick={() => {
                ws.setSelectedNodeId(null);
                ws.setSelectedEdge(null);
              }}>返回工作流{ws.issues.length > 0 && " · " + ws.issues.length + " 项校验提示"}</button>}
            </header>
            <WorkflowInspector ws={ws} />
          </> : <p className="muted">选择或新建模板后，在这里配置工作流。</p>}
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
