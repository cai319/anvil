import type { InboxDraftMeta, InboxItem } from "../api/inbox";
import type { RoleSuggestionOutcome } from "../../roles-runtime/api/roles";

/** Role-suggestion blocker copy shared by inbox cards and actions. */
export function roleBlockerText(
  blockers: InboxDraftMeta["role_suggestion_blockers"],
): string {
  if (!blockers?.length) return "";
  return blockers.map((b) => {
    if (b.reason === "pending_role_suggestion") {
      return `先处理角色建议 ${b.draft_id}（${b.requested_assignees.join("、")}）`;
    }
    const missing = b.missing_roles?.length ? `未创建：${b.missing_roles.join("、")}` : "";
    const unbound = b.unbound_roles?.length ? `未绑定：${b.unbound_roles.join("、")}` : "";
    return `角色授权已批准，等待 ${b.planner || "planner"} 创建/绑定`
      + (missing || unbound ? `（${[missing, unbound].filter(Boolean).join("；")}）` : "");
  }).join("；");
}

/** One-line result copy after approving a draft/role suggestion. */
export function roleOutcomeNotice(
  outcomes: Record<string, RoleSuggestionOutcome> | undefined,
): string {
  if (!outcomes || Object.keys(outcomes).length === 0) return "";
  return Object.values(outcomes).map((o) => {
    if (o.action === "authorized") {
      const parts = [`已授权 ${o.planner || "planner"}`];
      if (o.needs_creation.length) parts.push(`待创建 ${o.needs_creation.join("、")}`);
      if (o.needs_planner.length) parts.push(`待绑定 ${o.needs_planner.join("、")}`);
      if (o.wake === "started") parts.push("已唤醒 planner");
      else if (o.wake === "skipped" || o.wake === "failed") {
        parts.push(`未唤醒${o.wake_reason ? `：${o.wake_reason}` : ""}`);
      }
      if (o.already_satisfied) parts.push("角色均已创建并绑定，可直接审批工作流");
      return parts.join("；");
    }
    if (o.action === "created_and_bound") {
      return `已创建并绑定：${o.created.join("、") || "无新角色"}`
        + (o.already_bound.length ? `；已存在：${o.already_bound.join("、")}` : "");
    }
    return `已绑定已有角色：${o.bound.join("、") || o.already_bound.join("、") || "无"}`;
  }).join(" | ");
}

export function draftApprovalOutcomeNotice(result: {
  role_suggestions?: Record<string, RoleSuggestionOutcome>;
  warnings?: string[];
} | undefined): string | null {
  if (!result) return null;
  const roleNotice = roleOutcomeNotice(result.role_suggestions);
  const warnings = result.warnings?.length ? result.warnings.join("；") : "";
  return [roleNotice, warnings].filter(Boolean).join(" | ") || null;
}

export function isRoleSuggestionBlocked(meta: InboxDraftMeta | undefined): boolean {
  return (meta?.role_suggestion_blockers?.length ?? 0) > 0;
}

/** Primary approve button label for a draft card. */
export function draftApproveLabel(meta: InboxDraftMeta | undefined): string {
  if (isRoleSuggestionBlocked(meta)) return "先处理角色建议";
  if (meta?.draft_kind === "role_suggestion") {
    return meta.apply_mode === "authorize" ? "批准授权" : "批准并创建角色";
  }
  if (meta?.draft_kind === "workflow_revision") return "应用修订（不重启）";
  if (meta?.draft_kind === "workflow" && meta.running_workflow) {
    return "终止并重新执行";
  }
  return "批准落板";
}

/** Whether rejecting a draft should ask for written feedback. */
export function draftRejectNeedsFeedback(meta: InboxDraftMeta | undefined): boolean {
  return meta?.draft_kind === "workflow" || meta?.draft_kind === "workflow_revision";
}

export function isLessonClusterItem(item: InboxItem): boolean {
  return Boolean(item.meta?.cluster?.cluster_id);
}
