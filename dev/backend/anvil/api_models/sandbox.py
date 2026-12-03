"""Sandbox job, status and capability response models."""
from __future__ import annotations

from pydantic import Field

from .base import ApiModel


class SandboxJobPhaseOut(ApiModel):
    job_id: str | None = None
    seq: int | None = None
    phase: str | None = None
    name: str | None = None
    cmd: str | None = None
    status: str | None = None
    exit_code: int | None = None
    signal: str | None = None
    timed_out: bool | None = None
    duration_ms: int | None = None
    started_at: str | None = None
    finished_at: str | None = None


class SandboxArtifactOut(ApiModel):
    job_id: str | None = None
    rel_path: str
    size_bytes: int | None = None
    sha256: str | None = None
    removed_at: str | None = None
    created_at: str | None = None


class SandboxJobOut(ApiModel):
    id: str
    kind: str = "poc"
    task_id: str | None = None
    finding_id: str | None = None
    role_slug: str | None = None
    created_by: str | None = None
    created_by_type: str | None = None
    tier: str | None = None
    sandbox_tier: str | None = None
    poc_job_id: str | None = None
    workflow_id: str | None = None
    slice_id: str | None = None
    cycle_id: str | None = None
    loop_item_id: str | None = None
    run_id: str | None = None
    attempt_id: str | None = None
    profile: str | None = None
    spec: dict | None = None
    spec_hash: str | None = None
    status: str | None = None
    approval_status: str | None = None
    approved_by: str | None = None
    approved_at: str | None = None
    approval_note: str | None = None
    backend: str | None = None
    sandbox_instance_id: str | None = None
    native_job_id: str | None = None
    timeout_seconds: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    exit_code: int | None = None
    signal: str | None = None
    failure_reason: str | None = None
    evidence: dict | None = None
    check_result: dict | None = None
    log_dir: str | None = None
    artifact_dir: str | None = None
    phases: list[SandboxJobPhaseOut] = Field(default_factory=list)
    artifacts: list[SandboxArtifactOut] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class JobLogOut(ApiModel):
    job_id: str
    exists: bool = False
    truncated: bool | None = None
    content: str = ""


class SandboxCapabilitiesOut(ApiModel):
    backend: str | None = None
    platform: str | None = None
    write_scope: bool | None = None
    read_deny: bool | None = None
    resource_caps: bool | None = None
    process_tree: bool | None = None
    network_none: bool | None = None
    disposable_fs: bool | None = None
    mount_isolation: bool | None = None
    artifact_export: bool | None = None
    detail: str | None = None


class SandboxStatusOut(ApiModel):
    mode: str | None = None
    enabled: bool | None = None
    standard: dict | None = None
    strict: dict | None = None
    substrates: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    runtime_capabilities: dict | None = None
    counts: dict[str, int] = Field(default_factory=dict)


class SandboxSelfCheckOut(ApiModel):
    ok: bool
    checks: dict = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class SandboxProvisionOut(ApiModel):
    ok: bool | None = None
    distro: str | None = None
    returncode: int | None = None
    log: str | None = None
