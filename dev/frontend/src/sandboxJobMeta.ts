/** Canonical sandbox job tier/id/coordinate presentation (v1.8x #234). */

export interface SandboxJobMetaFields {
  id?: string | null;
  kind?: string | null;
  tier?: string | null;
  sandbox_tier?: string | null;
  poc_job_id?: string | null;
  workflow_id?: string | null;
  slice_id?: string | null;
  cycle_id?: string | null;
  loop_item_id?: string | null;
  run_id?: string | null;
  attempt_id?: string | null;
}

export interface SandboxJobCoordinate {
  key: string;
  label: string;
  value: string;
}

const COORDINATE_KEYS = [
  ["workflow_id", "workflow"],
  ["slice_id", "slice"],
  ["cycle_id", "cycle"],
  ["loop_item_id", "loop"],
  ["run_id", "run"],
  ["attempt_id", "attempt"],
] as const;

/** Prefer the canonical `sandbox_tier`; fall back to the legacy `tier`. */
export function sandboxJobTier(job: SandboxJobMetaFields): string {
  return job.sandbox_tier || job.tier || "standard";
}

/** Typed PoC job id; null for check jobs and untyped jobs. */
export function sandboxPocJobId(job: SandboxJobMetaFields): string | null {
  if (job.poc_job_id) return job.poc_job_id;
  return job.kind === "poc" ? job.id ?? null : null;
}

/** Only present coordinates, so Task-level jobs render no empty chips. */
export function sandboxJobCoordinates(
  job: SandboxJobMetaFields,
): SandboxJobCoordinate[] {
  const coords: SandboxJobCoordinate[] = [];
  for (const [key, label] of COORDINATE_KEYS) {
    const value = job[key];
    if (value) coords.push({ key, label, value });
  }
  return coords;
}
