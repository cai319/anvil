import { useState } from "react";
import { api, type TaskDeliverables } from "../../api/client";
import { Icon, type IconName } from "../../components/Icon";
import {
  deliverableKindLabel, deliverableOriginLabel, isSafeDeliverablePreview,
  toDeliverablesView, type DeliverableViewItem,
} from "../../deliverablesView";
import { loadPhase } from "../../loadState";

const KIND_ICONS: Record<string, IconName> = {
  file: "file-text",
  artifact: "package",
  url: "external-link",
  note: "file-text",
};

function kindIcon(kind: string): IconName {
  return KIND_ICONS[kind] ?? "file-text";
}

/**
 * 任务交付件面板（只读）。
 *
 * 交付件由执行角色通过 `anvil task deliverable add` 登记，或从工作流证据自动
 * 聚合；评审者只负责查看/打开/复制，不在评审页人工新增交付件。
 */
export function TaskDeliverablesPanel({
  taskId, deliverables, loading, loadError, onRefresh,
}: {
  taskId: string;
  deliverables: TaskDeliverables | null;
  /** 首次成功加载完成前为 true：此时不能显示“暂无交付件”。 */
  loading: boolean;
  /** 交付件加载错误（与打开文件的瞬时错误分开）。 */
  loadError: string | null;
  onRefresh: () => void;
}) {
  const view = toDeliverablesView(deliverables, taskId);
  const phase = loadPhase({ loaded: !loading, error: loadError, count: view.count });
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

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

  const counts: Record<string, number> = {};
  for (const group of view.groups) counts[group.kind] = group.items.length;

  return (
    <div className="deliverables-panel">
      <header className="deliverables-head">
        <div className="deliverables-title">
          <span className="deliverables-kicker">DELIVERABLES</span>
          <h2>
            交付件
            <span className="deliverables-state">{view.count} 项</span>
          </h2>
          <p className="muted">
            最终产出由执行角色登记，或从工作流证据自动聚合；按属性分组，
            评审时可直接打开或复制路径。
          </p>
        </div>
        <div className="deliverables-head-side">
          <button className="small" onClick={onRefresh}>刷新</button>
        </div>
      </header>

      {loadError && <p className="error">{loadError}</p>}
      {error && <p className="error">{error}</p>}

      {phase !== "empty" && !view.empty && (
        <div className="deliverables-stats">
          {(["file", "artifact", "url"] as const).map((kind) => (
            <div key={kind} className={`deliverable-stat is-${kind}`}>
              <strong>{counts[kind] ?? 0}</strong>
              <span>{deliverableKindLabel(kind)}</span>
            </div>
          ))}
        </div>
      )}

      {phase === "loading" ? (
        <div className="deliverables-empty">
          <p className="muted">交付件加载中…</p>
        </div>
      ) : phase === "empty" ? (
        <div className="deliverables-empty">
          <Icon name="file-text" size={28} />
          <p>本任务暂无交付件</p>
          <span>执行角色会用 <code>anvil task deliverable add</code> 按属性分类登记。</span>
        </div>
      ) : (
        view.groups.map((group) => (
          <section key={group.kind} className="deliverable-group">
            <header className="deliverable-group-head">
              <span className={`deliverable-kind-mark is-${group.kind}`}>
                <Icon name={kindIcon(group.kind)} size={15} />
              </span>
              <h3 className="deliverable-group-title">
                {deliverableKindLabel(group.kind)}
              </h3>
              <span className="muted deliverable-group-count">
                {group.items.length} 项
              </span>
            </header>
            <ul className="deliverable-list">
              {group.items.map((item) => (
                <li key={item.id} className={`deliverable-row is-${item.kind}`}>
                  <div className="deliverable-main">
                    <div className="deliverable-title-row">
                      <span className="deliverable-title">{item.title}</span>
                      <span className={`chip ${item.origin === "explicit" ? "is-explicit" : ""}`}>
                        {deliverableOriginLabel(item.origin)}
                        {item.source && item.source !== "显式登记"
                          ? ` · ${item.source}` : ""}
                      </span>
                      {item.role && (
                        <span className="muted deliverable-role">{item.role}</span>
                      )}
                    </div>
                    {item.description && (
                      <p className="deliverable-desc">{item.description}</p>
                    )}
                    <div className="deliverable-ref-row">
                      {item.url ? (
                        <a className="small button-like" href={item.url}
                          target="_blank" rel="noopener noreferrer">
                          <Icon name="external-link" size={12} /> 打开链接
                        </a>
                      ) : item.fileHref ? (
                        <button className="small" disabled={busyId === item.id}
                          onClick={() => void openFile(item)}>
                          <Icon name="file-text" size={12} />
                          {busyId === item.id ? "打开中…" : "打开"}
                        </button>
                      ) : null}
                      <code className="deliverable-ref" title={item.ref}>{item.ref}</code>
                      <button className="small" onClick={() => copyRef(item.ref)}>复制路径</button>
                    </div>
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
