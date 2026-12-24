"""对话与 .docx 产出（M5）：多轮会话持久化、上下文注入、模拟通道与文档落盘。

对应需求说明 v0.4：B-1 ~ B-6、8.1 B-A ~ B-D、N-5 / N-6 / N-9、D7。

边界：
- 模型只产出结构化大纲，.docx 由服务端渲染；
- 只允许写入输出目录与待办目录，越界由后端拒绝，不接受前端传入的任意绝对路径；
- 覆盖同名文件前备份，备份位置写入操作日志；
- 模型通道未配置时使用明确标注的模拟通道，不冒充真实模型，也不产生"今日情报"标注。
"""

import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import chat_mock, db, docx_render, fsops, settings_store
from .db import CHAT_SCHEMA, now_iso
from .model_service import ConsentRequired, ModelError, ModelService
from .profile_service import ProfileService

MAX_MESSAGE_CHARS = 8000
HISTORY_SNIPPET = 6
HISTORY_EXCERPT_CHARS = 240
SESSION_TITLE_CHARS = 24
MOCK_MODEL_NAME = "模拟通道（未调用模型）"
MOCK_CHANNEL_LABEL = "模拟通道"
DOC_TARGETS = {"output": "输出目录", "todo": "待办目录"}

SYSTEM_PROMPT = """你是用户本机工作助手的对话助手，用中文回答。
基本要求：
1. 先结论后依据，不编造事实；不确定就说明不确定。
2. 用户提出"新事情"类问题（要做的事、方案选择、计划、评估）时，回复必须包含四部分：
   问题理解、可选方案（至少两个，分别说明做法与适用条件）、推荐方案及理由、下一步动作。
3. 信息不足时先提出 1–3 个澄清问题，不要直接编造结论。
4. 不得声称或标注任何"今日情报"：本轮没有接入每日情报模块，涉及市场判断时只基于用户提供的材料与通用知识。
"""

OUTLINE_PROMPT = """请把下面的对话结论整理成文档大纲，只输出 JSON，不要解释、不要 Markdown 代码块。
JSON 结构：{"title": "标题", "sections": [{"heading": "小节标题", "paragraphs": ["段落"], "bullets": ["要点"]}]}
要求：标题简洁；3–6 个分节；每节 1–3 个段落或要点；语言与结构符合下面的写作风格。

【写作风格】
{style}

【对话结论】
{reply}
"""


class ChatError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, *, details=None, consent=None):
        self.code = code
        self.message = message
        self.status = status
        self.details = details or []
        self.consent = consent
        super().__init__(message)

    def to_dict(self) -> dict:
        data = {"code": self.code, "message": self.message, "details": self.details}
        if self.consent is not None:
            data["consent"] = self.consent
        return data


def _loads(raw, default):
    try:
        value = json.loads(raw) if raw else default
    except (TypeError, json.JSONDecodeError):
        return default
    return value if isinstance(value, type(default)) else default


def _excerpt(text: str, limit: int = HISTORY_EXCERPT_CHARS) -> str:
    value = (text or "").strip().replace("\r", "")
    return value if len(value) <= limit else value[:limit] + "…"


class DbStore:
    """默认存储：本机 SQLite。"""

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        return [dict(row) for row in db.query(sql, params)]

    def execute(self, sql: str, params: tuple = ()) -> int:
        return db.execute(sql, params)

    def close(self) -> None:
        return None


class SqliteStore:
    """自检用独立库；结构与应用库一致。"""

    def __init__(self, path):
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(CHAT_SCHEMA)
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


_CANCELS: dict[str, threading.Event] = {}
_CANCEL_LOCK = threading.Lock()


def cancel_event(session_id: str) -> threading.Event:
    with _CANCEL_LOCK:
        if session_id not in _CANCELS:
            _CANCELS[session_id] = threading.Event()
        return _CANCELS[session_id]


def request_cancel(session_id: str) -> None:
    cancel_event(session_id).set()


