import { useState } from "react";
import {
  api, type DeliverableInput, type TaskDeliverables,
} from "../../api/client";
import {
  deliverableKindLabel, deliverableOriginLabel, isSafeDeliverablePreview,
  toDeliverablesView, type DeliverableViewItem,
} from "../../deliverablesView";

const FORM_KINDS = ["file", "artifact", "url", "note"] as const;
type FormKind = (typeof FORM_KINDS)[number];

const EMPTY_FORM = { kind: "file" as FormKind, title: "", description: "", ref: "" };
type DeliverableForm = typeof EMPTY_FORM;

/** 任务交付件面板：自动聚合只读，人工/角色可增改删显式条目。 */
export function TaskDeliverablesPanel({
  taskId, deliverables, onRefresh,
}: {
  taskId: string;
  deliverables: TaskDeliverables | null;
  onRefresh: () => void;
}) {
  const view = toDeliverablesView(deliverables, taskId);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState<DeliverableForm>(EMPTY_FORM);

  const openFile = async (item: DeliverableViewItem) => {
    setBusyId(item.id);
    setError(null);
    try {
      const blob = await api.openDeliverableFile(taskId, item.id);
      if (!isSafeDeliverablePreview(blob.type)) {
        setError("该文件类型不支持内嵌打开（可能执行脚本），请复制路径后用本地工具查看");
        return;
      }
      const url = URL.createObjectURL(blob);
      window.open(url, "_blank", "noopener,noreferrer");
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusyId(null);
    }
  };

  const copyRef = (ref: string) => {
    void navigator.clipboard?.writeText(ref).catch(() => {});
  };

  const closeForm = () => {
    setFormOpen(false);
    setEditingId(null);
    setForm(EMPTY_FORM);
  };

  const startCreate = () => {
    setError(null);
    setEditingId(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
  };

  const startEdit = (item: DeliverableViewItem) => {
    setError(null);
    setEditingId(item.id);
    setForm({
      kind: (FORM_KINDS as readonly string[]).includes(item.kind)
        ? (item.kind as FormKind) : "file",
      title: item.title,
      description: item.description,
      ref: item.ref,
    });
    setFormOpen(true);
  };

  const save = async () => {
    if (!form.title.trim() || !form.ref.trim()) {
      setError("标题与路径/URL 不能为空");
      return;
    }
    const body: DeliverableInput = {
      kind: form.kind,
      title: form.title.trim(),
      description: form.description.trim(),
      ref: form.ref.trim(),
    };
    setSaving(true);
    setError(null);
    try {
      if (editingId) {
        await api.updateTaskDeliverable(taskId, editingId, body);
      } else {
        await api.createTaskDeliverable(taskId, body);
      }
      closeForm();
      onRefresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setSaving(false);
    }
  };

  const remove = async (item: DeliverableViewItem) => {
    if (!window.confirm(`删除交付件「${item.title}」？`)) return;
    setBusyId(item.id);
    setError(null);
    try {
      await api.deleteTaskDeliverable(taskId, item.id);
      if (editingId === item.id) closeForm();
      onRefresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="deliverables-panel">
      <div className="deliverables-toolbar">
        <span className="muted">
          共 {view.count} 项 · 自动聚合自工作流步骤证据，人工登记可编辑
        </span>
        <span className="deliverables-actions">
          <button className="small" onClick={startCreate}>新增交付件</button>
          <button className="small" onClick={onRefresh}>刷新</button>
        </span>
      </div>
      {error && <p className="error">{error}</p>}
      {formOpen && (
        <div className="deliverable-form">
          <div className="deliverable-form-row">
            <select value={form.kind} aria-label="交付件类型"
              onChange={(e) => setForm({ ...form, kind: e.target.value as FormKind })}>
              {FORM_KINDS.map((kind) => (
                <option key={kind} value={kind}>{deliverableKindLabel(kind)}</option>
              ))}
            </select>
            <input value={form.title} placeholder="标题" aria-label="标题"
              onChange={(e) => setForm({ ...form, title: e.target.value })} />
          </div>
          <textarea value={form.description} placeholder="详细说明（是什么、解决什么问题）"
            aria-label="详细说明" rows={2}
            onChange={(e) => setForm({ ...form, description: e.target.value })} />
          <input value={form.ref}
            placeholder={form.kind === "url" ? "https://…" : "路径，如 docs/report.md"}
            aria-label="路径或 URL"
            onChange={(e) => setForm({ ...form, ref: e.target.value })} />
          <div className="deliverable-form-actions">
            <button className="small" disabled={saving} onClick={() => void save()}>
              {saving ? "保存中…" : editingId ? "保存修改" : "添加"}
            </button>
            <button className="small" disabled={saving} onClick={closeForm}>取消</button>
          </div>
        </div>
      )}
      {view.empty ? (
        <p className="muted deliverables-empty">本任务暂无交付件</p>
      ) : (
        view.groups.map((group) => (
          <section key={group.kind} className="deliverable-group">
            <h3 className="deliverable-group-title">
              {group.label} <span className="muted">({group.items.length})</span>
            </h3>
            <ul className="deliverable-list">
              {group.items.map((item) => (
                <li key={item.id} className="deliverable-item">
                  <div className="deliverable-heading">
                    <span className="deliverable-title">{item.title}</span>
                    <span className={`deliverable-source origin-${item.origin}`}>
                      {deliverableOriginLabel(item.origin)}
                      {item.source && item.source !== "人工登记"
                        ? ` · ${item.source}` : ""}
                      {item.role ? ` · ${item.role}` : ""}
                    </span>
                  </div>
                  {item.description && (
                    <p className="deliverable-desc">{item.description}</p>
                  )}
                  <div className="deliverable-ref-row">
                    {item.url ? (
                      <a className="small button-like" href={item.url}
                        target="_blank" rel="noopener noreferrer">打开链接</a>
                    ) : item.fileHref ? (
                      <button className="small" disabled={busyId === item.id}
                        onClick={() => void openFile(item)}>
                        {busyId === item.id ? "打开中…" : "打开"}
                      </button>
                    ) : null}
                    <code className="deliverable-ref" title={item.ref}>{item.ref}</code>
                    <button className="small" onClick={() => copyRef(item.ref)}>复制路径</button>
                    {item.editable && (
                      <span className="deliverable-item-actions">
                        <button className="small" disabled={busyId === item.id}
                          onClick={() => startEdit(item)}>编辑</button>
                        <button className="small danger" disabled={busyId === item.id}
                          onClick={() => void remove(item)}>删除</button>
                      </span>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        ))
      )}
    </div>
  );
}
