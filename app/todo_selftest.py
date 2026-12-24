"""M6 待办闭环自检：建夹命名、同名归并、产出文档入袋、磁盘一致性、手动办结归档与撤销校验。

自检使用系统临时目录内的独立 SQLite 库与临时工作目录，
不改动用户的真实待办、真实文件与操作日志。
"""

import copy
import shutil
import sqlite3
import threading
import time
from pathlib import Path

from . import db, fsops, settings_store
from .chat_service import ChatService
from .todo_service import TodoError, TodoService

FIXED_TODAY = "2026-12-21"
STYLE_TEXT = "# 写作风格\n\n## 结构\n- 先结论后依据\n"
PROFILE_TEXT = "# 个人工作画像\n\n## 关注领域\n- 供应商年度评估\n"
ADVICE_QUESTION = "下季度供应商评估怎么推进？"
ILLEGAL = '\\/:*?"<>|'


class _Store:
    """自检用的独立库：同时具备对话 / 文档 / 待办三组表。"""

    def __init__(self, path):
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


def _merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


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
        self.stores: list[_Store] = []
        self.logs: list[dict] = []

    # ---- 注入替身 ----

    def profiles(self) -> dict:
        return {
            "profile": {"version": 2, "content": PROFILE_TEXT, "source": "manual"},
            "style": {"version": 4, "content": STYLE_TEXT, "source": "manual"},
        }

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

    def settings(self, **overrides) -> dict:
        data = copy.deepcopy(settings_store.DEFAULTS)
        data["work_dir"] = str(self.work)
        data["dirs"] = {
            "todo": str(self.todo),
            "output": str(self.output),
            "completed": str(self.completed),
        }
        data["context_injection"] = True
        data["network"] = {"enabled": True}
        data["daily_cap"] = {"enabled": False, "cny": 5.0}
        data["routing"] = {key: "local" for key in data["routing"]}
        data["models"] = {
            "ollama": {"base_url": "http://127.0.0.1:1", "name": ""},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "stub-model", "api_key": ""},
            "mock": {"enabled": True},
            "timeout_seconds": 5.0,
        }
        return _merge(data, overrides)

    def service(self, name: str, *, settings: dict | None = None) -> TodoService:
        """同名 service 会新开一个连接读同一个库文件，用来模拟重启。"""
        active_settings = settings or self.settings()
        store = _Store(self.root / f"{name}.db")
        self.stores.append(store)

        def chat_factory() -> ChatService:
            return ChatService(
                store,
                settings=active_settings,
                profile_provider=self.profiles,
                backup_dir=self.backup,
                logger=self.logger,
                mock_delay=0.0,
            )

        return TodoService(
            store,
            settings=active_settings,
            logger=self.logger,
            backup_dir=self.backup,
            chat_factory=chat_factory,
            today=FIXED_TODAY,
        )

    def cleanup(self) -> None:
        for store in self.stores:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def _chat_session(svc: TodoService) -> dict:
    chat = svc.chat()
    session = chat.create_session()
    chat.send(session["id"], ADVICE_QUESTION, client_msg_id=f"todo-{session['id']}")
    return session


# ---------- 用例 ----------


def _case_create_basic(ctx: _Ctx) -> str:
    svc = ctx.service("basic")
    result = svc.create("供应商年度评估")
    todo = result["todo"]
    assert result["created"] is True and result["merged"] is False, result
    assert todo["name"] == "供应商年度评估", todo
    assert todo["folder_name"] == f"{FIXED_TODAY} 供应商年度评估", todo
    assert todo["created_date"] == FIXED_TODAY, todo
    assert todo["status"] == "active" and todo["disk_state"] == "on_disk", todo
    folder = Path(todo["dir_path"])
    assert folder.is_dir() and folder.parent == ctx.todo, todo
    assert folder.name == todo["folder_name"], todo
    return "按「YYYY-MM-DD 事项名」在待办目录内建夹，状态=进行中、disk_state=已落盘，并写入库"


