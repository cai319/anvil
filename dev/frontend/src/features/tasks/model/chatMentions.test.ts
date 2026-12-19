import { describe, expect, it } from "vitest";
import type { Role, Task } from "../../../app/api";
import {
  buildMentionCandidates,
  buildMentionRoles,
  buildRoleTokens,
  mentionQueryAt,
  resolveMentionTargets,
} from "./chatMentions";

const role = (slug: string, display_name: string, extra: Partial<Role> = {}): Role => ({
  slug,
  display_name,
  deleted: false,
  ...extra,
} as Role);

const roles = [
  role("cindy", "Cindy", { definition: { kind: "onboarding" } } as Partial<Role>),
  role("dev", "开发"),
  role("pm", "产品经理"),
  role("qa", "测试"),
  role("gone", "已删除", { deleted: true }),
];

const task = {
  id: "T1", planner: "pm", assignees: ["dev"],
} as unknown as Task;

describe("chat mention rules", () => {
  it("puts task participants first and onboarding/planner ahead of them", () => {
    expect(buildMentionRoles(task, roles).map((r) => r.slug)).toEqual([
      "cindy", "pm", "dev",
    ]);
  });

  it("filters candidates by slug or display name and caps at 10", () => {
    expect(buildMentionCandidates(roles.slice(0, 4), "产品")).toEqual([
      { slug: "pm", name: "产品经理" },
    ]);
    expect(buildMentionCandidates(roles.slice(0, 4), "qa")).toEqual([
      { slug: "qa", name: "测试" },
    ]);
  });

  it("detects a mention query only at a token boundary", () => {
    expect(mentionQueryAt("hello @dev", 10)).toEqual({ start: 6, query: "dev" });
    expect(mentionQueryAt("mail@example.com", 16)).toBeNull();
    expect(mentionQueryAt("@dev next", 9)).toBeNull();
    expect(mentionQueryAt("no mention", 10)).toBeNull();
  });

  it("resolves display names and slugs back to unique slugs", () => {
    const mentionRoles = buildMentionRoles(task, roles);
    expect(resolveMentionTargets("请 @开发 和 @pm 以及 @Cindy 看一下", mentionRoles))
      .toEqual(["cindy", "pm", "dev"]);
    expect(resolveMentionTargets("请 @开发看", mentionRoles)).toEqual([]);
  });

  it("registers human aliases for rendering and targeting", () => {
    const { tokens, displayNameFor } = buildRoleTokens(
      buildMentionRoles(task, roles), roles,
    );
    expect(tokens.get("human")).toBe("human");
    expect(tokens.get("你（自然人）")).toBe("human");
    expect(tokens.get("开发")).toBe("dev");
    expect(displayNameFor("human")).toBe("你（自然人）");
    expect(displayNameFor("pm")).toBe("产品经理");
  });
});
