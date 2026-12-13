"""Immutable identity of the Role content a run read (ADR-0021).

A publish pointer, a workflow's fixed ``role -> snapshot`` map, and a run row
all answer the same question with the same quartet: role, version, manifest
digest and attribution status. This module is the one value type for that
answer. Callers construct it from their persisted shape and serialize it back
with :meth:`ExecutionSnapshotRef.to_map_entry`, so the stored JSON shape is
owned here rather than repeated at every seam.

The resolver in :mod:`anvil.services.role_space` still verifies the manifest
and digest; this module only holds the identity, it does not read storage.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

#: Snapshot attribution states recorded on runs, workflows and evaluations.
#: ``unpinned`` is a diagnostic/migration state and never evidence.
SNAPSHOT_PINNED = "pinned"
SNAPSHOT_UNPINNED = "unpinned"
SNAPSHOT_UNAVAILABLE = "unavailable"

SNAPSHOT_STATUSES = frozenset(
    {SNAPSHOT_PINNED, SNAPSHOT_UNPINNED, SNAPSHOT_UNAVAILABLE})


class InvalidSnapshotRef(ValueError):
    """A persisted shape cannot be read as an execution snapshot reference."""


def _field(row: Any, name: str, default: Any = None) -> Any:
    """Read a field from a dict or :class:`sqlite3.Row` uniformly."""
    if isinstance(row, Mapping):
        return row.get(name, default)
    try:
        return row[name]
    except (KeyError, IndexError, TypeError):
        return default


@dataclass(frozen=True, slots=True)
class ExecutionSnapshotRef:
    """The immutable snapshot a run/workflow is attributed to.

    A ``pinned`` ref always carries a version and a non-empty manifest digest;
    an ``unpinned`` ref carries no identity (legacy/migration diagnostics). An
    ``unavailable`` ref records a failed pin for audit but is not executable.
    """

    role_slug: str
    version: int | None
    manifest_digest: str | None
    status: str

    def __post_init__(self) -> None:
        if not isinstance(self.role_slug, str) or not self.role_slug.strip():
            raise InvalidSnapshotRef("snapshot ref requires a role slug")
        if self.status not in SNAPSHOT_STATUSES:
            raise InvalidSnapshotRef(f"invalid snapshot status: {self.status}")
        if self.status == SNAPSHOT_PINNED:
            if self.version is None:
                raise InvalidSnapshotRef(
                    f"pinned snapshot for {self.role_slug} has no version")
            if not str(self.manifest_digest or "").strip():
                raise InvalidSnapshotRef(
                    f"pinned snapshot for {self.role_slug} has no manifest digest")
        elif self.status == SNAPSHOT_UNPINNED and self.version is not None:
            raise InvalidSnapshotRef(
                f"unpinned snapshot for {self.role_slug} carries a version")

    @property
    def is_pinned(self) -> bool:
        return self.status == SNAPSHOT_PINNED

    @classmethod
    def pinned(cls, role_slug: str, version: int, manifest_digest: str
               ) -> "ExecutionSnapshotRef":
        return cls(role_slug=role_slug, version=int(version),
                   manifest_digest=str(manifest_digest),
                   status=SNAPSHOT_PINNED)

    @classmethod
    def unpinned(cls, role_slug: str) -> "ExecutionSnapshotRef":
        return cls(role_slug=role_slug, version=None, manifest_digest=None,
                   status=SNAPSHOT_UNPINNED)

    @classmethod
    def from_publish_pointer(
            cls, role_slug: str,
            pointer: Mapping[str, Any] | Any) -> "ExecutionSnapshotRef":
        """The Role's CAS publish pointer as an immutable ref."""
        version = _field(pointer, "version")
        digest = _field(pointer, "manifest_digest")
        if version is None or not str(digest or "").strip():
            raise InvalidSnapshotRef(
                f"publish pointer for {role_slug} is incomplete")
        return cls.pinned(role_slug, int(version), str(digest))

    @classmethod
    def from_map_entry(cls, role_slug: str, entry: Any
                       ) -> "ExecutionSnapshotRef":
        """A persisted workflow ``role -> snapshot`` entry as a ref.

        ``version`` absent means the Role was explicitly unpinned when the
        workflow was created. A version without a manifest digest is an invalid
        entry: the resolver must fail closed instead of pinning to nothing.
        When the entry carries a ``status`` (current shape), it must agree with
        the version/digest pair; an ``unavailable`` entry is not executable and
        raises instead of silently becoming a pin.
        """
        if not isinstance(entry, Mapping):
            raise InvalidSnapshotRef(
                f"workflow map entry for {role_slug} is not an object")
        version = entry.get("version")
        status = entry.get("status")
        if status is not None:
            if status not in SNAPSHOT_STATUSES:
                raise InvalidSnapshotRef(
                    f"workflow map entry for {role_slug} has invalid "
                    f"status: {status}")
            if status == SNAPSHOT_UNAVAILABLE:
                raise InvalidSnapshotRef(
                    f"workflow map entry for {role_slug} is unavailable")
            if version is None and status != SNAPSHOT_UNPINNED:
                raise InvalidSnapshotRef(
                    f"workflow map entry for {role_slug} is pinned "
                    "without a version")
            if version is not None and status != SNAPSHOT_PINNED:
                raise InvalidSnapshotRef(
                    f"workflow map entry for {role_slug} is {status} "
                    "but carries a version")
        if version is None:
            return cls.unpinned(role_slug)
        digest = entry.get("manifest_digest") or entry.get("digest") or ""
        if not str(digest).strip():
            raise InvalidSnapshotRef(
                f"workflow map entry for {role_slug} has no manifest digest")
        return cls.pinned(role_slug, int(version), str(digest))

    @classmethod
    def from_run_row(cls, row: Mapping[str, Any] | Any
                     ) -> "ExecutionSnapshotRef":
        """A run row's recorded pin as a ref (diagnostic/read seam)."""
        role_slug = str(_field(row, "role_slug") or "")
        version = _field(row, "role_snapshot_version")
        digest = _field(row, "role_snapshot_digest")
        status = str(_field(row, "role_snapshot_status") or "")
        if status not in SNAPSHOT_STATUSES:
            # Legacy rows predate the status column: derive it from the pin.
            status = SNAPSHOT_PINNED if version is not None else SNAPSHOT_UNPINNED
        if status == SNAPSHOT_PINNED and (
                version is None or not str(digest or "").strip()):
            # A "pinned" row with no usable identity is not executable.
            status = SNAPSHOT_UNAVAILABLE
        if version is not None:
            version = int(version)
        digest = str(digest) if digest else None
        return cls(role_slug=role_slug, version=version,
                   manifest_digest=digest, status=status)

    def to_map_entry(self) -> dict[str, Any]:
        """Serialize into the persisted workflow map entry shape."""
        return {"version": self.version,
                "manifest_digest": self.manifest_digest,
                "status": self.status}
