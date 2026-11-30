"""T46（#103）contract：公开 HTTP 响应只暴露 ``cycle_key``。

数据库仍双写 ``slice_key`` 一个 release（见 ``db.py``）；这里只在公开边界把
旧字段拿掉，避免内部兼容列泄漏到 API/CLI/前端。对缺失 ``cycle_key`` 的旧行，
用同义旧字段补出 ``cycle_key``（读取回退），保证旧 workflow 仍可运行。
"""
from __future__ import annotations

# legacy 字段 -> 公开的 cycle 字段（``source_`` 用于派遣/委派血缘）。
_CYCLE_ALIASES = {
    "slice_key": "cycle_key",
    "source_slice_key": "source_cycle_key",
    "current_slice_key": "current_cycle_key",
    "context_slice_key": "context_cycle_key",
}


def strip_deprecated_cycle_fields(value):
    """递归移除旧字段，并在缺失时把值提升到对应的 ``*cycle_key``。

    - ``{"slice_key": "A", "cycle_key": None}`` -> ``{"cycle_key": "A"}``
    - 已双写的行只保留 ``cycle_key``，不改变其值。
    """
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in _CYCLE_ALIASES:
                continue
            out[key] = strip_deprecated_cycle_fields(item)
        for legacy, public in _CYCLE_ALIASES.items():
            if legacy not in value:
                continue
            if not out.get(public):
                out[public] = value[legacy]
        return out
    if isinstance(value, list):
        return [strip_deprecated_cycle_fields(item) for item in value]
    return value
