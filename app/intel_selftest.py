"""M7 每日情报自检：触发与补跑、来源档位、合并、产出量、标注、边界与留存。

自检使用系统临时目录内的独立 SQLite 库与注入的本地抓取器/模型替身，
不访问互联网、不改动用户真实情报与设置。
"""

import copy
import json
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import db, settings_store
from .intel_service import IntelError, IntelService, fetch_source

NOW = "2026-12-21T09:00:00+08:00"


def _at(text: str) -> datetime:
    return datetime.fromisoformat(text)


class _Store:
    def __init__(self, path):
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(db.INTEL_SCHEMA + db.TODO_SCHEMA)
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

    def close(self):
        self._conn.close()


class _Model:
    def __init__(self, *, fail=False, content=None, usage=None, cost=None, duration_ms=0):
        self.calls = 0
        self.fail = fail
        self.content = content
        self.usage = usage
        self.cost = cost
        self.duration_ms = duration_ms
        self.last = None

    def run(self, **kwargs):
        self.calls += 1
        self.last = kwargs
        if self.fail:
            raise RuntimeError("stub model down")
        if self.content is not None:
            payload = {"content": self.content, "model": "fake-intel"}
            if self.usage is not None:
                payload["usage"] = self.usage
            if self.cost is not None:
                payload["cost_cny"] = self.cost
            payload["duration_ms"] = self.duration_ms
            return payload
        data = {
            "items": [
                {"index": index, "points": f"模型提炼要点 {index}", "advice": "建议今天评估影响并决定是否跟进。"}
                for index in range(1, 6)
            ]
        }
        payload = {"content": json.dumps(data, ensure_ascii=False), "model": "fake-intel"}
        if self.usage is not None:
            payload["usage"] = self.usage
        if self.cost is not None:
            payload["cost_cny"] = self.cost
        payload["duration_ms"] = self.duration_ms
        return payload


def _merge(base, override):
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def _source(
    source_id: str,
    tier: int,
    site: str,
    url: str = "",
    fetch: str = "html",
    enabled: bool = True,
    topic: str = "finance",
) -> dict:
    return {
        "id": source_id,
        "tier": tier,
        "topic": topic,
        "site": site,
        "domain": "",
        "column": f"{site}栏目",
        "url": url,
        "fetch": fetch,
        "enabled": enabled,
    }


HTML_PAGE = """<!doctype html><html><body>
<div><a href="/article-1">测试标题：中央经济工作会议召开</a></div>
<div><a href="/article-2">第二条测试新闻标题内容</a></div>
</body></html>"""

