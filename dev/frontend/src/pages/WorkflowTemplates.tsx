import type { WorkflowTemplate } from "../api/client";
import { PageHeader } from "../components/ui";
import { Icon } from "../components/Icon";
import { DraftWorkflowView } from "../components/DraftWorkflowView";
import { DraftDiffDialog, ImportDialog, VersionDialog } from "./workflowTemplates/WorkflowDialogs";
import { WorkflowEditor } from "./workflowTemplates/WorkflowEditor";
import { WorkflowInspector } from "./workflowTemplates/WorkflowInspector";
import { TemplateV2Editor, TemplateV2Inspector } from "./workflowTemplates/TemplateV2Studio";
import { useWorkflowTemplatesWorkspace } from "./workflowTemplates/useWorkflowTemplatesWorkspace";
import { isV2Definition } from "../templates/v2EditorModel";
import { templateBadgeLabel } from "../templates/legacyTemplate";

export function WorkflowTemplates() {
  const ws = useWorkflowTemplatesWorkspace();
  const v2 = isV2Definition(ws.definition);
  const isDraft = Boolean(ws.draftSource);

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
        <span className={`wft-generation-badge ${item.legacy ? "legacy" : "v2"}`}>
          {templateBadgeLabel(item)}
        </span>
        {" "}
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
        subtitle="从 Cindy 的 workflow 或草案导入，编辑步骤/依赖/loop，发布后用于任务规划或人工套用；v1 legacy 模板只读，可显式迁移到 v2。"
      />
      {ws.error && <p className="error">{ws.error}</p>}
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

        {isDraft ? (
          <section className="wft-canvas-wrap">
            <div className="wft-toolbar">
              <div className="wft-toolbar-row wft-toolbar-main">
                <span className="wft-name">{ws.draftSource?.goal || "待审工作流草案"}</span>
                <span className="wft-dirty">只读预览</span>
                <span className="wft-toolbar-spacer" />
                <button type="button" className="small"
                  onClick={() => ws.copyDraftToV2()}
                  disabled={ws.busy || !ws.draftSource}
                  title="一次性复制为 v2 模板；不会改写待审草案">
                  复制为 v2 模板
                </button>
              </div>
            </div>
            {ws.notice && <p className="muted wft-notice">{ws.notice}</p>}
            <div className="wft-canvas" style={{ overflow: "auto", padding: 12 }}>
              <p className="muted">
                待审草案只读：请在任务会话中审批。可复制为 v2 模板（Meeple /
                Logical Step）；模板工作台不会保存或改写 loop.body。
              </p>
              {ws.draftSource && <DraftWorkflowView tree={ws.draftSource.tree} />}
            </div>
          </section>
        ) : v2 ? <TemplateV2Editor ws={ws} /> : <WorkflowEditor ws={ws} />}

        <aside className="wft-inspector">
          {isDraft ? (
            <p className="muted" style={{ padding: 12 }}>
              草案审查在任务会话完成；此处不提供编辑、保存或发布。
            </p>
          ) : (
            <div style={!ws.editable && ws.template ? { pointerEvents: "none", opacity: 0.62 } : undefined}>
              {v2 ? <TemplateV2Inspector ws={ws} /> : <WorkflowInspector ws={ws} />}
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
