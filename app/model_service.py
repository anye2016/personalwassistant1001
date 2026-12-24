"""模型层服务：路由、降级、成本预估、软上限与调用留痕（需求 E-1 ~ E-7 / D3 / D4）。"""

import threading
import time

from . import logging_service, model_calls, providers, settings_store
from .db import now_iso

LIGHT_TASKS = {"classify", "summarize", "todo_extract"}
HEAVY_TASKS = {"write_doc", "ideate", "intel"}
TASK_LABELS = settings_store.ROUTE_TASKS
CHANNEL_LABELS = {"local": "本地 Ollama", "external": "外部 DeepSeek"}

# 各任务的输出长度（tokens）经验值，仅用于调用前预估
OUTPUT_TOKENS = {
    "classify": 160,
    "summarize": 400,
    "todo_extract": 200,
    "write_doc": 900,
    "ideate": 600,
    "intel": 700,
}

# 已确定不可用的状态才用于提前拦截；网络类错误不缓存拦截，允许恢复后重试
BLOCKING_KINDS = {"invalid_key", "insufficient_balance", "rate_limited", "model_missing", "not_configured"}

HEALTH_TTL_SECONDS = 300
_HEALTH_CACHE: dict[tuple, providers.Health] = {}
_CACHE_LOCK = threading.Lock()
_SESSIONS: dict[str, bool] = {}


class ConsentRequired(Exception):
    """重任务降级或超过软上限时，需要用户确认一次。"""

    def __init__(self, payload: dict):
        self.payload = payload
        super().__init__(payload.get("message", "需要确认"))


class ModelError(Exception):
    def __init__(self, code: str, message: str, *, status: int = 502, details: list[dict] | None = None):
        self.code = code
        self.message = message
        self.status = status
        self.details = details or []
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


