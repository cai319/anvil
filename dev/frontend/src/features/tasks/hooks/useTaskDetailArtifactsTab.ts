import { useCallback, useEffect, useMemo, useRef } from "react";
import {
  api,
  type Delegation, type FindingSummary, type Task, type TaskChild,
  type TaskDeliverables, type TaskDispatch, type TaskRoleState,
} from "../../../app/api";
import { queries } from "../../../app/queries";
import { isAbortError } from "../../../shared/api/requestControl";
import { useLoader } from "../../../shared/data/useLoader";
import {
  childFromDelegation, childFromDispatch,
} from "../components/ChildTaskCard";

export interface TaskArtifactsTabInput {
  id: string;
  task: Task | null;
}

/**
 * Artifacts-tab data controller: deliverables, unified child projection
 * (with legacy fallback), finding summary and task-level role states.
 * Each resource owns explicit error/abort/sequence state.
 */
export function useTaskDetailArtifactsTab({ id, task }: TaskArtifactsTabInput) {
  const deliverablesLoader = useLoader<TaskDeliverables | null>(
    (signal) => api.getTaskDeliverables(id, { signal }),
    null,
  );
  const childrenLoader = useLoader<TaskChild[]>(
    async (signal) => {
      try {
        const res = await api.listTaskChildrenUnified(id, { signal });
        return res.items ?? [];
      } catch (error) {
        if (isAbortError(error)) throw error;
        // 旧后端无 /children 时回退到两个旧端点；回退失败必须显式报错，
        // 且保留原始错误信息以免掩盖统一端点的故障。
        try {
          const [delegationRows, dispatchRows] = await Promise.all([
            api.listTaskDelegations(id, { signal }),
            api.listDispatches(id, { signal }),
          ]);
          return [
            ...delegationRows.map(childFromDelegation),
            ...dispatchRows.map(childFromDispatch),
          ];
        } catch {
          throw error;
        }
      }
    },
    [],
  );
  const findingsEnabledRef = useRef(task?.issue_board_enabled);
  findingsEnabledRef.current = task?.issue_board_enabled;
  const findingLoader = useLoader<FindingSummary | null>(
    (signal) => api.getFindingSummary(id, { signal }),
    null,
  );
  const roleStatesLoader = useLoader<Record<string, TaskRoleState>>(
    async (signal) => {
      const res = await queries.taskRoleStates(id, { signal });
      return Object.fromEntries(res.roles.map((role) => [role.role_slug, role]));
    },
    {},
  );

  const { run: runDeliverables, reset: resetDeliverables } = deliverablesLoader;
  const { run: runChildren, reset: resetChildren } = childrenLoader;
  const { run: runFinding, reset: resetFinding } = findingLoader;
  const { run: runRoleStates, reset: resetRoleStates } = roleStatesLoader;

  const refreshDeliverables = useCallback(async (signal?: AbortSignal) => {
    await runDeliverables({ signal });
  }, [runDeliverables]);

  const refreshChildren = useCallback(async (signal?: AbortSignal) => {
    await runChildren({ signal });
  }, [runChildren]);

  const refreshFindingSummary = useCallback(async (
    signal?: AbortSignal, enabled?: boolean,
  ) => {
    const shouldLoad = enabled ?? findingsEnabledRef.current;
    findingsEnabledRef.current = shouldLoad;
    if (!shouldLoad) {
      findingLoader.setData(null);
      return;
    }
    await runFinding({ signal });
  }, [runFinding, findingLoader.setData]);

  const refreshRoleStates = useCallback(async (signal?: AbortSignal) => {
    await runRoleStates({ signal });
  }, [runRoleStates]);

  const children = childrenLoader.state.data;
  const delegations = useMemo(
    () => children
      .filter((child) => child.relation_type === "delegation")
      .map((child) => child.raw as Delegation),
    [children],
  );
  const dispatches = useMemo(
    () => children
      .filter((child) => child.relation_type === "dispatch")
      .map((child) => child.raw as TaskDispatch),
    [children],
  );

  useEffect(() => {
    resetDeliverables();
    resetChildren();
    resetFinding();
    resetRoleStates();
  }, [id, resetDeliverables, resetChildren, resetFinding, resetRoleStates]);

  const setDeliverables = useCallback((next: TaskDeliverables | null) => {
    deliverablesLoader.setData(next);
  }, [deliverablesLoader.setData]);
  const setChildren = useCallback((next: TaskChild[]) => {
    childrenLoader.setData(next);
  }, [childrenLoader.setData]);
  const setFindingSummary = useCallback((next: FindingSummary | null) => {
    findingLoader.setData(next);
  }, [findingLoader.setData]);
  const setRoleStates = useCallback((next: Record<string, TaskRoleState>) => {
    roleStatesLoader.setData(next);
  }, [roleStatesLoader.setData]);

  return {
    deliverables: deliverablesLoader.state.data,
    setDeliverables,
    deliverablesLoaded: deliverablesLoader.state.loaded,
    deliverablesError: deliverablesLoader.state.error,
    children,
    setChildren,
    delegations,
    dispatches,
    childrenError: childrenLoader.state.error,
    findingSummary: findingLoader.state.data,
    setFindingSummary,
    findingSummaryError: findingLoader.state.error,
    roleStates: roleStatesLoader.state.data,
    setRoleStates,
    roleStatesError: roleStatesLoader.state.error,
    refreshDeliverables,
    refreshChildren,
    refreshFindingSummary,
    refreshRoleStates,
  };
}

export type TaskDetailArtifactsTabModel = ReturnType<typeof useTaskDetailArtifactsTab>;
