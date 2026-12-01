import { BASE, authFetch, json, req } from "./http";

export interface Channel {
  id: string;
  name: string;
  repo: string | null;
  description: string | null;
  knowledge_repo: string | null;
  member_count: number;
  participant_count?: number;
  task_count: number;
  created_at: string;
}

export interface Participant {
  workspace_id: string;
  role_slug: string;
  joined_at: string;
}

export const channelsApi = {
  // channels (workspaces)
  listChannels: (): Promise<Channel[]> => authFetch(`${BASE}/workspaces`).then((r) => json<Channel[]>(r)),
  createChannel: (name: string, opts?: {
    repo?: string | null; description?: string | null; knowledge_repo?: string | null;
  }): Promise<Channel> =>
    req("POST", "/workspaces", { name, ...opts }).then((r) => json<Channel>(r)),
  updateChannel: (id: string, patch: {
    name?: string; repo?: string | null; description?: string | null;
    knowledge_repo?: string | null;
  }): Promise<Channel> =>
    req("PATCH", `/workspaces/${id}`, patch).then((r) => json<Channel>(r)),
  deleteChannel: (id: string): Promise<void> =>
    req("DELETE", `/workspaces/${id}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
  listParticipants: (wsId: string): Promise<Participant[]> =>
    authFetch(`${BASE}/workspaces/${wsId}/participants`).then((r) => json<Participant[]>(r)),
  addParticipant: (wsId: string, roleSlug: string): Promise<Participant[]> =>
    req("POST", `/workspaces/${wsId}/participants`, { role_slug: roleSlug }).then((r) => json<Participant[]>(r)),
  removeParticipant: (wsId: string, roleSlug: string): Promise<void> =>
    req("DELETE", `/workspaces/${wsId}/participants/${roleSlug}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
};
