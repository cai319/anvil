import { describe, expect, it } from "vitest";
import { issueBoardSideState } from "./issueBoard";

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