def _case_illegal_chars(ctx: _Ctx) -> str:
    svc = ctx.service("illegal")
    result = svc.create('季度\\预算:复盘*计划?方案"一"<二>|三')
    name = result["todo"]["name"]
    for char in ILLEGAL:
        assert char not in name, name
    assert name.count("_") >= len(ILLEGAL), name
    folder = Path(result["todo"]["dir_path"])
    assert folder.parent == ctx.todo, result
    assert folder.name == f"{FIXED_TODAY} {name}", result
    return f"非法字符 {ILLEGAL} 全部替换为 _，文件夹仍落在待办目录内，不越界"


def _case_truncate(ctx: _Ctx) -> str:
    svc = ctx.service("truncate")
    raw = "预算复盘" * 20  # 80 个字符
    result = svc.create(raw)
    todo = result["todo"]
    assert result["truncated"] is True, result
    assert len(todo["name"]) == 60, len(todo["name"])
    assert todo["folder_name"] == f"{FIXED_TODAY} {todo['name']}", todo
    return "名称超过 60 字符时截断，返回 truncated=true 供界面提示"


def _case_merge_same(ctx: _Ctx) -> str:
    svc = ctx.service("merge")
    first = svc.create("供应商年度评估")
    second = svc.create("供应商年度评估")
    assert second["merged"] is True and second["created"] is False, second
    assert second["todo"]["id"] == first["todo"]["id"], second
    assert second["message"] == f"已归并到既有待办：{first['todo']['folder_name']}", second["message"]
    matching = [item for item in ctx.todo.iterdir() if item.name == first["todo"]["folder_name"]]
    assert len(matching) == 1, matching
    assert second["todo"]["merged"] == 1, second["todo"]
    return "同日期同名待办复用同一目录，提示「已归并到既有待办」，磁盘上只有一个文件夹"


def _case_doc_in_folder(ctx: _Ctx) -> str:
    svc = ctx.service("doc")
    session = _chat_session(svc)
    result = svc.create("客户回访计划", session_id=session["id"], attach_doc=True)
    doc = result["document"]
    assert doc and Path(doc["path"]).exists(), result
    assert Path(result["todo"]["dir_path"]) in Path(doc["path"]).parents, doc
    todo = result["todo"]
    assert todo["doc_count"] == 1, todo
    assert todo["doc_paths"][0]["session_id"] == session["id"], todo
    writes = [item for item in ctx.logs if item["action"] == "file_write" and item["result"] == "ok"]
    assert writes and writes[-1]["detail"]["path"] == doc["path"], writes[-1]
    assert writes[-1]["detail"].get("sha256"), writes[-1]
    return "本次对话产出的 .docx 落入待办文件夹，库中记录关联会话/文档；写文件日志含路径与 sha256"


def _case_no_empty_doc(ctx: _Ctx) -> str:
    svc = ctx.service("nodoc")
    result = svc.create("只记录不产出")
    folder = Path(result["todo"]["dir_path"])
    assert folder.is_dir(), result
    assert list(folder.iterdir()) == [], list(folder.iterdir())
    assert result["document"] is None, result
    assert result["todo"]["doc_count"] == 0, result
    return "没有产出文档时不建空文档、不伪造内容，文件夹保持为空"


def _case_chat_no_docx_ok(ctx: _Ctx) -> str:
    svc = ctx.service("chatnodoc")
    session = _chat_session(svc)
    result = svc.create("先建待办不导文档", session_id=session["id"], attach_doc=False)
    todo = result["todo"]
    assert result["document"] is None and todo["doc_count"] == 0, result
    folder = Path(todo["dir_path"])
    assert folder.is_dir() and list(folder.iterdir()) == [], list(folder.iterdir())
    assert any(item["id"] == todo["id"] for item in svc.list()["items"]), svc.list()["items"]
    return "回复还没导出 .docx 也能建待办：只建夹、不建空文档，创建后列表立即可见"


def _case_attach_without_reply(ctx: _Ctx) -> str:
    svc = ctx.service("noreply")
    session = svc.chat().create_session()  # 只有会话，没有助手回复
    result = svc.create("没有回复的待办", session_id=session["id"], attach_doc=True)
    todo = result["todo"]
    assert result["document"] is None and result["doc_error"], result
    assert result["warnings"], result
    assert todo["doc_count"] == 0 and list(Path(todo["dir_path"]).iterdir()) == [], todo
    assert any(item["id"] == todo["id"] for item in svc.list()["items"]), result
    return "勾选生成文档但会话没有可导出回复：待办照常创建并提示原因，不建空文档"


