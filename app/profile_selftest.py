"""M4 画像与风格自检：版本链、差异确认、回滚、规则提取与两阶段模型生成。

自检使用独立的临时 SQLite 库，不改动用户真实画像与版本链；
模型生成用例只连本机模拟服务端，不访问互联网，也不产生真实费用记录。
"""

import copy
import threading
import time
from pathlib import Path

from . import settings_store
from .profile_service import ProfileError, ProfileService, SqliteStore
from .selftest import _StubHandler, _StubServer

_SCAN_CTX = {
    "job_id": 1,
    "work_dir": "/demo",
    "total_docx": 6,
    "counts": {"会议与纪要": 3, "合同与协议": 2, "财务与预算": 1},
    "docs": [
        {
            "rel_path": "会议/周例会纪要-1221.docx",
            "category": "会议与纪要",
            "text": "会议议程：本周进度同步。\n结论：下周一前完成接口联调。",
        },
        {
            "rel_path": "合同/2026年度采购框架协议.docx",
            "category": "合同与协议",
            "text": "本合同约定采购范围与交付。\n保密义务与违约责任。",
        },
        {
            "rel_path": "财务/2026年度预算与成本说明.docx",
            "category": "财务与预算",
            "text": "预算编制说明。\n成本与费用汇总。\n1. 差旅费用按季度结算。",
        },
    ],
}


class _Ctx:
    def __init__(self, root: Path, base_url: str | None, server=None):
        self.root = root
        self.base_url = base_url
        self.server = server
        self.stores: list[SqliteStore] = []
        self.model_calls: list[dict] = []

    def recorder(self, **kwargs) -> int:
        self.model_calls.append(kwargs)
        return len(self.model_calls)

    def base_settings(self, **overrides) -> dict:
        settings = copy.deepcopy(settings_store.DEFAULTS)
        settings["work_dir"] = "/demo"
        settings["network"] = {"enabled": True}
        settings["daily_cap"] = {"enabled": False, "cny": 5.0}
        settings["routing"] = {key: "local" for key in settings["routing"]}
        settings["models"] = {
            "ollama": {"base_url": self.base_url or "http://127.0.0.1:1", "name": "stub-model"},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "stub-model", "api_key": ""},
            "timeout_seconds": 8.0,
        }
        for key, value in overrides.items():
            if isinstance(value, dict) and isinstance(settings.get(key), dict):
                settings[key].update(value)
            else:
                settings[key] = value
        return settings

    def service(self, name: str, *, scan=None, settings: dict | None = None, recorder=True) -> ProfileService:
        store = SqliteStore(self.root / f"{name}.db")
        self.stores.append(store)
        return ProfileService(
            store,
            settings=settings or self.base_settings(),
            scan_provider=(lambda: _SCAN_CTX) if scan is None else scan,
            recorder=self.recorder if recorder else None,
        )

    def cleanup(self) -> None:
        for store in self.stores:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass


def _case_seed_once(ctx: _Ctx) -> str:
    svc = ctx.service("seed")
    first = svc.status()
    second = svc.status()
    for kind in ("profile", "style"):
        item = first["kinds"][kind]
        assert item["source"] == "seed", item["source"]
        assert item["version"] == 1, item["version"]
        assert item["versions_count"] == 1, item["versions_count"]
        assert len(item["content"]) > 50, "示例初版内容太短"
    assert first["kinds"]["profile"]["content"] != first["kinds"]["style"]["content"]
    assert second["kinds"]["profile"]["versions_count"] == 1, "重复读取不应重复创建版本"
    assert first["generation"]["available"] is True
    return "首次访问为两条链各写入 1 份内置示例初版，重复读取不重复建版本，页面不会空白"


def _case_edit_version(ctx: _Ctx) -> str:
    svc = ctx.service("edit")
    seed = svc.current("profile")
    content = seed["content"] + "\n- 新增：每周五做一次复盘"
    result = svc.save("profile", content, base_version=seed["version"], summary="补充复盘习惯")
    assert result["version"] == 2, result
    versions = svc.versions("profile")
    assert [item["version"] for item in versions] == [2, 1], versions
    assert versions[0]["is_current"] is True and versions[0]["source"] == "manual"
    assert svc.get_version("profile", 1)["content"] == seed["content"], "旧版本内容应原样保留"
    assert svc.current("profile")["content"] == content
    return "编辑保存追加 v2，v1 原样保留；版本列表按新→旧排列并标注当前版本"


def _case_chains_independent(ctx: _Ctx) -> str:
    svc = ctx.service("chains")
    profile_seed = svc.current("profile")
    style_seed = svc.current("style")
    svc.save("profile", profile_seed["content"] + "\n- 画像改动", base_version=1)
    svc.save("style", style_seed["content"] + "\n- 风格改动一", base_version=1)
    svc.save("style", style_seed["content"] + "\n- 风格改动二", base_version=2)
    profile = svc.versions("profile")
    style = svc.versions("style")
    assert [item["version"] for item in profile] == [2, 1], profile
    assert [item["version"] for item in style] == [3, 2, 1], style
    rolled = svc.rollback("style", 1, confirm=True)
    assert rolled["version"] == 4, rolled
    assert svc.current("profile")["version"] == 2, "风格回滚不应影响画像版本链"
    assert svc.current("style")["version"] == 4
    return "画像 v2 / 风格 v4 各自独立推进；回滚风格后画像仍停在 v2"


