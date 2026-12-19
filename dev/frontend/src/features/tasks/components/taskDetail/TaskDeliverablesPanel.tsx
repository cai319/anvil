import { useCallback, useEffect, useRef, useState } from "react";
import type {
  DeliverableCompleteness, DeliverableEntries, TaskDeliverables,
} from "../../../../app/api";
import { api } from "../../../../app/api";
import { Icon, type IconName } from "../../../../shared/ui/Icon";
import {
  deliverableCoordinateLabel, deliverableKindLabel, deliverableOriginLabel,
  toDeliverablesView, type DeliverableViewItem,
} from "../../model/deliverablesView";
import {
  copyText, openDeliverableFile, openSafeUrl,
} from "../../model/deliverableActions";
import { loadPhase } from "../../../../shared/data/loadState";
import { createRequestScope } from "../../../../shared/data/requestScope";
import { isAbortError } from "../../../../shared/api/requestControl";
import { useMutationGuard } from "../../../../shared/data/useMutationGuard";
import { classifyActionFailure } from "../../../../shared/domain/actionOutcomes";

const KIND_ICONS: Record<string, IconName> = {
  file: "file-text",
  artifact: "package",
  url: "external-link",
  note: "file-text",
};

const CATEGORY_LABELS: Record<string, string> = {
  source: "源码",
  design: "设计",
  tests: "测试",
  run_instructions: "运行说明",
  report: "报告",
  poc: "PoC",
  evidence: "证据",
  other: "其他",
};

function kindIcon(kind: string): IconName {
  return KIND_ICONS[kind] ?? "file-text";
}

function categoryLabel(value: string | null | undefined): string | null {
  if (!value) return null;
  return CATEGORY_LABELS[value] ?? value;
}

function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

