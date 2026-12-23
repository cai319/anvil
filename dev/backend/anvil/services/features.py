"""运行时功能开关：默认值来自 config/env，用户覆盖持久化到 settings 表。

只允许修改这里登记的开关；其它配置项（端口、路径、模型窗口等）仍需环境变量
并重启。覆盖值在每次 create_app 初始化时重新应用到 config，因此重启后保留。
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from .. import config, config_registry
from ..util import jdumps, now_iso
from . import ledger

_SETTING_PREFIX = "feature."
logger = logging.getLogger("anvil.features")


@dataclass(frozen=True)
class FeatureFlag:
    key: str
    attr: str
    title: str
    summary: str
    description: str
    category: str
    owner: str = ""
    scope: str = "runtime"
    consumer: str = "anvil.services.features"
    test: str = "tests/api/test_feature_flags.py"
    default: bool = True


def _flags_from_registry() -> tuple[FeatureFlag, ...]:
    flags = []
    for entry in config_registry.feature_entries():
        meta = entry.feature
        assert meta is not None
        flags.append(FeatureFlag(
            key=meta.key, attr=entry.attr, title=meta.title,
            summary=meta.summary, description=meta.description,
            category=meta.category, owner=entry.owner, scope=entry.scope,
            consumer=entry.consumer, test=entry.test,
            default=bool(getattr(config, entry.attr, entry.default))))
    return tuple(flags)


# Single source: anvil.config_registry. Feature toggles are runtime-scoped
# entries with FeatureMeta metadata; owner/scope/consumer/test come from the
# same typed registry as every ANVIL_* configuration entry.
FLAGS: tuple[FeatureFlag, ...] = _flags_from_registry()

_BY_KEY = {flag.key: flag for flag in FLAGS}
# 进程启动时的默认值（来自环境变量/config）；用户覆盖在 DB settings 中。
_BASE_VALUES = {flag.attr: bool(getattr(config, flag.attr)) for flag in FLAGS}


def _bool(raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _setting_key(flag: FeatureFlag) -> str:
    return f"{_SETTING_PREFIX}{flag.key}"


_LESSON_MODE_KEY = "lesson_consolidation_enforce"


def _sync_lesson_mode(enabled: bool | None = None) -> None:
    """Keep the env-style mode string in step with the boolean UI flag."""
    if _LESSON_MODE_KEY not in _BY_KEY:
        return
    value = (bool(getattr(config, "LESSON_CONSOLIDATION_ENFORCE"))
             if enabled is None else enabled)
    config.LESSON_CONSOLIDATION_MODE = "enforce" if value else "shadow"


def _stored_values(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT key, value FROM settings WHERE key LIKE ?",
        (f"{_SETTING_PREFIX}%",)).fetchall()
    return {str(row["key"])[len(_SETTING_PREFIX):]: str(row["value"]) for row in rows}


def _flag_payload(flag: FeatureFlag, *, value: bool, overridden: bool,
                  meta: dict | None = None) -> dict:
    return {
        "key": flag.key,
        "title": flag.title,
        "summary": flag.summary,
        "description": flag.description,
        "category": flag.category,
        "owner": flag.owner,
        "scope": flag.scope,
        "consumer": flag.consumer,
        "test": flag.test,
        "config_attr": flag.attr,
        "value": value,
        "default": _BASE_VALUES[flag.attr],
        "overridden": overridden,
        "meta": dict(meta or {}),
    }


def _flag_meta(conn: sqlite3.Connection, flag: FeatureFlag) -> dict:
    """Small read-only counters shown next to a flag in the tooling page."""
    if flag.key == _LESSON_MODE_KEY:
        try:
            from . import lesson_consolidation
            return lesson_consolidation.consolidation_stats(conn)
        except Exception:  # noqa: BLE001 —— 计数失败不能阻断开关页
            logger.exception("failed to read lesson consolidation stats")
    return {}


def list_flags(conn: sqlite3.Connection) -> list[dict]:
    stored = _stored_values(conn)
    result = []
    for flag in FLAGS:
        overridden = flag.key in stored
        value = _bool(stored[flag.key]) if overridden else bool(getattr(config, flag.attr))
        result.append(_flag_payload(
            flag, value=value, overridden=overridden,
            meta=_flag_meta(conn, flag)))
    return result


def set_flag(conn: sqlite3.Connection, key: str, value: object, *,
             actor: str = "human") -> dict:
    return set_flags(conn, [key], value, actor=actor)[0]


def set_flags(conn: sqlite3.Connection, keys: list[str], value: object, *,
              actor: str = "human") -> list[dict]:
    """Persist all overrides and audits before exposing the new settings."""
    enabled = _bool(value)
    flags = []
    for key in dict.fromkeys(keys):
        if key not in _BY_KEY:
            raise LookupError(key)
        flags.append(_BY_KEY[key])
    try:
        for flag in flags:
            _write_override(conn, flag, enabled, actor)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    for flag in flags:
        setattr(config, flag.attr, enabled)
    _sync_lesson_mode()
    return [_flag_payload(flag, value=enabled,
                          overridden=enabled != _BASE_VALUES[flag.attr],
                          meta=_flag_meta(conn, flag)) for flag in flags]


def _write_override(conn, flag, enabled: bool, actor: str) -> None:
    key = flag.key
    previous = bool(getattr(config, flag.attr))
    default = _BASE_VALUES[flag.attr]
    now = now_iso()
    # 切换回默认值等价于恢复默认：删除持久化覆盖，避免“值已回默认但
    # overridden 仍为 true”的隐性状态。
    restored_default = enabled == default
    if restored_default:
        conn.execute("DELETE FROM settings WHERE key=?", (_setting_key(flag),))
    else:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (_setting_key(flag), "1" if enabled else "0", now))
    ledger.emit_audit(
        conn, role_slug=actor,
        task_id=None,
        action="feature.toggle",
        payload=jdumps({
            "key": key, "value": enabled, "previous": previous,
            "restored_default": restored_default,
        }),
        now=now)
    logger.info(
        "feature toggle actor=%s key=%s previous=%s value=%s restored_default=%s",
        actor, key, previous, enabled, restored_default)


def reset_flag(conn: sqlite3.Connection, key: str, *,
               actor: str = "human") -> dict:
    flag = _BY_KEY.get(key)
    if flag is None:
        raise LookupError(key)
    default = _BASE_VALUES[flag.attr]
    conn.execute("DELETE FROM settings WHERE key=?", (_setting_key(flag),))
    setattr(config, flag.attr, default)
    _sync_lesson_mode()
    ledger.emit_audit(
        conn, role_slug=actor,
        task_id=None,
        action="feature.reset",
        payload=jdumps({"key": key, "value": default}),
        now=now_iso())
    conn.commit()
    logger.info("feature reset actor=%s key=%s value=%s", actor, key, default)
    return _flag_payload(flag, value=default, overridden=False,
                         meta=_flag_meta(conn, flag))


def validate_stored_keys(conn: sqlite3.Connection) -> list[str]:
    """Validate persisted feature overrides and return removed keys to purge.

    Unknown keys fail closed with an actionable error; known removed switches
    (shadow/no-op/deprecated) are migrated away by deleting their setting row.
    """
    stored = _stored_values(conn)
    removed: list[str] = []
    unknown: list[str] = []
    for key in sorted(stored):
        if key in _BY_KEY:
            continue
        if key in config_registry.REMOVED_FEATURE_KEYS:
            removed.append(key)
        else:
            unknown.append(key)
    if unknown:
        raise config_registry.ConfigValidationError([
            f"unknown persisted feature flag feature.{key}; register it in "
            f"anvil.config_registry or remove the settings row"
            for key in unknown])
    return removed


def apply_overrides(conn: sqlite3.Connection) -> None:
    """启动时把持久化覆盖应用到 config；没有覆盖的开关恢复 env 默认值。"""
    removed = validate_stored_keys(conn)
    if removed:
        for key in removed:
            conn.execute("DELETE FROM settings WHERE key=?",
                         (f"{_SETTING_PREFIX}{key}",))
            logger.warning(
                "removed deprecated feature setting feature.%s: %s",
                key, config_registry.REMOVED_FEATURE_KEYS[key])
        conn.commit()
    stored = _stored_values(conn)
    for flag in FLAGS:
        if flag.key in stored:
            setattr(config, flag.attr, _bool(stored[flag.key]))
        else:
            setattr(config, flag.attr, _BASE_VALUES[flag.attr])
    _sync_lesson_mode()


def reset_runtime() -> None:
    """测试/维护用：把当前进程的开关恢复到启动默认值（不写 DB）。"""
    for flag in FLAGS:
        setattr(config, flag.attr, _BASE_VALUES[flag.attr])
    _sync_lesson_mode()
