// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { HEADER_ONLY_RUN_LOG_HINT } from "../model/runLog";
import { RunLog } from "./RunLog";

afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

it("keeps console text intact and remembers the font independently of wrapping", () => {
  const store = new Map<string, string>();
  vi.stubGlobal("localStorage", { getItem: store.get.bind(store), setItem: store.set.bind(store) });
  const content = "# run T-1\r\n\tWindows 构建\n" + "很长的步骤".repeat(80);
  const { unmount } = render(<RunLog content={content} />);
  const output = screen.getByLabelText("输出日志");
  expect(output.style.fontSize).toBe("0.8125rem");
  fireEvent.change(screen.getByLabelText("日志字号"), { target: { value: "16" } });
  fireEvent.click(screen.getByLabelText("自动换行"));
  expect(output.style.whiteSpace).toBe("pre");
  expect(output.textContent).toBe(content);
  expect(screen.queryByText(HEADER_ONLY_RUN_LOG_HINT)).toBeNull();
  unmount();
  render(<RunLog content="# run T-2\r\n" />);
  expect(screen.getByLabelText("输出日志").style.fontSize).toBe("1rem");
  expect(screen.getByText(HEADER_ONLY_RUN_LOG_HINT)).toBeTruthy();
});