function DeliverableRow({
  item, busy, stale, entries, entriesOpen,
  onOpen, onCopy, onBrowse, onArchive,
}: {
  item: DeliverableViewItem;
  busy: boolean;
  stale: boolean;
  entries: DeliverableEntries | null;
  entriesOpen: boolean;
  onOpen: (item: DeliverableViewItem) => void;
  onCopy: (ref: string) => void;
  onBrowse: (item: DeliverableViewItem) => void;
  onArchive: (item: DeliverableViewItem) => void;
}) {
  const semantic = categoryLabel(item.semanticCategory);
  return (
    <li className={`deliverable-row is-${item.kind} is-${item.category}`}>
      <div className="deliverable-main">
        <div className="deliverable-title-row">
          <span className="deliverable-title">{item.title}</span>
          <span className={`chip ${item.origin === "explicit" ? "is-explicit" : ""}`}>
            {deliverableOriginLabel(item.origin)}
            {item.source && item.source !== "显式登记" ? ` · ${item.source}` : ""}
          </span>
          {semantic && <span className="chip is-category">{semantic}</span>}
          {stale && <span className="chip is-stale">已过期</span>}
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
          {item.kind === "artifact" && (
            <>
              <button className="small" onClick={() => onBrowse(item)}>
                <Icon name={entriesOpen ? "chevron-down" : "chevron-right"} size={12} />
                {entriesOpen ? "收起目录" : "浏览目录"}
              </button>
              <button className="small" onClick={() => onArchive(item)}>
                <Icon name="package" size={12} /> 下载 zip
              </button>
            </>
          )}
          <code className="deliverable-ref" title={item.ref}>{item.ref}</code>
          <button className="small" onClick={() => onCopy(item.ref)}>复制路径</button>
        </div>
        {entriesOpen && (
          <div className="deliverable-entries">
            {entries === null ? (
              <p className="muted">目录加载中…</p>
            ) : (
              <>
                <p className="muted">
                  {entries.count} 个文件 · {Math.round(entries.total_bytes / 1024)} KB
                  {entries.truncated ? " · 仅显示前 500 条" : ""}
                </p>
                <ul>
                  {entries.entries.map((entry) => (
                    <li key={entry.path}>
                      <code>{entry.path}</code>
                      <span className="muted">{entry.size} B</span>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        )}
      </div>
    </li>
  );
}

/**
 * 任务交付件面板（只读）。
 *
 * 顶部显示核心交付件完整性（源码/设计/测试/运行说明）；目录类产物支持
 * 浏览索引与 zip 下载。过程文件仍收在默认折叠区。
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
  const [completeness, setCompleteness] = useState<DeliverableCompleteness | null>(null);
  const [entriesById, setEntriesById] = useState<Record<string, DeliverableEntries>>({});
  const [openEntriesId, setOpenEntriesId] = useState<string | null>(null);

  const completenessScope = useRef(createRequestScope());
  const entriesScope = useRef(createRequestScope());
  const mutation = useMutationGuard();

  const loadCompleteness = useCallback(async () => {
    const request = completenessScope.current.begin();
    try {
      const next = await api.getDeliverableCompleteness(taskId, { signal: request.signal });
      if (!request.isCurrent()) return;
      setCompleteness(next);
    } catch (e) {
      if (!request.isCurrent() || isAbortError(e)) return;
      setError(String(e));
    }
  }, [taskId]);

  useEffect(() => {
    void loadCompleteness();
    return () => { completenessScope.current.cancel(); };
  }, [loadCompleteness]);

  useEffect(() => () => entriesScope.current.cancel(), []);

  const refreshAll = () => {
    onRefresh();
    void loadCompleteness();
    entriesScope.current.cancel();
    setEntriesById({});
    setOpenEntriesId(null);
  };

  const staleRefs = new Set((completeness?.stale ?? []).map((item) => item.ref));

  const openFile = async (item: DeliverableViewItem) => {
    if (mutation.isBusy(`open:${item.id}`)) return;
    setBusyId(item.id);
    setError(null);
    try {
      const result = await mutation.run(`open:${item.id}`, () => openDeliverableFile(taskId, item.id));
      if (result.status === "failed") {
        const failure = classifyActionFailure(result.error);
        if (failure.severity !== "silent") setError(failure.message);
      }
    } finally {
      setBusyId(null);
    }
  };

  const browse = async (item: DeliverableViewItem) => {
    if (openEntriesId === item.id) {
      entriesScope.current.cancel();
      setOpenEntriesId(null);
      return;
    }
    setOpenEntriesId(item.id);
    if (entriesById[item.id]) return;
    setError(null);
    const request = entriesScope.current.begin();
    try {
      const entries = await api.listDeliverableEntries(
        taskId, item.id, { signal: request.signal });
      if (!request.isCurrent()) return;
      setEntriesById((prev) => ({ ...prev, [item.id]: entries }));
    } catch (e) {
      if (!request.isCurrent() || isAbortError(e)) return;
      setError(String(e));
    }
  };

  const archive = async (item: DeliverableViewItem) => {
    if (mutation.isBusy(`archive:${item.id}`)) return;
    setBusyId(item.id);
    setError(null);
    try {
      const result = await mutation.run(
        `archive:${item.id}`, () => api.downloadDeliverableArchive(taskId, item.id));
      if (result.status === "ran") {
        saveBlob(result.value, `${item.title || "deliverable"}.zip`);
      } else if (result.status === "failed") {
        const failure = classifyActionFailure(result.error);
        if (failure.severity !== "silent") setError(failure.message);
      }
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
            核心交付件按属性分组；工作流证据里的过程文件收在折叠区。评审时可直接打开、浏览目录或复制路径。
          </p>
        </div>
        <div className="deliverables-head-side">
          <button className="small" onClick={refreshAll}>刷新</button>
        </div>
      </header>

      {loadError && <p className="error">{loadError}</p>}
      {error && <p className="error">{error}</p>}

      {completeness && (
        <div className={`deliverables-completeness ${completeness.complete ? "is-ok" : "is-missing"}`}>
          {completeness.complete ? (
            <span><Icon name="check" size={14} /> 核心交付件齐全</span>
          ) : (
            <span>
              <Icon name="alert" size={14} /> 核心交付件不完整
              {completeness.missing.length > 0 && (
                <> · 缺少 {completeness.missing.map((c) => categoryLabel(c) ?? c).join("、")}</>
              )}
              {completeness.stale.length > 0 && (
                <> · {completeness.stale.length} 项已过期</>
              )}
            </span>
          )}
        </div>
      )}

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
                    stale={staleRefs.has(item.ref)}
                    entries={entriesById[item.id] ?? null}
                    entriesOpen={openEntriesId === item.id}
                    onOpen={(target) => void openFile(target)}
                    onCopy={copyRef}
                    onBrowse={(target) => void browse(target)}
                    onArchive={(target) => void archive(target)} />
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
                      stale={staleRefs.has(item.ref)}
                      entries={entriesById[item.id] ?? null}
                      entriesOpen={openEntriesId === item.id}
                      onOpen={(target) => void openFile(target)}
                      onCopy={copyRef}
                      onBrowse={(target) => void browse(target)}
                      onArchive={(target) => void archive(target)} />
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
