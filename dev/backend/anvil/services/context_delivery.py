"""``ContextDelivery`` facade: build one canonical Context Packet delivery.

The v1.8x Context Packet is the only context collection path (ticket #482):

* every cold and warm wake is built through ``context_packet`` by address;
* there is no legacy CIC / assembler fallback: illegal or cross-workflow
  addresses, forbidden blocks and missing required inputs fail closed with an
  actionable error and a blocked manifest/audit row (never a degraded text
  fallback);
* pending ``handoff_pending`` is embedded once by the packet builder and
  recorded as a manifest block;
* exactly one manifest row is written per successful delivery.

Queue/send state and the final handoff acknowledgement (clearing
``handoff_pending`` only after the target accepted the write and the cursor
advanced) stay with the caller. ``delivery_queue`` builds every cold/warm
delivery through this facade and owns the send/ack transaction.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

import time

from .. import config, slo_metrics
from ..util import jdumps, now_iso
from . import context_packet, context_preflight, context_window_policy, ledger


PATH_CONTEXT_PACKET = "context_packet"
DELIVERY_PATHS = (PATH_CONTEXT_PACKET,)


@dataclass(frozen=True)
class ManifestResult:
    """Result of the single manifest write for one delivery."""

    id: int | None = None
    status: str = "disabled"  # recorded | disabled | failed
    kind: str | None = None
    delivery_status: str | None = None


@dataclass(frozen=True)
class HandoffAcknowledgement:
    """Facade confirmation of handoff injection for one delivery.

    - ``injected``: the pending handoff text was included in ``rendered_text``
      exactly once by the facade.
    - ``pending``: the caller must still clear ``handoff_pending`` after the
      delivery is accepted and the cursor advances; a failed delivery keeps it.
    - ``selected_ids``: activity ids represented by that handoff, echoed back
      so the caller can advance its cursor/seen intervals.
    """

    injected: bool = False
    pending: bool = False
    selected_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class ContextDeliveryRequest:
    """Inputs for one build-for-delivery request.

    ``cic_pending`` keeps the existing cold/warm selection rule (see
    :func:`context_window_policy.is_cold_delivery`). ``context_hint`` and
    ``task_prefix`` are retained for caller compatibility; the canonical
    Context Packet renders its own text and records every delivered block.
    ``body`` is the queued prompt/input: it is delivered as ``stage_input``
    only for task-wake/global addresses that have no structured slice/planning
    blocks (never for slice/planning/reply packets).

    Optional session fields let callers pass a session decision; when omitted
    the facade derives it from the warm/cold mode and the run's native session
    so the manifest records the actual mode and any downgrade reason.
    """

    role: str
    run_id: str | None = None
    task_id: str | None = None
    # Canonical coordinates: ``cycle_key`` is a display label; ``slice_id`` is
    # the Slice identity. ``workflow_id`` is optional (resolved from run/slice).
    cycle_key: str | None = None
    slice_id: str | None = None
    workflow_id: str | None = None
    stage: str | None = None
    native_session_id: str | None = None
    cic_pending: bool = False
    wake_note: str | None = None
    handoff: str | None = None
    handoff_selected_ids: tuple[int, ...] = ()
    budget_chars: int | None = None
    memo: Any = None
    projection_written: bool = False
    context_hint: str = ""
    task_prefix: str = ""
    body: str = ""
    commit: bool = True
    requested_session_mode: str | None = None
    actual_session_mode: str | None = None
    recovery_point_verified: bool | None = None
    recovery_location: str | None = None
    degrade_reason: str | None = None


@dataclass(frozen=True)
class ContextDeliveryResult:
    """Unified result of one delivery build."""

    path: str
    rendered_text: str
    manifest: ManifestResult
    handoff: HandoffAcknowledgement
    warm: bool = False
    blocked: bool = False
    missing_required: tuple[str, ...] = ()
    fallback_from: str | None = None
    degrade_reason: str | None = None

    @property
    def manifest_id(self) -> int | None:
        return self.manifest.id

    @property
    def manifest_status(self) -> str:
        return self.manifest.status

    @property
    def replaces_body(self) -> bool:
        """The canonical packet always replaces the queued prompt body."""
        return True


@dataclass(frozen=True)
class _SessionInfo:
    requested_mode: str
    actual_mode: str
    recovery_point_verified: bool
    recovery_location: str | None
    degrade_reason: str | None


def _cic_budget() -> int:
    return max(1000, int(config.CIC_COLD_BUDGET_CHARS or 32000))


def _cold(cic_pending: bool) -> bool:
    return context_window_policy.is_cold_delivery(cic_pending)


class ContextDelivery:
    """Deep facade over the canonical Context Packet builder for delivery."""

    def build(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
    ) -> ContextDeliveryResult:
        started = time.perf_counter()
        raw_handoff = str(request.handoff or "")
        has_handoff = bool(raw_handoff)
        handoff_active = bool(raw_handoff.strip())
        cold = _cold(request.cic_pending)
        warm = not cold
        session = self._session_info(conn, request, warm=warm)
        if not warm:
            # #504 read-only Context Preflight: a repairable missing-input
            # address is intercepted before packet build / blocked-manifest
            # write. Hard errors (invalid address/forbidden) still go through
            # the normal fail-closed build+audit path below.
            preflight_result = context_preflight.preflight_context(
                conn, run_id=request.run_id, task_id=request.task_id,
                workflow_id=request.workflow_id, slice_id=request.slice_id,
                stage=request.stage or None, role_slug=request.role)
            if context_preflight.should_intercept(preflight_result):
                raise context_preflight.missing_error(
                    conn, preflight_result, role_slug=request.role)
        try:
            packet = self._build_packet(
                conn, request, warm=warm, handoff_active=handoff_active,
                session=session)
        except context_packet.ContextPacketError as exc:
            self._record_blocked(
                conn, request, exc, warm=warm, session=session)
            raise

        rendered = packet.render()
        manifest = self._write_manifest(conn, request, packet)
        handoff = HandoffAcknowledgement(
            injected=bool(handoff_active),
            pending=bool(has_handoff),
            selected_ids=tuple(
                int(i) for i in (request.handoff_selected_ids or ())),
        )
        result = ContextDeliveryResult(
            path=PATH_CONTEXT_PACKET,
            rendered_text=rendered,
            manifest=manifest,
            handoff=handoff,
            warm=warm,
            blocked=False,
            missing_required=(),
            fallback_from=None,
            degrade_reason=packet.degrade_reason,
        )
        try:
            from .memory_tiers import estimate_tokens
            slo_metrics.note_context_packet(
                path=result.path,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                chars=len(result.rendered_text),
                tokens=estimate_tokens(result.rendered_text),
                blocked=result.blocked,
                missing_required=len(result.missing_required or ()),
                warm=result.warm,
                fallback_from=result.fallback_from,
            )
        except Exception:  # noqa: BLE001 —— telemetry must not break delivery
            pass
        return result

    # ---- session / builder -------------------------------------------------

    @staticmethod
    def _run_native_session(
            conn: sqlite3.Connection, run_id: str | None) -> str | None:
        if not run_id:
            return None
        row = conn.execute(
            "SELECT native_session_id FROM runs WHERE id=?",
            (run_id,)).fetchone()
        if row is None:
            return None
        value = str(row["native_session_id"] or "").strip()
        return value or None

    def _session_info(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            *,
            warm: bool,
    ) -> _SessionInfo:
        native = (str(request.native_session_id or "").strip()
                  or self._run_native_session(conn, request.run_id))
        requested = request.requested_session_mode or (
            "resume" if warm else "fresh")
        if request.actual_session_mode is not None:
            actual = request.actual_session_mode
        elif warm and native:
            actual = "resume"
        else:
            actual = "fresh"
        if request.recovery_point_verified is not None:
            verified = bool(request.recovery_point_verified)
        else:
            verified = bool(actual == "resume" and native)
        location = request.recovery_location
        if location is None and verified:
            location = native
        degrade = request.degrade_reason
        if degrade is None:
            if requested != actual:
                degrade = (
                    f"session_mode_downgraded:{requested}->{actual}")
            elif requested == "resume" and not verified:
                degrade = "recovery_point_unverified"
        return _SessionInfo(
            requested_mode=requested,
            actual_mode=actual,
            recovery_point_verified=verified,
            recovery_location=location,
            degrade_reason=degrade,
        )

    def _build_packet(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            *,
            warm: bool,
            handoff_active: bool,
            session: _SessionInfo,
    ):
        packet = context_packet.build_context_packet(
            conn,
            run_id=request.run_id,
            task_id=request.task_id,
            workflow_id=request.workflow_id,
            slice_id=request.slice_id,
            stage=request.stage or None,
            role_slug=request.role,
            warm=warm,
            wake_note=request.wake_note,
            handoff=(request.handoff if handoff_active else None),
            budget_chars=request.budget_chars,
            requested_session_mode=session.requested_mode,
            actual_session_mode=session.actual_mode,
            recovery_point_verified=session.recovery_point_verified,
            recovery_location=session.recovery_location,
            degrade_reason=session.degrade_reason,
            delivery_input=request.body or None,
        )
        if not warm and request.memo is not None:
            request.memo.flush(conn, commit=False)
        return packet

    # ---- manifest ----------------------------------------------------------

    def _finish_manifest(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            *,
            manifest_id: int | None,
            delivery_status: str,
    ) -> ManifestResult:
        if request.commit:
            conn.commit()
        return ManifestResult(
            id=manifest_id,
            status="recorded" if manifest_id is not None else "disabled",
            kind=PATH_CONTEXT_PACKET,
            delivery_status=delivery_status,
        )

    def _write_manifest(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            packet,
    ) -> ManifestResult:
        return self._finish_manifest(
            conn, request,
            manifest_id=context_packet.record(conn, packet),
            delivery_status="delivered")

    def _record_blocked(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            exc: context_packet.ContextPacketError,
            *,
            warm: bool,
            session: _SessionInfo,
    ) -> None:
        """Persist a blocked manifest + audit row, then re-raise (fail-closed)."""
        address = getattr(exc, "address", None)
        missing = tuple(getattr(exc, "missing", ()) or ())
        forbidden = tuple(getattr(exc, "blocks", ()) or ())
        manifest_id: int | None = None
        if address is not None:
            try:
                blocked_packet = context_packet.ContextPacket(
                    address=address,
                    role_slug=request.role,
                    text="",
                    blocks=(),
                    budget_chars=int(
                        request.budget_chars
                        if request.budget_chars is not None
                        else _cic_budget()),
                    warm=warm,
                    blocked=True,
                    missing_required=missing,
                    requested_session_mode=session.requested_mode,
                    actual_session_mode=session.actual_mode,
                    recovery_point_verified=session.recovery_point_verified,
                    recovery_location=session.recovery_location,
                    degrade_reason=session.degrade_reason or str(exc),
                )
                manifest_id = context_packet.record(conn, blocked_packet)
            except Exception:  # noqa: BLE001 —— 阻断审计失败不掩盖原错误
                manifest_id = None
        try:
            ledger.emit_audit(
                conn, role_slug=request.role, task_id=request.task_id,
                action="context_packet.blocked",
                payload=jdumps({
                    "run_id": request.run_id,
                    "missing": list(missing),
                    "forbidden": list(forbidden),
                    "address_type": getattr(
                        address, "address_type", None),
                    "reason": str(exc),
                    "manifest_id": manifest_id,
                }),
                now=now_iso())
        except Exception:  # noqa: BLE001 —— 审计失败不掩盖原错误
            pass
        if request.commit:
            try:
                conn.commit()
            except Exception:  # noqa: BLE001
                pass


__all__ = [
    "ContextDelivery",
    "ContextDeliveryRequest",
    "ContextDeliveryResult",
    "DELIVERY_PATHS",
    "HandoffAcknowledgement",
    "ManifestResult",
    "PATH_CONTEXT_PACKET",
]
