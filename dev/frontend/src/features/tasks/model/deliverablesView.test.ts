import { describe, expect, it } from "vitest";
import {
  deliverableCoordinateLabel, deliverableFileUrl, deliverableKindLabel,
  deliverableOriginLabel, isSafeDeliverablePreview, toDeliverablesView,
} from "./deliverablesView";

describe("toDeliverablesView", () => {
  const payload = {
    task_id: "T1",
    count: 4,
    items: [
      { id: "dlv_a", kind: "file", ref: "work/out.txt", title: "输出文件",
        description: "最终产物", source: "实现", role: "developer", openable: true },
      { id: "dlv_b", kind: "artifact", ref: "build/pkg.whl", title: "构建产物",
        source: "打包", openable: false },
      { id: "dlv_c", kind: "url", ref: "https://example.com/doc", title: "外部文档",
        source: "调研", openable: false },
      // 与服务端去重同键：视图模型也要吞掉重复。
      { id: "dlv_a2", kind: "file", ref: "work/out.txt", title: "重复" },
      // 缺 title 时回退到 ref。
      { id: "dlv_d", kind: "url", ref: "https://example.org/x", source: "" },
    ],
  };

  it("groups by kind in file/artifact/url order and dedupes by kind+ref", () => {
    const view = toDeliverablesView(payload, "T1");
    expect(view.count).toBe(4);
    expect(view.empty).toBe(false);
    expect(view.groups.map((g) => g.kind)).toEqual(["file", "artifact", "url"]);
    expect(view.groups[0].label).toBe("文件");
    expect(view.groups[0].items).toHaveLength(1);
    expect(view.items.map((i) => i.id)).toEqual(["dlv_a", "dlv_b", "dlv_c", "dlv_d"]);
  });

  it("exposes the semantic deliverable category", () => {
    const view = toDeliverablesView({
      task_id: "T1", count: 1, items: [{
        id: "dlv_s", kind: "artifact", ref: "work/game", title: "源码",
        deliverable_category: "source",
      }],
    }, "T1");
    expect(view.items[0].semanticCategory).toBe("source");
    expect(view.items[0].category).toBe("core");
  });

  it("exposes source, description and per-kind links", () => {
    const view = toDeliverablesView(payload, "T1");
    const file = view.groups[0].items[0];
    expect(file.title).toBe("输出文件");
    expect(file.description).toBe("最终产物");
    expect(file.source).toBe("实现");
    expect(file.url).toBeNull();
    expect(file.fileHref).toBe("/api/v1/tasks/T1/deliverables/dlv_a/file");

    const url = view.groups[2].items[0];
    expect(url.url).toBe("https://example.com/doc");
    expect(url.fileHref).toBeNull();

    const fallback = view.items[3];
    expect(fallback.title).toBe("https://example.org/x");
    expect(fallback.source).toBe("工作流证据");
  });

  it("does not make non-http(s) auto URLs clickable", () => {
    const view = toDeliverablesView({
      items: [{ id: "u", kind: "url", ref: "javascript:alert(1)", title: "坏链接" }],
    });
    expect(view.items[0].url).toBeNull();
    expect(view.items[0].ref).toBe("javascript:alert(1)");
  });

  it("blocks active content types from inline preview", () => {
    expect(isSafeDeliverablePreview("text/html")).toBe(false);
    expect(isSafeDeliverablePreview("image/svg+xml")).toBe(false);
    expect(isSafeDeliverablePreview("application/xhtml+xml")).toBe(false);
    expect(isSafeDeliverablePreview("application/pdf")).toBe(true);
    expect(isSafeDeliverablePreview("image/png")).toBe(true);
    expect(isSafeDeliverablePreview("text/plain")).toBe(true);
  });

  it("is empty for a task without deliverables", () => {
    expect(toDeliverablesView({ task_id: "T1", count: 0, items: [] }, "T1")).toEqual({
      count: 0, empty: true, items: [], groups: [],
      coreCount: 0, processCount: 0, processGroup: null,
    });
    expect(toDeliverablesView(null).empty).toBe(true);
  });

  it("keeps unknown kinds visible at the end", () => {
    const view = toDeliverablesView({
      items: [{ id: "x", kind: "note", ref: "n1", title: "备注" }],
    });
    expect(view.groups.map((g) => g.kind)).toEqual(["note"]);
    expect(deliverableKindLabel("note")).toBe("note");
  });

  it("builds encoded file endpoint urls", () => {
    expect(deliverableFileUrl("T 1", "a/b")).toBe(
      "/api/v1/tasks/T%201/deliverables/a%2Fb/file");
  });

  it("exposes stable deliverable id and execution coordinates", () => {
    const view = toDeliverablesView({
      items: [{
        id: "dlv_x", deliverable_id: "dlv_x", kind: "file", ref: "a.txt",
        workflow_id: "W1", slice_id: "S1", cycle_id: "C1",
        loop_item_id: "L1", run_id: "R1",
      }],
    }, "T1");
    const item = view.items[0];
    expect(item.deliverableId).toBe("dlv_x");
    expect(item.workflowId).toBe("W1");
    expect(item.sliceId).toBe("S1");
    expect(item.cycleId).toBe("C1");
    expect(item.loopItemId).toBe("L1");
    expect(item.runId).toBe("R1");
    expect(deliverableCoordinateLabel(item)).toBe("cycle C1 · loop L1 · slice S1");
  });

  it("falls back deliverable_id to id and omits blank coordinates", () => {
    const view = toDeliverablesView({
      items: [{ id: "dlv_legacy", kind: "file", ref: "legacy.txt",
        slice_id: "", cycle_id: null }],
    });
    const item = view.items[0];
    expect(item.deliverableId).toBe("dlv_legacy");
    expect(item.sliceId).toBeNull();
    expect(item.cycleId).toBeNull();
    expect(deliverableCoordinateLabel(item)).toBe("");
  });
});

