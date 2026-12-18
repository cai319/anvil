/**
 * Cycle Split Plan UI 选择器（issue #217）。
 *
 * 纯函数，不依赖 React：把生产者提交的计划 JSON、发布后的 `cycles`/`materials`
 * 读模型归一化成 cycle 卡，并给出计划状态（空 / 草稿 / 已发布 / 错误）。
 *
 * 关键约束：未发布的计划绝不产出执行 cycle（`cycles` 恒为空），只给出仅供
 * 审核的 `preview`。执行 cycle 只在 `state='published'` 后出现。
 */
import type {
  CycleSliceRow,
  CycleSplitPlanCycleRow,
  CycleSplitPlanMaterialRow,
  CycleSplitPlanRow,
} from "../api/workflows";

export interface SplitPlanMaterial {
  kind: string;
  ref: string;
  digest: string | null;
  archivedPath: string | null;
  mustRead: boolean;
}

export interface SplitPlanCycleDraft {
  key: string;
  title: string;
  delivers: string[];
  acceptance: string[];
  entry: string[];
  blockedBy: string[];
  materials: SplitPlanMaterial[];
  /** 入口 Logical Step；缺省时取 slice_order 第一项。 */
  entryLogicalStepId: string | null;
  sliceOrder: string[];
}

export interface SplitPlanDraft {
  cycles: SplitPlanCycleDraft[];
}

export interface SplitPlanDraftResult {
  draft: SplitPlanDraft | null;
  errors: string[];
}

export interface CycleCardMaterial {
  kind: string;
  ref: string;
  digest: string | null;
  archivedPath: string | null;
  mustRead: boolean;
}

export interface CycleCard {
  key: string;
  title: string;
  /** 已发布 cycle 的实例 id；草稿为 null。 */
  cycleId: string | null;
  status: string;
  delivers: string[];
  acceptance: string[];
  entryMaterials: CycleCardMaterial[];
  /** 计划里声明的入口材料引用（`entry` 字段）。 */
  entryRefs: string[];
  /** 入口切片的可读标识（Logical Step）；未知为 null。 */
  entrySlice: string | null;
  /** 入口切片的实例 id（发布并加载切片后可用）。 */
  entrySliceId: string | null;
  blockedBy: string[];
  sliceOrder: string[];
  /** 所有 must_read 物料都有 digest 或归档路径。 */
  materialsArchived: boolean;
}

export type SplitPlanPhase = "empty" | "planned" | "published" | "rejected" | "error";

export interface SplitPlanSummary {
  cycleCount: number;
  materialCount: number;
  sliceCount: number;
}

export interface SplitPlanView {
  phase: SplitPlanPhase;
  /** 原始计划状态（empty/planned/validated/published/rejected）。 */
  state: string;
  label: string;
  planId: string | null;
  loopItemId: string | null;
  producerSliceId: string | null;
  /** 计划 JSON 解析/校验错误；空表示可发布。 */
  errors: string[];
  /** 执行 cycle：只有 published 才非空。 */
  cycles: CycleCard[];
  /** 审核用草稿预览：不代表执行实例。 */
  preview: CycleCard[];
  summary: SplitPlanSummary;
  publishedAt: string | null;
}

const MAX_CYCLES = 50;
const MAX_SLICES = 200;

const STATE_LABEL: Record<string, string> = {
  planned: "已提交，待校验/发布",
  validated: "已校验，待发布",
  published: "已发布",
  rejected: "已驳回",
};

function text(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function textOrNull(value: unknown): string | null {
  const out = text(value);
  return out || null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function textList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(text).filter(Boolean);
  if (typeof value === "string" && value.trim()) {
    try {
      return textList(JSON.parse(value));
    } catch {
      return [];
    }
  }
  return [];
}

/** `slice_order` 既可以是字符串数组，也可以是 `logical_steps` 对象数组。 */
function orderList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.map((item) => {
    if (isRecord(item)) {
      return text(item.logical_step_id ?? item.id ?? item.step_id);
    }
    return text(item);
  }).filter(Boolean);
}

function materialFromDraft(value: unknown): SplitPlanMaterial {
  const material = isRecord(value) ? value : {};
  return {
    kind: text(material.kind) || "file",
    ref: text(material.ref),
    digest: textOrNull(material.digest),
    archivedPath: textOrNull(material.archived_path ?? material.archivedPath),
    mustRead: material.must_read === true || material.mustRead === true,
  };
}

function materialFromRow(row: CycleSplitPlanMaterialRow): CycleCardMaterial {
  return {
    kind: text(row.kind) || "file",
    ref: text(row.ref),
    digest: textOrNull(row.digest),
    archivedPath: textOrNull(row.archived_path),
    mustRead: row.must_read === 1 || row.must_read === true,
  };
}

function hasArchive(material: SplitPlanMaterial): boolean {
  return Boolean(material.digest || material.archivedPath);
}

