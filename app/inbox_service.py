"""收集箱：随手记的文字与链接，本地持久化，可一键转待办或带入对话。

边界：
- 数据只写本地 SQLite（inbox 表），不联网、不落盘到用户目录；
- 转待办复用 TodoService.create，因此建夹规则、留痕与撤销与手工建待办一致；
- 带入对话会新建一个会话，把内容作为首条用户消息写入，刷新或重启后仍可查看。
"""

from datetime import date

from . import logging_service
from .db import now_iso

KIND_TEXT = "text"
KIND_LINK = "link"
KINDS = {KIND_TEXT, KIND_LINK}
KIND_LABELS = {KIND_TEXT: "文字", KIND_LINK: "链接"}
MAX_CHARS = 4000
NAME_CHARS = 40


class InboxError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


def detect_kind(content: str, kind: str = "") -> str:
    value = (kind or "").strip()
    if value:
        if value not in KINDS:
            raise InboxError("bad_kind", "类型只能是 text（文字）或 link（链接）", 400)
        return value
    text = content.strip().lower()
    return KIND_LINK if text.startswith(("http://", "https://")) else KIND_TEXT


def _clean(content: str) -> str:
    text = str(content or "").strip()
    if not text:
        raise InboxError("empty", "请先写点内容再保存", 400)
    if len(text) > MAX_CHARS:
        raise InboxError("too_long", f"内容过长：最多 {MAX_CHARS} 字，请分段记录", 400)
    return text


def _default_name(content: str) -> str:
    first = " ".join(content.splitlines()[0].split()) if content else ""
    first = first.lstrip("-*•·0123456789.、 ").strip()
    if not first:
        first = "收集箱事项"
    return first[:NAME_CHARS]


class InboxService:
    def __init__(
        self,
        store=None,
        *,
        settings: dict | None = None,
        logger=None,
        todo_factory=None,
        chat_factory=None,
        today: str | None = None,
    ):
        self._store = store
        self._settings = settings
        self._logger = logger
        self._todo_factory = todo_factory
        self._chat_factory = chat_factory
        self._today = today

    # ---------- 依赖 ----------

    def store(self):
        if self._store is not None:
            return self._store
        from . import db

        return db

    def query(self, sql: str, params: tuple = ()) -> list:
        return self.store().query(sql, params)

    def execute(self, sql: str, params: tuple = ()) -> int:
        return self.store().execute(sql, params)

    def settings(self) -> dict:
        if self._settings is not None:
            return self._settings
        from . import settings_store

        return settings_store.get_settings()

    def logger(self):
        if self._logger is not None:
            return self._logger
        return logging_service.log_op

    def todo(self):
        if self._todo_factory is not None:
            return self._todo_factory()
        from .todo_service import TodoService

        return TodoService(settings=self.settings(), logger=self.logger())

    def chat(self):
        if self._chat_factory is not None:
            return self._chat_factory()
        from .chat_service import ChatService

        return ChatService(settings=self.settings(), logger=self.logger())

    def today(self) -> str:
        return self._today or date.today().isoformat()

    # ---------- 读 ----------

    def _row(self, row) -> dict:
        data = dict(row)
        data["kind"] = data.get("kind") or KIND_TEXT
        data["kind_label"] = KIND_LABELS.get(data["kind"], data["kind"])
        data["converted_todo_id"] = data.get("converted_todo_id")
        data["converted"] = bool(data.get("converted_todo_id"))
        return data

    def list(self, limit: int = 200) -> dict:
        size = max(1, min(int(limit or 200), 500))
        rows = self.query("SELECT * FROM inbox ORDER BY created_at DESC, id DESC LIMIT ?", (size,))
        items = [self._row(row) for row in rows]
        counts = self.query(
            "SELECT COUNT(*) AS total, "
            "SUM(CASE WHEN converted_todo_id IS NOT NULL THEN 1 ELSE 0 END) AS converted, "
            "SUM(CASE WHEN kind='link' THEN 1 ELSE 0 END) AS links FROM inbox"
        )
        stat = dict(counts[0]) if counts else {"total": 0, "converted": 0, "links": 0}
        total = int(stat.get("total") or 0)
        converted = int(stat.get("converted") or 0)
        links = int(stat.get("links") or 0)
        return {
            "items": items,
            "counts": {"total": total, "converted": converted, "links": links, "text": total - links},
            "at": now_iso(),
        }

    def get(self, item_id: int) -> dict:
        rows = self.query("SELECT * FROM inbox WHERE id=?", (int(item_id),))
        if not rows:
            raise InboxError("not_found", "该条收集箱内容不存在，可能已被删除", 404)
        return self._row(rows[0])

    # ---------- 写 ----------

    def add(self, content: str, kind: str = "") -> dict:
        text = _clean(content)
        resolved = detect_kind(text, kind)
        if resolved == KIND_LINK and not text.lower().startswith(("http://", "https://")):
            raise InboxError("bad_link", "链接需要以 http:// 或 https:// 开头", 400)
        now = now_iso()
        item_id = self.execute(
            "INSERT INTO inbox(kind, content, created_at, updated_at) VALUES(?,?,?,?)",
            (resolved, text, now, now),
        )
        self.logger()(
            "inbox_add",
            summary=f"收集箱新增{KIND_LABELS[resolved]}：{_default_name(text)}",
            detail={"id": int(item_id), "kind": resolved},
        )
        return {"item": self.get(item_id), "message": "已存入收集箱"}

    def remove(self, item_id: int) -> dict:
        item = self.get(item_id)
        self.execute("DELETE FROM inbox WHERE id=?", (item["id"],))
        self.logger()(
            "inbox_delete",
            summary=f"删除收集箱条目：{_default_name(item['content'])}",
            detail={"id": item["id"], "kind": item["kind"]},
        )
        return {"deleted": item["id"], "message": "已删除该条收集箱内容"}

    def to_todo(self, item_id: int, *, name: str = "", due_date: str | None = None) -> dict:
        item = self.get(item_id)
        title = " ".join(str(name or "").split()) or _default_name(item["content"])
        result = self.todo().create(title, due_date=due_date)
        now = now_iso()
        self.execute(
            "UPDATE inbox SET converted_todo_id=?, converted_at=?, updated_at=? WHERE id=?",
            (result["todo"]["id"], now, now, item["id"]),
        )
        self.logger()(
            "inbox_convert",
            summary=f"收集箱转待办：{result['todo']['name']}",
            detail={"inbox_id": item["id"], "todo_id": result["todo"]["id"]},
        )
        return {
            "item": self.get(item["id"]),
            "todo": result["todo"],
            "message": result["message"],
            "warnings": result.get("warnings") or [],
        }

    def to_chat(self, item_id: int) -> dict:
        item = self.get(item_id)
        chat = self.chat()
        session = chat.create_session(title=_default_name(item["content"]))
        note = chat.add_user_note(session["id"], item["content"], source_type="inbox")
        self.logger()(
            "inbox_to_chat",
            summary=f"收集箱带入对话：{_default_name(item['content'])}",
            detail={"inbox_id": item["id"], "session_id": session["id"]},
        )
        return {
            "item": item,
            "session": note["session"],
            "message_id": note["message"]["id"],
            "message": "已带入新会话，可在对话页继续讨论",
        }
