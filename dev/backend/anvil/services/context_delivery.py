"""``ContextDelivery`` facade: build one delivery context package.

The facade owns the "build for delivery" seam that previously lived as
flag-driven branches in ``delivery_queue``:

* select and invoke one of the three existing builders (v1.8x
  ``context_packet``, ``context_assembler``, legacy ``_build_cic``) with the
  current flags/defaults unchanged;
* inject the bounded ``handoff_pending`` text exactly once;
* write exactly one manifest row via ``context_manifest.record`` and return
  its id/status;
* return a unified result object (rendered text + manifest result + handoff
  acknowledgement).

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
from . import (
    context_assembler,
    context_manifest,
    context_packet,
    context_window_policy,
    ledger,
)
from .context_engine import build_cic_payload


PATH_CONTEXT_PACKET = "context_packet"
PATH_CONTEXT_ASSEMBLER = "context_assembler"
PATH_LEGACY = "legacy"
DELIVERY_PATHS = (PATH_CONTEXT_PACKET, PATH_CONTEXT_ASSEMBLER, PATH_LEGACY)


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
    ``task_prefix`` are the legacy prefix pieces computed by the queue; the
    facade owns handoff injection and text composition so callers do not
    concatenate ``handoff_pending`` themselves. ``body`` is the rendered
    queued prompt/body appended for legacy paths (packet/assembler paths
    replace it, matching ``ContextDeliveryResult.replaces_body``).
    """

    role: str
    run_id: str | None = None
    task_id: str | None = None
    # Canonical coordinates: ``cycle_key`` is legacy cycle scope (passed to
    # legacy builders and recorded in the legacy manifest ``slice_key``
    # column); ``slice_id`` is the Slice identity.
    cycle_key: str | None = None
    slice_id: str | None = None
    stage: str | None = None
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

    @property
    def manifest_id(self) -> int | None:
        return self.manifest.id

    @property
    def manifest_status(self) -> str:
        return self.manifest.status

    @property
    def replaces_body(self) -> bool:
        """Whether ``rendered_text`` already replaced the queued prompt body."""
        return self.path in (PATH_CONTEXT_PACKET, PATH_CONTEXT_ASSEMBLER)


@dataclass
class _Candidate:
    path: str
    text: str
    packet: Any = None
    legacy_manifest: dict | None = None
    handoff_embedded: bool = False
    replaces_body: bool = False
    blocked: bool = False
    missing_required: tuple[str, ...] = ()
    fallback_from: str | None = None


def _cic_budget() -> int:
    return max(1000, int(config.CIC_COLD_BUDGET_CHARS or 32000))


def _cold(cic_pending: bool) -> bool:
    return context_window_policy.is_cold_delivery(cic_pending)


def _legacy_packet_manifest(
        request: ContextDeliveryRequest,
        kind: str = "legacy") -> dict:
    return {
        "kind": kind,
        "budget_chars": _cic_budget(),
        "total_chars": None,  # filled from the final context text
        "blocks": [],
        "slice_key": request.cycle_key,
    }


