import { useState } from "react";
import { api, type TaskDeliverables } from "../../api/client";
import { toDeliverablesView, type DeliverableViewItem } from "../../deliverablesView";

/** 任务交付件面板：只读聚合视图；文件用鉴权 fetch 取 blob 后新窗口打开。 */
export function TaskDeliverablesPanel({
  taskId, deliverables, onRefresh,
}: {
  taskId: string;
  deliverables: TaskDeliverables | null;
  onRefresh: () => void;
}) {
  const view = toDeliverablesView(deliverables, taskId);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const openFile = async (item: DeliverableViewItem) => {
    setBusyId(item.id);
    setError(null);
    try {
      const blob = await api.openDeliverableFile(taskId, item.id);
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

  return (
    <div className="deliverables-panel">
      <div className="deliverables-toolbar">
        <span className="muted">
          共 {view.count} 项 · 自动聚合自工作流步骤证据
        </span>
        <button className="small" onClick={onRefresh}>刷新</button>
      </div>
      {error && <p className="error">{error}</p>}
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
                    <span className="deliverable-source">
                      {item.source}{item.role ? ` · ${item.role}` : ""}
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