def estimate_tokens(text: str) -> int:
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = max(0, len(text) - cjk)
    return max(1, cjk + other // 4 + 8)


def compute_cost(channel: str, input_tokens: int, output_tokens: int, settings: dict) -> float:
    if channel != "external":
        return 0.0
    prices = settings.get("prices", {})
    cost = (
        float(input_tokens or 0) * float(prices.get("deepseek_input_per_mtok") or 0) / 1_000_000
        + float(output_tokens or 0) * float(prices.get("deepseek_output_per_mtok") or 0) / 1_000_000
    )
    return round(cost, 6)


class ModelService:
    def __init__(
        self,
        settings: dict | None = None,
        *,
        recorder=None,
        spent_provider=None,
        sessions: dict | None = None,
        health_cache: dict | None = None,
    ):
        self._settings = settings
        self._recorder = recorder
        self._spent_provider = spent_provider
        self._sessions = sessions if sessions is not None else _SESSIONS
        self._health = health_cache if health_cache is not None else _HEALTH_CACHE
        self._providers: dict[str, providers.Provider] = {}

    # ---------- 基础 ----------

    def settings(self) -> dict:
        return self._settings if self._settings is not None else settings_store.get_settings()

    def provider(self, channel: str) -> providers.Provider:
        if channel not in self._providers:
            self._providers[channel] = providers.build_provider(channel, self.settings())
        return self._providers[channel]

    def _health_key(self, channel: str) -> tuple:
        cfg = self.settings().get("models", {})
        if channel == "local":
            c = cfg.get("ollama", {})
            return ("local", c.get("base_url"), c.get("name"))
        c = cfg.get("deepseek", {})
        return ("external", c.get("base_url"), c.get("name"), c.get("api_key", ""))

    def _cached_health(self, channel: str) -> providers.Health | None:
        with _CACHE_LOCK:
            return self._health.get(self._health_key(channel))

    def _store_health(self, channel: str, health: providers.Health) -> None:
        with _CACHE_LOCK:
            self._health[self._health_key(channel)] = health

    def _configured(self, channel: str) -> bool:
        cfg = self.settings().get("models", {})
        if channel == "local":
            c = cfg.get("ollama", {})
            return bool(c.get("base_url") and c.get("name"))
        c = cfg.get("deepseek", {})
        return bool(c.get("base_url") and c.get("name") and c.get("api_key"))

    def _spent(self) -> float:
        if self._spent_provider is not None:
            return float(self._spent_provider())
        return model_calls.today_cost()

    def _record(self, **kwargs) -> int:
        if self._recorder is not None:
            return int(self._recorder(**kwargs) or 0)
        result = model_calls.record(**kwargs)
        summary = (
            f"{TASK_LABELS.get(kwargs['task'], kwargs['task'])} · "
            f"{CHANNEL_LABELS.get(kwargs['channel'], kwargs['channel'])} · {kwargs['model']}"
            + ("（降级）" if kwargs.get("degraded") else "")
        )
        logging_service.log_op(
            "model_call",
            kind=logging_service.KIND_MODEL,
            result=kwargs.get("result", "ok"),
            summary=summary,
            detail={
                "task": kwargs["task"],
                "channel": kwargs["channel"],
                "provider": kwargs["provider"],
                "model": kwargs["model"],
                "degraded": bool(kwargs.get("degraded")),
                "degrade_reasons": kwargs.get("degrade_reasons") or [],
                "input_tokens": kwargs.get("input_tokens", 0),
                "output_tokens": kwargs.get("output_tokens", 0),
                "cost_cny": kwargs.get("cost_cny", 0),
                "duration_ms": kwargs.get("duration_ms", 0),
                "error_kind": kwargs.get("error_kind"),
                "error_message": kwargs.get("error_message"),
            },
        )
        return result

    # ---------- 连通性 ----------

    def check(self, channels: list[str] | None = None) -> dict:
        settings = self.settings()
        result = {}
        for channel in channels or ["local", "external"]:
            if channel not in CHANNEL_LABELS:
                continue
            provider = self.provider(channel)
            configured = self._configured(channel)
            if not configured:
                health = providers.Health(
                    False,
                    "not_configured",
                    "未填写 DeepSeek 密钥" if channel == "external" else "未填写 Ollama 模型名或地址",
                    now_iso(),
                )
            elif provider.requires_internet and not settings["network"]["enabled"]:
                health = providers.Health(
                    False, "network_off", "联网总开关已关闭，未发起外部检测", now_iso()
                )
            else:
                health = provider.health()
            self._store_health(channel, health)
            result[channel] = {
                **health.to_dict(),
                "provider": provider.name,
                "channel_label": CHANNEL_LABELS[channel],
                "base_url": provider.base_url,
                "model": provider.model,
                "configured": configured,
            }
        return result

    # ---------- 状态与预估 ----------

    def status(self) -> dict:
        settings = self.settings()
        channels = {}
        for channel in ("local", "external"):
            provider = self.provider(channel)
            health = self._cached_health(channel)
            configured = self._configured(channel)
            if health is None:
                state = "unknown" if configured else "not_configured"
                health_dict = {
                    "ok": False,
                    "kind": state,
                    "label": providers.ERROR_LABELS.get(state, state),
                    "message": "尚未检测，请点击「检测连通性」" if configured else "尚未填写通道配置",
                    "hint": providers.ERROR_HINTS.get(state, ""),
                    "checked_at": None,
                    "latency_ms": None,
                    "models": [],
                }
            else:
                state = health.kind
                health_dict = health.to_dict()
            channels[channel] = {
                **health_dict,
                "provider": provider.name,
                "channel_label": CHANNEL_LABELS[channel],
                "base_url": provider.base_url,
                "model": provider.model,
                "configured": configured,
                "state": state,
                "available": state == "ok",
            }

        tasks = {}
        for task, label in TASK_LABELS.items():
            channel = settings["routing"].get(task, "local")
            tasks[task] = {
                "label": label,
                "kind": "light" if task in LIGHT_TASKS else "heavy",
                "channel": channel,
                "channel_label": CHANNEL_LABELS.get(channel, channel),
                "channel_state": channels.get(channel, {}).get("state", "unknown"),
                "channel_available": channels.get(channel, {}).get("available", False),
            }

        spent = self._spent()
        cap = settings["daily_cap"]
        cap_cny = float(cap.get("cny") or 0)
        return {
            "network_enabled": bool(settings["network"]["enabled"]),
            "channels": channels,
            "tasks": tasks,
            "cap": {
                "enabled": bool(cap.get("enabled")),
                "cny": cap_cny,
                "spent_today": round(spent, 6),
                "remaining": round(max(0.0, cap_cny - spent), 6),
                "reached": bool(cap.get("enabled")) and spent >= cap_cny,
            },
            "today": model_calls.today_stats(),
            "prices": settings.get("prices", {}),
            "timeout_seconds": settings["models"].get("timeout_seconds", 60),
        }

    def estimate(
        self,
        task: str,
        text: str,
        *,
        channel: str | None = None,
        model_override: str | None = None,
    ) -> dict:
        settings = self.settings()
        if task not in TASK_LABELS:
            raise ModelError("bad_request", "未知任务类型", status=400)
        channel = model_override or channel or settings["routing"].get(task, "local")
        if channel not in CHANNEL_LABELS:
            raise ModelError("bad_request", "未知通道", status=400)
        provider = self.provider(channel)
        input_tokens = estimate_tokens(text)
        output_tokens = OUTPUT_TOKENS.get(task, 500)
        cost = compute_cost(channel, input_tokens, output_tokens, settings)
        if channel == "external":
            duration = 1.5 + (input_tokens + output_tokens) / 45
        else:
            duration = 1.0 + (input_tokens + output_tokens) / 20
        return {
            "task": task,
            "task_label": TASK_LABELS[task],
            "channel": channel,
            "channel_label": CHANNEL_LABELS[channel],
            "provider": provider.name,
            "model": provider.model,
            "input_tokens_est": input_tokens,
            "output_tokens_est": output_tokens,
            "cost_cny": cost,
            "cost_low": round(cost * 0.7, 6),
            "cost_high": round(cost * 1.3, 6),
            "duration_s": round(duration, 1),
            "currency": "CNY",
            "basis": "按输入长度与设置中的价格表估算，误差约 ±30%",
        }

    # ---------- 可用性判断 ----------

    def _gate(self, channel: str) -> providers.ProviderError | None:
        settings = self.settings()
        provider = self.provider(channel)
        if not self._configured(channel):
            message = (
                "未填写 DeepSeek 密钥"
                if channel == "external"
                else "未填写 Ollama 模型名或地址"
            )
            return providers.ProviderError("not_configured", message)
        if channel == "external" and provider.requires_internet and not settings["network"]["enabled"]:
            return providers.ProviderError("network_off", "联网总开关已关闭，已阻止外部调用")
        health = self._cached_health(channel)
        if health is not None and health.kind in BLOCKING_KINDS:
            return providers.ProviderError(health.kind, health.message)
        return None

    def _degrade_allowed(self, acks: dict, session_id: str | None) -> bool:
        if acks.get("allow_degrade"):
            if acks.get("remember_degrade") and session_id:
                self._sessions[session_id] = True
                if len(self._sessions) > 500:
                    self._sessions.pop(next(iter(self._sessions)))
            return True
        return bool(session_id and self._sessions.get(session_id))

    def _degrade_item(self, task: str, reason: providers.ProviderError, text: str) -> dict:
        return {
            "code": "degrade",
            "title": "外部通道不可用，是否改用本地模型继续？",
            "reason": reason.to_dict(),
            "quality_note": "本地模型在长文档与复杂推理上质量可能明显下降，可稍后用外部通道重试。",
            "can_remember": True,
            "estimate": self.estimate(task, text, channel="local"),
        }

    def _cap_item(self, spent: float, settings: dict, text: str, task: str) -> dict:
        cap_cny = float(settings["daily_cap"].get("cny") or 0)
        return {
            "code": "daily_cap",
            "title": "今日累计花费已达软上限",
            "spent_cny": round(spent, 6),
            "cap_cny": cap_cny,
            "message": f"今日累计花费 {spent:.4f} 元，已达软上限 {cap_cny:g} 元；继续调用会产生额外费用。",
            "can_remember": False,
            "estimate": self.estimate(task, text, channel="external"),
        }

    def _consent_payload(self, task: str, requested: str, items: list[dict], estimate: dict, session_id: str | None) -> dict:
        return {
            "code": "consent_required",
            "message": "继续前需要确认",
            "task": task,
            "task_label": TASK_LABELS.get(task, task),
            "requested_channel": requested,
            "requested_channel_label": CHANNEL_LABELS.get(requested, requested),
            "items": items,
            "estimate": estimate,
            "session_id": session_id,
        }

    # ---------- 执行 ----------

    def _plan(
        self,
        *,
        task: str,
        text: str,
        model_override: str | None = None,
        acks: dict | None = None,
        session_id: str | None = None,
    ) -> dict:
        """决定本次走哪个通道、是否需要用户确认；不发起任何模型调用。"""
        settings = self.settings()
        acks = acks or {}
        requested = model_override or settings["routing"].get(task, "local")
        if requested not in CHANNEL_LABELS:
            raise ModelError("bad_request", "未知通道", status=400)

        estimate = self.estimate(task, text, channel=requested)
        channel = requested
        degraded = False
        reasons: list[dict] = []
        pending: list[dict] = []

        block = self._gate(channel)
        if block is not None:
            if task in HEAVY_TASKS and not self._degrade_allowed(acks, session_id):
                pending.append(self._degrade_item(task, block, text))
            reasons.append(block.to_dict())
            channel = "local"
            degraded = True
            local_block = self._gate("local")
            if local_block is not None:
                raise ModelError(
                    "no_channel",
                    "外部通道不可用，本地通道也不可用",
                    details=[block.to_dict(), local_block.to_dict()],
                )

        spent = self._spent()
        cap = settings["daily_cap"]
        if (
            channel == "external"
            and cap.get("enabled")
            and spent >= float(cap.get("cny") or 0)
            and not acks.get("allow_over_cap")
        ):
            pending.append(self._cap_item(spent, settings, text, task))

        return {
            "requested": requested,
            "channel": channel,
            "degraded": degraded,
            "reasons": reasons,
            "pending": pending,
            "estimate": estimate,
            "spent": spent,
        }

    def preflight(
        self,
        *,
        task: str,
        text: str,
        model_override: str | None = None,
        session_id: str | None = None,
    ) -> dict:
        if task not in TASK_LABELS:
            raise ModelError("bad_request", "未知任务类型", status=400)
        plan = self._plan(task=task, text=text or "", model_override=model_override, session_id=session_id)
        settings = self.settings()
        cap = settings["daily_cap"]
        return {
            "estimate": plan["estimate"],
            "requested_channel": plan["requested"],
            "channel": plan["channel"],
            "channel_label": CHANNEL_LABELS[plan["channel"]],
            "degraded": plan["degraded"],
            "degrade_reasons": plan["reasons"],
            "requires_confirm": bool(plan["pending"]),
            "consent_items": plan["pending"],
            "cap": {
                "enabled": bool(cap.get("enabled")),
                "cny": float(cap.get("cny") or 0),
                "spent_today": round(plan["spent"], 6),
                "remaining": round(max(0.0, float(cap.get("cny") or 0) - plan["spent"]), 6),
                "reached": bool(cap.get("enabled")) and plan["spent"] >= float(cap.get("cny") or 0),
            },
        }

    def run(
        self,
        *,
        task: str,
        input: str = "",
        messages: list[dict] | None = None,
        model_override: str | None = None,
        acks: dict | None = None,
        session_id: str | None = None,
    ) -> dict:
        settings = self.settings()
        acks = acks or {}
        if task not in TASK_LABELS:
            raise ModelError("bad_request", "未知任务类型", status=400)
        if messages:
            msgs = [{"role": str(m.get("role", "user")), "content": str(m.get("content", ""))} for m in messages]
            text = input or "\n".join(m["content"] for m in msgs)
        else:
            text = (input or "").strip()
            if not text:
                raise ModelError("bad_request", "请先输入内容", status=400)
            msgs = [{"role": "user", "content": text}]

        plan = self._plan(
            task=task,
            text=text,
            model_override=model_override,
            acks=acks,
            session_id=session_id,
        )
        requested = plan["requested"]
        channel = plan["channel"]
        degraded = plan["degraded"]
        reasons = plan["reasons"]
        estimate = plan["estimate"]
        spent = plan["spent"]

        if plan["pending"]:
            raise ConsentRequired(
                self._consent_payload(task, requested, plan["pending"], estimate, session_id)
            )

        cap = settings["daily_cap"]
        if channel == "local":
            local_block = self._gate("local")
            if local_block is not None:
                raise ModelError("local_failed", "本地通道不可用", details=[local_block.to_dict()])

        start = time.perf_counter()
        try:
            result = self.provider(channel).chat(
                msgs,
                temperature=0.3,
                max_tokens=OUTPUT_TOKENS.get(task, 500) + 200,
            )
        except providers.ProviderError as exc:
            if channel == "external":
                local_block = self._gate("local")
                if local_block is not None:
                    self._record(
                        task=task,
                        channel=channel,
                        provider=self.provider(channel).name,
                        model=self.provider(channel).model,
                        degraded=degraded,
                        degrade_reasons=reasons + [exc.to_dict()],
                        input_tokens=0,
                        output_tokens=0,
                        cost_cny=0.0,
                        duration_ms=int((time.perf_counter() - start) * 1000),
                        result="fail",
                        error_kind=exc.kind,
                        error_message=exc.message,
                        session_id=session_id,
                    )
                    raise ModelError(
                        "no_channel",
                        "外部通道调用失败，本地通道也不可用",
                        details=[exc.to_dict(), local_block.to_dict()],
                    ) from exc
                if task in HEAVY_TASKS and not self._degrade_allowed(acks, session_id):
                    raise ConsentRequired(
                        self._consent_payload(
                            task, requested, [self._degrade_item(task, exc, text)], estimate, session_id
                        )
                    ) from exc
                reasons.append(exc.to_dict())
                channel = "local"
                degraded = True
                try:
                    result = self.provider("local").chat(
                        msgs, temperature=0.3, max_tokens=OUTPUT_TOKENS.get(task, 500) + 200
                    )
                except providers.ProviderError as exc2:
                    self._record(
                        task=task,
                        channel="local",
                        provider=self.provider("local").name,
                        model=self.provider("local").model,
                        degraded=True,
                        degrade_reasons=reasons + [exc2.to_dict()],
                        input_tokens=0,
                        output_tokens=0,
                        cost_cny=0.0,
                        duration_ms=int((time.perf_counter() - start) * 1000),
                        result="fail",
                        error_kind=exc2.kind,
                        error_message=exc2.message,
                        session_id=session_id,
                    )
                    raise ModelError(
                        "no_channel",
                        "外部与本地通道均调用失败",
                        details=[exc.to_dict(), exc2.to_dict()],
                    ) from exc2
            else:
                self._record(
                    task=task,
                    channel="local",
                    provider=self.provider("local").name,
                    model=self.provider("local").model,
                    degraded=degraded,
                    degrade_reasons=reasons + [exc.to_dict()],
                    input_tokens=0,
                    output_tokens=0,
                    cost_cny=0.0,
                    duration_ms=int((time.perf_counter() - start) * 1000),
                    result="fail",
                    error_kind=exc.kind,
                    error_message=exc.message,
                    session_id=session_id,
                )
                raise ModelError("local_failed", "本地模型调用失败", details=[exc.to_dict()]) from exc

        duration_ms = int(result.duration_ms or (time.perf_counter() - start) * 1000)
        input_tokens = int(result.input_tokens or estimate_tokens(text))
        output_tokens = int(result.output_tokens or estimate_tokens(result.content))
        cost = compute_cost(channel, input_tokens, output_tokens, settings)

        call_id = self._record(
            task=task,
            channel=channel,
            provider=self.provider(channel).name,
            model=result.model,
            degraded=degraded,
            degrade_reasons=reasons,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_cny=cost,
            duration_ms=duration_ms,
            result="ok",
            session_id=session_id,
        )

        spent_after = round(spent + cost, 6)
        cap_cny = float(cap.get("cny") or 0)
        return {
            "ok": True,
            "call_id": call_id,
            "task": task,
            "task_label": TASK_LABELS[task],
            "requested_channel": requested,
            "requested_channel_label": CHANNEL_LABELS[requested],
            "channel": channel,
            "channel_label": CHANNEL_LABELS[channel],
            "provider": self.provider(channel).name,
            "model": result.model,
            "degraded": degraded,
            "degrade_reasons": reasons,
            "content": result.content,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens},
            "cost_cny": cost,
            "duration_ms": duration_ms,
            "estimate": estimate,
            "cap": {
                "enabled": bool(cap.get("enabled")),
                "cny": cap_cny,
                "spent_today": spent_after,
                "remaining": round(max(0.0, cap_cny - spent_after), 6),
                "reached": bool(cap.get("enabled")) and spent_after >= cap_cny,
            },
            "network_enabled": bool(settings["network"]["enabled"]),
            "at": now_iso(),
        }
