"""Pydantic schemas (SE v1.0 §3 / design §10)."""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from .api_models.workflow import (
    AutoRemediationOut, WorkflowBlockedPredecessorOut,
)
from .status_vocab import (
    CLAIM_STATUSES,
    FINDING_STATUSES,
    ROLE_RUNTIME_STATUSES,
    TASK_ROLE_STATES,
    WORKFLOW_STATUSES,
    RunStatus,
    TaskStatus,
    WorkflowStepStatus,
)
from .workflow_payload import normalize_workflow_payload
from .public_contract import (
    LEGACY_EXECUTION_INPUTS,
    legacy_execution_input_hint,
    strip_deprecated_cycle_fields,
)

# TaskStatus / RunStatus / WorkflowStepStatus 由 anvil.status_vocab 定义并在此
# 重新导出，保证旧导入路径 (`anvil.schemas.RunStatus`) 继续可用。


class RuntimeStatus(str, Enum):
    ready = "ready"
    unverified = "unverified"
    unhealthy = "unhealthy"
    missing = "missing"


# ---- Runtimes ------------------------------------------------------------


class RuntimeIn(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{1,63}$")
    display_name: str
    executable_path: str | None = None
    executable: str | None = None  # §2.6 手工注册用「executable」，扁平注册用「executable_path」
    detected_version: str | None = None
    status: RuntimeStatus = RuntimeStatus.unverified
    capabilities: dict[str, Any] = Field(default_factory=dict)
    # §2.6 手工定制扩展字段（可选）
    invocation: dict[str, Any] | None = None
    projection: dict[str, Any] | None = None
    discovery: dict[str, Any] | None = None
    version_range: str | None = None
    version_probe: dict[str, Any] | None = None
    health: dict[str, Any] | None = None


class RuntimeOut(BaseModel):
    id: str
    display_name: str
    executable_path: str
    detected_version: str | None = None
    status: RuntimeStatus
    capabilities: dict[str, Any] = Field(default_factory=dict)
    definition_hash: str | None = None
    last_probe_at: str | None = None
    last_probe_log: str | None = None
    enabled: bool = True


# ---- Roles ---------------------------------------------------------------


class RoleIn(BaseModel):
    slug: str
    display_name: str
    avatar_color: str | None = None
    avatar: str | None = None
    kind: str | None = None
    description: str | None = None
    capabilities: dict[str, Any] | None = None
    working_mode: str | None = None
    skill_description: str | None = None
    runtime: dict[str, Any] = Field(default_factory=dict)
    workspace: dict[str, Any] = Field(default_factory=dict)
    tools: dict[str, Any] = Field(default_factory=dict)
    concurrency: dict[str, Any] = Field(default_factory=dict)
    system_prompt: str | None = None
    responsibilities: list[str] = Field(default_factory=list)


class RoleOut(BaseModel):
    slug: str
    display_name: str
    avatar_color: str | None = None
    avatar: str | None = None
    home_path: str
    enabled: bool = True
    created_at: str
    updated_at: str
    definition: dict[str, Any] = Field(default_factory=dict)  # 角色画像（description/capabilities/system_prompt…）
    deleted: bool = False


class ToolsIn(BaseModel):
    preset: str | None = None
    allowlist: list[dict[str, Any]] | None = None
    max_tool_tokens: int | None = None


# ---- Tasks ---------------------------------------------------------------


class KnowledgeRepoIn(BaseModel):
    repo: str
    reason: str | None = None


class TaskIn(BaseModel):
    id: str | None = None
    title: str
    type: str | None = None
    priority: Any = None
    tags: list[str] = Field(default_factory=list)
    repo: str | None = None
    source_repo: str | None = None
    workspace_id: str | None = None
    base_branch: str | None = None
    scope_paths: list[str] = Field(default_factory=list)
    description: str | None = None
    acceptance: list[str] = Field(default_factory=list)
    assignee: str | None = None
    assignees: list[str] = Field(default_factory=list)
    # v1.8x canonical input; merged into task_assignees (assignees stays legacy).
    roster: list[str] | None = None
    plan_first: bool = False
    planner: str | None = None
    plan_seed: dict[str, Any] | None = None
    created_by: str | None = None
    parent_id: str | None = None
    parent_step_id: str | None = None
    artifact_step_id: str | None = None
    blocking_step_id: str | None = None
    reason: str | None = None
    due_at: str | None = None
    template: Literal["artifact-sync"] | None = None
    ttl: int | None = None
    depends_on: list[str] = Field(default_factory=list)
    knowledge_repos: list[str | KnowledgeRepoIn] | None = None
    issue_board_enabled: bool = False


class TaskPatch(BaseModel):
    title: str | None = None
    type: str | None = None
    priority: Any = None
    tags: list[str] | None = None
    status: TaskStatus | None = None
    repo: str | None = None
    source_repo: str | None = None
    base_branch: str | None = None
    scope_paths: list[str] | None = None
    description: str | None = None
    acceptance: list[str] | None = None
    assignee: str | None = None
    knowledge_repos: list[str | KnowledgeRepoIn] | None = None
    issue_board_enabled: bool | None = None


DeliverableKindLiteral = Literal["file", "url", "artifact", "note"]


class DeliverableIn(BaseModel):
    """显式登记交付件；ref 是路径或 URL，kind=url 时必须是 http(s)。"""

    kind: DeliverableKindLiteral = "file"
    title: str = Field(max_length=240)
    description: str = Field(default="", max_length=2000)
    ref: str = Field(max_length=2000)
    step_id: str | None = Field(default=None, max_length=120)
    finding_id: str | None = Field(default=None, max_length=120)
    deliverable_category: str | None = Field(default=None, max_length=40)

    @field_validator("title", "ref")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _url_scheme(self) -> "DeliverableIn":
        if self.kind == "url" and not self.ref.startswith(("http://", "https://")):
            raise ValueError("url deliverable requires an http(s) ref")
        return self


class DeliverablePatch(BaseModel):
    kind: DeliverableKindLiteral | None = None
    title: str | None = Field(default=None, max_length=240)
    description: str | None = Field(default=None, max_length=2000)
    ref: str | None = Field(default=None, max_length=2000)
    step_id: str | None = Field(default=None, max_length=120)
    finding_id: str | None = Field(default=None, max_length=120)
    deliverable_category: str | None = Field(default=None, max_length=40)

    @field_validator("title", "ref")
    @classmethod
    def _non_blank(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


class TaskWorkspaceOut(BaseModel):
    source_repo: str | None = None
    path: str | None = None
    kind: str | None = None
    status: str | None = None


class WorkspaceRefOut(BaseModel):
    id: str
    name: str
    repo: str | None = None


class TaskRoleClaimOut(BaseModel):
    role_slug: str
    status: Literal[*CLAIM_STATUSES]
    summary: str | None = None
    run_id: str | None = None
    claimed_at: str | None = None
    lease_expires_at: str | None = None
    submitted_at: str | None = None
    release_requested_at: str | None = None


class PlanSeedOut(BaseModel):
    template_id: str | None = None
    version: int | None = None
    name: str | None = None
    set_by: str | None = None
    set_at: str | None = None


class KnowledgeRepoBindingOut(BaseModel):
    repo: str
    source: str
    status: str
    confidence: float = 0.0
    score: float = 0.0
    matched_tags: list[str] = Field(default_factory=list)
    reason: str | None = None
    scope: str = "shared"
    repo_id: str | None = None
    path: str | None = None
    is_primary: bool = False
    created_at: str | None = None
    updated_at: str | None = None


class RunOut(BaseModel):
    id: str
    role_slug: str
    task_id: str | None = None
    status: RunStatus
    profile_snapshot: str | None = None
    worktree_path: str | None = None
    native_session_id: str | None = None
    sandbox_instance_id: str | None = None
    log_path: str | None = None
    prompt: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    step_id: str | None = None
    workflow_id: str | None = None
    timeout_seconds: int | None = None
    # #337: published snapshot the run executes (pinned at creation).
    role_snapshot_version: int | None = None
    role_snapshot_digest: str | None = None
    role_snapshot_status: str | None = None
    failure_class: str | None = None
    failure_message: str | None = None
    # #301: pointer to the run log tail that produced the failure class.
    failure_log_tail_ref: dict[str, Any] | None = None
    suspend_kind: str | None = None
    context_reset_count: int = 0
    context_rotation_count: int = 0
    cycle_key: str | None = None
    wake_note: str | None = None
    dispatch_id: str | None = None
    origin: str | None = None
    context_return_context_key: str | None = None
    context_return_run_id: str | None = None
    context_return_after_turn: int | None = None
    context_returned_at: str | None = None
    recovery_count: int = 0
    next_retry_at: str | None = None
    recovered_by: str | None = None
    recovery_of_run_id: str | None = None
    recovery_exhausted: int = 0
    # #491: API request correlation propagated into this Run and its log.
    request_id: str | None = None
    context_return_attempts: int = 0
    context_return_last_attempt_at: str | None = None
    context_return_armed_at: str | None = None


class RunSummaryOut(BaseModel):
    """Compact run-list projection (#447).

    List endpoints (including ``/runs?task_id=``) return this status/display
    subset; ``GET /runs/{rid}`` keeps the full :class:`RunOut` with ``prompt``,
    snapshots and runtime paths.
    """

    id: str
    role_slug: str
    task_id: str | None = None
    status: RunStatus
    started_at: str | None = None
    ended_at: str | None = None
    step_id: str | None = None
    workflow_id: str | None = None
    cycle_key: str | None = None
    origin: str | None = None
    dispatch_id: str | None = None
    timeout_seconds: int | None = None
    role_snapshot_version: int | None = None
    role_snapshot_digest: str | None = None
    role_snapshot_status: str | None = None
    failure_class: str | None = None
    failure_message: str | None = None
    failure_log_tail_ref: dict[str, Any] | None = None
    suspend_kind: str | None = None
    recovery_count: int = 0
    next_retry_at: str | None = None
    recovered_by: str | None = None
    recovery_of_run_id: str | None = None
    recovery_exhausted: int = 0


class VerificationCellOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    cell: str | None = None
    method: str | None = None
    verifier_role: str | None = None


class DecisionOptionOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = None
    label: str | None = None
    decision: str
    requires_note: bool | None = None


class ReviewEvidenceOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str | None = None
    kind: str | None = None
    ref: str | None = None
    label: str | None = None
    digest: str | None = None
    captured_at: str | None = None
    fresh: bool | None = None


class WorkflowDefinitionOut(BaseModel):
    """定义 JSON 的稳定子集；其余字段（slices/loop 等）原样透传。"""
    model_config = ConfigDict(extra="allow")

    feedback_rules: list[str] | None = None
    verification: list[VerificationCellOut] | None = None


class RevisionImpactOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    classification: str | None = None
    safe: bool | None = None
    summary: str | None = None
    affected_steps: list[str] | None = None


class PendingRevisionOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    draft_id: str
    impact: RevisionImpactOut | None = None
    created_by: str | None = None


class StepDelegationBlockOut(BaseModel):
    """父 step 卡片上的阻塞委派：谁在修哪个产物、阻塞哪个步骤（#37）。"""

    task_id: str
    title: str | None = None
    status: str | None = None
    assignee: str | None = None
    artifact_step_id: str | None = None
    artifact_step_title: str | None = None
    blocking_step_id: str | None = None
    lineage: str | None = None


class RemediationReadFields(BaseModel):
    """#506: automatic evidence/context remediation status, distinct from rework.

    Exposed on Slice/Cycle/Loop/Task read models; ``count`` is historical
    remediation rounds, ``round`` the current round, ``next_at`` the persisted
    backoff schedule, ``strategy`` the current escalation rung.
    """

    evidence_remediation_count: int = 0
    evidence_remediation_in_progress: bool = False
    evidence_remediation_paused: bool = False
    evidence_remediation_round: int = 0
    evidence_remediation_strategy: str | None = None
    evidence_remediation_next_at: str | None = None
    evidence_remediation_target_slice_ids: list[str] = Field(
        default_factory=list)
    context_remediation_count: int = 0
    context_remediation_in_progress: bool = False
    context_remediation_paused: bool = False
    context_remediation_round: int = 0
    context_remediation_strategy: str | None = None
    context_remediation_next_at: str | None = None
    context_remediation_target_slice_ids: list[str] = Field(
        default_factory=list)


class WorkflowStepOut(RemediationReadFields):
    workflow_id: str
    step_id: str
    title: str
    role_slug: str | None = None
    instructions: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    gate: bool = False
    reviewer: str | None = None
    # v1.8x canonical single-value step verifier; ``reviewer`` stays legacy.
    verifier_role: str | None = None
    contract: str | None = None
    failure_reason: str | None = None
    last_nudge_at: str | None = None
    nudge_count: int = 0
    recovery_count: int = 0
    next_retry_at: str | None = None
    kind: str = "task"
    on_reject: list[str] = Field(default_factory=list)
    max_rework: int = 0
    rework_count: int = 0
    feedback: str | None = None
    source_step_id: str | None = None
    stage: str | None = None
    # slice/cycle/loop 读模型（issue #25）：loop-mode 展开后的行坐标。
    # v1.8x #240：公开字段只使用 canonical loop_item_id / logical_step_id；
    # legacy 别名不再接受。
    cycle_key: str | None = None
    loop_item_id: str | None = None
    logical_step_id: str | None = None
    parent_slice_id: str | None = None
    slice_kind: Literal["plain", "loop_body", "loop_header"] = "plain"
    slice_index: int | None = None
    plan_json: str | None = None
    decision_authority: Literal["ai", "human", "joint", ""] | None = None
    risk_level: str | None = None
    reversible: bool = True
    escalate: list[str] = Field(default_factory=list)
    decision_question: str | None = None
    decision_options: list[DecisionOptionOut] = Field(default_factory=list)
    evidence: list[ReviewEvidenceOut] = Field(default_factory=list)
    evidence_required: bool = False
    # 交付契约：步骤声明的类别/入口/是否必需；提交时物化为交付件。
    deliverables: list[dict] = Field(default_factory=list)
    subagent_hint: bool | None = None
    packet_id: str | None = None
    submitted_at: str | None = None
    scope_paths: list[str] = Field(default_factory=list)
    slice_lock: dict | None = None
    slice_replan: dict | None = None
    # #33 设计步骤产物门禁：artifact spec 与最近一次共享分支校验结果。
    artifact: dict | None = None
    artifact_verification: dict | None = None
    # #469: derived readiness for pending Slices (never persisted).
    ready: bool = False
    blocked_reason: str | None = None
    blocked: dict | None = None
    # #37 可观测性：仍阻塞本 step 的委派（含 artifact 血缘）。
    blocked_by: list[StepDelegationBlockOut] = Field(default_factory=list)
    diff_stats: dict = Field(default_factory=dict)
    lease_id: str | None = None
    fence_token: int = 0
    status: WorkflowStepStatus
    run_id: str | None = None
    summary: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    updated_at: str
    lease_holder: str | None = None
    lease_expires_at: str | None = None
    lease_fence: int | None = None
    # WaitFacts (#433): per-step human wait fact owned by human_wait.
    waiting_for_human: bool = False
    waiting_reason: str | None = None
    waiting_since: str | None = None


class SliceCriteriaOut(BaseModel):
    """slice 首轮结构化 comment 里细化出的准则；缺失只提醒，不阻断提交。"""

    present: bool = False
    entry: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    invalid: bool = False
    warning: str | None = None


class WorkflowSliceOut(RemediationReadFields):
    """一个 slice（workflow_steps 行）；不含多个逻辑 step。"""

    step_id: str
    slice_id: str | None = None
    title: str | None = None
    role_slug: str | None = None
    cycle_key: str | None = None
    loop_item_id: str | None = None
    logical_step_id: str | None = None
    parent_slice_id: str | None = None
    slice_kind: Literal["plain", "loop_body", "loop_header"] = "plain"
    slice_index: int = 0
    status: str = "pending"
    run_id: str | None = None
    subagent_hint: bool = False
    context_key: str | None = None
    # 该 slice 当前 pending 的人工决策 id。
    pending_decision_id: str | None = None
    updated_at: str | None = None
    # T15：所属 cycle 的规格（含交付物/验收/阶段/阻塞）。
    cycle_spec: dict | None = None
    # #502：Split Plan 物化的 Slice Evidence Contract 执行投影与 hash。
    slice_evidence_contract: dict | None = None
    slice_evidence_contract_hash: str | None = None
    # T16：slice 自己细化后的入口/验收准则（缺失带非阻断 warning）。
    criteria: SliceCriteriaOut | None = None
    # WaitFacts (#433): per-slice human wait fact owned by human_wait.
    waiting_for_human: bool = False
    waiting_reason: str | None = None
    waiting_since: str | None = None
    # #469: derived readiness for pending Slices (Blocked(reason) oracle).
    ready: bool = False
    blocked_reason: str | None = None
    blocked: dict | None = None
    # #496: rework observability + monotonic history (never infer from feedback).
    rework_in_progress: bool = False
    rework_round: int = 0
    last_cause: str | None = None
    rework_count: int = 0
    feedback: str | None = None
    ever_done: bool = False
    # #497: failure/retry + Lane queue attention.
    failure_reason: str | None = None
    next_retry_at: str | None = None
    recovery_count: int = 0
    failure_state: Literal["failed", "retrying"] | None = None
    attention_kind: Literal["failed", "retrying", "lane_queued"] | None = None
    blocked_predecessor: WorkflowBlockedPredecessorOut | None = None


class WorkflowCycleOut(RemediationReadFields):
    cycle_key: str
    title: str | None = None
    loop_item_id: str | None = None
    status: str = "pending"
    slice_count: int = 0
    done_count: int = 0
    # #496: historical monotonic count + rework observability.
    ever_done_count: int = 0
    rework_in_progress_count: int = 0
    rework_round: int = 0
    rework_in_progress: bool = False
    pending_decision_count: int = 0
    # #497: attention (active/rework/failed/retrying/Lane queued) + readiness.
    active: bool = False
    attention: bool = False
    attention_kind: Literal[
        "failed", "retrying", "lane_queued", "rework", "active"
    ] | None = None
    attention_states: list[str] = Field(default_factory=list)
    failed: bool = False
    retrying: bool = False
    lane_queued: bool = False
    failed_slice_count: int = 0
    retrying_slice_count: int = 0
    lane_queued_slice_count: int = 0
    active_slice_count: int = 0
    ready_slice_count: int = 0
    ready: bool = False
    failed_slice_ids: list[str] = Field(default_factory=list)
    retrying_slice_ids: list[str] = Field(default_factory=list)
    lane_queued_slice_ids: list[str] = Field(default_factory=list)
    active_slice_ids: list[str] = Field(default_factory=list)
    next_retry_at: str | None = None
    blocked_predecessors: list[WorkflowBlockedPredecessorOut] = Field(
        default_factory=list)
    # 审批/读模型：cycle 交付物与验收（schema_version=2 必填）。
    delivers: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    # T15/T16：cycle 入口准则，与 slice 细化准则一起展示。
    entry: list[str] = Field(default_factory=list)
    # cycle 间阻塞关系（T14）：同 loop 内更早的 cycle key。
    blocked_by: list[str] = Field(default_factory=list)
    # refactor loop 的阶段：expand → migrate → contract（其他 kind 为 None）。
    phase: Literal["expand", "migrate", "contract"] | None = None


class WorkflowLoopOut(RemediationReadFields):
    loop_item_id: str
    title: str | None = None
    kind: Literal["delivery", "verification", "integration", "refactor"] | None = None
    parent_loop_item_id: str | None = None
    depth: int = 0
    status: str = "pending"
    cycles: list[str] = Field(default_factory=list)
    body: list[str] = Field(default_factory=list)
    concurrency: Literal["serial", "parallel"] = "serial"
    # 嵌套 loop：外层 loop 的计数覆盖整棵子树。
    slice_count: int = 0
    done_count: int = 0
    # #496: historical monotonic count + rework observability.
    ever_done_count: int = 0
    rework_in_progress_count: int = 0
    rework_round: int = 0
    pending_decision_count: int = 0
    # #497: all attention Cycles + scheduling facts derived from Lane/ready/DAG.
    attention_cycle_keys: list[str] = Field(default_factory=list)
    active_cycle_keys: list[str] = Field(default_factory=list)
    attention_cycle_count: int = 0
    active_cycle_count: int = 0
    failed_cycle_keys: list[str] = Field(default_factory=list)
    retrying_cycle_keys: list[str] = Field(default_factory=list)
    lane_queued_cycle_keys: list[str] = Field(default_factory=list)
    rework_cycle_keys: list[str] = Field(default_factory=list)
    running_cycle_keys: list[str] = Field(default_factory=list)
    ready_cycle_keys: list[str] = Field(default_factory=list)
    failed_cycle_count: int = 0
    retrying_cycle_count: int = 0
    lane_queued_cycle_count: int = 0
    rework_cycle_count: int = 0
    running_cycle_count: int = 0
    ready_cycle_count: int = 0
    ready_slice_count: int = 0
    parallel_capable: bool = False
    blocked_predecessors: list[WorkflowBlockedPredecessorOut] = Field(
        default_factory=list)


class WorkflowSlicesOut(RemediationReadFields):
    workflow_id: str
    task_id: str
    loops: list[WorkflowLoopOut] = Field(default_factory=list)
    cycles: list[WorkflowCycleOut] = Field(default_factory=list)
    slices: list[WorkflowSliceOut] = Field(default_factory=list)
    # Canonical progress computed once by the read model.
    done_count: int = 0
    ever_done_count: int = 0
    total_count: int = 0
    rework_in_progress_count: int = 0
    aggregate_status: str = "pending"
    # #497: all attention Cycles across the workflow.
    attention_cycle_keys: list[str] = Field(default_factory=list)
    active_cycle_keys: list[str] = Field(default_factory=list)
    attention_cycle_count: int = 0
    active_cycle_count: int = 0
    failed_cycle_count: int = 0
    retrying_cycle_count: int = 0
    lane_queued_cycle_count: int = 0
    rework_cycle_count: int = 0
    running_cycle_count: int = 0
    ready_cycle_count: int = 0
    parallel_capable: bool = False
    # WaitFacts (#433): workflow-level human wait fact.
    waiting_for_human: bool = False
    waiting_reason: str | None = None
    waiting_since: str | None = None


class WorkflowOut(RemediationReadFields):
    @model_validator(mode="before")
    @classmethod
    def _normalize_payload(cls, data):
        """兼容历史/Agent 写入的非标准形状；响应序列化不再因字段形状 500。"""
        if not isinstance(data, dict):
            return data
        # T46 contract：公开输出只留 cycle_key（含 definition 内的旧字段）。
        return strip_deprecated_cycle_fields(normalize_workflow_payload(data))

    id: str
    task_id: str
    status: Literal[*WORKFLOW_STATUSES]
    created_by: str | None = None
    created_at: str
    approved_at: str | None = None
    updated_at: str
    termination_reason: str | None = None
    terminated_at: str | None = None
    previous_workflow_id: str | None = None
    execution_no: int = 1
    weight: Literal["light", "standard", "strict"] | None = None
    weight_source: str | None = None
    weight_reason: str | None = None
    definition_hash: str | None = None
    finished_at: str | None = None
    template_id: str | None = None
    template_version: int | None = None
    definition: WorkflowDefinitionOut = Field(default_factory=WorkflowDefinitionOut)
    # #338/#339: creation-time role -> published snapshot map and its explicit
    # attribution state (`pinned` / `unpinned`).
    role_snapshot_map: dict[str, Any] | None = None
    role_snapshot_status: str | None = None
    steps: list[WorkflowStepOut] = Field(default_factory=list)
    # Canonical progress computed once from executable steps (loop headers are
    # aggregates, not work units).
    done_count: int = 0
    total_count: int = 0
    aggregate_status: str = "pending"
    dispatch: dict[str, Any] | None = None
    pending_revision: PendingRevisionOut | None = None
    # WaitFacts (#433): workflow-level human wait fact.
    waiting_for_human: bool = False
    waiting_reason: str | None = None
    waiting_since: str | None = None


class WorkflowRetryOut(WorkflowOut):
    """#509: workflow retry response plus structured auto-remediation state."""

    retried: bool = True
    auto_remediation: AutoRemediationOut | None = None


class WorkflowStepSummaryOut(RemediationReadFields):
    """Compact step row for workflow polling (#448); excludes heavy definition fields."""

    workflow_id: str
    step_id: str
    title: str
    role_slug: str | None = None
    status: WorkflowStepStatus
    kind: str = "task"
    gate: bool = False
    slice_kind: Literal["plain", "loop_body", "loop_header"] = "plain"
    cycle_key: str | None = None
    loop_item_id: str | None = None
    logical_step_id: str | None = None
    parent_slice_id: str | None = None
    source_step_id: str | None = None
    slice_index: int | None = None
    depends_on: list[str] = Field(default_factory=list)
    on_reject: list[str] = Field(default_factory=list)
    run_id: str | None = None
    subagent_hint: bool = False
    verifier_role: str | None = None
    reviewer: str | None = None
    recovery_count: int = 0
    next_retry_at: str | None = None
    failure_reason: str | None = None
    decision_authority: Literal["ai", "human", "joint", ""] | None = None
    risk_level: str | None = None
    updated_at: str = ""
    # WaitFacts (#433): per-step human wait fact owned by human_wait.
    waiting_for_human: bool = False
    waiting_reason: str | None = None
    waiting_since: str | None = None
    # #469: derived readiness for pending Slices (never persisted).
    ready: bool = False
    blocked_reason: str | None = None
    blocked: dict | None = None


class RunWaitOut(BaseModel):
    """Display only. held describes this attempt, not global role availability."""

    activity: Literal["idle", "reply", "delegation", "return", "subagent", "delivery", "output"]
    held: bool | None = None


class WorkflowSummaryOut(RemediationReadFields):
    """Workflow polling summary (#448): status, step summaries, progress, WaitFacts.

    Full definition, history, slices and execution read models stay on their
    dedicated on-demand endpoints.
    """

    id: str
    task_id: str
    status: Literal[*WORKFLOW_STATUSES]
    created_by: str | None = None
    created_at: str
    approved_at: str | None = None
    updated_at: str
    termination_reason: str | None = None
    terminated_at: str | None = None
    previous_workflow_id: str | None = None
    execution_no: int = 1
    weight: Literal["light", "standard", "strict"] | None = None
    weight_source: str | None = None
    weight_reason: str | None = None
    definition_hash: str | None = None
    finished_at: str | None = None
    template_id: str | None = None
    template_version: int | None = None
    run_waits: dict[str, RunWaitOut] = Field(default_factory=dict)
    steps: list[WorkflowStepSummaryOut] = Field(default_factory=list)
    done_count: int = 0
    total_count: int = 0
    aggregate_status: str = "pending"
    pending_revision: PendingRevisionOut | None = None
    waiting_for_human: bool = False
    waiting_reason: str | None = None
    waiting_since: str | None = None


class WorkflowMetricsStepsOut(BaseModel):
    total: int = 0
    done: int = 0
    running: int = 0
    submitted: int = 0
    failed: int = 0
    max_depth: int = 0
    parallel_roles: int = 0
    generated_slices: int = 0
    by_status: dict[str, int] = Field(default_factory=dict)


class WorkflowMetricsGatesOut(BaseModel):
    total: int = 0
    pending: int = 0


class WorkflowMetricsDecisionsOut(BaseModel):
    total: int = 0
    recorded: int = 0
    legacy: int = 0
    human: int = 0
    human_reviews: int = 0
    human_interventions: int = 0
    rejected: int = 0
    pending_human: int = 0
    rework_rate: float = 0.0


class WorkflowMetricsWaitingOut(BaseModel):
    human_seconds: float = 0.0
    pending_human_seconds: float = 0.0
    excluded_seconds: float = 0.0
    active_seconds: float = 0.0


class WorkflowMetricsEvidenceOut(BaseModel):
    packets: int = 0


class WorkflowMetricsTokensOut(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    total_tokens: int = 0
    records: int = 0
    task_input_tokens: int = 0
    task_output_tokens: int = 0
    task_cache_read_tokens: int = 0
    task_cache_creation_tokens: int = 0
    task_total_tokens: int = 0
    task_records: int = 0


class WorkflowMetricsStageSlotOut(BaseModel):
    decide_steps: int = 0
    runs: int = 0
    workflows: int = 0
    by_role: dict[str, int] = Field(default_factory=dict)


class WorkflowMetricsDelegationRequestsOut(BaseModel):
    pending: int = 0
    consumed: int = 0
    cancelled: int = 0


class WorkflowMetricsDelegationsOut(BaseModel):
    """委派/产物可观测性指标（#37）。"""

    total: int = 0
    post_approval_artifact_sync: int = 0
    create_blocked: int = 0
    requests: WorkflowMetricsDelegationRequestsOut = Field(
        default_factory=WorkflowMetricsDelegationRequestsOut)
    starvation_seconds: float = 0.0
    max_starvation_seconds: float = 0.0
    request_create_latency_seconds: float = 0.0
    avg_request_create_seconds: float = 0.0
    max_request_create_seconds: float = 0.0


class WorkflowMetricsOut(BaseModel):
    workflow_id: str
    task_id: str
    execution_no: int = 1
    status: str
    weight: str
    weight_source: str
    created_at: str | None = None
    finished_at: str | None = None
    duration_seconds: float = 0.0
    active_duration_seconds: float = 0.0
    steps: WorkflowMetricsStepsOut = Field(default_factory=WorkflowMetricsStepsOut)
    gates: WorkflowMetricsGatesOut = Field(default_factory=WorkflowMetricsGatesOut)
    decisions: WorkflowMetricsDecisionsOut = Field(
        default_factory=WorkflowMetricsDecisionsOut)
    waiting: WorkflowMetricsWaitingOut = Field(
        default_factory=WorkflowMetricsWaitingOut)
    evidence: WorkflowMetricsEvidenceOut = Field(
        default_factory=WorkflowMetricsEvidenceOut)
    delegations: WorkflowMetricsDelegationsOut = Field(
        default_factory=WorkflowMetricsDelegationsOut)
    stage_slot: WorkflowMetricsStageSlotOut = Field(
        default_factory=WorkflowMetricsStageSlotOut)
    tokens: WorkflowMetricsTokensOut = Field(default_factory=WorkflowMetricsTokensOut)


class WorkflowGraphNodeOut(BaseModel):
    step_id: str
    title: str
    role_slug: str = ""
    depends_on: list[str] = Field(default_factory=list)
    kind: str = "task"
    gate: bool = False
    decision_authority: str = ""
    status: str | None = None
    run_id: str | None = None
    cycle_key: str | None = None
    source_step_id: str | None = None
    rework_count: int = 0
    origin: str


class WorkflowGraphChangedOut(BaseModel):
    step_id: str
    field: str
    planned: Any = None
    actual: Any = None


class WorkflowGraphOut(BaseModel):
    mode: Literal["planned", "actual", "diff"]
    workflow_id: str
    nodes: list[WorkflowGraphNodeOut] = Field(default_factory=list)
    added: list[WorkflowGraphNodeOut] = Field(default_factory=list)
    missing: list[WorkflowGraphNodeOut] = Field(default_factory=list)
    changed: list[WorkflowGraphChangedOut] = Field(default_factory=list)


class WorkflowHistoryOut(BaseModel):
    # weight 已在 services.workflow.list_for_task 经单一入口归一化，此处不再重复。
    id: str
    task_id: str
    status: str
    created_by: str | None = None
    created_at: str
    updated_at: str
    termination_reason: str | None = None
    terminated_at: str | None = None
    previous_workflow_id: str | None = None
    execution_no: int = 1
    template_id: str | None = None
    template_version: int | None = None
    weight: Literal["light", "standard", "strict"] | None = None
    weight_source: str | None = None
    weight_reason: str | None = None
    definition_hash: str | None = None
    finished_at: str | None = None
    step_count: int = 0
    approved_count: int | None = None
    # 有步骤的 run 正 suspended 等待 human 回复（否则历史行只显示“执行中”）。
    waiting_human_count: int = 0
    metrics: WorkflowMetricsOut | None = None


class TaskWeightOut(BaseModel):
    """任务级流程强度覆盖（POST/DELETE /tasks/{tid}/workflow-weight）。

    Every key is emitted by ``services.weights.set_task_weight`` (nullable
    values stay ``null``), so the response shape is fixed and the frontend can
    use the generated type directly instead of wrapping it in ``Required<>``.
    """

    task_id: str
    weight: Literal["light", "standard", "strict"] | None
    requires_restart: bool
    running_workflow_id: str | None
    running_execution_no: int | None
    running_weight: Literal["light", "standard", "strict"] | None


class RequestedWeightOut(BaseModel):
    """Requested weight (task authority); ``None`` when the task made no request."""

    weight: Literal["light", "standard", "strict"] | None = None
    source: str | None = None
    reason: str | None = None


class EffectiveWeightOut(BaseModel):
    """Effective weight (workflow execution authority)."""

    weight: Literal["light", "standard", "strict"] | None = None
    source: str | None = None
    reason: str | None = None
    workflow_id: str
    execution_no: int = 1


class WeightAuthoritiesOut(BaseModel):
    """``GET /tasks/{tid}/workflow-weight``: one authority per field."""

    task_id: str
    requested: RequestedWeightOut = Field(default_factory=RequestedWeightOut)
    effective: EffectiveWeightOut | None = None
    running_workflow_id: str | None = None
    running_execution_no: int | None = None
    running_weight: Literal["light", "standard", "strict"] | None = None


class TaskOut(RemediationReadFields):
    id: str
    title: str
    type: str | None = None
    status: TaskStatus
    # Derived, display-only wait state (#287). Additive fields: ``status`` keeps
    # its existing values and semantics; the lobby/header use these to show
    # 「待人工确认」 while the task is still ``in_progress``.
    awaiting_human: bool = False
    awaiting_human_reason: str | None = None
    priority: Any = None
    tags: list[str] = Field(default_factory=list)
    repo: str | None = None
    source_repo: str | None = None
    knowledge_mode: str | None = None
    task_workspace: TaskWorkspaceOut | None = None
    workspace_id: str | None = None
    workspace: WorkspaceRefOut | None = None
    base_branch: str | None = None
    scope_paths: list[str] = Field(default_factory=list)
    description: str | None = None
    acceptance: list[str] = Field(default_factory=list)
    assignee: str | None = None
    assignees: list[str] = Field(default_factory=list)
    # v1.8x canonical: roster is the task_assignees set; assignee(s) stay legacy.
    roster: list[str] = Field(default_factory=list)
    plan_first: bool = False
    planner: str | None = None
    plan_seed: PlanSeedOut | None = None
    workflow_weight: str | None = None
    workflow_weight_source: str | None = None
    workflow_weight_reason: str | None = None
    # Requested weight aliases (task authority); effective lives on the workflow.
    requested_weight: str | None = None
    requested_weight_source: str | None = None
    requested_weight_reason: str | None = None
    clarification_status: str = "none"
    # True while Cindy/planner has an active planning run or a pending draft;
    # the lobby must not offer the now-meaningless "start planning" action.
    planning_active: bool = False
    intent_brief: dict | None = None
    intent_brief_version: int = 0
    clarification_round: int = 0
    clarification_confirmed_at: str | None = None
    clarification_basis_hash: str | None = None
    role_claims: list[TaskRoleClaimOut] = Field(default_factory=list)
    lease_expires_at: str | None = None
    claimed_at: str | None = None
    created_by: str | None = None
    parent_id: str | None = None
    parent_step_id: str | None = None
    artifact_step_id: str | None = None
    blocking_step_id: str | None = None
    reason: str | None = None
    source_task_id: str | None = None
    source_cycle_key: str | None = None
    source_step_id: str | None = None
    source_workflow_id: str | None = None
    requested_by: str | None = None
    dispatch_status: str | None = None
    dispatch_reason: str | None = None
    dispatch_reason_json: Any = None
    due_at: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    knowledge_repos: list[KnowledgeRepoBindingOut] = Field(default_factory=list)
    knowledge_binding_locked: bool = False
    knowledge_binding_state: str | None = None
    issue_board_enabled: bool = False
    reviewer_roles: list[str] = Field(default_factory=list)
    # v1.8x canonical set view of the board reviewer rows; reviewer_roles stays legacy.
    board_reviewer_roles: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str
    archived_at: str | None = None


class TaskListItemOut(RemediationReadFields):
    """Compact task projection for paginated lobby/window lists (#449).

    Omits heavy detail fields (description, intent brief, scope/acceptance,
    knowledge repos, plan seed) while keeping everything task cards need for
    status, waiting-human, roster/claims and workflow summaries.
    """

    id: str
    title: str
    type: str | None = None
    status: TaskStatus
    awaiting_human: bool = False
    awaiting_human_reason: str | None = None
    priority: Any = None
    tags: list[str] = Field(default_factory=list)
    repo: str | None = None
    workspace_id: str | None = None
    workspace: WorkspaceRefOut | None = None
    assignee: str | None = None
    assignees: list[str] = Field(default_factory=list)
    roster: list[str] = Field(default_factory=list)
    planner: str | None = None
    workflow_weight: str | None = None
    workflow_weight_source: str | None = None
    workflow_weight_reason: str | None = None
    requested_weight: str | None = None
    requested_weight_source: str | None = None
    requested_weight_reason: str | None = None
    clarification_status: str = "none"
    planning_active: bool = False
    role_claims: list[TaskRoleClaimOut] = Field(default_factory=list)
    lease_expires_at: str | None = None
    claimed_at: str | None = None
    parent_id: str | None = None
    parent_step_id: str | None = None
    source_task_id: str | None = None
    source_cycle_key: str | None = None
    source_step_id: str | None = None
    source_workflow_id: str | None = None
    dispatch_status: str | None = None
    due_at: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    issue_board_enabled: bool = False
    created_at: str
    updated_at: str
    archived_at: str | None = None


class TaskListPageOut(BaseModel):
    """Cursor-paginated compact task list (#449)."""

    items: list[TaskListItemOut] = Field(default_factory=list)
    next_cursor: str | None = None
    has_more: bool = False
    total: int = 0


FindingStatusLiteral = Literal[*FINDING_STATUSES]


class FindingOut(BaseModel):
    id: str
    # v1.8x #232: stable identity is ``id``; ``finding_id`` is the canonical
    # API alias (spec Appendix A / registry #70). Artifacts link by this id.
    finding_id: str | None = None
    task_id: str
    author_role: str
    workflow_id: str | None = None
    step_id: str | None = None
    # Execution coordinates; ``slice_id`` supersedes ``step_id`` for new reads.
    slice_id: str | None = None
    cycle_id: str | None = None
    loop_item_id: str | None = None
    run_id: str | None = None
    title: str
    risk_type: str
    severity: str
    module: str
    function_name: str
    file_path: str
    line_numbers: str
    preconditions: str
    reasoning_chain: str
    risk_description: str
    attack_path: str
    trigger_point: str
    poc_status: str
    poc: str
    verification: dict | None = None
    fix_priority: str
    fix_suggestion: str
    confidence: int = 0
    # H2: resolved evidence entries attached through the evidence seam.
    evidence: list[dict] = Field(default_factory=list)
    status: FindingStatusLiteral
    decided_by: str | None = None
    decided_at: str | None = None
    decision_note: str | None = None
    version: int = 1
    created_at: str
    updated_at: str
    submitted_at: str | None = None
    external_id: str | int | None = None
    external_source: str | None = None
    external_submitted_at: str | None = None


class FindingBoardOut(BaseModel):
    task_id: str
    status: Literal["in_progress", "completed"]
    summary: str | None = None
    created_at: str
    completed_by: str | None = None
    completed_at: str | None = None
    reopened_by: str | None = None
    reopened_at: str | None = None
    updated_at: str


class FindingSummaryOut(BaseModel):
    task_id: str
    task_status: str
    board: FindingBoardOut
    reviewers: list[str] = Field(default_factory=list)
    # v1.8x canonical set view; ``reviewers`` stays legacy.
    board_reviewer_roles: list[str] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    severity_counts: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    all_total: int = 0
    pending: int = 0
    # H6/5B: only gating pending findings block final review.
    gating_pending: int = 0
    pending_gating: int = 0
    gating_pending_by_status: dict[str, int] = Field(default_factory=dict)
    gating_pending_ids: list[str] = Field(default_factory=list)
    can_complete: bool = False
    all_decided: bool = False
    empty: bool = False
    has_reviewers: bool = False
    auto_passed: bool = False
    human_can_complete: bool = False
    review_ready: bool = False
    final_summary: str = ""
    items: list[FindingOut] | None = None


class FindingFieldSpecOut(BaseModel):
    key: str
    label: str
    required: bool | None = None
    max: int | None = None
    enum: dict[str, str] | None = None
    enum_labels: dict[str, str] | None = None
    int_: bool | None = Field(default=None, alias="int")


class FindingSchemaOut(BaseModel):
    fields: list[FindingFieldSpecOut] = Field(default_factory=list)
    risk_types: dict[str, str] = Field(default_factory=dict)
    severities: dict[str, str] = Field(default_factory=dict)
    fix_priorities: dict[str, str] = Field(default_factory=dict)
    poc_statuses: dict[str, str] = Field(default_factory=dict)
    statuses: list[str] = Field(default_factory=list)
    required: list[str] = Field(default_factory=list)


KnowledgeKindLiteral = Literal[
    "convention", "workflow", "role_requirement", "decision", "insight",
    "task_finding", "personal_lesson"]
KnowledgeAuthorityLiteral = Literal["normative", "reference"]
KnowledgeStatusLiteral = Literal[
    "draft", "proposed", "approved", "rejected", "deprecated", "expired"]
TaskKnowledgeStatusLiteral = Literal["active", "proposed", "archived"]


class QualityDimensionsOut(BaseModel):
    evidence: int = 0
    scenario: int = 0
    effect: int = 0
    readability: int = 0


class QualityReportOut(BaseModel):
    score: int = 0
    grade: str = "D"
    blocking: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    dimensions: QualityDimensionsOut = Field(default_factory=QualityDimensionsOut)
    readable: bool = False
    checked_at: str | None = None
    gate_version: int = 1
    legacy: bool = False
    resolved_fields: dict[str, Any] = Field(default_factory=dict)
    llm: dict[str, Any] | None = None


class TaskKnowledgeOut(BaseModel):
    id: str
    task_id: str
    task_title: str | None = None
    task_status: str | None = None
    workspace_id: str | None = None
    workspace_name: str | None = None
    task_archived_at: str | None = None
    hit_count: int = 0
    last_hit_at: str | None = None
    parent_task_id: str | None = None
    source_subtask_id: str | None = None
    origin: Literal["task", "subtask"]
    kind: KnowledgeKindLiteral
    title: str
    tldr: str
    body_md: str
    fields: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    source_role: str | None = None
    status: TaskKnowledgeStatusLiteral
    completeness: float = 0.0
    quality: QualityReportOut | None = None
    legacy: bool = False
    repo_id: str | None = None
    repo_key: str | None = None
    path: str | None = None
    source_event: str | None = None
    version: int = 1
    content_hash: str | None = None
    review_at: str | None = None
    quality_score: int | None = None
    quality_checked_at: str | None = None
    created_at: str
    updated_at: str


class WorkspaceKnowledgeOut(BaseModel):
    id: str
    workspace_id: str
    workspace_name: str | None = None
    repo: str | None = None
    repo_id: str | None = None
    kind: KnowledgeKindLiteral
    authority: KnowledgeAuthorityLiteral
    title: str
    tldr: str
    body_md: str
    fields: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    source_task_id: str | None = None
    source_subtask_id: str | None = None
    source_knowledge: list[Any] = Field(default_factory=list)
    owner: str | None = None
    related: list[str] = Field(default_factory=list)
    supersedes_id: str | None = None
    content_hash: str | None = None
    status: KnowledgeStatusLiteral
    version: int = 1
    origin: Literal["human", "agent", "system"]
    created_by: str | None = None
    created_at: str
    updated_at: str
    approved_at: str | None = None
    approved_by: str | None = None
    expires_at: str | None = None
    review_at: str | None = None
    conflicts: list[str] = Field(default_factory=list)
    completeness: float = 0.0
    quality: QualityReportOut | None = None
    legacy: bool = False
    hit_count: int = 0
    last_hit_at: str | None = None
    is_expired: bool = False
    freshness: float = 0.0
    template_version: int | None = None
    quality_score: int | None = None
    quality_checked_at: str | None = None


class WorkspaceKnowledgePageOut(BaseModel):
    items: list[WorkspaceKnowledgeOut] = Field(default_factory=list)
    total: int = 0
    limit: int = 0
    offset: int = 0
    has_more: bool = False


class TaskKnowledgePageOut(BaseModel):
    items: list[TaskKnowledgeOut] = Field(default_factory=list)
    total: int = 0
    limit: int = 0
    offset: int = 0
    has_more: bool = False


class SubagentRecordOut(BaseModel):
    id: str
    run_id: str
    role_slug: str
    task_id: str | None = None
    tool_use_id: str
    tool_name: str | None = None
    description: str | None = None
    prompt_summary: str | None = None
    status: str
    started_at: str
    ended_at: str | None = None
    result_summary: str | None = None
    context_available: int = 0
    updated_at: str | None = None
    subagent_type: str | None = None
    proc_generation: int | None = None
    native_session_id: str | None = None
    parent_tool_use_id: str | None = None
    cycle_key: str | None = None
    step_id: str | None = None
    interrupt_reason: str | None = None


class ContextManifestBlockOut(BaseModel):
    name: str | None = None
    layer: str | None = None
    kind: str | None = None
    scope: str | None = None
    tags: list[str] = Field(default_factory=list)
    score: float | None = None
    chars: int = 0
    injected: bool = False
    reason: str | None = None
    # CIC 块引用可能是知识 id（字符串）或活动 id（整数）。
    source_ids: list[str | int] = Field(default_factory=list)
    priority: int | None = None
    order: int | None = None
    # v1.8x context_packet: 必选/来源/版本/digest/裁剪。
    required: bool | None = None
    source: str | None = None
    version: str | None = None
    digest: str | None = None
    truncated: bool | None = None
    delivery: str | None = None


class ContextManifestOut(BaseModel):
    id: int
    # Public manifest/explain document version (v1.8x #231).
    manifest_schema_version: int = 2
    run_id: str | None = None
    role_slug: str
    task_id: str | None = None
    cycle_key: str | None = None
    kind: str
    stage: str | None = None
    budget_chars: int = 0
    total_chars: int = 0
    blocks: list[ContextManifestBlockOut] = Field(default_factory=list)
    omitted: list[ContextManifestBlockOut] = Field(default_factory=list)
    created_at: str
    # v1.8x #221 full Context Address + delivery/session/recovery metadata.
    workflow_id: str | None = None
    loop_item_id: str | None = None
    cycle_id: str | None = None
    slice_id: str | None = None
    logical_step_id: str | None = None
    attempt_id: str | None = None
    address_type: str | None = None
    requested_session_mode: str | None = None
    actual_session_mode: str | None = None
    recovery_point_verified: bool = False
    recovery_location: str | None = None
    candidate_version_id: str | None = None
    overrun_chars: int = 0
    missing_required: list[str] = Field(default_factory=list)
    delivery_status: str | None = None
    context_packet: dict = Field(default_factory=dict)


class TimelineEventOut(BaseModel):
    """Task timeline row; ``tasks._timeline_row`` always emits every key."""

    key: str
    ts: str
    kind: str
    role: str | None
    task_id: str | None
    run_id: str | None
    seq: int | None
    workflow_id: str | None
    step_id: str | None
    cycle_key: str | None
    execution_no: int | None
    # Additive thread read model (ticket 05): replies expose their root thread
    # and immediate parent; unrelated rows stay null.
    thread_id: str | None = None
    reply_to: str | None = None
    payload: dict[str, Any]


class TimelinePageOut(BaseModel):
    """Cursor-paginated task timeline (#447).

    ``items`` is chronological (oldest -> newest within the page). The default
    page is the latest slice; ``next_cursor`` walks towards older history when
    ``has_more`` is true.
    """

    items: list[TimelineEventOut]
    replacements: list[TimelineEventOut] = Field(
        default_factory=list,
        description="Updated mentions on incremental pages only. Replace loaded "
                    "rows by key without changing pagination.")
    next_cursor: str | None = None
    has_more: bool = False


class DecisionRequestOut(BaseModel):
    """Slice 级人工决策请求；questions 为空表示通用回复卡。"""

    id: str
    task_id: str
    workflow_id: str
    execution_no: int = 1
    slice_id: str
    role_slug: str | None = None
    slice_title: str | None = None
    parent_slice_id: str | None = None
    cycle_key: str | None = None
    loop_item_id: str | None = None
    run_id: str | None = None
    questions: list[dict[str, Any]] = Field(default_factory=list)
    state: Literal["pending", "answered", "superseded", "cancelled"] = "pending"
    answer: Any = None
    answered_by: str | None = None
    created_at: str
    answered_at: str | None = None
    superseded_by: str | None = None


class LeaseRecordOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    resource_type: Literal["step", "slice", "path", "task"]
    resource_key: str
    holder_type: str
    holder: str | None = None
    run_id: str | None = None
    fence: int = 0
    status: Literal["active", "released", "expired"]
    acquired_at: str
    renewed_at: str | None = None
    expires_at: str | None = None
    meta_json: str | None = None


class TaskLeaseStepOut(BaseModel):
    workflow_id: str
    step_id: str
    status: str
    lease_id: str | None = None
    fence_token: int = 0
    holder: str | None = None
    expires_at: str | None = None
    lease_status: str | None = None


class TaskLeasesOut(BaseModel):
    paths: list[LeaseRecordOut] = Field(default_factory=list)
    steps: list[TaskLeaseStepOut] = Field(default_factory=list)


class RoleTaskContextOut(BaseModel):
    context_key: str | None = None
    task_id: str | None = None
    cycle_key: str | None = None
    slice_title: str | None = None
    task_title: str
    task_status: str | None = None
    has_session: bool = False
    session_id: str | None = None
    context_tokens: int = 0
    last_active_at: str | None = None
    status: str = "idle"
    cwd: str | None = None
    workspace_path: str | None = None


class RoleQueueItemOut(BaseModel):
    run_id: str | None = None
    task_id: str | None = None
    cycle_key: str | None = None


class RoleQueueTaskOut(BaseModel):
    id: str
    title: str
    status: str | None = None
    count: int = 0
    ahead_count: int = 0


class RoleQueueContextOut(BaseModel):
    task_id: str | None = None
    cycle_key: str | None = None
    count: int = 0
    ahead_count: int = 0


class RoleActiveSubagentOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    tool_use_id: str
    tool_name: str | None = None
    subagent_type: str | None = None
    description: str | None = None
    prompt_summary: str | None = None
    status: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    result_summary: str | None = None
    context_available: int = 0


class ModelPoolWindowOut(BaseModel):
    model: str
    context_window: int = 0
    fits: bool = False


class TaskRefOut(BaseModel):
    id: str
    title: str
    status: str | None = None


class RoleRuntimeStatusOut(BaseModel):
    role_slug: str
    alive: bool = False
    status: Literal[*ROLE_RUNTIME_STATUSES] = "dead"
    busy_since: str | None = None
    pid: int | None = None
    session_id: str | None = None
    current_task_id: str | None = None
    current_run_id: str | None = None
    current_step_id: str | None = None
    current_cycle_key: str | None = None
    context_task_id: str | None = None
    context_cycle_key: str | None = None
    context_key: str | None = None
    switching: bool = False
    queue_len: int = 0
    queue: list[RoleQueueItemOut] = Field(default_factory=list)
    queue_tasks: list[RoleQueueTaskOut] = Field(default_factory=list)
    queue_contexts: list[RoleQueueContextOut] = Field(default_factory=list)
    queue_global_count: int = 0
    active_subagents: list[RoleActiveSubagentOut] = Field(default_factory=list)
    # #454 process memory governance/observability (human-only; redacted for
    # agent tokens to null while context/queue/subagent self-reads stay).
    rss_bytes: int | None = None
    rss_mib: float | None = None
    rss_peak_bytes: int | None = None
    rss_budget_mib: int | None = None
    consecutive_turns: int | None = None
    total_turns: int | None = None
    max_consecutive_turns: int | None = None
    recycle_count: int | None = None
    last_recycle_reason: str | None = None
    last_recycle_at: str | None = None
    last_recycle_turns: int | None = None
    last_recycle_rss_bytes: int | None = None
    context_tokens: int = 0
    model_id: str | None = None
    served_model_id: str | None = None
    model_pool: list[str] = Field(default_factory=list)
    context_window_floor: int | None = None
    active_context_window: int = 0
    context_window: int = 0
    context_fit: bool = True
    context_safe_fit: bool = True
    model_pool_windows: list[ModelPoolWindowOut] = Field(default_factory=list)
    cic_threshold_tokens: int = 0
    hard_limit_tokens: int = 0
    hint_tokens: int = 0
    payload_chars: int = 0
    payload_limit_chars: int = 0
    current_task: TaskRefOut | None = None
    current_run_status: str | None = None
    current_run_failure_class: str | None = None
    busy_scope: Literal["task", "global"] | None = None
    contexts: list[RoleTaskContextOut] = Field(default_factory=list)


class DelegationCloseoutIn(BaseModel):
    """发布者收口委派（withdraw / accept-covered）的可选原因，写入审计。"""

    reason: str | None = None


class DelegationRequestIn(BaseModel):
    """结构化委派请求：不创建 tasks 行，只唤醒父 step 角色。"""
    parent_step_id: str
    assignee: str
    artifact_step_id: str | None = None
    blocking_step_id: str | None = None
    scope_paths: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    title: str | None = None
    description: str | None = None
    reason: str | None = None
    ttl: int | None = None
    template: Literal["artifact-sync"] | None = None


class DelegationRequestOut(BaseModel):
    id: str
    task_id: str
    workflow_id: str | None = None
    parent_step_id: str
    assignee: str
    artifact_step_id: str | None = None
    blocking_step_id: str | None = None
    artifact_step_title: str | None = None
    blocking_step_title: str | None = None
    lineage: str | None = None
    scope_paths: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    title: str | None = None
    description: str | None = None
    reason: str | None = None
    ttl_seconds: int | None = None
    due_at: str | None = None
    requested_by: str | None = None
    status: str = "pending"
    created_task_id: str | None = None
    consumed_at: str | None = None
    consumed_by: str | None = None
    created_at: str
    updated_at: str


class DelegationOut(BaseModel):
    """委派工单：声明前端/CLI 使用的稳定字段；其余 task 列透传。"""
    model_config = ConfigDict(extra="allow")

    id: str
    title: str
    type: str | None = None
    status: TaskStatus
    parent_id: str | None = None
    parent_step_id: str | None = None
    step_title: str | None = None
    artifact_step_id: str | None = None
    blocking_step_id: str | None = None
    artifact_step_title: str | None = None
    blocking_step_title: str | None = None
    lineage: str | None = None
    reason: str | None = None
    created_by: str | None = None
    assignee: str | None = None
    assignees: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    scope_paths: list[str] = Field(default_factory=list)
    description: str | None = None
    due_at: str | None = None
    run_id: str | None = None
    run_status: str | None = None
    run_failure_class: str | None = None
    run_failure_message: str | None = None
    run_suspend_kind: str | None = None
    submitted_summary: str | None = None
    created_at: str
    updated_at: str


class TaskDispatchOut(BaseModel):
    """派遣记录：声明展示/操作所需字段；请求哈希等内部列透传。"""
    model_config = ConfigDict(extra="allow")

    id: str
    source_task_id: str
    source_workflow_id: str | None = None
    source_step_id: str | None = None
    source_cycle_key: str | None = None
    requester_run_id: str | None = None
    requested_by: str | None = None
    target_task_id: str
    target_role: str | None = None
    target_title: str | None = None
    target_status: str | None = None
    return_context_key: str | None = None
    return_run_id: str | None = None
    return_step_id: str | None = None
    reason_code: str
    reason_json: str = "{}"
    status: Literal[
        "open", "return_ready", "returning", "returned", "no_return", "cancelled"]
    attempts: int = 0
    returned_at: str | None = None
    created_at: str
    updated_at: str


class TaskRoleStateOut(BaseModel):
    """Derived per-role task state; ``derive_task_role_state`` emits every key."""

    role_slug: str
    state: Literal[*TASK_ROLE_STATES]
    queued: int
    working_here: bool
    busy_elsewhere: bool
    busy_other_cycle: bool = False
    working_cycle_key: str | None = None
    current_cycle_key: str | None = None
    working_step_id: str | None = None


class TaskRoleStatesOut(BaseModel):
    task_id: str
    roles: list[TaskRoleStateOut] = Field(default_factory=list)


class TaskRoleStatesBatchOut(BaseModel):
    tasks: dict[str, list[TaskRoleStateOut]] = Field(default_factory=dict)


class TaskChildrenCountsOut(BaseModel):
    total: int = 0
    delegation: int = 0
    dispatch: int = 0


class TaskChildOut(BaseModel):
    relation_type: Literal["delegation", "dispatch"]
    relation_id: str | None = None
    task_id: str
    title: str | None = None
    status: TaskStatus | None = None
    type: str | None = None
    assignee: str | None = None
    assignees: list[str] = Field(default_factory=list)
    created_by: str | None = None
    parent_step_id: str | None = None
    step_title: str | None = None
    artifact_step_id: str | None = None
    blocking_step_id: str | None = None
    artifact_step_title: str | None = None
    blocking_step_title: str | None = None
    lineage: str | None = None
    reason: str | None = None
    due_at: str | None = None
    acceptance: list[str] = Field(default_factory=list)
    scope_paths: list[str] = Field(default_factory=list)
    description: str | None = None
    submitted_summary: str | None = None
    run_id: str | None = None
    run_status: str | None = None
    run_failure_class: str | None = None
    run_failure_message: str | None = None
    run_suspend_kind: str | None = None
    blocking: bool = False
    dispatch_status: str | None = None
    return_pending: bool = False
    return_context_key: str | None = None
    returned_at: str | None = None
    blocked_reason: str | None = None
    blocked_since: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)


class TaskChildrenOut(BaseModel):
    items: list[TaskChildOut] = Field(default_factory=list)
    counts: TaskChildrenCountsOut = Field(default_factory=TaskChildrenCountsOut)


class ClaimIn(BaseModel):
    paths: list[str] | None = None
    # #306: claim work class. Absent -> execution (derived where a safe signal
    # exists). closeout/verification can use the reserved capacity slot.
    work_class: Literal["execution", "closeout", "verification"] | None = None


class SubmitIn(BaseModel):
    summary: str | None = None
    branch: str | None = None
    changed_paths: list[str] | None = None
    force_terminate_workflow: bool = False


class ReviewIn(BaseModel):
    approve: bool
    feedback: str | None = None
    # H9: structured rework contract for a final-review rejection.
    rework_targets: list[str] | None = None
    acceptance_criteria: list[str] | None = None
    # v1.87.7: explicit physical workflow slice/step target for rejection
    # feedback routing (defaults to the latest workflow's last analysis slice).
    target_slice_id: str | None = Field(default=None, max_length=120)
    target_step_id: str | None = Field(default=None, max_length=120)


class FindingIn(BaseModel):
    """问题板 finding。draft 可部分填写；submit 时由服务层校验完整性。"""
    title: str = ""
    risk_type: str = ""
    severity: str = ""
    module: str = ""
    function_name: str = ""
    file_path: str = ""
    line_numbers: str = ""
    preconditions: str = ""
    reasoning_chain: str = ""
    risk_description: str = ""
    attack_path: str = ""
    trigger_point: str = ""
    poc_status: str = ""
    poc: str = ""
    fix_priority: str = ""
    fix_suggestion: str = ""
    confidence: int = 0
    # H2: optional evidence refs; resolved through services.evidence.
    evidence: list[str | dict] | None = None
    evidence_autofill: bool = False
    workflow_id: str | None = None
    step_id: str | None = None
    # v1.8x #232 execution coordinates; slice_id supersedes step_id.
    slice_id: str | None = None
    cycle_id: str | None = None
    loop_item_id: str | None = None
    run_id: str | None = None


class FindingPatch(BaseModel):
    title: str | None = None
    risk_type: str | None = None
    severity: str | None = None
    module: str | None = None
    function_name: str | None = None
    file_path: str | None = None
    line_numbers: str | None = None
    preconditions: str | None = None
    reasoning_chain: str | None = None
    risk_description: str | None = None
    attack_path: str | None = None
    trigger_point: str | None = None
    poc_status: str | None = None
    poc: str | None = None
    fix_priority: str | None = None
    fix_suggestion: str | None = None
    confidence: int | None = None
    # H2: attaching evidence is additive; omitting it preserves existing refs.
    evidence: list[str | dict] | None = None
    evidence_autofill: bool = False
    workflow_id: str | None = None
    step_id: str | None = None
    slice_id: str | None = None
    cycle_id: str | None = None
    loop_item_id: str | None = None
    run_id: str | None = None


class FindingDecisionIn(BaseModel):
    note: str | None = None


class FindingBatchIn(BaseModel):
    """H6 batch confirmation selection: explicit IDs or a severity/risk filter."""

    finding_ids: list[str] | None = None
    severity: str | None = None
    risk_type: str | None = None
    board: bool = False
    note: str | None = None
    preview_id: str | None = None


class FindingCompleteIn(BaseModel):
    summary: str


class ReviewersIn(BaseModel):
    roles: list[str] = Field(default_factory=list)


class DepIn(BaseModel):
    depends_on: list[str]


class CommentIn(BaseModel):
    body: str
    criteria: dict | None = None           # slice 细化准则（内部存储，不显示在正文）
    expect_activity_id: int | None = None  # Held Draft：发送时依据的最新活动 id
    force: bool = False                    # 知情越过 held


# ---- Memory / notes / proposals / lessons --------------------------------


class MemoryAppendIn(BaseModel):
    content: str
    practice_task_id: str | None = None
    practice_run_id: str | None = None
    outcome: str | None = None
    source_knowledge: list[str] = Field(default_factory=list)
    force: bool = False
    # 默认写经验卡；durable=True 写 PRINCIPLES.md 耐久准则。
    durable: bool = False
    kind: str = "personal_lesson"
    tags: list[str] = Field(default_factory=list)
    repo: str | None = None


class NoteWriteIn(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def _reject_legacy_execution_inputs(cls, data):
        """v1.8x #227：legacy 执行输入显式拒绝（模型里不声明旧字段）。"""
        if isinstance(data, dict):
            for name in LEGACY_EXECUTION_INPUTS:
                if name in data:
                    raise ValueError(legacy_execution_input_hint(name))
        return data

    path: str
    content: str
    kind: str | None = None
    scope: str | None = None
    task_id: str | None = None
    cycle_id: str | None = None
    source_task: str | None = None
    tags: list[str] = Field(default_factory=list)
    repo: str | None = None
    module: str | None = None
    confidence: float = Field(0.5, ge=0.0, le=1.0)
    mode: str = "append"  # append | replace
    practice_task_id: str | None = None
    practice_run_id: str | None = None
    outcome: str | None = None
    source_knowledge: list[str] = Field(default_factory=list)
    force: bool = False
    title: str | None = None
    tldr: str | None = None
    fields: dict | None = None


class ProposalIn(BaseModel):
    field: str
    proposed: Any = Field(default_factory=dict)  # 可以是对象或列表（如 responsibilities）
    rationale: str | None = None
    risk: str | None = None


class LessonIn(BaseModel):
    content: str
    tags: list[str] = Field(default_factory=list)
    repo: str | None = None
    source_task: str | None = None
    title: str | None = None
    tldr: str | None = None
    fields: dict = Field(default_factory=dict)


class LessonApproveIn(BaseModel):
    """Approval body: omit ``replaces_lesson_id`` to approve as a new card."""

    replaces_lesson_id: str | None = None


class LessonConsolidationReviewIn(BaseModel):
    """Human verdict for one consolidation exception cluster."""

    cluster_id: str
    verdict: str
    note: str | None = None


class InstructionIn(BaseModel):
    content: str


class ReconcileExpiredTokenOut(BaseModel):
    role_slug: str
    expires_at: str


class ReconcileRunOut(BaseModel):
    run_id: str
    role_slug: str | None = None
    task_id: str | None = None
    status: str
    started_at: str | None = None
    suspend_kind: str | None = None


class ReconcileWorkflowOut(BaseModel):
    workflow_id: str
    task_id: str
    status: str
    updated_at: str | None = None


class ReconcileRuntimeRefOut(BaseModel):
    role_slug: str
    task_key: str
    runtime_id: str
    runtime_status: str | None = None
    runtime_enabled: int | None = None


class ReconcileStateDriftOut(BaseModel):
    kind: str
    run_id: str
    role_slug: str | None = None
    task_id: str | None = None
    run_status: str
    task_status: str


class ReconcileCountsOut(BaseModel):
    expired_role_tokens: int = 0
    stale_runs: int = 0
    stale_workflows: int = 0
    missing_or_disabled_runtimes: int = 0
    legacy_context_slots: int = 0
    state_drift: int = 0


class ReconcileReportOut(BaseModel):
    ok: bool
    stale_hours: float
    checked_at: str
    counts: ReconcileCountsOut
    expired_role_tokens: list[ReconcileExpiredTokenOut] = Field(default_factory=list)
    stale_runs: list[ReconcileRunOut] = Field(default_factory=list)
    stale_workflows: list[ReconcileWorkflowOut] = Field(default_factory=list)
    missing_or_disabled_runtimes: list[ReconcileRuntimeRefOut] = Field(
        default_factory=list)
    state_drift: list[ReconcileStateDriftOut] = Field(default_factory=list)


class InvariantViolationOut(BaseModel):
    """#468: one read-only execution invariant violation object."""

    invariant: str
    object_type: str
    object_id: str
    reason: str
    workflow_id: str | None = None
    task_id: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)


class InvariantAuditOut(BaseModel):
    """#468: read-only invariant audit report (no business state written)."""

    ok: bool
    checked_at: str
    filters: dict[str, str | None] = Field(default_factory=dict)
    counts: dict[str, int] = Field(default_factory=dict)
    total: int = 0
    audited: dict[str, int] = Field(default_factory=dict)
    violations: list[InvariantViolationOut] = Field(default_factory=list)


class SchemaMigrationFailureOut(BaseModel):
    """One failed schema migration entry reported by the registry."""

    id: str
    phase: str = "expand"
    error: str = ""


class SchemaMigrationOut(BaseModel):
    """#475: schema/migration registry state probe."""

    state: str
    schema_version: int
    current_version: int | None = None
    target_version: int
    conversion_required: bool = False
    conversion_status: str = "up-to-date"
    applied: list[str] = []
    pending: list[str] = []
    failed: list[SchemaMigrationFailureOut] = []


class SystemMetaOut(BaseModel):
    """v1.8x #227: compatibility probe for schema/definition/API/event versions."""

    schema_version: int
    database_schema_version: int | None = None
    target_schema_version: int
    definition_schema_version: int
    api_version: str
    event_schema_version: int
    build_version: str
    conversion_required: bool = False
    conversion_status: str = "up-to-date"
    migration_state: str = "up_to_date"
    migration: SchemaMigrationOut | None = None


class SystemDbPoolOut(BaseModel):
    """Process-wide SQLite connection pool / PRAGMA readings (#446)."""

    enabled: bool = True
    limit: int = 0
    open: int = 0
    active: int = 0
    in_use: int = 0
    idle: int = 0
    waiters: int = 0
    wait_count: int = 0
    wait_ms: float = 0.0
    wait_timeout_seconds: float = 0.0
    oldest_lease_ms: float = 0.0
    longest_hold_ms: float = 0.0
    peak_active: int = 0
    acquired_total: int = 0
    evicted_total: int = 0
    cache_size: int = 0
    mmap_size_bytes: int = 0
    synchronous: str = "NORMAL"


class SystemRequestConcurrencyOut(BaseModel):
    active: int = 0
    peak: int = 0
    total: int = 0


class SystemDeliveryQueueRoleOut(BaseModel):
    """One role's bounded delivery-queue / backpressure readings (#445)."""

    in_memory: int = 0
    persisted: int | None = None
    max_depth: int = 0
    saturated: bool = False


class SystemDeliveryQueueTotalsOut(BaseModel):
    """Aggregated queue depth across roles (#455)."""

    in_memory: int = 0
    persisted: int = 0
    saturated_roles: int = 0


class SystemDeliveryQueueOut(BaseModel):
    max_depth: int = 0
    roles: dict[str, SystemDeliveryQueueRoleOut] = Field(default_factory=dict)
    totals: SystemDeliveryQueueTotalsOut = Field(
        default_factory=SystemDeliveryQueueTotalsOut)
    backpressure_total: int = 0
    last_backpressure: dict[str, Any] | None = None
    retries_total: int = 0
    retries_by_role: dict[str, int] = Field(default_factory=dict)
    attempts_total: int = 0
    last_retry: dict[str, Any] | None = None


class SystemSchedulerOut(BaseModel):
    """Last scheduler tick timing/run-skip readings (#455)."""

    enabled: bool = False
    running: bool = False
    interval_seconds: float = 0.0
    stalled_phase: str | None = None
    stall_seconds: float = 0.0
    ticks_total: int = 0
    last_tick_at: str | None = None
    last_tick_ms: float = 0.0
    total_ms: float = 0.0
    phase_timings_ms: dict[str, float] = Field(default_factory=dict)
    last_phase_timings_ms: dict[str, float] = Field(default_factory=dict)
    phases_run: int = 0
    phases_skipped: int = 0
    slow_phases: list[str] = Field(default_factory=list)
    skipped_phases: list[str] = Field(default_factory=list)
    dirty_phases: list[str] = Field(default_factory=list)
    changed: bool = False
    metrics: dict[str, Any] = Field(default_factory=dict)


class SystemSseOut(BaseModel):
    """SSE subscriber/queue/backpressure counters (#455)."""

    mode: str = "event"
    subscribers: int = 0
    queue_depth: int = 0
    capacity: int = 0
    dropped: int = 0
    coalesced: int = 0
    published: int = 0


class SystemDbFileOut(BaseModel):
    """On-disk SQLite database/checkpoint file and WAL sizes (#455)."""

    path: str | None = None
    exists: bool = False
    size_bytes: int = 0
    wal_bytes: int = 0
    shm_bytes: int = 0
    total_bytes: int = 0
    size_mib: float = 0.0
    wal_mib: float = 0.0


class SystemSloAlertOut(BaseModel):
    """One threshold alert evaluated from the SLO snapshot (#491)."""

    code: str
    severity: str = "warning"
    metric: str
    value: float = 0.0
    threshold: float = 0.0
    message: str = ""


class SystemSloOut(BaseModel):
    """Observability/SLO readings (#491): scheduler, recovery, lease, human
    wait, Context Packet, workflow/queue histograms, frontend chain, alerts.

    Process counters reset on restart (``reset_semantics`` states this
    explicitly); persisted sections are derived from SQLite and survive
    restarts.
    """

    captured_at: str = ""
    process_started_at: str = ""
    since: str = ""
    reset_at: str | None = None
    reset_semantics: dict[str, Any] = Field(default_factory=dict)
    scheduler: dict[str, Any] = Field(default_factory=dict)
    recovery: dict[str, Any] = Field(default_factory=dict)
    retry_backoff: dict[str, Any] = Field(default_factory=dict)
    lease: dict[str, Any] = Field(default_factory=dict)
    human_wait: dict[str, Any] = Field(default_factory=dict)
    context_packet: dict[str, Any] = Field(default_factory=dict)
    workflow: dict[str, Any] = Field(default_factory=dict)
    queue: dict[str, Any] = Field(default_factory=dict)
    frontend_chain: dict[str, Any] = Field(default_factory=dict)
    thresholds: dict[str, float] = Field(default_factory=dict)
    alerts: list[SystemSloAlertOut] = Field(default_factory=list)


class FrontendChainSampleIn(BaseModel):
    """One frontend request sample for request_id chain correlation (#491)."""

    request_id: str | None = None
    method: str = "GET"
    path: str = ""
    status: int | None = None
    duration_ms: float = 0.0
    ok: bool = True


DiagnosticLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
DiagnosticSource = Literal["system", "scheduler", "task", "runtime", "frontend"]


class DiagnosticEventOut(BaseModel):
    id: int
    at: str
    level: DiagnosticLevel
    source: DiagnosticSource
    event: str
    context: dict[str, str]


class DiagnosticsOut(BaseModel):
    level: DiagnosticLevel
    capacity: int
    archiving: bool
    dropped: int
    items: list[DiagnosticEventOut]


class FrontendDiagnosticIn(BaseModel):
    event: Literal["render_failed", "script_error", "unhandled_rejection",
                   "network_error", "http_error", "http_rejected", "request_ok",
                   "stream_disconnected", "stream_connected"]
    request_id: str | None = Field(default=None, max_length=64)
    operation: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] | None = None
    status: int | None = Field(default=None, ge=100, le=599)
    duration_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class FrontendChainMetricsIn(BaseModel):
    """Frontend request-chain delta batch posted by the UI (#491)."""

    client_id: str | None = None
    captured_at: str | None = None
    requests_total: int = Field(default=0, ge=0, le=1_000_000)
    errors_total: int = Field(default=0, ge=0, le=1_000_000)
    latencies_ms: list[float] = Field(default_factory=list, max_length=1000)
    first_load_ms: float | None = Field(default=None, ge=0)
    by_path: dict[str, int] = Field(default_factory=dict)
    diagnostics: list[FrontendDiagnosticIn] = Field(default_factory=list, max_length=50)
    samples: list[FrontendChainSampleIn] = Field(
        default_factory=list, max_length=100)


class FrontendChainReportOut(BaseModel):
    ok: bool = True
    reports: int = 0


class SystemMetricsOut(BaseModel):
    """Human-visible system performance metrics (#446, extended #455).

    Process/database readings for humans only: RSS, SQLite pool/requests,
    scheduler last-tick timings/counts, SSE subscriber/backpressure counters,
    role delivery queue depth/backpressure/retries, and main/graph DB sizes.
    """

    captured_at: str
    rss_bytes: int
    rss_mib: float
    pool: SystemDbPoolOut
    requests: SystemRequestConcurrencyOut
    scheduler: SystemSchedulerOut = Field(default_factory=SystemSchedulerOut)
    sse: SystemSseOut = Field(default_factory=SystemSseOut)
    delivery_queue: SystemDeliveryQueueOut = Field(
        default_factory=SystemDeliveryQueueOut)
    work_queue: dict[str, Any] = Field(default_factory=dict)
    slo: SystemSloOut = Field(default_factory=SystemSloOut)
    database: SystemDbFileOut = Field(default_factory=SystemDbFileOut)
    graph_database: SystemDbFileOut = Field(default_factory=SystemDbFileOut)
    pool_limit: int
    connections_open: int
    connections_active: int
    connections_idle: int
    connections_waiting: int
    db_size_bytes: int = 0
    db_wal_bytes: int = 0
    graph_db_size_bytes: int = 0
    graph_db_wal_bytes: int = 0


class ReconcileRepairOut(BaseModel):
    action: str
    changed: int
    before: ReconcileReportOut
    after: ReconcileReportOut


# v1.8x #224: per-Slice context slots, resume predicate, TTL/reaper.
class ContextSlotOut(BaseModel):
    slot_id: str
    role_slug: str
    scope: str
    task_id: str | None = None
    workflow_id: str | None = None
    slice_id: str | None = None
    stage: str | None = None
    cycle_id: str | None = None
    cycle_key: str | None = None
    loop_item_id: str | None = None
    reply_run_id: str | None = None
    session_id: str = ""
    runtime_id: str | None = None
    cwd: str | None = None
    workspace_path: str | None = None
    model_id: str | None = None
    permissions: list[str] = Field(default_factory=list)
    status: str = "idle"
    context_tokens: int | None = None
    last_seen_activity_id: int = 0
    last_active_at: str | None = None
    last_used_at: str | None = None
    expires_at: str | None = None
    last_error: str | None = None
    created_at: str
    updated_at: str


class ContextSlotListOut(BaseModel):
    slots: list[ContextSlotOut] = Field(default_factory=list)


class ContextSlotBindIn(BaseModel):
    role_slug: str
    task_id: str | None = None
    workflow_id: str | None = None
    slice_id: str | None = None
    stage: str | None = None
    reply_run_id: str | None = None
    session_id: str = ""
    runtime_id: str | None = None
    cwd: str | None = None
    workspace_path: str | None = None
    model_id: str | None = None
    permissions: list[str] | None = None
    status: str = "idle"
    last_error: str | None = None
    now: str | None = None


class ContextSlotBindOut(BaseModel):
    slot_id: str
    scope: str
    status: str
    last_used_at: str | None = None
    expires_at: str | None = None


class ContextSlotDecisionIn(BaseModel):
    role_slug: str
    task_id: str | None = None
    workflow_id: str | None = None
    slice_id: str | None = None
    stage: str | None = None
    reply_run_id: str | None = None
    runtime_id: str | None = None
    cwd: str | None = None
    model_id: str | None = None
    permissions: list[str] | None = None
    requested: str | None = None
    handoff_available: bool = False
    now: str | None = None


class ContextSlotDecisionOut(BaseModel):
    scope: str
    slot_id: str | None = None
    requested_mode: str
    actual_mode: str
    mode: str
    reason: str
    blockers: list[str] = Field(default_factory=list)
    recovery_point_verified: bool = False
    recovery_location: str | None = None
    slot: ContextSlotOut | None = None


class ContextSlotReapIn(BaseModel):
    now: str | None = None


class ContextSlotReapedOut(BaseModel):
    slot_id: str
    role_slug: str
    scope: str
    reason: str
    event_id: int | None = None


class ContextSlotReapOut(BaseModel):
    count: int = 0
    reaped: list[ContextSlotReapedOut] = Field(default_factory=list)


# v1.8x #225: Mention / Reply Run.
class MentionReplyIn(BaseModel):
    target: str | None = None
    message: str = ""
    reply_scope: str = "slice"
    reply_to: str | None = None
    source_address: dict | None = None
    target_address: dict | None = None
    handled_in_address: dict | None = None
    allow_temporary: bool = False
    candidate_version_id: str | None = None
    workflow_id: str | None = None
    cycle_id: str | None = None
    loop_item_id: str | None = None
    slice_id: str | None = None


class MentionReplyOut(BaseModel):
    run_id: str
    run_kind: str = "reply"
    status: str
    queued: bool = False
    temporary: bool = False
    task_id: str
    target_role_slug: str
    reply_scope: str
    reply_to: str | None = None
    source_context_address: dict = Field(default_factory=dict)
    target_context_address: dict = Field(default_factory=dict)
    handled_in_context_address: dict = Field(default_factory=dict)


class RuntimeCanaryOut(BaseModel):
    runtime_id: str | None = None
    cli_version: str
    policy_digest: str | None = None
    os: str
    sandbox_backend: str
    ok: int
    skipped: int = 0
    detail: str | None = None
    checked_at: str


class RuntimeCompatibilityItemOut(BaseModel):
    runtime_id: str
    display_name: str
    enabled: bool
    runtime_status: str | None = None
    detected_version: str | None = None
    capabilities: dict[str, Any] = Field(default_factory=dict)
    compatibility: Literal["ok", "missing", "stale", "failed"]
    canaries: list[RuntimeCanaryOut] = Field(default_factory=list)


class RuntimeCompatibilityGateOut(BaseModel):
    ok: bool
    missing: list[str] = Field(default_factory=list)
    stale: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)


