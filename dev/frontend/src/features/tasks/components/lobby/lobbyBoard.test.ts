import { describe, expect, it } from "vitest";
import type { TaskRoleStatusSummary } from "../../api/tasks";
import { TASK_STATUSES } from "../../../../generated/statusVocabulary";
import {
  DEFAULT_COLLAPSED_COLUMNS,
  cardPrimaryAction,
  cardSignal,
  columnMeta,
  compactAge,
  parseCollapsed,
  resolveCollapsed,
  visibleCardTags,
  waitingSince,
  workflowProgress,
  type LobbyTaskLike,
} from "./lobbyBoard";

const NOW = Date.parse("2026-12-07T12:00:00Z");
const isoAgo = (ms: number) => new Date(NOW - ms).toISOString();
const MIN = 60_000;
const HOUR = 60 * MIN;
const DAY = 24 * HOUR;

function task(over: Partial<LobbyTaskLike> = {}): LobbyTaskLike {
  return {
    id: "T-1",
    status: "todo",
    title: "支付回调安全复核",
    created_at: isoAgo(2 * HOUR),
    updated_at: isoAgo(HOUR),
    ...over,
  };
}

function summary(
  steps: Array<{ status: string }> | null,
  workflowStatus: "running" | "done" | "terminated" = "running",
): TaskRoleStatusSummary {
  return {
    task_id: "T-1",
    workflow: steps ? {
      id: "wf-1",
      status: workflowStatus,
      steps: steps.map((s, i) => ({
        step_id: `s${i}`,
        role_slug: "cindy",
        status: s.status,
        cycle_key: null,
        recovery_count: 0,
        next_retry_at: null,
      })),
    } : null,
    run_statuses: {},
  } as unknown as TaskRoleStatusSummary;
}

describe("compactAge", () => {
  it("formats seconds, minutes, hours, days and months", () => {
    expect(compactAge(isoAgo(30_000), NOW)).toBe("刚刚");
    expect(compactAge(isoAgo(45 * MIN), NOW)).toBe("45m");
    expect(compactAge(isoAgo(12 * HOUR), NOW)).toBe("12h");
    expect(compactAge(isoAgo(3 * DAY), NOW)).toBe("3d");
    expect(compactAge(isoAgo(60 * DAY), NOW)).toBe("2mo");
  });

  it("clamps future times and rejects missing/invalid values", () => {
    expect(compactAge(isoAgo(-5 * MIN), NOW)).toBe("刚刚");
    expect(compactAge(null, NOW)).toBeNull();
    expect(compactAge("not-a-date", NOW)).toBeNull();
  });
});

describe("waitingSince", () => {
  it("uses created_at for todo and claimed_at (fallback created_at) for in_progress", () => {
    expect(waitingSince(task({ status: "todo" }))).toBe(task().created_at);
    expect(waitingSince(task({
      status: "in_progress",
      claimed_at: isoAgo(HOUR),
      created_at: isoAgo(DAY),
    }))).toBe(isoAgo(HOUR));
    expect(waitingSince(task({
      status: "in_progress",
      claimed_at: null,
      created_at: isoAgo(DAY),
    }))).toBe(isoAgo(DAY));
  });

  it("uses updated_at for in_review and nothing for terminal states", () => {
    expect(waitingSince(task({ status: "in_review", updated_at: isoAgo(HOUR) }))).toBe(isoAgo(HOUR));
    expect(waitingSince(task({ status: "done" }))).toBeNull();
    expect(waitingSince(task({ status: "closed" }))).toBeNull();
  });

  it("uses claimed_at for a derived in-progress card, not updated_at", () => {
    const derived = task({
      status: "in_progress",
      awaiting_human: true,
      awaiting_human_reason: "decision",
      claimed_at: isoAgo(2 * HOUR),
      updated_at: isoAgo(MIN),
    });
    expect(waitingSince(derived)).toBe(isoAgo(2 * HOUR));
  });
});

