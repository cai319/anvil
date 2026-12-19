import { json, req } from "../../../shared/api/http";
import type { Schemas } from "../../../shared/api/http";
import { callOperation } from "../../../shared/api/generatedClient";

/** 频道/参与者的读模型直接由 OpenAPI 响应模型生成（ticket #172）。 */
export type Channel = Schemas["ChannelOut"];

export type Participant = Schemas["ParticipantOut"];

export const channelsApi = {
  // channels (workspaces)
  listChannels: (): Promise<Channel[]> =>
    callOperation("list_workspaces_api_v1_workspaces_get"),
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
    callOperation("list_participants_api_v1_workspaces__ws_id__participants_get", {
      path: { ws_id: wsId },
    }),
  addParticipant: (wsId: string, roleSlug: string): Promise<Participant[]> =>
    req("POST", `/workspaces/${wsId}/participants`, { role_slug: roleSlug }).then((r) => json<Participant[]>(r)),
  removeParticipant: (wsId: string, roleSlug: string): Promise<void> =>
    req("DELETE", `/workspaces/${wsId}/participants/${roleSlug}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
};
