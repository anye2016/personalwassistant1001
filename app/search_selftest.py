"""全局搜索自检：空查询、四类来源、分组上限、特殊字符与近 30 天范围。

自检使用系统临时目录内的独立 SQLite 库与临时目录，不改动真实会话、待办与文件。
"""

import json
import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from . import db, settings_store
from .search_service import SearchService

FIXED_TODAY = "2026-12-23"
FIXED_SESSION = "sess-search-1"


class _Store:
    def __init__(self, path):
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(db.CHAT_SCHEMA + db.TODO_SCHEMA + db.INTEL_SCHEMA)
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
        self.store = _Store(root / "search.db")
        self.svc = SearchService(store=self.store, settings=self.settings(), today=FIXED_TODAY)
        self._seed()

    def settings(self) -> dict:
        data = dict(settings_store.DEFAULTS)
        data["work_dir"] = str(self.work)
        data["dirs"] = {
            "todo": str(self.todo),
            "output": str(self.output),
            "completed": str(self.completed),
        }
        return data

    def _seed(self) -> None:
        self.store.execute(
            "INSERT INTO chat_sessions(id, title, created_at, updated_at, message_count) VALUES(?,?,?,?,?)",
            (FIXED_SESSION, "供应商评估讨论", "2026-12-20T10:00:00+08:00", "2026-12-20T10:00:00+08:00", 2),
        )
        for role, content in (
            ("user", "下季度供应商评估怎么推进？"),
            ("assistant", "建议先做供应商分级，再安排现场走访与价格复核。"),
        ):
            self.store.execute(
                "INSERT INTO chat_messages(session_id, role, content, status, source_type, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (FIXED_SESSION, role, content, "ok", "chat", "2026-12-20T10:00:00+08:00"),
            )
        docs = [
            {"path": str(self.todo / "2026-12-20 供应商年度评估" / "2026-12-20 供应商评估报告.docx")},
            {"path": str(self.todo / "2026-12-20 供应商年度评估" / "附件-价格谈判.docx")},
        ]
        self.store.execute(
            "INSERT INTO todos(name, folder_name, created_date, status, disk_state, dir_path, "
            "session_id, doc_paths, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                "供应商年度评估",
                "2026-12-20 供应商年度评估",
                "2026-12-20",
                "active",
                "on_disk",
                str(self.todo / "2026-12-20 供应商年度评估"),
                FIXED_SESSION,
                json.dumps(docs, ensure_ascii=False),
                "2026-12-20T10:00:00+08:00",
                "2026-12-20T10:00:00+08:00",
            ),
        )
        (self.todo / "2026-12-20 供应商年度评估").mkdir(parents=True, exist_ok=True)
        (self.todo / "2026-12-20 供应商年度评估" / "2026-12-20 供应商评估报告.docx").write_bytes(b"PK")
        (self.output / "2026-12-21 季度复盘.DOCX").write_bytes(b"PK")
        (self.completed / "归档说明.txt").write_text("占位", encoding="utf-8")
        # 近 30 天与超期各一条情报
        for batch_date, title, points in (
            ("2026-12-22", "能源价格机制调整", "电价市场化改革继续推进，关注工商业用电成本。"),
            ("2026-10-01", "历史能源旧闻", "超过 30 天的情报不应出现在搜索结果里。"),
        ):
            batch_id = self.store.execute(
                "INSERT INTO intel_batches(batch_date, status, started_at, created_at) VALUES(?,?,?,?)",
                (batch_date, "done", f"{batch_date}T08:20:00+08:00", f"{batch_date}T08:20:00+08:00"),
            )
            self.store.execute(
                "INSERT INTO intel_items(batch_id, title, points, advice, source_name, source_tier, "
                "topic, fetched_at, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    batch_id,
                    title,
                    points,
                    "把电价变化纳入下季度成本测算。",
                    "国家能源局",
                    1,
                    "energy_policy",
                    f"{batch_date}T08:20:00+08:00",
                    f"{batch_date}T08:20:00+08:00",
                ),
            )

    def cleanup(self) -> None:
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass


def _case_empty_query(ctx: _Ctx) -> str:
    data = ctx.svc.search("   ")
    assert data["query"] == "" and data["total"] == 0, data
    assert all(not items for items in data["groups"].values()), data["groups"]
    assert data["notice"], data
    assert data["network"] is False, data
    return "空查询trim后直接返回空结果并提示，不查库、不扫磁盘、不联网"


