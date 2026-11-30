import { describe, expect, it } from "vitest";
import { parseTaskTab } from "./taskTab";
import {
  deliverableFileUrl, deliverableKindLabel, deliverableOriginLabel,
  isSafeDeliverablePreview, toDeliverablesView,
} from "./deliverablesView";

describe("parseTaskTab", () => {
  it("accepts deliverables deep link", () => {
    expect(parseTaskTab("deliverables")).toBe("deliverables");
    expect(parseTaskTab("workflow")).toBe("workflow");
  });

  it("falls back to chat for missing or unknown tabs", () => {
    expect(parseTaskTab(null)).toBe("chat");
    expect(parseTaskTab(undefined)).toBe("chat");
    expect(parseTaskTab("bogus")).toBe("chat");
  });
});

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
});

describe("explicit deliverables", () => {
  it("marks explicit entries editable and auto entries read-only", () => {
    const view = toDeliverablesView({
      items: [
        { id: "a", kind: "file", ref: "work/a", title: "自动", origin: "auto" },
        { id: "b", kind: "file", ref: "work/b", title: "人工",
          origin: "explicit", created_by: "human" },
      ],
    }, "T1");
    expect(view.items[0]).toMatchObject({ origin: "auto", editable: false });
    expect(view.items[1]).toMatchObject({
      origin: "explicit", editable: true, createdBy: "human",
    });
    expect(deliverableOriginLabel("explicit")).toBe("人工登记");
    expect(deliverableOriginLabel("auto")).toBe("自动聚合");
  });

  it("defaults missing origin to read-only auto entries", () => {
    const view = toDeliverablesView({
      items: [{ id: "a", kind: "file", ref: "work/a", title: "历史条目" }],
    });
    expect(view.items[0]).toMatchObject({ origin: "auto", editable: false });
  });

  it("lets the explicit entry win when the same normalized key appears twice", () => {
    const view = toDeliverablesView({
      items: [
        { id: "auto", kind: "file", ref: "work/x.txt", title: "自动",
          origin: "auto" },
        { id: "exp", kind: "file", ref: "./work/x.txt", title: "人工",
          origin: "explicit" },
      ],
    });
    expect(view.items).toHaveLength(1);
    expect(view.items[0].id).toBe("exp");
    expect(view.items[0].title).toBe("人工");
    expect(view.items[0].editable).toBe(true);
  });
});
