"""收集箱自检：新增、类型识别、校验、删除、转待办、带入对话与重启持久化。

自检使用系统临时目录内的独立 SQLite 库与临时目录，不改动真实收集箱、待办与文件。
"""

import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from . import db, settings_store
from .chat_service import ChatService
from .inbox_service import InboxError, InboxService
from .todo_service import TodoError, TodoService

FIXED_TODAY = "2026-12-23"


class _Store:
    def __init__(self, path):
        self.path = Path(path)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(db.CHAT_SCHEMA + db.TODO_SCHEMA + db.INBOX_SCHEMA)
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
        self.backup = root / "backups"
        self.db_path = root / "inbox.db"
        self.store = _Store(self.db_path)
        self.stores = [self.store]
        self.logs: list[dict] = []

    def logger(self, action, *, kind="file", result="ok", summary="", detail=None, undoable=False) -> int:
        self.logs.append(
            {
                "action": action,
                "kind": kind,
                "result": result,
                "summary": summary,
                "detail": dict(detail or {}),
                "undoable": bool(undoable),
            }
        )
        return len(self.logs)

    def settings(self) -> dict:
        data = dict(settings_store.DEFAULTS)
        data["work_dir"] = str(self.work)
        data["dirs"] = {
            "todo": str(self.todo),
            "output": str(self.output),
            "completed": str(self.completed),
        }
        data["models"] = {
            "ollama": {"base_url": "http://127.0.0.1:1", "name": ""},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "stub-model", "api_key": ""},
            "mock": {"enabled": True},
            "timeout_seconds": 5.0,
        }
        return data

    def service(self, store=None) -> InboxService:
        active = store or self.store
        settings = self.settings()

        def chat_factory() -> ChatService:
            return ChatService(
                active,
                settings=settings,
                backup_dir=self.backup,
                logger=self.logger,
                mock_delay=0.0,
            )

        def todo_factory() -> TodoService:
            return TodoService(
                active,
                settings=settings,
                logger=self.logger,
                backup_dir=self.backup,
                chat_factory=chat_factory,
                today=FIXED_TODAY,
            )

        return InboxService(
            active,
            settings=settings,
            logger=self.logger,
            todo_factory=todo_factory,
            chat_factory=chat_factory,
            today=FIXED_TODAY,
        )

    def reopened(self) -> InboxService:
        """新开一个连接读同一个库文件，模拟重启后数据仍在。"""
        store = _Store(self.db_path)
        self.stores.append(store)
        return self.service(store)

    def cleanup(self) -> None:
        for store in self.stores:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def _case_add_text(ctx: _Ctx) -> str:
    svc = ctx.service()
    result = svc.add("记得跟供应商确认下季度返点")
    item = result["item"]
    assert item["kind"] == "text" and item["kind_label"] == "文字", item
    assert item["content"].startswith("记得跟供应商"), item
    assert item["converted"] is False, item
    listing = svc.list()
    assert any(entry["id"] == item["id"] for entry in listing["items"]), listing
    assert listing["counts"]["total"] == 1, listing
    return "文字随手记入库，列表立即可见，默认类型=文字"


def _case_add_link(ctx: _Ctx) -> str:
    svc = ctx.service()
    result = svc.add("https://www.nea.gov.cn/ 电价政策原文")
    item = result["item"]
    assert item["kind"] == "link" and item["kind_label"] == "链接", item
    return "以 http(s):// 开头的内容自动识别为链接"


def _case_bad_link(ctx: _Ctx) -> str:
    svc = ctx.service()
    try:
        svc.add("www.example.com 没有协议头", "link")
    except InboxError as exc:
        assert exc.code == "bad_link", exc.code
        return "显式标记链接但缺少 http(s):// 时拒绝保存，并说明原因"
    raise AssertionError("缺少协议头的链接应被拒绝")


def _case_empty(ctx: _Ctx) -> str:
    svc = ctx.service()
    try:
        svc.add("   ")
    except InboxError as exc:
        assert exc.code == "empty", exc.code
        return "空内容不保存，提示先写点内容"
    raise AssertionError("空内容应被拒绝")


def _case_too_long(ctx: _Ctx) -> str:
    svc = ctx.service()
    try:
        svc.add("长" * 4001)
    except InboxError as exc:
        assert exc.code == "too_long", exc.code
        return "超过 4000 字拒绝保存，避免把整篇文档塞进收集箱"
    raise AssertionError("超长内容应被拒绝")


