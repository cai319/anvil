/**
 * 待审 workflow 草案的只读展示模型。
 *
 * 草案是 concrete workflow tree，不是 v1 模板：loop 是 step-level 的，
 * cycles 可能来自运行时 Split Plan（from_step / artifact），loop.body 是
 * 该任务自定义的 Logical Step 序列。这里只做纯数据归一化，供任务审批页
 * 与模板工作台只读预览共用；不把草案降级成 v1 模板。
 */

type Rec = Record<string, unknown>;

/**
 * 模板工作台一旦载入待审草案，就只能是只读预览。
 *
 * 草案是 concrete workflow tree；用 v1 编辑器保存会经 `definitionFromConcrete`
 * 降级并覆盖 `step.loop.body`。因此只要 draftSource 存在，所有保存入口都必须关闭。
 */
export function draftWorkbenchReadOnly(draft: unknown): boolean {
  return draft !== null && draft !== undefined;
}

export function canSaveDraftInWorkbench(draft: unknown): boolean {
  return !draftWorkbenchReadOnly(draft);
}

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
  | { kind: "from_step"; stepId: string; label: string; note: string }
  | { kind: "artifact"; artifact: string; label: string; note: string }
  | { kind: "literal"; label: string; note: string; specs: DraftCycleSpecView[] }
  | { kind: "none"; label: string; note: string };

export interface DraftLoopView {
  kind: string | null;
  body: DraftLogicalStepView[];
  description: string;
  cycles: DraftCyclesSource;
  legacy: boolean;
}

/** 草案里的步骤可能用 role（concrete）或 meeple_slot（未来 v2 形状）。 */
export function draftAssignment(spec: unknown): string {
  if (!isRec(spec)) return "未指派";
  const meeple = text(spec.meeple_slot ?? spec.meeple ?? spec.meeple_key);
  if (meeple) return `Meeple ${meeple}`;
  const role = text(spec.role ?? spec.role_slug ?? spec.roleSlug);
  if (role) return `角色 ${role}`;
  return "未指派";
}

function logicalStepView(raw: unknown, index: number): DraftLogicalStepView {
  const spec = isRec(raw) ? raw : {};
  const id = text(spec.logical_step_id ?? spec.id ?? spec.step_id) || `step-${index + 1}`;
  return {
    id,
    title: text(spec.title) || id,
    assignment: draftAssignment(spec),
    dependsOn: texts(spec.depends_on),
    entry: texts(spec.entry),
    acceptance: texts(spec.acceptance),
  };
}

function rawLoop(step: unknown): Rec | null {
  return isRec(step) && isRec(step.loop) ? step.loop : null;
}

/** step-level loop 的来源；暂无 cycles 数据时返回 none。 */
function cycleSource(loop: Rec): DraftCyclesSource {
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
      note: "迭代（Cycle）通常由运行时 Split Plan 产出；这里的预置项仅作 legacy 兼容展示。",
      specs,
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
      };
    }
    const artifact = text(cycles.artifact);
    if (artifact) {
      return {
        kind: "artifact",
        artifact,
        label: `迭代来源：artifact ${artifact}`,
        note: "迭代（Cycle）由运行时 Split Plan 产出，不在模板中预生成。",
      };
    }
  }
  return {
    kind: "none",
    label: "迭代来源：未指定",
    note: "迭代（Cycle）由运行时 Split Plan 产出，不在模板中预生成。",
  };
}

/** 把一个 draft step 的 loop 归一化为只读视图；无 loop 返回 null。 */
export function stepLoopView(step: unknown): DraftLoopView | null {
  const loop = rawLoop(step);
  if (!loop) return null;
  const rawBody = Array.isArray(loop.body) ? loop.body : [];
  const body = rawBody.map(logicalStepView);
  return {
    kind: text(loop.kind) || null,
    body,
    description: body.map((item) => item.id).join(" → "),
    cycles: cycleSource(loop),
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
  const rawSteps = Array.isArray(tree.steps)
    ? tree.steps
    : Array.isArray(tree.children) ? tree.children : [];
  return rawSteps.map((raw, index) => {
    const spec = isRec(raw) ? raw : {};
    const id = text(spec.id ?? spec.step_id) || `step-${index + 1}`;
    return {
      id,
      title: text(spec.title) || id,
      assignment: draftAssignment(spec),
      kind: text(spec.kind) || "task",
      dependsOn: texts(spec.depends_on),
      entry: texts(spec.entry),
      acceptance: texts(spec.acceptance),
      loop: stepLoopView(spec),
    };
  });
}
