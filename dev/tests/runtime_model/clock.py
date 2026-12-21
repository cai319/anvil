"""Deterministic fake clock for runtime-model scenarios (#468).

Patch the datetime source, so helpers imported during a scenario see the real
clock again after monkeypatch teardown. Services binding datetime directly are
patched separately.
"""
from __future__ import annotations

import sys
from datetime import datetime as _RealDateTime
from datetime import timedelta, timezone


def _parse_iso(value: str | datetime) -> datetime:
    if isinstance(value, _RealDateTime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            raise ValueError("clock timestamp must not be empty")
        if text[-1] in ("Z", "z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = _RealDateTime.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(f"invalid clock timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


class FakeClock:
    """Mutable UTC clock; monotonic/perf counters advance with it."""

    def __init__(self, start: str | datetime = "2026-01-01T00:00:00+00:00"):
        self._now = _parse_iso(start)
        self._monotonic = 0.0

    def now(self) -> datetime:
        return self._now

    def now_iso(self) -> str:
        return self._now.isoformat()

    def monotonic(self) -> float:
        return self._monotonic

    def perf_counter(self) -> float:
        return self._monotonic

    def advance(self, seconds: float = 0, **kwargs) -> datetime:
        delta = timedelta(seconds=float(seconds), **kwargs)
        self._now = self._now + delta
        self._monotonic += delta.total_seconds()
        return self._now

    def set(self, value: str | datetime) -> datetime:
        self._now = _parse_iso(value)
        return self._now

    def _fake_datetime_class(self):
        clock = self

        class _FakeDateTime(_RealDateTime):
            @classmethod
            def now(cls, tz=None):
                value = clock.now()
                if tz is None:
                    return value.replace(tzinfo=None)
                return value.astimezone(tz)

        return _FakeDateTime

    def install(self, monkeypatch, *, modules=None) -> None:
        """Install this clock into loaded anvil modules via ``monkeypatch``."""
        import anvil.util as util

        fake_datetime = self._fake_datetime_class()
        monkeypatch.setattr(util, "datetime", fake_datetime)
        if modules is None:
            modules = [
                module for name, module in list(sys.modules.items())
                if module is not None
                and (name == "anvil.util"
                     or name.startswith(("anvil.", "anvil_cli.")))
            ]
        for module in modules:
            if getattr(module, "datetime", None) is _RealDateTime:
                monkeypatch.setattr(module, "datetime", fake_datetime)