class RuntimeCompatibilityMatrixOut(BaseModel):
    generated_at: str
    runtimes: list[RuntimeCompatibilityItemOut] = Field(default_factory=list)
    gate: RuntimeCompatibilityGateOut


class FileAccessOut(BaseModel):
    """v1.8x #222: one runtime file read authorized by the visibility projection."""

    allowed: bool
    visibility: str | None = None
    reason: str | None = None
    path: str


class RunVisibilityOut(BaseModel):
    """v1.8x #222: a run address's unified visibility projection."""

    viewer: dict[str, Any] = Field(default_factory=dict)
    visibility_values: list[str] = Field(default_factory=list)
    subagent_output_reusable: bool = False
    file: FileAccessOut | None = None


# ---- Typed request models for core task/workflow/HITL endpoints (#486) ----
#
# Fields are optional where the legacy untyped dict accepted partial payloads;
# use-case services validate required combinations and return the unified
# error envelope. ``extra="allow"`` keeps older/newer additive fields working.


class ApiRequest(BaseModel):
    model_config = ConfigDict(extra="allow")


class TaskAssignIn(ApiRequest):
    roles: list[str] | None = None


class TaskAssignExistingIn(ApiRequest):
    roles: list[str] | None = None
    reason: str | None = None


class ContextNoteIn(ApiRequest):
    body: str | None = None
    message: str | None = None
    for_step: str | None = None