describe("core / process categories", () => {
  const payload = {
    task_id: "T1",
    count: 4,
    core_count: 2,
    process_count: 2,
    items: [
      { id: "core_file", kind: "file", ref: "out/report.md", title: "报告",
        category: "core", origin: "explicit" },
      { id: "core_url", kind: "url", ref: "https://example.com/pr", title: "PR",
        category: "core", origin: "auto" },
      { id: "proc_file", kind: "file", ref: "work/log.txt", title: "日志",
        category: "process", origin: "auto" },
      { id: "proc_artifact", kind: "artifact", ref: "build/tmp.o", title: "中间产物",
        category: "process", origin: "auto" },
    ],
  };

  it("keeps only core items in groups and folds process into processGroup", () => {
    const view = toDeliverablesView(payload, "T1");
    expect(view.count).toBe(4);
    expect(view.coreCount).toBe(2);
    expect(view.processCount).toBe(2);
    expect(view.groups.map((g) => g.kind)).toEqual(["file", "url"]);
    expect(view.processGroup).not.toBeNull();
    expect(view.processGroup).toMatchObject({
      kind: "process", label: "过程文件",
    });
    expect(view.processGroup?.items.map((i) => i.id)).toEqual([
      "proc_file", "proc_artifact",
    ]);
    // items 仍是全部可见条目。
    expect(view.items).toHaveLength(4);
  });

  it("has no processGroup when everything is core", () => {
    const view = toDeliverablesView({
      items: [{ id: "a", kind: "file", ref: "a.txt", category: "core" }],
    });
    expect(view.processCount).toBe(0);
    expect(view.processGroup).toBeNull();
  });

  it("defaults a missing category to core", () => {
    const view = toDeliverablesView({
      items: [{ id: "legacy", kind: "file", ref: "legacy.txt" }],
    });
    expect(view.items[0].category).toBe("core");
    expect(view.coreCount).toBe(1);
    expect(view.processCount).toBe(0);
  });

  it("promotes a later core entry over an earlier process entry for the same key", () => {
    const view = toDeliverablesView({
      items: [
        { id: "proc", kind: "file", ref: "./work/x.txt", title: "过程",
          category: "process", origin: "auto" },
        { id: "core", kind: "file", ref: "work/x.txt", title: "核心",
          category: "core", origin: "auto" },
      ],
    });
    expect(view.items).toHaveLength(1);
    expect(view.items[0].id).toBe("core");
    expect(view.items[0].category).toBe("core");
    expect(view.coreCount).toBe(1);
    expect(view.processCount).toBe(0);
  });

  it("maps finding_id to findingId and hides finding-linked entries", () => {
    const view = toDeliverablesView({
      items: [
        { id: "task", kind: "file", ref: "out/a", finding_id: null },
        { id: "f1", kind: "file", ref: "poc/a", finding_id: "F1" },
      ],
    }, "T1");
    expect(view.items).toHaveLength(1);
    expect(view.items[0]).toMatchObject({ id: "task", findingId: null });
    expect(view.items.some((i) => i.findingId === "F1")).toBe(false);
  });
});

describe("explicit deliverables", () => {
  it("labels explicit and auto entries", () => {
    const view = toDeliverablesView({
      items: [
        { id: "a", kind: "file", ref: "work/a", title: "自动", origin: "auto" },
        { id: "b", kind: "file", ref: "work/b", title: "登记",
          origin: "explicit", created_by: "developer" },
      ],
    }, "T1");
    expect(view.items[0]).toMatchObject({ origin: "auto" });
    expect(view.items[1]).toMatchObject({ origin: "explicit" });
    expect(deliverableOriginLabel("explicit")).toBe("显式登记");
    expect(deliverableOriginLabel("auto")).toBe("自动聚合");
  });

  it("defaults missing origin to auto entries", () => {
    const view = toDeliverablesView({
      items: [{ id: "a", kind: "file", ref: "work/a", title: "历史条目" }],
    });
    expect(view.items[0]).toMatchObject({ origin: "auto" });
  });

  it("lets the explicit entry win when the same normalized key appears twice", () => {
    const view = toDeliverablesView({
      items: [
        { id: "auto", kind: "file", ref: "work/x.txt", title: "自动",
          origin: "auto" },
        { id: "exp", kind: "file", ref: "./work/x.txt", title: "登记",
          origin: "explicit" },
      ],
    });
    expect(view.items).toHaveLength(1);
    expect(view.items[0].id).toBe("exp");
    expect(view.items[0].title).toBe("登记");
  });
});