RSS_PAGE = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>测试源</title>
<item><title>RSS 测试标题一</title><link>http://example.com/rss/1</link><description><![CDATA[<p>摘要内容</p>]]></description></item>
<item><title>RSS 测试标题二</title><link>http://example.com/rss/2</link><description>第二条摘要</description></item>
</channel></rss>"""


class _StubHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/feed"):
            body, ctype = RSS_PAGE.encode("utf-8"), "application/rss+xml; charset=utf-8"
        else:
            body, ctype = HTML_PAGE.encode("utf-8"), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D401 - 静默
        return


class _Ctx:
    def __init__(self, root: Path, base_url: str = ""):
        self.root = root
        self.base_url = base_url
        self.stores: list[_Store] = []
        self.logs: list[dict] = []
        self.fetch_calls: list[str] = []
        self.data: dict[str, list[dict]] = {}
        self.fail_sources: set[str] = set()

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

    def fetcher(self, source, settings):
        self.fetch_calls.append(source["id"])
        if source["id"] in self.fail_sources:
            raise RuntimeError("连接超时")
        return {"items": list(self.data.get(source["id"], [])), "error": None}

    def context(self) -> dict:
        return {"profile_excerpt": "# 个人工作画像\n- 供应商年度评估", "keyword": "供应商年度评估", "todos": ["供应商年度评估"]}

    def settings(self, *, sources=None, network=True, **overrides) -> dict:
        data = copy.deepcopy(settings_store.DEFAULTS)
        data["network"] = {"enabled": network}
        data["routing"] = {key: "external" for key in data["routing"]}
        data["models"] = {
            "ollama": {"base_url": "http://127.0.0.1:1", "name": ""},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "fake", "api_key": "k"},
            "mock": {"enabled": True},
            "timeout_seconds": 5.0,
        }
        if sources is not None:
            data["intel"]["sources"] = sources
            data["intel"]["sources_configured"] = True
        # 自检数据是构造出来的短标题，默认关掉旧稿与主题过滤，避免误杀；
        # 过滤能力由 topic_filter / old_filter 两个专用用例单独验证。
        data["intel"]["max_age_days"] = 0
        data["intel"]["topic_filter"] = {"enabled": False, "include": [], "exclude": []}
        return _merge(data, overrides)

    def service(self, name: str, *, settings=None, model=None) -> IntelService:
        store = _Store(self.root / f"{name}.db")
        self.stores.append(store)
        return IntelService(
            store,
            settings=settings or self.settings(),
            logger=self.logger,
            fetcher=self.fetcher,
            model=model,
            context_provider=self.context,
            article_fetcher=lambda url: "",
        )

    def cleanup(self):
        for store in self.stores:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def _item(title, url="https://example.com/a", summary=""):
    return {"title": title, "url": url, "summary": summary}


THREE_SOURCES = [
    _source("s1", 1, "中国政府网", "https://example.com/s1"),
    _source("s2", 2, "人民网", "https://example.com/s2"),
    _source("s3", 3, "行业论坛", "https://example.com/s3"),
]


def _seed(ctx: _Ctx) -> None:
    ctx.data = {
        "s1": [_item("中央经济工作会议部署明年重点工作", "https://example.com/s1/1")],
        "s2": [_item("人民网解读宏观经济政策走向", "https://example.com/s2/1")],
        "s3": [_item("行业社区讨论供应链新变化", "https://example.com/s3/1")],
    }


# ---------- 用例 ----------


def _case_scheduled_trigger(ctx: _Ctx) -> str:
    _seed(ctx)
    svc = ctx.service("scheduled", settings=ctx.settings(sources=THREE_SOURCES))
    result = svc.tick(_at("2026-12-21T08:30:10+08:00"), trigger="scheduled")
    assert result["status"] == "ok", result
    batch = svc._batch_by_date("2026-12-21")
    assert batch["trigger"] == "scheduled" and batch["is_catchup"] is False, batch
    assert 3 <= batch["item_count"] <= 5, batch
    assert batch["generated_at"], batch
    return "运行期到点触发一次，生成 3 条，标注定时触发与真实生成时间，不标补跑"


def _case_before_due(ctx: _Ctx) -> str:
    _seed(ctx)
    svc = ctx.service("before", settings=ctx.settings(sources=THREE_SOURCES))
    model = _Model()
    svc._model = model
    result = svc.tick(_at("2026-12-21T08:00:00+08:00"), trigger="scheduled")
    assert result["status"] == "not_due", result
    assert svc.store().query("SELECT COUNT(*) AS n FROM intel_batches")[0]["n"] == 0
    assert ctx.fetch_calls == [] and model.calls == 0
    return "未到 08:30 不触发，也不提前抓取或消耗模型调用"


def _case_catchup(ctx: _Ctx) -> str:
    _seed(ctx)
    svc = ctx.service("catchup", settings=ctx.settings(sources=THREE_SOURCES))
    result = svc.tick(_at("2026-12-21T09:15:00+08:00"), trigger="startup")
    assert result["status"] == "ok", result
    batch = svc._batch_by_date("2026-12-21")
    assert batch["is_catchup"] is True and batch["trigger"] == "startup", batch
    assert batch["generated_at"], batch
    return "已过 08:30 后启动补跑一次，批次标记补跑与实际生成时间"


def _case_once_per_day(ctx: _Ctx) -> str:
    _seed(ctx)
    svc = ctx.service("once", settings=ctx.settings(sources=THREE_SOURCES))
    model = _Model()
    svc._model = model
    first = svc.tick(_at("2026-12-21T08:30:05+08:00"), trigger="scheduled")
    assert first["status"] == "ok", first
    calls_after_first = model.calls
    second = svc.tick(_at("2026-12-21T10:00:00+08:00"), trigger="manual")
    assert second["status"] == "exists", second
    assert model.calls == calls_after_first, (calls_after_first, model.calls)
    assert svc.store().query("SELECT COUNT(*) AS n FROM intel_batches")[0]["n"] == 1
    assert svc.today(_at("2026-12-21T11:00:00+08:00"))["generated"] is True
    return "同一自然日只生成一次；再次判定/刷新返回既有批次，不重复消耗模型调用"


def _case_network_off(ctx: _Ctx) -> str:
    _seed(ctx)
    settings = ctx.settings(sources=THREE_SOURCES, network=False)
    svc = ctx.service("netoff", settings=settings)
    model = _Model()
    svc._model = model
    result = svc.tick(_at(NOW), trigger="startup")
    assert result["status"] == "skipped" and result["reason"] == "network_off", result
    assert ctx.fetch_calls == [] and model.calls == 0
    status = svc.status(_at(NOW))
    assert status["network_enabled"] is False and "联网总开关" in status["notice"], status
    return "联网总开关关闭时不抓取、不调用外部模型，并在情报栏提示原因"


def _case_item_fields(ctx: _Ctx) -> str:
    _seed(ctx)
    svc = ctx.service("fields", settings=ctx.settings(sources=THREE_SOURCES))
    svc.tick(_at(NOW), trigger="startup")
    items = svc.today(_at(NOW))["items"]
    assert items, items
    for item in items:
        for key in ("title", "points", "advice", "source_name", "source_tier", "source_url", "fetched_at", "links"):
            assert item.get(key) not in (None, "", []), (key, item)
        assert item["source_tier"] in (1, 2, 3), item
        assert item["advice"].endswith("。"), item["advice"]
        assert item["source_url"].startswith("http"), item
    return "每条含标题、来源、档位、提炼要点、一句建议、原文链接与抓取时间"


def _case_not_padded(ctx: _Ctx) -> str:
    ctx.data = {"s1": [_item("第一条候选"), _item("第二条候选", "https://example.com/x2")]}
    settings = ctx.settings(sources=[_source("s1", 1, "中国政府网", "https://example.com/s1")])
    svc = ctx.service("nopad", settings=settings)
    result = svc.tick(_at(NOW), trigger="startup")
    assert result["status"] == "ok" and result["item_count"] == 2, result
    assert len(svc.today(_at(NOW))["items"]) == 2
    return "候选不足 3 条时如实展示 2 条，不凑数、不编造"


def _case_empty(ctx: _Ctx) -> str:
    ctx.data = {"s1": []}
    settings = ctx.settings(sources=[_source("s1", 1, "中国政府网", "https://example.com/s1")])
    svc = ctx.service("empty", settings=settings)
    result = svc.tick(_at(NOW), trigger="startup")
    assert result["status"] == "empty" and result["item_count"] == 0, result
    today = svc.today(_at(NOW))
    assert today["items"] == [] and today["batch"]["item_count"] == 0, today
    return "无有效情报时生成空批次并展示「今日无值得关注的信息」，不生成空条目"


def _case_tier_from_config(ctx: _Ctx) -> str:
    ctx.data = {
        "s1": [_item("解读：中央经济工作会议释放哪些信号", "https://example.com/s1/1")],
        "s2": [_item("会议前瞻：专家解读政策方向", "https://example.com/s2/1")],
    }
    settings = ctx.settings(
        sources=[
            _source("s1", 1, "中国政府网", "https://example.com/s1"),
            _source("s2", 2, "人民网", "https://example.com/s2"),
        ]
    )
    svc = ctx.service("tiercfg", settings=settings)
    svc.tick(_at(NOW), trigger="startup")
    items = svc.today(_at(NOW))["items"]
    tiers = {item["title"]: item["source_tier"] for item in items}
    assert tiers["解读：中央经济工作会议释放哪些信号"] == 1, tiers
    assert tiers["会议前瞻：专家解读政策方向"] == 2, tiers
    return "标题带「解读」也不影响档位：source_tier 直接取自来源配置，模型不参与判定"


def _case_merge(ctx: _Ctx) -> str:
    ctx.data = {
        "s1": [_item("中央经济工作会议部署明年重点工作", "https://example.com/s1/1")],
        "s2": [_item("中央经济工作会议部署明年重点任务", "https://example.com/s2/1")],
    }
    settings = ctx.settings(
        sources=[
            _source("s1", 1, "中国政府网", "https://example.com/s1"),
            _source("s2", 2, "人民网", "https://example.com/s2"),
        ]
    )
    svc = ctx.service("merge", settings=settings)
    svc.tick(_at(NOW), trigger="startup")
    items = svc.today(_at(NOW))["items"]
    assert len(items) == 1, items
    item = items[0]
    assert item["source_tier"] == 1, item
    assert len(item["links"]) == 2, item
    batch = svc._batch_by_date("2026-12-21")
    assert batch["candidates"] == 2 and batch["item_count"] == 1 and batch["merged"] == 1, batch
    return "同一事件多源合并为一条：条目数减少、档位取最高（最小值）、保留全部来源链接"


def _case_tier_order(ctx: _Ctx) -> str:
    ctx.data = {
        "s2": [_item("二档媒体报道经济数据", "https://example.com/s2/1")],
        "s1": [_item("一档会议发布重要部署", "https://example.com/s1/1")],
    }
    settings = ctx.settings(
        sources=[
            _source("s2", 2, "人民网", "https://example.com/s2"),
            _source("s1", 1, "中国政府网", "https://example.com/s1"),
        ]
    )
    svc = ctx.service("order", settings=settings)
    svc.tick(_at(NOW), trigger="startup")
    items = svc.today(_at(NOW))["items"]
    assert [item["source_tier"] for item in items] == sorted(item["source_tier"] for item in items), items
    assert items[0]["source_tier"] == 1, items
    return "一档来源信息优先展示，二档随后"


def _case_partial_failure(ctx: _Ctx) -> str:
    ctx.data = {"s2": [_item("人民网正常返回的一条"), _item("人民网正常返回的第二条", "https://example.com/s2/2")]}
    ctx.fail_sources = {"s1"}
    settings = ctx.settings(
        sources=[
            _source("s1", 1, "中国政府网", "https://example.com/s1"),
            _source("s2", 2, "人民网", "https://example.com/s2"),
        ]
    )
    svc = ctx.service("partial", settings=settings)
    result = svc.tick(_at(NOW), trigger="startup")
    assert result["status"] == "ok" and result["sources_failed"] == 1, result
    batch = svc._batch_by_date("2026-12-21")
    assert batch["sources_failed"] == 1 and "中国政府网" in batch["failure_note"], batch
    fails = [item for item in ctx.logs if item["action"] == "intel_fetch" and item["result"] == "fail"]
    assert fails and fails[0]["detail"]["url"] == "https://example.com/s1", fails
    return "单源失败不影响整批：其余来源照常产出，界面与日志明示失败来源与原因"


def _case_labels(ctx: _Ctx) -> str:
    ctx.data = {
        "s2": [_item("二档媒体的解读文章", "https://example.com/s2/1")],
        "s3": [_item("三档社区未经证实的线索", "https://example.com/s3/1")],
    }
    settings = ctx.settings(
        sources=[
            _source("s2", 2, "人民网", "https://example.com/s2"),
            _source("s3", 3, "行业论坛", "https://example.com/s3"),
        ]
    )
    svc = ctx.service("labels", settings=settings)
    svc.tick(_at(NOW), trigger="startup")
    items = svc.today(_at(NOW))["items"]
    by_tier = {item["source_tier"]: item for item in items}
    assert by_tier[2]["is_interpretation"] is True and "解读" in by_tier[2]["source_tags"], by_tier[2]
    assert by_tier[3]["is_unverified"] is True and "未经证实" in by_tier[3]["source_tags"], by_tier[3]
    return "二档条目标注「解读」，三档条目标注「未经证实」，没有无来源标注的条目"


def _case_pending_sources(ctx: _Ctx) -> str:
    settings = ctx.settings(
        sources=[
            _source("s1", 1, "中国政府网"),
            _source("s2", 2, "人民网"),
            _source("s3", 3, "行业论坛"),
        ]
    )
    svc = ctx.service("pending", settings=settings)
    result = svc.tick(_at(NOW), trigger="startup")
    assert result["status"] == "skipped" and result["reason"] == "no_sources", result
    status = svc.status(_at(NOW))
    assert status["sources"]["pending"] == 3 and status["sources"]["ready"] == 0, status["sources"]
    assert ctx.fetch_calls == [] and status["generated"] is False
    return "一、二、三档 URL 都为空时显示「待配置」，不抓取、不编造来源，也不生成空批次"


def _case_retention(ctx: _Ctx) -> str:
    svc = ctx.service("retention", settings=ctx.settings(sources=THREE_SOURCES))
    store = svc.store()
    old = store.execute(
        "INSERT INTO intel_batches(batch_date, status, started_at, created_at) VALUES(?,?,?,?)",
        ("2026-11-20", "ok", NOW, NOW),
    )
    mid = store.execute(
        "INSERT INTO intel_batches(batch_date, status, started_at, created_at) VALUES(?,?,?,?)",
        ("2026-11-23", "ok", NOW, NOW),
    )
    removed = svc.cleanup(_at(NOW))
    dates = {row["batch_date"] for row in store.query("SELECT batch_date FROM intel_batches")}
    assert removed == 1, removed
    assert "2026-11-20" not in dates and "2026-11-23" in dates, dates
    assert old and mid
    return "库内保留 30 天：31 天前的批次被清理，29 天前的批次保留（仅用于去重与排障）"


def _case_cross_day_dedup(ctx: _Ctx) -> str:
    ctx.data = {"s1": [_item("中央经济工作会议部署明年重点工作", "https://example.com/s1/1")]}
    settings = ctx.settings(sources=[_source("s1", 1, "中国政府网", "https://example.com/s1")])
    svc = ctx.service("dedup", settings=settings)
    first = svc.tick(_at("2026-12-20T09:00:00+08:00"), trigger="startup")
    assert first["status"] == "ok", first
    second = svc.tick(_at("2026-12-21T09:00:00+08:00"), trigger="startup")
    assert second["status"] == "empty", second
    assert svc.today(_at("2026-12-21T09:30:00+08:00"))["items"] == []
    return "同一事件跨天去重：30 天内已出现过的条目不再进入新批次"


def _case_seen_withdraw(ctx: _Ctx) -> str:
    _seed(ctx)
    svc = ctx.service("seen", settings=ctx.settings(sources=THREE_SOURCES))
    svc.tick(_at(NOW), trigger="startup")
    status = svc.today(_at(NOW))
    assert status["unread"] == 3, status["unread"]
    marked = svc.mark_seen(_at(NOW))
    assert marked == 3 and svc.today(_at(NOW))["unread"] == 0
    item_id = status["items"][0]["id"]
    result = svc.withdraw(item_id, _at(NOW))
    assert "不撤销" in result["message"], result
    after = svc.today(_at(NOW))
    assert len(after["items"]) == 2 and all(item["id"] != item_id for item in after["items"]), after
    logs = [item for item in ctx.logs if item["action"] == "intel_withdraw"]
    assert logs and "不撤销" in logs[0]["summary"], logs
    return "未读角标按条目计数；展开后标记已读；撤下仅从本地展示移除，文案不写「撤销抓取」"


def _case_mock_label(ctx: _Ctx) -> str:
    _seed(ctx)
    svc = ctx.service("mock", settings=ctx.settings(sources=THREE_SOURCES))
    svc.tick(_at(NOW), trigger="startup")
    batch = svc._batch_by_date("2026-12-21")
    assert batch["model_state"] == "mock", batch
    assert "未调用模型" in batch["model_label"], batch
    assert batch["model_note"], batch
    assert "供应商年度评估" in svc.today(_at(NOW))["items"][0]["advice"]
    return "模型通道未配置时用本地规则提炼，批次明确标注模拟通道与未调用模型，建议关联进行中待办"


def _case_model_injected(ctx: _Ctx) -> str:
    _seed(ctx)
    model = _Model()
    svc = ctx.service("realmodel", settings=ctx.settings(sources=THREE_SOURCES), model=model)
    svc.tick(_at(NOW), trigger="startup")
    batch = svc._batch_by_date("2026-12-21")
    assert batch["model_state"] == "model" and batch["model_label"] == "fake-intel", batch
    assert model.calls == 1, model.calls
    items = svc.today(_at(NOW))["items"]
    assert items[0]["points"].startswith("模型提炼要点"), items[0]
    assert items[0]["source_tier"] == 1, items[0]
    return "配置真实通道时只调用一次提炼模型；要点来自模型，档位仍来自来源配置"


def _case_model_fail_fallback(ctx: _Ctx) -> str:
    _seed(ctx)
    model = _Model(fail=True)
    svc = ctx.service("modelfail", settings=ctx.settings(sources=THREE_SOURCES), model=model)
    result = svc.tick(_at(NOW), trigger="startup")
    assert result["status"] == "ok", result
    batch = svc._batch_by_date("2026-12-21")
    assert batch["model_state"] == "mock" and "不可用" in batch["model_note"], batch
    assert "模拟通道" in batch["model_label"], batch
    return "真实模型调用失败时回退本地规则提炼，并注明失败原因与未调用模型"


def _case_history_boundary(ctx: _Ctx) -> str:
    _seed(ctx)
    svc = ctx.service("nohistory", settings=ctx.settings(sources=THREE_SOURCES))
    svc.tick(_at(NOW), trigger="startup")
    status = svc.today(_at(NOW))
    assert status["limits"]["no_history"] is True, status["limits"]
    assert "history" not in status and "dates" not in status
    return "当日接口只返回今天，不提供按日期查询历史的结构；留存仅用于去重与排障"


def _case_fetch_html(ctx: _Ctx) -> str:
    source = _source("local-html", 1, "本地测试站", f"{ctx.base_url}/list", "html")
    result = fetch_source(source, ctx.settings(network=True))
    titles = [item["title"] for item in result["items"]]
    assert "测试标题：中央经济工作会议召开" in titles, titles
    assert result["items"][0]["url"].startswith(ctx.base_url), result["items"][0]
    return "列表页 HTML 解析：只请求配置 URL，提取标题与绝对链接，不跟随外链"


def _case_fetch_rss(ctx: _Ctx) -> str:
    source = _source("local-rss", 2, "本地测试源", f"{ctx.base_url}/feed.rss", "rss")
    result = fetch_source(source, ctx.settings(network=True))
    titles = [item["title"] for item in result["items"]]
    assert titles[:2] == ["RSS 测试标题一", "RSS 测试标题二"], titles
    assert "摘要内容" in result["items"][0]["summary"], result["items"][0]
    return "RSS / Atom 解析：读取标题、链接与摘要，摘要去掉 HTML 标签"


def _case_fetch_network_off(ctx: _Ctx) -> str:
    source = _source("local-html", 1, "本地测试站", f"{ctx.base_url}/list", "html")
    try:
        fetch_source(source, ctx.settings(network=False))
        raise AssertionError("联网关闭时不应抓取")
    except RuntimeError as exc:
        assert "联网" in str(exc), exc
    return "联网总开关关闭时抓取函数直接拒绝，不产生任何出站请求"


def _case_topic_filter(ctx: _Ctx) -> str:
    ctx.data = {
        "s1": [
            _item("A股三大指数集体收涨", "https://example.com/s1/1"),
            _item("全国足球联赛决赛落幕", "https://example.com/s1/2"),
            _item("央行下调存款准备金率", "https://example.com/s1/3"),
        ]
    }
    settings = ctx.settings(
        sources=THREE_SOURCES[:1],
        intel={"topic_filter": {"enabled": True, "include": ["股", "经济", "央行"], "exclude": ["足球"]}},
    )
    svc = ctx.service("topic", settings=settings)
    result = svc.tick(_at("2026-12-21T09:00:00+08:00"))
    assert result["status"] == "ok", result
    titles = [row["title"] for row in svc.store().query("SELECT title FROM intel_items ORDER BY id")]
    assert titles and all("足球" not in title for title in titles), titles
    assert all(any(word in title for word in ("股", "经济", "央行")) for title in titles), titles
    return f"财经主题过滤生效：体育等非财经条目被剔除，只保留 {len(titles)} 条财经内容"


def _case_old_items(ctx: _Ctx) -> str:
    ctx.data = {
        "s1": [
            _item("中央经济工作会议旧稿回顾", "https://example.com/20261201/b8859a78ad1743aeba8fdeadff3651bb/c.html"),
            _item("央行发布最新金融数据", "https://example.com/20261220/26fb9370c43e45f7b513c09a608d2966/c.html"),
            _item("制造业景气度继续回升", "https://example.com/20261221/5d93bddc8f99445d8eeefd3da2a89b26/c.html"),
        ]
    }
    settings = ctx.settings(sources=THREE_SOURCES[:1], intel={"max_age_days": 3})
    svc = ctx.service("old", settings=settings)
    result = svc.tick(_at("2026-12-21T09:00:00+08:00"))
    assert result["status"] == "ok", result
    titles = [row["title"] for row in svc.store().query("SELECT title FROM intel_items ORDER BY id")]
    assert titles and all("旧稿" not in title for title in titles), titles
    return f"旧稿过滤生效：超出 {3} 天的条目被剔除，只保留 {len(titles)} 条近期财经内容"


def _case_model_select_merge(ctx: _Ctx) -> str:
    ctx.data = {
        "s1": [_item("国家能源局发布新型储能发展方案", "https://example.com/s1/1")],
        "s2": [_item("新型储能发展方案明确装机目标", "https://example.com/s2/1")],
        "s3": [_item("某银行下调存款挂牌利率", "https://example.com/s3/1")],
    }
    settings = ctx.settings(
        sources=[
            _source("s1", 1, "国家能源局", "https://example.com/s1", topic="energy_policy"),
            _source("s2", 2, "新华网", "https://example.com/s2", topic="energy_policy"),
            _source("s3", 2, "人民网", "https://example.com/s3", topic="finance"),
        ]
    )
    content = json.dumps(
        {
            "items": [
                {
                    "indexes": [1, 2],
                    "title": "国家能源局发布新型储能发展方案",
                    "topic": "energy_policy",
                    "points": "方案提出到 2030 年新型储能装机目标，并明确并网与电价机制。",
                    "advice": "与你的新能源项目相关，建议今天核对装机口径与并网条件。",
                }
            ]
        },
        ensure_ascii=False,
    )
    model = _Model(content=content)
    svc = ctx.service("modelselect", settings=settings, model=model)
    svc.tick(_at(NOW), trigger="startup")
    items = svc.today(_at(NOW))["items"]
    assert len(items) == 1, items
    assert items[0]["source_tier"] == 1 and len(items[0]["links"]) == 2, items[0]
    assert items[0]["topic"] == "energy_policy" and items[0]["topic_label"] == "能源政策", items[0]
    assert items[0]["points"].startswith("方案提出"), items[0]
    prompt = model.last["messages"][1]["content"]
    assert "【候选】" in prompt and "国家能源局" in prompt and "snippet" in prompt, prompt[:200]
    batch = svc._batch_by_date("2026-12-21")
    assert batch["model_state"] == "model" and batch["merged"] == 1, batch
    return "模型按编号选题并合并同一事件：两条候选合成一条，档位取最高，主题标为能源政策"


def _case_model_invalid_json(ctx: _Ctx) -> str:
    _seed(ctx)
    model = _Model(content="这不是 JSON，模型跑偏了")
    svc = ctx.service("badjson", settings=ctx.settings(sources=THREE_SOURCES), model=model)
    result = svc.tick(_at(NOW), trigger="startup")
    assert result["status"] == "ok", result
    batch = svc._batch_by_date("2026-12-21")
    assert batch["model_state"] == "mock" and "不合规" in batch["model_note"], batch
    assert len(svc.today(_at(NOW))["items"]) == 3, batch
    return "模型返回非 JSON 时判定为不合规，回退本地规则兜底并写明原因，不产生空批次"


def _case_model_usage(ctx: _Ctx) -> str:
    _seed(ctx)
    model = _Model(
        content=json.dumps(
            {
                "items": [
                    {
                        "index": index,
                        "points": f"模型要点 {index}",
                        "advice": "建议今天评估影响并决定是否跟进。",
                    }
                    for index in range(1, 4)
                ]
            },
            ensure_ascii=False,
        ),
        usage={"input_tokens": 1200, "output_tokens": 300},
        cost=0.0123,
        duration_ms=2400,
    )
    svc = ctx.service("usage", settings=ctx.settings(sources=THREE_SOURCES), model=model)
    svc.tick(_at(NOW), trigger="startup")
    batch = svc._batch_by_date("2026-12-21")
    assert batch["model_input_tokens"] == 1200 and batch["model_output_tokens"] == 300, batch
    assert abs(float(batch["model_cost_cny"]) - 0.0123) < 1e-9, batch
    assert batch["model_duration_ms"] == 2400, batch
    status = svc.today(_at(NOW))
    assert status["model"]["cost_cny"] == 0.0123 and status["model"]["input_tokens"] == 1200, status["model"]
    assert "输入 1200" in batch["model_note"], batch["model_note"]
    return "调用后按实际用量记录 tokens、费用与耗时：写入批次字段，并在情报状态中回传"


def _case_energy_topic_filter(ctx: _Ctx) -> str:
    ctx.data = {
        "s1": [
            _item("国家能源局部署新型储能并网工作", "https://example.com/s1/1"),
            _item("央行下调存款准备金率", "https://example.com/s1/2"),
            _item("全国足球联赛决赛落幕", "https://example.com/s1/3"),
        ]
    }
    settings = ctx.settings(
        sources=[_source("s1", 1, "国家能源局", "https://example.com/s1", topic="energy_policy")],
        intel={
            "topic_filter": {
                "enabled": True,
                "topics": {"finance": ["央行", "存款"], "energy": ["储能", "能源局"]},
                "exclude": ["足球"],
            }
        },
    )
    svc = ctx.service("energytopic", settings=settings)
    result = svc.tick(_at("2026-12-21T09:00:00+08:00"))
    assert result["status"] == "ok", result
    titles = [row["title"] for row in svc.store().query("SELECT title FROM intel_items ORDER BY id")]
    assert titles == ["国家能源局部署新型储能并网工作"], titles
    return "能源来源按能源关键词组过滤：财经与体育条目被剔除，只保留能源政策内容"


_CASES = [
    ("scheduled_trigger", "08:30 定时触发", _case_scheduled_trigger),
    ("before_due", "未到点不触发", _case_before_due),
    ("catchup", "启动补跑与标注", _case_catchup),
    ("once_per_day", "同日只生成一次", _case_once_per_day),
    ("network_off", "联网关闭不抓取", _case_network_off),
    ("item_fields", "单条字段完整", _case_item_fields),
    ("not_padded", "不足不凑数", _case_not_padded),
    ("empty", "无情报不编造", _case_empty),
    ("tier_from_config", "档位来自配置", _case_tier_from_config),
    ("merge", "多源合并与最高档", _case_merge),
    ("tier_order", "一档优先展示", _case_tier_order),
    ("partial_failure", "部分来源失败明示", _case_partial_failure),
    ("labels", "解读与未经证实标注", _case_labels),
    ("pending_sources", "来源待配置", _case_pending_sources),
    ("retention", "30 天留存与清理", _case_retention),
    ("cross_day_dedup", "跨天去重", _case_cross_day_dedup),
    ("seen_withdraw", "未读与本地撤下", _case_seen_withdraw),
    ("mock_label", "模拟通道标注", _case_mock_label),
    ("model_injected", "真实模型提炼", _case_model_injected),
    ("model_fail", "模型失败回退", _case_model_fail_fallback),
    ("history_boundary", "无历史回看入口", _case_history_boundary),
    ("fetch_html", "列表页 HTML 解析", _case_fetch_html),
    ("fetch_rss", "RSS 解析", _case_fetch_rss),
    ("fetch_network_off", "关闭联网不抓取", _case_fetch_network_off),
    ("topic_filter", "财经主题过滤", _case_topic_filter),
    ("old_items", "旧稿日期过滤", _case_old_items),
    ("model_select_merge", "模型选题与合并", _case_model_select_merge),
    ("model_invalid_json", "模型输出不合规回退", _case_model_invalid_json),
    ("model_usage", "模型用量与费用记录", _case_model_usage),
    ("energy_topic_filter", "能源主题过滤", _case_energy_topic_filter),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    cases: list[dict] = []
    import tempfile

    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    with tempfile.TemporaryDirectory(prefix="lwa-intel-") as tmp:
        ctx = _Ctx(Path(tmp), base_url)
        try:
            for case_id, title, func in _CASES:
                ctx.logs.clear()
                ctx.fetch_calls.clear()
                ctx.fail_sources = set()
                ctx.data = {}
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
            server.shutdown()
            server.server_close()

    passed = sum(1 for case in cases if case["passed"])
    return {
        "ok": passed == len(cases),
        "total": len(cases),
        "passed": passed,
        "failed": len(cases) - passed,
        "duration_ms": int((time.perf_counter() - started) * 1000),
        "cases": cases,
        "environment": {
            "store": "系统临时目录内的独立 SQLite 库，自检后删除；不改动真实情报与设置",
            "network": "抓取器与模型均为本地注入替身，未访问互联网、未产生费用",
            "note": "自检验证触发/补跑、同日一次、档位继承、多源合并、产出量、失败明示、30 天留存与撤下显示",
        },
    }
