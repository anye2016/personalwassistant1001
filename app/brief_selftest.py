"""每日收尾简报自检：汇总口径、空数据如实说明、导出 .docx 与可撤销。

自检使用系统临时目录内的独立 SQLite 库与临时输出目录，不改动真实待办与文件。
"""

import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import db, fsops, settings_store
from .brief_service import BriefError, BriefService

FIXED_TODAY = "2026-12-23"
FIXED_YESTERDAY = "2026-12-22"


class _Store:
    def __init__(self, path):
        self.path = Path(path)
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
        self.output = self.work / "输出"
        self.output.mkdir(parents=True, exist_ok=True)
        self.backup = root / "backups"
        self.store = _Store(root / "brief.db")
        self.logs: list[dict] = []
        self.intel_items: list[dict] = []

    def logger(self, action, *, kind="file", result="ok", summary="", detail=None, undoable=False) -> int:
        node = {
            "kind": kind,
            "action": action,
            "result": result,
            "summary": summary,
            "detail": dict(detail or {}),
            "undoable": bool(undoable),
            "undone_at": None,
        }
        self.logs.append(node)
        node["id"] = len(self.logs)
        return node["id"]

    def settings(self, *, with_output: bool = True) -> dict:
        data = dict(settings_store.DEFAULTS)
        data["work_dir"] = str(self.work)
        data["dirs"] = {
            "todo": str(self.work / "待办"),
            "output": str(self.output) if with_output else "",
            "completed": str(self.work / "已完成"),
        }
        return data

    def service(self, *, with_output: bool = True) -> BriefService:
        return BriefService(
            self.store,
            settings=self.settings(with_output=with_output),
            logger=self.logger,
            today=FIXED_TODAY,
            intel_factory=lambda: {"items": list(self.intel_items)},
            backup_dir=self.backup,
        )

    def add_todo(self, name: str, *, created: str = FIXED_TODAY, status: str = "active", done_at=None) -> int:
        now = f"{created}T09:00:00+08:00"
        return self.store.execute(
            "INSERT INTO todos(name, folder_name, created_date, status, disk_state, dir_path, archived_path, "
            "session_id, doc_paths, note, merged, created_at, done_at, updated_at, last_checked_at, due_date) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, f"{created} {name}", created, status, "on_disk", "", None, "", "[]", "", 0, now, done_at, now, now, None),
        )

    def cleanup(self) -> None:
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass


def _brief(ctx: _Ctx, *, with_output: bool = True) -> dict:
    return ctx.service(with_output=with_output).collect()


def _section(data: dict, key: str) -> dict:
    return next(item for item in data["sections"] if item["key"] == key)


def _case_empty(ctx: _Ctx) -> str:
    data = _brief(ctx)
    assert data["has_data"] is False, data["counts"]
    assert data["counts"]["total"] == 0, data["counts"]
    for key in ("new_todos", "done_todos", "documents", "intel"):
        section = _section(data, key)
        assert section["empty"] is True and section["items"] == [], section
        assert section["note"].startswith("今天没有"), section["note"]
    return "没有任何当天数据时，四段都明确写「今天没有…」，不做推测"


def _case_new_todos(ctx: _Ctx) -> str:
    ctx.add_todo("今天新立的待办")
    ctx.add_todo("昨天立的待办", created=FIXED_YESTERDAY)
    data = _brief(ctx)
    section = _section(data, "new_todos")
    names = [item["name"] for item in section["items"]]
    assert names == ["今天新立的待办"], names
    assert section["items"][0]["status_label"] == "进行中", section["items"]
    return "新增待办只统计成立日期=今天，昨天的不会混进来"


def _case_done_todos(ctx: _Ctx) -> str:
    ctx.add_todo("今天办的", status="done", done_at=f"{FIXED_TODAY}T18:20:00+08:00")
    ctx.add_todo("昨天办的", created=FIXED_YESTERDAY, status="done", done_at=f"{FIXED_YESTERDAY}T17:00:00+08:00")
    data = _brief(ctx)
    section = _section(data, "done_todos")
    names = [item["name"] for item in section["items"]]
    assert names == ["今天办的"], names
    assert "18:20" in data["text"], data["text"]
    return "办结待办按办结时间落在今天筛选，文本里带办结时刻"


def _case_documents(ctx: _Ctx) -> str:
    todo_id = ctx.add_todo("带文档的待办")
    path = ctx.output / f"{FIXED_TODAY} 供应商评估.docx"
    path.write_bytes(b"placeholder")
    ctx.store.execute(
        "INSERT INTO doc_outputs(session_id, title, path, backup, target_role, outline, bytes, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (None, "供应商评估", str(path), None, "output", "{}", path.stat().st_size, f"{FIXED_TODAY}T10:00:00+08:00"),
    )
    old = ctx.output / f"{FIXED_YESTERDAY} 旧文档.docx"
    old.write_bytes(b"old")
    ctx.store.execute(
        "INSERT INTO doc_outputs(session_id, title, path, backup, target_role, outline, bytes, created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (None, "旧文档", str(old), None, "output", "{}", 3, f"{FIXED_YESTERDAY}T10:00:00+08:00"),
    )
    ctx.store.execute(
        "UPDATE todos SET doc_paths=? WHERE id=?",
        (
            f'[{{"path": "{path}", "title": "供应商评估", "at": "{FIXED_TODAY}T10:00:00+08:00"}}]',
            todo_id,
        ),
    )
    data = _brief(ctx)
    section = _section(data, "documents")
    names = [item["filename"] for item in section["items"]]
    assert names == [f"{FIXED_TODAY} 供应商评估.docx"], names
    return "文档只统计今天生成且按路径去重，昨天的与重复的都不会重复计数"


