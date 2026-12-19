/**
 * 待审 workflow 草案在任务会话里的只读展示模型。
 *
 * 草案既可能是 concrete workflow tree，也可能是 Template（Meeple 逻辑角色 +
 * Logical Step + 根级 meeple_role_binding）。loop 是 step-level 的，cycles 可能来自
 * 运行时 Split Plan（from_step / artifact），loop.body 是该任务自定义的 Logical Step
 * 序列。这里只做纯数据归一化，供审批页展示。
 */

type Rec = Record<string, unknown>;

function isRec(value: unknown): value is Rec {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number") return String(value);
  return "";
}

function texts(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(text).filter(Boolean);
  if (typeof value === "string") return value.trim() ? [value.trim()] : [];
  return [];
}

type BindingMap = Record<string, string>;

export interface DraftLogicalStepView {
  id: string;
  title: string;
  assignment: string;
  dependsOn: string[];
  entry: string[];
  acceptance: string[];
}

export interface DraftStepView {
  id: string;
  title: string;
  assignment: string;
  kind: string;
  dependsOn: string[];
  entry: string[];
  acceptance: string[];
  loop: DraftLoopView | null;
}

export interface DraftCycleSpecView {
  key: string;
  title: string;
  delivers: string[];
  acceptance: string[];
  entry: string[];
  blockedBy: string[];
  phase: string;
}

export type DraftCyclesSource =
  | { kind: "from_step"; stepId: string; label: string; note: string; legacyReadOnly: false }
  | { kind: "artifact"; artifact: string; label: string; note: string; legacyReadOnly: true }
  | { kind: "literal"; label: string; note: string; specs: DraftCycleSpecView[]; legacyReadOnly: true }
  | { kind: "none"; label: string; note: string; legacyReadOnly: false };

export interface DraftLoopView {
  kind: string | null;
  entry: string[];
  acceptance: string[];
  body: DraftLogicalStepView[];
  description: string;
  cycles: DraftCyclesSource;
  legacy: boolean;
}

export interface MeepleBindingRow {
  meepleKey: string;
  label: string;
  roleSlug: string;
}

/** A draft carries the Template/Meeple layer instead of concrete roles. */
export function isTemplateDraftTree(tree: unknown): boolean {
  if (!isRec(tree)) return false;
  if (Array.isArray(tree.meeple_slots) || isRec(tree.meeple_role_binding)) {
    return true;
  }
  const steps = Array.isArray(tree.steps) ? tree.steps : [];
  return steps.some((step) => {
    if (!isRec(step)) return false;
    if (typeof step.meeple_slot === "string") return true;
    const loop = isRec(step.loop) ? step.loop : null;
    return Boolean(loop && Array.isArray(loop.body)
      && loop.body.some((item) => isRec(item) && typeof item.meeple_slot === "string"));
  });
}

/** Canonical read-only Meeple -> Role binding map from a draft/template tree. */
export function meepleRoleBinding(tree: unknown): BindingMap {
  if (!isRec(tree) || !isRec(tree.meeple_role_binding)) return {};
  const out: BindingMap = {};
  for (const [key, value] of Object.entries(tree.meeple_role_binding)) {
    const role = text(value);
    if (key.trim() && role) out[key] = role;
  }
  return out;
}

/** Every template Meeple slot with its bound Role projection (or empty). */
export function meepleBindingRows(tree: unknown): MeepleBindingRow[] {
  if (!isRec(tree)) return [];
  const mapping = meepleRoleBinding(tree);
  const rows: MeepleBindingRow[] = [];
  const seen = new Set<string>();
  const slots = Array.isArray(tree.meeple_slots) ? tree.meeple_slots : [];
  for (const raw of slots) {
    if (!isRec(raw)) continue;
    const key = text(raw.meeple_key);
    if (!key || seen.has(key)) continue;
    seen.add(key);
    rows.push({
      meepleKey: key,
      label: text(raw.label) || key,
      roleSlug: mapping[key] || "",
    });
  }
  for (const key of Object.keys(mapping).sort()) {
    if (seen.has(key)) continue;
    rows.push({ meepleKey: key, label: key, roleSlug: mapping[key] });
  }
  return rows;
}

/** 草案里的步骤用 role（concrete）或 meeple_slot（Template 形状）。 */
export function draftAssignment(spec: unknown,
  mapping: BindingMap = {}): string {
  if (!isRec(spec)) return "未指派";
  const meeple = text(spec.meeple_slot);
  if (meeple) {
    const role = mapping[meeple];
    return role ? `Meeple ${meeple} → ${role}` : `Meeple ${meeple}`;
  }
  const role = text(spec.role ?? spec.role_slug ?? spec.roleSlug);
  if (role) return `角色 ${role}`;
  return "未指派";
}

function logicalStepView(raw: unknown, index: number,
  mapping: BindingMap = {}): DraftLogicalStepView {
  const spec = isRec(raw) ? raw : {};
  const id = text(spec.logical_step_id ?? spec.id ?? spec.step_id) || `step-${index + 1}`;
  return {
    id,
    title: text(spec.title) || id,
    assignment: draftAssignment(spec, mapping),
    dependsOn: texts(spec.depends_on),
    entry: texts(spec.entry),
    acceptance: texts(spec.acceptance),
  };
}

