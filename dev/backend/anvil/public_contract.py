"""v1.71 contract（#181）：公开 HTTP 响应只暴露 ``cycle_key``。

应用读路径已经只读 ``cycle_key``（回填完成）；这里只在公开边界删除残留的
legacy 字段，避免 DB 兼容列泄漏到 API/CLI/前端。**不再从旧字段合成**
``cycle_key`` —— 旧行在升级时已完成回填。
"""
from __future__ import annotations

# v1.71 #182：输入边界收到 legacy ``slice_key`` 时的稳定迁移提示。
LEGACY_CYCLE_INPUT_HINT = (
    "legacy slice_key input is no longer accepted; send cycle_key instead "
    "(migration: rename slice_key to cycle_key)"
)

# 仅用于移除；不做 legacy -> cycle 的提升。
_LEGACY_CYCLE_FIELDS = frozenset({
    "slice_key",
    "source_slice_key",
    "current_slice_key",
    "context_slice_key",
})


def strip_deprecated_cycle_fields(value):
    """递归移除 legacy cycle 字段，不做任何提升。

    - ``{"slice_key": "A", "cycle_key": None}`` -> ``{"cycle_key": None}``
    - ``{"slice_key": "A"}`` -> ``{}``（不回填 cycle_key）
    """
    if isinstance(value, dict):
        return {
            key: strip_deprecated_cycle_fields(item)
            for key, item in value.items()
            if key not in _LEGACY_CYCLE_FIELDS
        }
    if isinstance(value, list):
        return [strip_deprecated_cycle_fields(item) for item in value]
    return value
