"""后端服务入口（dev 与 PyInstaller 打包共用）。

`anvil-server` 启动 FastAPI（uvicorn）+ 自动打开浏览器；首启引导由 `anvil init` 完成。
"""
from __future__ import annotations

import logging
import threading
import webbrowser

import uvicorn

from . import config, logging_setup
from . import shutdown as shutdown_service
from .main import create_app
from .version import VERSION


class _ShutdownAwareServer(uvicorn.Server):
    """uvicorn 的 SIGTERM/SIGINT 处理入口先打停机标记。

    信号到 lifespan 关闭之间仍可能有 monitor/reader 巡检；先标记可避免把正常停机
    退出误判成 ``failed/agent_exit_143``。
    """

    def handle_exit(self, sig, frame):  # type: ignore[override]
        shutdown_service.begin_shutdown()
        super().handle_exit(sig, frame)


def main() -> None:
    config.ensure_dirs()
    log_path = logging_setup.setup_logging()
    logging.getLogger("anvil.server").info(
        "Anvil server starting version=%s log_file=%s host=%s port=%s",
        VERSION, log_path, config.HOST, config.PORT,
    )
    app = create_app({"scheduler_enabled": True, "file_logging": True})
    url = f"http://{config.HOST}:{config.PORT}"
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    server = _ShutdownAwareServer(uvicorn.Config(
        app, host=config.HOST, port=config.PORT, log_level="info"))
    server.run()


if __name__ == "__main__":
    main()
