import { useEffect, useMemo, useRef, useState } from "react";
import { api, type RoleRuntimeStatus, type Task } from "./api/client";
import { isPageVisible, useLiveRefresh } from "./useLiveRefresh";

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
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const load = () => {
    if (!task || !enabled || slugs.length === 0) return;
    // 一次批量拉取全部角色运行时，再按本任务参与角色过滤；
    // 原先每个 slug 一个 getRoleRuntime 请求，N 个角色就会放大 N 次。
    api.listRoleRuntimes()
      .then((rows) => {
        if (!alive.current) return;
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
    topics: ["task", "tick"],
    tickMinGapMs: terminal ? 60_000 : 10_000,
    pollMs: terminal ? null : 30_000,
  });

  return { slugs, runtimes };
}
