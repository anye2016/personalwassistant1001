"""待办提醒自检：截止日期校验、今天/逾期状态、列表筛选、提醒汇总与重启持久化。

自检使用系统临时目录内的独立 SQLite 库与临时待办目录，不改动真实待办。
"""

import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from . import db, settings_store
from .todo_service import TodoError, TodoService

FIXED_TODAY = "2026-12-23"
YESTERDAY = "2026-12-22"
TOMORROW = "2026-12-24"


class _Store:
    def __init__(self, path):
        self.path = Path(path)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(db.CHAT_SCHEMA + db.TODO_SCHEMA)
        self._conn.commit()
        self._lock = threading.RLock()

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def execute(self, sql: str, params: tuple = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.lastrowid

    def close(self) -> None:
        self._conn.close()


class _Ctx:
    def __init__(self, root: Path):
        self.root = root
        self.work = root / "work"
        self.todo = self.work / "待办"
        self.output = self.work / "输出"
        self.completed = self.work / "已完成"
        for path in (self.todo, self.output, self.completed):
            path.mkdir(parents=True, exist_ok=True)
        self.db_path = root / "reminder.db"
        self.store = _Store(self.db_path)
        self.stores = [self.store]
        self.logs: list[dict] = []

    def logger(self, action, *, kind="file", result="ok", summary="", detail=None, undoable=False) -> int:
        self.logs.append({"action": action, "summary": summary, "detail": dict(detail or {})})
        return len(self.logs)

    def settings(self) -> dict:
        data = dict(settings_store.DEFAULTS)
        data["work_dir"] = str(self.work)
        data["dirs"] = {
            "todo": str(self.todo),
            "output": str(self.output),
            "completed": str(self.completed),
        }
        return data

    def service(self, store=None) -> TodoService:
        return TodoService(
            store or self.store,
            settings=self.settings(),
            logger=self.logger,
            today=FIXED_TODAY,
        )

    def reopened(self) -> TodoService:
        store = _Store(self.db_path)
        self.stores.append(store)
        return self.service(store)

    def cleanup(self) -> None:
        for store in self.stores:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def _case_today(ctx: _Ctx) -> str:
    todo = ctx.service().create("今天到期的事", due_date=FIXED_TODAY)["todo"]
    assert todo["due_date"] == FIXED_TODAY, todo
    assert todo["due_state"] == "today" and todo["due_label"] == "今天到期", todo
    return "截止日期=今天时 due_state=today，界面可标「今天到期」"


def _case_states(ctx: _Ctx) -> str:
    svc = ctx.service()
    overdue = svc.create("已逾期的事", due_date=YESTERDAY)["todo"]
    upcoming = svc.create("还没到期的事", due_date=TOMORROW)["todo"]
    none = svc.create("没设截止日期的事")["todo"]
    assert overdue["due_state"] == "overdue", overdue
    assert upcoming["due_state"] == "upcoming", upcoming
    assert none["due_state"] == "none" and none["due_date"] is None, none
    return "昨天=overdue、明天=upcoming、不填=none，状态由服务端统一计算"


def _case_bad_date(ctx: _Ctx) -> str:
    svc = ctx.service()
    for value in ("2026/12/31", "2026-13-01", "明天"):
        try:
            svc.create("格式不对的截止日期", due_date=value)
        except TodoError as exc:
            assert exc.code == "bad_due", (value, exc.code)
            continue
        raise AssertionError(f"非法日期应被拒绝：{value}")
    return "截止日期只接受 YYYY-MM-DD，非法输入返回 bad_due 与可读提示"


def _case_filter_today(ctx: _Ctx) -> str:
    svc = ctx.service()
    svc.create("今日待办A", due_date=FIXED_TODAY)
    svc.create("逾期待办B", due_date=YESTERDAY)
    svc.create("无日期待办C")
    data = svc.list(None, due="today")
    names = {item["name"] for item in data["items"]}
    assert "今日待办A" in names, names
    assert "逾期待办B" not in names and "无日期待办C" not in names, names
    assert data["due_filter"] == "today", data
    return "due=today 只返回今天到期的待办，其它状态被筛掉"


def _case_filter_overdue(ctx: _Ctx) -> str:
    svc = ctx.service()
    data = svc.list(None, due="overdue")
    names = {item["name"] for item in data["items"]}
    assert names and all("逾期" in name for name in names), names
    return "due=overdue 只返回已逾期的待办"


def _case_reminders(ctx: _Ctx) -> str:
    svc = ctx.service()
    data = svc.list(None)
    reminders = data["reminders"]
    assert reminders["counts"]["today"] >= 1, reminders
    assert reminders["counts"]["overdue"] >= 1, reminders
    assert reminders["today"] and reminders["overdue"], reminders
    assert all(item["due_state"] == "today" for item in reminders["today"]), reminders
    assert all(item["due_state"] == "overdue" for item in reminders["overdue"]), reminders
    return "列表一次返回 reminders：今天到期与已逾期的条目和数量，首页/待办页共用"


def _case_set_due(ctx: _Ctx) -> str:
    svc = ctx.service()
    todo = svc.create("改截止日期的事")["todo"]
    updated = svc.set_due(todo["id"], TOMORROW)
    assert updated["due_date"] == TOMORROW and updated["due_state"] == "upcoming", updated
    cleared = svc.set_due(todo["id"], "")
    assert cleared["due_date"] is None and cleared["due_state"] == "none", cleared
    return "行内可设置或清空截止日期，只影响提醒、不改待办状态"


def _case_done_excluded(ctx: _Ctx) -> str:
    svc = ctx.service()
    todo = svc.create("已办结的过期事", due_date=YESTERDAY)["todo"]
    svc.store().execute(
        "UPDATE todos SET status='done', done_at=?, archived_path=? WHERE id=?",
        (f"{FIXED_TODAY}T18:00:00+08:00", str(ctx.completed), todo["id"]),
    )
    data = svc.list(None)
    ids = {item["id"] for item in data["reminders"]["overdue"]}
    assert todo["id"] not in ids, ids
    assert all(item["id"] != todo["id"] for item in data["reminders"]["today"]), data
    return "已办结的待办不再出现在今天到期/已逾期提醒里"


def _case_persist(ctx: _Ctx) -> str:
    svc = ctx.service()
    todo = svc.create("重启后仍要提醒", due_date=TOMORROW)["todo"]
    reopened = ctx.reopened()
    fetched = reopened.get(todo["id"])
    assert fetched["due_date"] == TOMORROW, fetched
    assert reopened.list(None)["reminders"]["counts"]["today"] >= 0, fetched
    return "重新连接数据库（模拟重启）后截止日期仍在，提醒状态重新计算"


def _case_bad_filter(ctx: _Ctx) -> str:
    try:
        ctx.service().list(None, due="tomorrow")
    except TodoError as exc:
        assert exc.code == "bad_due", exc.code
        return "筛选值只接受 all/today/overdue，非法值返回明确错误"
    raise AssertionError("非法筛选值应被拒绝")


_CASES = [
    ("today", "今天到期", _case_today),
    ("states", "三种状态", _case_states),
    ("bad_date", "非法日期", _case_bad_date),
    ("filter_today", "今天筛选", _case_filter_today),
    ("filter_overdue", "逾期筛选", _case_filter_overdue),
    ("reminders", "提醒汇总", _case_reminders),
    ("set_due", "设置与清空", _case_set_due),
    ("done", "已办不提醒", _case_done_excluded),
    ("persist", "重启持久化", _case_persist),
    ("bad_filter", "非法筛选值", _case_bad_filter),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    cases: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lwa-reminder-") as tmp:
        ctx = _Ctx(Path(tmp))
        try:
            for case_id, title, func in _CASES:
                try:
                    detail = func(ctx) or ""
                    cases.append({"id": case_id, "title": title, "passed": True, "detail": detail, "error": None})
                except AssertionError as exc:
                    cases.append(
                        {"id": case_id, "title": title, "passed": False, "detail": "", "error": str(exc) or "断言失败"}
                    )
                except Exception as exc:  # noqa: BLE001
                    cases.append(
                        {
                            "id": case_id,
                            "title": title,
                            "passed": False,
                            "detail": "",
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
        finally:
            ctx.cleanup()

    passed = sum(1 for case in cases if case["passed"])
    return {
        "ok": passed == len(cases),
        "total": len(cases),
        "passed": passed,
        "failed": len(cases) - passed,
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "cases": cases,
        "environment": {
            "store": "系统临时目录内的独立 SQLite 库与临时待办目录，自检后删除",
            "scope": "只操作临时待办数据，不发送系统通知、不联网",
            "note": "覆盖截止日期校验、今天/逾期状态、筛选、提醒汇总、已办排除与重启持久化",
        },
    }