def _case_delete(ctx: _Ctx) -> str:
    svc = ctx.service()
    item = svc.add("待删除的临时想法")["item"]
    ctx.logs.clear()
    result = svc.remove(item["id"])
    assert result["deleted"] == item["id"], result
    assert all(entry["id"] != item["id"] for entry in svc.list()["items"]), svc.list()
    assert any(log["action"] == "inbox_delete" for log in ctx.logs), ctx.logs
    try:
        svc.get(item["id"])
    except InboxError as exc:
        assert exc.status == 404, exc.status
        return "删除后列表不再出现，操作留痕；再读取返回 404"
    raise AssertionError("删除后应读取不到")


def _case_to_todo(ctx: _Ctx) -> str:
    svc = ctx.service()
    item = svc.add("整理供应商年度评估材料")["item"]
    ctx.logs.clear()
    result = svc.to_todo(item["id"])
    todo = result["todo"]
    assert todo["name"].startswith("整理供应商"), todo
    assert todo["disk_state"] == "on_disk", todo
    assert Path(todo["dir_path"]).is_dir(), todo
    assert Path(todo["dir_path"]).parent == ctx.todo, todo
    assert todo["due_date"] is None, todo
    updated = svc.get(item["id"])
    assert updated["converted"] is True and updated["converted_todo_id"] == todo["id"], updated
    actions = [log["action"] for log in ctx.logs]
    assert "dir_create" in actions and "inbox_convert" in actions, actions
    return "一键转待办复用建夹流程：文件夹落在待办目录，回填 converted_todo_id 并留痕"


def _case_to_todo_custom(ctx: _Ctx) -> str:
    svc = ctx.service()
    item = svc.add("下周要把合同条款过一遍")["item"]
    result = svc.to_todo(item["id"], name="合同条款复核", due_date="2026-12-31")
    todo = result["todo"]
    assert todo["name"] == "合同条款复核", todo
    assert todo["due_date"] == "2026-12-31", todo
    assert todo["due_state"] == "upcoming", todo
    assert todo["folder_name"] == f"{FIXED_TODAY} 合同条款复核", todo
    return "转待办支持自定义名称与可选截止日期，文件夹命名仍按建夹规则"


def _case_to_chat(ctx: _Ctx) -> str:
    svc = ctx.service()
    item = svc.add("https://www.nea.gov.cn/ 电价机制调整，思考对成本的影响")["item"]
    ctx.logs.clear()
    result = svc.to_chat(item["id"])
    session = result["session"]
    assert session["id"], result
    detail = svc.chat().get_session(session["id"])
    assert len(detail["messages"]) == 1, detail
    message = detail["messages"][0]
    assert message["role"] == "user" and message["source_type"] == "inbox", message
    assert "电价机制调整" in message["content"], message
    assert any(log["action"] == "inbox_to_chat" for log in ctx.logs), ctx.logs
    return "带入对话会新建会话并写入首条用户消息，来源标记 inbox，可直接继续讨论"


def _case_persist(ctx: _Ctx) -> str:
    svc = ctx.service()
    item = svc.add("重启后还应该在")["item"]
    reopened = ctx.reopened()
    listing = reopened.list()
    assert any(entry["id"] == item["id"] for entry in listing["items"]), listing
    return "新连接（模拟重启）读取同一库文件，收集箱内容仍在"


_CASES = [
    ("add_text", "文字入库", _case_add_text),
    ("add_link", "链接识别", _case_add_link),
    ("bad_link", "非法链接", _case_bad_link),
    ("empty", "空内容拒绝", _case_empty),
    ("long", "超长拒绝", _case_too_long),
    ("delete", "删除与留痕", _case_delete),
    ("to_todo", "转待办", _case_to_todo),
    ("to_todo_custom", "转待办自定义", _case_to_todo_custom),
    ("to_chat", "带入对话", _case_to_chat),
    ("persist", "重启持久化", _case_persist),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    cases: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lwa-inbox-") as tmp:
        ctx = _Ctx(Path(tmp))
        try:
            for case_id, title, func in _CASES:
                ctx.logs.clear()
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
            "scope": "写操作只落在临时待办 / 输出 /「已完成」目录内",
            "note": "覆盖新增、类型识别、校验、删除、转待办、带入对话与重启持久化",
        },
    }
