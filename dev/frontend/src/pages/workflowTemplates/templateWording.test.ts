import { describe, expect, it } from "vitest";
import {
  DRAFT_MAPPING_NOTE,
  DUPLICATE_MEEPLE_IDENTIFIER,
  INVALID_MEEPLE_IDENTIFIER,
  LEGACY_TEMPLATE_NOTE,
  LOOP_MEEPLE_LABEL,
  MEEPLE_IDENTIFIER_LABEL,
  MEEPLE_IDENTIFIER_PLACEHOLDER,
  MEEPLE_SCOPE_NOTE,
  STEP_MEEPLE_LABEL,
  duplicateMeepleKeyMessage,
  legacySlotKeyTitle,
} from "./templateWording";

const LEGACY_COPY = [
  LEGACY_TEMPLATE_NOTE,
  MEEPLE_SCOPE_NOTE,
  DRAFT_MAPPING_NOTE,
  MEEPLE_IDENTIFIER_LABEL,
  MEEPLE_IDENTIFIER_PLACEHOLDER,
  INVALID_MEEPLE_IDENTIFIER,
  DUPLICATE_MEEPLE_IDENTIFIER,
  STEP_MEEPLE_LABEL,
  LOOP_MEEPLE_LABEL,
  duplicateMeepleKeyMessage("tester"),
  legacySlotKeyTitle(),
].join("\n");

describe("legacy v1 template inspector wording", () => {
  it("does not teach Meeple as a Role or role matching", () => {
    expect(LEGACY_COPY).not.toMatch(/Role 名|按 role|一类角色的代表|role 名需为|该 role 名/);
  });

  it("marks v1 role_* fields as legacy compatibility", () => {
    for (const term of [
      "legacy", "role_slots", "role_slot", "role_xxx",
      "meeple_slot", "meeple_key", "default_role",
    ]) {
      expect(LEGACY_TEMPLATE_NOTE).toContain(term);
    }
  });

  it("separates template default suggestion from workflow-layer binding", () => {
    for (const term of [
      "meeple_role_binding", "role_slug", "bound_role",
      "default_role", "默认建议", "最终绑定",
    ]) {
      expect(MEEPLE_SCOPE_NOTE).toContain(term);
    }
  });

  it("uses Meeple terminology for identifier input and errors", () => {
    expect(MEEPLE_IDENTIFIER_LABEL).toBe("Meeple 标识");
    expect(MEEPLE_IDENTIFIER_PLACEHOLDER).toContain("Meeple 标识");
    expect(INVALID_MEEPLE_IDENTIFIER).toContain("Meeple 标识");
    expect(DUPLICATE_MEEPLE_IDENTIFIER).toContain("Meeple 标识");
    expect(duplicateMeepleKeyMessage("tester")).toContain("Meeple 标识");
    expect(duplicateMeepleKeyMessage("tester")).toContain("role_tester");
    expect(duplicateMeepleKeyMessage("tester")).toContain("legacy");
  });

  it("labels v1 step/loop Meeple fields and keys as legacy", () => {
    expect(STEP_MEEPLE_LABEL).toContain("Meeple");
    expect(STEP_MEEPLE_LABEL).toContain("legacy role_slot");
    expect(LOOP_MEEPLE_LABEL).toContain("legacy role_slot");
    expect(legacySlotKeyTitle()).toContain("role_");
    expect(legacySlotKeyTitle()).toContain("meeple_key");
  });
});
