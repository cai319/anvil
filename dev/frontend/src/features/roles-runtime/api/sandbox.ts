import { BASE, authFetch, json, req } from "../../../shared/api/http";
import { jobsApi } from "../../../shared/api/jobs";

interface SandboxCapabilities {
  backend: string;
  platform: string;
  write_scope: boolean;
  read_deny: boolean;
  resource_caps: boolean;
  process_tree: boolean;
  network_none: boolean;
  disposable_fs: boolean;
  mount_isolation: boolean;
  artifact_export: boolean;
  detail: string;
}

interface SandboxInstance {
  id: string;
  scope_kind: string;
  scope_id: string;
  role_slug: string | null;
  backend: string;
  tier: string;
  profile: string;
  capabilities_json: string;
  status: string;
  pid: number | null;
  native_handle: string | null;
  exit_reason: string | null;
  peak_json: string;
  workspace_path?: string | null;
  rss_limit_mib?: number | null;
  pids_limit?: number | null;
  disk_limit_mib?: number | null;
  created_at: string;
  updated_at: string;
  ended_at: string | null;
}

export interface RunSandbox {
  run_id: string;
  instance_id: string | null;
  instance: SandboxInstance | null;
  backend: string | null;
  profile: string | null;
  network: string;
  capabilities: Partial<SandboxCapabilities>;
  peak: { rss_mib?: number; pids?: number; disk_mib?: number; sampled_at?: string };
  exit_reason: string | null;
}

export interface SandboxStatus {
  mode: string;
  enabled: boolean;
  standard: { available: boolean; backend: string; capabilities: SandboxCapabilities };
  strict: {
    available: boolean;
    backend: string | null;
    substrate?: string;
    detail: string;
  };
  substrates: Record<string, boolean | string>;
  warnings: string[];
  runtime_capabilities?: {
    os: string;
    sandbox_backend: string;
    policy_digest: string;
    unavailable: string[];
    unchecked: string[];
    runtimes: {
      runtime_id: string;
      display_name: string;
      detected_version: string | null;
      key_matches: boolean;
      available: boolean;
      canary: {
        ok: boolean;
        skipped: boolean;
        detail: string | null;
        cli_version: string;
        checked_at: string;
      } | null;
    }[];
  };
  counts: Record<string, number>;
}

export interface SandboxSelfCheck {
  ok: boolean;
  checks: Record<string, unknown>;
  warnings: string[];
}

export const sandboxApi = {
  getRunSandbox: (id: string): Promise<RunSandbox> =>
    authFetch(`${BASE}/runs/${id}/sandbox`).then((r) => json<RunSandbox>(r)),
  getSandboxStatus: (): Promise<SandboxStatus> =>
    authFetch(`${BASE}/sandbox/status`).then((r) => json<SandboxStatus>(r)),
  runSandboxSelfCheck: (force = false): Promise<SandboxSelfCheck> =>
    req("POST", "/sandbox/self-check", { force, async: true })
      .then((r) => jobsApi.resolveAsyncResponse<SandboxSelfCheck>(r)),
  provisionSandbox: (consent = true): Promise<{
    ok: boolean; distro?: string; returncode?: number; log?: string;
  }> =>
    req("POST", "/sandbox/provision", { consent }).then((r) => json(r)),
};
