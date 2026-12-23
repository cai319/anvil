// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { api } from "../../../../app/api";
import type { RoleVersion } from "../../api/roles";
import { RoleModelSelect } from "./RoleModelSelect";
import { EvolutionEffects } from "./EvolutionEffects";

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it("loads runtime-specific models and keeps an unlisted binding until explicitly changed", async () => {
  const list = vi.spyOn(api, "listRuntimeModels").mockResolvedValue(["local-new"]);
  const change = vi.fn();
  render(<RoleModelSelect runtime="codex-cli" value="local-old" onChange={change} />);
  await screen.findByRole("option", { name: "local-new" });
  expect(list.mock.calls[0][0]).toBe("codex-cli");
  const model = screen.getByRole("combobox", { name: "模型" }) as HTMLSelectElement;
  expect(model.value).toBe("local-old");
  fireEvent.change(model, { target: { value: "local-new" } });
  expect(change).toHaveBeenLastCalledWith("local-new");
  fireEvent.change(model, { target: { value: "" } });
  expect(change).toHaveBeenLastCalledWith("");
});

it("offers a manual choice when no local catalog is available", async () => {
  vi.spyOn(api, "listRuntimeModels").mockRejectedValue(new Error("unavailable"));
  const change = vi.fn();
  render(<RoleModelSelect runtime="gemini-cli" value="" onChange={change} />);
  await screen.findByText("暂无本地模型列表");
  fireEvent.change(screen.getByLabelText("模型"), { target: { value: ":custom" } });
  fireEvent.change(screen.getByLabelText("模型 ID"), { target: { value: "manual" } });
  expect(change).toHaveBeenCalledWith("manual");
});

it("reads history on demand without activating a version or mislabeling a missing sample", async () => {
  const read = vi.spyOn(api, "getVersionPerformance").mockResolvedValue({
    version: 2, tasks: 2, runs: 4, success_rate: 0.5,
    steps: { total: 4, approved: 0 }, rework_step_rate: 0.25, rework_rate: 2,
  });
  const apply = vi.spyOn(api, "switchRoleVersion");
  render(<EvolutionEffects slug="dev" active={3}
    versions={[{version: 2, created_at: "2026-12-01"} as RoleVersion]}
    latest={{ version: 3, tasks: 1, runs: 1, success_rate: 1 }} />);
  expect(read).not.toHaveBeenCalled();
  expect(screen.getByText("100%")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("查看版本效果"), { target: { value: "2" } });
  await screen.findByText("50%");
  expect(screen.getByText("25%")).toBeTruthy();
  expect(screen.queryByText("100%")).toBeNull();
  expect(apply).not.toHaveBeenCalled();
});
