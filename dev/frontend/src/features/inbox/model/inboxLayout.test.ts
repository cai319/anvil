import { describe, expect, it } from "vitest";
import { INBOX_KINDS } from "../../../generated/statusVocabulary";
import type { InboxItem } from "../api/inbox";
import type { Lesson } from "../../knowledge/api/lessons";
import {
  INBOX_BUCKETS,
  INBOX_KIND_META,
  autoRemediationLabel,
  blockerCardView,
  bucketCounts,
  bucketOf,
  filterInbox,
  findingBoardCardView,
  findingBoardCountsText,
  groupInbox,
  hasExtraDetail,
  plainMarkdown,
  primaryTextOf,
  relatedTaskLabelOf,
  scopeLabelOf,
  secondaryOf,
  signalsOf,
  taskLabelOf,
  taskTitleOf,
} from "./inboxLayout";

const NOW = new Date(2026, 11, 7, 18, 0, 0).getTime();
const at = (minutesAgo: number) => new Date(NOW - minutesAgo * 60_000).toISOString();

function item(overrides: Partial<InboxItem> & Pick<InboxItem, "id" | "kind">): InboxItem {
  return {
    title: "标题",
    detail: "",
    task_id: null,
    created_at: at(10),
    ...overrides,
  };
}

function lesson(overrides: Partial<Lesson> = {}): Lesson {
  return {
    id: "L1",
    title: "经验",
    tldr: "",
    content: "",
    fields: {},
    tags: [],
    source_task: null,
    source_role: null,
    repo: "shared",
    status: "pending",
    created_at: at(10),
    approved_at: null,
    ...overrides,
  };
}

describe("category buckets", () => {
  it("maps every kind to exactly one bucket", () => {
    expect(Object.keys(INBOX_KIND_META).sort()).toEqual([...INBOX_KINDS].sort());
    expect(bucketOf("quality_review")).toBe("decide");
    expect(bucketOf("clarification")).toBe("decide");
    expect(bucketOf("finding_board")).toBe("board");
    expect(bucketOf("finding")).toBe("board");
    expect(bucketOf("blocker")).toBe("follow");
    expect(bucketOf("review")).toBe("decide");
    expect(bucketOf("mention")).toBe("respond");
    expect(bucketOf("notification")).toBe("notice");
    expect(bucketOf("governance_block")).toBe("follow");
    expect(bucketOf("runtime_proposal")).toBe("follow");
    expect(bucketOf("lesson")).toBe("decide");
  });

  it("exposes the board bucket and removes the notice tab", () => {
    expect(INBOX_BUCKETS.map((b) => b.key)).toEqual([
      "all", "decide", "respond", "follow", "board",
    ]);
    expect(INBOX_BUCKETS.some((b) => (b.key as string) === "notice")).toBe(false);
  });

  it("counts all decision buckets and excludes board/notice from all", () => {
    const items = [
      item({ id: "1", kind: "review" }),
      item({ id: "2", kind: "mention" }),
      item({ id: "3", kind: "governance_block" }),
      item({ id: "4", kind: "delegation_request" }),
      item({ id: "5", kind: "draft" }),
      item({ id: "6", kind: "finding_board" }),
      item({ id: "7", kind: "finding" }),
      item({ id: "8", kind: "notification" }),
    ];
    const counts = bucketCounts(items);
    expect(counts).toEqual({
      all: 5, decide: 2, respond: 1, follow: 2, board: 2,
    });
    expect(counts).not.toHaveProperty("notice");
    expect(filterInbox(items, "follow").map((x) => x.id)).toEqual(["3", "4"]);
    expect(filterInbox(items, "board").map((x) => x.id)).toEqual(["6", "7"]);
    expect(filterInbox(items, "all").map((x) => x.id)).toEqual([
      "1", "2", "3", "4", "5",
    ]);
  });
});

describe("legacy notification rows", () => {
  it("are excluded from every inbox bucket", () => {
    const notice = item({
      id: "notification:T1:9",
      kind: "notification",
      title: "pm：进度：已完成第一步",
      actor: "pm",
      task_id: "T1",
      meta: { sender: "pm", reply_required: false, notification: true },
    });
    expect(filterInbox([notice], "all")).toEqual([]);
    expect(bucketCounts([notice])).toEqual({
      all: 0, decide: 0, respond: 0, follow: 0, board: 0,
    });
  });
});

