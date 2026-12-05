/**
 * 模板检查器文案。
 *
 * 模板层只使用 Meeple / meeple_key / role_slots / role_slot；Role 是工作流层
 * 的具体 role_slug，最终由 meeple_role_binding 绑定。
 */
export const LEGACY_TEMPLATE_NOTE =
  "当前模板使用 v1 图形字段（role_slots / role_slot）；"
  + "Meeple 只是模板内的逻辑槽位，保存到工作流时会映射为具体 Role。";

export const MEEPLE_SCOPE_NOTE =
  "Meeple 是模板层的逻辑角色槽位，不是具体 Role。工作流层通过 "
  + "meeple_role_binding 把它映射到具体 role_slug；默认角色只是模板建议，"
  + "不是最终绑定。内部 key 自动生成，不需要手工配置。";

export const DRAFT_MAPPING_NOTE =
  "保存草案时会把 Meeple 映射回来源任务中的具体 Role（role_slug）。";

export const MEEPLE_IDENTIFIER_LABEL = "Meeple 标识";
export const MEEPLE_IDENTIFIER_PLACEHOLDER = "Meeple 标识，如 tester";
export const INVALID_MEEPLE_IDENTIFIER =
  "Meeple 标识需为 2–32 位小写英文、数字、- 或 _";
export const DUPLICATE_MEEPLE_IDENTIFIER = "该 Meeple 标识已被其他 Meeple 使用";

export const STEP_MEEPLE_LABEL = "Meeple";
export const LOOP_MEEPLE_LABEL = "Loop 阶段 Meeple";

export function duplicateMeepleKeyMessage(role: string): string {
  return `Meeple 标识已存在（内部 key: meeple_${role.replace(/-/g, "_")}）`;
}
