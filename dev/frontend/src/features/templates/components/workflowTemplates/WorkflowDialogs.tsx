import { useEffect, useState } from "react";
import {
  api,
  type WorkflowTemplate,
  type WorkflowTemplateDefinition,
} from "../../../../app/api";
import { Icon } from "../../../../shared/ui/Icon";
import { confirmDialog } from "../../../../shared/ui/dialogs";
import { previewLegacyTemplate } from "../../api/workflowTemplates";
import { definitionFromPersistedTemplate, isPersistedTemplateRoot } from "../../model/templateGraphModel";
import { diffTemplate, type TemplateDiffLine } from "../../model/templateDiff";

/** 草案原稿与当前定义的差异对话框。 */
export function DraftDiffDialog({ origin, definition, onClose }: {
  origin: WorkflowTemplateDefinition;
  definition: WorkflowTemplateDefinition;
  onClose: () => void;
}) {
  return (
    <div className="modal-overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal wft-version-modal modal-flex" role="dialog" aria-modal="true">
        <div className="modal-head">
          <h2>草案 · 原稿与当前修改</h2>
          <button className="modal-close" onClick={onClose} aria-label="关闭">
            <Icon name="x" size={12} />
          </button>
        </div>
        <div className="modal-flex-body">
        <div className="wft-diff">
          {diffTemplate(origin, definition).length === 0
            ? <p className="muted">尚未修改原稿。</p>
            : (
              <ul>
                {diffTemplate(origin, definition).map((line, i) => (
                  <li key={i} className={line.kind}>{line.text}</li>
                ))}
              </ul>
            )}
        </div>
        </div>
      </div>
    </div>
  );
}

function preview(raw: Record<string, unknown> | null) {
  if (!raw) return null;
  return isPersistedTemplateRoot(raw)
    ? definitionFromPersistedTemplate(raw).definition
    : previewLegacyTemplate(raw);
}

