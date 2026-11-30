/** 交付件读模型：分组/去重/来源/链接/空状态。纯函数，不依赖 React。 */
export type DeliverableOrigin = "auto" | "explicit";

export interface DeliverableViewItem {
  id: string;
  kind: string;
  ref: string;
  title: string;
  description: string;
  source: string;
  role: string;
  /** 来源：自动聚合 vs 人工/角色显式登记。 */
  origin: DeliverableOrigin;
  /** 只有显式登记条目可编辑/删除；自动聚合条目只读。 */
  editable: boolean;
  createdBy: string;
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

/** 自动聚合的 URL 来自 agent 证据；只允许 http(s)，避免 javascript: 等协议被点开。 */
function safeUrl(ref: string): string | null {
  return /^https?:\/\//i.test(ref) ? ref : null;
}

/**
 * 交付件文件可能来自不可信仓库/agent；HTML/SVG/XML 在 blob 新窗口里会继承
 * 应用 origin 并执行脚本。这些类型不内嵌打开，提示改用本地工具。
 */
export function isSafeDeliverablePreview(contentType: string): boolean {
  return !/^(text\/html|application\/xhtml\+xml|image\/svg\+xml|application\/xml|text\/xml)\b/i
    .test(contentType);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null;
}

export function deliverableKindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

export function deliverableOriginLabel(origin: DeliverableOrigin): string {
  return origin === "explicit" ? "人工登记" : "自动聚合";
}

/** 与服务端 _dedupe_key 对齐：URL 原样，路径折叠冗余分隔符与 "." 段。 */
function normalizeRef(kind: string, ref: string): string {
  if (kind === "url") return ref;
  const absolute = ref.startsWith("/");
  const parts: string[] = [];
  for (const part of ref.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      parts.pop();
      continue;
    }
    parts.push(part);
  }
  return (absolute ? "/" : "") + parts.join("/");
}

function dedupeKey(kind: string, ref: string): string {
  return `${kind}\0${normalizeRef(kind, ref)}`;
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
  const origin: DeliverableOrigin = raw.origin === "explicit" ? "explicit" : "auto";
  return {
    id,
    kind,
    ref,
    title: text(raw.title) || ref,
    description: text(raw.description),
    source: text(raw.source) || text(raw.step_title) || "工作流证据",
    role: text(raw.role),
    origin,
    editable: origin === "explicit",
    createdBy: text(raw.created_by),
    url: kind === "url" ? safeUrl(ref) : null,
    fileHref: kind === "file" && openable ? deliverableFileUrl(taskId, id) : null,
  };
}

/** 把后端交付件读模型转成可渲染视图；容忍缺字段与重复条目。 */
export function toDeliverablesView(payload: unknown, taskId = ""): DeliverablesView {
  const rawItems = isRecord(payload) && Array.isArray(payload.items)
    ? payload.items
    : [];
  const items: DeliverableViewItem[] = [];
  const indexByKey = new Map<string, number>();
  for (const raw of rawItems) {
    const item = normalizeItem(raw, taskId);
    if (!item) continue;
    const key = dedupeKey(item.kind, item.ref);
    const existing = indexByKey.get(key);
    if (existing === undefined) {
      indexByKey.set(key, items.length);
      items.push(item);
    } else if (item.origin === "explicit" && items[existing].origin !== "explicit") {
      // 服务端已合并；视图模型仍对同键重复做防御，显式条目优先。
      items[existing] = item;
    }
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
