import { useEffect, useMemo, useRef, useState } from "react";
import { type RoleRuntimeStatus, type Task } from "../../../app/api";
import { isPageVisible, useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { matchesTaskEvent } from "../../../shared/live/refreshCoordinator";
import { queries } from "../../../app/queries";

interface UseRoleRuntimesOptions {
  /** 只有当前页签真正用到角色运行时（会话侧栏）时才拉取，避免页签外空转。 */
  enabled?: boolean;
  /** 终态任务停止轮询，只保留事件补拉。 */
  terminal?: boolean;
}

/** 任务相关角色的实时运行时状态（忙碌任务、队列、各任务上下文槽）。 */
export function useRoleRuntimes(task: Task | null, options: UseRoleRuntimesOptions = {}) {
  const { enabled = true, terminal = false } = options;
  const [runtimes, setRuntimes] = useState<Record<string, RoleRuntimeStatus>>({});
  // slug 列表要作为 memo 化面板的稳定依赖：先收敛成字符串 key，再按 key 复用数组。
  const slugKey = useMemo(() => {
    if (!task) return "";
    return Array.from(new Set([
      ...(task.assignees?.length
        ? task.assignees
        : (task.role_claims ?? []).map((c) => c.role_slug)),
      ...(task.assignee ? [task.assignee] : []),
      ...(task.planner ? [task.planner] : []),
    ])).filter(Boolean).join(",");
  }, [task?.id, task?.assignees, task?.role_claims, task?.assignee, task?.planner]);
  const slugs = useMemo(() => (slugKey ? slugKey.split(",") : []), [slugKey]);

  const alive = useRef(true);
  const taskIdRef = useRef<string | null>(task?.id ?? null);
  taskIdRef.current = task?.id ?? null;
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const load = () => {
    if (!task || !enabled || slugs.length === 0) return;
    const targetId = task.id;
    // 通过共享查询缓存读取 /roles/runtime：任务详情、运行时页与大厅
    // 在同一 tick 内共享同一请求/结果，不再各拉一次 (#450)。
    queries.roleRuntimes()
      .then((rows) => {
        if (!alive.current || taskIdRef.current !== targetId) return;
        const wanted = new Set(slugs);
        const next: Record<string, RoleRuntimeStatus> = {};
        for (const rt of rows) {
          if (wanted.has(rt.role_slug)) next[rt.role_slug] = rt;
        }
        setRuntimes((prev) => ({ ...prev, ...next }));
      })
      .catch(() => {});
  };

  useEffect(() => {
    if (isPageVisible()) load();
  }, [task?.id, task?.status, slugKey, enabled]);

  useLiveRefresh(load, {
    enabled: Boolean(task) && enabled,
    initial: false,
    scope: task ? `task:${task.id}` : undefined,
    resetKey: task?.id,
    match: (ev) => {
      if (ev.topic === "task") {
        return matchesTaskEvent(
          { topic: ev.topic, payload: ev.payload as Record<string, unknown> },
          { taskId: task?.id ?? "", version: task?.updated_at ?? null },
        );
      }
      if (ev.topic === "tick") return !terminal;
      return false;
    },
    tickMinGapMs: terminal ? 60_000 : 10_000,
    pollMs: terminal ? null : 30_000,
  });

  return { slugs, runtimes };
}
