"""Operator kill-switch use cases (#486)."""
from __future__ import annotations

from ...util import ConflictError
from .. import operations, role_space
from . import inputs
from .errors import Conflict, NotFound, ValidationFailed
from .principal import Principal, require_human
from .unit_of_work import UnitOfWork


def _actor(principal: Principal | None) -> str:
    if principal is None or principal.is_human or principal.test_bypass:
        return "human"
    return str(principal.role)


def status(conn, principal: Principal | None) -> dict:
    return operations.status(conn)


def switch(conn, principal: Principal | None, action: str, body=None) -> dict:
    require_human(principal, f"operations.{action}")
    data = inputs.payload(body)
    fn = {
        "cycles.stop": operations.stop_cycles,
        "cycles.resume": operations.resume_cycles,
        "publishing.stop": operations.stop_publishing,
        "publishing.resume": operations.resume_publishing,
    }[action]
    with UnitOfWork(conn).transaction():
        return fn(conn, actor=_actor(principal), reason=data.get("reason"))


def pause_workflow(conn, principal: Principal | None, wid: str,
                   body=None) -> dict:
    require_human(principal, "pausing a workflow")
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            return operations.pause_workflow(
                conn, wid,
                reason=data.get("reason") or "operator_requested",
                actor=_actor(principal))
    except LookupError as exc:
        raise NotFound(str(exc)) from exc


def terminate_workflow(conn, principal: Principal | None, wid: str,
                       body=None) -> dict:
    require_human(principal, "terminating a workflow")
    data = inputs.payload(body)
    try:
        with UnitOfWork(conn).transaction():
            return operations.terminate_workflow(
                conn, wid,
                reason=data.get("reason") or "operator_requested",
                actor=_actor(principal))
    except LookupError as exc:
        raise NotFound(str(exc)) from exc


def rollback_role(conn, principal: Principal | None, slug: str, version: int,
                  body=None) -> dict:
    require_human(principal, "rolling back a role version")
    data = inputs.payload(body)
    kwargs: dict = {}
    if "expected_version" in data:
        kwargs["expected_version"] = data["expected_version"]
    try:
        with UnitOfWork(conn).transaction():
            return operations.rollback_role(
                conn, slug, version, actor=_actor(principal),
                reason=data.get("reason"), **kwargs)
    except role_space.PublishConflict as exc:
        raise Conflict(str(exc)) from exc
    except LookupError as exc:
        raise NotFound(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
