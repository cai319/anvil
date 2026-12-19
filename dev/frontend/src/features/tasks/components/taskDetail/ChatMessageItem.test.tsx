// @vitest-environment jsdom
import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TimelineEvent } from "../../../../app/api";
import { formatDateTime } from "../../../../shared/ui/time";
import type { TaskDetailModel } from "../../hooks/useTaskDetailData";
import { ChatMessageItem } from "./ChatMessageItem";

function fakeModel(): TaskDetailModel {
  return {
    id: "T1",
    task: { id: "T1", status: "in_progress" },
    clarification: { task_id: "T1", status: "none" },
    roles: [],
    decisionsById: {},
    roleLiveFor: () => null,
    timeline: [],
    refresh: vi.fn(),
    answerDecision: vi.fn(),
  } as unknown as TaskDetailModel;
}

describe("ChatMessageItem", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows the full date and time for chat messages", () => {
    const ts = "2026-12-18T16:30:45+00:00";
    const event = {
      key: "activity-1",
      ts,
      kind: "comment",
      role: "human",
      payload: { body: "hello" },
    } as unknown as TimelineEvent;
    render(
      <ChatMessageItem
        model={fakeModel()}
        ev={event}
        roleTokens={new Map()}
        displayNameFor={(slug) => slug}
      />,
    );
    expect(screen.getByText(formatDateTime(ts))).toBeTruthy();
    expect(screen.getByText(formatDateTime(ts)).textContent)
      .toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/);
  });
});
