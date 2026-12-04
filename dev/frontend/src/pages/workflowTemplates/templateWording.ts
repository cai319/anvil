/**
 * v1 legacy 模板检查器文案。
 *
 * 模板层只使用 Meeple / meeple_key / meeple_slot / default_role；Role 是工作流层
 * 的具体 role_slug。v1 的 role_slots / role_slot / role_xxx / bound_role 仅为
 * legacy 兼容，不能继续把 Meeple 当作 Role 教学。
 */
export const LEGACY_TEMPLATE_NOTE =
  "legacy v1 兼容视图：role_slots / role_slot / role_xxx 是旧字段，仅用于兼容；"
  + "新模板请使用 v2 的 Meeple / meeple_slot / meeple_key / default_role。";

export const MEEPLE_SCOPE_NOTE =
  "Meeple 是模板层的逻辑角色，不是具体 Role。工作流层通过 meeple_role_binding "
  + "把 Meeple 映射到具体 role_slug；legacy bound_role（等同于 v2 的 default_role）"
  + "只是模板默认建议，不是最终绑定。";

export const DRAFT_MAPPING_NOTE =
  "保存草案时会把 Meeple 映射回来源任务中的具体 Role（role_slug）。";

export const MEEPLE_IDENTIFIER_LABEL = "Meeple 标识";
export const MEEPLE_IDENTIFIER_PLACEHOLDER = "Meeple 标识，如 tester";
export const INVALID_MEEPLE_IDENTIFIER =
  "Meeple 标识需为 2–32 位小写英文、数字、- 或 _";
export const DUPLICATE_MEEPLE_IDENTIFIER = "该 Meeple 标识已被其他 Meeple 使用";

/** Step 的 Meeple 字段在 v1 中仍落盘为 role_slot，显式标注 legacy。 */
export const STEP_MEEPLE_LABEL = "Meeple（legacy role_slot）";
/** Loop 阶段同样使用 v1 的 role_slot 字段。 */
export const LOOP_MEEPLE_LABEL = "Meeple（legacy role_slot）";

export function duplicateMeepleKeyMessage(role: string): string {
  return `Meeple 标识已存在（legacy key: role_${role}）`;
}

export function legacySlotKeyTitle(): string {
  return "legacy 内部 key（role_<Meeple 标识>）；v2 使用 meeple_key";
}
