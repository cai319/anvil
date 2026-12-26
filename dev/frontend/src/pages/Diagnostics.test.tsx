// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { callOperation } from "../shared/api/generatedClient";
import { Diagnostics } from "./Diagnostics";

vi.mock("../shared/api/generatedClient", () => ({ callOperation: vi.fn() }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

it("loads only metrics on open and groups results after an explicit query", async () => {
  const call = vi.mocked(callOperation);
  call.mockResolvedValueOnce({ captured_at: "2026-01-01T00:00:00Z", rss_mib: 38,
    scheduler: { enabled: false }, delivery_queue: {}, slo: { alerts: [] } } as never);
  render(<Diagnostics onAudit={() => {}} />);
  await screen.findByText("38 MiB");
  fireEvent.change(screen.getByLabelText("定位标识"), { target: { value: "T-1" } });
  expect(call).toHaveBeenCalledTimes(1);
  call.mockResolvedValueOnce({ level: "WARNING", capacity: 2000, archiving: true, dropped: 0,
    items: [1, 2].map((id) => ({ id, level: "ERROR" as const, source: "runtime" as const,
      event: "delivery_failed", at: "2026-01-01T00:00:00Z", context: { task_id: "T-1", run_id: "r" + id } })),
  });
  fireEvent.click(screen.getByText("查询记录"));
  fireEvent.click(await screen.findByText("消息投递失败"));
  expect(screen.getByText("× 2")).toBeTruthy();
  expect(screen.getByText("运行 r2").getAttribute("href")).toBe("/runs/r2");
  expect(call).toHaveBeenCalledTimes(2);
  expect(call.mock.calls[1][1]?.query).toMatchObject({ minimum: "WARNING", q: "T-1" });
});

it("shows a stalled phase even while the scheduler process is running", async () => {
  const call = vi.mocked(callOperation);
  const metrics = { rss_mib: 80, delivery_queue: {}, captured_at: "2026-01-01T00:00:00Z" };
  const scheduler = { enabled: true, running: true };
  call.mockResolvedValueOnce({ ...metrics, scheduler: {
    ...scheduler, stalled_phase: "recovery.pump_created", stall_seconds: 93.1,
  } } as never);
  render(<Diagnostics onAudit={() => {}} />);
  expect(await screen.findByText("推进停滞")).toBeTruthy();
  expect(screen.getByText(/recovery\.pump_created 已连续 93 秒无进展/)).toBeTruthy();
  expect(call).toHaveBeenCalledTimes(1);
  call.mockResolvedValueOnce({ ...metrics, scheduler } as never);
  fireEvent.click(screen.getByText("刷新快照"));
  expect(await screen.findByText("运行中")).toBeTruthy();
  expect(screen.queryByText(/无进展/)).toBeNull();
  expect(call).toHaveBeenCalledTimes(2);
});
