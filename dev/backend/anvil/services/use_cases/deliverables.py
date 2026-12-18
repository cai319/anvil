"""Task deliverable use cases (#486)."""
from __future__ import annotations

from .. import access_control as access
from .. import deliverables as deliverables_service
from .. import tasks as tasks_service
from .errors import Conflict, NotFound, ValidationFailed
from .principal import Principal
from .unit_of_work import UnitOfWork


def _require_task(conn, principal: Principal | None, tid: str) -> None:
    access.assert_task_read(conn, principal, tid)
    if tasks_service.get(conn, tid) is None:
        raise NotFound("task not found")


def create_deliverable(conn, principal: Principal | None, tid: str, body) -> dict:
    _require_task(conn, principal, tid)
    try:
        with UnitOfWork(conn).transaction():
            return deliverables_service.create_explicit(
                conn, tid, kind=body.kind, title=body.title,
                description=body.description, ref=body.ref,
                step_id=body.step_id, finding_id=body.finding_id,
                created_by=principal.role if principal else None,
                deliverable_category=body.deliverable_category)
    except deliverables_service.DeliverableConflict as exc:
        raise Conflict(str(exc)) from exc
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc


def update_deliverable(conn, principal: Principal | None, tid: str, did: str,
                       body) -> dict:
    _require_task(conn, principal, tid)
    try:
        with UnitOfWork(conn).transaction():
            return deliverables_service.update_explicit(
                conn, tid, did, body.model_dump(exclude_unset=True))
    except LookupError as exc:
        raise NotFound("deliverable not found") from exc
    except deliverables_service.DeliverableConflict as exc:
        raise Conflict(str(exc)) from exc
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from exc


def delete_deliverable(conn, principal: Principal | None, tid: str,
                       did: str) -> None:
    _require_task(conn, principal, tid)
    try:
        with UnitOfWork(conn).transaction():
            deliverables_service.delete_explicit(conn, tid, did)
    except LookupError as exc:
        raise NotFound("deliverable not found") from exc
