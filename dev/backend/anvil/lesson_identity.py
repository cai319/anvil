"""Deterministic identity for shared lessons (core layer).

The exact identity of a lesson is a hash of its normalized content plus the
canonical structured fields. The title and tags are deliberately excluded:
two cards that teach the same thing with different headlines are the same
exact lesson. ``dedup_key`` scopes the fingerprint to a repo so the same
experience can live in two repos, while a partial unique index rejects a
second exact duplicate inside one repo.

This module lives in the core layer (not ``services``) so the schema
migration can backfill fingerprints without importing the service layer.
"""
from __future__ import annotations

import hashlib
import json
import re

_WS = re.compile(r"\s+")


def _has_value(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " ".join(_text(item) for item in value if _text(item))
    if isinstance(value, dict):
        return " ".join(
            f"{key} {_text(val)}" for key, val in value.items() if _text(val))
    return str(value).strip()


def normalize_text(value) -> str:
    """Casefold + whitespace normalization used for the exact identity."""
    return _WS.sub(" ", _text(value).casefold()).strip()


def canonical_fields(fields: dict | None) -> dict:
    """Shared lessons use insight ``counterexamples``; ``exclusions`` aliases it."""
    if not isinstance(fields, dict):
        return {}
    out = {str(k): v for k, v in fields.items() if _has_value(v)}
    if not out.get("counterexamples") and out.get("exclusions"):
        out["counterexamples"] = out["exclusions"]
    out.pop("exclusions", None)
    return out


def _normalize_value(value):
    if isinstance(value, str):
        return normalize_text(value)
    if isinstance(value, (list, tuple)):
        return [_normalize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _normalize_value(v) for k, v in value.items()}
    return value


def fingerprint(content: str | None, fields: dict | None = None) -> str:
    """SHA1 over normalized content + canonical fields (field order irrelevant)."""
    canonical = canonical_fields(fields)
    material = json.dumps(
        {
            "content": normalize_text(content),
            "fields": {
                key: _normalize_value(value)
                for key, value in canonical.items()
            },
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha1(material.encode("utf-8")).hexdigest()


def normalize_repo(repo: str | None) -> str:
    return str(repo or "").strip() or "shared"


def dedup_key(repo: str | None, fingerprint_value: str) -> str:
    """Repo-scoped exact key; the partial unique index is on ``(repo, dedup_key)``."""
    return f"{normalize_repo(repo)}:{fingerprint_value}"


def identity(repo: str | None, content: str | None,
             fields: dict | None = None) -> tuple[str, str]:
    """Return ``(fingerprint, dedup_key)`` for one lesson's content."""
    fp = fingerprint(content, fields)
    return fp, dedup_key(repo, fp)
