import type { Role, Task } from "../../../app/api";
import { isOnboardingRole } from "../../roles-runtime/api/roles";
import { MENTION_BOUNDARY } from "../components/taskDetail/taskDetailHelpers";

export interface MentionCandidate {
  slug: string;
  name: string;
}

/** Roles that may be assigned to the task (excludes onboarding assistants). */
export function assignableRoles(roles: readonly Role[]): Role[] {
  return roles.filter((role) => !role.deleted && !isOnboardingRole(role));
}

/**
 * Mention suggestions: task participants first, then Cindy/planner forced to
 * the front so they are never crowded out by the 10-item cap.
 */
export function buildMentionRoles(task: Task | null, roles: readonly Role[]): Role[] {
  const assignable = assignableRoles(roles);
  const assigned = new Set(task?.assignees ?? []);
  const base = assigned.size
    ? assignable.filter((role) => assigned.has(role.slug))
    : assignable;
  const onboarding = roles.find((role) => isOnboardingRole(role));
  const planner = task?.planner
    ? roles.find((role) => role.slug === task.planner)
    : undefined;
  const seen = new Set<string>();
  const extras = [onboarding, planner]
    .filter((role): role is Role => role !== undefined && !role.deleted)
    .filter((role) => {
      if (base.some((item) => item.slug === role.slug) || seen.has(role.slug)) {
        return false;
      }
      seen.add(role.slug);
      return true;
    });
  return [...extras, ...base];
}

/** Map both display names and slugs to the canonical role slug. */
export function buildRoleTokens(
  mentionRoles: readonly Role[],
  roles: readonly Role[],
): { tokens: Map<string, string>; displayNameFor: (slug: string) => string } {
  const tokens = new Map<string, string>();
  for (const role of mentionRoles) {
    tokens.set(role.slug.toLowerCase(), role.slug);
    if (role.display_name) tokens.set(role.display_name.toLowerCase(), role.slug);
  }
  tokens.set("human", "human");
  tokens.set("你（自然人）", "human");
  const displayNameFor = (slug: string) => (
    slug === "human"
      ? "你（自然人）"
      : (roles.find((role) => role.slug === slug)?.display_name || slug)
  );
  return { tokens, displayNameFor };
}

export function buildMentionCandidates(
  mentionRoles: readonly Role[],
  query: string,
): MentionCandidate[] {
  const lowerQuery = query.toLowerCase();
  const seen = new Set<string>();
  return mentionRoles.filter((role) => {
    if (seen.has(role.slug)) return false;
    seen.add(role.slug);
    if (!lowerQuery) return true;
    const name = role.display_name || role.slug;
    return role.slug.toLowerCase().includes(lowerQuery)
      || name.toLowerCase().includes(lowerQuery);
  }).map((role) => ({
    slug: role.slug,
    name: role.display_name || role.slug,
  })).slice(0, 10);
}

/** Parse the @-query at the caret; null when the caret is not in a mention. */
export function mentionQueryAt(
  value: string,
  caret: number | null,
): { start: number; query: string } | null {
  const pos = caret ?? value.length;
  const before = value.slice(0, pos);
  const at = before.lastIndexOf("@");
  if (at < 0) return null;
  const previous = at > 0 ? before[at - 1] : "";
  if (previous && !MENTION_BOUNDARY.test(previous)) return null;
  const query = before.slice(at + 1);
  if (/\s/.test(query)) return null;
  return { start: at, query };
}

function hasToken(text: string, token: string): boolean {
  const lower = text.toLowerCase();
  const needle = `@${token.toLowerCase()}`;
  let at = lower.indexOf(needle);
  while (at >= 0) {
    const next = text[at + needle.length];
    if (!next || /[\s，。；;:：,.!?！？、）)]/.test(next)) return true;
    at = lower.indexOf(needle, at + 1);
  }
  return false;
}

/** Resolve @mentions in the composer to canonical role slugs. */
export function resolveMentionTargets(
  text: string,
  mentionRoles: readonly Role[],
): string[] {
  return [...new Set(mentionRoles
    .filter((role) => hasToken(text, role.slug)
      || (role.display_name ? hasToken(text, role.display_name) : false))
    .map((role) => role.slug))];
}
