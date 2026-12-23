"""共享 fixture：L2 API 集成测试的 app/testclient/临时 SQLite/鉴权/种子数据。

契约（dev 落地时对齐）：
- 后端包 import 名为 `anvil`，暴露 `create_app(config: dict) -> FastAPI`。
- config 至少支持 `{"db_url": "sqlite+aiosqlite:///:memory:"}` 或临时文件路径。
- 鉴权：`X-Anvil-Session` 头，测试用固定 session token，绕过真实会话校验的
  轻量模式由 `ANVIL_TEST_AUTH=1` 开启（dev 需在中间件里支持该测试旁路）。
"""
from __future__ import annotations

import json
import os

import httpx
import pytest

os.environ.setdefault("ANVIL_TEST_AUTH", "1")
# 默认关闭知识 repo 绑定，避免测试扫描真实 data/repos；特性测试显式开启并改 REPOS_DIR。
os.environ.setdefault("ANVIL_KNOWLEDGE_BINDING_MODE", "off")
# 测试默认不走平台沙箱（不建 Seatbelt profile、不改 HOME）；沙箱后端用测试直接实例化。
os.environ.setdefault("ANVIL_SANDBOX", "host-unsafe")

# 后端 M1 落地前跳过；落地后移除这行 importorskip 即可。
app_factory = pytest.importorskip(
    "anvil.main", reason="后端 M1 未落地：backend/anvil/main.py 需暴露 create_app"
)

API = "/api/v1"
TEST_SESSION = "test-session"
TEST_ROLE = "qa-role"
TEST_RUNTIME = "claude-code"


@pytest.fixture(autouse=True)
def _isolate_data_dirs(tmp_path, monkeypatch):
    """所有测试默认把数据目录指向 tmp，避免写真实 data/（尤其是 task workspace）。"""
    from anvil import config as app_config
    data = tmp_path / "anvil-isolated-data"
    monkeypatch.setattr(app_config, "DATA_DIR", data)
    monkeypatch.setattr(app_config, "AGENTS_DIR", data / "agents")
    monkeypatch.setattr(app_config, "REPOS_DIR", data / "repos")
    monkeypatch.setattr(app_config, "TASK_WORKSPACES_DIR", data / "task-workspaces")
    monkeypatch.setattr(app_config, "KNOWLEDGE_REPOS_DIR", data / "knowledge-repos")
    monkeypatch.setattr(app_config, "CHANNELS_DIR", data / "channels")
    monkeypatch.setattr(app_config, "ROLE_EVAL_DIR", data / "eval")
    monkeypatch.setattr(app_config, "RUNTIME_PROPOSALS_DIR", data / "runtime-proposals")
    monkeypatch.setattr(app_config, "ROLE_IMPORTS_DIR", data / "imports")
    monkeypatch.setattr(app_config, "SANDBOX_INSTANCES_DIR", data / "sandbox" / "instances")
    monkeypatch.setattr(app_config, "SANDBOX_JOBS_DIR", data / "sandbox" / "jobs")
    monkeypatch.setattr(app_config, "SANDBOX_PROBES_DIR", data / "sandbox" / "probes")
    monkeypatch.setattr(app_config, "SQLITE_PATH", data / "anvil.db")
    return data


# Keep this alongside _reset_feature_flags. When file arguments mix API
# and non-API suites, the nested conftest may not cover later API files.
# API suites written before #484 assert pending-intake semantics (inbox items,
# pending-lesson edits, manual approval). They exercise those seams in shadow
# mode; #484 default-enforce behavior is covered by test_rsi_scope_defaults.py.
_LEGACY_SHADOW_CONSOLIDATION_MODULES = frozenset({
    "test_inbox.py",
    "test_lesson_detail.py",
    "test_lesson_similar_supersede.py",
    "test_lesson_undo_supersede.py",
    "test_m4_completion.py",
    "test_memory.py",
})


@pytest.fixture(autouse=True)
def _legacy_shadow_consolidation(request, monkeypatch, _reset_feature_flags):
    if (request.path.parent.name != "api"
            or request.path.name not in _LEGACY_SHADOW_CONSOLIDATION_MODULES):
        return
    # ``app`` startup reapplies persisted feature overrides, so apply the
    # legacy shadow mode only after the app fixture has been built.
    request.getfixturevalue("app")
    from anvil import config as app_config
    monkeypatch.setattr(app_config, "LESSON_CONSOLIDATION_MODE", "shadow")
    monkeypatch.setattr(app_config, "LESSON_CONSOLIDATION_ENFORCE", False)


