import { describe, expect, it } from "vitest";
import {
  defaultIssueBoardReviewers,
  issueBoardSideState,
  selectableReviewerRoles,
  type ReviewerRoleFacts,
} from "./issueBoard";

function role(slug: string, over: Partial<ReviewerRoleFacts> = {}): ReviewerRoleFacts {
  return { slug, enabled: true, deleted: false, definition: {}, ...over };
}

describe("selectableReviewerRoles", () => {
  it("keeps enabled, non-deleted, non-onboarding roles", () => {
    const roles = [
      role("dev"),
      role("disabled", { enabled: false }),
      role("deleted", { deleted: true }),
      role("onboarding", { definition: { kind: "onboarding" } }),
      role("auditor"),
    ];
    expect(selectableReviewerRoles(roles).map((r) => r.slug)).toEqual(["dev", "auditor"]);
  });
});

describe("defaultIssueBoardReviewers", () => {
  it("defaults to task participants, reviewers first then assignees, de-duplicated", () => {
    const roles = [role("dev"), role("auditor"), role("ops")];
    expect(defaultIssueBoardReviewers(
      { reviewer_roles: ["auditor"], assignees: ["dev", "auditor"] },
      roles,
    )).toEqual(["auditor", "dev"]);
  });

  it("falls back to assignees when no reviewers are stored yet", () => {
    const roles = [role("dev"), role("auditor")];
    expect(defaultIssueBoardReviewers(
      { reviewer_roles: [], assignees: ["dev", "auditor"] },
      roles,
    )).toEqual(["dev", "auditor"]);
  });

  it("drops unknown or unselectable participants so the UI never submits them", () => {
    const roles = [
      role("dev"),
      role("auditor", { enabled: false }),
      role("onboarding", { definition: { kind: "onboarding" } }),
    ];
    expect(defaultIssueBoardReviewers(
      { assignees: ["dev", "auditor", "onboarding", "ghost"] },
      roles,
    )).toEqual(["dev"]);
  });
});

describe("issueBoardSideState", () => {
  it("lets a human enable a disabled, non-archived board", () => {
    const state = issueBoardSideState({ issue_board_enabled: false }, true);
    expect(state.canEnable).toBe(true);
    expect(state.canOpen).toBe(false);
    expect(state.archived).toBe(false);
  });

  it("hides the enable action from non-humans", () => {
    const disabled = issueBoardSideState({ issue_board_enabled: false }, false);
    expect(disabled.canEnable).toBe(false);
    // 所有可读用户仍可打开已启用的问题板
    const enabled = issueBoardSideState({ issue_board_enabled: true }, false);
    expect(enabled.canEnable).toBe(false);
    expect(enabled.canOpen).toBe(true);
  });

  it("never enables an already-enabled or archived board", () => {
    expect(issueBoardSideState({ issue_board_enabled: true }, true).canEnable).toBe(false);
    const archived = issueBoardSideState(
      { issue_board_enabled: false, archived_at: "2026-01-01T00:00:00+00:00" }, true);
    expect(archived.archived).toBe(true);
    expect(archived.canEnable).toBe(false);
    expect(archived.canOpen).toBe(false);
  });
});