describe("#509 blocker recovery triage", () => {
  it("keeps resume-and-retry only for runtime/quota failures with a circuit or incident", () => {
    const quota = item({
      id: "step_failure:W1:V",
      kind: "blocker",
      meta: {
        todo_id: "todo-1",
        failure_class: "quota_exhausted",
        runtime_quota_incident: {
          runtime_id: "rt-1",
          failure_class: "quota_exhausted",
          workflow_id: "W1",
          step_id: "V",
        },
      },
    });
    const view = blockerCardView(quota)!;
    expect(view.readOnlyAutoRemediation).toBe(false);
    expect(view.canResumeAndRetry).toBe(true);
    expect(view.canResume).toBe(false);
    expect(view.resumeRuntimeId).toBe("rt-1");
    expect(view.retryWorkflowId).toBe("W1");
    expect(view.retryStepId).toBe("V");
    expect(view.canDismiss).toBe(false);
    expect(blockerCardView(item({
      id: "blocker:one", kind: "blocker",
      meta: { todo_id: "one", can_dismiss: true },
    }))!.canDismiss).toBe(true);

    const runtimeAvailable = item({
      id: "step_failure:W1:V",
      kind: "blocker",
      meta: {
        failure_class: "network_outage",
        runtime_recovery: {
          available: true,
          runtime_id: "rt-2",
          workflow_id: "W1",
          step_id: "V",
        },
      },
    });
    expect(blockerCardView(runtimeAvailable)!.canResumeAndRetry).toBe(true);

    // Without a runtime circuit/incident (or outside runtime/quota classes)
    // the manual resume action is not offered.
    const noCircuit = item({
      id: "step_failure:W1:V",
      kind: "blocker",
      meta: {
        todo_id: "todo-1",
        failure_class: "quota_exhausted",
        runtime_id: "rt-1",
      },
    });
    const noCircuitView = blockerCardView(noCircuit)!;
    expect(noCircuitView.canResumeAndRetry).toBe(false);
    expect(noCircuitView.canResume).toBe(false);
    expect(noCircuitView.canDismiss).toBe(false);

    const semantic = item({
      id: "step_failure:W1:V",
      kind: "blocker",
      meta: {
        failure_class: "verification_failed",
        runtime_quota_incident: {
          runtime_id: "rt-1", workflow_id: "W1", step_id: "V",
        },
      },
    });
    expect(blockerCardView(semantic)!.canResumeAndRetry).toBe(false);
  });

  it("renders deterministic context missing as read-only auto remediation progress", () => {
    const inProgress = item({
      id: "step_failure:W1:V",
      kind: "blocker",
      meta: {
        todo_id: "todo-v",
        failure_class: "context_input_missing",
        auto_remediation: {
          read_only: true,
          in_progress: true,
          round: 2,
          strategy: "evidence_remediation",
          target_slice_ids: ["A", "B"],
          kind: "evidence",
        },
        runtime_quota_incident: {
          runtime_id: "rt-1",
          failure_class: "quota_exhausted",
          workflow_id: "W1",
          step_id: "V",
        },
      },
    });
    const view = blockerCardView(inProgress)!;
    expect(view.readOnlyAutoRemediation).toBe(true);
    expect(view.autoRemediationText).toBe("自动补齐证据中（第 2 轮）");
    expect(view.autoRemediationTargets).toEqual(["A", "B"]);
    expect(view.canResumeAndRetry).toBe(false);
    expect(view.canResume).toBe(false);
    expect(view.canDismiss).toBe(false);

    const scheduled = item({
      id: "step_failure:W1:V",
      kind: "blocker",
      meta: {
        failure_class: "context_input_missing",
        auto_remediation: {
          read_only: true,
          scheduled: true,
          round: 3,
          next_at: "2026-12-19T10:00:00+00:00",
          target_slice_ids: ["A"],
        },
      },
    });
    const scheduledView = blockerCardView(scheduled)!;
    expect(scheduledView.autoRemediationText).toBe("已安排自动重试");
    expect(scheduledView.autoRemediationNextAt).toBe("2026-12-19T10:00:00+00:00");
    expect(scheduledView.autoRemediationTargets).toEqual(["A"]);

    // Historical cards without a remediation row are still read-only.
    const historical = item({
      id: "step_failure:W1:V",
      kind: "blocker",
      meta: {
        todo_id: "todo-v",
        failure_class: "context_input_missing",
      },
    });
    const historicalView = blockerCardView(historical)!;
    expect(historicalView.readOnlyAutoRemediation).toBe(true);
    expect(historicalView.autoRemediationText).toBe("等待自动修复（补齐证据）");
    expect(historicalView.canResumeAndRetry).toBe(false);
    expect(historicalView.canDismiss).toBe(false);
    expect(autoRemediationLabel({ kind: "context", in_progress: true, round: 1 }))
      .toBe("自动补齐上下文中（第 1 轮）");
  });
});

