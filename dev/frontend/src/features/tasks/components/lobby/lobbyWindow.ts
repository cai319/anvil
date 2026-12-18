/**
 * 大厅窗口加载模型 (#449)。
 *
 * 大厅只请求当前视图（活跃/历史/归档）的一页窗口，而不是全部历史任务；
 * 纯函数便于在 node Vitest 中覆盖分页参数、去重合并与可见 ID 收敛。
 */
import type {
  TaskListItem,
  TaskListPageParams,
} from "../../api/tasks";
import { lobbyColumnFor } from "../../model/awaitingHuman";
import { TASK_STATUSES, type TaskStatus } from "../../../../generated/statusVocabulary";
import { headWindow } from "../../../../shared/data/listWindow";
import type { LobbyTaskLike } from "./lobbyBoard";

export type LobbyView = "all" | "active" | "history" | "archived";

export const LOBBY_VIEWS: readonly LobbyView[] = ["all", "active", "history", "archived"];
export const LOBBY_PAGE_SIZE = 50;
export const LOBBY_MAX_PAGE_SIZE = 200;

export const LOBBY_VIEW_META: Record<LobbyView, { label: string; hint: string }> = {
  all: {
    label: "全部",
    hint: "默认展示未归档的活跃与已完成/已终止任务，按需分页加载；已归档任务在「归档」中查看。",
  },
  active: {
    label: "活跃",
    hint: "仅加载当前活跃任务窗口；完成/终止的历史任务在「历史」中查看。",
  },
  history: {
    label: "历史",
    hint: "已完成/已终止的未归档历史任务，按需分页加载。",
  },
  archived: {
    label: "归档",
    hint: "已归档任务（含已完成/已终止），按需分页加载。",
  },
};

export function clampLobbyLimit(limit: number): number {
  if (!Number.isFinite(limit)) return LOBBY_PAGE_SIZE;
  return Math.min(LOBBY_MAX_PAGE_SIZE, Math.max(1, Math.floor(limit)));
}

/** 刷新时保持已加载的窗口大小，既不清空“加载更多”的结果也不拉全部历史。 */
export function refreshLobbyLimit(loadedCount: number): number {
  const loaded = Number.isFinite(loadedCount) ? Math.max(0, Math.floor(loadedCount)) : 0;
  return Math.min(LOBBY_MAX_PAGE_SIZE, Math.max(LOBBY_PAGE_SIZE, loaded));
}

export function lobbyPageParams(
  view: LobbyView,
  opts: { limit?: number; cursor?: string | null; workspaceId?: string | null } = {},
): TaskListPageParams {
  const params: TaskListPageParams = {
    scope: view,
    limit: clampLobbyLimit(opts.limit ?? LOBBY_PAGE_SIZE),
  };
  if (opts.cursor) params.cursor = opts.cursor;
  if (opts.workspaceId) params.workspace_id = opts.workspaceId;
  return params;
}

/** “加载更多”合并：按 id 去重并保持已有顺序。 */
export function mergeTaskPage<T extends { id: string }>(
  existing: readonly T[],
  page: { items: readonly T[] },
): T[] {
  const seen = new Set(existing.map((item) => item.id));
  const out = [...existing];
  for (const item of page.items) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    out.push(item);
  }
  return out;
}

type LobbyWindowTask = LobbyTaskLike & {
  id: string;
  parent_id?: string | null;
};

/**
 * 只返回当前真正渲染在列窗口里的任务 ID，用于按可见窗口请求角色状态与摘要。
 * 子任务不渲染到看板列；派生等待人工卡片按 lobbyColumnFor 归入待评审列。
 */
export function visibleLobbyTaskIds<T extends LobbyWindowTask>(
  tasks: readonly T[],
  cardLimit: number,
): string[] {
  const grouped = new Map<TaskStatus, T[]>();
  for (const status of TASK_STATUSES) grouped.set(status, []);
  for (const task of tasks) {
    if (task.parent_id) continue;
    const column = lobbyColumnFor(task);
    grouped.get(column)?.push(task);
  }
  const ids: string[] = [];
  for (const status of TASK_STATUSES) {
    const windowed = headWindow(grouped.get(status) ?? [], cardLimit);
    for (const task of windowed.visible) ids.push(task.id);
  }
  return ids;
}

export type { TaskListItem };
