"""模型通道适配：Ollama（本地回环）与 DeepSeek（外部）。

上层只依赖 Provider 的 health() / chat()，不感知两家接口差异。
错误统一归一为可判定的 kind，便于界面区分「密钥无效 / 余额不足 / 限流 / 网络不可达」等。
"""

import json
import socket
import time
from dataclasses import dataclass, field
from urllib import error, request
from urllib.parse import urlparse

from .db import now_iso

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

ERROR_LABELS = {
    "ok": "可用",
    "unknown": "尚未检测",
    "not_configured": "未配置",
    "network_off": "联网总开关已关闭",
    "unreachable": "无法连接",
    "timeout": "请求超时",
    "invalid_key": "密钥无效",
    "insufficient_balance": "余额不足",
    "rate_limited": "触发限流",
    "model_missing": "模型不存在",
    "upstream_error": "上游服务异常",
    "bad_response": "响应格式异常",
    "bad_request": "请求被拒绝",
}

ERROR_HINTS = {
    "not_configured": "请在「设置」中填写模型名或密钥",
    "network_off": "可在「设置」中打开联网总开关",
    "unreachable": "请确认 Ollama 已启动，或检查网络与地址",
    "timeout": "可稍后重试，或在设置中调大超时时间",
    "invalid_key": "请检查 DeepSeek 密钥是否正确、是否已失效",
    "insufficient_balance": "请到 DeepSeek 控制台充值后重试",
    "rate_limited": "请求过于频繁，稍后重试或改用本地模型",
    "model_missing": "请确认模型名，Ollama 需先 ollama pull",
    "upstream_error": "外部服务暂时异常，可稍后重试或改用本地模型",
    "bad_response": "返回内容无法解析，可重试",
    "bad_request": "请求参数被拒绝，请检查模型名与输入长度",
}


class ProviderError(Exception):
    def __init__(
        self,
        kind: str,
        message: str | None = None,
        *,
        status: int | None = None,
        detail: str | None = None,
    ):
        self.kind = kind
        self.status = status
        self.detail = detail
        self.message = message or ERROR_LABELS.get(kind, "调用失败")
        super().__init__(self.message)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "label": ERROR_LABELS.get(self.kind, self.kind),
            "message": self.message,
            "hint": ERROR_HINTS.get(self.kind, ""),
            "status": self.status,
        }


@dataclass
class Health:
    ok: bool
    kind: str
    message: str
    checked_at: str
    latency_ms: int | None = None
    models: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "kind": self.kind,
            "label": ERROR_LABELS.get(self.kind, self.kind),
            "message": self.message,
            "hint": ERROR_HINTS.get(self.kind, ""),
            "checked_at": self.checked_at,
            "latency_ms": self.latency_ms,
            "models": self.models,
        }


@dataclass
class ChatResult:
    content: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    duration_ms: int


def is_loopback_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host in LOOPBACK_HOSTS


def map_http_status(status: int) -> str:
    if status in (401, 403):
        return "invalid_key"
    if status == 402:
        return "insufficient_balance"
    if status == 429:
        return "rate_limited"
    if status == 404:
        return "model_missing"
    if status == 400:
        return "bad_request"
    if 500 <= status < 600:
        return "upstream_error"
    return "bad_response"


