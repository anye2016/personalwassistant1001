"""模板库自检：内置种子、只种一次、增删改查、校验与重启持久化。

自检使用系统临时目录内的独立 SQLite 库，不改动真实模板。
"""

import sqlite3
import tempfile
import threading
import time
from pathlib import Path

from . import db
from .template_service import TemplateError, TemplateService


class _Store:
    def __init__(self, path):
        self.path = Path(path)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(db.TEMPLATE_SCHEMA)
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
        self.db_path = root / "templates.db"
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

    def service(self, store=None) -> TemplateService:
        return TemplateService(store or self.store, logger=self.logger)

    def reopened(self) -> TemplateService:
        store = _Store(self.db_path)
        self.stores.append(store)
        return self.service(store)

    def cleanup(self) -> None:
        for store in self.stores:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def _case_seed(ctx: _Ctx) -> str:
    data = ctx.service().list()
    names = [item["name"] for item in data["items"]]
    assert names[:4] == ["周报", "会议纪要", "方案", "复盘"], names
    assert all(item["builtin"] for item in data["items"][:4]), data["items"]
    assert data["counts"] == {"total": 4, "builtin": 4, "custom": 0}, data["counts"]
    assert data["seeded"] == 4, data["seeded"]
    return "首次使用自动写入 4 条内置模板：周报 / 会议纪要 / 方案 / 复盘"


def _case_seed_once(ctx: _Ctx) -> str:
    first = ctx.service().list()
    assert first["seeded"] == 4, first["seeded"]
    second = ctx.service().list()
    assert second["seeded"] == 0, second["seeded"]
    assert second["counts"]["total"] == 4, second["counts"]
    return "同一库再次读取不会重复写入内置模板"


def _case_create(ctx: _Ctx) -> str:
    svc = ctx.service()
    svc.list()
    ctx.logs.clear()
    result = svc.create("供应商评估", "请按供应商名称、合作年限、风险点、下一步动作四段输出。", category="调研")
    item = result["template"]
    assert item["builtin"] is False and item["source_label"] == "本地新增", item
    assert item["category"] == "调研", item
    assert item["prompt_chars"] > 0, item
    listing = svc.list()
    assert listing["counts"] == {"total": 5, "builtin": 4, "custom": 1}, listing["counts"]
    assert "调研" in listing["categories"], listing["categories"]
    assert any(log["action"] == "template_add" for log in ctx.logs), ctx.logs
    return "本地新增模板入库，列表与分类立即可见，新增动作留痕"


def _case_update_custom(ctx: _Ctx) -> str:
    svc = ctx.service()
    item = svc.create("临时模板", "原始提示词")["template"]
    ctx.logs.clear()
    result = svc.update(item["id"], name="临时模板（改）", prompt="改后的提示词内容", summary="一句话说明")
    updated = result["template"]
    assert updated["name"] == "临时模板（改）", updated
    assert updated["prompt"] == "改后的提示词内容", updated
    assert updated["summary"] == "一句话说明", updated
    assert any(log["action"] == "template_update" for log in ctx.logs), ctx.logs
    return "编辑本地模板后内容即时生效，编辑动作留痕"


def _case_update_builtin(ctx: _Ctx) -> str:
    svc = ctx.service()
    builtin = svc.list()["items"][0]
    result = svc.update(builtin["id"], prompt=builtin["prompt"] + "\n补充：请控制在 600 字以内。")
    updated = result["template"]
    assert updated["builtin"] is True, updated
    assert "600 字以内" in updated["prompt"], updated
    assert updated["name"] == builtin["name"], updated
    return "内置模板允许编辑，编辑后仍标为「内置」，不会被还原"


def _case_delete_custom(ctx: _Ctx) -> str:
    svc = ctx.service()
    item = svc.create("待删模板", "一些提示词")["template"]
    ctx.logs.clear()
    result = svc.remove(item["id"])
    assert result["deleted"] == item["id"], result
    assert all(entry["id"] != item["id"] for entry in svc.list()["items"]), svc.list()
    assert any(log["action"] == "template_delete" for log in ctx.logs), ctx.logs
    try:
        svc.get(item["id"])
    except TemplateError as exc:
        assert exc.status == 404, exc.status
        return "删除后列表不再出现，动作留痕；再读取返回 404"
    raise AssertionError("删除后应读取不到")


def _case_delete_builtin_no_reseed(ctx: _Ctx) -> str:
    svc = ctx.service()
    builtin = svc.list()["items"][0]
    svc.remove(builtin["id"])
    reopened = ctx.reopened()
    listing = reopened.list()
    names = [item["name"] for item in listing["items"]]
    assert builtin["name"] not in names, names
    assert listing["seeded"] == 0, listing["seeded"]
    return "删除内置模板后不再自动重建，重启（新连接）依然是删除后的状态"


def _case_empty_name(ctx: _Ctx) -> str:
    svc = ctx.service()
    try:
        svc.create("   ", "提示词")
    except TemplateError as exc:
        assert exc.code == "empty_name", exc.code
        return "模板名称为空时拒绝保存，并提示填写名称"
    raise AssertionError("空名称应被拒绝")


def _case_empty_prompt(ctx: _Ctx) -> str:
    svc = ctx.service()
    try:
        svc.create("只有名字", "   ")
    except TemplateError as exc:
        assert exc.code == "empty_prompt", exc.code
        return "提示词为空时拒绝保存，避免套用出空内容"
    raise AssertionError("空提示词应被拒绝")


def _case_prompt_too_long(ctx: _Ctx) -> str:
    svc = ctx.service()
    try:
        svc.create("超长模板", "长" * 4001)
    except TemplateError as exc:
        assert exc.code == "prompt_too_long", exc.code
        return "提示词超过 4000 字时拒绝，避免把整篇文档塞进模板"
    raise AssertionError("超长提示词应被拒绝")


def _case_persist(ctx: _Ctx) -> str:
    svc = ctx.service()
    item = svc.create("重启后还应该在", "重启校验提示词")["template"]
    reopened = ctx.reopened()
    listing = reopened.list()
    assert any(entry["id"] == item["id"] for entry in listing["items"]), listing
    return "新连接（模拟重启）读取同一库文件，本地新增模板仍在"


_CASES = [
    ("seed", "内置模板初始化", _case_seed),
    ("seed_once", "内置只初始化一次", _case_seed_once),
    ("create", "本地新增", _case_create),
    ("update", "编辑本地模板", _case_update_custom),
    ("update_builtin", "编辑内置模板", _case_update_builtin),
    ("delete", "删除与留痕", _case_delete_custom),
    ("delete_builtin", "删除内置不重建", _case_delete_builtin_no_reseed),
    ("empty_name", "空名称拒绝", _case_empty_name),
    ("empty_prompt", "空提示词拒绝", _case_empty_prompt),
    ("long_prompt", "超长提示词拒绝", _case_prompt_too_long),
    ("persist", "重启持久化", _case_persist),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    cases: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lwa-template-") as tmp:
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
            "store": "系统临时目录内的独立 SQLite 库，自检后删除",
            "scope": "只读写临时库，不写用户目录、不联网",
            "note": "覆盖内置种子、只种一次、增删改查、校验拒绝与重启持久化",
        },
    }
