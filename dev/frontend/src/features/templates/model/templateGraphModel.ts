/**
 * Bridge between the persisted Template/Meeple root and the graphical
 * template editor model. The editor always works on one graph-shaped
 * definition; persisted roots keep their original schema on save.
 */
import type {
  TemplateRoleSlot,
  TemplateStep,
  TemplateStepLogical,
  TemplateStepLoop,
  WorkflowTemplateDefinition,
} from "../../../app/api";

type Rec = Record<string, unknown>;

function isRec(value: unknown): value is Rec {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number") return String(value);
  return "";
}

function strings(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => text(item)).filter(Boolean);
}

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

/** True for roots persisted in the Template/Meeple template schema. */
export function isPersistedTemplateRoot(value: unknown): value is Rec {
  if (!isRec(value)) return false;
  if (value.schema_version === 1) return false;
  if (value.schema_version === 2 || Array.isArray(value.meeple_slots)) return true;
  const steps = Array.isArray(value.steps) ? value.steps : [];
  return steps.some((step) => isRec(step)
    && (typeof step.meeple_slot === "string" || (isRec(step.loop) && Array.isArray(step.loop.body)
      && step.loop.body.some((item) => isRec(item) && typeof item.meeple_slot === "string"))));
}

export function normalizeMeepleKey(key: string): string {
  if (key.startsWith("meeple_")) return key;
  const slug = key.replace(/^role_/, "")
    .replace(/[^a-zA-Z0-9_]/g, "_")
    .toLowerCase();
  return `meeple_${slug}`;
}

function editorKindFromV2(rawKind: unknown): TemplateStep["kind"] {
  const kind = text(rawKind) || "flat";
  if (kind === "decision") return "decision";
  if (kind === "split_plan" || kind === "plan_slices") return "plan_slices";
  return "task";
}

function v2KindFromEditor(step: TemplateStep): string {
  if (step.loop) return "loop";
  if (step.kind === "decision") return "decision";
  if (step.kind === "plan_slices") return "split_plan";
  return "flat";
}

function logicalFromV2(rawLogical: unknown, index: number,
                      fallbackSlot: string): TemplateStepLogical {
  const raw = isRec(rawLogical) ? rawLogical : {};
  const id = text(raw.logical_step_id ?? raw.id) || `step-${index + 1}`;
  return {
    id,
    title: text(raw.title) || id,
    meeple_slot: text(raw.meeple_slot) || fallbackSlot,
    kind: text(raw.kind) || "task",
    instructions: typeof raw.instructions === "string" ? raw.instructions : undefined,
    entry: strings(raw.entry),
    acceptance: strings(raw.acceptance),
    depends_on: strings(raw.depends_on),
    brief_refs: Array.isArray(raw.brief_refs)
      ? (raw.brief_refs as (string | number)[]) : undefined,
    subagent_hint: raw.subagent_hint === true,
  };
}