describe("issue-board final summary card", () => {
  const boardCard = item({
    id: "finding:T1",
    kind: "finding_board",
    title: "问题板待确认 — 登录页修复",
    task_id: "T1",
    task_title: "登录页修复",
    meta: {
      total: 4,
      pending: 3,
      pending_gating: 2,
      gating_pending: 2,
      confirmed: 1,
      false_positive: 0,
      finding_total: 4,
      finding_pending: 3,
      finding_confirmed: 1,
      finding_false_positive: 0,
      finding_summary: "共 4 条 finding · 3 条待处理，1 条已确认，0 条误报",
      final_summary: "最终安全汇总：高危 1 条已核实",
      reviewers: ["auditor"],
      has_reviewers: true,
      human_can_complete: false,
      empty: false,
      auto_passed: false,
      legacy: false,
    },
  });

  it("surfaces reviewer summary and counts for the one final confirmation card", () => {
    const view = findingBoardCardView(boardCard);
    expect(view).toMatchObject({
      total: 4,
      pending: 3,
      gatingPending: 2,
      confirmed: 1,
      falsePositive: 0,
      reviewers: ["auditor"],
      summary: "最终安全汇总：高危 1 条已核实",
      finalSummary: "最终安全汇总：高危 1 条已核实",
      humanCanComplete: false,
      legacy: false,
    });
    const counts = findingBoardCountsText(view!);
    expect(counts).toContain("共 4 条");
    expect(counts).toContain("3 条待确认");
    expect(counts).toContain("2 条阻断");
    expect(counts).toContain("审查者 auditor");
    expect(secondaryOf(boardCard)).toBe(counts);
    expect(hasExtraDetail(boardCard)).toBe(true);
  });

  it("falls back to finding_summary when final_summary is empty", () => {
    const view = findingBoardCardView(item({
      id: "finding:T2",
      kind: "finding_board",
      meta: {
        finding_pending: 3,
        finding_summary: "共 3 条 finding · 3 条待处理",
      },
    }));
    expect(view?.summary).toBe("共 3 条 finding · 3 条待处理");
    expect(findingBoardCountsText(view!)).toContain("3 条待确认");
  });

  it("marks human-completable and legacy summary cards", () => {
    const view = findingBoardCardView(item({
      id: "finding:T3",
      kind: "finding_board",
      meta: {
        finding_total: 1,
        finding_pending: 0,
        finding_summary: "共 1 条 finding · 0 条待处理，1 条已确认",
        human_can_complete: true,
        legacy: true,
      },
    }));
    expect(view?.humanCanComplete).toBe(true);
    expect(view?.legacy).toBe(true);
    expect(findingBoardCountsText(view!)).toContain("可由人工完成结单");
  });
});

describe("task context", () => {
  it("uses meta.source_task for lessons and resolves its title", () => {
    const lesson = item({
      id: "l1",
      kind: "lesson",
      title: "幂等键必须包含租户",
      meta: { source_task: "T-1", source_task_title: "支付回调幂等修复" },
    });
    expect(taskTitleOf(lesson)).toBe("支付回调幂等修复");
    expect(taskLabelOf(lesson)).toBe("支付回调幂等修复");
  });

  it("shows the task even when a review is the only message for that task", () => {
    const review = item({
      id: "r1",
      kind: "review",
      title: "五子棋复审",
      task_id: "T-1",
      task_title: "五子棋复审",
    });
    expect(primaryTextOf(review)).toBe("评审待通过");
    expect(taskLabelOf(review)).toBe("五子棋复审");
  });

  it("labels a singleton delegation row with its task", () => {
    const delegation = item({
      id: "d1",
      kind: "delegation",
      title: "委派待验收：支付回调幂等修复",
      task_id: "T-1",
      task_title: "支付回调幂等修复",
    });
    expect(primaryTextOf(delegation)).toBe("子任务待验收");
    expect(taskLabelOf(delegation)).toBe("支付回调幂等修复");
  });

  it("falls back to the task id when the title is gone", () => {
    const deleted = item({
      id: "r2",
      kind: "review",
      title: "已删除任务的评审",
      task_id: "T-DELETED",
      task_title: null,
    });
    expect(taskLabelOf(deleted)).toBe("T-DELETED");
  });
});

