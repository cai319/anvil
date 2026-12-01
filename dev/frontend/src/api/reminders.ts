import { BASE, authFetch, json, req } from "./http";
import type { Run } from "./runs";

export interface Reminder {
  id: string;
  role_slug: string | null;
  kind: "cron" | "at" | "when";
  cron_expr: string | null;
  fire_at: string | null;
  when_condition: string | null;
  prompt: string | null;
  status: string;
  next_fire_at: string | null;
  created_at: string;
}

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
