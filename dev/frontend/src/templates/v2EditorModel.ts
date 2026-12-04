/**
 * Template v2 编辑器模型（#228）。
 *
 * Template v2 只有 Meeple 与 Logical Step：不写具体 Role，也不含 cycle 实例。
 * 这里保持纯函数，便于前端测试覆盖创建/编辑/校验，并确保视图永不引入
 * Role/cycle 字段。
 */
import type {
  TemplateDecisionAuthority,
  TemplateDecisionFields,
  TemplateLogicalStep,
  TemplateLogicalStepKind,
  TemplateLoopKind,
  TemplateMeeple,
  TemplateRiskLevel,
  TemplateStepKind,
  TemplateStepV2,
  TemplateValidationIssue,
  WorkflowTemplateDefinitionV2,
} from "../api/client";

export const MEEPLE_KEY_RE = /^meeple_[a-z0-9_]+$/;
export const STEP_KINDS: TemplateStepKind[] = [
  "flat", "loop", "split_plan", "decision",
];
export const LOGICAL_STEP_KINDS: TemplateLogicalStepKind[] = ["task", "decision"];
export const DECISION_AUTHORITIES: TemplateDecisionAuthority[] = ["", "ai", "human", "joint"];
export const RISK_LEVELS: TemplateRiskLevel[] = ["normal", "high", "critical"];
export const DECISION_OPTION_DECISIONS = ["approve", "reject", "escalate"] as const;
export const LOOP_KINDS: TemplateLoopKind[] = [
  "delivery",
  "verification",
  "integration",
  "refactor",
];
const LOOP_HEADER_DEAD_FIELDS = [
  "gate", "verifier_meeple", "reviewer_meeple", "on_reject", "max_rework",
  "decision_authority", "risk_level", "reversible", "decision_question",
  "decision_options", "escalate", "evidence_required",
] as const;

/** v2 模板禁止出现的字段；UI 生成的 definition 不应包含它们。 */
export const V2_FORBIDDEN_KEYS = [
  "role_slots",
  "role_slot",
  "role_slug",
  "role",
  "execute_role",
  "verify_role",
  "reviewer",
  "reviewer_role",
  "verifier",
  "verifier_role",
  "decision_role",
  "lead_role",
  "cycles",
  "cycle_key",
  "cycle_id",
] as const;

/** Role fields that must never appear on a step/logical step. */
const V2_STEP_ROLE_KEYS = [
  "role", "role_slug", "reviewer", "verifier", "verifier_role",
  "default_role", "bound_role",
] as const;

function hasAnyKey(node: unknown, keys: readonly string[]): string[] {
  if (!node || typeof node !== "object") return [];
  const record = node as Record<string, unknown>;
  return keys.filter((key) => Object.prototype.hasOwnProperty.call(record, key));
}

type V2Def = WorkflowTemplateDefinitionV2;

export function isV2Definition(value: unknown): value is V2Def {
  return Boolean(value) && typeof value === "object"
    && (value as { schema_version?: number }).schema_version === 2;
}

export function blankV2Definition(): V2Def {
  return { schema_version: 2, meeple_slots: [], steps: [] };
}

export function cloneV2Definition(definition: V2Def): V2Def {
  return JSON.parse(JSON.stringify(definition)) as V2Def;
}

/** 递归收集 definition 中出现的禁用字段名（用于“无 Role/cycle”校验）。 */
export function forbiddenV2Fields(value: unknown): string[] {
  const forbidden = new Set<string>(V2_FORBIDDEN_KEYS);
  const found = new Set<string>();
  const walk = (node: unknown): void => {
    if (Array.isArray(node)) {
      node.forEach(walk);
      return;
    }
    if (!node || typeof node !== "object") return;
    for (const [key, item] of Object.entries(node)) {
      if (forbidden.has(key)) found.add(key);
      walk(item);
    }
  };
  walk(value);
  return [...found].sort();
}

export function linesToItems(text: string): string[] {
  return text.split("\n").map((line) => line.trim()).filter(Boolean);
}

export function itemsToLines(items: string[] | undefined): string {
  return (items || []).join("\n");
}

