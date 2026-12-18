import { describe, expect, it } from "vitest";
import {
  delegationBlockLabel,
  delegationMetricItems,
  delegationTimelineText,
} from "./delegationObservability";

describe("delegationBlockLabel", () => {
  it("names the blocking delegation and its artifact step", () => {
    expect(delegationBlockLabel({ task_id: "D-1", artifact_step_id: "S2" }))
      .toBe("被委派 D-1 阻塞（产物来自 S2）");
  });

  it("omits the artifact clause for legacy delegations", () => {
    expect(delegationBlockLabel({ task_id: "D-2", artifact_step_id: null }))
      .toBe("被委派 D-2 阻塞");
  });
});

describe("delegationTimelineText", () => {
  it("shows title, lineage and reason", () => {
    expect(delegationTimelineText({
      title: "修复 S2 产物",
      lineage: "fixes S2 artifact → blocks S3",
      reason: "共享分支仍是旧版",
    })).toBe(
      "创建委派「修复 S2 产物」 · 血缘：fixes S2 artifact → blocks S3"
      + " · 原因：共享分支仍是旧版",
    );
  });

  it("falls back to a plain creation line", () => {
    expect(delegationTimelineText({})).toBe("创建委派");
  });
});

describe("delegationMetricItems", () => {
  it("returns nothing when there is no delegation activity", () => {
    expect(delegationMetricItems({})).toEqual([]);
  });

  it("surfaces artifact-sync, blocked, starvation and latency", () => {
    const items = delegationMetricItems({
      total: 2,
      post_approval_artifact_sync: 2,
      create_blocked: 1,
      requests: { pending: 1, consumed: 1, cancelled: 0 },
      starvation_seconds: 90,
      max_starvation_seconds: 90,
      request_create_latency_seconds: 120,
      avg_request_create_seconds: 120,
      max_request_create_seconds: 120,
    });
    const byKey = Object.fromEntries(items.map((i) => [i.key, i.value]));
    expect(byKey.total).toBe("2 · 待创建 1");
    expect(byKey["artifact-sync"]).toBe("2");
    expect(byKey.blocked).toBe("1 次");
    expect(byKey.starvation).toBe("1 分 30 秒");
    expect(byKey.latency).toBe("2 分 0 秒");
  });
});
