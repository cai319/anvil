import { describe, expect, it } from "vitest";
import type { TaskListItem } from "../../api/tasks";
import { TASK_STATUSES } from "../../../../generated/statusVocabulary";
import {
  LOBBY_PAGE_SIZE,
  LOBBY_VIEWS,
  clampLobbyLimit,
  lobbyPageParams,
  mergeTaskPage,
  refreshLobbyLimit,
  visibleLobbyTaskIds,
} from "./lobbyWindow";

function task(over: Partial<TaskListItem> = {}): TaskListItem {
  return {
    id: "T-1",
    title: "任务",
    status: "todo",
    awaiting_human: false,
    clarification_status: "none",
    planning_active: false,
    issue_board_enabled: false,
    created_at: "2026-12-01T00:00:00+00:00",
    updated_at: "2026-12-01T00:00:00+00:00",
    ...over,
  } as TaskListItem;
}

describe("lobbyPageParams", () => {
  it("requests the all window by default and maps every view to its scope", () => {
    expect(LOBBY_VIEWS[0]).toBe("all");
    expect(lobbyPageParams("all")).toEqual({
      scope: "all",
      limit: LOBBY_PAGE_SIZE,
    });
    expect(lobbyPageParams("active")).toEqual({
      scope: "active",
      limit: LOBBY_PAGE_SIZE,
    });
    expect(lobbyPageParams("history")).toEqual({
      scope: "history",
      limit: LOBBY_PAGE_SIZE,
    });
    expect(lobbyPageParams("archived")).toEqual({
      scope: "archived",
      limit: LOBBY_PAGE_SIZE,
    });
  });

  it("carries cursor, workspace and clamped limit", () => {
    expect(lobbyPageParams("history", {
      cursor: "c1",
      workspaceId: "W-1",
      limit: 999,
    })).toEqual({
      scope: "history",
      limit: 200,
      cursor: "c1",
      workspace_id: "W-1",
    });
    expect(lobbyPageParams("active", { limit: 0 })).toEqual({
      scope: "active",
      limit: 1,
    });
  });
});

describe("limit helpers", () => {
  it("keeps refresh bounded to the already loaded window", () => {
    expect(refreshLobbyLimit(0)).toBe(LOBBY_PAGE_SIZE);
    expect(refreshLobbyLimit(120)).toBe(120);
    expect(refreshLobbyLimit(500)).toBe(200);
    expect(clampLobbyLimit(25.9)).toBe(25);
  });
});

describe("mergeTaskPage", () => {
  it("appends new tasks and never duplicates an already loaded id", () => {
    const first = [task({ id: "T-1" }), task({ id: "T-2" })];
    const merged = mergeTaskPage(first, {
      items: [task({ id: "T-2" }), task({ id: "T-3" })],
    });
    expect(merged.map((t) => t.id)).toEqual(["T-1", "T-2", "T-3"]);
  });
});

describe("visibleLobbyTaskIds", () => {
  it("scopes summary requests to the rendered column window only", () => {
    const tasks = [
      task({ id: "T-TODO-1", status: "todo" }),
      task({ id: "T-TODO-2", status: "todo" }),
      task({ id: "T-TODO-3", status: "todo" }),
      task({
        id: "T-WAIT",
        status: "in_progress",
        awaiting_human: true,
        awaiting_human_reason: "decision",
      }),
      task({ id: "T-PROG", status: "in_progress" }),
      task({ id: "T-DONE", status: "done" }),
      task({ id: "T-CHILD", status: "todo", parent_id: "T-TODO-1" }),
    ];
    const visible = visibleLobbyTaskIds(tasks, 2);
    // T-WAIT is derived into the in_review column (not in_progress), so it is
    // visible alongside T-PROG; child tasks and the 3rd todo are not rendered.
    expect(visible).toEqual([
      "T-TODO-1", "T-TODO-2", "T-PROG", "T-WAIT", "T-DONE",
    ]);
    expect(visible).not.toContain("T-TODO-3");
    expect(visible).not.toContain("T-CHILD");
  });

  it("covers every status column when the window is large", () => {
    const tasks = TASK_STATUSES.map((status) =>
      task({ id: `T-${status}`, status }));
    expect(new Set(visibleLobbyTaskIds(tasks, 100))).toEqual(
      new Set(TASK_STATUSES.map((status) => `T-${status}`)),
    );
  });
});