class ContextDelivery:
    """Deep facade over the three context builders for delivery."""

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
        if cold:
            candidate = self._build_cold(conn, request, handoff_active)
        else:
            candidate = self._build_warm(conn, request, handoff_active)

        if handoff_active and not candidate.handoff_embedded:
            candidate.text = self._inject_handoff(candidate, raw_handoff)

        rendered = (
            candidate.text
            if candidate.replaces_body else candidate.text + request.body)

        manifest = self._write_manifest(conn, request, candidate)
        handoff = HandoffAcknowledgement(
            injected=bool(handoff_active),
            pending=bool(has_handoff),
            selected_ids=tuple(
                int(i) for i in (request.handoff_selected_ids or ())),
        )
        result = ContextDeliveryResult(
            path=candidate.path,
            rendered_text=rendered,
            manifest=manifest,
            handoff=handoff,
            warm=not cold,
            blocked=candidate.blocked,
            missing_required=candidate.missing_required,
            fallback_from=candidate.fallback_from,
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

    # ---- selection + internal adapters -----------------------------------

    def _build_cold(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            handoff_active: bool,
    ) -> _Candidate:
        blocked = False
        missing: tuple[str, ...] = ()
        fallback_from: str | None = None

        if getattr(config, "CONTEXT_PACKET_V18X", False) and request.slice_id:
            try:
                return self._adapter_context_packet(
                    conn, request, warm=False, handoff_active=handoff_active)
            except context_packet.MissingRequiredInput as exc:
                # Preserve the blocked audit trail, but record only the final
                # delivered path's manifest (one row per delivery).
                missing = tuple(exc.missing or ())
                blocked = True
                fallback_from = PATH_CONTEXT_PACKET
                self._audit_blocked(conn, request, missing)

        stage = self._assembler_stage(conn, request, warm=False)
        if stage:
            candidate = self._adapter_context_assembler(
                conn, request, warm=False, stage=stage,
                handoff_active=handoff_active)
        else:
            candidate = self._adapter_legacy_cold(conn, request)
        candidate.blocked = blocked
        candidate.missing_required = missing
        candidate.fallback_from = fallback_from
        return candidate

    def _build_warm(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            handoff_active: bool,
    ) -> _Candidate:
        if not request.run_id:
            return self._adapter_legacy_warm(conn, request)

        has_native_session = self._has_native_session(
            conn, request.run_id)

        if (getattr(config, "CONTEXT_PACKET_V18X", False)
                and request.slice_id and has_native_session):
            try:
                return self._adapter_context_packet(
                    conn, request, warm=True,
                    handoff_active=handoff_active)
            except Exception:  # noqa: BLE001 —— 回退旧增量包
                pass

        stage = self._assembler_stage(conn, request, warm=True)
        if (stage and context_window_policy.delivery_mode(
                cic_pending=False,
                has_native_session=has_native_session)
                == context_window_policy.WARM):
            return self._adapter_context_assembler(
                conn, request, warm=True, stage=stage,
                handoff_active=handoff_active)
        return self._adapter_legacy_warm(conn, request)

    @staticmethod
    def _assembler_stage(
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            *,
            warm: bool,
    ) -> str | None:
        if not (request.run_id
                and getattr(config, "CONTEXT_ASSEMBLER_V2", True)):
            return None
        stage = context_assembler.packet_stage_for_run(
            conn, request.run_id)
        if (warm and stage is None and request.task_id
                and getattr(config, "WARM_DELTA_GENERIC", False)):
            stage = context_assembler.warm_packet_stage_for_run(
                conn, request.run_id)
        return stage

    @staticmethod
    def _has_native_session(
            conn: sqlite3.Connection, run_id: str | None) -> bool:
        if not run_id:
            return False
        row = conn.execute(
            "SELECT native_session_id FROM runs WHERE id=?",
            (run_id,)).fetchone()
        return row is not None and bool(row["native_session_id"])

    # ---- adapters --------------------------------------------------------

    @staticmethod
    def _adapter_context_packet(
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            *,
            warm: bool,
            handoff_active: bool,
    ) -> _Candidate:
        packet = context_packet.build_context_packet(
            conn, run_id=request.run_id, task_id=request.task_id,
            role_slug=request.role, slice_id=request.slice_id,
            stage=request.stage or None, warm=warm,
            wake_note=request.wake_note,
            handoff=(request.handoff if (warm and handoff_active) else None),
            budget_chars=request.budget_chars)
        if not warm and request.memo is not None:
            request.memo.flush(conn, commit=False)
        return _Candidate(
            path=PATH_CONTEXT_PACKET,
            text=packet.render(),
            packet=packet,
            handoff_embedded=bool(warm and handoff_active),
            replaces_body=True,
            blocked=bool(getattr(packet, "blocked", False)),
            missing_required=tuple(getattr(packet, "missing_required", ()) or ()),
        )

    @staticmethod
    def _adapter_context_assembler(
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            *,
            warm: bool,
            stage: str,
            handoff_active: bool,
    ) -> _Candidate:
        dedupe = bool(
            (not warm) and request.projection_written
            and getattr(config, "CONTEXT_PACKET_DEDUPE", False))
        kwargs = dict(
            run_id=request.run_id, role=request.role,
            task_id=request.task_id, stage=stage, warm=warm,
            slice_key=request.cycle_key,
            wake_note=request.wake_note, memo=request.memo,
            handoff=(request.handoff if (warm and handoff_active) else None),
            budget_chars=request.budget_chars)
        if warm:
            kwargs["slice_id"] = request.slice_id
        else:
            kwargs["dedupe_projection"] = dedupe
        packet = context_assembler.build_wake_packet(conn, **kwargs)
        if not warm and request.memo is not None:
            request.memo.flush(conn, commit=False)
        return _Candidate(
            path=PATH_CONTEXT_ASSEMBLER,
            text=packet.render(),
            packet=packet,
            handoff_embedded=bool(warm and handoff_active),
            replaces_body=True,
        )

    @staticmethod
    def _adapter_legacy_cold(
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
    ) -> _Candidate:
        cic_text, budget_chars, blocks = build_cic_payload(
            conn, request.role, request.task_id,
            run_id=request.run_id, slice_key=request.cycle_key,
            memo=request.memo, slice_id=request.slice_id)
        text = cic_text + "\n\n" + request.task_prefix
        return _Candidate(
            path=PATH_LEGACY,
            text=text,
            legacy_manifest={
                "kind": "cic",
                "budget_chars": budget_chars,
                "total_chars": len(cic_text),
                "blocks": blocks,
                "slice_key": request.cycle_key,
            },
            replaces_body=False,
        )

    @staticmethod
    def _adapter_legacy_warm(
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
    ) -> _Candidate:
        return _Candidate(
            path=PATH_LEGACY,
            text=request.context_hint + request.task_prefix,
            legacy_manifest=_legacy_packet_manifest(request),
            replaces_body=False,
        )

    # ---- shared post-processing ------------------------------------------

    @staticmethod
    def _inject_handoff(
            candidate: _Candidate,
            handoff: str,
    ) -> str:
        """Inject pending handoff exactly once for paths without native support."""
        if candidate.path == PATH_LEGACY:
            # Legacy prefix already concatenated handoff + context hint +
            # task prefix before this facade existed; preserve that layout.
            return handoff + candidate.text
        if not candidate.text:
            return handoff.strip()
        return handoff.strip() + "\n\n" + candidate.text

    def _finish_manifest(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            *,
            manifest_id: int | None,
            kind: str,
            delivery_status: str,
    ) -> ManifestResult:
        if request.commit:
            conn.commit()
        return ManifestResult(
            id=manifest_id,
            status="recorded" if manifest_id is not None else "disabled",
            kind=kind,
            delivery_status=delivery_status,
        )

    def _write_manifest(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            candidate: _Candidate,
    ) -> ManifestResult:
        if candidate.path == PATH_CONTEXT_PACKET:
            return self._finish_manifest(
                conn, request,
                manifest_id=context_packet.record(conn, candidate.packet),
                kind="context_packet",
                delivery_status=(
                    "blocked" if candidate.blocked else "delivered"))
        if candidate.path == PATH_CONTEXT_ASSEMBLER:
            return self._finish_manifest(
                conn, request,
                manifest_id=context_assembler.record_packet(
                    conn, candidate.packet),
                kind="packet",
                delivery_status="delivered")
        info = candidate.legacy_manifest or _legacy_packet_manifest(request)
        kind = str(info.get("kind") or "legacy")
        total_chars = info.get("total_chars")
        if total_chars is None:
            total_chars = len(candidate.text)
        try:
            manifest_id = context_manifest.record(
                conn, run_id=request.run_id, role_slug=request.role,
                task_id=request.task_id, slice_key=request.cycle_key,
                kind=kind, budget_chars=int(info.get("budget_chars")
                                            or _cic_budget()),
                total_chars=int(total_chars),
                blocks=list(info.get("blocks") or []))
            return self._finish_manifest(
                conn, request, manifest_id=manifest_id, kind=kind,
                delivery_status="delivered")
        except Exception:  # noqa: BLE001 —— legacy manifest 失败不影响投递
            return ManifestResult(
                id=None, status="failed", kind=kind,
                delivery_status="delivered")

    def _audit_blocked(
            self,
            conn: sqlite3.Connection,
            request: ContextDeliveryRequest,
            missing: tuple[str, ...],
    ) -> None:
        try:
            ledger.emit_audit(
                conn, role_slug=request.role, task_id=request.task_id,
                action="context_packet.blocked",
                payload=jdumps({
                    "run_id": request.run_id,
                    "missing": list(missing),
                }),
                now=now_iso())
            if request.commit:
                conn.commit()
        except Exception:  # noqa: BLE001 —— 审计失败不阻断投递
            pass


__all__ = [
    "ContextDelivery",
    "ContextDeliveryRequest",
    "ContextDeliveryResult",
    "DELIVERY_PATHS",
    "HandoffAcknowledgement",
    "ManifestResult",
    "PATH_CONTEXT_ASSEMBLER",
    "PATH_CONTEXT_PACKET",
    "PATH_LEGACY",
]
