/**
 * v1 legacy 模板的只读与迁移 UI 逻辑（#275）。
 *
 * v1（schema_version=1）模板继续可读，但不再提供会触发 legacy 限制的编辑
 * 路径；迁移到 v2 必须由人显式触发。这里保持纯函数，便于 vitest 覆盖。
 */
import type {
  WorkflowTemplate,
  WorkflowTemplateDefinition,
} from "../api/client";
import { isV2Definition } from "./v2EditorModel";

export type TemplateGeneration = "v1" | "v2";

/** 仅凭 definition 判断 v1/v2；缺失 schema_version 按 legacy v1 处理。 */
export function definitionGeneration(definition: unknown): TemplateGeneration {
  return isV2Definition(definition) ? "v2" : "v1";
}

/** 列表行可直接带 schema_version；否则回退到已加载的 draft/published。 */
export function templateSchemaVersion(
  template: Pick<WorkflowTemplate, "schema_version" | "draft" | "published"> | null,
): number | null {
  if (!template) return null;
  if (typeof template.schema_version === "number") {
    return template.schema_version;
  }
  const source = template.draft || template.published;
  const value = (source?.definition as WorkflowTemplateDefinition | undefined)
    ?.schema_version;
  return typeof value === "number" ? value : null;
}

/**
 * 与列表 API 保持一致：detail 返回的 definition 若没有 schema_version，
 * 同样按 legacy v1 处理（旧模板从未写过 schema_version）。
 */
export function isLegacyTemplate(
  template: Pick<WorkflowTemplate, "legacy" | "schema_version" | "draft" | "published"> | null,
): boolean {
  if (!template) return false;
  const version = templateSchemaVersion(template);
  if (version !== null) return version !== 2;
  if (typeof template.legacy === "boolean") return template.legacy;
  const source = template.draft || template.published;
  if (!source) return false;
  return definitionGeneration(source.definition) === "v1";
}

export function templateGeneration(
  template: Pick<WorkflowTemplate, "legacy" | "schema_version" | "draft" | "published"> | null,
): TemplateGeneration {
  return isLegacyTemplate(template) ? "v1" : "v2";
}

/** 列表/编辑器徽标：v1 明确标 legacy，v2 标 v2，保证两者可区分。 */
export function templateBadgeLabel(
  template: Pick<WorkflowTemplate, "legacy" | "schema_version" | "draft" | "published"> | null,
): string {
  return templateGeneration(template) === "v1" ? "legacy v1" : "v2";
}

/**
 * v1 模板编辑器只读。
 *
 * 待审草案 (hasDraftSource) 也走只读路径，但由草案自己的守卫处理；这里只
 * 负责已被加载的 v1 模板。
 */
export function legacyEditorReadOnly(
  template: Pick<WorkflowTemplate, "legacy" | "schema_version" | "draft" | "published"> | null,
  hasDraftSource: boolean,
): boolean {
  return !hasDraftSource && isLegacyTemplate(template);
}

/** 只有已存储的 v1 模板才提供“迁移到 v2”。 */
export function canMigrateTemplate(
  template: Pick<WorkflowTemplate, "legacy" | "schema_version" | "draft" | "published"> | null,
): boolean {
  return isLegacyTemplate(template);
}

export function migrationNotice(warnings: string[]): string {
  if (!warnings.length) return "已迁移到 v2 模板草稿。";
  return `已迁移到 v2 模板草稿；请确认：${warnings.join("；")}`;
}
