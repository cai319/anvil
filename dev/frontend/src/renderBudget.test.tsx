import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { TaskListItem, TimelineEvent } from "./app/api";
import type { TaskStatus } from "./generated/statusVocabulary";
import { KanbanColumn } from "./features/tasks/components/lobby/KanbanColumn";
import { timelineRenderWindow } from "./features/tasks/model/taskTimelinePage";

function tasks(count: number): TaskListItem[] {
  return Array.from({ length: count }, (_, index) => ({
    id: `T-${index}`,
    title: `Task ${index}`,
    status: "todo" as TaskStatus,
  })) as unknown as TaskListItem[];
}

describe("large-list render-node budgets (#490)", () => {
  it("caps a 1000-task kanban column at the card window", () => {
    const html = renderToStaticMarkup(createElement(KanbanColumn, {
      status: "todo",
      tasks: tasks(1000),
      collapsed: false,
      meta: { count: 1000, oldest: null, needsHuman: 0 } as never,
      cardLimit: 100,
      loading: false,
      onToggle: () => {},
      onShowMore: () => {},
      onDragEnterColumn: () => {},
      onDrop: () => {},
      renderCard: (task) => createElement("div", {
        key: task.id,
        "data-lobby-card": task.id,
      }, task.title),
    }));
    const cards = html.match(/data-lobby-card=/g) || [];
    expect(cards).toHaveLength(100);
    expect(html).toContain("显示更多 900 张");
    // Header + 100 cards + one "show more" button stays well under 250 nodes.
    expect((html.match(/<[a-z][a-z0-9-]*[\s>]/gi) || []).length).toBeLessThanOrEqual(250);
  });

  it("caps the chat timeline at the render window", () => {
    const events = Array.from({ length: 1000 }, (_, index) => ({
      key: `activity-${index}`,
      ts: `2026-01-01T00:00:${String(index % 60).padStart(2, "0")}Z`,
      kind: "comment",
      role: "dev",
      payload: { body: `message ${index}` },
    })) as unknown as TimelineEvent[];
    const window = timelineRenderWindow(events);
    expect(window.visible).toHaveLength(120);
    expect(window.hiddenBefore).toBe(880);
  });
});
