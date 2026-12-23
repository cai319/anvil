import { BASE, authFetch, json, req } from "./http";
import { jobsApi } from "./jobs";
import type { Schemas } from "./http";

/** 工具治理读模型由 OpenAPI 响应模型生成（ticket #172）。 */
export type IssueTrackerSettings = Schemas["IssueTrackerSettingsOut"];

export type IssueTrackerTestResult = Schemas["IssueTrackerTestOut"];

export type FeatureFlag = Schemas["FeatureFlagOut"];

type Skill = Schemas["SkillOut"];

type McpServer = Schemas["McpServerOut"];

export const toolingApi = {
  // skills / MCP / presets
  importSkillsBundle: (
    runtime: string, files: File[], paths: string[], overwrite: boolean,
  ): Promise<Schemas["ToolImportOut"]> => {
    const form = new FormData();
    files.forEach((file) => form.append("files", file, file.name));
    form.append("paths", JSON.stringify(paths));
    form.append("runtime", runtime);
    form.append("overwrite", String(overwrite));
    return authFetch(`${BASE}/tooling/import/skills`, { method: "POST", body: form })
      .then((r) => json(r));
  },
  importMcpBundle: (
    runtime: string, files: File[], paths: string[], overwrite: boolean,
  ): Promise<Schemas["ToolImportOut"]> => {
    const form = new FormData();
    files.forEach((file) => form.append("files", file, file.name));
    form.append("paths", JSON.stringify(paths));
    form.append("runtime", runtime);
    form.append("overwrite", String(overwrite));
    return authFetch(`${BASE}/tooling/import/mcp`, { method: "POST", body: form })
      .then((r) => json(r));
  },
  listSkills: (): Promise<Skill[]> => authFetch(`${BASE}/skills`).then((r) => json(r)),
  createSkill: (body: Record<string, unknown>): Promise<Skill> =>
    req("POST", "/skills", body).then((r) => json(r)),
  deleteSkill: (id: string): Promise<void> =>
    req("DELETE", `/skills/${id}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
  listMcpServers: (): Promise<McpServer[]> => authFetch(`${BASE}/mcp/servers`).then((r) => json(r)),
  createMcpServer: (body: Record<string, unknown>): Promise<McpServer> =>
    req("POST", "/mcp/servers", body).then((r) => json(r)),
  deleteMcpServer: (id: string): Promise<void> =>
    req("DELETE", `/mcp/servers/${id}`).then((r) => {
      if (!r.ok) throw new Error(`${r.status} ${r.statusText}`);
    }),
  testMcpServer: (id: string): Promise<Schemas["McpTestOut"]> =>
    req("POST", `/mcp/servers/${id}/test`, {}).then((r) => json(r)),
  listToolPresets: (): Promise<Record<string, { max_tool_tokens: number; allowlist: unknown[] }>> =>
    authFetch(`${BASE}/tools/presets`).then((r) => json(r)),
  listFeatureFlags: (opts?: { signal?: AbortSignal }): Promise<Schemas["FeatureFlagsOut"]> =>
    authFetch(`${BASE}/features`, { signal: opts?.signal }).then((r) => json(r)),
  setFeatureGroup: (keys: string[], value: boolean): Promise<Schemas["FeatureFlagsOut"]> =>
    req("PUT", "/features", { keys, value }).then((r) => json<Schemas["FeatureFlagsOut"]>(r)),
  setFeatureFlag: (key: string, value: boolean): Promise<FeatureFlag> =>
    req("PUT", `/features/${encodeURIComponent(key)}`, { value }).then((r) => json<FeatureFlag>(r)),
  resetFeatureFlag: (key: string): Promise<FeatureFlag> =>
    req("DELETE", `/features/${encodeURIComponent(key)}`).then((r) => json<FeatureFlag>(r)),
  getIssueTrackerSettings: (
    opts?: { signal?: AbortSignal },
  ): Promise<IssueTrackerSettings> =>
    authFetch(`${BASE}/tooling/issue-tracker`, { signal: opts?.signal })
      .then((r) => json<IssueTrackerSettings>(r)),
  saveIssueTrackerSettings: (
    serverUrl: string, fieldMaxChars?: number,
  ): Promise<IssueTrackerSettings> =>
    req("PUT", "/tooling/issue-tracker", {
      server_url: serverUrl,
      ...(fieldMaxChars !== undefined ? { field_max_chars: fieldMaxChars } : {}),
    }).then((r) => json<IssueTrackerSettings>(r)),
  testIssueTracker: (serverUrl?: string): Promise<IssueTrackerTestResult> =>
    req("POST", "/tooling/issue-tracker/test",
      serverUrl !== undefined ? { server_url: serverUrl, async: true } : { async: true })
      .then((r) => jobsApi.resolveAsyncResponse<IssueTrackerTestResult>(r)),
};