describe("columnMeta", () => {
  it("returns count, oldest compact age and needs-human count without mutating input", () => {
    const older = task({
      id: "T-1",
      status: "todo",
      created_at: isoAgo(3 * DAY),
    });
    const derived = task({
      id: "T-2",
      status: "in_progress",
      awaiting_human: true,
      awaiting_human_reason: "decision",
      claimed_at: isoAgo(2 * HOUR),
    });
    const review = task({
      id: "T-3",
      status: "in_review",
      updated_at: isoAgo(HOUR),
    });
    const tasks = [older, derived, review];
    const meta = columnMeta(tasks, NOW);
    expect(meta).toEqual({ count: 3, oldest: "3d", needsHuman: 2 });
    expect(tasks).toHaveLength(3);
    expect(tasks[0]).toBe(older);
  });

  it("handles empty columns and ignores unparseable timestamps", () => {
    expect(columnMeta([], NOW)).toEqual({ count: 0, oldest: null, needsHuman: 0 });
    expect(columnMeta([task({ created_at: "bad-date" })], NOW)).toEqual({
      count: 1,
      oldest: null,
      needsHuman: 0,
    });
  });
});

describe("workflowProgress", () => {
  it("returns null without a workflow or steps", () => {
    expect(workflowProgress(null)).toBeNull();
    expect(workflowProgress(summary(null))).toBeNull();
    expect(workflowProgress(summary([]))).toBeNull();
  });

  it("counts approved and skipped steps as done", () => {
    expect(workflowProgress(summary([
      { status: "approved" },
      { status: "skipped" },
      { status: "running" },
      { status: "pending" },
    ]))).toEqual({ done: 2, total: 4 });
  });

  it("counts unknown step statuses in the total but not as done", () => {
    expect(workflowProgress(summary([{ status: "whatever" }, { status: "approved" }])))
      .toEqual({ done: 1, total: 2 });
  });

  it("prefers server-computed counts", () => {
    const base = summary([{ status: "running" }]);
    const withCounts: TaskRoleStatusSummary = {
      ...base,
      workflow: base.workflow
        ? { ...base.workflow, done_count: 3, total_count: 3 }
        : null,
    };
    expect(workflowProgress(withCounts)).toEqual({ done: 3, total: 3 });
  });
});

describe("cardSignal", () => {
  it("puts derived waiting and real review ahead of everything else", () => {
    expect(cardSignal(task({
      status: "in_progress",
      awaiting_human: true,
      awaiting_human_reason: "gate",
    }), summary([{ status: "failed" }]))).toMatchObject({ kind: "waiting", tone: "yellow" });

    expect(cardSignal(task({ status: "in_review" }), summary([{ status: "failed" }])))
      .toMatchObject({ kind: "review", tone: "yellow" });
  });

  it("shows terminal states before workflow progress", () => {
    expect(cardSignal(task({ status: "done" }), summary([{ status: "approved" }])))
      .toMatchObject({ kind: "done", label: "已完成" });
    expect(cardSignal(task({ status: "closed" }), summary([{ status: "approved" }])))
      .toMatchObject({ kind: "closed", label: "已终止" });
  });

  it("shows failed steps only for in-progress tasks", () => {
    expect(cardSignal(task({ status: "in_progress" }), summary([{ status: "failed" }])))
      .toMatchObject({ kind: "failed", tone: "red" });
    expect(cardSignal(task({ status: "in_progress" }), summary([{ status: "running" }])))
      .toMatchObject({ kind: "progress" });
  });

  it("ignores historical failed steps from terminated or done workflows", () => {
    for (const workflowStatus of ["terminated", "done"] as const) {
      const signal = cardSignal(
        task({ status: "in_progress" }),
        summary([{ status: "failed" }, { status: "approved" }], workflowStatus),
      );
      expect(signal).toMatchObject({ kind: "progress", tone: "orange" });
      expect(signal.label).not.toContain("执行失败");
    }
  });

  it("covers planning, unassigned, running and idle", () => {
    expect(cardSignal(task({
      status: "todo",
      assignees: ["cindy"],
      planning_active: true,
    }))).toMatchObject({ kind: "planning" });
    expect(cardSignal(task({ status: "todo", assignees: [] })))
      .toMatchObject({ kind: "unassigned" });
    expect(cardSignal(task({
      status: "todo",
      assignees: [],
      planning_active: true,
    }))).toMatchObject({ kind: "planning" });
    expect(cardSignal(task({ status: "in_progress", assignees: ["cindy"] })))
      .toMatchObject({ kind: "running" });
    expect(cardSignal(task({ status: "todo", assignees: ["cindy"] })))
      .toMatchObject({ kind: "idle" });
  });
});

