// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { AppearanceSettings, useAppearance } from "./AppearanceSettings";
import { RoleAvatar } from "./RoleAvatar";

function Settings() {
  const appearance = useAppearance();
  return <div data-mode={appearance.mode}><AppearanceSettings {...appearance} /></div>;
}

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("defaults to C, remembers the chosen style and follows other tabs", () => {
  const storage = new Map<string, string>();
  vi.stubGlobal("localStorage", { getItem: storage.get.bind(storage), setItem: storage.set.bind(storage) });
  const ui = render(<Settings />);
  expect(ui.container.querySelector("[data-mode=c]")).toBeTruthy();
  expect(screen.getByRole("button", { name: "显示风格" })).toBeTruthy();
  fireEvent.click(screen.getByLabelText("D · 混合工作台"));
  expect(storage.get("anvil.appearance")).toBe("d");
  ui.unmount();
  const next = render(<Settings />);
  expect(next.container.querySelector("[data-mode=d]")).toBeTruthy();
  act(() => { window.dispatchEvent(new StorageEvent("storage", { key: "anvil.appearance", newValue: "c" })); });
  expect(next.container.querySelector("[data-mode=c]")).toBeTruthy();
});

it("keeps the choice in memory if storage is unavailable", () => {
  const denied = () => { throw new Error("denied"); };
  vi.stubGlobal("localStorage", { getItem: denied, setItem: denied });
  const ui = render(<Settings />);
  fireEvent.click(screen.getByLabelText("D · 混合工作台"));
  expect(ui.container.querySelector("[data-mode=d]")).toBeTruthy();
  expect(screen.getByText(/仅当前标签页有效/)).toBeTruthy();
});

it("preserves status and accessible text when the image falls back to initials", () => {
  const ui = render(<RoleAvatar slug="dev" name="开发" label="开发 · 处理中" tone="orange" color="red" />);
  fireEvent.error(ui.container.querySelector("img")!);
  const avatar = screen.getByRole("img", { name: "开发 · 处理中" });
  expect(avatar.dataset.roleTone).toBe("orange");
  expect(avatar.textContent).toBe("开");
  expect(avatar.style.background).toBe("");
});
