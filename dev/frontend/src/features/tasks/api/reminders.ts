import { BASE, authFetch, json, req } from "../../../shared/api/http";
import type { Schemas } from "../../../shared/api/http";
import type { Run } from "../../roles-runtime/api/runs";

/** 提醒读模型由 OpenAPI 响应模型生成（ticket #172）。 */
export type Reminder = Schemas["ReminderOut"];

export const remindersApi = {
  // reminders
  listReminders: (roleSlug?: string): Promise<Reminder[]> =>
    authFetch(`${BASE}/reminders${roleSlug ? `?role_slug=${encodeURIComponent(roleSlug)}` : ""}`).then((r) => json(r)),
  addReminder: (body: Record<string, unknown>): Promise<Reminder> =>
    req("POST", "/reminders", body).then((r) => json(r)),
  deleteReminder: (id: string): Promise<void> =>
    req("DELETE", `/reminders/${id}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
  fireReminder: (id: string): Promise<Run> =>
    req("POST", `/reminders/${id}/fire-now`, {}).then((r) => json(r)),
};
