"""Ticket #268: human archive/restore and the DB-sourced lessons.md projection.

Behavior seam: the lesson API a human approver drives. Projection assertions read
the markdown export a maintainer opens; the export must mirror approved + active
rows only, never archived/superseded cards or stale append-only lines.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from anvil import config
from anvil.db import open_conn
from anvil.services import memory
from anvil.util import now_iso
from tests.conftest import API, auth_headers, human_headers

pytestmark = pytest.mark.usefixtures("client")


LESSON_FIELDS = {
    "use_when": "同类任务", "expected_effect": "减少返工", "evidence": "任务记录",
    "observation": "测试观察", "lesson": "测试经验", "applicability": "同类任务",
    "counterexamples": "暂无",
}


def _lesson_file(repo: str = "shared") -> Path:
    if repo in ("", None, "shared"):
        return Path(config.DATA_DIR) / "shared" / "lessons.md"
    return Path(config.REPOS_DIR) / repo / ".anvil" / "shared" / "lessons.md"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _insert_lesson(app, lid: str, *, repo: str = "shared",
                   lifecycle: str = "active", reason: str | None = None,
                   complete: bool = True, tags: list[str] | None = None) -> None:
    """Seed an approved row directly (used for rows approval cannot create)."""
    now = now_iso()
    fields = LESSON_FIELDS if complete else {}
    title = f"经验 {lid}" if complete else ""
    tldr = "摘要" if complete else ""
    conn = open_conn(app.state.db_path)
    try:
        conn.execute(
            "INSERT INTO lessons (id, content, title, tldr, fields_json, tags_json, "
            "source_task, source_role, repo, status, lifecycle, lifecycle_reason, "
            "archived_at, created_at, approved_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (lid, f"{lid} 正文", title, tldr,
             json.dumps(fields, ensure_ascii=False),
             json.dumps(tags or ["jwt"]), None, None, repo, "approved",
             lifecycle, reason, now if lifecycle == "archived" else None,
             now, now),
        )
        conn.commit()
    finally:
        conn.close()


async def _create_approved(client, title: str, *, repo: str = "shared",
                           tags: list[str] | None = None) -> str:
    created = await client.post(f"{API}/lessons/pending", json={
        "title": title, "content": title,
        "tags": tags or ["jwt"], "repo": repo, "fields": LESSON_FIELDS,
    }, headers=auth_headers())
    assert created.status_code == 201, created.text
    lid = created.json()["id"]
    approved = await client.post(
        f"{API}/lessons/{lid}/approve", headers=human_headers())
    assert approved.status_code == 200, approved.text
    return lid


async def test_archive_removes_from_projection_but_keeps_card_readable(client, app):
    lid = await _create_approved(client, "ARCHIVEUNIQUE 归档后仍可读")
    shared_file = _lesson_file()
    assert "ARCHIVEUNIQUE" in _read(shared_file)

    archived = await client.post(
        f"{API}/lessons/{lid}/archive", json={"reason": "manual"},
        headers=human_headers())
    assert archived.status_code == 200, archived.text
    body = archived.json()
    assert body["lifecycle"] == "archived"
    assert body["lifecycle_reason"] == "manual"
    assert body["archived_at"]

    # 归档不删除历史：详情仍可读，正文与来源保留。
    detail = await client.get(f"{API}/lessons/{lid}", headers=human_headers())
    assert detail.status_code == 200, detail.text
    assert detail.json()["content"] == "ARCHIVEUNIQUE 归档后仍可读"
    assert detail.json()["lifecycle"] == "archived"

    # 投影只保留 active approved。
    assert "ARCHIVEUNIQUE" not in _read(shared_file)


async def test_restore_ready_archived_returns_to_active_and_projection(client, app):
    lid = await _create_approved(client, "RESTOREUNIQUE 可恢复")
    archive = await client.post(
        f"{API}/lessons/{lid}/archive", json={"reason": "manual"},
        headers=human_headers())
    assert archive.status_code == 200, archive.text
    assert "RESTOREUNIQUE" not in _read(_lesson_file())

    restored = await client.post(
        f"{API}/lessons/{lid}/restore", headers=human_headers())
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["lifecycle"] == "active"
    assert body["archived_at"] is None
    assert body["lifecycle_reason"] is None
    assert "RESTOREUNIQUE" in _read(_lesson_file())


async def test_restore_non_ready_archived_is_rejected_with_reason(client, app):
    _insert_lesson(app, "NOTREADY", lifecycle="archived",
                   reason="needs_completion", complete=False)

    restored = await client.post(
        f"{API}/lessons/NOTREADY/restore", headers=human_headers())
    assert restored.status_code == 409, restored.text
    detail = str(restored.json().get("detail") or "")
    assert "not ready" in detail or "未" in detail

    lesson = (await client.get(f"{API}/lessons/NOTREADY",
                               headers=human_headers())).json()
    assert lesson["lifecycle"] == "archived"
    assert "NOTREADY" not in _read(_lesson_file())


async def test_restore_rejects_lesson_that_is_not_archived(client, app):
    lid = await _create_approved(client, "ACTIVEONLY 无需恢复")
    restored = await client.post(
        f"{API}/lessons/{lid}/restore", headers=human_headers())
    assert restored.status_code == 409, restored.text


async def test_needs_completion_auto_restores_after_fill_but_manual_does_not(
        client, app):
    _insert_lesson(app, "NEEDS-FILL", lifecycle="archived",
                   reason="needs_completion", complete=False)
    _insert_lesson(app, "MANUAL-FILL", lifecycle="archived",
                   reason="manual", complete=False)

    for lid in ("NEEDS-FILL", "MANUAL-FILL"):
        filled = await client.post(f"{API}/lessons/{lid}/fill", json={
            "title": f"{lid} 已补全", "tldr": "补全摘要",
            "fields": LESSON_FIELDS,
        }, headers=human_headers())
        assert filled.status_code == 200, filled.text

    needs = (await client.get(f"{API}/lessons/NEEDS-FILL",
                              headers=human_headers())).json()
    manual = (await client.get(f"{API}/lessons/MANUAL-FILL",
                               headers=human_headers())).json()
    assert needs["lifecycle"] == "active"
    assert manual["lifecycle"] == "archived"
    assert manual["lifecycle_reason"] == "manual"

    projection = _read(_lesson_file())
    assert "NEEDS-FILL" in projection
    assert "MANUAL-FILL" not in projection


async def test_delete_rebuilds_projection_without_stale_or_duplicate_lines(
        client, app):
    keep = await _create_approved(client, "KEEPUNIQUE 保留")
    drop = await _create_approved(client, "DROPUNIQUE 删除")

    shared_file = _lesson_file()
    assert "KEEPUNIQUE" in _read(shared_file)
    assert "DROPUNIQUE" in _read(shared_file)

    deleted = await client.delete(f"{API}/lessons/{drop}", headers=human_headers())
    assert deleted.status_code == 204, deleted.text

    # 幂等批准不追加重复行。
    again = await client.post(
        f"{API}/lessons/{keep}/approve", headers=human_headers())
    assert again.status_code == 200, again.text

    projection = _read(shared_file)
    assert "KEEPUNIQUE" in projection
    assert "DROPUNIQUE" not in projection
    assert projection.count("KEEPUNIQUE") == 1


async def test_repo_change_rebuilds_old_and_new_projection(client, app):
    lid = await _create_approved(client, "MOVEDUNIQUE 换仓库", repo="shared")
    assert "MOVEDUNIQUE" in _read(_lesson_file("shared"))

    conn = open_conn(app.state.db_path)
    try:
        lesson = memory.update_lesson(conn, lid, repo="repo-a")
    finally:
        conn.close()
    assert lesson is not None and lesson["repo"] == "repo-a"

    assert "MOVEDUNIQUE" not in _read(_lesson_file("shared"))
    assert "MOVEDUNIQUE" in _read(_lesson_file("repo-a"))


def test_migration_projection_rebuild_cleans_stale_duplicate_lines(
        tmp_path, monkeypatch):
    """First rebuild after migration replaces append-only drift with DB truth."""
    from anvil.db import connect
    from anvil.db import migrations

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "REPOS_DIR", data / "repos")

    db_path = str(tmp_path / "lessons.db")
    conn = connect(db_path)
    try:
        now = now_iso()
        for lid, lifecycle in (("ACTIVE", "active"), ("GONE", "archived")):
            conn.execute(
                "INSERT INTO lessons (id, content, title, tldr, fields_json, "
                "tags_json, repo, status, lifecycle, created_at, approved_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (lid, f"{lid}UNIQUE 正文", f"经验 {lid}", "摘要",
                 json.dumps(LESSON_FIELDS, ensure_ascii=False), "[]",
                 "shared", "approved", lifecycle, now, now))
        conn.commit()

        target = data / "shared" / "lessons.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "- ACTIVEUNIQUE 正文\n- ACTIVEUNIQUE 正文\n- GONEUNIQUE 正文\n"
            "- STALEUNIQUE 已删除\n", encoding="utf-8")

        # 模拟迁移尚未执行：清掉标记后重新跑投影迁移。
        conn.execute(
            "DELETE FROM settings WHERE key='schema.lessons_projection_v1'")
        conn.commit()
        migrations._migrate_lessons_projection_v1(conn)

        text = target.read_text(encoding="utf-8")
        assert "ACTIVEUNIQUE" in text
        assert text.count("ACTIVEUNIQUE") == 1
        assert "GONEUNIQUE" not in text
        assert "STALEUNIQUE" not in text
    finally:
        conn.close()
