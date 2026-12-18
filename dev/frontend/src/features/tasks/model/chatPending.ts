import type { ClarificationState, Task, TimelineEvent } from "../../../app/api";
import type { TimelineFilter } from "../components/taskDetail/taskDetailHelpers";

export function filterTimelineEvents(
  timeline: readonly TimelineEvent[],
  kind: TimelineFilter,
): TimelineEvent[] {
  return timeline.filter((ev) => {
    if (kind === "all") return true;
    if (kind === "dialog") return ev.kind === "comment" || ev.kind === "mention";
    if (kind === "step") return ev.kind === "step" || ev.kind === "delegation";
    return ev.kind === kind;
  });
}

export function pendingQuestionCount(clarification: ClarificationState | null): number {
  return clarification?.questions
    ? clarification.questions.blocking.length + clarification.questions.open.length
    : (clarification?.blocking_open_questions?.length ?? 0)
      + (clarification?.legacy_open_questions?.length ?? 0);
}

export function cindyMentionVisible(
  task: Task | null,
  timeline: readonly TimelineEvent[],
): boolean {
  const planner = task?.planner || "cindy";
  let lastHuman = -1;
  timeline.forEach((ev, index) => {
    if (ev.role === "human") lastHuman = index;
  });
  return timeline.slice(lastHuman + 1).some((ev) => ev.kind === "mention"
    && (ev.role === "cindy" || ev.role === planner));
}

export interface ChatPendingState {
  pendingQuestions: number;
  cindyMentionVisible: boolean;
  awaitingQuestionMessage: boolean;
  cindyPending: boolean;
}

/**
 * "Cindy is still responding" rules: backend thinking flag, or a pending
 * question mention not yet visible in the timeline window.
 */
export function deriveChatPending(
  task: Task | null,
  clarification: ClarificationState | null,
  timeline: readonly TimelineEvent[],
): ChatPendingState {
  const pendingQuestions = pendingQuestionCount(clarification);
  const mentionVisible = cindyMentionVisible(task, timeline);
  const awaitingQuestionMessage = Boolean(
    clarification?.status === "in_progress"
    && clarification.waiting_for_human
    && pendingQuestions > 0
    && !mentionVisible);
  return {
    pendingQuestions,
    cindyMentionVisible: mentionVisible,
    awaitingQuestionMessage,
    cindyPending: Boolean(clarification?.thinking) || awaitingQuestionMessage,
  };
}