def _case_no_workdir_hint(ctx: _Ctx) -> str:
    settings = ctx.settings()
    settings["work_dir"] = ""
    settings["dirs"] = {"todo": "", "output": "", "completed": ""}
    svc = ctx.service("nodir", settings=settings)
    result = svc.create("未设置工作目录")
    assert result["todo"]["disk_state"] == "missing", result
    assert "未落盘" in result["message"], result
    assert any("未设置工作目录" in item for item in result["warnings"]), result["warnings"]
    assert any(item["id"] == result["todo"]["id"] for item in svc.list()["items"]), result
    return "没设工作目录时：待办仍入库并在列表可见，返回「未落盘」与明确原因，不静默失败"


def _case_list_persist(ctx: _Ctx) -> str:
    svc = ctx.service("persist")
    svc.create("甲事项")
    done_src = svc.create("乙事项")["todo"]
    svc.complete(done_src["id"], confirm=True)
    # 新连接读同一个库文件 = 模拟服务重启
    reopened = ctx.service("persist")
    items = reopened.list()["items"]
    assert len(items) == 2, items
    assert reopened.list("active")["items"][0]["name"] == "甲事项"
    done_items = reopened.list("done")["items"]
    assert len(done_items) == 1 and done_items[0]["name"] == "乙事项", done_items
    counts = reopened.counts()
    assert counts["total"] == 2 and counts["active"] == 1 and counts["done"] == 1, counts
    try:
        reopened.list("bad")
        raise AssertionError("非法筛选值应被拒绝")
    except TodoError as exc:
        assert exc.code == "bad_status", exc.code
    return "重启连接后待办与状态不丢；支持按 all / active / done 筛选，非法筛选值被拒绝"


def _case_disk_check_missing(ctx: _Ctx) -> str:
    svc = ctx.service("disk")
    todo = svc.create("会被外部删除")["todo"]
    shutil.rmtree(todo["dir_path"])
    report = svc.check_disk()
    changed = [item for item in report["changed"] if item["id"] == todo["id"]]
    assert changed and changed[0]["to"] == "missing", report
    assert svc.get(todo["id"])["disk_state"] == "missing"
    assert svc.status()["counts"]["missing"] == 1
    # 列表接口默认执行一致性检查（对应进入页面 / 手动刷新两个时机）
    listing = svc.list(check=True)
    assert listing["items"][0]["disk_label"] == "未落盘", listing["items"][0]
    return "目录被外部删除后，三时机检查（启动 / 进入页面 / 刷新）把 disk_state 标为未落盘并提示"


def _case_create_fail_keeps(ctx: _Ctx) -> str:
    blocker = ctx.root / "blocker"
    blocker.write_text("x", encoding="utf-8")
    settings = ctx.settings()
    settings["dirs"]["todo"] = str(blocker / "待办")
    svc = ctx.service("failcreate", settings=settings)
    result = svc.create("建夹会失败的待办")
    todo = result["todo"]
    assert todo["id"] and todo["name"] == "建夹会失败的待办", todo
    assert todo["disk_state"] == "missing", todo
    assert todo["disk_label"] == "未落盘", todo
    assert result["warnings"], result
    assert svc.get(todo["id"])["name"] == "建夹会失败的待办", "建夹失败也必须保留待办数据"
    assert todo["status"] == "active", todo
    return "建夹失败（上级不是目录）时待办仍入库并显示未落盘，数据不丢，状态仍是进行中"


def _case_complete_manual(ctx: _Ctx) -> str:
    svc = ctx.service("complete")
    todo = svc.create("待办办结测试")["todo"]
    preview = svc.complete(todo["id"], confirm=False)
    assert preview["confirm"] is False, preview
    assert preview["preview"]["from"] == todo["dir_path"], preview
    assert svc.get(todo["id"])["status"] == "active", "未确认时不能改变状态"
    assert Path(todo["dir_path"]).is_dir(), "未确认时不能移动目录"
    done = svc.complete(todo["id"], confirm=True)
    after = done["todo"]
    assert after["status"] == "done" and after["done_at"], after
    assert not Path(todo["dir_path"]).exists(), "原位置不应残留"
    archived = Path(after["archived_path"])
    assert archived.is_dir() and archived.parent == ctx.completed, after
    assert after["disk_state"] == "on_disk", after
    return "办结先返回预览且不改状态；二次确认后才整体移动，原位置不残留，办结时间入库"


