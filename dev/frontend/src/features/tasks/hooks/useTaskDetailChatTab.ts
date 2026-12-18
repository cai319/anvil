import {
  useCallback, useEffect, useMemo, useRef, useState,
  type Dispatch, type SetStateAction,
} from "react";
import {
  api,
  type BoardDraft, type ClarificationState, type Role, type RunSummary,
  type Task, type TaskDecision, type TimelineEvent,
} from "../../../app/api";
import { queries } from "../../../app/queries";
import { isAbortError } from "../../../shared/api/requestControl";
import { createRequestScope } from "../../../shared/data/requestScope";
import { useLoader } from "../../../shared/data/useLoader";
import {
  EMPTY_TIMELINE_PAGE_STATE, TIMELINE_PAGE_SIZE,
  applyEarlierTimelinePage, applyLatestTimelinePage,
  applyTimelineDeltaPage, latestTimelineEventKey,
  type TimelinePageState,
} from "../model/taskTimelinePage";
import { derivePlannerActivity } from "../model/taskPlannerActivity";

export interface TaskChatTabInput {
  id: string;
  task: Task | null;
  roles: Role[];
}

/**
 * Chat-tab data controller: timeline (incremental + paging), clarification,
 * decisions, drafts and runs. Every loader has abort/sequence guards and an
 * explicit error state; failures never collapse to empty data.
 */
