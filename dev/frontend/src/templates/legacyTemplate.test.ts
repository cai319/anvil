import { describe, expect, it } from "vitest";
import type {
  WorkflowTemplate,
  WorkflowTemplateDefinition,
} from "../api/client";
import {
  canMigrateTemplate,
  definitionGeneration,
  isLegacyTemplate,
  legacyEditorReadOnly,
  migrationNotice,
  templateBadgeLabel,
  templateGeneration,
  templateSchemaVersion,
} from "./legacyTemplate";

function template(patch: Partial<WorkflowTemplate>): WorkflowTemplate {
  return {
    id: "tpl",
    name: "模板",
    description: "",
    tags: [],
    use_mode: "both",
    status: "active",
    source_kind: "manual",
    source_ref: {},
    created_at: "",
    updated_at: "",
    ...patch,
  };
}

const v1Definition = {
  schema_version: 1,
  role_slots: [{ key: "role_executor", label: "执行者" }],
  steps: [{ id: "S1", title: "执行", role_slot: "role_executor" }],
} as unknown as WorkflowTemplateDefinition;

const v2Definition = {
  schema_version: 2,
  meeple_slots: [{ meeple_key: "meeple_executor", label: "执行者" }],
  steps: [{ step_id: "S1", kind: "flat", title: "执行",
            meeple_slot: "meeple_executor" }],
} as unknown as WorkflowTemplateDefinition;

describe("legacy template generation", () => {
  it("treats schema_version=1 and missing versions as legacy v1", () => {
    expect(definitionGeneration(v1Definition)).toBe("v1");
    expect(definitionGeneration({ steps: [] })).toBe("v1");
    expect(definitionGeneration(v2Definition)).toBe("v2");
  });

  it("reads schema_version from the list row or the loaded version", () => {
    expect(templateSchemaVersion(template({ legacy: true, schema_version: 1 })))
      .toBe(1);
    expect(templateSchemaVersion(template({ schema_version: 2 }))).toBe(2);
    expect(templateSchemaVersion(template({
      draft: { definition: v1Definition } as never,
    }))).toBe(1);
    expect(templateSchemaVersion(template({
      published: { definition: v2Definition } as never,
    }))).toBe(2);
  });

  it("marks v1 templates as legacy even before the definition is loaded", () => {
    expect(isLegacyTemplate(template({ legacy: true }))).toBe(true);
    expect(isLegacyTemplate(template({ legacy: false, schema_version: 2 })))
      .toBe(false);
    expect(templateGeneration(template({ schema_version: 1 }))).toBe("v1");
    expect(templateGeneration(template({ schema_version: 2 }))).toBe("v2");
  });

  it("treats a detail definition without schema_version as legacy v1", () => {
    // List API sets legacy=true; detail derives it from the loaded definition.
    expect(isLegacyTemplate(template({
      draft: { definition: { steps: [] } } as never,
    }))).toBe(true);
    expect(templateSchemaVersion(template({
      draft: { definition: { steps: [] } } as never,
    }))).toBeNull();
    expect(isLegacyTemplate(template({
      published: { definition: v1Definition } as never,
    }))).toBe(true);
  });

  it("stops being legacy after a v2 migration result is reloaded", () => {
    const migrated = template({
      schema_version: 2,
      legacy: false,
      draft: { definition: v2Definition } as never,
    });
    expect(isLegacyTemplate(migrated)).toBe(false);
    expect(templateBadgeLabel(migrated)).toBe("v2");
  });

  it("labels v1 vs v2 in the template list", () => {
    expect(templateBadgeLabel(template({ schema_version: 1 }))).toBe(
      "legacy v1");
    expect(templateBadgeLabel(template({ schema_version: 2 }))).toBe("v2");
  });
});

describe("legacy read-only and migration guards", () => {
  it("makes a v1 template read-only but keeps drafts out of the equation", () => {
    expect(legacyEditorReadOnly(template({ schema_version: 1 }), false))
      .toBe(true);
    expect(legacyEditorReadOnly(template({ schema_version: 2 }), false))
      .toBe(false);
    expect(legacyEditorReadOnly(null, false)).toBe(false);
    expect(legacyEditorReadOnly(template({ schema_version: 1 }), true))
      .toBe(false);
  });

  it("only offers migration for stored v1 templates", () => {
    expect(canMigrateTemplate(template({ schema_version: 1 }))).toBe(true);
    expect(canMigrateTemplate(template({ schema_version: 2 }))).toBe(false);
    expect(canMigrateTemplate(null)).toBe(false);
  });

  it("surfaces migration warnings instead of hiding them", () => {
    expect(migrationNotice([])).toBe("已迁移到 v2 模板草稿。");
    expect(migrationNotice(["decision 默认打回 scope"]))
      .toContain("decision 默认打回 scope");
  });
});
