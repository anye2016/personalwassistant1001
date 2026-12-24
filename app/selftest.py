"""模型层自检：用本机模拟服务端验证真实 HTTP 客户端链路（不需要真实密钥）。

模拟服务端只监听 127.0.0.1 的临时端口，可注入 401 / 402 / 429 / 5xx / 超时 / 模型缺失，
覆盖路由、降级、确认、软上限、费用与耗时计算。真实 DeepSeek / Ollama 调用等用户填写后验证。
"""

import copy
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import providers, settings_store
from .model_service import ConsentRequired, ModelError, ModelService


class _StubServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.hits = 0
        self.last_payload: dict | None = None


class _StubHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: A003 - 静默日志
        return

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _mode(self) -> str:
        for mode in ("unauth", "nobalance", "ratelimit", "boom", "slow", "nomodel"):
            if f"/{mode}/" in self.path or self.path.endswith(f"/{mode}"):
                return mode
        return "ok"

    def _maybe_slow(self) -> None:
        if self._mode() == "slow":
            time.sleep(1.2)

    def _error_for_mode(self, mode: str) -> bool:
        mapping = {
            "unauth": (401, "invalid api key"),
            "nobalance": (402, "insufficient balance"),
            "ratelimit": (429, "rate limit exceeded"),
            "boom": (500, "internal error"),
        }
        if mode in mapping:
            code, message = mapping[mode]
            self._send(code, {"error": {"message": message}})
            return True
        return False

    def do_GET(self) -> None:  # noqa: N802
        self.server.hits += 1
        self._maybe_slow()
        mode = self._mode()
        if self.path.endswith("/api/tags"):
            names = ["other:latest"] if mode == "nomodel" else ["stub-model:latest", "llama3:latest"]
            self._send(200, {"models": [{"name": name} for name in names]})
            return
        if self.path.endswith("/models"):
            if self._error_for_mode(mode):
                return
            ids = ["other-model"] if mode == "nomodel" else ["stub-model"]
            self._send(200, {"data": [{"id": model_id} for model_id in ids]})
            return
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802
        self.server.hits += 1
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {}
        self.server.last_payload = payload
        self._maybe_slow()
        mode = self._mode()
        if self._error_for_mode(mode):
            return
        if self.path.endswith("/api/chat"):
            if mode == "nomodel":
                self._send(404, {"error": {"message": "model 'stub-model' not found"}})
                return
            content = "【模拟】本地模型响应（自检用）"
            self._send(
                200,
                {
                    "model": payload.get("model", "stub-model"),
                    "message": {"role": "assistant", "content": content},
                    "prompt_eval_count": 12,
                    "eval_count": 25,
                    "total_duration": 800_000_000,
                },
            )
            return
        if self.path.endswith("/chat/completions"):
            self._send(
                200,
                {
                    "model": payload.get("model", "stub-model"),
                    "choices": [{"message": {"role": "assistant", "content": "【模拟】外部模型响应（自检用）"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 60},
                },
            )
            return
        self._send(404, {"error": {"message": "not found"}})


def _merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


class _Ctx:
    def __init__(self, server: _StubServer):
        self.stub = server
        self.base = f"http://127.0.0.1:{server.server_address[1]}"

    def settings(self, overrides: dict | None = None) -> dict:
        base = copy.deepcopy(settings_store.DEFAULTS)
        base["work_dir"] = ""
        base["models"]["ollama"] = {"base_url": f"{self.base}/ok", "name": "stub-model"}
        base["models"]["deepseek"] = {
            "base_url": f"{self.base}/ok",
            "name": "stub-model",
            "api_key": "sk-selftest",
        }
        base["models"]["timeout_seconds"] = 3.0
        base["network"] = {"enabled": True}
        base["daily_cap"] = {"enabled": True, "cny": 5.0}
        return _merge(base, overrides or {})

    def service(self, overrides: dict | None = None, *, spent: float = 0.0, sessions: dict | None = None):
        settings = self.settings(overrides)
        calls: list[dict] = []

        def recorder(**kwargs):
            calls.append(kwargs)
            return len(calls)

        svc = ModelService(
            settings=settings,
            recorder=recorder,
            spent_provider=lambda: spent,
            sessions=sessions if sessions is not None else {},
            health_cache={},
        )
        return svc, calls


# ---------- 用例 ----------


def _ollama_ok(ctx: _Ctx) -> str:
    health = providers.OllamaProvider(f"{ctx.base}/ok", "stub-model", timeout=3).health()
    assert health.ok, health.message
    return f"状态 ok，延迟 {health.latency_ms}ms，发现模型 {len(health.models)} 个"


def _ollama_model_missing(ctx: _Ctx) -> str:
    health = providers.OllamaProvider(f"{ctx.base}/nomodel", "stub-model", timeout=3).health()
    assert not health.ok and health.kind == "model_missing", f"实际状态 {health.kind}"
    return health.message


def _ollama_unreachable(ctx: _Ctx) -> str:
    health = providers.OllamaProvider("http://127.0.0.1:1", "stub-model", timeout=2).health()
    assert not health.ok and health.kind == "unreachable", f"实际状态 {health.kind}"
    return health.message


def _deepseek_missing_key(ctx: _Ctx) -> str:
    before = ctx.stub.hits
    health = providers.DeepSeekProvider(f"{ctx.base}/ok", "stub-model", api_key="", timeout=3).health()
    assert health.kind == "not_configured", f"实际状态 {health.kind}"
    assert ctx.stub.hits == before, "未配置密钥时不应发起请求"
    return "未配置时直接判定，无网络请求"


def _deepseek_invalid_key(ctx: _Ctx) -> str:
    health = providers.DeepSeekProvider(f"{ctx.base}/unauth", "stub-model", api_key="sk-bad", timeout=3).health()
    assert health.kind == "invalid_key", f"实际状态 {health.kind}"
    return health.message


def _deepseek_no_balance(ctx: _Ctx) -> str:
    health = providers.DeepSeekProvider(f"{ctx.base}/nobalance", "stub-model", api_key="sk-x", timeout=3).health()
    assert health.kind == "insufficient_balance", f"实际状态 {health.kind}"
    return health.message


def _deepseek_rate_limited(ctx: _Ctx) -> str:
    health = providers.DeepSeekProvider(f"{ctx.base}/ratelimit", "stub-model", api_key="sk-x", timeout=3).health()
    assert health.kind == "rate_limited", f"实际状态 {health.kind}"
    return health.message


def _deepseek_upstream(ctx: _Ctx) -> str:
    health = providers.DeepSeekProvider(f"{ctx.base}/boom", "stub-model", api_key="sk-x", timeout=3).health()
    assert health.kind == "upstream_error", f"实际状态 {health.kind}"
    return health.message


def _deepseek_timeout(ctx: _Ctx) -> str:
    health = providers.DeepSeekProvider(f"{ctx.base}/slow", "stub-model", api_key="sk-x", timeout=0.4).health()
    assert health.kind == "timeout", f"实际状态 {health.kind}"
    return health.message


def _external_success(ctx: _Ctx) -> str:
    svc, calls = ctx.service()
    result = svc.run(task="write_doc", input="请写一段供应商年度评估的要点。")
    assert result["channel"] == "external", result["channel_label"]
    assert result["degraded"] is False
    assert result["usage"] == {"input_tokens": 120, "output_tokens": 60}, result["usage"]
    assert abs(result["cost_cny"] - 0.00072) < 1e-9, result["cost_cny"]
    assert len(calls) == 1 and calls[0]["result"] == "ok"
    assert ctx.stub.last_payload.get("model") == "stub-model"
    return f"实际模型 {result['model']}，耗时 {result['duration_ms']}ms，费用 {result['cost_cny']} 元"


def _local_success(ctx: _Ctx) -> str:
    svc, _ = ctx.service()
    result = svc.run(task="classify", input="2026-12-16 供应商年度评估.docx")
    assert result["channel"] == "local", result["channel_label"]
    assert result["cost_cny"] == 0, result["cost_cny"]
    return f"本地执行，耗时 {result['duration_ms']}ms，无费用"


def _light_auto_degrade(ctx: _Ctx) -> str:
    svc, calls = ctx.service(
        {
            "models": {"deepseek": {"base_url": f"{ctx.base}/unauth"}},
            "routing": {"classify": "external"},
        }
    )
    result = svc.run(task="classify", input="合同扫描件.docx")
    assert result["channel"] == "local", result["channel_label"]
    assert result["degraded"] is True
    assert result["degrade_reasons"] and result["degrade_reasons"][0]["kind"] == "invalid_key"
    assert len(calls) == 1
    return f"轻任务自动降级到本地，原因 {result['degrade_reasons'][0]['label']}"


def _heavy_requires_consent(ctx: _Ctx) -> str:
    svc, calls = ctx.service(
        {"models": {"deepseek": {"api_key": ""}}, "routing": {"write_doc": "external"}}
    )
    try:
        svc.run(task="write_doc", input="写一份季度复盘")
        raise AssertionError("重任务降级前应当要求确认")
    except ConsentRequired as exc:
        items = exc.payload["items"]
        assert items and items[0]["code"] == "degrade", items
        assert items[0]["can_remember"] is True
        assert calls == [], "确认前不应发起任何模型调用"
        return f"返回 {len(items)} 项待确认，未发起调用"


def _heavy_after_consent(ctx: _Ctx) -> str:
    svc, calls = ctx.service(
        {"models": {"deepseek": {"api_key": ""}}, "routing": {"write_doc": "external"}}
    )
    result = svc.run(
        task="write_doc",
        input="写一份季度复盘",
        acks={"allow_degrade": True},
        session_id="selftest-heavy",
    )
    assert result["channel"] == "local" and result["degraded"] is True
    assert len(calls) == 1
    return "确认后由本地模型完成，并标记已降级"


def _heavy_remember_session(ctx: _Ctx) -> str:
    sessions: dict = {}
    svc, _ = ctx.service(
        {"models": {"deepseek": {"api_key": ""}}, "routing": {"write_doc": "external"}},
        sessions=sessions,
    )
    svc.run(
        task="write_doc",
        input="第一份文档",
        acks={"allow_degrade": True, "remember_degrade": True},
        session_id="s-remember",
    )
    second = svc.run(task="write_doc", input="第二份文档", session_id="s-remember")
    assert second["channel"] == "local" and second["degraded"] is True
    return "记住选择后同一会话不再弹确认"


def _cap_requires_confirm(ctx: _Ctx) -> str:
    svc, calls = ctx.service(spent=6.0)
    try:
        svc.run(task="write_doc", input="写一份年度总结")
        raise AssertionError("达到软上限后应当要求确认")
    except ConsentRequired as exc:
        item = exc.payload["items"][0]
        assert item["code"] == "daily_cap", item
        assert calls == []
        return f"今日已花费 {item['spent_cny']} 元 / 上限 {item['cap_cny']} 元，已拦截待确认"


def _cap_after_ack(ctx: _Ctx) -> str:
    svc, _ = ctx.service(spent=6.0)
    result = svc.run(task="write_doc", input="写一份年度总结", acks={"allow_over_cap": True})
    assert result["channel"] == "external"
    assert result["cap"]["spent_today"] > 6.0
    return f"确认后继续执行，累计 {result['cap']['spent_today']} 元"


def _cap_disabled(ctx: _Ctx) -> str:
    svc, _ = ctx.service({"daily_cap": {"enabled": False}}, spent=6.0)
    result = svc.run(task="write_doc", input="写一份年度总结")
    assert result["channel"] == "external"
    assert result["cap"]["enabled"] is False
    return "关闭软上限后不再出现确认"


def _network_off_blocks_external(ctx: _Ctx) -> str:
    svc, calls = ctx.service(
        {
            "network": {"enabled": False},
            "models": {"deepseek": {"base_url": "https://api.deepseek.com"}},
            "routing": {"classify": "external"},
        }
    )
    result = svc.run(task="classify", input="文档分类")
    assert result["channel"] == "local"
    reasons = result["degrade_reasons"]
    assert reasons and reasons[0]["kind"] == "network_off", reasons
    assert len(calls) == 1 and calls[0]["channel"] == "local"
    return "联网关闭后未发起外部请求，按规则降级到本地"


def _override_channel(ctx: _Ctx) -> str:
    svc, _ = ctx.service()
    result = svc.run(task="classify", input="文档分类", model_override="external")
    assert result["channel"] == "external", result["channel_label"]
    assert result["requested_channel"] == "external"
    return "单次指定外部通道生效，默认路由未改变"


def _estimate_price_change(ctx: _Ctx) -> str:
    text = "供应商年度评估与下一步动作。" * 40
    base = ModelService(settings=ctx.settings())
    doubled = ModelService(
        settings=ctx.settings(
            {"prices": {"deepseek_input_per_mtok": 4.0, "deepseek_output_per_mtok": 16.0}}
        )
    )
    first = base.estimate("write_doc", text)
    second = doubled.estimate("write_doc", text)
    assert abs(second["cost_cny"] - first["cost_cny"] * 2) < 1e-9
    assert abs(first["cost_low"] - first["cost_cny"] * 0.7) < 1e-6
    assert abs(first["cost_high"] - first["cost_cny"] * 1.3) < 1e-6
    return f"改价后预估由 {first['cost_cny']} 元变为 {second['cost_cny']} 元，区间 ±30% 正确"


def _both_channels_fail(ctx: _Ctx) -> str:
    svc, _ = ctx.service(
        {
            "models": {
                "ollama": {"base_url": "http://127.0.0.1:1", "name": "stub-model"},
                "deepseek": {"api_key": ""},
            },
            "routing": {"classify": "external"},
        }
    )
    try:
        svc.run(task="classify", input="文档分类")
        raise AssertionError("两通道都不可用时应当报错")
    except ModelError as exc:
        assert exc.code in {"local_failed", "no_channel"}, exc.code
        assert exc.details, "应带上失败原因"
        return f"明确报错 {exc.code}，保留原因 {len(exc.details)} 条"


_CASES = [
    ("ollama_ok", "Ollama 连通性检测", _ollama_ok),
    ("ollama_model_missing", "Ollama 模型未拉取", _ollama_model_missing),
    ("ollama_unreachable", "Ollama 未启动", _ollama_unreachable),
    ("deepseek_missing_key", "DeepSeek 未填密钥", _deepseek_missing_key),
    ("deepseek_invalid_key", "DeepSeek 密钥无效", _deepseek_invalid_key),
    ("deepseek_no_balance", "DeepSeek 余额不足", _deepseek_no_balance),
    ("deepseek_rate_limited", "DeepSeek 触发限流", _deepseek_rate_limited),
    ("deepseek_upstream", "DeepSeek 上游 5xx", _deepseek_upstream),
    ("deepseek_timeout", "DeepSeek 请求超时", _deepseek_timeout),
    ("external_success", "外部通道调用与计费", _external_success),
    ("local_success", "本地通道调用无费用", _local_success),
    ("light_auto_degrade", "轻任务自动降级", _light_auto_degrade),
    ("heavy_consent", "重任务降级前确认", _heavy_requires_consent),
    ("heavy_after_consent", "重任务确认后执行", _heavy_after_consent),
    ("heavy_remember", "记住本次会话选择", _heavy_remember_session),
    ("cap_confirm", "软上限二次确认", _cap_requires_confirm),
    ("cap_after_ack", "软上限确认后继续", _cap_after_ack),
    ("cap_disabled", "关闭软上限", _cap_disabled),
    ("network_off", "联网总开关拦截外部", _network_off_blocks_external),
    ("override_channel", "单次指定模型通道", _override_channel),
    ("price_change", "价格表影响预估", _estimate_price_change),
    ("both_fail", "两通道均不可用", _both_channels_fail),
]


def run_selftest() -> dict:
    started = time.perf_counter()
    server = _StubServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ctx = _Ctx(server)
    cases: list[dict] = []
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
            "stub_url": ctx.base,
            "network_scope": "全部请求指向 127.0.0.1 上的模拟服务端，未访问互联网",
            "note": "自检验证真实 HTTP 客户端与路由/降级/计费逻辑；真实 DeepSeek 与 Ollama 需用户填写配置后再验证",
        },
    }
