import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  type InboxItem,
  type Lesson,
  type Role,
} from "../../../app/api";
import { queries } from "../../../app/queries";
import { isAbortError } from "../../../shared/api/requestControl";
import { loadPhase } from "../../../shared/data/loadState";
import { useLoader } from "../../../shared/data/useLoader";
import { useMutationGuard } from "../../../shared/data/useMutationGuard";
import { classifyActionFailure } from "../../../shared/domain/actionOutcomes";
import { useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { confirmDialog, promptDialog } from "../../../shared/ui/dialogs";
import { useNow } from "../../../shared/ui/time";
import { normalizeLesson } from "../../knowledge/components/knowledge/LessonDetail";
import {
  bucketCounts,
  filterInbox,
  groupInbox,
  type InboxBucketKey,
} from "../model/inboxLayout";
import {
  draftApprovalOutcomeNotice,
  draftRejectNeedsFeedback,
  roleBlockerText,
  isRoleSuggestionBlocked,
} from "../model/inboxRules";

export interface InboxController {
  items: InboxItem[];
  roles: Role[];
  loaded: boolean;
  loading: boolean;
  error: string | null;
  actionError: string | null;
  loadError: string | null;
  lessonsError: string | null;
  rolesError: string | null;
  notice: string | null;
  boardBlock: string | null;
  busy: boolean;
  busyId: string | null;
  bucket: InboxBucketKey;
  setBucket: (bucket: InboxBucketKey) => void;
  expandedId: string | null;
  setExpandedId: (id: string | null) => void;
  reviewTarget: { wid: string; sid: string; taskId: string | null } | null;
  setReviewTarget: (target: {
    wid: string; sid: string; taskId: string | null;
  } | null) => void;
  lessonDetail: Lesson | null;
  setLessonDetail: (lesson: Lesson | null) => void;
  counts: ReturnType<typeof bucketCounts>;
  shown: InboxItem[];
  sections: ReturnType<typeof groupInbox>;
  inboxPhase: ReturnType<typeof loadPhase>;
  actionableCount: number;
  now: number;
  refresh: (options?: { silent?: boolean }) => Promise<void>;
  act: <T>(
    id: string,
    fn: () => Promise<T>,
    taskId?: string,
  ) => Promise<T | undefined>;
  approveDraftItem: (item: InboxItem, raw: string) => Promise<void>;
  rejectDraftItem: (item: InboxItem, raw: string) => Promise<void>;
  openLesson: (item: InboxItem, lessonId: string) => Promise<void>;
  requestLessonCompletion: () => Promise<{
    status: "already_complete" | "already_queued" | "deduped" | "requested";
    role?: string;
    queued?: boolean;
    completion?: Lesson["completion"];
  }>;
}

/**
 * Inbox data controller: abortable/sequence-guarded loaders with explicit
 * errors, keyed mutation guard, shared conflict/timeout classification and
 * lesson detail loading. The component renders state and dispatches actions.
 */
export function useInboxController(): InboxController {
  const inboxLoader = useLoader<{
    count: number; notice_count: number; items: InboxItem[];
  }>(
    (signal) => queries.inbox({ signal }),
    { count: 0, notice_count: 0, items: [] },
  );
  const lessonsLoader = useLoader<Lesson[]>(
    (signal) => api.listLessons("pending", undefined, { signal }),
    [],
  );
  const rolesLoader = useLoader<Role[]>(
    (signal) => queries.roles({ signal }),
    [],
  );
  const { run: runInbox } = inboxLoader;
  const { run: runLessons } = lessonsLoader;
  const { run: runRoles } = rolesLoader;
  const mutations = useMutationGuard();
  const { run: runMutation } = mutations;

  const [bucket, setBucket] = useState<InboxBucketKey>("all");
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [boardBlock, setBoardBlock] = useState<string | null>(null);
  const [reviewTarget, setReviewTarget] = useState<
    { wid: string; sid: string; taskId: string | null } | null
  >(null);
  const [lessonDetail, setLessonDetail] = useState<Lesson | null>(null);

  const lessonControllerRef = useRef<AbortController | null>(null);
  const lessonSequenceRef = useRef(0);
  useEffect(() => () => {
    lessonSequenceRef.current += 1;
    lessonControllerRef.current?.abort();
  }, []);

  const refresh = useCallback(async (options?: { silent?: boolean }) => {
    await Promise.all([
      runInbox({ silent: options?.silent }),
      runLessons({ silent: options?.silent }),
    ]);
  }, [runInbox, runLessons]);

  useEffect(() => {
    void refresh();
    void runRoles();
  }, [refresh, runRoles]);

  useLiveRefresh(() => refresh({ silent: true }), {
    topics: ["task", "proposal"],
    tickMinGapMs: 5_000,
    pollMs: 30_000,
    initial: false,
  });

  const items = useMemo(() => {
    const byId = new Map(lessonsLoader.state.data.map((lesson) => [lesson.id, lesson]));
    return inboxLoader.state.data.items.map((item) => {
      if (item.kind !== "lesson") return item;
      // Consolidation exception cards carry a cluster payload, not a lesson
      // card; do not try to resolve a lesson id from the cluster item id.
      if (item.meta?.cluster) return item;
      const lid = item.meta?.lesson_id || item.id.split(":", 2)[1];
      const full = item.meta?.lesson || byId.get(lid);
      if (!full) return item;
      const lesson = normalizeLesson(full);
      return {
        ...item,
        title: lesson.title || item.title,
        detail: lesson.tldr || item.detail,
        meta: { ...item.meta, lesson_id: lid, lesson },
      };
    });
  }, [inboxLoader.state.data.items, lessonsLoader.state.data]);

  const act = useCallback(async <T,>(
    id: string,
    fn: () => Promise<T>,
    taskId?: string,
  ): Promise<T | undefined> => {
    setActionError(null);
    setBoardBlock(null);
    setNotice(null);
    const result = await runMutation(id, fn);
    if (result.status === "skipped") return undefined;
    if (result.status === "failed") {
      const failure = classifyActionFailure(result.error, { taskId });
      if (failure.severity === "silent") return undefined;
      if (failure.boardBlockTaskId) {
        setBoardBlock(failure.boardBlockTaskId);
        await refresh();
      } else if (failure.notice) {
        setNotice(failure.notice);
        await refresh();
      } else {
        setActionError(failure.message);
      }
      return undefined;
    }
    await refresh();
    return result.value;
  }, [runMutation, refresh]);

  const approveDraftItem = useCallback(async (item: InboxItem, raw: string) => {
    const meta = item.meta;
    if (isRoleSuggestionBlocked(meta)) {
      setNotice(roleBlockerText(meta?.role_suggestion_blockers));
      return;
    }
    const showResult = async (
      result: Awaited<ReturnType<typeof api.approveDraft>> | undefined,
    ) => {
      if (!result) return;
      setNotice(draftApprovalOutcomeNotice(result));
    };
    if (meta?.draft_kind === "role_suggestion") {
      const mode = meta.apply_mode || "create_bind";
      const roles = meta.requested_assignees?.length
        ? meta.requested_assignees
        : (meta.suggested_roles || []).map((role) => role.slug);
      const roleText = roles.join("、");
      const missing = (meta.suggested_roles || [])
        .filter((role) => role.exists === false).map((role) => role.slug);
      const message = mode === "authorize"
        ? `将授权规划者创建/绑定：${roleText}。`
          + (missing.length ? ` 需要新建：${missing.join("、")}。` : "")
          + " 审批本身不会立即改 Roster；角色创建并绑定前，工作流批准会保持锁定。"
        : `将创建不存在的角色并绑定：${roleText}。`
          + (meta.covered_by_running_workflow === false
            ? " 当前 running workflow 未覆盖这些角色，批准会被拒绝，需先提交工作流修订。"
            : " 批准后工作流即可进入审批。");
      const ok = await confirmDialog({
        title: mode === "authorize" ? "批准角色追加授权？" : "批准并创建角色？",
        message,
        confirmLabel: mode === "authorize" ? "批准授权" : "批准并创建",
      });
      if (!ok) return;
      const result = await act(item.id, () => api.approveDraft([raw]));
      await showResult(result);
      return;
    }
    if (meta?.draft_kind === "workflow_revision") {
      const impact = meta.workflow_revision?.impact;
      const rerunNote = impact?.classification === "safe_external"
        ? "\n旁路节点完成后，目标步骤会等待其结果再继续或重跑。"
        : "";
      const ok = await confirmDialog({
        title: "应用工作流增量修订？",
        message: `${impact?.summary || ""}\n当前执行会继续，不会终止或从头重跑。${rerunNote}`,
        confirmLabel: "应用修订",
      });
      if (!ok) return;
      const result = await act(item.id, () => api.approveDraft([raw]));
      await showResult(result);
      return;
    }
    if (meta?.draft_kind === "workflow" && meta.running_workflow) {
      const ok = await confirmDialog({
        title: `终止第 ${meta.running_execution_no || 1} 次执行并重新开始？`,
        message: "批准后将终止当前执行并从头重新开始；旧执行会保留为历史，"
          + "但不会中途替换。",
        confirmLabel: "终止并重跑",
        danger: true,
      });
      if (!ok) return;
      const reason = await promptDialog({
        title: "重新执行原因",
        message: "可留空。原因会写入任务会话，便于追溯。",
        confirmLabel: "继续",
        input: { placeholder: "为什么需要重新执行？" },
      });
      if (reason === null) return;
      const result = await act(item.id, () => api.approveDraft([raw], {
        restart_running: true,
        restart_reason: reason.trim() || undefined,
      }));
      await showResult(result);
      return;
    }
    const result = await act(item.id, () => api.approveDraft([raw]));
    await showResult(result);
  }, [act]);

  const rejectDraftItem = useCallback(async (item: InboxItem, raw: string) => {
    if (!draftRejectNeedsFeedback(item.meta)) {
      await act(item.id, () => api.rejectDraftById(raw));
      return;
    }
    const rawFeedback = await promptDialog({
      title: "驳回草案",
      message: "意见会发给 Cindy / planner，用于重新评估。",
      confirmLabel: "驳回",
      danger: true,
      input: {
        label: "驳回意见",
        placeholder: "请说明需要调整的地方",
        multiline: true,
      },
    });
    if (rawFeedback === null) return;
    await act(item.id, () => api.rejectDraftById(
      raw, rawFeedback.trim() || undefined));
  }, [act]);

  const openLesson = useCallback(async (item: InboxItem, lid: string) => {
    setActionError(null);
    // 优先使用收件箱已返回的完整 lesson，避免多一次请求/旧后端缺少详情路由。
    if (item.meta?.lesson) {
      lessonSequenceRef.current += 1;
      lessonControllerRef.current?.abort();
      setLessonDetail(item.meta.lesson);
      return;
    }
    lessonSequenceRef.current += 1;
    const sequence = lessonSequenceRef.current;
    lessonControllerRef.current?.abort();
    const controller = new AbortController();
    lessonControllerRef.current = controller;
    try {
      const lesson = await api.getLesson(lid, { signal: controller.signal });
      if (sequence !== lessonSequenceRef.current || controller.signal.aborted) return;
      setLessonDetail(lesson);
    } catch (error) {
      if (sequence !== lessonSequenceRef.current || isAbortError(error)) return;
      const failure = classifyActionFailure(error);
      if (failure.severity !== "silent") setActionError(failure.message);
    }
  }, []);

  const requestLessonCompletion = useCallback(async () => {
    if (!lessonDetail) return { status: "already_complete" as const };
    setActionError(null);
    const result = await runMutation(
      `lesson-completion:${lessonDetail.id}`,
      () => api.requestLessonCompletion(lessonDetail.id),
    );
    if (result.status === "skipped") return { status: "deduped" as const };
    if (result.status === "failed") {
      const failure = classifyActionFailure(result.error);
      if (failure.severity === "notice") setNotice(failure.notice);
      else if (failure.severity === "error") setActionError(failure.message);
      throw result.error;
    }
    setLessonDetail({ ...lessonDetail, completion: result.value.completion });
    await refresh();
    return result.value;
  }, [lessonDetail, runMutation, refresh]);

  const now = useNow(30_000);
  const counts = useMemo(() => bucketCounts(items), [items]);
  const shown = useMemo(() => filterInbox(items, bucket), [items, bucket]);
  const sections = useMemo(() => groupInbox(shown, now), [shown, now]);
  const actionableCount = counts.decide + counts.respond + counts.follow;
  const loadError = inboxLoader.state.error;
  const error = actionError ?? loadError;
  const inboxPhase = loadPhase({
    loaded: inboxLoader.state.loaded,
    error: loadError,
    count: shown.length,
  });

  return {
    items,
    roles: rolesLoader.state.data,
    loaded: inboxLoader.state.loaded,
    loading: inboxLoader.state.loading,
    error,
    actionError,
    loadError,
    lessonsError: lessonsLoader.state.error,
    rolesError: rolesLoader.state.error,
    notice,
    boardBlock,
    busy: mutations.busy,
    busyId: mutations.activeKeys[0] ?? null,
    bucket,
    setBucket,
    expandedId,
    setExpandedId,
    reviewTarget,
    setReviewTarget,
    lessonDetail,
    setLessonDetail,
    counts,
    shown,
    sections,
    inboxPhase,
    actionableCount,
    now,
    refresh,
    act,
    approveDraftItem,
    rejectDraftItem,
    openLesson,
    requestLessonCompletion,
  };
}
