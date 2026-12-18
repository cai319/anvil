import { describe, expectTypeOf, it } from "vitest";
import type { components } from "./schema";
import type {
  DecisionAuthority,
  Run,
  RunStatus,
  RunSummary,
  TaskWeightResult,
  WorkflowStepStatus,
  WorkflowStatus,
  WorkflowSummary,
  WorkflowSummaryStep,
  WorkflowWeight,
} from "../app/api";
import type { Channel, Participant } from "../features/tasks/api/channels";
import type {
  TaskDecision,
  TaskDecisionQuestion,
  TaskListItem,
  TaskListPage,
} from "../features/tasks/api/tasks";
import type { InboxItem } from "../features/inbox/api/inbox";
import type { WorkflowSlices } from "../features/workflow/api/workflows";
import type { Reminder } from "../features/tasks/api/reminders";
import type { Proposal, RuntimeProposal } from "../features/roles-runtime/api/proposals";
import type { FeatureFlag, IssueTrackerSettings, IssueTrackerTestResult } from "../shared/api/tooling";
import type { SystemMetrics } from "../shared/api/governance";
import type {
  BlockedReason,
  CycleStatus,
  InboxKind,
  SliceStatus,
} from "../shared/domain/vocabulary";

type Schemas = components["schemas"];

/**
 * 这些断言把前端公开类型钉在生成的 OpenAPI schema 上：
 * 后端词表变化时，tsc 会在这里失败，而不是让手写 union 悄悄漂移。
 */
