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
} from "./client";
import type { Channel, Participant } from "./channels";
import type { TaskListItem, TaskListPage } from "./tasks";
import type { Reminder } from "./reminders";
import type { Proposal, RuntimeProposal } from "./proposals";
import type { FeatureFlag, IssueTrackerSettings, IssueTrackerTestResult } from "./tooling";
import type { SystemMetrics } from "./governance";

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
      Required<Schemas["WorkflowStepSummaryOut"]>
    >();
    expectTypeOf<WorkflowSummary>().toEqualTypeOf<
      Required<Omit<Schemas["WorkflowSummaryOut"], "steps" | "status">> & {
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
});