class DispatchCreateIn(ApiRequest):
    target_role: str | None = None
    message: str | None = None
    title: str | None = None
    acceptance: list[str] | None = None
    scope_paths: list[str] | None = None
    cycle_id: str | None = None
    slice_id: str | None = None
    source_step_id: str | None = None
    logical_step_id: str | None = None
    source_run_id: str | None = None
    force: bool | None = None
    context_mode: str | None = None
    reason: str | None = None
    repo: str | None = None
    workspace_id: str | None = None
    base_branch: str | None = None


class DelegationRejectIn(ApiRequest):
    feedback: str | None = None


class MentionIn(ApiRequest):
    message: str | None = None
    target: str | None = None
    mentions: Any = None
    need_reply: bool | None = None
    reply_required: bool | None = None
    notify: bool | None = None
    decision: bool | None = None
    answers: Any = None
    free_text: Any = None
    answer: Any = None
    evidence: Any = None
    reply_to: Any = None
    request_id: str | None = None
    thread_id: Any = None
    cycle_id: str | None = None
    slice_id: str | None = None
    park: bool | None = None
    blocker: Any = None
    blocker_escalation: Any = None
    escalation: Any = None
    interrupt_hints: Any = None
    context_mode: str | None = None
    force: bool | None = None
    expect_activity_id: int | None = None