# Tests written before #484 (default role snapshot pinning) create runs for
# roles that were never published, exercising orthogonal seams. They opt out
# of the default cutover explicitly; pinning/default behavior tests are not
# listed here and run with the production default.
_LEGACY_UNPINNED_TEST_MODULES = frozenset({
    "test_autoheal.py",
    "test_child_tasks.py",
    "test_claim_work_class.py",
    "test_clarification.py",
    "test_daemon.py",
    "test_delivery_queue.py",
    "test_dispatch_policy.py",
    "test_dispatch_task.py",
    "test_deferred_projection.py",
    "test_per_slice_context.py",
    "test_performance_metrics.py",
    "test_prompt_context.py",
    "test_quota_resume_recovery.py",
    "test_recovery_phase1.py",
    "test_recovery_phase4.py",
    "test_restart_auto_resume.py",
    "test_role_session_reset.py",
    "test_role_memory_governance.py",
    "test_rollback_flags.py",
    "test_run_delivery_retry.py",
    "test_run_restart_classification.py",
    "test_runs_api.py",
    "test_runtime_env_failfast.py",
    "test_runtime_quota_circuit.py",
    "test_sandbox_supervisor.py",
    "test_stage_slot.py",
    "test_status_write_dedup.py",
    "test_step_less_admission.py",
    "test_step_watchdog.py",
    "test_task_concurrency.py",
    "test_task_execution_gates.py",
    "test_workflow.py",
})


@pytest.fixture(autouse=True)
def _legacy_unpinned_runs(request, monkeypatch):
    if os.path.basename(str(request.fspath)) in _LEGACY_UNPINNED_TEST_MODULES:
        from anvil import config as app_config
        monkeypatch.setattr(app_config, "ROLE_SNAPSHOT_PINNING_ENABLED", False)


# Tests written before #501 create pre-contract legacy workflows/drafts to
# exercise orthogonal seams (loop expansion, split plan, runtime, etc.). They
# explicitly opt into the legacy/historical compatibility path; contract tests
# and any new planning test run with the default-enforced validation.
_LEGACY_CONTRACT_TEST_MODULES = frozenset({
    "test_brief_verification_landing.py",
    "test_brief_workflow_criteria.py",
    "test_canonical_split_plan_paths.py",
    "test_context_assembler.py",
    "test_cycle_blocked_by.py",
    "test_cycle_criteria_injection.py",
    "test_cycle_validation.py",
    "test_definition_contract.py",
    "test_dispatch_plan.py",
    "test_dispatch_plan_api.py",
    "test_e2e_acceptance.py",
    "test_glossary_integrity_e2e.py",
    "test_harness.py",
    "test_lane_recovery.py",
    "test_lane_recovery_api.py",
    "test_loop_kind_placement.py",
    "test_loop_kinds.py",
    "test_multi_cycle_attention_api.py",
    "test_per_slice_context.py",
    "test_permission_matrix.py",
    "test_plan_slices_consumer.py",
    "test_planning_eval.py",
    "test_refactor_loop.py",
    "test_review_feedback_routing_api.py",
    "test_rework_observability.py",
    "test_rework_packet.py",
    "test_role_state.py",
    "test_role_state_focus_api.py",
    "test_runtime_split_plan_canonical.py",
    "test_slice_criteria.py",
    "test_split_plan_only.py",
    "test_v18x_evidence_release_api.py",
    "test_v18x_execution_expand.py",
    "test_v18x_loop_slice_edges.py",
    "test_v18x_revision_expand.py",
    "test_v18x_split_plan.py",
    "test_v18x_workflow_contract.py",
    "test_workflow.py",
    "test_workflow_api.py",
    "test_delegation.py",
    "test_deliverable_completeness_api.py",
    "test_split_plan_only_api.py",
    "test_workflow_loop_mode.py",
    "test_workflow_multi_nested_loops.py",
    "test_workflow_planning_loop.py",
    "test_workflow_slices_api.py",
    "test_workflow_snapshot_map.py",
    "test_workflow_summary_contract.py",
    "test_workflow_templates_api.py",
})


@pytest.fixture(autouse=True)
def _legacy_contract_compat(request, monkeypatch):
    if os.path.basename(str(request.fspath)) not in _LEGACY_CONTRACT_TEST_MODULES:
        return
    from anvil.services import evidence_contract
    original_validate = evidence_contract.validate_definition_contracts

    def legacy_validate(*args, **kwargs):
        kwargs["enforce_contracts"] = False
        return original_validate(*args, **kwargs)

    monkeypatch.setattr(
        evidence_contract, "validate_definition_contracts", legacy_validate)
    original_matrix = evidence_contract.matrix_for_definition

    def legacy_matrix(*args, **kwargs):
        kwargs["enforce_contracts"] = False
        return original_matrix(*args, **kwargs)

    monkeypatch.setattr(
        evidence_contract, "matrix_for_definition", legacy_matrix)


@pytest.fixture(autouse=True)
def _reset_feature_flags():
    """功能开关是进程级 config；每个用例前后恢复启动默认值，避免跨用例泄漏。"""
    from anvil.services import features as feature_service
    from anvil import shutdown as shutdown_service
    feature_service.reset_runtime()
    shutdown_service.reset_shutdown()
    yield
    feature_service.reset_runtime()
    shutdown_service.reset_shutdown()


@pytest.fixture
def requires_supported_platform():
    import platform

    if platform.system() not in ("Darwin", "Windows"):
        pytest.skip("agent process manager supports macOS/Windows only")