function nextNumbered(prefix: string, existing: Iterable<string>): string {
  const used = new Set(existing);
  let n = 1;
  while (used.has(`${prefix}${n}`)) n += 1;
  return `${prefix}${n}`;
}

export function nextMeepleKey(definition: V2Def): string {
  return nextNumbered("meeple_", definition.meeple_slots.map((slot) => slot.meeple_key));
}

export function addMeeple(definition: V2Def, label: string, key?: string): V2Def {
  const next = cloneV2Definition(definition);
  const meepleKey = (key || "").trim() || nextMeepleKey(next);
  const slot: TemplateMeeple = { meeple_key: meepleKey, label: label.trim() || meepleKey };
  next.meeple_slots = [...next.meeple_slots, slot];
  return next;
}

/** 某个 Meeple 被哪些 Step / Logical Step 引用，例如 ["S1", "S2.L1"]。 */
export function meepleUsage(definition: V2Def): Record<string, string[]> {
  const usage: Record<string, string[]> = {};
  const add = (key: string | undefined, ref: string) => {
    if (!key) return;
    usage[key] = [...new Set([...(usage[key] || []), ref])];
  };
  for (const step of definition.steps || []) {
    add(step.meeple_slot, step.step_id);
    add(step.verifier_meeple || undefined, step.step_id);
    add(step.reviewer_meeple || undefined, step.step_id);
    for (const logical of step.loop?.body || []) {
      add(logical.meeple_slot, `${step.step_id}.${logical.logical_step_id}`);
      add(logical.verifier_meeple || undefined,
        `${step.step_id}.${logical.logical_step_id}`);
      add(logical.reviewer_meeple || undefined,
        `${step.step_id}.${logical.logical_step_id}`);
    }
  }
  return usage;
}

export function removeMeeple(definition: V2Def, key: string): V2Def {
  const next = cloneV2Definition(definition);
  next.meeple_slots = next.meeple_slots.filter((slot) => slot.meeple_key !== key);
  for (const step of next.steps) {
    if (step.meeple_slot === key) step.meeple_slot = "";
    if (step.verifier_meeple === key) step.verifier_meeple = null;
    if (step.reviewer_meeple === key) step.reviewer_meeple = null;
    for (const logical of step.loop?.body || []) {
      if (logical.meeple_slot === key) logical.meeple_slot = "";
      if (logical.verifier_meeple === key) logical.verifier_meeple = null;
      if (logical.reviewer_meeple === key) logical.reviewer_meeple = null;
    }
  }
  return next;
}

export function nextStepId(definition: V2Def): string {
  return nextNumbered("S", definition.steps.map((step) => step.step_id));
}

export function firstMeepleKey(definition: V2Def): string {
  return definition.meeple_slots[0]?.meeple_key || "";
}

export function addStep(definition: V2Def, kind: TemplateStepKind = "flat"): V2Def {
  const next = cloneV2Definition(definition);
  const stepId = nextStepId(next);
  const step: TemplateStepV2 = {
    step_id: stepId,
    kind,
    title: kind === "loop" ? "新增交付循环"
      : kind === "split_plan" ? "新增切片计划"
        : kind === "decision" ? "新增决策" : "新增步骤",
    entry: [],
    acceptance: [],
    depends_on: [],
  };
  if (kind === "loop") {
    // Loop Step 自身不绑定 Meeple；角色由 Loop Body 的 Logical Step 声明。
    step.loop = { loop_key: `L${stepId.slice(1)}`, loop_kind: "delivery", body: [] };
    step.split_plan_producer_step_id = "";
  } else {
    step.meeple_slot = firstMeepleKey(next);
    if (kind === "decision") {
      step.on_reject = [];
      step.max_rework = 2;
    }
  }
  next.steps = [...next.steps, step];
  return next;
}

