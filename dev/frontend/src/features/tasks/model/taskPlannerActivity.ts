import type { Role, RunSummary, Task } from "../../../app/api";
import { isOnboardingRole } from "../../roles-runtime/api/roles";
import { isRunActiveStatus } from "../../../shared/domain/transitions";

const PLANNING_RUN_STATUSES = new Set(["created", "projecting", "running"]);

export interface PlannerActivity {
  plannerActive: boolean;
  planningActive: boolean;
}

/**
 * Derive the task's "planner running" / "Cindy planning" flags from runs.
 *
 * Kept pure so tab controllers only hold raw run data:
 * - suspended planner runs usually already produced a draft and wait for
 *   human approval, so they count as planner-active but not planning-active;
 * - clarify-origin runs never count as planning-active.
 */
export function derivePlannerActivity(
  task: Task | null,
  runs: readonly RunSummary[],
  roles: readonly Role[],
): PlannerActivity {
  if (!task) return { plannerActive: false, planningActive: false };
  const onboarding = new Set(roles.filter(isOnboardingRole).map((role) => role.slug));
  const isPlannerRun = (run: RunSummary) => run.role_slug === task.planner
    || run.role_slug === "cindy"
    || onboarding.has(run.role_slug);
  return {
    plannerActive: runs.some((run) => isRunActiveStatus(run.status)
      && isPlannerRun(run)),
    planningActive: runs.some((run) => PLANNING_RUN_STATUSES.has(run.status)
      && run.origin !== "clarify"
      && isPlannerRun(run)),
  };
}
