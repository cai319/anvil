import { describe, expectTypeOf, it } from "vitest";
import type { components } from "./schema";
import type {
  DecisionAuthority,
  RunStatus,
  TaskWeightResult,
  WorkflowStepStatus,
  WorkflowWeight,
} from "./client";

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

  it("WorkflowWeight is the generated workflow weight literal", () => {
    expectTypeOf<WorkflowWeight>().toEqualTypeOf<
      NonNullable<Schemas["WorkflowOut"]["weight"]>
    >();
    expectTypeOf<WorkflowWeight>().toEqualTypeOf<"light" | "standard" | "strict">();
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
    expectTypeOf<TaskWeightResult>().toEqualTypeOf<Required<Schemas["TaskWeightOut"]>>();
  });
});
