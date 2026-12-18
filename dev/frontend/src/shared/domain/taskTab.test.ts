import { describe, expect, it } from "vitest";
import {
  TASK_TABS, TASK_TAB_LABELS, parseTaskTab, taskDeliverablesHref, visibleTaskTabs,
} from "./taskTab";

describe("task tab metadata", () => {
  it("labels every registered tab exactly once", () => {
    expect(Object.keys(TASK_TAB_LABELS).sort()).toEqual([...TASK_TABS].sort());
    for (const tab of TASK_TABS) expect(TASK_TAB_LABELS[tab]).toBeTruthy();
  });

  it("keeps the registered order for visible tabs", () => {
    expect(visibleTaskTabs(true)).toEqual(TASK_TABS);
  });

  it("hides the findings tab when the issue board is disabled", () => {
    const tabs = visibleTaskTabs(false);
    expect(tabs).not.toContain("findings");
    expect(tabs).toEqual(TASK_TABS.filter((tab) => tab !== "findings"));
  });
});

describe("parseTaskTab", () => {
  it("accepts deliverables deep link", () => {
    expect(parseTaskTab("deliverables")).toBe("deliverables");
    expect(parseTaskTab("workflow")).toBe("workflow");
  });

  it("falls back to chat for missing or unknown tabs", () => {
    expect(parseTaskTab(null)).toBe("chat");
    expect(parseTaskTab(undefined)).toBe("chat");
    expect(parseTaskTab("bogus")).toBe("chat");
  });
});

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
