/** 交付件读模型：分组/去重/来源/链接/空状态。纯函数，不依赖 React。 */
export interface DeliverableViewItem {
  id: string;
  kind: string;
  ref: string;
  title: string;
  description: string;
  source: string;
  role: string;
  /** URL 类交付件直达链接。 */
  url: string | null;
  /** file 类交付件的鉴权端点路径。 */
  fileHref: string | null;
}

export interface DeliverableGroup {
  kind: string;
  label: string;
  items: DeliverableViewItem[];
}

export interface DeliverablesView {
  count: number;
  empty: boolean;
  items: DeliverableViewItem[];
  groups: DeliverableGroup[];
}

const KIND_LABELS: Record<string, string> = {
  file: "文件",
  artifact: "产物",
  url: "链接",
};
const KIND_ORDER = ["file", "artifact", "url"];

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

export function deliverableKindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

export function deliverableFileUrl(taskId: string, id: string): string {
  return `/api/v1/tasks/${encodeURIComponent(taskId)}`
    + `/deliverables/${encodeURIComponent(id)}/file`;
}

function normalizeItem(raw: unknown, taskId: string): DeliverableViewItem | null {
  if (!isRecord(raw)) return null;
  const id = text(raw.id);
  const ref = text(raw.ref);
  if (!id || !ref) return null;
  const kind = text(raw.kind) || "file";
  const openable = raw.openable === true || kind === "file";
  return {
    id,
    kind,
    ref,
    title: text(raw.title) || ref,
    description: text(raw.description),
    source: text(raw.source) || text(raw.step_title) || "工作流证据",
    role: text(raw.role),
    url: kind === "url" ? ref : null,
    fileHref: kind === "file" && openable ? deliverableFileUrl(taskId, id) : null,
  };
}

/** 把后端交付件读模型转成可渲染视图；容忍缺字段与重复条目。 */
export function toDeliverablesView(payload: unknown, taskId = ""): DeliverablesView {
  const rawItems = isRecord(payload) && Array.isArray(payload.items)
    ? payload.items
    : [];
  const items: DeliverableViewItem[] = [];
  const seen = new Set<string>();
  for (const raw of rawItems) {
    const item = normalizeItem(raw, taskId);
    if (!item) continue;
    const key = `${item.kind}\0${item.ref}`;
    if (seen.has(key)) continue;
    seen.add(key);
    items.push(item);
  }

  const groups: DeliverableGroup[] = KIND_ORDER
    .map((kind) => ({
      kind,
      label: deliverableKindLabel(kind),
      items: items.filter((item) => item.kind === kind),
    }))
    .filter((group) => group.items.length > 0);

  // 未被识别的 kind 归到末尾，避免条目被静默丢弃。
  const extraKinds = [...new Set(
    items.filter((item) => !KIND_ORDER.includes(item.kind)).map((item) => item.kind),
  )];
  for (const kind of extraKinds) {
    groups.push({
      kind,
      label: deliverableKindLabel(kind),
      items: items.filter((item) => item.kind === kind),
    });
  }

  return { count: items.length, empty: items.length === 0, items, groups };
}
