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
    const continuation = o.wake === "pending" && o.run_id
      ? `已排队唤醒 ${o.planner || "规划者"} 继续规划，工作流草案仍需审批` : "";
    if (o.action === "authorized") {
      const parts = [`已授权 ${o.planner || "planner"}`];
      if (o.needs_creation.length) parts.push(`待创建 ${o.needs_creation.join("、")}`);
      if (o.needs_planner.length) parts.push(`待绑定 ${o.needs_planner.join("、")}`);
      if (o.wake === "started") parts.push("已唤醒 planner");
      else if (o.wake === "skipped" || o.wake === "failed") {
        parts.push(`未唤醒${o.wake_reason ? `：${o.wake_reason}` : ""}`);
      }
      if (continuation) parts.push(continuation);
      else if (o.already_satisfied) parts.push("角色均已创建并绑定，可直接审批工作流");
      return parts.join("；");
    }
    const binding = o.action === "created_and_bound"
      ? `已创建并绑定：${o.created.join("、") || "无新角色"}`
        + (o.already_bound.length ? `；已存在：${o.already_bound.join("、")}` : "")
      : `已绑定已有角色：${o.bound.join("、") || o.already_bound.join("、") || "无"}`;
    return [binding, continuation].filter(Boolean).join("；");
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

const DETERMINISTIC_CONTEXT_FAILURE_CLASSES = [
  "context_input_missing",
  "context_input_invalid",
  "context_input_remediation",
  "evidence_contract_missing",
];

/** Fail-closed integrity errors: read-only, never auto-repaired or retried. */
const FORBIDDEN_CONTEXT_FAILURE_CLASSES = [
  "context_packet_forbidden",
];

const AUTO_REMEDIATION_PREFIXES = [
  "evidence_remediation",
  "context_remediation",
  "mixed_remediation",
];

/** #508/#509: deterministic context failures self-heal automatically; they
 * must never render manual runtime-resume / retry repair buttons. */
function blockerFailureCandidates(item: InboxItem): string[] {
  const meta = item.meta;
  if (!meta) return [];
  return [
    meta.failure_class,
    meta.runtime_quota_incident?.failure_class,
    meta.reason,
  ].map((value) => String(value ?? "").trim()).filter(Boolean);
}

function matchesFailureClasses(candidates: string[], classes: string[]): boolean {
  return candidates.some((candidate) => (
    classes.some((failureClass) => (
      candidate === failureClass
      || candidate.startsWith(`${failureClass}:`)
      || candidate.includes(failureClass)
    ))
  ));
}

export function isForbiddenContextBlocker(item: InboxItem): boolean {
  if (item.kind !== "blocker") return false;
  return matchesFailureClasses(
    blockerFailureCandidates(item), FORBIDDEN_CONTEXT_FAILURE_CLASSES);
}

export function isAutoRemediationBlocker(item: InboxItem): boolean {
  if (item.kind !== "blocker") return false;
  const meta = item.meta;
  if (!meta) return false;
  if (isForbiddenContextBlocker(item)) return false;
  if (meta.auto_remediation && typeof meta.auto_remediation === "object") {
    return true;
  }
  const candidates = blockerFailureCandidates(item);
  return (
    matchesFailureClasses(candidates, DETERMINISTIC_CONTEXT_FAILURE_CLASSES)
    || candidates.some((candidate) => (
      AUTO_REMEDIATION_PREFIXES.some((prefix) => candidate.startsWith(prefix))
    ))
  );
}

/** Read-only status copy for a blocker card handled by automatic remediation. */
export function autoRemediationBlockerText(item: InboxItem): string {
  const auto = item.meta?.auto_remediation;
  if (auto && typeof auto === "object") {
    const label = typeof auto.label === "string" ? auto.label.trim() : "";
    if (label) return label;
    const nextAt = typeof auto.next_at === "string" ? auto.next_at.trim() : "";
    if (auto.in_progress === false && nextAt) {
      return `已安排自动重试（${nextAt}），无需人工操作`;
    }
  }
  return "系统自动修复中，无需人工操作";
}

/** Read-only copy for fail-closed forbidden/integrity blockers. */
export function forbiddenContextBlockerText(_item: InboxItem): string {
  return "上下文完整性校验失败，已阻止人工重试";
}
