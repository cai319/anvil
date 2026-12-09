"""SSE 事件总线（#156）：有界队列、tick 合并、按变化发布、指标。

测试缝：
- 进程内事件总线公开接口 `subscribe()/publish()/stats()`：验证消息兼容性、有界
  队列与慢客户端丢弃、tick 合并。
- 调度器 `tick_once()` + 真实订阅者：验证只有状态变化（或低频兜底）时才推 tick。
- `/api/v1/events/stats`：验证订阅数/队列深度/丢弃计数可观测且仅 human 可读。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import time
from urllib.parse import urlencode

from anvil import config
from anvil.api import events
from anvil.scheduler import Scheduler
from anvil.db import open_conn

from tests.conftest import API, auth_headers, human_headers
from tests.graph.conftest import make_env


def _drain(sub) -> list[dict]:
    out: list[dict] = []
    while True:
        raw = sub.get_nowait()
        if raw is None:
            return out
        out.append(json.loads(raw))


def _seed_todo(env, task_id="T-1"):
    conn = open_conn(env["db_path"])
    conn.execute(
        "INSERT INTO tasks (id, title, status, scope_paths_json, acceptance_json, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
        (task_id, "t", "todo", "[]", "[]", "2026-01-01T00:00:00", "2026-01-01T00:00:00"),
    )
    conn.commit()
    conn.close()


async def test_published_event_keeps_frontend_payload_shape():
    sub = events.subscribe(maxsize=16)
    try:
        events.publish("task", {"id": "T-1", "status": "done"})
        await asyncio.sleep(0)
        msgs = _drain(sub)
        assert len(msgs) == 1
        assert msgs[0]["topic"] == "task"
        assert msgs[0]["payload"] == {"id": "T-1", "status": "done"}
        assert isinstance(msgs[0]["at"], str) and msgs[0]["at"]
    finally:
        sub.close()


async def test_slow_subscriber_queue_is_bounded_and_ticks_coalesce():
    before = events.stats()
    sub = events.subscribe(maxsize=8)
    try:
        for _ in range(100):
            events.publish("tick", {})
        await asyncio.sleep(0)

        snapshot = events.stats()
        assert snapshot["queue_depth"] <= 8, "慢客户端队列必须有界"
        assert snapshot["coalesced"] - before["coalesced"] >= 99, "tick 应合并"
        msgs = _drain(sub)
        assert [m["topic"] for m in msgs] == ["tick"], "未消费前只保留一条 tick"
    finally:
        sub.close()


async def test_slow_subscriber_drops_non_tick_messages_instead_of_growing():
    before = events.stats()
    sub = events.subscribe(maxsize=4)
    try:
        for i in range(10):
            events.publish("task", {"id": f"T-{i}"})
        await asyncio.sleep(0)

        snapshot = events.stats()
        assert snapshot["queue_depth"] <= 4
        assert snapshot["dropped"] - before["dropped"] == 6
        assert len(_drain(sub)) == 4
    finally:
        sub.close()


async def test_tick_coalescing_resets_after_delivery():
    sub = events.subscribe(maxsize=8)
    try:
        events.publish("tick", {})
        events.publish("tick", {})
        await asyncio.sleep(0)
        assert [m["topic"] for m in _drain(sub)] == ["tick"]

        events.publish("tick", {})
        await asyncio.sleep(0)
        assert [m["topic"] for m in _drain(sub)] == ["tick"], "消费后可再次发布 tick"
    finally:
        sub.close()


async def test_events_stream_pushes_published_event_without_polling(app):
    """事件驱动：发布后无需等待 1s 轮询，应立即出现在 SSE 流中。"""
    delivered = asyncio.Event()
    connected = asyncio.Event()
    sent: list[dict] = []

    async def receive():
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
        body = message.get("body", b"")
        if b"event: connected" in body:
            connected.set()
        if b'"topic": "task"' in body:
            delivered.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"{API}/events",
        "raw_path": f"{API}/events".encode(),
        "query_string": urlencode({"token": "test-session"}).encode(),
        "root_path": "",
        "headers": [(b"host", b"testserver"), (b"x-anvil-role", b"human")],
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "app": app,
    }
    task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(connected.wait(), 2)
        started = time.perf_counter()
        events.publish("task", {"id": "T-PUSH"})
        await asyncio.wait_for(delivered.wait(), 2)
        latency = time.perf_counter() - started
        assert latency < 0.5, f"事件到流延迟过高: {latency:.3f}s"
        assert any(b'"topic": "task"' in m.get("body", b"") for m in sent)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_events_stats_endpoint_exposes_backpressure_metrics(client):
    r = await client.get(f"{API}/events/stats", headers=human_headers())
    assert r.status_code == 200
    body = r.json()
    for key in ("subscribers", "queue_depth", "capacity", "dropped", "coalesced"):
        assert key in body, key
    assert body["capacity"] >= 1


async def test_events_stats_endpoint_is_human_only(client):
    r = await client.get(f"{API}/events/stats", headers=auth_headers())
    assert r.status_code == 403


async def test_scheduler_publishes_tick_only_when_state_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTO_DISPATCH", True)
    # 把兜底拉到足够长，确保第二次空转 tick 不会因兜底而发布。
    monkeypatch.setattr(config, "SSE_TICK_FALLBACK_SECONDS", 3600.0)
    env = make_env(tmp_path, monkeypatch)
    sub = events.subscribe(maxsize=256)
    try:
        sched = Scheduler(env["db_path"], env["orch"])
        sched.tick_once()  # 建基线（首次可能写入初始化行）
        await asyncio.sleep(0)
        _drain(sub)

        sched.tick_once()  # 无状态变化
        await asyncio.sleep(0)
        assert _drain(sub) == [], "空转 tick 不应推送"

        _seed_todo(env)
        sched.tick_once()  # 治理创建 run → 状态变化
        await asyncio.sleep(0)
        assert [m["topic"] for m in _drain(sub)] == ["tick"]
    finally:
        sub.close()


async def test_scheduler_low_frequency_fallback_still_publishes(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "AUTO_DISPATCH", False)
    monkeypatch.setattr(config, "SSE_TICK_FALLBACK_SECONDS", 3600.0)
    env = make_env(tmp_path, monkeypatch)
    sub = events.subscribe(maxsize=16)
    try:
        sched = Scheduler(env["db_path"], env["orch"])
        sched.tick_once()
        await asyncio.sleep(0)
        _drain(sub)

        monkeypatch.setattr(config, "SSE_TICK_FALLBACK_SECONDS", 0.0)
        sched.tick_once()
        await asyncio.sleep(0)
        assert [m["topic"] for m in _drain(sub)] == ["tick"], "兜底 tick 必须保留"
    finally:
        sub.close()