export function useTaskDetailChatTab({ id, task, roles }: TaskChatTabInput) {
  const [timeline, setTimeline] = useState<TimelineEvent[]>([]);
  const [timelinePaging, setTimelinePaging] = useState<{
    nextCursor: string | null; hasMore: boolean; loadingEarlier: boolean;
  }>({ nextCursor: null, hasMore: false, loadingEarlier: false });
  const [timelineError, setTimelineError] = useState<string | null>(null);
  const [timelineLoading, setTimelineLoading] = useState(true);
  const [timelineEarlierError, setTimelineEarlierError] = useState<string | null>(null);
  const timelineStateRef = useRef<TimelinePageState>(EMPTY_TIMELINE_PAGE_STATE);
  const timelineIdRef = useRef(id);
  timelineIdRef.current = id;
  const timelineLoadingRef = useRef(false);
  const timelineScopeRef = useRef(createRequestScope());
  const earlierScopeRef = useRef(createRequestScope());

  const applyTimelineState = useCallback((next: TimelinePageState) => {
    timelineStateRef.current = next;
    setTimeline(next.events);
    setTimelinePaging({
      nextCursor: next.nextCursor,
      hasMore: next.hasMore,
      loadingEarlier: false,
    });
    setTimelineError(null);
    setTimelineLoading(false);
  }, []);

  const runsLoader = useLoader<RunSummary[]>(
    (signal) => queries.taskRuns(id, { signal }),
    [],
  );
  const clarificationLoader = useLoader<ClarificationState | null>(
    (signal) => api.getClarification(id, { signal }),
    null,
  );
  const decisionsLoader = useLoader<TaskDecision[]>(
    (signal) => api.listTaskDecisions(id, { signal }),
    [],
  );
  const draftsLoader = useLoader<BoardDraft[]>(
    (signal) => api.listDrafts(id, { signal }),
    [],
  );
  const { run: runRuns, reset: resetRuns } = runsLoader;
  const { run: runClarification, reset: resetClarification } = clarificationLoader;
  const { run: runDecisions, reset: resetDecisions } = decisionsLoader;
  const { run: runDrafts, reset: resetDraftsLoader } = draftsLoader;

  const setClarification = useCallback<Dispatch<SetStateAction<ClarificationState | null>>>(
    (value) => {
      clarificationLoader.setData((prev) => (
        typeof value === "function"
          ? (value as (current: ClarificationState | null) => ClarificationState | null)(prev)
          : value
      ));
    },
    [clarificationLoader.setData],
  );
  const setDrafts = useCallback<Dispatch<SetStateAction<BoardDraft[]>>>(
    (value) => {
      draftsLoader.setData((prev) => (
        typeof value === "function"
          ? (value as (current: BoardDraft[]) => BoardDraft[])(prev)
          : value
      ));
    },
    [draftsLoader.setData],
  );
  const setDecisions = useCallback<Dispatch<SetStateAction<TaskDecision[]>>>(
    (value) => {
      decisionsLoader.setData((prev) => (
        typeof value === "function"
          ? (value as (current: TaskDecision[]) => TaskDecision[])(prev)
          : value
      ));
    },
    [decisionsLoader.setData],
  );

  const refreshTimeline = useCallback(async (signal?: AbortSignal) => {
    const request = timelineScopeRef.current.begin(signal);
    const targetId = id;
    if (timelineStateRef.current.events.length === 0) setTimelineLoading(true);
    try {
      const current = timelineStateRef.current;
      const anchor = latestTimelineEventKey(current.events);
      let result: {
        page: Awaited<ReturnType<typeof api.getTaskTimeline>>;
        incremental: boolean;
      };
      if (!anchor) {
        const page = await queries.taskTimeline(id, {
          limit: TIMELINE_PAGE_SIZE, signal: request.signal,
        });
        result = { page, incremental: false };
      } else {
        const delta = await queries.taskTimeline(id, {
          limit: TIMELINE_PAGE_SIZE, after_id: anchor, signal: request.signal,
        });
        if (!delta.has_more) {
          result = { page: delta, incremental: true };
        } else {
          // More newer rows than one delta page: refetch the latest page so no
          // rows are skipped and the older-history cursor stays truthful.
          const latest = await queries.taskTimeline(id, {
            limit: TIMELINE_PAGE_SIZE, signal: request.signal,
          });
          result = { page: latest, incremental: false };
        }
      }
      if (!request.isCurrent() || timelineIdRef.current !== targetId) return;
      applyTimelineState(result.incremental
        ? applyTimelineDeltaPage(timelineStateRef.current, result.page)
        : applyLatestTimelinePage(timelineStateRef.current, result.page));
    } catch (error) {
      if (!request.isCurrent() || isAbortError(error)) return;
      if (timelineIdRef.current === targetId) {
        setTimelineError(String(error));
        setTimelineLoading(false);
      }
    }
  }, [id, applyTimelineState]);

  /** 会话页数据：每个资源独立落地、独立错误态，互不阻塞。 */
  const refreshChat = useCallback(async (signal?: AbortSignal) => {
    await Promise.all([
      refreshTimeline(signal),
      runRuns({ signal }),
      runClarification({ signal }),
      runDecisions({ signal }),
      runDrafts({ signal }),
    ]);
  }, [refreshTimeline, runRuns, runClarification, runDecisions, runDrafts]);

  /** 向更早加载一页时间线（按游标；不重拉完整历史）。 */
  const loadEarlierTimeline = useCallback(async () => {
    const targetId = id;
    const current = timelineStateRef.current;
    if (!current.hasMore || !current.nextCursor || timelineLoadingRef.current) return;
    timelineLoadingRef.current = true;
    setTimelineEarlierError(null);
    setTimelinePaging((prev) => ({ ...prev, loadingEarlier: true }));
    const request = earlierScopeRef.current.begin();
    try {
      const earlier = await api.getTaskTimeline(targetId, {
        limit: TIMELINE_PAGE_SIZE, cursor: current.nextCursor,
        signal: request.signal,
      });
      if (!request.isCurrent() || timelineIdRef.current !== targetId) return;
      applyTimelineState(
        applyEarlierTimelinePage(timelineStateRef.current, earlier));
    } catch (error) {
      if (!request.isCurrent() || isAbortError(error)) return;
      if (timelineIdRef.current === targetId) {
        setTimelineEarlierError(String(error));
      }
    } finally {
      timelineLoadingRef.current = false;
      if (timelineIdRef.current === targetId) {
        setTimelinePaging((prev) => ({ ...prev, loadingEarlier: false }));
      }
    }
  }, [id, applyTimelineState]);

  const refreshDrafts = useCallback(async (signal?: AbortSignal) => {
    await runDrafts({ signal });
  }, [runDrafts]);

  const runs = runsLoader.state.data;
  const clarification = clarificationLoader.state.data;
  const drafts = draftsLoader.state.data;
  const decisions = decisionsLoader.state.data;
  const { plannerActive, planningActive } = useMemo(
    () => derivePlannerActivity(task, runs, roles),
    [task, runs, roles],
  );

  useEffect(() => {
    timelineScopeRef.current.cancel();
    earlierScopeRef.current.cancel();
    timelineLoadingRef.current = false;
    setTimelineEarlierError(null);
    setTimelineError(null);
    setTimelineLoading(true);
    applyTimelineState(EMPTY_TIMELINE_PAGE_STATE);
    resetRuns();
    resetClarification();
    resetDecisions();
    resetDraftsLoader();
  }, [id, applyTimelineState, resetRuns, resetClarification, resetDecisions,
      resetDraftsLoader]);

  useEffect(() => () => {
    timelineScopeRef.current.cancel();
    earlierScopeRef.current.cancel();
  }, []);

  return {
    timeline,
    setTimeline,
    timelinePaging,
    timelineHasMore: timelinePaging.hasMore,
    timelineLoadingEarlier: timelinePaging.loadingEarlier,
    timelineError,
    timelineLoading,
    timelineEarlierError,
    loadEarlierTimeline,
    clarification,
    setClarification,
    clarificationError: clarificationLoader.state.error,
    drafts,
    setDrafts,
    draftsError: draftsLoader.state.error,
    decisions,
    setDecisions,
    decisionsError: decisionsLoader.state.error,
    runs,
    runsError: runsLoader.state.error,
    plannerActive,
    planningActive,
    refreshChat,
    refreshDrafts,
  };
}

export type TaskDetailChatTabModel = ReturnType<typeof useTaskDetailChatTab>;
