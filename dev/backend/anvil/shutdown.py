"""进程级停机标记。

干净停机（SIGTERM/SIGINT → uvicorn lifespan → daemon/scheduler shutdown）期间，
正在退出的 agent 进程不应被归类为 agent 失败（`failed/agent_exit_143`）。信号处理和
lifespan 关闭的最前面调用 :func:`begin_shutdown`，读取侧（process_exit / monitor /
reader）据此让路，由 :func:`anvil.services.runs.suspend_active` 统一把活跃 run 挂起为
``suspended/system_restart``（非失败、可自动恢复、不消耗失败预算）。

单进程被单独 SIGTERM 而没有停机标记时，退出码 143/130 仍是 agent 失败。
"""
from __future__ import annotations

import threading

_event = threading.Event()


def begin_shutdown() -> None:
    """标记本进程已进入干净停机。可重复调用。"""
    _event.set()


def is_shutting_down() -> bool:
    """当前进程是否正在干净停机。"""
    return _event.is_set()


def reset_shutdown() -> None:
    """清除停机标记。

    新实例启动时调用（同一进程反复 create_app 的测试场景），避免上一个应用
    的停机状态泄漏到下一个。
    """
    _event.clear()
