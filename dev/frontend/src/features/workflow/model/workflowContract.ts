/**
 * Workflow 契约视图的纯函数（#229）。
 *
 * 契约视图只读取 Contract 层：Meeple→Role 绑定、binding source、revision
 * 审批状态、Roster 与角色建议门禁。它永远不包含 cycle/slice 实例，
 * 也不替代执行看板。
 */
import type {
  WorkflowContract,
  WorkflowContractStep,
} from "../api/workflows";
import type { RoleSuggestionBlocker } from "../../roles-runtime/api/roles";

export type ContractStatus = "approved" | "draft" | "rejected" | "unknown";

export interface ContractStatusMeta {
  label: string;
  tone: "green" | "yellow" | "red" | "gray";
}

export const CONTRACT_STATUS_META: Record<ContractStatus, ContractStatusMeta> = {
  approved: { label: "已批准", tone: "green" },
  draft: { label: "待批准", tone: "yellow" },
  rejected: { label: "已驳回", tone: "red" },
  unknown: { label: "未知", tone: "gray" },
};

export interface ContractMappingRow {
  meepleKey: string;
  roleSlug: string;
  /** workflow / cycle；contract 层不会出现 template。 */
  source: string;
  sourceLabel: string;
  /** 当前映射与冻结 revision 不一致（绑定已被修改）。 */
  changed: boolean;
  /** 目标角色是否在任务 Roster 中。 */
  inRoster: boolean;
}

export interface ContractLogicalStepRow {
  logicalStepId: string;
  title: string;
  meepleSlot: string | null;
  roleSlug: string;
  verifierRole: string | null;
  bindingSource: string;
  bindingSourceLabel: string;
  entry: string[];
  acceptance: string[];
}

export interface ContractStepRow {
  stepId: string;
  title: string;
  meepleSlot: string | null;
  roleSlug: string;
  verifierRole: string | null;
  bindingSource: string;
  bindingSourceLabel: string;
  entry: string[];
  acceptance: string[];
  loopKey: string | null;
  logicalSteps: ContractLogicalStepRow[];
}

export interface ContractBlockerRow {
  draftId: string;
  status: string;
  reason: string;
  requestedAssignees: string[];
  missingRoles: string[];
  unboundRoles: string[];
  label: string;
}

export interface ContractView {
  status: ContractStatus;
  statusLabel: string;
  statusTone: ContractStatusMeta["tone"];
  revisionNo: number | null;
  approvedBy: string | null;
  approvedAt: string | null;
  rejectionReason: string | null;
  mapping: ContractMappingRow[];
  steps: ContractStepRow[];
  roster: string[];
  blockers: ContractBlockerRow[];
  bindingChanged: boolean;
  /** 无阻塞且 revision 为 draft 时才可批准。 */
  canApprove: boolean;
  /** draft 可以驳回；已批准的 revision 不可变。 */
  canReject: boolean;
  approveBlockedReason: string | null;
  /** 契约层不出现 cycle 实例（logical 层恒定 false）。 */
  hasCycles: false;
  definitionLayer: "logical" | "legacy_expanded";
  /** 旧版已展开 revision：只读展示，不冒充 logical。 */
  legacyExpanded: boolean;
}

export function contractStatus(raw: string | null | undefined): ContractStatus {
  return raw === "approved" || raw === "draft" || raw === "rejected"
    ? raw
    : "unknown";
}

export function bindingSourceLabel(source: string | null | undefined): string {
  return source === "cycle" ? "迭代覆盖 (cycle)" : "工作流 (workflow)";
}

function toStringList(raw: unknown): string[] {
  return Array.isArray(raw) ? raw.map((item) => String(item)) : [];
}

export function contractBlockerLabel(blocker: RoleSuggestionBlocker): string {
  const requested = blocker.requested_assignees?.join("、") || "—";
  if (blocker.reason === "pending_role_suggestion") {
    return `角色建议 ${blocker.draft_id} 待人工处理（${requested}）`;
  }
  const missing = blocker.missing_roles?.length
    ? `未创建：${blocker.missing_roles.join("、")}` : "";
  const unbound = blocker.unbound_roles?.length
    ? `未绑定：${blocker.unbound_roles.join("、")}` : "";
  const detail = [missing, unbound].filter(Boolean).join("；");
  return `角色授权已批准，等待 ${blocker.planner || "planner"} 创建/绑定`
    + (detail ? `（${detail}）` : "");
}

function stepRow(step: WorkflowContractStep): ContractStepRow {
  const source = step.role_binding_source || "workflow";
  return {
    stepId: String(step.step_id || ""),
    title: String(step.title || step.step_id || ""),
    meepleSlot: step.meeple_slot ?? null,
    roleSlug: String(step.role_slug || ""),
    verifierRole: step.verifier_role ?? null,
    bindingSource: source,
    bindingSourceLabel: bindingSourceLabel(source),
    entry: toStringList(step.entry),
    acceptance: toStringList(step.acceptance),
    loopKey: step.loop_key ?? null,
    logicalSteps: (step.logical_steps ?? []).map((logical) => {
      const logicalSource = logical.role_binding_source || "workflow";
      return {
        logicalStepId: String(logical.logical_step_id || ""),
        title: String(logical.title || logical.logical_step_id || ""),
        meepleSlot: logical.meeple_slot ?? null,
        roleSlug: String(logical.role_slug || ""),
        verifierRole: logical.verifier_role ?? null,
        bindingSource: logicalSource,
        bindingSourceLabel: bindingSourceLabel(logicalSource),
        entry: toStringList(logical.entry),
        acceptance: toStringList(logical.acceptance),
      };
    }),
  };
}

