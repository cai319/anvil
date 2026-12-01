import { BASE, authFetch, json, req } from "./http";

export interface IssueTrackerSettings {
  server_url: string;
  configured: boolean;
  source_prefix: string;
  field_max_chars: number;
}

export interface IssueTrackerTestResult {
  ok: boolean;
  endpoint?: string;
  status?: number;
  latency_ms?: number;
  elapsed_ms?: number;
  error_type?: string;
  message?: string;
  body?: Record<string, unknown>;
}

export interface FeatureFlag {
  key: string;
  title: string;
  summary: string;
  description: string;
  category: "knowledge" | "context" | "workspace" | string;
  config_attr: string;
  value: boolean;
  default: boolean;
  overridden: boolean;
}

interface Skill {
  id: string;
  name: string;
  description: string | null;
  runtime: string | null;
  updated_at: string;
  content?: string;
}

interface McpServer {
  id: string;
  name: string;
  description?: string | null;
  transport: string;
  command: string | null;
  args: string[];
  env: Record<string, string>;
  url: string | null;
  tools: { name: string; description?: string }[];
  enabled: boolean;
  updated_at: string;
}

export const toolingApi = {
  // skills / MCP / presets
  importSkillsBundle: (
    runtime: string, files: File[], paths: string[], overwrite: boolean,
  ): Promise<{ runtime: string; imported: unknown[]; skipped: unknown[] }> => {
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
  ): Promise<{ runtime: string; imported: unknown[]; skipped: unknown[] }> => {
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
  testMcpServer: (id: string): Promise<{ ok: boolean | null; tools: { name: string; description?: string }[]; detail?: string }> =>
    req("POST", `/mcp/servers/${id}/test`, {}).then((r) => json(r)),
  listToolPresets: (): Promise<Record<string, { max_tool_tokens: number; allowlist: unknown[] }>> =>
    authFetch(`${BASE}/tools/presets`).then((r) => json(r)),
  listFeatureFlags: (): Promise<{ flags: FeatureFlag[] }> =>
    authFetch(`${BASE}/features`).then((r) => json(r)),
  setFeatureFlag: (key: string, value: boolean): Promise<FeatureFlag> =>
    req("PUT", `/features/${encodeURIComponent(key)}`, { value }).then((r) => json<FeatureFlag>(r)),
  resetFeatureFlag: (key: string): Promise<FeatureFlag> =>
    req("DELETE", `/features/${encodeURIComponent(key)}`).then((r) => json<FeatureFlag>(r)),
  getIssueTrackerSettings: (): Promise<IssueTrackerSettings> =>
    authFetch(`${BASE}/tooling/issue-tracker`).then((r) => json<IssueTrackerSettings>(r)),
  saveIssueTrackerSettings: (
    serverUrl: string, fieldMaxChars?: number,
  ): Promise<IssueTrackerSettings> =>
    req("PUT", "/tooling/issue-tracker", {
      server_url: serverUrl,
      ...(fieldMaxChars !== undefined ? { field_max_chars: fieldMaxChars } : {}),
    }).then((r) => json<IssueTrackerSettings>(r)),
  testIssueTracker: (serverUrl?: string): Promise<IssueTrackerTestResult> =>
    req("POST", "/tooling/issue-tracker/test",
      serverUrl !== undefined ? { server_url: serverUrl } : {})
      .then((r) => json<IssueTrackerTestResult>(r)),
};
