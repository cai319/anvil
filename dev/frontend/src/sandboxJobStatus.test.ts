import { describe, expect, it } from "vitest";

import {
  SANDBOX_JOB_STATUS_LABEL,
  sandboxJobStatusLabel,
} from "./sandboxJobStatus";

describe("sandbox job status mapping", () => {
  it("labels the canonical canceled status (single l)", () => {
    expect(SANDBOX_JOB_STATUS_LABEL.canceled).toBe("已取消");
    expect(sandboxJobStatusLabel("canceled")).toBe("已取消");
  });

  it("keeps the other lifecycle labels", () => {
    expect(sandboxJobStatusLabel("queued")).toBe("已排队");
    expect(sandboxJobStatusLabel("running")).toBe("运行中");
    expect(sandboxJobStatusLabel("succeeded")).toBe("成功");
    expect(sandboxJobStatusLabel("failed")).toBe("失败");
    expect(sandboxJobStatusLabel("rejected")).toBe("已驳回");
  });

  it("falls back to the raw status for unknown values", () => {
    expect(sandboxJobStatusLabel("mystery")).toBe("mystery");
  });
});