class MentionEditIn(ApiRequest):
    message: str | None = None


class BoardDecomposeIn(ApiRequest):
    goal: str | None = None
    workspace_id: str | None = None
    created_by: str | None = None
    template: str | None = None


class BoardDraftUpdateIn(ApiRequest):
    tree: dict[str, Any] | None = None
    goal: str | None = None
    workspace_id: str | None = None


class BoardDraftCreateIn(ApiRequest):
    goal: str | None = None
    tree: dict[str, Any] | None = None
    source_task: str | None = None
    workspace_id: str | None = None
    kind: str | None = None


class BoardDraftValidateIn(ApiRequest):
    tree: dict[str, Any] | None = None
    source_task: str | None = None
    workspace_id: str | None = None
    kind: str | None = None
    goal: str | None = None


class BoardApproveIn(ApiRequest):
    expected_draft_revision: str | None = None
    quality_review_plan: list[dict[str, Any]] | None = None
    draft_ids: list[str] | None = None
    restart_running: bool | None = None
    restart_reason: str | None = None
    restart_note: str | None = None


class BoardRejectIn(ApiRequest):
    draft_id: str | None = None
    feedback: str | None = None


class ClarificationStartIn(ApiRequest):
    reason: str | None = None


class ClarificationDraftIn(ApiRequest):
    brief: dict[str, Any] | None = None
    expected_version: int | None = None
    weight: Any = None
    plan_shape: Any = None


