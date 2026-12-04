/**
 * Concrete workflow tree -> Template v2 conversion (#274).
 *
 * 模板层只有 Meeple 与 Logical Step：把 concrete workflow 的 Role 映射成稳定的
 * Meeple slot（同一 Role 复用同一 slot，并写入 default_role），把 step-level
 * `loop.body` 保留为 v2 `loop.body`，把 `cycles: {from_step}` 映射为
 * `split_plan_producer_step_id`。
 *
 * 这是一次性复制：不会写回待审 workflow 草案。无法在 v2 表达的来源
 * （artifact / 预置 cycle 列表 / 嵌套 loop）会明确报错，绝不静默降级成 v1。
 */
import type {
  TemplateDecisionFields,
  TemplateLogicalStep,
  TemplateLogicalStepKind,
  TemplateLoopKind,
  TemplateMeeple,
  TemplateStepKind,
  TemplateStepV2,
  WorkflowTemplateDefinitionV2,
} from "../api/client";

type Rec = Record<string, unknown>;

export interface ConcreteToV2Result {
  definition: WorkflowTemplateDefinitionV2;
  warnings: string[];
}

const CONCRETE_STEP_KINDS: Record<string, TemplateStepKind> = {
  task: "flat",
  flat: "flat",
  split_plan: "split_plan",
  plan_slices: "split_plan",
  decision: "decision",
};
const LOGICAL_STEP_KINDS = new Set<TemplateLogicalStepKind>(["task", "decision"]);
const LOOP_KINDS = new Set<TemplateLoopKind>([
  "delivery", "verification", "integration", "refactor",
]);
const LEGACY_PHASES = ["scope", "execute", "verify", "fix", "verify2", "decide"] as const;
const DECISION_META_FIELDS: (keyof TemplateDecisionFields)[] = [
  "decision_authority", "risk_level", "reversible", "decision_question",
  "decision_options", "escalate", "evidence_required",
];

function isRec(value: unknown): value is Rec {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number") return String(value);
  return "";
}

function textList(value: unknown, where: string): string[] {
  if (value === undefined || value === null) return [];
  if (Array.isArray(value)) {
    return value.map((item) => String(item).trim()).filter(Boolean);
  }
  if (typeof value === "string") return value.trim() ? [value.trim()] : [];
  throw new Error(`${where} 必须是字符串数组`);
}

function roleOf(spec: Rec): string {
  return text(spec.role) || text(spec.role_slug);
}

function reviewRole(raw: Rec): string {
  for (const field of ["verifier", "reviewer", "verifier_role", "reviewer_role"]) {
    const value = text(raw[field]);
    if (value) return value;
  }
  return "";
}

/** Stable Role -> Meeple slot mapping; one slot per concrete role. */
class MeepleMapper {
  private roleToKey = new Map<string, string>();
  private keyToRole = new Map<string, string>();
  readonly slots: TemplateMeeple[] = [];

  keyFor(rawRole: unknown, where: string): string {
    const role = text(rawRole);
    if (!role) throw new Error(`${where} 缺少 role，无法转换为 Meeple`);
    const existing = this.roleToKey.get(role);
    if (existing) return existing;
    let slug = role.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
    if (slug.startsWith("meeple_")) slug = slug.slice("meeple_".length);
    if (!slug) slug = "role";
    const base = `meeple_${slug}`;
    let key = base;
    let suffix = 2;
    while (this.keyToRole.has(key) && this.keyToRole.get(key) !== role) {
      key = `${base}_${suffix}`;
      suffix += 1;
    }
    this.keyToRole.set(key, role);
    this.roleToKey.set(role, key);
    this.slots.push({ meeple_key: key, label: role, default_role: role });
    return key;
  }
}

function copyDecisionMeta(node: TemplateStepV2 | TemplateLogicalStep, raw: Rec): void {
  const target = node as unknown as Record<string, unknown>;
  for (const field of DECISION_META_FIELDS) {
    if (raw[field] !== undefined && raw[field] !== null) target[field] = raw[field];
  }
}

function applyReview(
  node: TemplateStepV2 | TemplateLogicalStep,
  raw: Rec,
  mapper: MeepleMapper,
  where: string,
): void {
  if (raw.gate !== undefined && raw.gate !== null) node.gate = Boolean(raw.gate);
  const reviewer = reviewRole(raw);
  if (reviewer) {
    node.verifier_meeple = mapper.keyFor(reviewer, `${where} 的 reviewer/verifier`);
  }
}