const EMPTY_VIEW: ContractView = {
  status: "unknown",
  statusLabel: CONTRACT_STATUS_META.unknown.label,
  statusTone: CONTRACT_STATUS_META.unknown.tone,
  revisionNo: null,
  approvedBy: null,
  approvedAt: null,
  rejectionReason: null,
  mapping: [],
  steps: [],
  roster: [],
  blockers: [],
  bindingChanged: false,
  canApprove: false,
  canReject: false,
  approveBlockedReason: null,
  hasCycles: false,
  definitionLayer: "logical",
  legacyExpanded: false,
};

/** 把契约读模型投影成只读视图；不读取任何 cycle/slice 数据。 */
/**
 * 是否渲染工作流契约面板。
 *
 * 已批准且没有待审修订、阻塞、绑定改动或契约层内容（Meeple 绑定 / 逻辑步骤）
 * 的扁平工作流，契约视图只会重复下方图谱的步骤列表，形成“重影”，因此隐藏；
 * 旧版没有 logical_steps 的扁平步骤同样属于重复展示。
 */
export function shouldShowContractPanel(
  view: ContractView,
  loaded: boolean,
  hasError: boolean,
): boolean {
  if (hasError) return true;
  if (!loaded) return false;
  return view.status !== "approved"
    || view.blockers.length > 0
    || view.bindingChanged
    || view.mapping.length > 0
    || view.steps.some((step) => step.logicalSteps.length > 0);
}

export function workflowContractView(
  contract: WorkflowContract | null | undefined,
): ContractView {
  if (!contract) return { ...EMPTY_VIEW };
  const status = contractStatus(contract.revision_status);
  const meta = CONTRACT_STATUS_META[status];
  const revisionBinding = contract.revision_binding ?? {};
  const sources = contract.binding_sources ?? {};
  const roster = contract.roster ?? [];
  const rosterSet = new Set(roster);
  const mapping = Object.entries(contract.meeple_role_binding ?? {})
    .map(([meepleKey, roleSlug]) => {
      const source = sources[meepleKey] || "workflow";
      return {
        meepleKey,
        roleSlug: String(roleSlug),
        source,
        sourceLabel: bindingSourceLabel(source),
        changed: revisionBinding[meepleKey] !== roleSlug,
        inRoster: rosterSet.has(String(roleSlug)),
      };
    })
    .sort((a, b) => a.meepleKey.localeCompare(b.meepleKey));
  const blockers = (contract.role_suggestion_blockers ?? []).map((blocker) => ({
    draftId: blocker.draft_id,
    status: blocker.status,
    reason: blocker.reason,
    requestedAssignees: blocker.requested_assignees ?? [],
    missingRoles: blocker.missing_roles ?? [],
    unboundRoles: blocker.unbound_roles ?? [],
    label: contractBlockerLabel(blocker),
  }));
  const definitionLayer = contract.definition_layer === "legacy_expanded"
    ? "legacy_expanded" : "logical";
  const bindingChanged = contract.binding_changed
    ?? mapping.some((row) => row.changed);
  const hasBlockers = blockers.length > 0;
  const canApprove = status === "draft" && !hasBlockers;
  const canReject = status === "draft";
  let approveBlockedReason: string | null = null;
  if (status === "approved") {
    approveBlockedReason = "revision 已批准；修改 Role 绑定后会退回待批准。";
  } else if (status === "rejected") {
    approveBlockedReason = "revision 已驳回；修改 Role 绑定后会退回待批准。";
  } else if (status === "unknown") {
    approveBlockedReason = "revision 状态未知，无法审批。";
  } else if (hasBlockers) {
    approveBlockedReason = "存在未解决的角色建议，需先由 human 处理。";
  }
  return {
    status,
    statusLabel: meta.label,
    statusTone: meta.tone,
    revisionNo: contract.revision_no ?? null,
    approvedBy: contract.approved_by ?? null,
    approvedAt: contract.approved_at ?? null,
    rejectionReason: contract.rejection_reason ?? null,
    mapping,
    steps: (contract.steps ?? []).map(stepRow),
    roster,
    blockers,
    bindingChanged,
    canApprove,
    canReject,
    approveBlockedReason,
    hasCycles: false,
    definitionLayer,
    legacyExpanded: contract.legacy_expanded ?? definitionLayer === "legacy_expanded",
  };
}

export interface BindingRow {
  meepleKey: string;
  roleSlug: string;
}

/** 编辑器的初始行：来自当前可写映射。 */
export function bindingRowsFrom(
  contract: WorkflowContract | null | undefined,
): BindingRow[] {
  return Object.entries(contract?.meeple_role_binding ?? {})
    .map(([meepleKey, roleSlug]) => ({ meepleKey, roleSlug: String(roleSlug) }))
    .sort((a, b) => a.meepleKey.localeCompare(b.meepleKey));
}

/** 把编辑行转换为绑定请求体；拒绝空 key/role 与非法 Meeple 前缀。 */
export function bindingMapFromRows(rows: BindingRow[]): {
  mapping: Record<string, string>;
  errors: string[];
} {
  const mapping: Record<string, string> = {};
  const errors: string[] = [];
  for (const row of rows) {
    const key = row.meepleKey.trim();
    const role = row.roleSlug.trim();
    if (!key && !role) continue;
    if (!key.startsWith("meeple_")) {
      errors.push(`Meeple key 必须以 meeple_ 开头：${key || "<空>"}`);
      continue;
    }
    if (!role) {
      errors.push(`${key} 还没有选择角色`);
      continue;
    }
    mapping[key] = role;
  }
  if (Object.keys(mapping).length === 0) {
    errors.push("至少需要一条 Meeple→Role 绑定");
  }
  return { mapping, errors };
}