class ClarificationAcceptQuestionsIn(ApiRequest):
    question_ids: list[str] | None = None
    question_id: str | None = None
    reason: str | None = None
    expected_version: int | None = None


class ClarificationResolveQuestionIn(ApiRequest):
    question_id: str | None = None
    id: str | None = None
    folded_into: Any = None
    reason: str | None = None


class ClarificationConfirmIn(ApiRequest):
    brief: dict[str, Any] | None = None
    weight: Any = None
    plan_shape: Any = None
    accept_open: bool | None = None
    acknowledge_open_questions: bool | None = None
    accept_open_question_ids: list[str] | None = None
    expected_version: int | None = None
    reason: str | None = None


class ClarificationSkipIn(ApiRequest):
    reason: str | None = None
    expected_version: int | None = None


class ClarificationBriefEditIn(ApiRequest):
    brief: dict[str, Any] | None = None
    reason: str | None = None
    expected_version: int | None = None


class ClarificationImportIn(ApiRequest):
    reviewed: bool | None = None
    brief: dict[str, Any] | None = None
    reason: str | None = None


class WorkflowReservationsIn(ApiRequest):
    paths: list[str] | None = None
    holder: str | None = None
    ttl_seconds: int | None = None


class WorkflowRestartIn(ApiRequest):
    reason: str | None = None
    note: str | None = None