export function VersionDialog({ template, onClose, onRollback }: {
  template: WorkflowTemplate;
  onClose: () => void;
  onRollback: (version: number) => Promise<void>;
}) {
  const [diff, setDiff] = useState<{ title: string; lines: TemplateDiffLine[] } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = template.draft || template.published;
  const origin = current?.origin_definition || template.published?.origin_definition
    || template.draft?.origin_definition || null;

  const showOrigin = () => {
    if (!current) return;
    setDiff({
      title: "AI/导入原稿 → 当前定义",
      lines: diffTemplate(preview(origin), preview(current.definition)),
    });
  };
  const showVersion = async (version: number) => {
    if (!current) return;
    setBusy(true); setError(null);
    try {
      const data = await api.getWorkflowTemplateVersion(template.id, version);
      setDiff({
        title: `v${version} → 当前${template.draft ? "草稿" : "发布版"}`,
        lines: diffTemplate(preview(data.definition), preview(current.definition)),
      });
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  const rollback = async (version: number) => {
    if (template.status === "archived") return;
    const ok = await confirmDialog({
      title: "创建回滚草稿？",
      message: `从 v${version} 创建回滚草稿？当前草稿会被替换，历史版本不会删除。`,
      confirmLabel: "创建回滚草稿",
    });
    if (!ok) return;
    setBusy(true); setError(null);
    try { await onRollback(version); } catch (e) { setError(String(e)); setBusy(false); }
  };

  return (
    <div className="modal-overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal wft-version-modal modal-flex" role="dialog" aria-modal="true">
        <div className="modal-head">
          <h2>版本与差异</h2>
          <button className="modal-close" onClick={onClose} aria-label="关闭"><Icon name="x" size={12} /></button>
        </div>
        <div className="modal-flex-body">
        {error && <p className="error">{error}</p>}
        <div className="wft-version-actions">
          <button className="small" onClick={showOrigin} disabled={!origin || !current}>
            与 AI/导入原稿对比
          </button>
          {template.published_version && (
            <button className="small" onClick={() => showVersion(template.published_version!)} disabled={busy || !current}>
              与当前发布版 v{template.published_version} 对比
            </button>
          )}
        </div>
        {diff ? (
          <div className="wft-diff">
            <div className="wft-diff-head">
              <strong>{diff.title}</strong>
              <button className="small" onClick={() => setDiff(null)}>返回版本列表</button>
            </div>
            {diff.lines.length === 0 && <p className="muted">没有差异。</p>}
            <ul>
              {diff.lines.map((line, i) => (
                <li key={i} className={line.kind}>{line.text}</li>
              ))}
            </ul>
          </div>
        ) : (
          <div className="wft-version-list">
            {(template.versions || []).length === 0 && <p className="muted">暂无版本。</p>}
            {(template.versions || []).map((version) => (
              <div className="wft-version-row" key={version.version}>
                <span className="mono">v{version.version}</span>
                <span className={`status status-${version.state === "published" ? "done" : "todo"}`}>
                  {version.state === "published" ? "已发布" : "草稿"}
                </span>
                <span className="muted">rev {version.revision}</span>
                <span className="muted">{version.published_at || version.created_at}</span>
                <button className="small" onClick={() => showVersion(version.version)} disabled={busy}>差异</button>
                <button className="small" onClick={() => rollback(version.version)}
                  disabled={busy || template.status === "archived"}
                  title={template.status === "archived" ? "已归档模板只读" : undefined}>
                  回滚到此版
                </button>
              </div>
            ))}
          </div>
        )}
        </div>
      </div>
    </div>
  );
}

export function ImportDialog({ onClose, onImported }: {
  onClose: () => void;
  onImported: (id: string, warnings?: string[]) => Promise<void>;
}) {
  const [sources, setSources] = useState<{
    workflows: { id: string; task_title: string; status: string }[];
    drafts: { id: string; task_title?: string | null; goal: string }[];
    sops: { name: string; steps: string[] }[];
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.listTemplateImportSources().then(setSources).catch((e) => setError(String(e)));
  }, []);
  const importSource = async (kind: "workflow" | "draft", id: string, name: string) => {
    setBusy(true); setError(null);
    try {
      const created = await api.importWorkflowTemplate(kind, id, `${name} · 模板`);
      await onImported(created.id, created.warnings);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  return (
    <div className="modal-overlay" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal wft-import-modal modal-flex" role="dialog" aria-modal="true">
        <div className="modal-head"><h2>导入工作流</h2>
          <button className="modal-close" onClick={onClose} aria-label="关闭"><Icon name="x" size={12} /></button>
        </div>
        <div className="modal-flex-body">
        {error && <p className="error">{error}</p>}
        {!sources && <p className="muted">加载中…</p>}
        {sources && (
          <>
            <p className="muted wft-import-note">
              导入会把来源转换为可图形编辑的 v1 模板（角色 / 步骤 / 依赖 / loop），不会改写源 workflow/草案。
            </p>
            <h3 className="wft-import-heading">已落 workflow</h3>
            {sources.workflows.length === 0 && <p className="muted">暂无。</p>}
            {sources.workflows.map((wf) => (
              <div className="wft-import-row" key={wf.id}>
                <span>{wf.task_title}</span><span className="muted">{wf.status}</span>
                <button className="small" disabled={busy}
                  onClick={() => importSource("workflow", wf.id, wf.task_title)}>导入</button>
              </div>
            ))}
            <h3 className="wft-import-heading">待审 workflow 草案</h3>
            {sources.drafts.length === 0 && <p className="muted">暂无。</p>}
            {sources.drafts.map((draft) => (
              <div className="wft-import-row" key={draft.id}>
                <span>{draft.task_title || draft.goal}</span><span className="muted">pending</span>
                <button className="small" disabled={busy}
                  onClick={() => importSource("draft", draft.id, draft.task_title || draft.goal)}>导入</button>
              </div>
            ))}
            <p className="muted wft-import-note">旧 SOP：{sources.sops.map((sop) => sop.name).join(" / ")}（后续支持直接导入）</p>
          </>
        )}
        </div>
      </div>
    </div>
  );
}