class ChatService:
    def __init__(
        self,
        store=None,
        *,
        settings: dict | None = None,
        model: ModelService | None = None,
        profile_provider=None,
        backup_dir: Path | None = None,
        logger=None,
        mock_delay: float = 0.7,
        recorder=None,
    ):
        self._store = store
        self._settings = settings
        self._model = model
        self._profile_provider = profile_provider
        self._backup_dir = backup_dir
        self._logger = logger
        self._mock_delay = max(0.0, float(mock_delay))
        self._recorder = recorder

    # ---------- 基础 ----------

    def settings(self) -> dict:
        return self._settings if self._settings is not None else settings_store.get_settings()

    def store(self):
        return self._store if self._store is not None else DbStore()

    def logger(self):
        if self._logger is not None:
            return self._logger
        from . import logging_service

        return logging_service.log_op

    def model(self) -> ModelService:
        if self._model is None:
            self._model = ModelService(self.settings(), recorder=self._recorder)
        return self._model

    def _profiles(self) -> dict:
        if self._profile_provider is not None:
            data = self._profile_provider() or {}
            return {
                kind: {
                    "version": int((data.get(kind) or {}).get("version") or 0),
                    "content": str((data.get(kind) or {}).get("content") or ""),
                    "source": str((data.get(kind) or {}).get("source") or ""),
                }
                for kind in ("profile", "style")
            }
        try:
            service = ProfileService()
            result = {}
            for kind in ("profile", "style"):
                item = service.current(kind)
                result[kind] = {
                    "version": int(item.get("version") or 0),
                    "content": str(item.get("content") or ""),
                    "source": str(item.get("source") or ""),
                }
            return result
        except Exception:  # noqa: BLE001 - 画像读取失败不应阻断对话
            return {kind: {"version": 0, "content": "", "source": ""} for kind in ("profile", "style")}

    # ---------- 通道状态 ----------

    def _channel_state(self) -> dict:
        settings = self.settings()
        models = settings.get("models", {})
        network = bool(settings.get("network", {}).get("enabled"))
        local = models.get("ollama", {})
        external = models.get("deepseek", {})
        local_ok = bool(local.get("base_url") and local.get("name"))
        external_base = str(external.get("base_url") or "")
        external_reachable = network or external_base.startswith(("http://127.0.0.1", "http://localhost"))
        external_ok = bool(external.get("name") and external.get("api_key")) and external_reachable
        return {
            "local": {
                "label": "本地 Ollama",
                "configured": local_ok,
                "model": local.get("name") or "",
                "base_url": local.get("base_url") or "",
            },
            "external": {
                "label": "外部 DeepSeek",
                "configured": external_ok,
                "model": external.get("name") or "",
                "base_url": external_base,
                "network_blocked": bool(external.get("api_key")) and not external_reachable,
            },
        }

    def _real_channel_for(self, task: str) -> str | None:
        settings = self.settings()
        channels = self._channel_state()
        route = settings.get("routing", {}).get(task, "external")
        if route == "external" and channels["external"]["configured"]:
            return "external"
        if channels["local"]["configured"]:
            return "local"
        if channels["external"]["configured"]:
            return "external"
        return None

    def _mock_enabled(self) -> bool:
        return bool((self.settings().get("models", {}).get("mock") or {}).get("enabled", True))

    def status(self) -> dict:
        settings = self.settings()
        channels = self._channel_state()
        real = self._real_channel_for("ideate")
        mock_enabled = self._mock_enabled()
        effective = real or ("mock" if mock_enabled else "none")
        dirs = fsops.resolve_dirs(settings)
        profiles = self._profiles()
        context_on = bool(settings.get("context_injection", True))
        return {
            "context_injection": context_on,
            "context_note": (
                "上下文注入已开启：对话会带入当前画像、写作风格与最近历史片段。"
                if context_on
                else "上下文注入已关闭：回复不会引用画像、写作风格与历史片段。"
            ),
            "context_preview": {
                kind: {
                    "version": profiles[kind]["version"],
                    "chars": len(profiles[kind]["content"]),
                    "title": "个人工作画像" if kind == "profile" else "写作风格",
                }
                for kind in ("profile", "style")
            },
            "channels": channels,
            "routing": {"ideate": settings.get("routing", {}).get("ideate", "external")},
            "mock": {
                "enabled": mock_enabled,
                "label": MOCK_CHANNEL_LABEL,
                "model": MOCK_MODEL_NAME,
                "note": "模拟通道只返回本地规则生成的演示回复，不调用真实模型，也不产生费用。",
            },
            "effective_channel": effective,
            "effective_label": {"local": "本地 Ollama", "external": "外部 DeepSeek", "mock": MOCK_CHANNEL_LABEL, "none": "无可用通道"}[effective],
            "can_save_doc": any(dirs.get(role) for role in DOC_TARGETS),
            "dirs": {
                role: {"path": str(dirs[role]) if dirs.get(role) else "", "label": label}
                for role, label in DOC_TARGETS.items()
            },
            "network_enabled": bool(settings.get("network", {}).get("enabled")),
            "max_message_chars": MAX_MESSAGE_CHARS,
            "at": now_iso(),
        }

    # ---------- 会话与消息 ----------

    def list_sessions(self, limit: int = 60) -> list[dict]:
        rows = self.store().query(
            "SELECT * FROM chat_sessions ORDER BY updated_at DESC, created_at DESC LIMIT ?",
            (max(1, min(int(limit), 200)),),
        )
        result = []
        for row in rows:
            last = self.store().query(
                "SELECT role, content, status FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT 1",
                (row["id"],),
            )
            snippet = ""
            if last:
                item = last[0]
                snippet = item["content"] if item["status"] == "ok" else "（上一条回复已中止）"
            result.append({**row, "message_count": int(row.get("message_count") or 0), "last_snippet": _excerpt(snippet, 90)})
        return result

    def create_session(self, title: str = "") -> dict:
        session_id = uuid.uuid4().hex[:12]
        now = now_iso()
        self.store().execute(
            "INSERT INTO chat_sessions(id, title, created_at, updated_at, message_count) VALUES(?,?,?,?,0)",
            (session_id, (title or "").strip()[:SESSION_TITLE_CHARS], now, now),
        )
        return self._require_session(session_id)

    def add_user_note(self, session_id: str, content: str, *, source_type: str = "inbox") -> dict:
        """把一段外部内容（如收集箱条目）作为用户消息写入会话，不触发模型调用。"""
        text = str(content or "").strip()
        if not text:
            raise ChatError("empty", "内容不能为空", 400)
        message_id = self._insert_message(session_id, "user", text, source_type=source_type)
        self._touch(session_id, text)
        return {
            "session": self._require_session(session_id),
            "message": self._message_dict(self._get_message(message_id)),
        }

    def get_session(self, session_id: str) -> dict:
        session = self._require_session(session_id)
        messages = [self._message_dict(row) for row in self._message_rows(session_id)]
        settings = self.settings()
        return {
            "session": session,
            "messages": messages,
            "context": {
                "enabled": bool(settings.get("context_injection", True)),
                "note": (
                    "上下文注入已开启" if settings.get("context_injection", True) else "上下文注入已关闭"
                ),
            },
        }

    def _message_rows(self, session_id: str) -> list[dict]:
        return self.store().query(
            "SELECT * FROM chat_messages WHERE session_id=? ORDER BY id ASC", (session_id,)
        )

    def _message_dict(self, row: dict) -> dict:
        data = dict(row)
        data["degraded"] = bool(data.get("degraded"))
        data["mock"] = bool(data.get("mock"))
        data["context_used"] = _loads(data.get("context_used"), {})
        data["meta"] = _loads(data.get("meta"), {})
        data["is_intel"] = data.get("source_type") == "intel"
        return data

    def _get_message(self, message_id: int) -> dict:
        rows = self.store().query("SELECT * FROM chat_messages WHERE id=?", (message_id,))
        if not rows:
            raise ChatError("not_found", "消息不存在", 404)
        return self._message_dict(rows[0])

    def _find_by_client_id(self, session_id: str, client_msg_id: str | None) -> dict | None:
        if not client_msg_id:
            return None
        rows = self.store().query(
            "SELECT * FROM chat_messages WHERE session_id=? AND role='user' ORDER BY id DESC LIMIT 40",
            (session_id,),
        )
        for row in rows:
            meta = _loads(row.get("meta"), {})
            if meta.get("client_msg_id") == client_msg_id:
                return self._message_dict(row)
        return None

    def _insert_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        status: str = "ok",
        source_type: str = "chat",
        channel: str = "",
        model: str = "",
        degraded: bool = False,
        mock: bool = False,
        context_used: dict | None = None,
        meta: dict | None = None,
    ) -> int:
        return self.store().execute(
            "INSERT INTO chat_messages(session_id, role, content, status, source_type, channel, model, "
            "degraded, mock, context_used, meta, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                session_id,
                role,
                content,
                status,
                source_type,
                channel,
                model,
                1 if degraded else 0,
                1 if mock else 0,
                json.dumps(context_used or {}, ensure_ascii=False),
                json.dumps(meta or {}, ensure_ascii=False),
                now_iso(),
            ),
        )

    def _touch(self, session_id: str, title_hint: str | None = None) -> None:
        session = self._require_session(session_id)
        title = session["title"]
        if not title and title_hint:
            compact = " ".join((title_hint or "").split())
            title = compact[:SESSION_TITLE_CHARS] + ("…" if len(compact) > SESSION_TITLE_CHARS else "")
        count = self.store().query(
            "SELECT COUNT(*) AS n FROM chat_messages WHERE session_id=?", (session_id,)
        )[0]["n"]
        self.store().execute(
            "UPDATE chat_sessions SET title=?, updated_at=?, message_count=? WHERE id=?",
            (title, now_iso(), int(count), session_id),
        )

    def _require_session(self, session_id: str) -> dict:
        if not session_id:
            raise ChatError("no_session", "请先选择或新建一个会话", 400)
        rows = self.store().query("SELECT * FROM chat_sessions WHERE id=?", (session_id,))
        if not rows:
            raise ChatError("no_session", "会话不存在，可能已被删除", 404)
        row = rows[0]
        row["message_count"] = int(row.get("message_count") or 0)
        return row

    # ---------- 上下文注入 ----------

    def build_context(self, session_id: str, before_id: int | None = None) -> dict:
        settings = self.settings()
        enabled = bool(settings.get("context_injection", True))
        profiles = self._profiles()
        payload = {
            "enabled": enabled,
            "profile": {"title": "个人工作画像", "included": False},
            "style": {"title": "写作风格", "included": False},
            "history": {"included": False, "count": 0, "items": []},
            "hints": {},
        }
        if not enabled:
            payload["note"] = "上下文注入已关闭，本次未带入画像、风格与历史片段"
            return payload

        for kind, key in (("profile", "profile"), ("style", "style")):
            item = profiles[kind]
            payload[key] = {
                "title": "个人工作画像" if kind == "profile" else "写作风格",
                "included": bool(item["content"].strip()),
                "version": item["version"],
                "chars": len(item["content"]),
                "excerpt": _excerpt(item["content"], 300),
            }
        payload["hints"] = docx_render.style_hints(profiles["style"]["content"])

        sql = (
            "SELECT role, content FROM chat_messages WHERE session_id=? AND role IN ('user','assistant') "
            "AND status='ok' AND content<>''"
        )
        params: tuple = (session_id,)
        if before_id is not None:
            sql += " AND id<?"
            params = (session_id, int(before_id))
        sql += " ORDER BY id DESC LIMIT ?"
        rows = self.store().query(sql, params + (HISTORY_SNIPPET,))
        items = [
            {"role": row["role"], "excerpt": _excerpt(row["content"])}
            for row in reversed(rows)
        ]
        payload["history"] = {"included": bool(items), "count": len(items), "items": items}
        parts = []
        if payload["profile"]["included"]:
            parts.append(f"画像 v{payload['profile']['version']}")
        if payload["style"]["included"]:
            parts.append(f"风格 v{payload['style']['version']}")
        if items:
            parts.append(f"历史 {len(items)} 条")
        payload["note"] = "已带入：" + "、".join(parts) if parts else "没有可带入的上下文内容"
        return payload

    def _prompt_messages(self, text: str, context: dict, profiles: dict) -> list[dict]:
        lines = [SYSTEM_PROMPT]
        if context.get("enabled"):
            block = []
            profile = profiles.get("profile") or {}
            style = profiles.get("style") or {}
            if profile.get("content", "").strip():
                block.append(f"【个人工作画像 v{profile.get('version')}】\n{profile['content'].strip()}")
            if style.get("content", "").strip():
                block.append(f"【写作风格 v{style.get('version')}】\n{style['content'].strip()}")
            if block:
                lines.append("以下是用户的本机资料，回答时保持风格一致：\n" + "\n\n".join(block))
        else:
            lines.append("【上下文注入已关闭】不要引用用户的画像、写作风格或历史片段，也不要声称看过它们。")
        messages: list[dict] = [{"role": "system", "content": "\n\n".join(lines)}]
        if context.get("enabled"):
            for item in context.get("history", {}).get("items", []):
                messages.append(
                    {
                        "role": "user" if item["role"] == "user" else "assistant",
                        "content": item["excerpt"],
                    }
                )
        messages.append({"role": "user", "content": text})
        return messages

    # ---------- 发送 ----------

    def send(
        self,
        session_id: str,
        content: str,
        *,
        client_msg_id: str | None = None,
        model_override: str | None = None,
        acks: dict | None = None,
    ) -> dict:
        text = (content or "").strip()
        if not text:
            raise ChatError("empty", "请先输入内容", 400)
        if len(text) > MAX_MESSAGE_CHARS:
            raise ChatError("too_long", f"单条消息最多 {MAX_MESSAGE_CHARS} 字，请拆成多条", 400)
        self._require_session(session_id)

        user_message = self._find_by_client_id(session_id, client_msg_id)
        if user_message is None:
            message_id = self._insert_message(
                session_id,
                "user",
                text,
                meta={"client_msg_id": client_msg_id} if client_msg_id else {},
            )
            self._touch(session_id, text)
            user_message = self._get_message(message_id)

        context = self.build_context(session_id, before_id=user_message["id"])
        profiles = self._profiles()
        cancel = cancel_event(session_id)
        cancel.clear()

        assistant = self._generate(
            session_id,
            text,
            context,
            profiles,
            model_override=model_override,
            acks=acks or {},
            cancel=cancel,
        )
        aborted = assistant is None or cancel.is_set()
        if aborted:
            assistant = {
                "content": "",
                "status": "aborted",
                "channel": assistant.get("channel") if assistant else "",
                "model": assistant.get("model") if assistant else "",
                "degraded": False,
                "mock": bool(assistant.get("mock")) if assistant else False,
                "source_type": "chat",
                "meta": {"notice": "生成已中止，本条回复未保存"},
            }

        assistant_id = self._insert_message(
            session_id,
            "assistant",
            assistant.get("content", ""),
            status=assistant.get("status", "ok"),
            source_type=assistant.get("source_type", "chat"),
            channel=assistant.get("channel", ""),
            model=assistant.get("model", ""),
            degraded=bool(assistant.get("degraded")),
            mock=bool(assistant.get("mock")),
            context_used=context,
            meta=assistant.get("meta") or {},
        )
        self._touch(session_id)
        return {
            "session": self._require_session(session_id),
            "user_message": self._get_message(user_message["id"]),
            "assistant_message": self._get_message(assistant_id),
            "context": context,
            "aborted": aborted,
            "at": now_iso(),
        }

    def _generate(
        self,
        session_id: str,
        text: str,
        context: dict,
        profiles: dict,
        *,
        model_override: str | None,
        acks: dict,
        cancel: threading.Event,
    ) -> dict | None:
        settings = self.settings()
        mock_enabled = self._mock_enabled()
        channels = self._channel_state()
        if model_override:
            if model_override not in channels:
                raise ChatError("bad_channel", "未知通道", 400)
            if not channels[model_override]["configured"]:
                raise ChatError(
                    "channel_unavailable",
                    f"{channels[model_override]['label']} 尚未配置好，无法指定执行",
                    400,
                )
            channel = model_override
        else:
            channel = self._real_channel_for("ideate")

        if channel is None:
            if not mock_enabled:
                details = [
                    {"kind": key, "label": value["label"], "message": "未填写模型名或密钥"}
                    for key, value in channels.items()
                ]
                raise ChatError(
                    "no_channel",
                    "没有可用的模型通道：请在设置中填写 Ollama 模型名或 DeepSeek 密钥，或开启模拟通道",
                    503,
                    details=details,
                )
            return self._mock_generate(text, context, profiles, cancel)

        try:
            result = self.model().run(
                task="ideate",
                messages=self._prompt_messages(text, context, profiles),
                model_override=channel,
                acks=acks,
                session_id=session_id,
            )
        except ConsentRequired as exc:
            raise ChatError("consent_required", "继续前需要确认", 409, consent=exc.payload) from exc
        except ModelError as exc:
            if not mock_enabled:
                raise ChatError(exc.code, exc.message, exc.status, details=exc.details) from exc
            mock = self._mock_generate(text, context, profiles, cancel)
            if mock is None:
                return None
            mock["meta"]["notice"] = f"真实通道不可用（{exc.message}），本次为模拟回复，未调用模型。"
            mock["meta"]["real_error"] = exc.to_dict()
            return mock

        content = str(result.get("content") or "").strip()
        if not content:
            if not mock_enabled:
                raise ChatError("bad_response", "模型返回内容为空，请重试或更换通道", 502)
            mock = self._mock_generate(text, context, profiles, cancel)
            if mock is None:
                return None
            mock["meta"]["notice"] = "真实模型返回空内容，本次改为模拟回复。"
            return mock
        return {
            "content": content,
            "status": "ok",
            "source_type": "chat",
            "channel": result.get("channel", ""),
            "model": result.get("model", ""),
            "degraded": bool(result.get("degraded")),
            "mock": False,
            "meta": {
                "usage": result.get("usage", {}),
                "cost_cny": result.get("cost_cny", 0),
                "duration_ms": result.get("duration_ms", 0),
                "estimate": result.get("estimate", {}),
                "degrade_reasons": result.get("degrade_reasons", []),
                "requested_channel": result.get("requested_channel"),
                "notice": (
                    "已降级：" + "、".join(
                        str(item.get("label") or item.get("kind")) for item in result.get("degrade_reasons", [])
                    )
                    if result.get("degraded")
                    else ""
                ),
                "call_id": result.get("call_id"),
            },
        }

    def _mock_generate(self, text: str, context: dict, profiles: dict, cancel: threading.Event) -> dict | None:
        started = time.perf_counter()
        reply = chat_mock.mock_reply(text, context, (profiles.get("style") or {}).get("content", ""))
        waited = 0.0
        while waited < self._mock_delay:
            if cancel.is_set():
                return None
            time.sleep(min(0.1, self._mock_delay - waited))
            waited += 0.1
        if cancel.is_set():
            return None
        return {
            "content": reply["content"],
            "status": "ok",
            "source_type": "chat",
            "channel": "mock",
            "model": MOCK_MODEL_NAME,
            "degraded": False,
            "mock": True,
            "meta": {
                "reply_kind": reply["kind"],
                "duration_ms": int((time.perf_counter() - started) * 1000),
                "cost_cny": 0.0,
                "usage": {
                    "input_tokens": len(text),
                    "output_tokens": len(reply["content"]),
                },
                "notice": "模拟通道：未调用真实模型，内容由本地规则生成。",
            },
        }

    # ---------- .docx ----------

    def _scope_role(self, path: Path, dirs: dict, roles: tuple[str, ...]) -> str | None:
        real = Path(os.path.realpath(path))
        for role in roles:
            root = dirs.get(role)
            if root is None:
                continue
            if fsops.is_inside(real, Path(os.path.realpath(root))):
                return role
        return None

    def create_docx(
        self,
        session_id: str,
        *,
        target: str = "output",
        title: str = "",
        filename: str = "",
        message_id: int | None = None,
        subdir: str = "",
    ) -> dict:
        session = self._require_session(session_id)
        rows = self._message_rows(session_id)
        source = None
        if message_id is not None:
            source = next((row for row in rows if int(row["id"]) == int(message_id)), None)
            if source is None:
                raise ChatError("not_found", "找不到指定的回复", 404)
            if source["role"] != "assistant" or not (source["content"] or "").strip():
                raise ChatError("empty", "选中的消息没有可导出的内容", 400)
        else:
            source = next(
                (
                    row
                    for row in reversed(rows)
                    if row["role"] == "assistant" and row["status"] == "ok" and (row["content"] or "").strip()
                ),
                None,
            )
            if source is None:
                raise ChatError("empty", "当前会话还没有可导出的回复，请先让助手给出结论", 400)
        if target not in DOC_TARGETS:
            raise ChatError("out_of_scope", "只能保存到输出目录或待办目录", 400)
        if filename and ("/" in filename or "\\" in filename):
            raise ChatError("bad_name", "文件名不能包含路径分隔符", 400)

        settings = self.settings()
        dirs = fsops.resolve_dirs(settings)
        root = dirs.get(target)
        if root is None:
            raise ChatError(
                "no_dir",
                f"还没有设置{DOC_TARGETS[target]}：请先选择工作目录，或在设置中填写目录名",
                400,
            )
        profiles = self._profiles()
        style_text = (profiles.get("style") or {}).get("content", "")
        doc_title = (title or session.get("title") or "对话文档").strip() or "对话文档"
        outline, outline_source, outline_note = self._outline(doc_title, source["content"], style_text)

        stem = filename.strip() or docx_render.build_filename(outline["title"])
        if stem.lower().endswith(".docx"):
            stem = stem[:-5]
        safe_stem, truncated = docx_render.sanitize_title(stem)
        final_name = f"{safe_stem}.docx"
        base = root
        if subdir:
            part = str(subdir).strip()
            if not part or part in {".", ".."} or "/" in part or "\\" in part or part != Path(part).name:
                raise ChatError("bad_name", "待办文件夹名不合法，已拒绝写入", 400)
            base = root / part
        path = base / final_name
        role = self._scope_role(path, dirs, ("output", "todo"))
        if role is None:
            raise ChatError("out_of_scope", "只能保存到输出目录或待办目录，不能写入其它位置", 400)

        data = docx_render.render_docx(outline, style_text)
        try:
            written = fsops.write_bytes_atomic(
                path,
                data,
                settings,
                f"对话导出 .docx：{final_name}",
                backup_dir=self._backup_dir,
                logger=self.logger(),
            )
        except fsops.PathError as exc:
            raise ChatError("write_failed", str(exc), 400) from exc

        self.store().execute(
            "INSERT INTO doc_outputs(session_id, title, path, backup, target_role, outline, bytes, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                session_id,
                outline["title"],
                written["path"],
                written.get("backup"),
                role,
                json.dumps(outline, ensure_ascii=False),
                written.get("bytes", 0),
                now_iso(),
            ),
        )
        return {
            "path": written["path"],
            "backup": written.get("backup"),
            "bytes": written.get("bytes", 0),
            "filename": final_name,
            "title": outline["title"],
            "sections": [section["heading"] for section in outline["sections"]],
            "target_role": role,
            "target_label": DOC_TARGETS[role],
            "dir": str(base),
            "style_version": (profiles.get("style") or {}).get("version"),
            "outline_source": outline_source,
            "outline_note": outline_note,
            "truncated": truncated,
            "at": now_iso(),
        }

    def _outline(self, title: str, reply_content: str, style_text: str) -> tuple[dict, str, str]:
        channel = self._real_channel_for("write_doc")
        if channel is not None:
            try:
                result = self.model().run(
                    task="write_doc",
                    input=OUTLINE_PROMPT.format(style=style_text or "（未设置，按简洁、先结论后依据处理）", reply=reply_content[:6000]),
                    model_override=channel,
                    session_id=None,
                )
                parsed = _parse_outline_json(result.get("content") or "")
                if parsed is not None:
                    return docx_render.normalize_outline(parsed), "model", f"大纲由 {result.get('model')} 生成"
            except (ConsentRequired, ModelError) as exc:
                reason = getattr(exc, "message", None) or "模型通道不可用"
                return (
                    docx_render.normalize_outline(chat_mock.mock_outline(title, reply_content, style_text)),
                    "mock",
                    f"模型大纲不可用（{reason}），已改用本地规则整理",
                )
        return (
            docx_render.normalize_outline(chat_mock.mock_outline(title, reply_content, style_text)),
            "mock",
            "大纲由本地规则整理（模拟通道，未调用模型）",
        )

    def reveal(self, path: str, *, dry_run: bool = False) -> dict:
        settings = self.settings()
        dirs = fsops.resolve_dirs(settings)
        target = Path((path or "").strip()).expanduser()
        if not str(target):
            raise ChatError("bad_path", "缺少要打开的文件路径", 400)
        role = self._scope_role(target, dirs, tuple(fsops.WRITE_ROLES))
        if role is None:
            raise ChatError("out_of_scope", "只能打开允许目录内的文件位置", 400)
        if not target.exists():
            raise ChatError("not_found", "文件不存在，可能已被移动或删除", 404)
        folder = str(target.parent)
        if dry_run:
            return {"ok": True, "folder": folder, "message": f"将在文件管理器中打开：{folder}"}
        opener = shutil.which("xdg-open") or shutil.which("open") or shutil.which("explorer")
        if not opener:
            return {"ok": False, "folder": folder, "message": "未找到系统文件管理器命令，请复制路径后手动打开"}
        try:
            subprocess.Popen(
                [opener, folder],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:
            return {"ok": False, "folder": folder, "message": f"打开失败：{exc}，请复制路径后手动打开"}
        return {"ok": True, "folder": folder, "message": f"已请求打开：{folder}"}


def _parse_outline_json(content: str) -> dict | None:
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    sections = data.get("sections")
    if not isinstance(sections, list) or not sections:
        return None
    cleaned = []
    for section in sections[: docx_render.MAX_SECTIONS]:
        if not isinstance(section, dict):
            continue
        paragraphs = section.get("paragraphs") or []
        bullets = section.get("bullets") or []
        if not isinstance(paragraphs, list) or not isinstance(bullets, list):
            continue
        cleaned.append(
            {
                "heading": str(section.get("heading") or "正文"),
                "paragraphs": [str(p) for p in paragraphs if str(p).strip()],
                "bullets": [str(b) for b in bullets if str(b).strip()],
            }
        )
    if not cleaned:
        return None
    return {"title": str(data.get("title") or "对话文档"), "sections": cleaned}
