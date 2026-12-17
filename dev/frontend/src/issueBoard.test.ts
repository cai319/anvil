import { describe, expect, it } from "vitest";
import { issueBoardSideState } from "./issueBoard";

describe("issueBoardSideState", () => {
  it("hides the board for tasks created without an issue board", () => {
    const state = issueBoardSideState({ issue_board_enabled: false });
    expect(state.enabled).toBe(false);
    expect(state.canOpen).toBe(false);
    expect(state.archived).toBe(false);
  });

  it("lets any reader open an enabled board", () => {
    const enabled = issueBoardSideState({ issue_board_enabled: true });
    expect(enabled.enabled).toBe(true);
    expect(enabled.canOpen).toBe(true);
  });

  it("keeps archived enabled boards readable but hides disabled archived tasks", () => {
    const archivedEnabled = issueBoardSideState({
      issue_board_enabled: true,
      archived_at: "2026-01-01T00:00:00+00:00",
    });
    expect(archivedEnabled.canOpen).toBe(true);
    const archived = issueBoardSideState({
      issue_board_enabled: false,
      archived_at: "2026-01-01T00:00:00+00:00",
    });
    expect(archived.archived).toBe(true);
    expect(archived.canOpen).toBe(false);
  });
});
