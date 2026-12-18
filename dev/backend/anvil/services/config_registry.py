"""Service-layer facade for :mod:`anvil.config_registry`.

The typed registry is core-layer data so ``config`` can consult it without an
upward import; services and API handlers may import it from either location.
"""
from __future__ import annotations

from .. import config_registry as _registry
from ..config_registry import (
    ALL_ENTRIES,
    CONFIG_ENTRIES,
    FEATURE_ENTRIES,
    PROFILE_ENV,
    PROFILE_NOTES,
    PROFILES,
    REGISTRY,
    REMOVED_ENTRIES,
    REMOVED_FEATURE_KEYS,
    ConfigEntry,
    ConfigValidationError,
    FeatureMeta,
    RemovedEntry,
    active_profile,
    config_entries,
    default_for,
    encode_default,
    entry_for_attr,
    entry_for_env,
    entry_for_flag,
    entries,
    feature_entries,
    get,
    profile_override,
    profiles,
    render_config_doc,
    render_doc,
    render_markdown,
    removed_entries,
    validate,
    validate_config,
    validate_env,
)

__all__ = [
    "ALL_ENTRIES", "CONFIG_ENTRIES", "FEATURE_ENTRIES", "PROFILE_ENV",
    "PROFILE_NOTES", "PROFILES", "REGISTRY", "REMOVED_ENTRIES",
    "REMOVED_FEATURE_KEYS", "ConfigEntry", "ConfigValidationError",
    "FeatureMeta", "RemovedEntry", "active_profile", "config_entries",
    "default_for", "encode_default", "entry_for_attr", "entry_for_env",
    "entry_for_flag", "entries", "feature_entries", "get",
    "profile_override", "profiles", "render_config_doc", "render_doc",
    "render_markdown", "removed_entries", "validate", "validate_config",
    "validate_env",
]


def __getattr__(name: str):
    return getattr(_registry, name)
