"""每日情报调度：服务运行期间轮询，08:20 预抓取候选、08:30 生成（需求 4.3 / D-A）。"""

import threading

from . import logging_service
from .intel_service import IntelService

INTERVAL_SECONDS = 30

_stop = threading.Event()
_thread: threading.Thread | None = None
_lock = threading.Lock()


def _loop() -> None:
    first = True
    while not _stop.is_set():
        service = IntelService()
        try:
            # 先按 08:20 预抓取（已抓过会直接命中缓存），再判定是否到 08:30 生成点
            service.prefetch()
        except Exception as exc:  # noqa: BLE001 - 预抓取失败留到生成时重试
            logging_service.log_op(
                "intel_fetch",
                kind=logging_service.KIND_INTEL,
                result="fail",
                summary=f"每日情报预抓取失败：{exc}",
                detail={"error": str(exc)},
            )
        try:
            # 进程内第一次判定按「启动补跑」处理：若已过 08:30 且当日未生成则补跑
            service.tick(trigger="startup" if first else "scheduled")
        except Exception as exc:  # noqa: BLE001 - 调度失败不阻断服务
            logging_service.log_op(
                "intel_fetch",
                kind=logging_service.KIND_INTEL,
                result="fail",
                summary=f"每日情报调度失败：{exc}",
                detail={"error": str(exc)},
            )
        first = False
        _stop.wait(INTERVAL_SECONDS)


def start() -> threading.Thread | None:
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return _thread
        _stop.clear()
        _thread = threading.Thread(target=_loop, name="lwa-intel-scheduler", daemon=True)
        _thread.start()
        return _thread


def stop() -> None:
    global _thread
    _stop.set()
    with _lock:
        if _thread is not None and _thread.is_alive():
            _thread.join(timeout=2)
        _thread = None