describe("API types derived from generated OpenAPI schema", () => {
  it("RunStatus is the generated RunStatus enum", () => {
    expectTypeOf<RunStatus>().toEqualTypeOf<Schemas["RunStatus"]>();
    expectTypeOf<RunStatus>().toEqualTypeOf<
      | "created"
      | "projecting"
      | "running"
      | "submitted"
      | "reviewing"
      | "suspended"
      | "completed"
      | "failed"
      | "abandoned"
    >();
  });

  it("Run list summaries and full run detail come from generated schemas", () => {
    expectTypeOf<RunSummary>().toEqualTypeOf<Required<Schemas["RunSummaryOut"]>>();
    expectTypeOf<Run>().toEqualTypeOf<Required<Schemas["RunOut"]>>();
    expectTypeOf<RunSummary["status"]>().toEqualTypeOf<RunStatus>();
  });

  it("task list page models come from the generated schema (#449)", () => {
    expectTypeOf<TaskListItem>().toEqualTypeOf<
      Required<Schemas["TaskListItemOut"]>
    >();
    expectTypeOf<TaskListPage["items"]>().toEqualTypeOf<TaskListItem[]>();
    expectTypeOf<TaskListPage["has_more"]>().toEqualTypeOf<boolean>();
    expectTypeOf<TaskListPage["next_cursor"]>().toEqualTypeOf<string | null>();
  });

  it("WorkflowWeight is the generated workflow weight literal", () => {
    expectTypeOf<WorkflowWeight>().toEqualTypeOf<
      NonNullable<Schemas["WorkflowOut"]["weight"]>
    >();
    expectTypeOf<WorkflowWeight>().toEqualTypeOf<"light" | "standard" | "strict">();
  });

  it("workflow summary types come from the generated contract without definition", () => {
    expectTypeOf<WorkflowSummaryStep>().toEqualTypeOf<
      Schemas["WorkflowStepSummaryOut"]
    >();
    expectTypeOf<WorkflowSummary>().toEqualTypeOf<
      Omit<Schemas["WorkflowSummaryOut"], "steps" | "status"> & {
        status: WorkflowStatus;
        steps: WorkflowSummaryStep[];
      }
    >();
    type HasDefinition = "definition" extends keyof WorkflowSummary ? true : false;
    expectTypeOf<HasDefinition>().toEqualTypeOf<false>();
    type HasStepInstructions = "instructions" extends keyof WorkflowSummaryStep ? true : false;
    expectTypeOf<HasStepInstructions>().toEqualTypeOf<false>();
  });

  it("DecisionAuthority is the generated authority literal including the empty override", () => {
    expectTypeOf<DecisionAuthority>().toEqualTypeOf<
      NonNullable<Schemas["WorkflowStepOut"]["decision_authority"]>
    >();
    expectTypeOf<DecisionAuthority>().toEqualTypeOf<"ai" | "human" | "joint" | "">();
  });

  it("WorkflowStepStatus is the generated step status enum", () => {
    expectTypeOf<WorkflowStepStatus>().toEqualTypeOf<Schemas["WorkflowStepStatus"]>();
    expectTypeOf<WorkflowStepStatus>().toEqualTypeOf<
      | "pending"
      | "running"
      | "submitted"
      | "approved"
      | "rejected"
      | "failed"
      | "skipped"
    >();
  });

  it("TaskWeightResult is derived from the weight endpoint response model", () => {
    expectTypeOf<TaskWeightResult>().toEqualTypeOf<Schemas["TaskWeightOut"]>();
  });

  // Ticket #172: these read models used to be hand-written interfaces (and in
  // some cases over-assertive Required<> wrappers). They are now the generated
  // response models themselves, so drift fails at compile time.
  it("channel/participant read models come from the generated schema", () => {
    expectTypeOf<Channel>().toEqualTypeOf<Schemas["ChannelOut"]>();
    expectTypeOf<Participant>().toEqualTypeOf<Schemas["ParticipantOut"]>();
  });

  it("reminder/proposal read models come from the generated schema", () => {
    expectTypeOf<Reminder>().toEqualTypeOf<Schemas["ReminderOut"]>();
    expectTypeOf<Proposal>().toEqualTypeOf<Schemas["ProposalOut"]>();
    expectTypeOf<RuntimeProposal>().toEqualTypeOf<Schemas["RuntimeProposalOut"]>();
  });

  it("tooling read models come from the generated schema", () => {
    expectTypeOf<IssueTrackerSettings>().toEqualTypeOf<
      Schemas["IssueTrackerSettingsOut"]
    >();
    expectTypeOf<IssueTrackerTestResult>().toEqualTypeOf<Schemas["IssueTrackerTestOut"]>();
    expectTypeOf<FeatureFlag>().toEqualTypeOf<Schemas["FeatureFlagOut"]>();
  });

  it("system metrics read model comes from the generated schema", () => {
    expectTypeOf<SystemMetrics>().toEqualTypeOf<Schemas["SystemMetricsOut"]>();
  });

  it("slice/cycle/readiness vocabularies derive from the generated schema and C4", () => {
    expectTypeOf<SliceStatus>().toEqualTypeOf<Schemas["WorkflowStepStatus"]>();
    expectTypeOf<SliceStatus>().toEqualTypeOf<WorkflowStepStatus>();
    expectTypeOf<WorkflowStepStatus>().toEqualTypeOf<
      Schemas["WorkflowStepOut"]["status"]
    >();
    expectTypeOf<CycleStatus>().toEqualTypeOf<"planned" | "published" | "rejected">();
    expectTypeOf<BlockedReason>().toEqualTypeOf<
      | "dependency"
      | "failed_dependency"
      | "lane_barrier"
      | "cycle_gate"
      | "retry_backoff"
      | "awaiting_human"
      | "role_busy"
      | "runtime_busy"
      | "budget"
    >();
  });

  it("slice read model and task decision derive from generated response types", () => {
    expectTypeOf<WorkflowSlices>().toEqualTypeOf<
      Omit<Schemas["WorkflowSlicesOut"], "loops" | "cycles" | "slices"> & {
        loops: Required<Schemas["WorkflowLoopOut"]>[];
        cycles: Required<Schemas["WorkflowCycleOut"]>[];
        slices: Required<Schemas["WorkflowSliceOut"]>[];
      }
    >();
    expectTypeOf<TaskDecision>().toEqualTypeOf<
      Omit<Schemas["DecisionRequestOut"], "questions"> & {
        questions: TaskDecisionQuestion[];
        loop_id?: string | null;
      }
    >();
    expectTypeOf<TaskDecision["state"]>().toEqualTypeOf<
      Schemas["DecisionRequestOut"]["state"]
    >();
    expectTypeOf<InboxItem["kind"]>().toEqualTypeOf<InboxKind>();
    expectTypeOf<Schemas["InboxItemOut"]["kind"]>().toEqualTypeOf<string>();
  });
});