export function removeStep(definition: V2Def, stepId: string): V2Def {
  const next = cloneV2Definition(definition);
  next.steps = next.steps.filter((step) => step.step_id !== stepId);
  for (const step of next.steps) {
    step.depends_on = (step.depends_on || []).filter((dep) => dep !== stepId);
    step.on_reject = (step.on_reject || []).filter((dep) => dep !== stepId);
    for (const logical of step.loop?.body || []) {
      logical.on_reject = (logical.on_reject || []).filter((dep) => dep !== stepId);
    }
    if (step.split_plan_producer_step_id === stepId) step.split_plan_producer_step_id = "";
  }
  return next;
}

export function updateStep(
  definition: V2Def,
  stepId: string,
  patch: Partial<TemplateStepV2>,
): V2Def {
  const next = cloneV2Definition(definition);
  const step = next.steps.find((item) => item.step_id === stepId);
  if (step) Object.assign(step, patch);
  return next;
}

/** 切换步骤类型；离开 loop 时移除循环定义，避免残留。 */
export function setStepKind(definition: V2Def, stepId: string, kind: TemplateStepKind): V2Def {
  const next = cloneV2Definition(definition);
  const step = next.steps.find((item) => item.step_id === stepId);
  if (!step) return next;
  step.kind = kind;
  if (kind === "loop") {
    if (!step.loop) {
      step.loop = { loop_key: `L${stepId.slice(1)}`, loop_kind: "delivery", body: [] };
    }
    delete step.meeple_slot;
    for (const field of LOOP_HEADER_DEAD_FIELDS) delete step[field];
    step.split_plan_producer_step_id = step.split_plan_producer_step_id || "";
  } else {
    delete step.loop;
    delete step.split_plan_producer_step_id;
    if (!step.meeple_slot) step.meeple_slot = firstMeepleKey(next);
    if (kind !== "decision") {
      delete step.on_reject;
      delete step.max_rework;
      delete step.decision_authority;
      delete step.risk_level;
      delete step.reversible;
      delete step.decision_question;
      delete step.decision_options;
      delete step.escalate;
    } else {
      // decision 步骤不能同时是人工审核门（引擎不变量）。
      delete step.gate;
      if (!step.on_reject) step.on_reject = [];
      if (step.max_rework === undefined) step.max_rework = 2;
    }
  }
  return next;
}

export function addLogicalStep(definition: V2Def, stepId: string): V2Def {
  const next = cloneV2Definition(definition);
  const step = next.steps.find((item) => item.step_id === stepId);
  if (!step?.loop || step.loop.body.length >= 6) return next;
  const existing = step.loop.body.map((logical) => logical.logical_step_id);
  const logical: TemplateLogicalStep = {
    logical_step_id: nextNumbered(`${stepId}_L`, existing),
    title: "新增逻辑步骤",
    meeple_slot: firstMeepleKey(next),
    entry: [],
    acceptance: [],
    depends_on: [],
  };
  step.loop.body = [...step.loop.body, logical];
  return next;
}

export function removeLogicalStep(
  definition: V2Def,
  stepId: string,
  logicalStepId: string,
): V2Def {
  const next = cloneV2Definition(definition);
  const step = next.steps.find((item) => item.step_id === stepId);
  if (!step?.loop) return next;
  step.loop.body = step.loop.body.filter((item) => item.logical_step_id !== logicalStepId);
  for (const logical of step.loop.body) {
    logical.depends_on = (logical.depends_on || []).filter((dep) => dep !== logicalStepId);
    logical.on_reject = (logical.on_reject || []).filter((dep) => dep !== logicalStepId);
  }
  return next;
}

export function updateLogicalStep(
  definition: V2Def,
  stepId: string,
  logicalStepId: string,
  patch: Partial<TemplateLogicalStep>,
): V2Def {
  const next = cloneV2Definition(definition);
  const step = next.steps.find((item) => item.step_id === stepId);
  const logical = step?.loop?.body.find((item) => item.logical_step_id === logicalStepId);
  if (logical) Object.assign(logical, patch);
  return next;
}

/** 用于选择项：能作为 producer 的步骤（flat / split_plan）。 */
export function producerCandidates(definition: V2Def): TemplateStepV2[] {
  return definition.steps.filter(
    (step) => (step.kind || "flat") === "flat" || step.kind === "split_plan",
  );
}

