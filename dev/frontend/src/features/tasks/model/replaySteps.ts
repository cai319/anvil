import type { TimelineEvent } from "../../../app/api";
import type { WorkflowStepStatus } from "../../../generated/statusVocabulary";
import { STATUS_META } from "../../workflow/model/workflowViewModel";

function stepStatus(status: string): WorkflowStepStatus {
  if (status === "rework" || status === "retrying" || status === "rejected") return "pending";
  if (status === "rework_exhausted") return "failed";
  if (status === "escalated") return "submitted";
  if (status === "planned") return "approved";
  if (Object.hasOwn(STATUS_META, status)) return status as WorkflowStepStatus;
  return "pending";
}

/** Index the chronological stream once. A seek may go backwards or skip events. */
export function indexReplaySteps(
  events: readonly TimelineEvent[],
  steps: readonly { step_id: string }[],
) {
  type Change = { at: number; status: WorkflowStepStatus };
  const history = new Map<string, Change[]>();
  for (const step of steps) history.set(step.step_id, []);
  if (history.size) events.forEach(({ kind, payload }, i) => {
    if (kind !== "step") return;
    // Canonical Slice identity wins over legacy step.
    const id = String(payload.slice_id ?? payload.step ?? "");
    if (id) history.get(id)?.push({ at: i + 1, status: stepStatus(String(payload.status ?? "")) });
  });
  // Keep just the last snapshot for the interval between step changes.
  let last: { start: number; end: number; states: ReadonlyMap<string, WorkflowStepStatus> } | undefined;
  return (cursor: number): ReadonlyMap<string, WorkflowStepStatus> => {
    if (last && cursor >= last.start && cursor < last.end) return last.states;
    let start = 0;
    let end = Infinity;
    const result = new Map<string, WorkflowStepStatus>();
    for (const [id, changes] of history) {
      let lo = 0;
      let hi = changes.length;
      while (lo < hi) {
        const mid = Math.floor((lo + hi) / 2);
        if (changes[mid].at <= cursor) lo = mid + 1;
        else hi = mid;
      }
      if (lo > 0) start = Math.max(start, changes[lo - 1].at);
      if (lo < changes.length) end = Math.min(end, changes[lo].at);
      result.set(id, changes[lo - 1]?.status ?? "pending");
    }
    last = { start, end, states: result };
    return result;
  };
}
