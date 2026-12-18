import { describe, expect, it } from "vitest";
import {
  countPendingProposals,
  knowledgeTabCountsFromStats,
  type KnowledgeStatsInput,
} from "./knowledgeSummary";

const stats: KnowledgeStatsInput = {
  totals: { approved: 7, proposed: 3 },
  task_knowledge: { active: 4 },
  repo_quality: { proposed: 2 },
  role_knowledge: { notes_total: 9 },
  lessons: { pending: 5, approved: 6 },
};

describe("knowledgeTabCountsFromStats", () => {
  it("derives every tab count from one stats payload", () => {
    expect(knowledgeTabCountsFromStats(stats)).toEqual({
      channel: 10,
      task: 4,
      topic: 2,
      role: 9,
      shared: 11,
    });
  });

  it("falls back to zero when a scope is absent", () => {
    const sparse: KnowledgeStatsInput = {
      totals: { approved: 1, proposed: 0 },
      task_knowledge: { active: 0 },
      role_knowledge: { notes_total: 0 },
      lessons: { pending: 0, approved: 0 },
    };
    expect(knowledgeTabCountsFromStats(sparse)).toEqual({
      channel: 1,
      task: 0,
      topic: 0,
      role: 0,
      shared: 0,
    });
  });
});

describe("countPendingProposals", () => {
  it("counts only pending proposals", () => {
    expect(countPendingProposals([
      { status: "pending" },
      { status: "approved" },
      { status: "pending" },
      { status: "rejected" },
    ])).toBe(2);
  });

  it("returns zero for an empty list", () => {
    expect(countPendingProposals([])).toBe(0);
  });
});
