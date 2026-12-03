import { useState } from "react";
import type { TaskDeliverables } from "../../api/client";
import { Icon, type IconName } from "../../components/Icon";
import {
  deliverableCoordinateLabel, deliverableKindLabel, deliverableOriginLabel,
  toDeliverablesView, type DeliverableViewItem,
} from "../../deliverablesView";
import {
  copyText, openDeliverableFile, openSafeUrl,
} from "../../deliverableActions";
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

function DeliverableRow({
  item, busy, onOpen, onCopy,
}: {
  item: DeliverableViewItem;
  busy: boolean;
  onOpen: (item: DeliverableViewItem) => void;
  onCopy: (ref: string) => void;
}) {
  return (
    <li className={`deliverable-row is-${item.kind} is-${item.category}`}>
      <div className="deliverable-main">
        <div className="deliverable-title-row">
          <span className="deliverable-title">{item.title}</span>
          <span className={`chip ${item.origin === "explicit" ? "is-explicit" : ""}`}>
            {deliverableOriginLabel(item.origin)}
            {item.source && item.source !== "显式登记" ? ` · ${item.source}` : ""}
          </span>
          {item.role && <span className="muted deliverable-role">{item.role}</span>}
          {deliverableCoordinateLabel(item) && (
            <span className="muted deliverable-coords">
              {deliverableCoordinateLabel(item)}
            </span>
          )}
        </div>
        {item.description && <p className="deliverable-desc">{item.description}</p>}
        <div className="deliverable-ref-row">
          {item.url ? (
            <a className="small button-like" href={item.url}
              onClick={(e) => {
                e.preventDefault();
                openSafeUrl(item.url);
              }}
              target="_blank" rel="noopener noreferrer">
              <Icon name="external-link" size={12} /> 打开链接
            </a>
          ) : item.fileHref ? (
            <button className="small" disabled={busy}
              onClick={() => onOpen(item)}>
              <Icon name="file-text" size={12} />
              {busy ? "打开中…" : "打开"}
            </button>
          ) : null}
          <code className="deliverable-ref" title={item.ref}>{item.ref}</code>
          <button className="small" onClick={() => onCopy(item.ref)}>复制路径</button>
        </div>
      </div>
    </li>
  );
}

/**
 * 任务交付件面板（只读）。
 *
 * 交付件由执行角色通过 `anvil task deliverable add` 登记，或从工作流证据自动
 * 聚合；评审者只负责查看/打开/复制，不在评审页人工新增交付件。
 *
 * 核心交付件按属性分组置顶；过程文件收进默认折叠的「过程文件 (N)」。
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
  const [processOpen, setProcessOpen] = useState(false);

  const openFile = async (item: DeliverableViewItem) => {
    setBusyId(item.id);
    setError(null);
    try {
      await openDeliverableFile(taskId, item.id);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusyId(null);
    }
  };

  const copyRef = (ref: string) => copyText(ref);

  // 统计只算核心交付件，过程文件单独一张卡。
  const counts: Record<string, number> = {};
  for (const group of view.groups) counts[group.kind] = group.items.length;

  return (
    <div className="deliverables-panel">
      <header className="deliverables-head">
        <div className="deliverables-title">
          <span className="deliverables-kicker">DELIVERABLES</span>
          <h2>
            交付件
            <span className="deliverables-state">
              {view.coreCount} 项核心
              {view.processCount > 0 ? ` · + 过程文件 ${view.processCount}` : ""}
            </span>
          </h2>
          <p className="muted">
            核心交付件按属性分组；工作流证据里的过程文件收在折叠区。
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
          <div className="deliverable-stat is-process">
            <strong>{view.processCount}</strong>
            <span>过程文件</span>
          </div>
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
        <>
          {view.groups.map((group) => (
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
                  <DeliverableRow key={item.id} item={item}
                    busy={busyId === item.id}
                    onOpen={(target) => void openFile(target)}
                    onCopy={copyRef} />
                ))}
              </ul>
            </section>
          ))}

          {view.processGroup && (
            <section className="deliverable-group deliverable-process-group">
              <header className="deliverable-group-head">
                <button type="button" className="deliverable-process-toggle"
                  aria-expanded={processOpen}
                  aria-controls="deliverable-process-list"
                  onClick={() => setProcessOpen((open) => !open)}>
                  <span className="deliverable-kind-mark is-process">
                    <Icon name={processOpen ? "chevron-down" : "chevron-right"} size={15} />
                  </span>
                  <span className="deliverable-group-title">
                    {view.processGroup.label} ({view.processCount})
                  </span>
                  <span className="muted deliverable-group-count">
                    {processOpen ? "收起" : "展开"}
                  </span>
                </button>
              </header>
              {processOpen && (
                <ul id="deliverable-process-list" className="deliverable-list">
                  {view.processGroup.items.map((item) => (
                    <DeliverableRow key={item.id} item={item}
                      busy={busyId === item.id}
                      onOpen={(target) => void openFile(target)}
                      onCopy={copyRef} />
                  ))}
                </ul>
              )}
            </section>
          )}
        </>
      )}
    </div>
  );
}