def _request_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict | None = None,
    timeout: float = 30.0,
) -> tuple[int, dict | None, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        if value:
            req.add_header(key, value)

    try:
        with request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = resp.status
    except error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        status = exc.code
    except (TimeoutError, socket.timeout) as exc:
        raise ProviderError("timeout", f"超过 {timeout:g} 秒未响应", detail=str(exc)) from exc
    except error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise ProviderError("timeout", f"超过 {timeout:g} 秒未响应", detail=str(exc.reason)) from exc
        raise ProviderError("unreachable", str(exc.reason), detail=str(exc.reason)) from exc
    except OSError as exc:
        raise ProviderError("unreachable", str(exc), detail=str(exc)) from exc

    try:
        parsed = json.loads(raw) if raw.strip() else None
    except json.JSONDecodeError:
        parsed = None
    return status, parsed, raw


def _error_message(data: dict | None, raw: str, status: int) -> str:
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
        if data.get("message"):
            return str(data["message"])
    snippet = (raw or "").strip().replace("\n", " ")[:160]
    return f"HTTP {status}" + (f"：{snippet}" if snippet else "")


class Provider:
    name = "base"
    label = "模型"
    provider_key = "base"

    def __init__(self, base_url: str, model: str, timeout: float = 60.0):
        self.base_url = (base_url or "").rstrip("/")
        self.model = model or ""
        self.timeout = timeout

    @property
    def requires_internet(self) -> bool:
        return not is_loopback_url(self.base_url)

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def health(self) -> Health:  # pragma: no cover - 子类实现
        raise NotImplementedError

    def chat(self, messages: list[dict], *, temperature: float = 0.3, max_tokens: int = 1024) -> ChatResult:
        raise NotImplementedError


class OllamaProvider(Provider):
    name = "ollama"
    label = "本地 Ollama"
    provider_key = "ollama"

    def health(self) -> Health:
        if not self.model:
            return Health(False, "not_configured", "未填写 Ollama 模型名", now_iso())
        start = time.perf_counter()
        try:
            status, data, raw = _request_json(self._url("/api/tags"), timeout=min(self.timeout, 10.0))
        except ProviderError as exc:
            return Health(False, exc.kind, exc.message, now_iso())
        latency = int((time.perf_counter() - start) * 1000)
        if status >= 400:
            kind = "model_missing" if status == 404 else map_http_status(status)
            return Health(False, kind, _error_message(data, raw, status), now_iso(), latency)
        names = [
            str(item.get("name"))
            for item in (data or {}).get("models", [])
            if isinstance(item, dict) and item.get("name")
        ]
        if self.model not in names and f"{self.model}:latest" not in names:
            return Health(
                False,
                "model_missing",
                f"未找到模型 {self.model}，请先执行 ollama pull {self.model}",
                now_iso(),
                latency,
                names,
            )
        return Health(True, "ok", f"可用，本机已发现 {len(names)} 个模型", now_iso(), latency, names)

    def chat(self, messages: list[dict], *, temperature: float = 0.3, max_tokens: int = 1024) -> ChatResult:
        if not self.model:
            raise ProviderError("not_configured", "未填写 Ollama 模型名")
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        start = time.perf_counter()
        status, data, raw = _request_json(
            self._url("/api/chat"), method="POST", payload=payload, timeout=self.timeout
        )
        duration = int((time.perf_counter() - start) * 1000)
        if status >= 400:
            kind = "model_missing" if status == 404 else map_http_status(status)
            raise ProviderError(kind, _error_message(data, raw, status), status=status)
        message = (data or {}).get("message") or {}
        content = str(message.get("content") or "").strip()
        if not content:
            raise ProviderError("bad_response", "模型返回内容为空")
        return ChatResult(
            content=content,
            model=str((data or {}).get("model") or self.model),
            input_tokens=(data or {}).get("prompt_eval_count"),
            output_tokens=(data or {}).get("eval_count"),
            duration_ms=int((data or {}).get("total_duration", 0) // 1_000_000) or duration,
        )


class DeepSeekProvider(Provider):
    name = "deepseek"
    label = "外部 DeepSeek"
    provider_key = "deepseek"

    def __init__(self, base_url: str, model: str, api_key: str = "", timeout: float = 60.0):
        super().__init__(base_url, model, timeout)
        self.api_key = api_key or ""

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def health(self) -> Health:
        if not self.api_key:
            return Health(False, "not_configured", "未填写 DeepSeek 密钥", now_iso())
        if not self.model:
            return Health(False, "not_configured", "未填写 DeepSeek 模型名", now_iso())
        start = time.perf_counter()
        try:
            status, data, raw = _request_json(
                self._url("/models"), headers=self._headers(), timeout=min(self.timeout, 10.0)
            )
        except ProviderError as exc:
            return Health(False, exc.kind, exc.message, now_iso())
        latency = int((time.perf_counter() - start) * 1000)
        if status >= 400:
            kind = map_http_status(status)
            return Health(False, kind, _error_message(data, raw, status), now_iso(), latency)
        names = [
            str(item.get("id"))
            for item in (data or {}).get("data", [])
            if isinstance(item, dict) and item.get("id")
        ]
        return Health(True, "ok", "密钥有效，服务可用", now_iso(), latency, names)

    def chat(self, messages: list[dict], *, temperature: float = 0.3, max_tokens: int = 1024) -> ChatResult:
        if not self.api_key:
            raise ProviderError("not_configured", "未填写 DeepSeek 密钥")
        if not self.model:
            raise ProviderError("not_configured", "未填写 DeepSeek 模型名")
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        start = time.perf_counter()
        status, data, raw = _request_json(
            self._url("/chat/completions"),
            method="POST",
            payload=payload,
            headers=self._headers(),
            timeout=self.timeout,
        )
        duration = int((time.perf_counter() - start) * 1000)
        if status >= 400:
            raise ProviderError(map_http_status(status), _error_message(data, raw, status), status=status)
        choices = (data or {}).get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            content = str((choices[0].get("message") or {}).get("content") or "").strip()
        if not content:
            raise ProviderError("bad_response", "模型返回内容为空")
        usage = (data or {}).get("usage") or {}
        return ChatResult(
            content=content,
            model=str((data or {}).get("model") or self.model),
            input_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
            duration_ms=duration,
        )


def build_provider(channel: str, settings: dict) -> Provider:
    models = settings.get("models", {})
    timeout = float(models.get("timeout_seconds") or 60.0)
    if channel == "local":
        cfg = models.get("ollama", {})
        return OllamaProvider(cfg.get("base_url", ""), cfg.get("name", ""), timeout=timeout)
    if channel == "external":
        cfg = models.get("deepseek", {})
        return DeepSeekProvider(
            cfg.get("base_url", ""),
            cfg.get("name", ""),
            api_key=cfg.get("api_key", ""),
            timeout=timeout,
        )
    raise ValueError(f"未知通道：{channel}")
