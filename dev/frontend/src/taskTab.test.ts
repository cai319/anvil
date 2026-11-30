import { describe, expect, it } from "vitest";
import { parseTaskTab, taskDeliverablesHref } from "./taskTab";

describe("taskDeliverablesHref", () => {
  it("builds the deliverables deep link for a task", () => {
    expect(taskDeliverablesHref("T1")).toBe("/tasks/T1?tab=deliverables");
  });

  it("encodes task ids that contain reserved characters", () => {
    expect(taskDeliverablesHref("T 1/子")).toBe("/tasks/T%201%2F%E5%AD%90?tab=deliverables");
  });

  it("round-trips through parseTaskTab so the link opens the deliverables tab", () => {
    const tab = parseTaskTab(new URL(taskDeliverablesHref("T1"), "http://localhost").searchParams.get("tab"));
    expect(tab).toBe("deliverables");
  });
});
