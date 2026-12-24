#!/usr/bin/env python3
"""启动本机工作助手：只监听 127.0.0.1，自动打开浏览器。"""

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import config  # noqa: E402


def port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def already_running(url: str) -> bool:
    try:
        with urlopen(f"{url}/api/health", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def open_browser_later(url: str, delay: float = 1.2) -> None:
    def _open() -> None:
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=_open, daemon=True).start()


def main() -> int:
    if config.HOST not in config.LOOPBACK_HOSTS:
        print("安全限制：本服务只能监听本机回环地址（127.0.0.1 / localhost）。")
        return 1

    url = f"http://localhost:{config.PORT}"
    no_browser = os.environ.get("LWA_NO_BROWSER", "").strip() not in ("", "0", "false")

    if port_in_use(config.HOST, config.PORT):
        if already_running(url):
            print(f"本机工作助手已经在运行：{url}")
            if not no_browser:
                webbrowser.open(url)
            return 0
        print(f"端口 {config.PORT} 已被其它程序占用，无法启动。")
        print("请关闭占用该端口的程序，或设置环境变量 LWA_PORT 换一个端口后重试。")
        return 1

    print("=" * 56)
    print(f"  {config.APP_NAME} {config.APP_VERSION}（{config.CURRENT_MILESTONE}）")
    print(f"  访问地址：{url}")
    print(f"  数据目录：{config.DATA_DIR}")
    print("  关闭本窗口或按 Ctrl+C 即停止服务")
    print("=" * 56)

    if not no_browser:
        open_browser_later(url)

    import uvicorn

    uvicorn.run("app.main:app", host=config.HOST, port=config.PORT, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