function rawLoop(step: unknown): Rec | null {
  return isRec(step) && isRec(step.loop) ? step.loop : null;
}

/** step-level loop 的来源；暂无 cycles 数据时返回 none。 */
function cycleSource(loop: Rec, step: Rec | null = null): DraftCyclesSource {
  const cycles = loop.cycles;
  if (Array.isArray(cycles)) {
    const specs = cycles.map((raw, index): DraftCycleSpecView => {
      const spec = isRec(raw) ? raw : {};
      const key = text(spec.key ?? spec.id) || text(raw) || `cycle-${index + 1}`;
      return {
        key,
        title: text(spec.title) || key,
        delivers: texts(spec.delivers),
        acceptance: texts(spec.acceptance),
        entry: texts(spec.entry),
        blockedBy: texts(spec.blocked_by),
        phase: text(spec.phase),
      };
    });
    return {
      kind: "literal",
      label: `迭代来源：模板内预置 ${specs.length} 个迭代（legacy 兼容展示）`,
      note: "静态/显式 Cycle 列表仅作 legacy 只读兼容；新计划必须由 Split Planner 运行时产出 Cycle Split Plan。",
      specs,
      legacyReadOnly: true,
    };
  }
  if (isRec(cycles)) {
    const fromStep = text(cycles.from_step);
    if (fromStep) {
      return {
        kind: "from_step",
        stepId: fromStep,
        label: `迭代来源：步骤 ${fromStep} 的切片计划`,
        note: "迭代（Cycle）由运行时 Split Plan 产出，不在模板中预生成。",
        legacyReadOnly: false,
      };
    }
    const artifact = text(cycles.artifact);
    if (artifact) {
      return {
        kind: "artifact",
        artifact,
        label: `迭代来源：artifact ${artifact}（legacy 只读兼容）`,
        note: "artifact Cycle 仅作 legacy 只读兼容；新计划必须由 Split Planner 运行时产出 Cycle Split Plan。",
        legacyReadOnly: true,
      };
    }
  }
  const producer = text(step?.split_plan_producer_step_id);
  if (producer) {
    return {
      kind: "from_step",
      stepId: producer,
      label: `迭代来源：步骤 ${producer} 的切片计划`,
      note: "迭代（Cycle）由运行时 Split Plan 产出，不在模板中预生成。",
      legacyReadOnly: false,
    };
  }
  return {
    kind: "none",
    label: "迭代来源：未指定",
    note: "迭代（Cycle）由运行时 Split Plan 产出，不在模板中预生成。",
    legacyReadOnly: false,
  };
}

/** 把一个 draft step 的 loop 归一化为只读视图；无 loop 返回 null。 */
export function stepLoopView(step: unknown,
  mapping: BindingMap = {}): DraftLoopView | null {
  const loop = rawLoop(step);
  if (!loop) return null;
  const rawBody = Array.isArray(loop.body) ? loop.body : [];
  const body = rawBody.map((raw, index) => logicalStepView(raw, index, mapping));
  return {
    kind: text(loop.kind) || text(loop.loop_kind) || null,
    entry: texts(loop.entry),
    acceptance: texts(loop.acceptance),
    body,
    description: body.map((item) => item.id).join(" → "),
    cycles: cycleSource(loop, isRec(step) ? step : null),
    legacy: body.length === 0,
  };
}

/**
 * 草案级 loop 文案。
 *
 * 只要存在 step-level `loop.body`，就由每个步骤展示自己的 Logical Step 序列，
 * 不能再套用 v1 的六阶段闭环文案。只有真正的 legacy 顶层 loop 才明确标注。
 */
export function draftSummaryNote(tree: unknown): string | null {
  if (!isRec(tree)) return null;
  const steps = draftStepViews(tree);
  if (steps.some((step) => step.loop && step.loop.body.length > 0)) return null;
  if (isRec(tree.loop)) {
    return "该草案使用 legacy 顶层循环：运行时按六阶段（scope → execute → verify → "
      + "fix → verify2 → decide）展开；迭代由 Split Plan 产出，不在模板中预生成。";
  }
  return null;
}

/** 顶层步骤（草案只读预览不展开子任务结构）。 */
export function draftStepViews(tree: unknown): DraftStepView[] {
  if (!isRec(tree)) return [];
  const mapping = meepleRoleBinding(tree);
  const rawSteps = Array.isArray(tree.steps)
    ? tree.steps
    : Array.isArray(tree.children) ? tree.children : [];
  return rawSteps.map((raw, index) => {
    const spec = isRec(raw) ? raw : {};
    const id = text(spec.id ?? spec.step_id) || `step-${index + 1}`;
    return {
      id,
      title: text(spec.title) || id,
      assignment: draftAssignment(spec, mapping),
      kind: text(spec.kind) || "task",
      dependsOn: texts(spec.depends_on),
      entry: texts(spec.entry),
      acceptance: texts(spec.acceptance),
      loop: stepLoopView(spec, mapping),
    };
  });
}