class WorkflowWeightIn(ApiRequest):
    weight: Any = None
    reason: str | None = None


class WorkflowRevisionIn(ApiRequest):
    intent: dict[str, Any] | None = None
    rationale: str | None = None
    goal: str | None = None


class StepSubmitIn(ApiRequest):
    summary: str | None = None
    evidence: list[Any] | None = None
    changed_paths: list[str] | None = None
    slice_spec: dict[str, Any] | None = None
    candidate_version_ref: str | None = None


class StepDecideIn(ApiRequest):
    approve: bool | None = None
    feedback: str | None = None
    packet_id: str | None = None
    rework_targets: list[str] | None = None
    reasons: list[str] | None = None
    override_reason: str | None = None
    acknowledge_stale: bool | None = None
    verdicts: list[Any] | None = None
    evidence: list[Any] | None = None
    acceptance_criteria: list[str] | None = None


class StepEscalateIn(ApiRequest):
    reason: str | None = None
    triggers: list[Any] | None = None
    proposed_decision: Any = None
    proposed_feedback: str | None = None
    evidence: list[Any] | None = None


class StepReplanIn(ApiRequest):
    reason: str | None = None
    slice_spec: dict[str, Any] | None = None
    red_evidence: Any = None
    approve: bool | None = None


class StepPlanIn(ApiRequest):
    slices: list[dict[str, Any]] | None = None
    cycles: list[dict[str, Any]] | None = None