function ensureDecisionEdges(
  node: TemplateStepV2 | TemplateLogicalStep,
  raw: Rec,
  priorId: string | undefined,
  warnings: string[],
  where: string,
): void {
  if (raw.on_reject !== undefined && raw.on_reject !== null) {
    node.on_reject = textList(raw.on_reject, `${where} 的 on_reject`);
  }
  if (raw.max_rework !== undefined && raw.max_rework !== null) {
    const value = Number(raw.max_rework);
    if (!Number.isInteger(value)) throw new Error(`${where} 的 max_rework 必须是整数`);
    node.max_rework = value;
  }
  const depends = node.depends_on || [];
  if (depends.length === 0) {
    if (!priorId) {
      throw new Error(`${where} 是 decision，但既没有 depends_on 也没有上游步骤可补`);
    }
    depends.push(priorId);
    node.depends_on = depends;
    warnings.push(`${where} 是 decision 但缺少 depends_on，已默认依赖上一步 ${priorId}`);
  }
  if (!(node.on_reject || []).length) {
    const target = depends[0];
    if (!target) throw new Error(`${where} 是 decision，但缺少可用的 on_reject 目标`);
    node.on_reject = [target];
    warnings.push(`${where} 是 decision 但缺少 on_reject，已默认打回上游 ${target}`);
  }
  if (node.max_rework === undefined) node.max_rework = 2;
}

function convertLogical(
  raw: Rec,
  mapper: MeepleMapper,
  warnings: string[],
  stepId: string,
  priorId: string | undefined,
): TemplateLogicalStep {
  if (isRec(raw.loop)) {
    throw new Error(`步骤 ${stepId} 的 Logical Step 含嵌套 loop；v2 模板不支持嵌套 loop`);
  }
  const id = text(raw.logical_step_id) || text(raw.id);
  if (!id) throw new Error(`步骤 ${stepId} 的 Logical Step 缺少 id`);
  const kind = text(raw.kind) || "task";
  if (!LOGICAL_STEP_KINDS.has(kind as TemplateLogicalStepKind)) {
    throw new Error(`Logical Step ${stepId}.${id} 的 kind ${kind} 必须是 task|decision`);
  }
  const where = `Logical Step ${stepId}.${id}`;
  const node: TemplateLogicalStep = {
    logical_step_id: id,
    kind: kind as TemplateLogicalStepKind,
    title: text(raw.title) || id,
    meeple_slot: mapper.keyFor(roleOf(raw), where),
    entry: textList(raw.entry, `${where} 的 entry`),
    acceptance: textList(raw.acceptance, `${where} 的 acceptance`),
    depends_on: textList(raw.depends_on, `${where} 的 depends_on`),
  };
  const instructions = text(raw.instructions);
  if (instructions) node.instructions = instructions;
  if (raw.subagent_hint !== undefined) node.subagent_hint = Boolean(raw.subagent_hint);
  applyReview(node, raw, mapper, where);
  copyDecisionMeta(node, raw);
  if (kind === "decision") {
    ensureDecisionEdges(node, raw, priorId, warnings, where);
  }
  return node;
}

function producerFromCycles(cycles: unknown, stepId: string): string {
  if (isRec(cycles)) {
    const fromStep = text(cycles.from_step);
    if (fromStep) {
      if (cycles.artifact || cycles.draft || cycles.from) {
        throw new Error(
          `步骤 ${stepId} 的 loop.cycles 同时声明了 from_step 与 artifact 来源；请只保留一个 cycles 来源`);
      }
      return fromStep;
    }
    const artifact = text(cycles.artifact) || text(cycles.draft) || text(cycles.from);
    if (artifact) {
      throw new Error(
        `步骤 ${stepId} 的 loop.cycles 使用 artifact 引用 ${artifact}；`
        + "artifact 切片需运行时展开，无法静态转换为 v2 模板。"
        + "请先确定切片，或改用 cycles: {from_step: <plan_slices 步骤 id>}。");
    }
    throw new Error(
      `步骤 ${stepId} 的 loop.cycles 未指定来源；`
      + "v2 模板需要 cycles: {from_step: <plan_slices 步骤 id>}");
  }
  if (Array.isArray(cycles)) {
    throw new Error(
      `步骤 ${stepId} 的 loop.cycles 是预置 cycle 列表；v2 模板不预生成 cycle 实例，`
      + "请改用 cycles: {from_step: <plan_slices 步骤 id>}。");
  }
  throw new Error(
    `步骤 ${stepId} 缺少 loop.cycles；v2 模板需要 `
    + "cycles: {from_step: <plan_slices 步骤 id>}");
}

