import { describe, expect, it } from "vitest";
import {
  backgroundJobKindLabel,
  backgroundJobStatusLabel,
  backgroundJobTone,
  backgroundJobView,
} from "./backgroundJobView";
import { BACKGROUND_JOB_STATUSES } from "../../../generated/statusVocabulary";

describe("background job view model", () => {
  it("labels every generated status and maps tones", () => {
    expect(BACKGROUND_JOB_STATUSES).toEqual([
      "queued", "running", "succeeded", "failed", "timed_out", "canceled",
    ]);
    expect(backgroundJobStatusLabel("queued")).toBe("排队中");
    expect(backgroundJobStatusLabel("running")).toBe("进行中");
    expect(backgroundJobStatusLabel("succeeded")).toBe("已完成");
    expect(backgroundJobStatusLabel("failed")).toBe("失败");
    expect(backgroundJobStatusLabel("timed_out")).toBe("已超时");
    expect(backgroundJobStatusLabel("canceled")).toBe("已取消");
    expect(backgroundJobTone("queued")).toBe("info");
    expect(backgroundJobTone("running")).toBe("info");
    expect(backgroundJobTone("succeeded")).toBe("success");
    expect(backgroundJobTone("failed")).toBe("error");
    expect(backgroundJobTone("timed_out")).toBe("error");
    expect(backgroundJobTone("canceled")).toBe("warn");
  });

  it("surfaces task-delete cleanup progress and failed retryability", () => {
    const running = backgroundJobView({
      id: "j1", kind: "task.delete_cleanup", status: "running", attempts: 1,
    } as never);
    expect(running.label).toBe("后台清理");
    expect(running.detail).toContain("进行中");
    expect(running.terminal).toBe(false);
    expect(running.retryable).toBe(false);

    const failed = backgroundJobView({
      id: "j1", kind: "task.delete_cleanup", status: "failed",
      error: "simulated filesystem failure", retryable: true,
    } as never);
    expect(failed.detail).toBe("simulated filesystem failure");
    expect(failed.tone).toBe("error");
    expect(failed.terminal).toBe(true);
    expect(failed.retryable).toBe(true);

    const succeeded = backgroundJobView({
      id: "j1", kind: "task.delete_cleanup", status: "succeeded",
    } as never);
    expect(succeeded.detail).toBe("后台清理：已完成");
    expect(succeeded.tone).toBe("success");
    expect(backgroundJobKindLabel("unknown.kind")).toBe("后台作业");
  });
});