def _case_preview_no_write(ctx: _Ctx) -> str:
    svc = ctx.service("preview")
    before = svc.status()["kinds"]["profile"]["versions_count"]
    result = svc.preview("profile", svc.current("profile")["content"] + "\n- 预览新增行")
    preview = result["previews"][0]
    assert result["requires_confirm"] is True and result["saved"] is False
    assert preview["changed"] is True and preview["diff"]["added"] >= 1, preview["diff"]
    after = svc.status()["kinds"]["profile"]["versions_count"]
    assert before == after, "预览不应写入版本"
    return f"预览返回新增 {preview['diff']['added']} 行、删除 {preview['diff']['removed']} 行，版本数保持 {after}"


def _case_empty_rejected(ctx: _Ctx) -> str:
    svc = ctx.service("empty")
    try:
        svc.save("profile", "   \n \n")
        raise AssertionError("空内容应被拒绝")
    except ProfileError as exc:
        assert exc.code == "empty_content", exc.code
    assert svc.status()["kinds"]["profile"]["versions_count"] == 1
    return "空白内容被拒绝（empty_content），不会写入空版本"


def _case_stale_conflict(ctx: _Ctx) -> str:
    svc = ctx.service("stale")
    svc.save("profile", svc.current("profile")["content"] + "\n- 第一次修改", base_version=1)
    try:
        svc.save("profile", svc.current("profile")["content"] + "\n- 基于旧版本的修改", base_version=1)
        raise AssertionError("旧版本基线应被拒绝")
    except ProfileError as exc:
        assert exc.code == "conflict" and exc.status == 409, (exc.code, exc.status)
    assert svc.status()["kinds"]["profile"]["versions_count"] == 2
    return "基于过期版本保存返回 409（conflict），不覆盖、不追加版本"


def _case_no_change(ctx: _Ctx) -> str:
    svc = ctx.service("nochange")
    try:
        svc.save("profile", svc.current("profile")["content"], base_version=1)
        raise AssertionError("相同内容应被拒绝")
    except ProfileError as exc:
        assert exc.code == "no_change", exc.code
    return "与当前版本相同的内容被拒绝（no_change），避免产生空变更版本"


def _case_rollback_confirm(ctx: _Ctx) -> str:
    svc = ctx.service("rollback")
    seed = svc.current("profile")
    svc.save("profile", seed["content"] + "\n- 后续改动", base_version=1)
    before = svc.status()["kinds"]["profile"]["versions_count"]
    preview = svc.rollback("profile", 1, confirm=False)
    assert preview["requires_confirm"] is True and preview["saved"] is False
    assert preview["previews"][0]["diff"]["removed"] >= 1
    assert svc.status()["kinds"]["profile"]["versions_count"] == before, "未确认的回滚不应写入"
    result = svc.rollback("profile", 1, confirm=True)
    assert result["version"] == 3 and result["source"] == "rollback", result
    assert svc.current("profile")["content"] == seed["content"], "回滚后内容应等于目标版本"
    assert svc.get_version("profile", 2)["content"] != seed["content"], "被回滚的中间版本仍需保留"
    return "回滚先返回差异并等待确认；确认后追加 v3（内容等于 v1），v2 仍在链上可查"


def _case_rule_extract(ctx: _Ctx) -> str:
    svc = ctx.service("rule")
    before = ctx.model_calls[:]
    profile = svc.extract("profile")
    style = svc.extract("style")
    p = profile["previews"][0]
    s = style["previews"][0]
    assert profile["requires_confirm"] is True and profile["saved"] is False
    assert p["source"] == "rule" and s["source"] == "rule"
    assert "会议与纪要" in p["content"] and "6 份" in p["content"], p["content"][:120]
    assert "写作风格" in s["content"] and "段落" in s["content"], s["content"][:120]
    assert ctx.model_calls == before, "规则提取不应调用模型"
    assert svc.status()["kinds"]["profile"]["versions_count"] == 1, "提取预览不应写入版本"
    saved = svc.save("profile", p["content"], base_version=1, summary="规则提取")
    assert saved["version"] == 2
    return "规则提取按分类统计与正文格式生成画像/风格（未调用模型），确认后才写入 v2"


def _case_no_scan(ctx: _Ctx) -> str:
    svc = ctx.service("noscan", scan=lambda: None)
    for kind in ("profile", "style"):
        try:
            svc.extract(kind)
            raise AssertionError("没有扫描结果时应拒绝提取")
        except ProfileError as exc:
            assert exc.code == "no_scan", exc.code
    return "没有扫描结果时明确提示先完成扫描（no_scan），不生成空内容"