class StepReviewIn(ApiRequest):
    approve: bool | None = None
    feedback: str | None = None
    reasons: list[str] | None = None
    rework_targets: list[str] | None = None
    packet_id: str | None = None
    override_reason: str | None = None
    acknowledge_stale: bool | None = None
    acceptance_criteria: list[str] | None = None


class BindRolesIn(ApiRequest):
    meeple_role_binding: dict[str, Any] | None = None


class CycleSplitPlanIn(ApiRequest):
    loop_item_id: str | None = None
    producer_slice_id: str | None = None
    plan: dict[str, Any] | None = None


class EntryMaterialDeliveryIn(ApiRequest):
    material_id: str | None = None
    attempt_id: str | None = None
    run_id: str | None = None
    mode: str | None = None
    delivery_mode: str | None = None
    content: Any = None
    ref: str | None = None
    digest: str | None = None


class EntryMaterialReadIn(ApiRequest):
    material_id: str | None = None
    attempt_id: str | None = None
    run_id: str | None = None
    mode: str | None = None
    version: Any = None
    digest: str | None = None


class WorkingSetSubmitIn(ApiRequest):
    content: Any = None
    attempt_id: str | None = None
    run_id: str | None = None
    submitter: str | None = None


class WorkingSetBindingIn(ApiRequest):
    working_set_id: str | None = None
    version: int | None = None