describe("cardPrimaryAction", () => {
  it("never offers approve/reject for a derived card, even when displayed in review", () => {
    const derived = task({
      status: "in_progress",
      awaiting_human: true,
      awaiting_human_reason: "decision",
    });
    expect(cardPrimaryAction(derived)).toMatchObject({ kind: "confirm", href: "/inbox" });
  });

  it("routes mention waits to the task chat", () => {
    const mentioned = task({
      status: "in_progress",
      awaiting_human: true,
      awaiting_human_reason: "mention",
    });
    expect(cardPrimaryAction(mentioned).href).toContain("/tasks/T-1");
  });

  it("returns review, submit and open for their raw statuses", () => {
    expect(cardPrimaryAction(task({ status: "in_review" })).kind).toBe("review");
    expect(cardPrimaryAction(task({ status: "in_progress" })).kind).toBe("submit");
    expect(cardPrimaryAction(task({ status: "done" }))).toMatchObject({
      kind: "open",
      href: "/tasks/T-1",
    });
    expect(cardPrimaryAction(task({ status: "closed" })).kind).toBe("open");
  });

  it("covers todo variants: Cindy analysis, stale, clarification and planning", () => {
    expect(cardPrimaryAction(task({ status: "todo", assignees: [] }))).toMatchObject({
      kind: "start",
      label: "启动 Cindy 分析",
    });
    expect(cardPrimaryAction(task({
      status: "todo",
      assignees: [],
      clarification_status: "in_progress",
    }))).toMatchObject({ kind: "waiting", label: "Cindy 正在分析…" });
    expect(cardPrimaryAction(task({
      status: "todo",
      assignees: [],
      planning_active: true,
    }))).toMatchObject({ kind: "waiting", label: "Cindy 正在规划…" });
    expect(cardPrimaryAction(task({
      status: "todo",
      assignees: ["cindy", "blue"],
      clarification_status: "stale",
    }))).toMatchObject({ kind: "confirm-brief", href: "/tasks/T-1" });
    expect(cardPrimaryAction(task({
      status: "todo",
      assignees: ["cindy", "blue"],
      clarification_status: "in_progress",
    }))).toMatchObject({ kind: "waiting", label: "等待澄清" });
    expect(cardPrimaryAction(task({
      status: "todo",
      assignees: ["cindy", "blue"],
      planning_active: true,
    }))).toMatchObject({ kind: "waiting", label: "Cindy 正在规划…" });
    expect(cardPrimaryAction(task({
      status: "todo",
      assignees: ["cindy", "blue"],
      clarification_status: "confirmed",
    }))).toMatchObject({ kind: "start", label: "启动" });
  });
});

describe("visibleCardTags", () => {
  it("returns the channel and up to max tags with an overflow count", () => {
    expect(visibleCardTags(task({ tags: [] }), "支付网关"))
      .toEqual({ channel: "支付网关", tags: [], extra: 0 });
    expect(visibleCardTags(task({ tags: ["a", "b", "c", "d"] }), "安全基线"))
      .toEqual({ channel: "安全基线", tags: ["a", "b"], extra: 2 });
    expect(visibleCardTags(task({ tags: ["a"] }), "安全基线", 0))
      .toEqual({ channel: "安全基线", tags: [], extra: 1 });
  });

  it("falls back to 未归属频道 for an empty channel", () => {
    expect(visibleCardTags(task({ tags: [] }), "  ").channel).toBe("未归属频道");
  });
});

describe("collapsed columns persistence", () => {
  it("uses done + closed only when no persisted value exists", () => {
    expect(parseCollapsed(null)).toBeNull();
    expect(resolveCollapsed(null)).toEqual(["done", "closed"]);
    expect(resolveCollapsed("")).toEqual(["done", "closed"]);
    expect(resolveCollapsed("{bad json")).toEqual(["done", "closed"]);
  });

  it("honours a persisted empty array (all expanded)", () => {
    expect(parseCollapsed("[]")).toEqual([]);
    expect(resolveCollapsed("[]")).toEqual([]);
  });

  it("ignores unknown statuses and duplicates", () => {
    expect(parseCollapsed('["done","bogus",3,"done","closed"]'))
      .toEqual(["done", "closed"]);
    expect(parseCollapsed('{"done":true}')).toBeNull();
  });

  it("returns a fresh array so callers cannot mutate the default", () => {
    const first = resolveCollapsed(null);
    first.push("todo");
    expect(resolveCollapsed(null)).toEqual(["done", "closed"]);
  });

  it("keeps the defaults a subset of the generated task vocabulary", () => {
    expect(DEFAULT_COLLAPSED_COLUMNS).toEqual(["done", "closed"]);
    for (const status of DEFAULT_COLLAPSED_COLUMNS) {
      expect(TASK_STATUSES).toContain(status);
    }
  });
});