def _case_unavailable(ctx: _Ctx) -> str:
    settings = ctx.base_settings(
        models={
            "ollama": {"base_url": "http://127.0.0.1:1", "name": ""},
            "deepseek": {"base_url": "http://127.0.0.1:1", "name": "stub-model", "api_key": ""},
            "timeout_seconds": 5.0,
        }
    )
    svc = ctx.service("unavailable", settings=settings)
    status = svc.status()
    assert status["generation"]["available"] is False
    assert "尚未配置模型通道" in status["generation"]["reason"], status["generation"]["reason"]
    try:
        svc.generate("both")
        raise AssertionError("通道不可用时生成应被拒绝")
    except ProfileError as exc:
        assert exc.code == "unavailable" and exc.status == 503, (exc.code, exc.status)
    assert svc.status()["kinds"]["profile"]["versions_count"] == 1, "失败生成不应写版本"
    return "模型通道未配置时生成入口标记不可用并给出原因；调用返回 503 且不写任何版本"


def _case_network_off(ctx: _Ctx) -> str:
    settings = ctx.base_settings(
        network={"enabled": False},
        models={
            "ollama": {"base_url": "http://127.0.0.1:1", "name": ""},
            "deepseek": {"base_url": ctx.base_url or "http://127.0.0.1:1", "name": "stub-model", "api_key": "sk-test"},
            "timeout_seconds": 5.0,
        },
        routing={"summarize": "external"},
    )
    svc = ctx.service("networkoff", settings=settings)
    status = svc.status()
    assert status["generation"]["available"] is False, status["generation"]
    assert "联网" in status["generation"]["reason"], status["generation"]["reason"]
    before = len(ctx.model_calls)
    try:
        svc.generate("profile")
        raise AssertionError("联网关闭时生成应被拒绝")
    except ProfileError as exc:
        assert exc.code == "unavailable", exc.code
    assert len(ctx.model_calls) == before, "联网关闭时不应发起任何模型调用"
    return "联网总开关关闭时生成入口不可用且原因明示，未发起外部模型调用"


def _case_two_stage(ctx: _Ctx) -> str:
    svc = ctx.service("twostage")
    before_calls = len(ctx.model_calls)
    result = svc.generate("both")
    assert result["requires_confirm"] is True and result["saved"] is False
    kinds = [item["kind"] for item in result["previews"]]
    assert kinds == ["profile", "style"], kinds
    assert svc.status()["kinds"]["profile"]["versions_count"] == 1, "生成预览不应写版本"
    assert svc.status()["kinds"]["style"]["versions_count"] == 1
    calls = ctx.model_calls[before_calls:]
    assert len(calls) == 2, f"两阶段应调用 2 次模型，实际 {len(calls)}"
    assert all(call.get("result") == "ok" for call in calls), calls
    profile_preview = result["previews"][0]["content"]
    assert profile_preview, "第一阶段画像内容为空"
    # 第二阶段提示词应带入第一阶段产出的画像
    payload = (ctx.server.last_payload if ctx.server else None) or {}
    prompt_text = "\n".join(str(item.get("content", "")) for item in payload.get("messages", []))
    assert "当前工作画像" in prompt_text and profile_preview in prompt_text, "第二阶段未带入第一阶段画像"
    for preview in result["previews"]:
        saved = svc.save(
            preview["kind"],
            preview["content"],
            base_version=preview["base_version"],
            summary="模型生成",
            source=preview["source"],
        )
        assert saved["version"] == 2
    status = svc.status()
    assert status["kinds"]["profile"]["version"] == 2 and status["kinds"]["style"]["version"] == 2
    assert svc.current("profile")["source"] == "model"
    return "两阶段蒸馏：先画像后风格，共 2 次模型调用；第二阶段提示词带入画像；预览阶段 0 写入，确认后两链各追加 v2"


_CASES = [
    ("seed_once", "内置示例初版与幂等", _case_seed_once),
    ("edit_version", "编辑追加版本", _case_edit_version),
    ("chains_independent", "两条版本链互不影响", _case_chains_independent),
    ("preview_no_write", "差异预览不写库", _case_preview_no_write),
    ("empty_rejected", "空内容拒绝", _case_empty_rejected),
    ("stale_conflict", "过期基线冲突", _case_stale_conflict),
    ("no_change", "相同内容拒绝", _case_no_change),
    ("rollback_confirm", "回滚先看差异再确认", _case_rollback_confirm),
    ("rule_extract", "规则提取兜底", _case_rule_extract),
    ("no_scan", "缺少扫描结果提示", _case_no_scan),
    ("unavailable", "通道不可用禁用生成", _case_unavailable),
    ("network_off", "联网关闭拦截生成", _case_network_off),
    ("two_stage", "两阶段生成与确认写入", _case_two_stage),
]


def run_selftest() -> dict:
    import tempfile

    started = time.perf_counter()
    server = _StubServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    cases: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="lwa-profile-") as tmp:
        ctx = _Ctx(Path(tmp), base_url, server)
        try:
            for case_id, title, func in _CASES:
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
            "store": "系统临时目录内的独立 SQLite 库，自检后删除；不改动用户真实画像",
            "model_scope": "生成用例只连 127.0.0.1 上的模拟服务端，未访问互联网、未产生真实费用",
            "note": "自检验证双版本链、差异确认、回滚、规则提取、两阶段生成与不可用禁用",
        },
    }