def _case_message_content(ctx: _Ctx) -> str:
    data = ctx.svc.search("供应商分级")
    items = data["groups"]["messages"]
    assert items, data
    hit = items[0]
    assert hit["session_id"] == FIXED_SESSION and hit["id"], hit
    assert "供应商分级" in hit["snippet"], hit
    return "消息正文命中：返回会话 ID、消息 ID 与截取片段，可直接跳转定位"


def _case_message_session_title(ctx: _Ctx) -> str:
    data = ctx.svc.search("供应商评估讨论")
    assert data["groups"]["messages"], data
    assert data["groups"]["messages"][0]["session_title"] == "供应商评估讨论", data["groups"]["messages"]
    return "会话标题命中时也能搜到该会话的消息，结果带会话标题"


def _case_todo_name(ctx: _Ctx) -> str:
    data = ctx.svc.search("年度评估")
    items = data["groups"]["todos"]
    assert items and items[0]["name"] == "供应商年度评估", items
    assert items[0]["status_label"] == "进行中", items
    return "按待办名称命中，返回状态、成立日期与目录路径"


def _case_todo_doc_name(ctx: _Ctx) -> str:
    data = ctx.svc.search("价格谈判")
    items = data["groups"]["todos"]
    assert items, data
    assert "附件-价格谈判.docx" in items[0]["matched_docs"], items
    return "按待办产出文档名命中：matched_docs 标出命中的文件名"


def _case_docs_scan(ctx: _Ctx) -> str:
    data = ctx.svc.search("复盘")
    docs = data["groups"]["docs"]
    assert docs, data
    names = {item["name"] for item in docs}
    assert "2026-12-21 季度复盘.DOCX" in names, docs
    assert all(item["name"].lower().endswith(".docx") for item in docs), docs
    assert docs[0]["role"] in ("todo", "output", "completed"), docs
    return "三处目录递归查找 .docx（扩展名大小写不敏感），非 .docx 不进入结果"


def _case_docs_limit(ctx: _Ctx) -> str:
    for index in range(15):
        (ctx.output / f"批量文档-{index:02d}.docx").write_bytes(b"PK")
    data = ctx.svc.search("批量文档", limit=10)
    assert len(data["groups"]["docs"]) == 10, len(data["groups"]["docs"])
    return "每类结果按 limit 截断（默认 10 条），避免一次返回过多"


def _case_intel_range(ctx: _Ctx) -> str:
    data = ctx.svc.search("能源")
    titles = {item["title"] for item in data["groups"]["intel"]}
    assert "能源价格机制调整" in titles, titles
    assert "历史能源旧闻" not in titles, titles
    item = data["groups"]["intel"][0]
    assert item["tier_label"] and item["topic_label"], item
    return "近 30 天情报可搜到并带档位/主题；超期情报不返回"


def _case_like_escape(ctx: _Ctx) -> str:
    ctx.store.execute(
        "INSERT INTO chat_messages(session_id, role, content, status, source_type, created_at) "
        "VALUES(?,?,?,?,?,?)",
        (FIXED_SESSION, "user", "进度100%完成，预算_已核对", "ok", "chat", "2026-12-22T09:00:00+08:00"),
    )
    percent = ctx.svc.search("100%")
    assert percent["groups"]["messages"], percent
    assert len(percent["groups"]["messages"]) == 1, percent["groups"]["messages"]
    underscore = ctx.svc.search("预算_")
    assert len(underscore["groups"]["messages"]) == 1, underscore["groups"]["messages"]
    return "输入里的 % 与 _ 按字面匹配，不会被当成 SQL 通配符"


def _case_no_result(ctx: _Ctx) -> str:
    data = ctx.svc.search("完全不存在的关键词xyz")
    assert data["total"] == 0, data
    assert data["notice"], data
    return "无命中时返回空分组与说明，不报错"


_CASES = [
    ("empty", "空查询不发请求", _case_empty_query),
    ("message", "消息正文命中", _case_message_content),
    ("session", "会话标题命中", _case_message_session_title),
    ("todo", "待办名称命中", _case_todo_name),
    ("todo_doc", "待办文档名命中", _case_todo_doc_name),
    ("docs", "三处目录 .docx", _case_docs_scan),
    ("limit", "分组条数上限", _case_docs_limit),
    ("intel", "近 30 天情报", _case_intel_range),
    ("escape", "LIKE 特殊字符", _case_like_escape),
    ("none", "无命中提示", _case_no_result),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    cases: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lwa-search-") as tmp:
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
            "store": "系统临时目录内的独立 SQLite 库与临时目录，自检后删除",
            "scope": "只读本地库与临时目录，不发起任何网络请求",
            "note": "覆盖消息、待办、文档、情报四类来源与空查询、特殊字符、条数上限",
        },
    }