export interface V2IssueScope {
  kind: "template" | "meeple" | "step" | "logical";
  label: string;
  stepId?: string;
  logicalStepId?: string;
  meepleKey?: string;
}

/**
 * 把校验问题定位到 Step / Logical Step / Meeple。
 * 后端 Logical Step 报错沿用 `Logical Step S2.L1 ...` 文案，这里解析出坐标。
 */
export function issueScope(issue: TemplateValidationIssue): V2IssueScope {
  const matched = /Logical Step ([A-Za-z0-9_.-]+)/.exec(issue.message);
  if (matched) {
    const full = matched[1].replace(/[.。]+$/, "");
    const dot = full.indexOf(".");
    const stepId = dot >= 0 ? full.slice(0, dot) : full;
    const logicalStepId = dot >= 0 ? full.slice(dot + 1) : full;
    return { kind: "logical", label: `Logical Step ${full}`, stepId, logicalStepId };
  }
  if (issue.node_id) {
    return { kind: "step", label: `Step ${issue.node_id}`, stepId: issue.node_id };
  }
  if (issue.slot_key) {
    return { kind: "meeple", label: `Meeple ${issue.slot_key}`, meepleKey: issue.slot_key };
  }
  return { kind: "template", label: "Template" };
}

function issue(
  severity: "error" | "warning",
  code: string,
  message: string,
  extra: { node_id?: string; slot_key?: string } = {},
): TemplateValidationIssue {
  return {
    severity,
    code,
    message,
    node_id: extra.node_id ?? null,
    slot_key: extra.slot_key ?? null,
  };
}

function isTextList(value: unknown): value is string[] {
  return Array.isArray(value);
}

type ReviewNode = TemplateDecisionFields & {
  reviewer_meeple?: string | null;
  verifier_meeple?: string | null;
};

function ref(node: ReviewNode, field: "reviewer_meeple" | "verifier_meeple"): string {
  return String(node[field] || "").trim();
}

function ancestorsOf(deps: Map<string, string[]>, sid: string): Set<string> {
  const found = new Set<string>();
  const stack = [...(deps.get(sid) || [])];
  while (stack.length) {
    const current = stack.pop()!;
    if (found.has(current)) continue;
    found.add(current);
    stack.push(...(deps.get(current) || []));
  }
  return found;
}

function validateReviewRefs(
  node: ReviewNode,
  issues: TemplateValidationIssue[],
  opts: {
    nodeId: string;
    slots: Map<string, TemplateMeeple>;
    executor: string;
    kind: "step" | "logical";
  },
): string {
  const detail = opts.kind === "step" ? opts.nodeId : undefined;
  for (const field of ["verifier_meeple", "reviewer_meeple"] as const) {
    const value = ref(node, field);
    if (value && !opts.slots.has(value)) {
      issues.push(issue("error", "unknown_meeple_ref",
        `${opts.kind === "step" ? "步骤" : "Logical Step"} ${opts.nodeId} 的 ${field} 引用未知 Meeple ${value}`,
        { node_id: detail, slot_key: value }));
    }
  }
  const verifier = ref(node, "verifier_meeple");
  const reviewer = ref(node, "reviewer_meeple");
  if (verifier && reviewer && verifier !== reviewer) {
    issues.push(issue("error", "reviewer_verifier_conflict",
      `${opts.kind === "step" ? "步骤" : "Logical Step"} ${opts.nodeId} 的 verifier_meeple 与 reviewer_meeple 必须一致`,
      { node_id: detail }));
  }
  const effective = verifier || reviewer;
  if (effective && opts.executor && effective === opts.executor) {
    issues.push(issue("error", "reviewer_same_as_executor",
      `${opts.kind === "step" ? "步骤" : "Logical Step"} ${opts.nodeId} 的审核人不能与执行人相同 (${opts.executor})`,
      { node_id: detail }));
  }
  if (node.gate !== undefined && typeof node.gate !== "boolean") {
    issues.push(issue("error", "invalid_gate",
      `${opts.kind === "step" ? "步骤" : "Logical Step"} ${opts.nodeId} 的 gate 必须是布尔值`,
      { node_id: detail }));
  }
  if (node.gate === true && !effective) {
    issues.push(issue("warning", "gate_without_reviewer",
      `${opts.kind === "step" ? "步骤" : "Logical Step"} ${opts.nodeId} 是审核门但未设置 reviewer Meeple`,
      { node_id: detail }));
  }
  return effective;
}