class WorkflowRejectIn(ApiRequest):
    reason: str | None = None


class HumanTodoResolveIn(ApiRequest):
    note: str | None = None


class HumanTodoRecoverIn(ApiRequest):
    option: Literal["retry_slice", "retry_cycle", "skip_slice", "revise_with_cindy"]
    step_id: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)


class HumanTodoDismissIn(ApiRequest):
    note: str | None = None


class InboxAckIn(ApiRequest):
    item_id: str | None = None
    todo_id: str | None = None


class OperationActionIn(ApiRequest):
    reason: str | None = None
    expected_version: int | None = None


class TaskKnowledgeCreateIn(ApiRequest):
    title: str | None = None
    tldr: str | None = None
    kind: str | None = None
    fields: dict[str, Any] | None = None
    tags: list[str] | None = None
    status: str | None = None


class TaskKnowledgeUpdateIn(ApiRequest):
    title: str | None = None
    tldr: str | None = None
    fields: dict[str, Any] | None = None
    tags: list[str] | None = None
    review_at: str | None = None
    expected_version: int | None = None


class TaskKnowledgePromoteIn(ApiRequest):
    repo: str | None = None


class AgentInboxCommitIn(ApiRequest):
    task_id: str | None = None
    task_wide: bool | None = None
    cycle_id: str | None = None
    slice_id: str | None = None
    up_to: int | None = None


class ActionCardCreateIn(ApiRequest):
    task_id: str | None = None
    kind: str | None = None
    payload: dict[str, Any] | None = None
    reason: str | None = None
