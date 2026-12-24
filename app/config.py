"""全局路径、端口与安全常量。"""

import os
from pathlib import Path

APP_NAME = "本机工作助手"
APP_VERSION = "1.2.0"
CURRENT_MILESTONE = "M9"

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("LWA_DATA_DIR") or (BASE_DIR / "data")).expanduser().resolve()
DB_PATH = DATA_DIR / "lwa.db"
BACKUP_DIR = DATA_DIR / "backups"
STATIC_DIR = Path(__file__).resolve().parent / "static"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
HOST = os.environ.get("LWA_HOST", DEFAULT_HOST)
PORT = int(os.environ.get("LWA_PORT", DEFAULT_PORT))

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# 撤销范围：最近 50 条或 7 天，先到为准（需求 8.2 C-D）
UNDO_WINDOW_COUNT = 50
UNDO_WINDOW_DAYS = 7


def trusted_hosts() -> set[str]:
    return {
        f"127.0.0.1:{PORT}",
        f"localhost:{PORT}",
        f"[::1]:{PORT}",
        f"127.0.0.1",
    }