function cycleLabel(cycle: Record<string, unknown>, index: number): string {
  const key = text(cycle.cycle_key ?? cycle.key);
  return key || `cycles[${index}]`;
}

/**
 * 解析并校验计划 JSON（镜像后端 #216 的规则，提交前先给出行内错误）。
 * 结构不可用时 draft 为 null；结构可用但有校验错误时 draft 仍返回，便于预览。
 */
export function parseSplitPlanDraft(source: string): SplitPlanDraftResult {
  const errors: string[] = [];
  if (!source.trim()) {
    return { draft: null, errors: ["计划 JSON 不能为空"] };
  }
  let raw: unknown;
  try {
    raw = JSON.parse(source);
  } catch (error) {
    return {
      draft: null,
      errors: [`计划不是合法的 JSON：${error instanceof Error ? error.message : String(error)}`],
    };
  }
  if (!isRecord(raw)) {
    return { draft: null, errors: ["计划必须是一个 JSON 对象"] };
  }
  const cycleList = raw.cycles;
  if (!Array.isArray(cycleList) || cycleList.length === 0) {
    return { draft: null, errors: ["计划至少需要一个 cycle"] };
  }
  if (cycleList.length > MAX_CYCLES) {
    errors.push(`计划包含 ${cycleList.length} 个 cycle，超过上限 ${MAX_CYCLES}`);
  }

  const draftCycles: SplitPlanCycleDraft[] = [];
  const keys: string[] = [];
  let sliceTotal = 0;

  cycleList.forEach((value, index) => {
    if (!isRecord(value)) {
      errors.push(`cycles[${index}] 必须是对象`);
      return;
    }
    const key = text(value.cycle_key ?? value.key);
    const label = cycleLabel(value, index);
    if (!key) {
      errors.push(`cycles[${index}] 缺少 cycle_key`);
    } else if (keys.includes(key)) {
      errors.push(`cycle_key 重复：${key}`);
    }
    keys.push(key);

    const rawMaterials = value.materials;
    let materials: SplitPlanMaterial[] = [];
    if (!Array.isArray(rawMaterials) || rawMaterials.length === 0) {
      errors.push(`${label} 至少需要一个物料`);
    } else {
      materials = rawMaterials.map((item) => materialFromDraft(item));
      materials.forEach((material, materialIndex) => {
        if (!material.ref) {
          errors.push(`${label} 的第 ${materialIndex + 1} 个物料缺少 ref`);
        }
        if (material.mustRead && !hasArchive(material)) {
          errors.push(`${label} 的必读物料缺少 digest 或归档路径：${material.ref || materialIndex + 1}`);
        }
      });
    }

    const rawOrder = value.slice_order ?? value.logical_steps;
    let sliceOrder: string[] = [];
    if (!Array.isArray(rawOrder) || rawOrder.length === 0) {
      errors.push(`${label} 的 slice_order 不能为空`);
    } else {
      sliceOrder = orderList(rawOrder);
      if (sliceOrder.length === 0) {
        errors.push(`${label} 的 slice_order 不能为空`);
      }
      sliceTotal += sliceOrder.length;
    }

    if (value.role_overrides != null && !isRecord(value.role_overrides)) {
      errors.push(`${label} 的 role_overrides 必须是对象`);
    }
    if (value.blocked_by != null && !Array.isArray(value.blocked_by)) {
      errors.push(`${label} 的 blocked_by 必须是数组`);
    }

    draftCycles.push({
      key,
      title: text(value.title) || key,
      delivers: textList(value.delivers),
      acceptance: textList(value.acceptance),
      entry: textList(value.entry),
      blockedBy: textList(value.blocked_by),
      materials,
      entryLogicalStepId: textOrNull(value.entry_logical_step_id ?? value.entryLogicalStepId)
        || sliceOrder[0]
        || null,
      sliceOrder,
    });
  });

  if (sliceTotal > MAX_SLICES) {
    errors.push(`计划展开为 ${sliceTotal} 个切片，超过上限 ${MAX_SLICES}`);
  }
  const known = new Set(keys.filter(Boolean));
  draftCycles.forEach((cycle) => {
    for (const dep of cycle.blockedBy) {
      if (!known.has(dep)) {
        errors.push(`${cycle.key || "cycle"} 的 blocked_by 不在计划内：${dep}`);
      }
    }
  });

  return {
    draft: { cycles: draftCycles },
    errors,
  };
}

function draftCards(draft: SplitPlanDraft, status: string): CycleCard[] {
  return draft.cycles.map((cycle) => ({
    key: cycle.key,
    title: cycle.title,
    cycleId: null,
    status,
    delivers: cycle.delivers,
    acceptance: cycle.acceptance,
    entryMaterials: cycle.materials.map((material) => ({ ...material })),
    entryRefs: cycle.entry,
    entrySlice: cycle.entryLogicalStepId,
    entrySliceId: null,
    blockedBy: cycle.blockedBy,
    sliceOrder: cycle.sliceOrder,
    materialsArchived: cycle.materials.every(
      (material) => !material.mustRead || hasArchive(material),
    ),
  }));
}