function convertLoopStep(
  raw: Rec,
  sid: string,
  loop: Rec,
  mapper: MeepleMapper,
  warnings: string[],
): TemplateStepV2 {
  const body = loop.body;
  if (!Array.isArray(body)) throw new Error(`步骤 ${sid} 的 loop.body 必须是数组`);
  if (body.length < 2 || body.length > 6) {
    throw new Error(
      `步骤 ${sid} 的 loop.body 有 ${body.length} 个 Logical Step；v2 模板要求 2–6 个`);
  }
  const producer = producerFromCycles(loop.cycles, sid);
  const loopKind = text(loop.loop_kind) || text(loop.kind) || "delivery";
  if (!LOOP_KINDS.has(loopKind as TemplateLoopKind)) {
    throw new Error(`步骤 ${sid} 的 loop.kind ${loopKind} 非法`);
  }
  const logicalSteps: TemplateLogicalStep[] = [];
  let prior: string | undefined;
  body.forEach((item, index) => {
    if (!isRec(item)) throw new Error(`步骤 ${sid} 的 loop.body[${index}] 必须是对象`);
    const logical = convertLogical(item, mapper, warnings, sid, prior);
    logicalSteps.push(logical);
    prior = logical.logical_step_id;
  });
  const node: TemplateStepV2 = {
    step_id: sid,
    kind: "loop",
    title: text(raw.title) || sid,
    entry: textList(raw.entry, `步骤 ${sid} 的 entry`),
    acceptance: textList(raw.acceptance, `步骤 ${sid} 的 acceptance`),
    depends_on: textList(raw.depends_on, `步骤 ${sid} 的 depends_on`),
    split_plan_producer_step_id: producer,
    loop: {
      loop_key: `L${sid}`,
      loop_kind: loopKind as TemplateLoopKind,
      body: logicalSteps,
    },
  };
  const instructions = text(raw.instructions);
  if (instructions) node.instructions = instructions;
  return node;
}

function convertStep(
  raw: Rec,
  mapper: MeepleMapper,
  warnings: string[],
  priorId: string | undefined,
): TemplateStepV2 {
  const sid = text(raw.id) || text(raw.step_id);
  if (!sid) throw new Error("concrete workflow step 缺少 id");
  if (isRec(raw.loop)) return convertLoopStep(raw, sid, raw.loop, mapper, warnings);
  const rawKind = text(raw.kind) || "task";
  const kind = CONCRETE_STEP_KINDS[rawKind];
  if (!kind) throw new Error(`步骤 ${sid} 的 kind ${rawKind} 无法转换为 v2 模板`);
  const node: TemplateStepV2 = {
    step_id: sid,
    kind,
    title: text(raw.title) || sid,
    meeple_slot: mapper.keyFor(roleOf(raw), `步骤 ${sid}`),
    entry: textList(raw.entry, `步骤 ${sid} 的 entry`),
    acceptance: textList(raw.acceptance, `步骤 ${sid} 的 acceptance`),
    depends_on: textList(raw.depends_on, `步骤 ${sid} 的 depends_on`),
  };
  const instructions = text(raw.instructions);
  if (instructions) node.instructions = instructions;
  applyReview(node, raw, mapper, `步骤 ${sid}`);
  copyDecisionMeta(node, raw);
  if (kind === "decision") {
    ensureDecisionEdges(node, raw, priorId, warnings, `步骤 ${sid}`);
  }
  return node;
}

