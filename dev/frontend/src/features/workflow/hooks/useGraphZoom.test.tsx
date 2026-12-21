// @vitest-environment jsdom
import { act, cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { useGraphZoom } from "./useGraphZoom";

function Diagram() {
  const { wrapRef, scale, setZoom } = useGraphZoom(1000, 400, 1.5);
  return <div ref={wrapRef}>
    <output>{Math.round(scale * 100)}%</output>
    <button onClick={() => setZoom("fit")}>适应全图</button>
    <button onClick={() => setZoom(scale + 0.15)}>放大</button>
  </div>;
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("keeps long graphs readable until fit is selected and respects manual zoom on resize", () => {
  let resize: () => void;
  const disconnect = vi.fn();
  vi.stubGlobal("ResizeObserver", class {
    constructor(update: () => void) { resize = update; }
    observe() {}
    disconnect = disconnect;
  });
  const ui = render(<Diagram />);
  const panel = ui.container.firstElementChild!;
  let width = 408;
  Object.defineProperties(panel, {
    clientWidth: { get: () => width },
    clientHeight: { value: 500 },
  });
  act(() => resize());
  expect(ui.getByText("100%")).toBeTruthy();
  fireEvent.click(ui.getByText("适应全图"));
  expect(ui.getByText("40%")).toBeTruthy();
  width = 608;
  act(() => resize());
  expect(ui.getByText("60%")).toBeTruthy();
  fireEvent.click(ui.getByText("放大"));
  width = 808;
  act(() => resize());
  expect(ui.getByText("75%")).toBeTruthy();
  ui.unmount();
  expect(disconnect).toHaveBeenCalled();
});
