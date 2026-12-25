/** Recovery records predate the display message. Never show a fake run status. */
export function recoveryNotice(payload: Record<string, unknown>): string | undefined {
  if (typeof payload.recovered_run_id !== "string" || !payload.recovered_run_id) return;
  if (typeof payload.message === "string" && payload.message.trim()) return payload.message;
  const attempt = Number(payload.attempt);
  const ordinal = Number.isInteger(attempt) && attempt > 0 ? `第 ${attempt} 次` : "";
  const reason = payload.failure_class ? `（${payload.failure_class}）` : "";
  return `上次运行失败${reason}，已安排${ordinal}自动恢复。`;
}