def _case_archive_auto_create(ctx: _Ctx) -> str:
    svc = ctx.service("autocreate")
    shutil.rmtree(ctx.completed)
    todo = svc.create("归档目录自建")["todo"]
    done = svc.complete(todo["id"], confirm=True)
    assert done["archive_created"] is True, done
    assert ctx.completed.is_dir(), "归档目录应自动创建"
    assert Path(done["todo"]["archived_path"]).is_dir(), done
    return "「已完成」目录不存在时自动创建，随后完成整个待办文件夹的移动"


def _case_archive_fail(ctx: _Ctx) -> str:
    svc = ctx.service("archivefail")
    todo = svc.create("归档失败保持原状")["todo"]
    shutil.rmtree(todo["dir_path"])
    try:
        svc.complete(todo["id"], confirm=True)
        raise AssertionError("目录已不存在时不应归档成功")
    except TodoError as exc:
        assert exc.code == "missing", exc.code
        assert "未落盘" in exc.message, exc.message
    after = svc.get(todo["id"])
    assert after["status"] == "active", after
    assert after["disk_state"] == "missing", after
    assert after["done_at"] is None, after
    return "归档失败时状态保持进行中、不写办结时间，并提示目录未落盘，不半途丢文件"


def _case_trace_after_done(ctx: _Ctx) -> str:
    svc = ctx.service("trace")
    session = _chat_session(svc)
    todo = svc.create("可追溯办结", session_id=session["id"], attach_doc=True)["todo"]
    done = svc.complete(todo["id"], confirm=True)["todo"]
    assert done["session_id"] == session["id"], done
    assert done["done_at"], done
    assert done["doc_count"] == 1, done
    doc_path = Path(done["doc_paths"][0]["path"])
    assert doc_path.exists(), done["doc_paths"]
    assert str(doc_path).startswith(done["archived_path"]), done["doc_paths"]
    reopened = ctx.service("trace").get(todo["id"])
    assert reopened["done_at"] == done["done_at"], reopened
    return "归档后仍可追溯办结时间、关联会话与产出文档，文档路径随文件夹移动到归档位置"


def _case_out_of_scope(ctx: _Ctx) -> str:
    svc = ctx.service("scope")
    result = svc.create("../../逃逸尝试")
    folder = Path(result["todo"]["dir_path"])
    assert folder.parent == ctx.todo, result
    assert "/" not in folder.name and "\\" not in folder.name, folder.name
    assert folder.resolve().parent == ctx.todo.resolve(), result
    session = _chat_session(svc)
    try:
        svc.chat().create_docx(session["id"], target="todo", subdir="../escape")
        raise AssertionError("带路径成分的子目录应被拒绝")
    except Exception as exc:  # ChatError
        assert getattr(exc, "code", "") == "bad_name", exc
    return "含路径成分的名称被清洗，子目录带 .. 时后端拒绝写入；待办文件夹始终在待办目录内"


def _case_log_fields(ctx: _Ctx) -> str:
    svc = ctx.service("logs")
    session = _chat_session(svc)
    todo = svc.create("日志字段检查", session_id=session["id"], attach_doc=True)["todo"]
    svc.complete(todo["id"], confirm=True)
    actions = {item["action"] for item in ctx.logs}
    assert {"dir_create", "file_write", "archive"} <= actions, actions
    archive = [item for item in ctx.logs if item["action"] == "archive"][-1]
    assert archive["detail"]["src"] and archive["detail"]["dst"], archive
    assert archive["detail"]["todo_id"] == todo["id"], archive
    assert archive["detail"]["dst_hash"], archive
    assert archive["result"] == "ok" and archive["undoable"] is True, archive
    create = [item for item in ctx.logs if item["action"] == "dir_create"][-1]
    assert create["detail"]["path"].endswith(todo["folder_name"]), create
    return "建目录 / 写文件 / 归档均留痕：含操作、源路径、目标路径、结果与可撤销标记"


