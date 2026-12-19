import { describe, expect, it } from "vitest";
import type { InboxItem } from "../api/inbox";
import {
  autoRemediationBlockerText,
  forbiddenContextBlockerText,
  isAutoRemediationBlocker,
  isForbiddenContextBlocker,
} from "./inboxRules";

function blocker(id: string, meta: Record<string, unknown>): InboxItem {
  return {
    id,
    kind: "blocker",
    title: "阻塞",
    detail: "",
    task_id: "T1",
    created_at: "2026-12-19T00:00:00+00:00",
    meta,
  } as InboxItem;
}

describe("inbox auto remediation rules", () => {
  it("treats deterministic context failures as auto-remediation", () => {
    const item = blocker("b1", { failure_class: "context_input_missing" });
    expect(isAutoRemediationBlocker(item)).toBe(true);
    expect(isForbiddenContextBlocker(item)).toBe(false);
    expect(autoRemediationBlockerText(item)).toContain("自动修复");
  });

  it("keeps forbidden context blockers read-only and out of auto-repair", () => {
    const item = blocker("b2", { failure_class: "context_packet_forbidden" });
    expect(isForbiddenContextBlocker(item)).toBe(true);
    expect(isAutoRemediationBlocker(item)).toBe(false);
    expect(forbiddenContextBlockerText(item)).toContain("已阻止人工重试");
  });
});