function validateDecisionMeta(
  node: TemplateDecisionFields,
  issues: TemplateValidationIssue[],
  opts: { nodeId: string; isDecision: boolean; kind: "step" | "logical" },
): void {
  const label = `${opts.kind === "step" ? "步骤" : "Logical Step"} ${opts.nodeId}`;
  const detail = opts.kind === "step" ? opts.nodeId : undefined;
  const authority = node.decision_authority === undefined
    ? "" : String(node.decision_authority).trim().toLowerCase();
  if (!DECISION_AUTHORITIES.includes(authority as TemplateDecisionAuthority)) {
    issues.push(issue("error", "invalid_decision_authority",
      `${label} 的 decision_authority 必须是 ai|human|joint 或留空`,
      { node_id: detail }));
  }
  const risk = node.risk_level === undefined
    ? "normal" : String(node.risk_level).trim().toLowerCase();
  if (!RISK_LEVELS.includes(risk as TemplateRiskLevel)) {
    issues.push(issue("error", "invalid_risk_level",
      `${label} 的 risk_level 必须是 normal|high|critical`,
      { node_id: detail }));
  }
  const reversible = node.reversible === undefined ? true : node.reversible;
  if (typeof reversible !== "boolean") {
    issues.push(issue("error", "invalid_reversible",
      `${label} 的 reversible 必须是布尔值`, { node_id: detail }));
  }
  if (node.evidence_required !== undefined
      && typeof node.evidence_required !== "boolean") {
    issues.push(issue("error", "invalid_evidence_required",
      `${label} 的 evidence_required 必须是布尔值`, { node_id: detail }));
  }
  if (node.escalate !== undefined && !Array.isArray(node.escalate)) {
    issues.push(issue("error", "invalid_escalate",
      `${label} 的 escalate 必须是数组`, { node_id: detail }));
  }
  if (node.decision_options !== undefined) {
    if (!Array.isArray(node.decision_options)) {
      issues.push(issue("error", "invalid_decision_options",
        `${label} 的 decision_options 必须是数组`, { node_id: detail }));
    } else {
      for (const option of node.decision_options) {
        if (!option || typeof option !== "object") {
          issues.push(issue("error", "invalid_decision_option",
            `${label} 的 decision option 必须是对象`, { node_id: detail }));
        } else if (!DECISION_OPTION_DECISIONS.includes(
          option.decision as typeof DECISION_OPTION_DECISIONS[number],
        )) {
          issues.push(issue("error", "invalid_decision_option",
            `${label} 的 decision option 必须是 approve|reject|escalate`,
            { node_id: detail }));
        }
      }
    }
  }
  const gate = node.gate === true;
  if (gate && authority === "ai") {
    issues.push(issue("error", "ai_gate",
      `${label} 是审核门，不能使用 ai authority`, { node_id: detail }));
  }
  if (opts.isDecision) {
    if (gate) {
      issues.push(issue("error", "decision_gate_conflict",
        `${label} 是 decision 步骤，不能同时是人工审核门`,
        { node_id: detail }));
    }
    if (!reversible && authority === "ai") {
      issues.push(issue("error", "ai_irreversible_decision",
        `${label} 的 decision 不可逆，不能使用 ai authority`,
        { node_id: detail }));
    }
    if (risk === "critical" && authority === "ai") {
      issues.push(issue("error", "ai_critical_decision",
        `${label} 的 decision 风险为 critical，不能使用 ai authority`,
        { node_id: detail }));
    }
  }
}

