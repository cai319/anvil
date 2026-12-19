import {
  useCallback, useEffect, useRef, useState,
  type Dispatch, type SetStateAction,
} from "react";
import {
  api, type Role, type Task,
} from "../../../app/api";
import { queries } from "../../../app/queries";
import { isAbortError } from "../../../shared/api/requestControl";
import { isNotFound } from "../../../shared/api/errors";
import { createRequestScope } from "../../../shared/data/requestScope";
import { useLoader } from "../../../shared/data/useLoader";
import type { TaskTab } from "../../../shared/domain/taskTab";
import { readInitialTaskRoute } from "../components/taskDetail/taskDetailHelpers";

export interface TaskDetailCoreModel {
  initialRoute: ReturnType<typeof readInitialTaskRoute>;
  tab: TaskTab;
  setTab: Dispatch<SetStateAction<TaskTab>>;
  task: Task | null;
  setTask: Dispatch<SetStateAction<Task | null>>;
  error: string | null;
  setError: Dispatch<SetStateAction<string | null>>;
  revisionNotice: string | null;
  setRevisionNotice: Dispatch<SetStateAction<string | null>>;
  gone: boolean;
  setGone: Dispatch<SetStateAction<boolean>>;
  busy: boolean;
  setBusy: Dispatch<SetStateAction<boolean>>;
  roles: Role[];
  setRoles: Dispatch<SetStateAction<Role[]>>;
  rolesError: string | null;
  refreshRoles: (signal?: AbortSignal) => Promise<void>;
  loadTask: (signal?: AbortSignal) => Promise<Task | null>;
  resetCore: () => void;
}

/** Shared task-detail core state: task shell, tab and roles metadata. */
export function useTaskDetailCore(id: string): TaskDetailCoreModel {
  const initialRoute = useRef(readInitialTaskRoute()).current;
  const [task, setTask] = useState<Task | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [revisionNotice, setRevisionNotice] = useState<string | null>(null);
  const [gone, setGone] = useState(false);
  const [tab, setTab] = useState<TaskTab>(initialRoute.tab);
  const [busy, setBusy] = useState(false);
  const taskScope = useRef(createRequestScope());

  const rolesLoader = useLoader<Role[]>(
    (signal) => queries.roles({ includeDeleted: true, signal }),
    [],
  );
  const { run: runRoles, reset: resetRoles } = rolesLoader;
  const refreshRoles = useCallback(async (signal?: AbortSignal) => {
    await runRoles({ signal });
  }, [runRoles]);
  const setRoles = useCallback<Dispatch<SetStateAction<Role[]>>>((value) => {
    rolesLoader.setData((prev) => (
      typeof value === "function"
        ? (value as (current: Role[]) => Role[])(prev)
        : value
    ));
  }, [rolesLoader.setData]);

  const loadTask = useCallback(async (signal?: AbortSignal): Promise<Task | null> => {
    const request = taskScope.current.begin(signal);
    try {
      const next = await api.getTask(id, { signal: request.signal });
      if (!request.isCurrent()) return null;
      setTask(next);
      setError(null);
      setGone(false);
      return next;
    } catch (err) {
      if (!request.isCurrent() || isAbortError(err)) return null;
      if (isNotFound(err)) {
        setGone(true);
        setError(null);
      } else {
        setError(String(err));
      }
      return null;
    }
  }, [id]);

  const resetCore = useCallback(() => {
    taskScope.current.cancel();
    setTask(null);
    setError(null);
    setRevisionNotice(null);
    setGone(false);
    setBusy(false);
    resetRoles();
  }, [resetRoles]);

  useEffect(() => {
    resetCore();
  }, [id, resetCore]);

  useEffect(() => () => {
    taskScope.current.cancel();
  }, []);

  return {
    initialRoute,
    tab,
    setTab,
    task,
    setTask,
    error,
    setError,
    revisionNotice,
    setRevisionNotice,
    gone,
    setGone,
    busy,
    setBusy,
    roles: rolesLoader.state.data,
    setRoles,
    rolesError: rolesLoader.state.error,
    refreshRoles,
    loadTask,
    resetCore,
  };
}
