"""SSE 事件流（§10 /api/v1/events）+ 极简进程内事件总线。

同步代码（端点/调度器线程）通过 `publish()` 广播；每个 SSE 连接持有一个**有界**
`asyncio.Queue` 订阅，由 `call_soon_threadsafe` 从任意线程投递。生成器用异步等待
代替 1 秒轮询，空闲时只发 keep-alive。

背压策略（v1.70 P1-4 / #156）：
- 每订阅队列有上限（默认 256），慢客户端不会导致内存增长；
- `tick` 在未消费前合并为一条（状态刷新信号幂等），溢出时淘汰最旧消息保证可达；
- 非 tick 消息在队列满时直接丢弃并计数；
- `stats()` 暴露订阅数、队列深度、丢弃/合并计数。
"""
from __future__ import annotations

import asyncio
import json
import threading

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from .. import config, perf_metrics
from ..deps import Auth, close_request_conn, get_auth, get_event_auth
from ..event_catalog import EVENT_SCHEMA_VERSION
from ..util import now_iso

from ..api_models import ContractRouter

router = ContractRouter()

_KEEPALIVE_SECONDS = 15
_LEGACY_TICK_SECONDS = 5.0
_DEFAULT_QUEUE_MAXSIZE = 256

# Task SSE revisions (#450). Wall-clock ISO strings can repeat on platforms with
# a coarse system clock (Windows ~15.6 ms), so a mutation and its publish can
# carry the same timestamp as tasks.updated_at. The frontend only refreshes on
# a strictly newer revision; append a process-monotonic suffix to keep every
# published event strictly newer than the task row it describes.
_task_version_lock = threading.Lock()
_task_version_seq = 0
_task_version_base = ""


def _event_driven() -> bool:
    """v1.70 rollback flag: event-driven SSE (default) vs legacy 5s tick."""
    return bool(getattr(config, "SSE_EVENT_DRIVEN", True))


def _event_json(topic: str, payload: dict | None = None) -> str:
    """Serialize one SSE envelope with the published event schema version."""
    if topic == "connected":
        phase = perf_metrics.scheduler_stalled_phase()
        if phase:
            payload = {**(payload or {}), "stalled_phase": phase}
    return json.dumps(
        {"topic": topic, "payload": payload or {},
         "event_schema_version": EVENT_SCHEMA_VERSION, "at": now_iso()},
        ensure_ascii=False,
    )


def _tick_health(text: str) -> str:
    # Read at delivery, not publication. Queue coalescing may have kept a
    # pre-stall tick while dropping the watchdog's refresh signal.
    phase = perf_metrics.scheduler_stalled_phase()
    if not phase:
        return text
    event = json.loads(text)
    event["payload"]["stalled_phase"] = phase
    return json.dumps(event, ensure_ascii=False)


def _timeout_frame(event_driven: bool) -> str:
    """Payload emitted when no queued event arrives within the stream timeout.

    Event-driven mode sends a keep-alive comment. The legacy path sends an
    unconditional ``tick`` event every ``_LEGACY_TICK_SECONDS`` (v1.69).
    """
    if event_driven:
        return ": keep-alive\n\n"
    return f"data: {_tick_health(_event_json('tick'))}\n\n"

_guard = threading.Lock()
_subscribers: set["_Subscription"] = set()

# 进程级累计计数：订阅断开后仍可读，便于发现“慢客户端被丢弃了多少”。
_counter_lock = threading.Lock()
_published_total = 0
_dropped_total = 0
_coalesced_total = 0


class _Subscription:
    """单个 SSE 连接的订阅：有界 asyncio 队列 + tick 合并状态。

    `offer()` 只会运行在订阅所属事件循环线程（经 `call_soon_threadsafe` 调度）；
    队列的消费也发生在线程，因此 `_tick_pending` 无需额外加锁。
    """

    __slots__ = ("loop", "queue", "_tick_pending")

    def __init__(self, loop: asyncio.AbstractEventLoop, maxsize: int) -> None:
        self.loop = loop
        self.queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue(maxsize=maxsize)
        self._tick_pending = False

    def offer(self, topic: str, text: str) -> None:
        global _dropped_total, _coalesced_total
        if topic == "tick":
            if self._tick_pending:
                with _counter_lock:
                    _coalesced_total += 1
                return
            self._tick_pending = True
            if self.queue.full():
                # 刷新信号优先：淘汰最旧事件，避免慢客户端永远收不到 tick。
                try:
                    self.queue.get_nowait()
                    with _counter_lock:
                        _dropped_total += 1
                except asyncio.QueueEmpty:  # pragma: no cover —— full 后不应为空
                    pass
            self.queue.put_nowait((topic, text))
            return
        if self.queue.full():
            with _counter_lock:
                _dropped_total += 1
            return
        self.queue.put_nowait((topic, text))

    async def get(self, timeout: float | None = None) -> str:
        if timeout is None:
            topic, text = await self.queue.get()
        else:
            topic, text = await asyncio.wait_for(self.queue.get(), timeout)
        if topic == "tick":
            self._tick_pending = False
            return _tick_health(text)
        return text

    def get_nowait(self) -> str | None:
        try:
            topic, text = self.queue.get_nowait()
        except asyncio.QueueEmpty:
            return None
        if topic == "tick":
            self._tick_pending = False
            return _tick_health(text)
        return text

    def close(self) -> None:
        unsubscribe(self)


