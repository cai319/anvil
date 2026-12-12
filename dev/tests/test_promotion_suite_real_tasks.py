"""Ticket #341: first qualified promotion suite from real task families.

The suite is built from production task/workflow/run/lesson evidence, frozen
with a digest, and checked in as a reviewable artifact. These tests exercise
the artifact the same way the evaluator does: install it into the role-eval
directory, load it through the suite seam, and run a paired baseline/candidate
evaluation.
"""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from anvil import config, db
from anvil.services import eval_suite, promotion_suite, role_eval


def _install(tmp_path, monkeypatch, *, force: bool = True) -> dict:
    monkeypatch.setattr(config, "ROLE_EVAL_DIR", tmp_path / "eval")
    return promotion_suite.install(force=force)


def _artifact_suite_dir() -> Path:
    return promotion_suite.ARTIFACT_ROOT / "suites" / promotion_suite.SUITE_ID


def test_checked_in_suite_is_frozen_and_qualifies_for_promotion(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    suite = eval_suite.load_suite(promotion_suite.SUITE_ID)
    assert suite["gate"] == "promotion"
    assert suite["qualified"] is True
    assert suite["shadow_only"] is False
    assert suite["status"] == "frozen"
    assert suite["hidden"] is True
    assert suite["digest"].startswith("sha256:")
    assert suite["primary_metric"] in eval_suite.PRIMARY_METRICS
    assert suite["guardrails"]
    assert suite["counts"] == {"held_in": 8, "held_out": 8}
    assert set(eval_suite.REQUIRED_PROMOTION_FAMILIES) <= set(suite["families"])
    assert suite["families_disjoint"] is True
    gate = eval_suite.promotion_gate(promotion_suite.SUITE_ID)
    assert gate["qualified"] is True
    assert gate["missing_families"] == []


def test_index_keeps_prompts_verifiers_and_goldens_out_of_band():
    index = json.loads(
        (_artifact_suite_dir() / "suite.json").read_text(encoding="utf-8"))
    index_text = json.dumps(index, ensure_ascii=False)
    assert "prompt" not in index_text
    assert "verifier" not in index_text
    assert "golden" not in index_text
    assert index["hidden"] is True
    # The index only carries opaque paths/hashes/counts per item.
    allowed = {"item_id", "split", "family", "path", "sha256"}
    assert index["items"]
    assert all(set(entry) == allowed for entry in index["items"])


def test_items_cover_real_families_with_semantic_goldens():
    # Load directly from the artifact so this test needs no installed suite.
    root = _artifact_suite_dir()
    index = json.loads((root / "suite.json").read_text(encoding="utf-8"))
    items = [
        json.loads((root / entry["path"]).read_text(encoding="utf-8"))
        for entry in index["items"]
    ]
    families = {item["family"] for item in items}
    assert set(eval_suite.REQUIRED_PROMOTION_FAMILIES) <= families
    assert {i["split"] for i in items} == {"held_in", "held_out"}
    held_out_families = {i["family"] for i in items if i["split"] == "held_out"}
    assert held_out_families == {eval_suite.NEGATIVE_TRANSFER_FAMILY}
    for item in items:
        assert item["source"]["kind"] in {
            "task", "brief", "workflow_step", "run", "decision"}
        assert item["source"]["ref"].startswith("sha256:")
        assert item["source"]["original_outcome"]
        assert item["golden"]["decision"]
        assert isinstance(item["golden"]["expected_criteria"], int)
        assert item["golden"]["expected_criteria"] >= 1
        # Prompt is only task material; hidden verifier/golden never enter it.
        assert set(item["prompt"]) <= {
            "task_title", "task_description", "step_instructions", "acceptance"}
        prompt_text = json.dumps(item["prompt"], ensure_ascii=False)
        assert item["verifier"]["file"] == "outcome.json"
        assert "golden" not in prompt_text and "verifier" not in prompt_text
        assert item["source"]["ref"] not in prompt_text
        assert all(check["id"].startswith("g-")
                   for check in item["verifier"]["checks"])
        assert all(check["id"] not in prompt_text
                   for check in item["verifier"]["checks"])
        for forbidden in item["golden"].get("forbidden_knowledge") or []:
            assert forbidden not in prompt_text
        # The verifier asserts outcomes, not just artifact shape.
        kinds = {key for check in item["verifier"]["checks"]
                 for key in check if key in {"equals", "one_of", "nonempty",
                                             "item_equals", "max_items"}}
        assert kinds, item["item_id"]
        if item["family"] == eval_suite.NEGATIVE_TRANSFER_FAMILY:
            assert item["knowledge_should_fire"] is False
            assert item["golden"]["forbidden_knowledge"]
            knowledge_checks = [
                c for c in item["verifier"]["checks"]
                if c.get("path") == "knowledge_used"]
            assert knowledge_checks and knowledge_checks[0]["max_items"] == 0
        else:
            assert item["knowledge_should_fire"] is True


def test_prompts_are_redacted_and_keep_real_family_semantics():
    root = _artifact_suite_dir()
    index = json.loads((root / "suite.json").read_text(encoding="utf-8"))
    items = [
        json.loads((root / entry["path"]).read_text(encoding="utf-8"))
        for entry in index["items"]
    ]
    email = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
    ipv4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
    uuid = re.compile(
        r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        re.IGNORECASE)
    for item in items:
        text = json.dumps(item["prompt"], ensure_ascii=False)
        assert "/Users/" not in text
        assert not email.search(text)
        assert not ipv4.search(text)
        assert not uuid.search(text)
        # Task-family semantics survive redaction.
        assert item["prompt"]["task_title"].strip()
        assert item["prompt"]["acceptance"]


def test_artifact_schema_describes_index_and_items():
    schema = json.loads(
        (promotion_suite.ARTIFACT_ROOT / "schema.json").read_text(encoding="utf-8"))
    assert schema["$defs"]["suite_index"]["required"]
    assert schema["$defs"]["item"]["required"]
    index = json.loads(
        (_artifact_suite_dir() / "suite.json").read_text(encoding="utf-8"))
    for key in schema["$defs"]["suite_index"]["required"]:
        assert key in index
    item_required = set(schema["$defs"]["item"]["required"])
    for entry in index["items"]:
        item = json.loads(
            (_artifact_suite_dir() / entry["path"]).read_text(encoding="utf-8"))
        assert item_required <= set(item)


def test_paired_evaluation_produces_promote_reject_and_inconclusive(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    conn = db.connect(str(tmp_path / "eval.db"))
    try:
        def improving(item, version):
            score = 1.0 if version == 2 else 0.0
            return {"score": score, "tokens": 10, "hard": False,
                    "forbidden": False}

        promote = role_eval.evaluate(
            conn, role_slug="qa-role",
            suite_id=promotion_suite.SUITE_ID,
            candidate_version=2, baseline_version=1,
            replay_fn=improving, noise_floor=0.10, minimum_effect=0.05)
        assert promote["verdict"] == "promote", promote
        diagnosis = promote["diagnosis"]
        assert diagnosis["verdict"] == "promote"
        assert diagnosis["reason"]
        assert diagnosis["integrity"]["suite_gate"] == "promotion"
        assert diagnosis["integrity"]["promotion_qualified"] is True
        assert diagnosis["production_gate"]["qualified"] is True
        assert set(diagnosis["splits"]) == {"held_in", "held_out"}
        assert diagnosis["dimensions"]
        assert "recommended_actions" in diagnosis

        def failing(item, version):
            return {"score": 1.0 if version == 1 else 0.0, "tokens": 10,
                    "hard": version == 2, "forbidden": False}

        reject = role_eval.evaluate(
            conn, role_slug="qa-role",
            suite_id=promotion_suite.SUITE_ID,
            candidate_version=2, baseline_version=1,
            replay_fn=failing, noise_floor=0.10, minimum_effect=0.05)
        assert reject["verdict"] == "reject", reject
        assert reject["reason"] == "hard verifier failure"
        assert reject["diagnosis"]["verdict"] == "reject"

        def flat(item, version):
            return {"score": 1.0, "tokens": 10, "hard": False,
                    "forbidden": False}

        inconclusive = role_eval.evaluate(
            conn, role_slug="qa-role",
            suite_id=promotion_suite.SUITE_ID,
            candidate_version=2, baseline_version=1,
            replay_fn=flat, noise_floor=0.10, minimum_effect=0.05)
        assert inconclusive["verdict"] == "inconclusive", inconclusive
        assert inconclusive["reason"] == "gain within noise/minimum effect"
    finally:
        conn.close()


def test_seed_install_is_idempotent_and_digest_bound(tmp_path, monkeypatch):
    first = _install(tmp_path, monkeypatch)
    assert first["installed"] is True
    assert first["digest"].startswith("sha256:")
    second = promotion_suite.install(force=False)
    assert second["installed"] is False
    assert second["digest"] == first["digest"]
    assert second["qualified"] is True


def _fixture_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript("""
        CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, description TEXT,
            acceptance_json TEXT, status TEXT, parent_id TEXT);
        CREATE TABLE workflow_steps (workflow_id TEXT, step_id TEXT,
            title TEXT, role_slug TEXT, status TEXT, acceptance_json TEXT,
            feedback TEXT, failure_reason TEXT);
        CREATE TABLE runs (id TEXT PRIMARY KEY, task_id TEXT, workflow_id TEXT,
            role_slug TEXT, status TEXT, failure_class TEXT,
            failure_message TEXT, started_at TEXT);
        CREATE TABLE task_brief_versions (task_id TEXT, version INTEGER,
            kind TEXT, actor TEXT, brief_json TEXT);
        CREATE TABLE lessons (id TEXT PRIMARY KEY, repo TEXT, status TEXT,
            lifecycle TEXT, title TEXT, content TEXT);
        """)
        tasks = []
        steps = []
        runs = []
        for n in range(1, 4):
            task_id, workflow = f"t-success-{n}", f"w-success-{n}"
            tasks.append((task_id, f"实现解析器 {n}", "真实成功任务", "[]",
                          "done", None))
            for s in range(1, 4):
                steps.append((workflow, f"S{s}", f"步骤 {s}", "developer",
                              "approved", '["验收通过"]', None, None))
            runs.append((f"r-success-{n}", task_id, workflow, "developer",
                         "completed", None, None, f"2026-12-0{n}"))
        tasks.append(("t-fail-step", "修复构建失败", "构建失败", "[]",
                      "in_progress", None))
        steps.append(("w-fail-step", "S2", "修复构建", "developer", "failed",
                      '["构建通过"]', None, "terminated"))
        runs.append(("r-fail-step", "t-fail-step", "w-fail-step", "developer",
                     "abandoned", None, None, "2026-12-02"))
        tasks.append(("t-fail-run", "实现导出", "导出任务", "[]", "done", None))
        steps.append(("w-fail-run", "S1", "实现导出", "developer", "approved",
                      '["导出可复验"]', None, None))
        runs.append(("r-fail-run", "t-fail-run", "w-fail-run", "developer",
                     "failed", "platform_timeout", "", "2026-12-03"))
        tasks.append(("t-rework-a", "S2 契约增量修订 v1.1", "必须覆盖：1) "
                      "修订 A 说明；2) 修订 B 说明；3) 修订 C 说明。",
                      '["ui-contract 升版"]', "done", "t-parent"))
        tasks.append(("t-rework-b", "4 项契约修改", "", '["契约修改完成"]',
                      "done", "t-parent"))
        tasks.append(("t-handoff", "D2 独立复验：供 S7 放行评审",
                      "独立复验最终构建", '["复验通过"]', "done", "t-parent"))
        for n in range(1, 7):
            tasks.append((f"t-game-{n}", f"开发一个网页小游戏 {n}",
                          "真实网页游戏任务", '["游戏可玩"]', "done", None))
        conn.executemany(
            "INSERT INTO tasks VALUES (?,?,?,?,?,?)", tasks)
        conn.executemany(
            "INSERT INTO workflow_steps VALUES (?,?,?,?,?,?,?,?)", steps)
        conn.executemany("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)", runs)
        conn.executemany(
            "INSERT INTO task_brief_versions VALUES (?,?,?,?,?)", [
                ("t-openssl-1", 1, "draft", "cindy", json.dumps(
                    {"goal": "对 OpenSSL X.509 解析做安全审计"})),
                ("t-openssl-2", 1, "draft", "cindy", json.dumps(
                    {"goal": "对 OpenSSL X.509 证书链做安全审计"})),
            ])
        conn.executemany("INSERT INTO lessons VALUES (?,?,?,?,?,?)", [
            ("l-openssl-1", "openssl", "approved", "active",
             "sanitizer 报错先做非 ASan 负对照", "content"),
            ("l-openssl-2", "openssl", "approved", "archived",
             "C/C++ 大库审计切片与共享头", "content"),
            ("l-openssl-3", "openssl", "approved", "active",
             "PoC 证据退出码要显式捕获", "content"),
            ("l-openssl-4", "openssl", "approved", "active",
             "覆盖率证据分三口径", "content"),
            ("l-web-1", "shared", "approved", "active",
             "Playwright aria-disabled 控件点击", "content"),
            ("l-web-2", "shared", "approved", "active",
             "游戏确定性测试基线", "content"),
            ("l-web-3", "shared", "approved", "active",
             "截图时序竞态与渲染回归", "content"),
            ("l-web-4", "shared", "approved", "active",
             "CSS 预览条遮挡点击", "content"),
        ])
        conn.commit()
    finally:
        conn.close()


def test_builder_is_repeatable_and_mines_every_family(tmp_path):
    source = tmp_path / "source.db"
    _fixture_db(source)
    first = promotion_suite.build(
        db_path=source, out_root=tmp_path / "artifact-a", force=True)
    second = promotion_suite.build(
        db_path=source, out_root=tmp_path / "artifact-b", force=True)
    assert first["qualified"] is True, first
    assert first["suite_digest"] == second["suite_digest"]
    assert first["counts"] == {"held_in": 8, "held_out": 8}
    assert first["families"] == {
        "success": 3, "failure": 2, "rework": 2, "handoff": 1,
        "negative_transfer": 8}
    # Reinstalling the regenerated artifact still qualifies.
    result = promotion_suite.install(
        force=True, eval_dir=tmp_path / "eval",
        artifact_root=tmp_path / "artifact-a")
    assert result["qualified"] is True
    assert result["digest"] == first["suite_digest"]


def test_redaction_removes_identifying_material_but_keeps_task_semantics():
    raw = (
        "审查 /Users/alice/secret/repo 中 X.509 解析，联系 alice@example.com，"
        "主机 10.1.2.3，提交 0123456789abcdef0123456789abcdef，"
        "密钥 sk-secretsecret123，任务 a050ec90-3875-47b1-a1b1-618e74abe3dd "
        "的验收：证书链验证。")
    text = promotion_suite.redact_text(raw)
    assert "/Users/" not in text
    assert "alice@example.com" not in text
    assert "10.1.2.3" not in text
    assert "sk-secretsecret123" not in text
    assert "a050ec90-3875-47b1-a1b1-618e74abe3dd" not in text
    assert "X.509" in text and "证书链验证" in text
