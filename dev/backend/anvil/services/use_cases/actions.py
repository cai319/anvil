"""Action card use cases (agent prepares, human approves; #486)."""
from __future__ import annotations

from ...util import ConflictError
from .. import access_control as access
from .. import actions as actions_service
from . import inputs
from .errors import BadRequest, Conflict, Forbidden, NotFound
from .principal import Principal, require_human
from .runtime import RuntimeHooks
from .unit_of_work import UnitOfWork


def _publish(conn, hooks: RuntimeHooks | None, card: dict) -> None:
    if hooks is not None:
        hooks.publish(conn, {
            "id": card.get("task_id"),
            "kind": "action_card",
            "status": card.get("status"),
            "action_id": card.get("id"),
        })


def create_action(conn, principal: Principal | None, body, *,
                  hooks: RuntimeHooks | None = None) -> dict:
    if principal is None or not principal.role or principal.role == "human":
        raise BadRequest("agent session required")
    data = inputs.payload(body)
    task_id = data.get("task_id")
    if task_id:
        if principal.task_id and task_id != principal.task_id:
            raise Forbidden("session is bound to another task")
        access.assert_task_read(conn, principal, str(task_id))
    try:
        with UnitOfWork(conn).transaction():
            card = actions_service.create(
                conn, principal.role, str(data.get("kind") or ""), task_id,
                data.get("payload") or {}, data.get("reason"))
            _publish(conn, hooks, card)
            return card
    except LookupError as exc:
        raise NotFound("task not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc


def list_actions(conn, principal: Principal | None,
                 status: str | None = None) -> list[dict]:
    cards = actions_service.list_cards(conn, status)
    if principal and access.is_agent(principal):
        cards = [card for card in cards
                 if card.get("role_slug") == principal.role]
        if principal.task_id:
            cards = [card for card in cards
                     if card.get("task_id") == principal.task_id]
    return cards


def decide_action(conn, principal: Principal | None, cid: str, approve: bool,
                  *, hooks: RuntimeHooks | None = None) -> dict:
    require_human(principal, "deciding an action card")
    try:
        with UnitOfWork(conn).transaction():
            card = actions_service.decide(conn, cid, approve)
            _publish(conn, hooks, card)
            return card
    except LookupError as exc:
        raise NotFound("action not found") from exc
    except ConflictError as exc:
        raise Conflict(str(exc)) from exc