function validateDecisionEdges(
  node: ReviewNode,
  issues: TemplateValidationIssue[],
  opts: {
    nodeId: string;
    deps: Map<string, string[]>;
    nodes: Map<string, ReviewNode>;
    kind: "step" | "logical";
  },
): void {
  const label = `${opts.kind === "step" ? "步骤" : "Logical Step"} ${opts.nodeId}`;
  const detail = opts.kind === "step" ? opts.nodeId : undefined;
  const depends = (node as { depends_on?: string[] }).depends_on;
  if (!Array.isArray(depends) || !depends.some((item) => String(item).trim())) {
    issues.push(issue("error", "missing_decision_depends_on",
      `${label} 是 decision，必须声明 depends_on`, { node_id: detail }));
  }
  const targets = node.on_reject;
  if (!Array.isArray(targets) || targets.length === 0) {
    issues.push(issue("error", "missing_decision_on_reject",
      `${label} 是 decision，必须声明 on_reject`, { node_id: detail }));
    return;
  }
  const ancestors = ancestorsOf(opts.deps, opts.nodeId);
  for (const rawTarget of targets) {
    const target = String(rawTarget).trim();
    if (!opts.nodes.has(target)) {
      issues.push(issue("error", "unknown_on_reject_target",
        `${label} 的 on_reject 目标 ${target} 不存在`, { node_id: detail }));
    } else if (target === opts.nodeId) {
      issues.push(issue("error", "on_reject_self",
        `${label} 的 on_reject 不能指向自身`, { node_id: detail }));
    } else if (opts.nodes.get(target)!.gate) {
      issues.push(issue("error", "on_reject_gate",
        `${label} 的 on_reject 目标 ${target} 是审核门`, { node_id: detail }));
    } else if (!ancestors.has(target)) {
      issues.push(issue("error", "on_reject_not_ancestor",
        `${label} 的 on_reject 目标 ${target} 不是上游`, { node_id: detail }));
    }
  }
  const maxRework = node.max_rework === undefined ? 2 : Number(node.max_rework);
  if (!Number.isInteger(maxRework) || maxRework < 0) {
    issues.push(issue("error", "invalid_decision_rework",
      `${label} 的 max_rework 必须是非负整数`, { node_id: detail }));
  }
}

/**
 * 客户端校验：与后端 `validate_template_v2` 对齐，供编辑时即时反馈与测试。
 * 发布仍以服务端校验为准。
 */
