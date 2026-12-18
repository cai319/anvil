"""API-neutral principal passed from HTTP/CLI adapters into use cases."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import Forbidden


@dataclass(frozen=True)
class Principal:
    """Authenticated caller facts needed by authorization and audit.

    Mirrors the fields of ``anvil.deps.Auth`` without importing FastAPI into
    the service layer.
    """

    role: str | None
    session: str = ""
    task_id: str | None = None
    run_id: str | None = None
    test_bypass: bool = False

    @classmethod
    def from_auth(cls, auth: Any) -> "Principal":
        return cls(
            role=getattr(auth, "role", None),
            session=str(getattr(auth, "session", "") or ""),
            task_id=getattr(auth, "task_id", None),
            run_id=getattr(auth, "run_id", None),
            test_bypass=bool(getattr(auth, "test_bypass", False)),
        )

    @property
    def is_human(self) -> bool:
        return self.role in (None, "", "human")

    @property
    def is_agent(self) -> bool:
        return bool(self.role and self.role != "human" and not self.test_bypass)


def require_human(principal: Principal | None,
                  action: str = "this operation") -> None:
    """Human-only boundary mirroring ``deps.require_human`` for use-case calls."""
    if principal is None:
        raise Forbidden(f"{action} requires a human identity")
    if principal.test_bypass and principal.role in (None, "", "qa-role"):
        return
    if principal.role == "human":
        return
    raise Forbidden(f"{action} requires a human identity")
