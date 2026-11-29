"""标准 artifact-sync 委派模板（#38）。

约定：委派只同步 design/evidence 产物，用共享分支 commit 与文件 sha256 作
验收证据，不得修改 AC 或源码，并带 TTL；负责人不能自验收（由验收端点统一
执行）。直接创建（父 step 角色）与 PM 结构化请求都调用 :func:`resolve`
套用同一份默认值，保证两条路径字段对齐、默认约束一致。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..util import ConflictError

TEMPLATE_NAME = "artifact-sync"
DEFAULT_TTL_SECONDS = 24 * 3600
SCOPE_ROOTS = ("design/", "evidence/")
DEFAULT_SCOPE_PATHS = list(SCOPE_ROOTS)
DEFAULT_ACCEPTANCE = [
    "提交共享分支 commit 与文件 sha256 指纹作为证据",
    "仅同步 design/evidence 产物；不改 AC、不修改源码",
]
CONSTRAINTS = ("不改 AC", "不修改源码")


def _scope_path(path: str) -> str:
    p = str(path or "").strip()
    if not p:
        raise ConflictError("artifact-sync scope path must not be empty")
    if p.startswith("/") or ".." in p.split("/"):
        raise ConflictError(
            f"artifact-sync scope must be a safe relative path: {p!r}")
    if not any(p == root.rstrip("/") or p.startswith(root) for root in SCOPE_ROOTS):
        raise ConflictError(
            f"artifact-sync only allows design/evidence scope; got {p!r} "
            "(source and AC changes are out of scope)")
    return p


def _ttl_seconds(ttl: int | str | None) -> int:
    if ttl is None:
        return DEFAULT_TTL_SECONDS
    try:
        seconds = int(ttl)
    except (TypeError, ValueError) as exc:
        raise ConflictError(
            f"ttl must be an integer number of seconds: {ttl!r}") from exc
    if seconds <= 0:
        raise ConflictError("ttl must be a positive number of seconds")
    return seconds


def resolve(
    *,
    scope_paths: list[str] | None = None,
    acceptance: list[str] | None = None,
    ttl: int | None = None,
    due_at: str | None = None,
) -> dict:
    """套用 artifact-sync 默认值并强制约束；返回 payload 可用的字段。"""
    scope = [_scope_path(p) for p in (scope_paths or [])]
    if not scope:
        scope = list(DEFAULT_SCOPE_PATHS)
    merged_acceptance = list(DEFAULT_ACCEPTANCE)
    for item in acceptance or []:
        text = str(item or "").strip()
        if text and text not in merged_acceptance:
            merged_acceptance.append(text)

    if due_at:
        resolved_due = str(due_at).strip()
        resolved_ttl = None
    else:
        resolved_ttl = _ttl_seconds(ttl)
        resolved_due = (
            datetime.now(timezone.utc) + timedelta(seconds=resolved_ttl)
        ).isoformat()
    return {
        "template": TEMPLATE_NAME,
        "scope_paths": scope,
        "acceptance": merged_acceptance,
        "ttl": resolved_ttl,
        "due_at": resolved_due,
    }