/** Convert one persisted Template/Meeple root into the graph editor model. */
export function definitionFromPersistedTemplate(raw: Rec): {
  definition: WorkflowTemplateDefinition;
  mapping: Record<string, string>;
} {
  const rawSlots = Array.isArray(raw.meeple_slots) ? raw.meeple_slots : [];
  const rawMapping = isRec(raw.meeple_role_binding) ? raw.meeple_role_binding : {};
  const mapping: Record<string, string> = {};
  const slots: TemplateRoleSlot[] = [];
  for (const item of rawSlots) {
    if (!isRec(item)) continue;
    const key = text(item.meeple_key);
    if (!key) continue;
    const bound = text(rawMapping[key] ?? item.default_role ?? item.bound_role);
    if (bound) mapping[key] = bound;
    slots.push({
      key,
      label: text(item.label) || key,
      role: bound || key.replace(/^meeple_/, ""),
      defaultRole: text(item.default_role ?? item.bound_role) || null,
      ...(text(item.description) ? { description: text(item.description) } : {}),
    });
  }
  for (const [key, value] of Object.entries(rawMapping)) {
    const role = text(value);
    if (role && !slots.some((slot) => slot.key === key)) mapping[key] = role;
  }

  const fallbackSlot = slots[0]?.key || "";
  const rawSteps = Array.isArray(raw.steps)
    ? raw.steps
    : Array.isArray(raw.children) ? raw.children : [];
  const steps: TemplateStep[] = rawSteps.map((rawStep, index) => {
    const item = isRec(rawStep) ? rawStep : {};
    const id = text(item.step_id ?? item.id) || `step-${index + 1}`;
    const rawLoop = isRec(item.loop) ? item.loop : null;
    const isLoop = text(item.kind) === "loop" || Boolean(rawLoop);
    if (isLoop && rawLoop) {
      const body = (Array.isArray(rawLoop.body) ? rawLoop.body : [])
        .map((logical, logicalIndex) =>
          logicalFromV2(logical, logicalIndex, fallbackSlot));
      const step: TemplateStep = {
        id,
        title: text(item.title) || id,
        meeple_slot: body[0]?.meeple_slot || fallbackSlot,
        kind: "task",
        depends_on: strings(item.depends_on),
        instructions: typeof item.instructions === "string"
          ? item.instructions : undefined,
        entry: strings(item.entry),
        acceptance: strings(item.acceptance),
        gate: item.gate === true,
        subagent_hint: item.subagent_hint === true,
        loop: {
          kind: text(rawLoop.loop_kind) || "delivery",
          entry: strings(item.entry),
          acceptance: strings(item.acceptance),
          cycles: { from_step: text(item.split_plan_producer_step_id) },
          body,
        } as TemplateStepLoop,
      };
      return step;
    }
    const reviewer = text(item.reviewer_meeple);
    const step: TemplateStep = {
      id,
      title: text(item.title) || id,
      meeple_slot: text(item.meeple_slot) || fallbackSlot,
      kind: editorKindFromV2(item.kind),
      depends_on: strings(item.depends_on),
      instructions: typeof item.instructions === "string"
        ? item.instructions : undefined,
      entry: strings(item.entry),
      acceptance: strings(item.acceptance),
      gate: item.gate === true,
      contract: item.contract == null ? null : text(item.contract),
      on_reject: strings(item.on_reject),
      max_rework: item.max_rework == null ? undefined : Number(item.max_rework),
      brief_refs: Array.isArray(item.brief_refs)
        ? (item.brief_refs as (string | number)[]) : undefined,
      subagent_hint: item.subagent_hint === true,
    };
    if (reviewer) step.reviewer_meeple = reviewer;
    return step;
  });

  const verification = (Array.isArray(raw.verification) ? raw.verification : [])
    .flatMap((item) => {
      if (!isRec(item)) return [];
      const verifier = text(item.verifier_meeple);
      return [{
        cell: text(item.cell),
        method: text(item.method),
        ...(verifier ? { verifier_slot: verifier } : {}),
      }];
    });

  const definition: WorkflowTemplateDefinition = {
    slots,
    steps,
    ...(Array.isArray(raw.feedback_rules)
      ? { feedback_rules: strings(raw.feedback_rules) } : {}),
    ...(verification.length ? { verification } : {}),
    ...(Array.isArray(raw.deferred)
      ? { deferred: raw.deferred as WorkflowTemplateDefinition["deferred"] } : {}),
    ...(raw.brief_coverage_acknowledged === true
      ? { brief_coverage_acknowledged: true } : {}),
  };
  return { definition, mapping };
}

function compileLogical(logical: TemplateStepLogical,
                       original: Rec | undefined,
                       keyMap: Map<string, string>): Rec {
  const base = clone(original || {});
  delete base.id;
  base.logical_step_id = logical.id;
  base.title = logical.title || logical.id;
  base.kind = text(logical.kind) || "task";
  const slot = text(logical.meeple_slot);
  base.meeple_slot = keyMap.get(slot) || normalizeMeepleKey(slot);
  base.depends_on = Array.isArray(logical.depends_on)
    ? strings(logical.depends_on) : strings(base.depends_on);
  base.entry = strings(logical.entry);
  base.acceptance = strings(logical.acceptance);
  if (logical.instructions !== undefined) base.instructions = logical.instructions;
  if (logical.brief_refs !== undefined) base.brief_refs = clone(logical.brief_refs);
  if (logical.subagent_hint) base.subagent_hint = true;
  else delete base.subagent_hint;
  return base;
}

/**
 * Convert the graph editor definition back to the persisted Template/Meeple
 * tree. Unknown root/step/logical fields from ``original`` are preserved.
 */