describe("row copy", () => {
  it("strips action prefixes from titles", () => {
    expect(primaryTextOf(item({
      id: "1", kind: "draft", title: "工作流草案 — 补充禁手规则回归",
    }))).toBe("补充禁手规则回归");
    expect(primaryTextOf(item({
      id: "2", kind: "gate", title: "步骤审核：RLS 迁移设计评审",
    }))).toBe("RLS 迁移设计评审");
    expect(primaryTextOf(item({
      id: "3", kind: "action", title: "操作申请：回滚线上 run",
    }))).toBe("回滚线上 run");
    expect(primaryTextOf(item({
      id: "4", kind: "mention", title: "pm：复审范围需要加入禁手规则", actor: "pm",
    }))).toBe("复审范围需要加入禁手规则");
    // 问题板卡显示任务名，而不是硬编码的动作文案。
    expect(primaryTextOf(item({
      id: "5", kind: "finding_board", title: "问题板待确认 — 登录页修复",
      task_id: "T-5", task_title: "登录页修复",
    }))).toBe("登录页修复");
  });

  it("uses an action label for reviews in both solo and grouped rows", () => {
    const review = item({
      id: "r1", kind: "review", title: "五子棋复审",
      task_id: "T-1", task_title: "五子棋复审",
    });
    expect(primaryTextOf(review)).toBe("评审待通过");
  });

  it("keeps only one meaningful secondary line", () => {
    expect(secondaryOf(item({
      id: "1", kind: "draft", title: "工作流草案 — x", meta: { step_count: 5 },
    }))).toBe("5 个步骤");
    expect(secondaryOf(item({
      id: "2", kind: "finding", title: "问题板待确认 — x", meta: { finding_pending: 3 },
    }))).toBe("3 条待确认");
    expect(secondaryOf(item({
      id: "3", kind: "mention", title: "pm：x", meta: { message: "x" },
    }))).toBeNull();
    expect(secondaryOf(item({
      id: "4", kind: "lesson", title: "x", meta: { repo: "shared", tags: [] },
    }))).toBeNull();
  });
});

describe("expanded content", () => {
  it("only offers expansion when there is context beyond the row", () => {
    const runtime = item({
      id: "r1", kind: "runtime_proposal", title: "运行时提案 — x",
      meta: { summary: "## 现象\n\n删除任务后审计角色错误。" },
    });
    expect(hasExtraDetail(runtime)).toBe(true);
    expect(hasExtraDetail(item({ id: "m1", kind: "mention", title: "pm：x" }))).toBe(false);
    expect(hasExtraDetail(item({
      id: "l1", kind: "lesson", title: "x", detail: "先核对上下文。",
    }))).toBe(true);
    expect(hasExtraDetail(item({
      id: "g1", kind: "gate", title: "步骤审核：x", detail: "是否通过？",
    }))).toBe(true);
    expect(hasExtraDetail(item({ id: "p1", kind: "proposal", title: "角色自改提案 — x" }))).toBe(false);
  });

  it("labels the scope of items that are not attached to a task", () => {
    expect(scopeLabelOf(item({ id: "r1", kind: "runtime_proposal" }))).toBe("运行时级");
    expect(scopeLabelOf(item({ id: "r2", kind: "rsi_candidate" }))).toBe("角色级");
    expect(scopeLabelOf(item({ id: "l1", kind: "lesson" }))).toBe("知识库");
    expect(scopeLabelOf(item({ id: "t1", kind: "review", task_id: "T-1" }))).toBe("任务");
  });

  it("surfaces the task referenced by a runtime proposal's evidence", () => {
    const runtime = item({
      id: "r1", kind: "runtime_proposal",
      meta: {
        related_task_id: "T-DEL",
        related_task_title: "审察 openssl 项目",
        related_task_deleted: true,
      },
    });
    expect(relatedTaskLabelOf(runtime)).toBe("审察 openssl 项目");
    expect(relatedTaskLabelOf(item({ id: "r2", kind: "runtime_proposal" }))).toBeNull();
  });

  it("turns proposal markdown into readable plain text", () => {
    expect(plainMarkdown("## 现象\n\n**删除**任务后 `audit` 角色错误。"))
      .toBe("现象\n\n删除任务后 audit 角色错误。");
  });
});

