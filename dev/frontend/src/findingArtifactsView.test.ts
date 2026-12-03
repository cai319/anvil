import { describe, expect, it } from "vitest";
import {
  formatArtifactSize, toFindingArtifactsView,
} from "./findingArtifactsView";

describe("toFindingArtifactsView", () => {
  const payload = {
    task_id: "T1",
    finding_id: "F1",
    count: 4,
    deliverable_count: 2,
    poc_artifact_count: 2,
    deliverables: [
      { id: "dlv_file", kind: "file", ref: "poc/repro.c", title: "复现程序",
        description: "崩溃输入", role: "reviewer", origin: "explicit", openable: true },
      { id: "dlv_url", kind: "url", ref: "https://example.com/advisory", title: "公告",
        origin: "auto" },
      { id: "dlv_note", kind: "note", ref: "note-1", title: "备注", openable: false },
    ],
    poc_jobs: [
      {
        id: "job_1", status: "succeeded", profile: "safe",
        created_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:05:00Z",
        artifacts: [
          { job_id: "job_1", rel_path: "out/crash.log", size_bytes: 128,
            sha256: "abc", removed_at: null, created_at: "2026-01-01T00:05:00Z" },
          { job_id: "job_1", rel_path: "out/core.bin", size_bytes: 4096,
            sha256: "def", removed_at: "2026-01-02T00:00:00Z" },
        ],
      },
      {
        id: "job_2", status: "failed", profile: "safe",
        artifacts: [
          { rel_path: "run/stderr.txt", size_bytes: 12 },
        ],
      },
      { id: "job_empty", status: "queued", artifacts: [] },
    ],
  };

  it("maps explicit deliverables and their links", () => {
    const view = toFindingArtifactsView(payload, "T1");
    expect(view.deliverables).toHaveLength(3);
    const [file, url, note] = view.deliverables;
    expect(file.fileHref).toBe("/api/v1/tasks/T1/deliverables/dlv_file/file");
    expect(file.url).toBeNull();
    expect(url.url).toBe("https://example.com/advisory");
    expect(url.fileHref).toBeNull();
    expect(note.fileHref).toBeNull();
    expect(note.url).toBeNull();
  });

  it("groups POC artifacts by job and marks removed entries", () => {
    const view = toFindingArtifactsView(payload, "T1");
    // 空产物作业不产生分组。
    expect(view.pocJobs.map((job) => job.id)).toEqual(["job_1", "job_2"]);
    const [first, second] = view.pocJobs;
    expect(first.status).toBe("succeeded");
    expect(first.finishedAt).toBe("2026-01-01T00:05:00Z");
    expect(first.artifacts).toHaveLength(2);
    expect(first.artifacts[0]).toMatchObject({
      jobId: "job_1", relPath: "out/crash.log", sizeBytes: 128, removed: false,
      removedAt: null,
    });
    expect(first.artifacts[1]).toMatchObject({
      relPath: "out/core.bin", removed: true,
      removedAt: "2026-01-02T00:00:00Z",
    });
    // 缺 job_id 时回退到所属作业。
    expect(second.artifacts[0].jobId).toBe("job_2");
  });

  it("counts deliverables plus artifacts", () => {
    const view = toFindingArtifactsView(payload, "T1");
    expect(view.count).toBe(6);
    expect(view.empty).toBe(false);
  });

  it("is empty for no artifacts or a null payload", () => {
    expect(toFindingArtifactsView(null)).toEqual({
      empty: true, count: 0, deliverables: [], pocJobs: [],
    });
    expect(toFindingArtifactsView({
      task_id: "T1", finding_id: "F1", deliverables: [], poc_jobs: [],
    })).toMatchObject({ empty: true, count: 0 });
  });

  it("drops unsafe URLs and malformed entries", () => {
    const view = toFindingArtifactsView({
      deliverables: [
        { id: "bad", kind: "url", ref: "javascript:alert(1)", title: "坏链接" },
        { id: "no-ref", kind: "file" },
        null,
      ],
      poc_jobs: [{ id: "j", artifacts: [{ size_bytes: 1 }, null] }],
    }, "T1");
    expect(view.deliverables).toHaveLength(1);
    expect(view.deliverables[0].url).toBeNull();
    expect(view.pocJobs).toHaveLength(0);
  });

  it("maps stable finding id and execution coordinates", () => {
    const view = toFindingArtifactsView({
      deliverables: [{
        id: "dlv_poc", deliverable_id: "dlv_poc", kind: "file", ref: "poc/repro.py",
        finding_id: "F1", workflow_id: "W1", slice_id: "S1", cycle_id: "C1",
        loop_item_id: "L1", run_id: "R1", origin: "explicit", openable: true,
      }],
    }, "T1");
    expect(view.deliverables[0]).toMatchObject({
      deliverableId: "dlv_poc",
      findingId: "F1",
      workflowId: "W1",
      sliceId: "S1",
      cycleId: "C1",
      loopItemId: "L1",
      runId: "R1",
    });
  });

  it("falls back deliverable_id to id and omits blank coordinates", () => {
    const view = toFindingArtifactsView({
      deliverables: [{ id: "dlv_legacy", kind: "file", ref: "poc/x.py" }],
    }, "T1");
    const item = view.deliverables[0];
    expect(item.deliverableId).toBe("dlv_legacy");
    expect(item.findingId).toBeNull();
    expect(item.sliceId).toBeNull();
  });

  it("formats artifact sizes", () => {
    expect(formatArtifactSize(128)).toBe("128B");
  });
});
