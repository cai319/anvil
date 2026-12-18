/**
 * Meeple 槽位的只读展示格式。
 *
 * 模板仍存 v1 槽位时，key 是 `role_<slug>`；界面按 v2 语义显示
 * `meeple_<slug>`，并把自动生成的名称显示为 `Meeple · <slug>`，避免用户把
 * Meeple 槽位误认为具体 Role。
 */
import type { TemplateRoleSlot } from "../../../app/api";
import { roleNameOf } from "./editorModel";

export function meepleDisplayKey(key: string): string {
  if (key.startsWith("meeple_")) return key;
  const slug = key.startsWith("role_") ? key.slice(5) : key;
  return `meeple_${slug.replace(/-/g, "_")}`;
}

export function meepleDisplayLabel(slot: TemplateRoleSlot): string {
  const label = (slot.label || "").trim();
  const role = roleNameOf(slot);
  if (!label || label === role) return `Meeple · ${role}`;
  return label;
}