describe("signals", () => {
  it("prioritizes blocked and failed over everything else", () => {
    const signals = signalsOf(item({
      id: "1", kind: "governance_block", title: "委派被治理阻塞：x",
      meta: { reason: "角色未绑定" },
    }), NOW);
    expect(signals).toEqual([{ label: "被阻塞", tone: "red" }]);
  });

  it("shows waiting time for old pending items", () => {
    const gate = signalsOf(item({
      id: "1", kind: "gate", title: "步骤审核：x", created_at: at(120),
      meta: { evidence_count: 4, waiting_seconds: 3_600 },
    }), NOW);
    expect(gate).toEqual([
      { label: "证据 4", tone: "gray" },
      { label: "等了 1 小时", tone: "amber" },
    ]);
  });

  it("caps the row at two signals", () => {
    const decision = signalsOf(item({
      id: "1", kind: "decision", title: "待决策：x", created_at: at(3_000),
      meta: {
        recommendation: { decision: "approve" },
        evidence_count: 3,
        waiting_seconds: 7_200,
      },
    }), NOW);
    expect(decision).toHaveLength(2);
    expect(decision[0]).toEqual({ label: "AI 建议通过", tone: "blue" });
    expect(decision[1]).toEqual({ label: "证据 3", tone: "gray" });
  });

  it("surfaces lesson readiness and failure states", () => {
    expect(signalsOf(item({
      id: "1", kind: "lesson", title: "x",
      meta: { lesson: lesson({ ready: false, submission_errors: ["缺字段"] }) },
    }), NOW)).toEqual([{ label: "未达入库标准", tone: "red", title: "缺字段" }]);
    expect(signalsOf(item({
      id: "2", kind: "lesson", title: "x",
      meta: { lesson: lesson({ ready: true, completion: { state: "failed", active: false } }) },
    }), NOW)).toEqual([{ label: "执行失败", tone: "red" }]);
  });
});

describe("time sections and task grouping", () => {
  it("sorts by recency, groups multi-item tasks, and splits a task across days", () => {
    const items = [
      item({ id: "a1", kind: "review", task_id: "A", task_title: "任务 A", title: "任务 A", created_at: at(60) }),
      item({ id: "a2", kind: "mention", task_id: "A", task_title: "任务 A", title: "pm：消息", actor: "pm", created_at: at(120) }),
      item({ id: "a3", kind: "draft", task_id: "A", task_title: "任务 A", title: "工作流草案 — x", created_at: at(25 * 60) }),
      item({ id: "b1", kind: "delegation", task_id: "B", task_title: "任务 B", title: "委派待验收：任务 B", created_at: at(180) }),
      item({ id: "n1", kind: "proposal", title: "角色自改提案 — x", created_at: at(30) }),
      item({ id: "c1", kind: "runtime_proposal", title: "运行时提案 — x", created_at: at(3 * 24 * 60) }),
    ];
    const sections = groupInbox(items, NOW);
    expect(sections.map((s) => s.key)).toEqual(["today", "yesterday", "earlier"]);

    const today = sections[0];
    expect(today.count).toBe(4);
    expect(today.entries.map((e) => e.type)).toEqual(["row", "group", "row"]);
    // 组按组内最新 a1（60 分钟前）排在 b1（180 分钟前）之前；n1 最新，排第一。
    expect(today.entries[0].type === "row" && today.entries[0].item.id).toBe("n1");
    const group = today.entries[1];
    expect(group.type).toBe("group");
    if (group.type === "group") {
      expect(group.taskKey).toBe("A");
      expect(group.title).toBe("任务 A");
      expect(group.items.map((x) => x.id)).toEqual(["a1", "a2"]);
    }
    expect(today.entries[2].type === "row" && today.entries[2].item.id).toBe("b1");

    const yesterday = sections[1];
    expect(yesterday.entries).toHaveLength(1);
    expect(yesterday.entries[0].type).toBe("row");
    if (yesterday.entries[0].type === "row") {
      expect(yesterday.entries[0].item.id).toBe("a3");
    }

    const earlier = sections[2];
    expect(earlier.entries).toHaveLength(1);
    expect(earlier.entries[0].type === "row" && earlier.entries[0].item.id).toBe("c1");
  });

  it("keeps singleton tasks as plain rows with task context available", () => {
    const sections = groupInbox([
      item({ id: "d1", kind: "delegation", task_id: "T", task_title: "单条任务", title: "委派待验收：单条任务", created_at: at(10) }),
    ], NOW);
    const entry = sections[0].entries[0];
    expect(entry.type).toBe("row");
    if (entry.type === "row") {
      expect(taskLabelOf(entry.item)).toBe("单条任务");
    }
  });

  it("returns no sections for an empty inbox", () => {
    expect(groupInbox([], NOW)).toEqual([]);
  });
});
