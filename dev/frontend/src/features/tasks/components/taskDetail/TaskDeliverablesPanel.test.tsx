// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../../../../app/api";
import { TaskDeliverablesPanel } from "./TaskDeliverablesPanel";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("keeps process files collapsed and routes stale state, browsing and archive actions to the selected item", async () => {
  vi.spyOn(api, "getDeliverableCompleteness").mockResolvedValue({
    task_id: "T1", declared: [], required: [], covered: {}, missing: [],
    stale: [{ ref: "log/", reason: "changed" }], complete: false,
  });
  vi.spyOn(api, "listDeliverableEntries").mockImplementation(async (_, id) => ({
    task_id: "T1", deliverable_id: id, root: "", count: 1, total_bytes: 1,
    truncated: false, entries: [{ path: id + ".txt", size: 1 }],
  }));
  const archive = vi.spyOn(api, "downloadDeliverableArchive").mockRejectedValue(new Error("offline"));
  const item = (id: string, category: "core" | "process") => ({
    id, category, kind: "artifact", ref: id + "/", title: id, description: "", source: "", openable: false,
  });
  render(<TaskDeliverablesPanel taskId="T1" loading={false} loadError={null} onRefresh={vi.fn()}
    deliverables={{ task_id: "T1", count: 2, by_kind: { artifact: 2 }, items: [item("pkg", "core"), item("log", "process")] }} />);
  expect(screen.queryByText("log")).toBeNull();
  const toggle = screen.getByRole("button", { name: /过程文件/ });
  toggle.focus();
  fireEvent.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("true");
  expect(document.activeElement).toBe(toggle);
  const row = (id: string) => within(screen.getByText(id).closest("li")!);
  expect(await row("log").findByText("已过期")).toBeTruthy();
  expect(row("pkg").queryByText("已过期")).toBeNull();
  for (const id of ["log", "pkg"]) {
    fireEvent.click(row(id).getByRole("button", { name: "浏览目录" }));
    expect(await row(id).findByText(id + ".txt")).toBeTruthy();
    fireEvent.click(row(id).getByRole("button", { name: "下载 zip" }));
    await waitFor(() => expect(archive).toHaveBeenLastCalledWith("T1", id));
  }
  fireEvent.click(toggle);
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByText("log")).toBeNull();
  expect(row("pkg").getByText("pkg.txt")).toBeTruthy();
});