export function compilePersistedTemplate(
  definition: WorkflowTemplateDefinition,
  mapping: Record<string, string>,
  original: Rec,
  opts: { forDraft?: boolean } = {},
): Rec {
  const keyMap = new Map<string, string>();
  for (const slot of definition.slots || []) {
    keyMap.set(slot.key, normalizeMeepleKey(slot.key));
  }
  const originalSlots = new Map<string, Rec>();
  for (const rawSlot of (Array.isArray(original.meeple_slots)
    ? original.meeple_slots : [])) {
    if (!isRec(rawSlot)) continue;
    const key = text(rawSlot.meeple_key);
    if (key) originalSlots.set(normalizeMeepleKey(key), rawSlot);
  }
  const rawMapping = isRec(original.meeple_role_binding)
    ? original.meeple_role_binding : {};
  const resolvedMapping: Record<string, string> = {};
  const meepleSlots = (definition.slots || []).map((slot) => {
    const key = keyMap.get(slot.key) || normalizeMeepleKey(slot.key);
    const role = text(
      mapping[slot.key]
      ?? mapping[key]
      ?? rawMapping[key]
      ?? slot.defaultRole
      ?? slot.role,
    );
    if (role) resolvedMapping[key] = role;
    const base = clone(originalSlots.get(key) || {});
    delete base.bound_role;
    base.meeple_key = key;
    base.label = text(slot.label) || text(base.label) || key;
    const bound = text(slot.defaultRole);
    if (bound) base.default_role = bound;
    else delete base.default_role;
    if (slot.description) base.description = slot.description;
    return base;
  });

  const originalSteps = new Map<string, Rec>();
  for (const rawStep of (Array.isArray(original.steps)
    ? original.steps : Array.isArray(original.children) ? original.children : [])) {
    if (!isRec(rawStep)) continue;
    const id = text(rawStep.step_id ?? rawStep.id);
    if (id) originalSteps.set(id, rawStep);
  }
  const producerStep = (definition.steps || []).find(
    (step) => step.kind === "plan_slices" && !step.loop,
  );

  const steps = (definition.steps || []).map((step) => {
    const orig = originalSteps.get(step.id);
    const base = clone(orig || {});
    delete base.id;
    base.step_id = step.id;
    base.title = step.title || step.id;
    base.depends_on = strings(step.depends_on);
    if (step.loop) {
      base.kind = "loop";
      delete base.meeple_slot;
      for (const key of [
        "gate", "verifier_meeple", "reviewer_meeple", "on_reject",
        "max_rework", "decision_authority", "risk_level", "reversible",
        "decision_question", "decision_options", "escalate",
        "evidence_required",
      ]) delete base[key];
      if (step.instructions !== undefined) base.instructions = step.instructions;
      base.entry = strings(step.loop.entry);
      base.acceptance = strings(step.loop.acceptance);
      if (step.subagent_hint) base.subagent_hint = true;
      else delete base.subagent_hint;
      const origLoop = isRec(orig?.loop) ? orig.loop : {};
      const loop = clone(origLoop);
      loop.loop_key = text(origLoop.loop_key) || step.id;
      loop.loop_kind = text(origLoop.loop_kind) || text(step.loop.kind) || "delivery";
      const origBody = new Map<string, Rec>();
      for (const rawLogical of (Array.isArray(origLoop.body) ? origLoop.body : [])) {
        if (!isRec(rawLogical)) continue;
        const lid = text(rawLogical.logical_step_id ?? rawLogical.id);
        if (lid) origBody.set(lid, rawLogical);
      }
      loop.body = (step.loop.body || []).map((logical) =>
        compileLogical(logical, origBody.get(logical.id), keyMap));
      base.loop = loop;
      const fromCycles = isRec(step.loop.cycles)
        ? text(step.loop.cycles.from_step) : "";
      const producer = text(orig?.split_plan_producer_step_id)
        || fromCycles || producerStep?.id || "";
      if (producer) base.split_plan_producer_step_id = producer;
      else delete base.split_plan_producer_step_id;
      return base;
    }

    base.kind = v2KindFromEditor(step);
    const slot = text(step.meeple_slot);
    base.meeple_slot = keyMap.get(slot) || normalizeMeepleKey(slot);
    base.entry = strings(step.entry);
    base.acceptance = strings(step.acceptance);
    if (step.instructions !== undefined) base.instructions = step.instructions;
    if (step.gate) base.gate = true;
    else delete base.gate;
    if (step.subagent_hint) base.subagent_hint = true;
    else delete base.subagent_hint;
    const reviewer = text(step.reviewer_meeple);
    if (reviewer) base.reviewer_meeple = keyMap.get(reviewer) || normalizeMeepleKey(reviewer);
    else delete base.reviewer_meeple;
    if (step.kind === "decision") {
      base.on_reject = strings(step.on_reject);
      if (step.max_rework != null) base.max_rework = step.max_rework;
    } else {
      delete base.on_reject;
      delete base.max_rework;
    }
    if (step.brief_refs !== undefined) base.brief_refs = clone(step.brief_refs);
    return base;
  });

  const compiled = clone(original);
  if (!opts.forDraft) {
    // A reusable template cannot carry assignments or approvals from another task.
    delete compiled.quality_review_plan;
    delete compiled.quality_review_refs;
  }
  compiled.schema_version = 2;
  compiled.meeple_slots = meepleSlots;
  compiled.steps = steps;
  if (opts.forDraft || "meeple_role_binding" in original) {
    compiled.meeple_role_binding = resolvedMapping;
  }
  if (definition.verification !== undefined) {
    const origVerification = Array.isArray(original.verification)
      ? original.verification : [];
    compiled.verification = definition.verification.map((item, index) => {
      const orig = isRec(origVerification[index])
        ? origVerification[index] as Rec : {};
      const base = clone(orig);
      base.cell = item.cell;
      base.method = item.method;
      const slot = text(item.verifier_slot);
      if (slot) base.verifier_meeple = keyMap.get(slot) || normalizeMeepleKey(slot);
      else delete base.verifier_meeple;
      return base;
    });
  }
  return compiled;
}