function convertLegacyLoop(
  loop: Rec,
  mapper: MeepleMapper,
  warnings: string[],
  ids: Set<string>,
): TemplateStepV2 {
  const producer = text(loop.from);
  if (!producer) {
    throw new Error(
      "顶层 legacy loop 缺少 from（plan_slices 生产者步骤）；"
      + "无法确定 v2 的 split_plan_producer_step_id");
  }
  let sid = "LOOP";
  let suffix = 2;
  while (ids.has(sid)) {
    sid = `LOOP${suffix}`;
    suffix += 1;
  }
  ids.add(sid);
  const phaseRole = (phase: string): string => {
    const spec = loop[phase];
    return isRec(spec) ? roleOf(spec) : "";
  };
  const fallback: Record<string, string> = {
    scope: phaseRole("scope") || phaseRole("decide"),
    execute: phaseRole("execute"),
    verify: phaseRole("verify"),
    fix: phaseRole("fix") || phaseRole("execute"),
    verify2: phaseRole("verify2") || phaseRole("verify"),
    decide: phaseRole("decide"),
  };
  const body: TemplateLogicalStep[] = [];
  let prior: string | undefined;
  for (const phase of LEGACY_PHASES) {
    const spec = loop[phase];
    if (!isRec(spec)) continue;
    const where = `顶层 legacy loop.${phase}`;
    const role = roleOf(spec) || fallback[phase];
    if (!role) throw new Error(`${where} 缺少 role`);
    const kind: TemplateLogicalStepKind = phase === "decide" ? "decision" : "task";
    const node: TemplateLogicalStep = {
      logical_step_id: phase,
      kind,
      title: text(spec.title) || phase,
      meeple_slot: mapper.keyFor(role, where),
      entry: textList(spec.entry, `${where} 的 entry`),
      acceptance: textList(spec.acceptance, `${where} 的 acceptance`),
      depends_on: prior ? [prior] : [],
    };
    const instructions = text(spec.instructions);
    if (instructions) node.instructions = instructions;
    if (spec.subagent_hint !== undefined) node.subagent_hint = Boolean(spec.subagent_hint);
    applyReview(node, spec, mapper, where);
    copyDecisionMeta(node, spec);
    if (kind === "decision") ensureDecisionEdges(node, spec, prior, warnings, where);
    body.push(node);
    prior = phase;
  }
  if (body.length < 2 || body.length > 6) {
    throw new Error(
      `顶层 legacy loop 只能提供 ${body.length} 个阶段；`
      + "v2 模板的 loop.body 需要 2–6 个 Logical Step");
  }
  warnings.push(
    "已把顶层 legacy 六阶段 loop 转换为 v2 loop step；"
    + "请确认 body 顺序与角色，再在 v2 工作台调整。");
  return {
    step_id: sid,
    kind: "loop",
    title: text(loop.title) || "交付循环",
    depends_on: [producer],
    split_plan_producer_step_id: producer,
    loop: { loop_key: `L${sid}`, loop_kind: "delivery", body },
  };
}

export function concreteToV2Definition(tree: unknown): ConcreteToV2Result {
  if (!isRec(tree)) throw new Error("workflow definition 必须是对象");
  const warnings: string[] = [];
  const rawSteps = Array.isArray(tree.steps)
    ? tree.steps
    : Array.isArray(tree.children) ? tree.children : [];
  const mapper = new MeepleMapper();
  const steps: TemplateStepV2[] = [];
  const ids = new Set<string>();
  for (const raw of rawSteps) {
    if (!isRec(raw)) continue;
    const id = text(raw.id) || text(raw.step_id);
    if (id) ids.add(id);
  }
  let prior: string | undefined;
  rawSteps.forEach((raw, index) => {
    if (!isRec(raw)) throw new Error(`concrete workflow steps[${index}] 必须是对象`);
    const step = convertStep(raw, mapper, warnings, prior);
    steps.push(step);
    prior = step.step_id;
  });
  if (isRec(tree.loop)) {
    steps.push(convertLegacyLoop(tree.loop, mapper, warnings, ids));
  }
  if (steps.length === 0) throw new Error("concrete workflow 没有可转换的步骤");
  for (const step of steps) {
    const producer = text(step.split_plan_producer_step_id);
    if (producer && !ids.has(producer)) {
      throw new Error(
        `步骤 ${step.step_id} 的 split_plan producer ${producer} 不存在；`
        + "请先转换/保留对应的 plan_slices 步骤");
    }
  }
  for (const field of ["verification", "feedback_rules", "knowledge_repos"]) {
    if (tree[field]) {
      warnings.push(`源 workflow 的 ${field} 未写入 v2 模板（任务特定或不属于模板层）`);
    }
  }
  return {
    definition: { schema_version: 2, meeple_slots: mapper.slots, steps },
    warnings,
  };
}