function slicesForCycle(
  slicesByCycle: Record<string, CycleSliceRow[]> | undefined,
  cycleId: string,
): CycleSliceRow[] {
  const slices = cycleId ? slicesByCycle?.[cycleId] : undefined;
  return Array.isArray(slices) ? slices : [];
}

function entryOf(slices: CycleSliceRow[]): CycleSliceRow | null {
  const ordered = [...slices].sort(
    (a, b) => (Number(a.slice_index) || 0) - (Number(b.slice_index) || 0),
  );
  return ordered.find((slice) => slice.is_entry_slice === 1
    || slice.is_entry_slice === true) ?? null;
}

function publishedCards(
  row: CycleSplitPlanRow,
  slicesByCycle: Record<string, CycleSliceRow[]> | undefined,
): CycleCard[] {
  const materialsByCycle = new Map<string, CycleCardMaterial[]>();
  for (const material of row.materials ?? []) {
    const cycleId = text(material.cycle_id);
    if (!cycleId) continue;
    const list = materialsByCycle.get(cycleId) ?? [];
    list.push(materialFromRow(material));
    materialsByCycle.set(cycleId, list);
  }
  return (row.cycles ?? []).map((cycle: CycleSplitPlanCycleRow) => {
    const cycleId = text(cycle.cycle_id);
    const slices = slicesForCycle(slicesByCycle, cycleId);
    const entry = entryOf(slices);
    const materials = materialsByCycle.get(cycleId) ?? [];
    const orderedSteps = [...slices]
      .sort((a, b) => (Number(a.slice_index) || 0) - (Number(b.slice_index) || 0))
      .map((slice) => text(slice.logical_step_id))
      .filter(Boolean);
    return {
      key: text(cycle.cycle_key),
      title: text(cycle.title) || text(cycle.cycle_key),
      cycleId: cycleId || null,
      status: text(cycle.state) || "published",
      delivers: textList(cycle.delivers_json),
      acceptance: textList(cycle.acceptance_json),
      entryMaterials: materials,
      entryRefs: textList(cycle.entry_json),
      entrySlice: text(entry?.logical_step_id)
        || text(cycle.entry_logical_step_id)
        || orderedSteps[0]
        || null,
      entrySliceId: text(entry?.slice_id) || null,
      blockedBy: textList(cycle.blocked_by_json),
      sliceOrder: orderedSteps,
      materialsArchived: materials.every(
        (material) => !material.mustRead || Boolean(material.digest || material.archivedPath),
      ),
    };
  });
}

function summarize(cards: CycleCard[]): SplitPlanSummary {
  return {
    cycleCount: cards.length,
    materialCount: cards.reduce((sum, card) => sum + card.entryMaterials.length, 0),
    sliceCount: cards.reduce((sum, card) => sum + card.sliceOrder.length, 0),
  };
}

/** 计划状态视图。未发布时 `cycles` 恒为空，避免执行 cycle 提前出现。 */
export function splitPlanView(
  row: CycleSplitPlanRow | null | undefined,
  slicesByCycle?: Record<string, CycleSliceRow[]>,
): SplitPlanView {
  if (!row) {
    return {
      phase: "empty",
      state: "",
      label: "未提交",
      planId: null,
      loopItemId: null,
      producerSliceId: null,
      errors: [],
      cycles: [],
      preview: [],
      summary: { cycleCount: 0, materialCount: 0, sliceCount: 0 },
      publishedAt: null,
    };
  }

  const state = text(row.state);
  const parsed = parseSplitPlanDraft(text(row.plan_json));
  const preview = parsed.draft ? draftCards(parsed.draft, state || "planned") : [];
  let cycles: CycleCard[] = [];
  if (state === "published") {
    cycles = (row.cycles?.length ?? 0) > 0
      ? publishedCards(row, slicesByCycle)
      : preview.map((card) => ({ ...card, status: "published" }));
  }
  const phase: SplitPlanPhase = parsed.errors.length > 0
    ? "error"
    : state === "published"
      ? "published"
      : state === "rejected"
        ? "rejected"
        : "planned";
  return {
    phase,
    state,
    label: phase === "error"
      ? "计划有误"
      : state === "published"
        ? "已发布"
        : STATE_LABEL[state] || "待发布",
    planId: textOrNull(row.plan_id),
    loopItemId: textOrNull(row.loop_item_id),
    producerSliceId: textOrNull(row.producer_slice_id),
    errors: parsed.errors,
    cycles,
    preview,
    summary: summarize(cycles.length > 0 ? cycles : preview),
    publishedAt: textOrNull(row.published_at),
  };
}
