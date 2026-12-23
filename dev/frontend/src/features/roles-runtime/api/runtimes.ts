import { BASE, authFetch, json, req } from "../../../shared/api/http";
import type { Schemas } from "../../../shared/api/http";
import { callOperation } from "../../../shared/api/generatedClient";

export type Runtime = Schemas["RuntimeOut"];

export const runtimesApi = {
  // runtimes
  listRuntimes: (): Promise<Runtime[]> =>
    callOperation("list_runtimes_api_v1_runtimes_get"),
  listRuntimeModels: (rid: string, signal: AbortSignal) =>
    callOperation("list_runtime_models_api_v1_runtimes__rid__models_get", { path: { rid }, signal }),
  getRuntimeCompatibility: (): Promise<Schemas["RuntimeCompatibilityMatrixOut"]> =>
    authFetch(`${BASE}/runtimes/compatibility`).then((r) => json(r)),
  discoverRuntimes: (): Promise<Runtime[]> =>
    req("POST", "/runtimes/discover").then((r) => json<Runtime[]>(r)),
  getDefaultRuntime: (): Promise<{ id: string; runtime: Runtime | null }> =>
    authFetch(`${BASE}/runtimes/default`).then((r) => json(r)),
  setDefaultRuntime: (id: string): Promise<{ id: string; runtime: Runtime | null }> =>
    req("PUT", "/runtimes/default", { id }).then((r) => json(r)),
  getRuntimeDefinition: (id: string): Promise<{ id: string; yaml: string; source: string; builtin: boolean }> =>
    authFetch(`${BASE}/runtimes/${encodeURIComponent(id)}/definition`).then((r) => json(r)),
  putRuntimeDefinition: (id: string, yaml: string): Promise<Runtime> =>
    req("PUT", `/runtimes/${encodeURIComponent(id)}/definition`, { yaml }).then((r) => json(r)),
  checkRuntimeHealth: (id: string): Promise<{ ok: boolean | null; status: string; detail?: string; log?: string }> =>
    req("POST", `/runtimes/${id}/health`, {}).then((r) => json(r)),
  getRuntimeCatalog: (id: string): Promise<{
    runtime: string;
    skills: { name: string; description: string }[];
    mcp_servers: {
      name: string; description?: string; transport?: string;
      hint?: string; tool_count?: number;
    }[];
  }> => authFetch(`${BASE}/runtimes/${id}/catalog`).then((r) => json(r)),
};