@pytest.fixture
def app(tmp_path):
    """构建一个隔离的 FastAPI app（临时 SQLite + 测试鉴权旁路）。"""
    cfg = {"db_url": f"sqlite+aiosqlite:///{tmp_path}/test.db", "test_auth": True}
    return app_factory.create_app(cfg)


@pytest.fixture
async def client(app):
    """httpx AsyncClient（ASGITransport 直连 app，不占端口）。"""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as c:
        # Tests seed business rows after app startup; expose the app so inbox
        # helpers can run the same HumanTodo sync the scheduler would.
        c.app = app  # type: ignore[attr-defined]
        yield c


def auth_headers(role: str = TEST_ROLE, session: str = TEST_SESSION) -> dict:
    return {
        "X-Anvil-Session": session,
        "X-Anvil-Role": role,
    }


def human_headers(session: str = TEST_SESSION) -> dict:
    """自然人身份：人工确认点（评审/审批/删除/重置）只接受该身份。"""
    return {"X-Anvil-Session": session, "X-Anvil-Role": "human"}


# ---- 种子数据 factory（各测试文件复用） ---------------------------------


def runtime_payload(id_: str = TEST_RUNTIME, **kw) -> dict:
    p = {
        "id": id_,
        "display_name": "Claude Code",
        "executable_path": "/usr/local/bin/claude",
        "detected_version": "1.0.0",
        "status": "ready",
        "capabilities": {"managed_mcp": True, "tool_level_grant": "exact"},
    }
    p.update(kw)
    return p


def role_payload(slug: str = TEST_ROLE, **kw) -> dict:
    p = {
        "slug": slug,
        "display_name": "QA 角色",
        "runtime": {"id": TEST_RUNTIME},
        "workspace": {"home": f"agents/{slug}/", "repos": []},
        "tools": {"preset": "backend-default", "max_tool_tokens": 3500},
        "concurrency": {"max_parallel": 2},
    }
    p.update(kw)
    return p


def task_payload(id_: str = "T-0001", **kw) -> dict:
    p = {
        "id": id_,
        "title": "M1 冒烟任务",
        "type": "feature",
        "priority": 2,
        "tags": ["backend"],
        "repo": "main-project",
        "scope_paths": ["src/**"],
        "description": "端到端手动指派冒烟",
        "acceptance": ["跑通 submit"],
        "created_by": "human",
    }
    p.update(kw)
    return p


# ---- 共享测试 helper（原多个测试文件各有一份完全相同的实现） --------------
# 后端 import 放在函数内，保持本模块在 anvil.main 缺失时仍走 importorskip。


def seed_task_row(conn, tid: str = "T1") -> None:
    """插入一条最小 task 行（x4 组）。"""
    from anvil.util import now_iso
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES (?,?, 'todo',?,?)",
        (tid, "t", now, now),
    )
    conn.commit()


def interrupt_audits(conn) -> list[dict]:
    """``interrupt.decision`` 审计 payload（x4 组）。"""
    rows = conn.execute(
        "SELECT payload_json FROM audit WHERE action='interrupt.decision' "
        "ORDER BY id").fetchall()
    return [json.loads(row["payload_json"]) for row in rows]


def interrupt_decisions(conn) -> list[dict]:
    """兼容旧测试名：打断策略审计 payload 与 ``interrupt_audits`` 同源。"""
    return interrupt_audits(conn)


def advance_workflow(conn, wf):
    """推进 workflow 直到当前可推进步骤启动，返回启动过的 step id（x4 组）。"""
    from anvil.services import workflow as wf_service
    started = []

    def starter(role, task_id, prompt, step):
        started.append(step["step_id"])
        return {"id": f"run-{step['step_id']}"}

    wf_service.advance(conn, wf["id"], starter=starter)
    return started


def advance_workflow_n(conn, wid, n):
    """按序号启动下一步的简化推进（x4 组）。"""
    from anvil.services import workflow as wf_service
    wf_service.advance(conn, wid, starter=lambda *a: {"id": f"r{n}"})


def run_check_jobs(conn, db_path, runner):
    """跑完沙箱检查作业队列（x4 组）。"""
    from anvil.services.sandbox_worker import SandboxJobWorker
    worker = SandboxJobWorker(db_path, runner=runner)
    while worker.run_once(conn):
        pass


def find_step(wf, sid):
    """从内存 workflow dict 中按 step id 找 step（x4 组）。"""
    return next(s for s in wf["steps"] if s["step_id"] == sid)


def get_workflow_step(conn, wid, step_id):
    """从库中读取 workflow 后按 step id 找 step（x3 组）。"""
    from anvil.services import workflow as wf_service
    return next(s for s in wf_service.get_workflow(conn, wid)["steps"]
                if s["step_id"] == step_id)


# ---- #492 flaky quarantine hook ------------------------------------------


def pytest_collection_modifyitems(config, items):
    """Mark registered flaky tests as non-strict xfail (empty manifest = no-op)."""
    try:
        from scripts import flaky_governance
    except Exception:  # noqa: BLE001 — plugin must never break collection
        return
    entries = flaky_governance.load_entries_for_pytest()
    if entries:
        flaky_governance.apply_quarantine(items, entries)
