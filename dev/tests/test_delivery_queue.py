"""投递队列排序：优先级 + 老化，保证普通步骤不会被高优先级流长期饿死。"""
from __future__ import annotations

import time

import pytest

from anvil import config
from anvil.services.daemon_common import _Queued
from anvil.services.delivery_queue import order_queue

pytest.importorskip("anvil.graph")


def _item(priority: int, enqueued_at: float) -> _Queued:
    return _Queued(text="x", run_id=None, task_id=None, spec=None,
                   priority=priority, enqueued_at=enqueued_at)


def test_order_queue_priority_first(monkeypatch):
    monkeypatch.setattr(config, "DELIVERY_QUEUE_AGING_SECONDS", 3600)
    now = time.time()
    items = [_item(50, now), _item(10, now), _item(30, now)]
    assert [i.priority for i in order_queue(items, now=now)] == [10, 30, 50]


def test_order_queue_aging_promotes_long_waiting_ordinary_step(monkeypatch):
    """持续到来的 return/delegation 不能永久压住已等待很久的普通 step。"""
    monkeypatch.setattr(config, "DELIVERY_QUEUE_AGING_SECONDS", 60)
    monkeypatch.setattr(config, "DELIVERY_QUEUE_AGING_STEP", 10)
    now = time.time()
    fresh_return = _item(10, now)
    aged_step = _item(20, now - 180)  # 等待 180s → 提升 30
    fresh_delegation = _item(30, now)
    ordered = order_queue([fresh_delegation, fresh_return, aged_step], now=now)
    assert ordered[0] is aged_step
    # 同优先级保持 FIFO（稳定排序）
    first, second = _item(30, now), _item(30, now + 1)
    assert order_queue([first, second], now=now) == [first, second]