def _case_undo_hash_file(ctx: _Ctx) -> str:
    settings = ctx.settings()
    path = ctx.output / "撤销校验.docx"
    fsops.write_bytes_atomic(
        path, b"original", settings, "测试写入", backup_dir=ctx.backup, logger=ctx.logger
    )
    detail = ctx.logs[-1]["detail"]
    assert detail.get("sha256"), detail
    record = {"kind": "file", "undoable": True, "action": "file_write", "detail": detail}
    path.write_bytes(b"changed-by-user")
    try:
        fsops.undo_log(record)
        raise AssertionError("现场被改动时应拒绝撤销")
    except fsops.PathError as exc:
        assert "hash" in str(exc), str(exc)
    assert path.exists(), "撤销失败时不能删除文件"
    path.write_bytes(b"original")
    message = fsops.undo_log(record)
    assert not path.exists(), message
    return "撤销前校验现场 hash：文件被改动时拒绝并说明原因；恢复原样后才允许撤销"


def _case_undo_hash_archive(ctx: _Ctx) -> str:
    settings = ctx.settings()
    src = ctx.todo / f"{FIXED_TODAY} 归档撤销校验"
    src.mkdir(parents=True, exist_ok=True)
    (src / "方案.docx").write_bytes(b"doc-content")
    dst = ctx.completed / src.name
    fsops.move_path(src, dst, settings, "测试归档", action="archive", logger=ctx.logger)
    detail = ctx.logs[-1]["detail"]
    assert detail.get("dst_hash") and detail.get("src_hash"), detail
    record = {"kind": "file", "undoable": True, "action": "archive", "detail": detail}
    (dst / "方案.docx").write_bytes(b"tampered")
    try:
        fsops.undo_log(record)
        raise AssertionError("归档内容被改动时应拒绝撤销")
    except fsops.PathError as exc:
        assert "hash" in str(exc), str(exc)
    (dst / "方案.docx").write_bytes(b"doc-content")
    fsops.undo_log(record)
    assert src.is_dir() and not dst.exists(), "撤销成功后应回到原位置"
    return "归档撤销同样先比对目录内容 hash：被改动时拒绝，原样时移回原位置"


_CASES = [
    ("create_basic", "建夹命名与落盘", _case_create_basic),
    ("illegal_chars", "非法字符安全处理", _case_illegal_chars),
    ("truncate", "超长名称截断", _case_truncate),
    ("merge_same", "同名待办复用归并", _case_merge_same),
    ("doc_in_folder", "产出文档入袋", _case_doc_in_folder),
    ("no_empty_doc", "无产出不建空文档", _case_no_empty_doc),
    ("chat_no_docx", "未导文档也能建待办", _case_chat_no_docx_ok),
    ("attach_without_reply", "无可导出回复时明确提示", _case_attach_without_reply),
    ("no_workdir_hint", "未设工作目录明确提示", _case_no_workdir_hint),
    ("list_persist", "列表筛选与重启不丢", _case_list_persist),
    ("disk_check_missing", "磁盘一致性未落盘", _case_disk_check_missing),
    ("create_fail_keeps", "建夹失败不丢数据", _case_create_fail_keeps),
    ("complete_manual", "手动办结与二次确认", _case_complete_manual),
    ("archive_auto_create", "归档目录自动创建", _case_archive_auto_create),
    ("archive_fail", "归档失败保持原状态", _case_archive_fail),
    ("trace_after_done", "办结后可追溯", _case_trace_after_done),
    ("out_of_scope", "越界写入被拒绝", _case_out_of_scope),
    ("log_fields", "写操作日志字段", _case_log_fields),
    ("undo_hash_file", "撤销前校验文件 hash", _case_undo_hash_file),
    ("undo_hash_archive", "撤销前校验归档 hash", _case_undo_hash_archive),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    cases: list[dict] = []
    import tempfile

    with tempfile.TemporaryDirectory(prefix="lwa-todo-") as tmp:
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
                except Exception as exc:  # noqa: BLE001 - 自检需要收集所有异常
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
            "store": "系统临时目录内的独立 SQLite 库与临时工作目录，自检后删除；不改动真实待办与文件",
            "scope": "所有写操作都限制在临时待办目录 / 输出目录 /「已完成」目录内",
            "note": "自检验证命名清洗、同名归并、文档入袋、磁盘一致性、手动办结归档、日志字段与撤销前 hash 校验",
        },
    }