export function validateV2Definition(definition: V2Def): TemplateValidationIssue[] {
  const issues: TemplateValidationIssue[] = [];
  if (definition.schema_version !== 2) {
    issues.push(issue("error", "schema_version", "v2 模板必须声明 schema_version=2"));
  }

  const slots = new Map<string, TemplateMeeple>();
  if (!Array.isArray(definition.meeple_slots) || definition.meeple_slots.length === 0) {
    issues.push(issue("error", "meeple_slots", "meeple_slots 必须是非空数组"));
  }
  for (const slot of definition.meeple_slots || []) {
    const key = String(slot.meeple_key || "");
    if (!MEEPLE_KEY_RE.test(key)) {
      issues.push(issue("error", "invalid_meeple_key", `Meeple key 非法: ${key || "空"}`,
        { slot_key: key || undefined }));
    } else if (slots.has(key)) {
      issues.push(issue("error", "duplicate_meeple", `重复 Meeple: ${key}`, { slot_key: key }));
    }
    if (!String(slot.label || "").trim()) {
      issues.push(issue("error", "meeple_label", `Meeple ${key || "?"} 缺少 label`,
        { slot_key: key || undefined }));
    }
    const slotRoleFields = hasAnyKey(slot, ["role", "role_slug", "role_slot"]);
    if (slotRoleFields.length > 0) {
      issues.push(issue("error", "forbidden_v2_field",
        `Meeple ${key || "?"} 不得包含 ${slotRoleFields.join("/")}；默认绑定请用 default_role`,
        { slot_key: key || undefined }));
    }
    if (slot.default_role !== undefined && slot.default_role !== null
        && !String(slot.default_role).trim()) {
      issues.push(issue("error", "invalid_default_role",
        `Meeple ${key || "?"} 的 default_role 不能为空`,
        { slot_key: key || undefined }));
    }
    slots.set(key, slot);
  }

  const steps = definition.steps || [];
  if (steps.length === 0) {
    issues.push(issue("error", "no_steps", "模板至少需要一个步骤"));
  }
  const stepNodes = new Map<string, ReviewNode>();
  const stepDeps = new Map<string, string[]>();
  for (const step of steps) {
    const sid = String(step.step_id || "");
    if (!sid) continue;
    if (!stepNodes.has(sid)) {
      stepNodes.set(sid, step);
      stepDeps.set(sid, (step.depends_on || []).map((dep) => String(dep).trim()));
    }
  }
  const stepIds = new Set<string>();
  for (const step of steps) {
    const sid = String(step.step_id || "");
    if (!sid) {
      issues.push(issue("error", "missing_step_id", "步骤缺少 step_id"));
      continue;
    }
    if (stepIds.has(sid)) {
      issues.push(issue("error", "duplicate_step", `重复步骤: ${sid}`, { node_id: sid }));
    }
    stepIds.add(sid);
    const stepRoleFields = hasAnyKey(step, V2_STEP_ROLE_KEYS);
    if (stepRoleFields.length > 0) {
      issues.push(issue("error", "forbidden_v2_field",
        `步骤 ${sid} 不得包含 ${stepRoleFields.join("/")}`,
        { node_id: sid }));
    }
    const kind = (step.kind || "flat") as TemplateStepKind;
    if (!STEP_KINDS.includes(kind)) {
      issues.push(issue("error", "invalid_step_kind", `步骤 ${sid} 的 kind 非法: ${kind}`,
        { node_id: sid }));
    }
    if (kind === "flat" || kind === "split_plan" || kind === "decision") {
      const slot = String(step.meeple_slot || "");
      if (!slot) {
        issues.push(issue("error", "missing_meeple_slot", `步骤 ${sid} 缺少 meeple_slot`,
          { node_id: sid }));
      } else if (!slots.has(slot)) {
        issues.push(issue("error", "unknown_meeple_slot", `步骤 ${sid} 引用未知 Meeple ${slot}`,
          { node_id: sid, slot_key: slot }));
      }
      validateReviewRefs(step, issues, {
        nodeId: sid, slots, executor: slot, kind: "step",
      });
      validateDecisionMeta(step, issues, {
        nodeId: sid, isDecision: kind === "decision", kind: "step",
      });
      if (step.entry !== undefined && !isTextList(step.entry)) {
        issues.push(issue("error", "invalid_list", `${sid} 的 entry 必须是数组`, { node_id: sid }));
      }
      if (step.acceptance !== undefined && !isTextList(step.acceptance)) {
        issues.push(issue("error", "invalid_list", `${sid} 的 acceptance 必须是数组`,
          { node_id: sid }));
      }
      if (kind === "decision") {
        validateDecisionEdges(step, issues, {
          nodeId: sid, deps: stepDeps, nodes: stepNodes, kind: "step",
        });
      } else if ((step.on_reject || []).length > 0) {
        issues.push(issue("error", "on_reject_non_decision",
          `步骤 ${sid} 的 on_reject 只用于 decision 步骤`, { node_id: sid }));
      }
    } else {
      const dead = LOOP_HEADER_DEAD_FIELDS.filter(
        (field) => Object.prototype.hasOwnProperty.call(step, field));
      if (dead.length > 0) {
        issues.push(issue("error", "loop_step_review_fields",
          `步骤 ${sid} 是循环步骤；审核门/审核人/决策字段请写在 Logical Step 上，`
          + `不能写在 loop header（${dead.join(", ")}）`,
          { node_id: sid }));
      }
      const loop = step.loop;
      if (!loop) {
        issues.push(issue("error", "invalid_loop", `步骤 ${sid} 的 loop 必须是对象`,
          { node_id: sid }));
        continue;
      }
      if (!String(loop.loop_key || "")) {
        issues.push(issue("error", "missing_loop_key", `步骤 ${sid} 的 loop 缺少 loop_key`,
          { node_id: sid }));
      }
      if (!LOOP_KINDS.includes(loop.loop_kind)) {
        issues.push(issue("error", "invalid_loop_kind",
          `步骤 ${sid} 的 loop_kind 非法: ${loop.loop_kind}`, { node_id: sid }));
      }
      const producer = String(step.split_plan_producer_step_id || "");
      if (!producer) {
        issues.push(issue("error", "missing_split_plan_producer",
          `步骤 ${sid} 缺少 split_plan_producer_step_id`, { node_id: sid }));
      } else if (!stepIds.has(producer) && !steps.some((item) => item.step_id === producer)) {
        issues.push(issue("error", "unknown_split_plan_producer",
          `步骤 ${sid} 的 producer ${producer} 不存在`, { node_id: sid }));
      }
      const body = loop.body || [];
      if (body.length < 2 || body.length > 6) {
        issues.push(issue("error", "invalid_loop_body",
          `步骤 ${sid} 的 loop.body 必须是 2–6 个 Logical Step`, { node_id: sid }));
      }
      const logicalNodes = new Map<string, ReviewNode>();
      const logicalDeps = new Map<string, string[]>();
      for (const logical of body) {
        const lid = String(logical.logical_step_id || "");
        if (!lid) continue;
        if (!logicalNodes.has(lid)) {
          logicalNodes.set(lid, logical);
          logicalDeps.set(lid, (logical.depends_on || []).map((dep) => String(dep).trim()));
        }
      }
      const logicalIds = new Set<string>();
      for (const logical of body) {
        const lid = String(logical.logical_step_id || "");
        if (!lid) {
          issues.push(issue("error", "missing_logical_step_id",
            `步骤 ${sid} 的 Logical Step 缺少 logical_step_id`, { node_id: sid }));
          continue;
        }
        if (logicalIds.has(lid)) {
          issues.push(issue("error", "duplicate_logical_step",
            `步骤 ${sid} 重复 Logical Step ${lid}`, { node_id: sid }));
        }
        logicalIds.add(lid);
        const logicalRoleFields = hasAnyKey(logical, V2_STEP_ROLE_KEYS);
        if (logicalRoleFields.length > 0) {
          issues.push(issue("error", "forbidden_v2_field",
            `Logical Step ${sid}.${lid} 不得包含 ${logicalRoleFields.join("/")}`,
            { node_id: sid }));
        }
        const slot = String(logical.meeple_slot || "");
        if (!slot) {
          issues.push(issue("error", "missing_meeple_slot",
            `Logical Step ${sid}.${lid} 缺少 meeple_slot`, { node_id: sid }));
        } else if (!slots.has(slot)) {
          issues.push(issue("error", "unknown_meeple_slot",
            `Logical Step ${sid}.${lid} 引用未知 Meeple ${slot}`,
            { node_id: sid, slot_key: slot }));
        }
        const logicalKind = logical.kind || "task";
        if (!LOGICAL_STEP_KINDS.includes(logicalKind)) {
          issues.push(issue("error", "invalid_logical_step_kind",
            `Logical Step ${sid}.${lid} 的 kind 必须是 task|decision`,
            { node_id: sid }));
        }
        validateReviewRefs(logical, issues, {
          nodeId: `${sid}.${lid}`, slots, executor: slot, kind: "logical",
        });
        validateDecisionMeta(logical, issues, {
          nodeId: `${sid}.${lid}`,
          isDecision: logicalKind === "decision",
          kind: "logical",
        });
        if (logical.entry !== undefined && !isTextList(logical.entry)) {
          issues.push(issue("error", "invalid_list",
            `Logical Step ${sid}.${lid} 的 entry 必须是数组`, { node_id: sid }));
        }
        if (logical.acceptance !== undefined && !isTextList(logical.acceptance)) {
          issues.push(issue("error", "invalid_list",
            `Logical Step ${sid}.${lid} 的 acceptance 必须是数组`, { node_id: sid }));
        }
        if (logicalKind === "decision") {
          validateDecisionEdges(logical, issues, {
            nodeId: lid, deps: logicalDeps, nodes: logicalNodes, kind: "logical",
          });
        } else if ((logical.on_reject || []).length > 0) {
          issues.push(issue("error", "on_reject_non_decision",
            `Logical Step ${sid}.${lid} 的 on_reject 只用于 decision`,
            { node_id: sid }));
        }
      }
    }
  }
  return issues;
}
