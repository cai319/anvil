"""v1.86.0: one immutable identity for the Role content a run read.

ADR-0021 makes the published snapshot the execution fact. The publish pointer,
a workflow's fixed ``role -> snapshot`` map, and a run row all carry the same
quartet (role, version, manifest digest, status). ``ExecutionSnapshotRef`` is
the single value type for that quartet: it is constructed from each persisted
shape, verified once by the resolver, and serialized back without changing the
stored JSON.
"""
from __future__ import annotations

import pytest

from anvil import config, db
from anvil.services import execution_snapshot as es
from anvil.services import role_space, roles


@pytest.fixture(autouse=True)
def _publishable(monkeypatch):
    # Publishing is gated by #333; these tests set up published snapshots.
    monkeypatch.setattr(config, "ROLE_RSI_STRATEGY_PUBLISHING", True)
    monkeypatch.setattr(config, "ROLE_SNAPSHOT_PINNING_ENABLED", True)


def test_pinned_ref_round_trips_a_map_entry():
    ref = es.ExecutionSnapshotRef.pinned("alpha", 7, "sha256:abc")

    assert ref.is_pinned
    assert ref.status == es.SNAPSHOT_PINNED
    assert ref.to_map_entry() == {
        "version": 7, "manifest_digest": "sha256:abc", "status": "pinned"}

    again = es.ExecutionSnapshotRef.from_map_entry("alpha", ref.to_map_entry())
    assert again == ref


def test_unpinned_ref_round_trips_with_no_identity():
    ref = es.ExecutionSnapshotRef.unpinned("alpha")

    assert not ref.is_pinned
    assert ref.version is None and ref.manifest_digest is None
    assert ref.to_map_entry() == {
        "version": None, "manifest_digest": None, "status": "unpinned"}
    assert es.ExecutionSnapshotRef.from_map_entry(
        "alpha", ref.to_map_entry()) == ref


def test_map_entry_accepts_the_legacy_digest_key():
    ref = es.ExecutionSnapshotRef.from_map_entry(
        "alpha", {"version": 3, "digest": "sha256:legacy"})

    assert ref.is_pinned
    assert (ref.version, ref.manifest_digest) == (3, "sha256:legacy")


@pytest.mark.parametrize("entry", [
    "not-a-map",
    {"version": 3, "status": "pinned"},  # pinned entry with no digest
    {"version": 3, "manifest_digest": "sha256:x", "status": "unavailable"},
    {"version": 3, "manifest_digest": "sha256:x", "status": "unpinned"},
    {"version": None, "status": "pinned"},
    {"version": 3, "manifest_digest": "sha256:x", "status": "bogus"},
])
def test_invalid_map_entry_is_rejected(entry):
    with pytest.raises(es.InvalidSnapshotRef):
        es.ExecutionSnapshotRef.from_map_entry("alpha", entry)


def test_run_row_constructor_reads_the_persisted_pin():
    pinned = es.ExecutionSnapshotRef.from_run_row({
        "role_slug": "alpha", "role_snapshot_version": 4,
        "role_snapshot_digest": "sha256:x", "role_snapshot_status": "pinned"})
    assert (pinned.version, pinned.manifest_digest, pinned.status) == (
        4, "sha256:x", es.SNAPSHOT_PINNED)

    legacy = es.ExecutionSnapshotRef.from_run_row({
        "role_slug": "alpha", "role_snapshot_version": None,
        "role_snapshot_digest": None, "role_snapshot_status": None})
    assert legacy.status == es.SNAPSHOT_UNPINNED
    assert legacy.version is None


def _seed(conn, slug: str = "alpha") -> None:
    roles.create(
        conn, slug=slug, display_name=slug,
        definition={"runtime": {"id": "claude-code"}})
    home = config.AGENTS_DIR / slug
    (home / "instruction.md").write_text(
        "<!-- ANVIL:CHARTER:BEGIN -->\n身份 v1\n<!-- ANVIL:CHARTER:END -->\n",
        encoding="utf-8")
    (home / "PRINCIPLES.md").write_text("准则 v1\n", encoding="utf-8")


def _conn(tmp_path):
    return db.connect(str(tmp_path / "ref.db"))


def test_resolver_returns_an_execution_snapshot_ref(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "alpha", actor="human")

        ref = role_space.resolve_run_snapshot(conn, "alpha")

        assert isinstance(ref, es.ExecutionSnapshotRef)
        assert ref.role_slug == "alpha"
        assert ref.version == published["version"]
        assert ref.manifest_digest == published["manifest_digest"]
        assert ref.status == es.SNAPSHOT_PINNED
    finally:
        conn.close()


def test_resolver_returns_none_only_for_an_explicit_unpinned_entry(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)

        assert role_space.resolve_run_snapshot(
            conn, "alpha", workflow_map={"alpha": {
                "version": None, "manifest_digest": None,
                "status": "unpinned"}}) is None

        # A Role outside the fixed map fails closed, never re-reads live files.
        with pytest.raises(role_space.SnapshotUnavailable):
            role_space.resolve_run_snapshot(conn, "alpha", workflow_map={})
    finally:
        conn.close()


def test_workflow_map_json_shape_is_unchanged(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "alpha", actor="human")

        pinned_map = role_space.pin_workflow_map(conn, ["alpha"])
        assert pinned_map["alpha"] == {
            "version": published["version"],
            "manifest_digest": published["manifest_digest"],
            "status": "pinned",
        }
        assert set(pinned_map["alpha"]) == {
            "version", "manifest_digest", "status"}

        unpinned = role_space.pin_workflow_map(conn, ["never-published"])
        assert unpinned["never-published"] == {
            "version": None, "manifest_digest": None, "status": "unpinned"}
    finally:
        conn.close()


def test_create_run_stores_the_ref_identity(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        published = role_space.publish(conn, "alpha", actor="human")
        from anvil.services import runs

        run = runs.create_run(conn, "alpha", None, prompt="hi")

        assert run["role_snapshot_version"] == published["version"]
        assert run["role_snapshot_digest"] == published["manifest_digest"]
        assert run["role_snapshot_status"] == es.SNAPSHOT_PINNED
        # The run row reads back as the same immutable identity the resolver
        # produced at creation.
        assert es.ExecutionSnapshotRef.from_run_row(run) == \
            role_space.resolve_run_snapshot(conn, "alpha")
    finally:
        conn.close()


def test_resolver_fails_closed_on_digest_drift(tmp_path):
    conn = _conn(tmp_path)
    try:
        _seed(conn)
        role_space.publish(conn, "alpha", actor="human")
        conn.execute(
            "UPDATE role_publish_pointers SET manifest_digest=? "
            "WHERE role_slug='alpha'", ("sha256:" + "0" * 64,))
        conn.commit()

        with pytest.raises(role_space.SnapshotUnavailable):
            role_space.resolve_run_snapshot(conn, "alpha")
    finally:
        conn.close()