def _case_intel(ctx: _Ctx) -> str:
    ctx.intel_items = [
        {
            "id": 1,
            "title": "电价机制调整",
            "advice": "先盘点高耗能订单的锁价比例",
            "source_name": "国家能源局",
            "tier_label": "一档",
            "topic_label": "能源",
            "links": [],
        },
        {
            "id": 2,
            "title": "钢材价格周度回落",
            "advice": "推迟本月补库",
            "source_name": "行业协会",
            "tier_label": "二档",
            "topic_label": "财经",
            "links": [],
        },
    ]
    data = _brief(ctx)
    section = _section(data, "intel")
    assert section["count"] == 2, section
    assert section["items"][0]["advice"].startswith("先盘点"), section["items"][0]
    assert "来源：国家能源局一档" in data["text"], data["text"]
    return "情报段落带标题、一句建议与来源档位，最多取 10 条"


def _case_text(ctx: _Ctx) -> str:
    ctx.add_todo("整理季度复盘")
    data = _brief(ctx)
    text = data["text"]
    assert text.startswith(f"{FIXED_TODAY} 每日收尾简报"), text
    assert "【今天新增的待办】1 条" in text, text
    assert "整理季度复盘" in text, text
    assert "不编造" in text, text
    return "简报文本带日期标题、分段计数与末尾说明，可直接阅读"


def _case_export(ctx: _Ctx) -> str:
    ctx.add_todo("导出验证的待办")
    ctx.intel_items = [
        {"id": 1, "title": "验证情报", "advice": "按需核对", "source_name": "验证来源", "tier_label": "一档", "links": []}
    ]
    ctx.logs.clear()
    result = ctx.service().export()
    target = Path(result["path"])
    assert target.is_file(), target
    assert target.parent == ctx.output, target
    assert target.name == f"{FIXED_TODAY} 每日收尾简报.docx", target
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        assert "word/document.xml" in names, names
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "导出验证的待办" in xml and "验证情报" in xml, xml[:400]
    actions = [log["action"] for log in ctx.logs]
    assert "file_write" in actions and "brief_export" in actions, actions
    rows = ctx.store.query("SELECT * FROM doc_outputs")
    assert any(row["path"] == str(target) for row in rows), rows
    return f"导出写入输出目录（{result['bytes']} 字节），docx 内容可读，写入与导出均留痕"


def _case_export_empty(ctx: _Ctx) -> str:
    result = ctx.service().export()
    with zipfile.ZipFile(result["path"]) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    for phrase in ("今天没有新增待办", "今天没有办结的待办", "今天没有生成文档", "今天没有生成情报"):
        assert phrase in xml, f"{phrase} 未写入 docx"
    return "没有数据时导出的 docx 如实写「今天没有…」，不留空白也不编造"


def _case_export_no_output(ctx: _Ctx) -> str:
    try:
        ctx.service(with_output=False).export()
    except BriefError as exc:
        assert exc.code == "no_dir", exc.code
        return "未设置输出目录时导出被拒绝，并提示先去设置目录"
    raise AssertionError("缺少输出目录时应报错")


def _case_undo_export(ctx: _Ctx) -> str:
    ctx.logs.clear()
    result = ctx.service().export()
    target = Path(result["path"])
    record = next(log for log in ctx.logs if log["action"] == "file_write")
    assert record["undoable"] is True, record
    message = fsops.undo_log(record)
    assert not target.exists(), target
    return f"导出后可撤销：{message}"


def _case_counts(ctx: _Ctx) -> str:
    ctx.add_todo("计数一号")
    ctx.add_todo("计数二号", status="done", done_at=f"{FIXED_TODAY}T12:00:00+08:00")
    data = _brief(ctx)
    counts = data["counts"]
    assert counts["new_todos"] == 2 and counts["done_todos"] == 1, counts
    assert counts["total"] == counts["new_todos"] + counts["done_todos"] + counts["documents"] + counts["intel"], counts
    assert data["has_data"] is True, counts
    return "四段计数与总数一致，有任意数据时 has_data 为真"


_CASES = [
    ("empty", "无数据如实说明", _case_empty),
    ("new_todos", "当天新增待办", _case_new_todos),
    ("done_todos", "当天办结待办", _case_done_todos),
    ("documents", "当天生成文档", _case_documents),
    ("intel", "今日情报要点", _case_intel),
    ("text", "简报文本可读", _case_text),
    ("export", "导出 .docx", _case_export),
    ("export_empty", "空数据导出", _case_export_empty),
    ("export_no_dir", "缺输出目录拒绝", _case_export_no_output),
    ("undo_export", "导出可撤销", _case_undo_export),
    ("counts", "计数一致性", _case_counts),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    cases: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lwa-brief-") as tmp:
        root = Path(tmp)
        for index, (case_id, title, func) in enumerate(_CASES):
            case_dir = root / f"case-{index}"
            case_dir.mkdir(parents=True, exist_ok=True)
            ctx = _Ctx(case_dir)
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
            "store": "系统临时目录内的独立 SQLite 库与临时输出目录，自检后删除",
            "scope": "只读本机数据汇总，导出只写临时输出目录，不联网",
            "note": "覆盖四段汇总口径、空数据如实说明、文本可读、导出 docx 与撤销",
        },
    }