def subscribe(maxsize: int | None = None) -> _Subscription:
    """注册一个订阅；必须在事件循环内调用（SSE 生成器所在循环）。

    事件驱动模式（默认）使用有界队列；旧路径（``SSE_EVENT_DRIVEN=False``）
    使用 ``maxsize=0`` 的无界队列，等价于 v1.69 行为。
    """
    loop = asyncio.get_running_loop()
    if not _event_driven():
        maxsize = 0
    elif maxsize is None:
        maxsize = int(getattr(config, "SSE_QUEUE_MAX_SIZE", _DEFAULT_QUEUE_MAXSIZE))
    sub = _Subscription(loop, max(0, int(maxsize)))
    with _guard:
        _subscribers.add(sub)
    return sub


def unsubscribe(sub: _Subscription) -> None:
    with _guard:
        _subscribers.discard(sub)


def publish(topic: str, payload: dict | None = None) -> None:
    """线程安全地广播一条事件。topic 与设计 §11.2 一致（task/run/activity/cost/proposal）。"""
    global _published_total
    msg = _event_json(topic, payload)
    with _guard:
        subs = list(_subscribers)
        with _counter_lock:
            _published_total += 1
    for sub in subs:
        try:
            sub.loop.call_soon_threadsafe(sub.offer, topic, msg)
        except RuntimeError:
            # 订阅方事件循环已关闭：清理，避免保留死订阅。
            unsubscribe(sub)


def publish_task(conn, payload: dict | None = None, *, tid: str | None = None,
                 version: str | int | None = None) -> None:
    """Broadcast a task event with canonical ``task_id`` and a revision stamp (#450).

    Existing payloads only carried ``id``; the frontend refresh coordinator
    needs an exact task id and a per-event revision so stale/duplicate events
    can be filtered.  The default revision is the event publish timestamp
    (monotonic relative to task state reads); callers may pass an explicit
    version.  Payload keys stay backwards compatible.
    """
    body = dict(payload or {})
    task_id = tid or body.get("task_id") or body.get("id")
    if task_id:
        body.setdefault("id", task_id)
        body.setdefault("task_id", task_id)
    if version is None:
        version = _next_task_version(conn, task_id)
    if version is not None:
        body.setdefault("version", version)
    publish("task", body)


def _next_task_version(conn, task_id: str | None) -> str:
    """Return a revision strictly newer than the task row and prior events."""
    global _task_version_seq, _task_version_base
    stamp = now_iso()
    task_updated = ""
    if conn is not None and task_id:
        try:
            row = conn.execute(
                "SELECT updated_at FROM tasks WHERE id=?", (str(task_id),),
            ).fetchone()
            if row is not None and row[0]:
                task_updated = str(row[0])
        except Exception:  # noqa: BLE001 —— best effort; stamp still works
            task_updated = ""
    with _task_version_lock:
        base = max(stamp, task_updated, _task_version_base)
        _task_version_seq += 1
        _task_version_base = base
        return f"{base}#{_task_version_seq:012d}"


def stats() -> dict:
    """订阅与背压可观测性：订阅数、当前队列深度、容量、丢弃/合并累计。"""
    with _guard:
        subs = list(_subscribers)
    with _counter_lock:
        dropped = _dropped_total
        coalesced = _coalesced_total
        published = _published_total
    default_capacity = int(
        getattr(config, "SSE_QUEUE_MAX_SIZE", _DEFAULT_QUEUE_MAXSIZE))
    return {
        "mode": "event" if _event_driven() else "legacy_tick",
        "subscribers": len(subs),
        "queue_depth": sum(sub.queue.qsize() for sub in subs),
        "capacity": max(
            (sub.queue.maxsize for sub in subs), default=default_capacity),
        "dropped": dropped,
        "coalesced": coalesced,
        "published": published,
    }


# #455: /system/metrics embeds the same live SSE counters.
perf_metrics.register_sse_stats_provider(stats)


@router.get("/events/stats")
def events_stats(auth: Auth = Depends(get_auth)):
    """SSE 背压指标；与事件流一致仅对人类 UI 可见。"""
    if auth.role != "human":
        raise HTTPException(status_code=403, detail="events stats is human-only")
    return stats()


@router.get("/events")
async def events(request: Request, auth: Auth = Depends(get_event_auth)):
    # 事件流包含全任务/角色活动；只给人类 UI，Agent 通过自己的 run 日志/收件箱取数。
    if auth.role != "human":
        raise HTTPException(status_code=403, detail="events stream is human-only")
    # 鉴权可能已为本请求租用连接池连接；SSE 长连接不再查库，立即归还，避免
    # 打开多个事件流标签页时长期占满受控连接池（#446）。
    close_request_conn(request)
    sub = subscribe()

    event_driven = _event_driven()
    timeout = _KEEPALIVE_SECONDS if event_driven else _LEGACY_TICK_SECONDS

    async def stream():
        yield f"event: connected\ndata: {_event_json('connected')}\n\n"
        try:
            while True:
                try:
                    msg = await sub.get(timeout=timeout)
                except asyncio.TimeoutError:
                    yield _timeout_frame(event_driven)
                    continue
                yield f"data: {msg}\n\n"
        finally:
            sub.close()

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-store"},
    )
