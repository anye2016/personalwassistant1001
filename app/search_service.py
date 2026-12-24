"""全局搜索：只在本地 SQLite 与三处落盘目录里查，全程不发起网络请求。

覆盖范围（v1.1.0）：
- 会话消息：消息正文与所属会话标题；
- 待办：待办名称与产出文档文件名；
- 文档：待办目录 / 输出目录 /「已完成」目录里的 .docx 文件名；
- 情报：近 30 天批次里的标题、要点与建议。

空查询直接返回空结果，不扫描磁盘、不查库。
"""

import os
from datetime import date, datetime, timedelta
from pathlib import Path

from . import fsops, settings_store
from .db import now_iso

GROUP_LIMIT = 10
INTEL_DAYS = 30
DOC_MAX_FILES = 4000
DOC_MAX_DEPTH = 6


def _like(text: str) -> str:
    """LIKE 模式：转义用户输入里的 % 与 _，避免变成通配符。"""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _snippet(text: str, keyword: str, width: int = 70) -> str:
    compact = " ".join(str(text or "").split())
    if not compact:
        return ""
    lowered = compact.lower()
    index = lowered.find(keyword.lower())
    if index < 0:
        return compact[:width] + ("…" if len(compact) > width else "")
    start = max(0, index - width // 3)
    end = min(len(compact), start + width)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(compact) else ""
    return f"{prefix}{compact[start:end]}{suffix}"


def _empty_groups() -> dict:
    return {"messages": [], "todos": [], "docs": [], "intel": []}


class SearchService:
    def __init__(self, *, store=None, settings: dict | None = None, today: str | None = None):
        self._store = store
        self._settings = settings
        self._today = today

    def store(self):
        if self._store is not None:
            return self._store
        from . import db

        return db

    def query(self, sql: str, params: tuple = ()) -> list:
        return self.store().query(sql, params)

    def settings(self) -> dict:
        return self._settings if self._settings is not None else settings_store.get_settings()

    def today(self) -> date:
        return date.fromisoformat(self._today) if self._today else date.today()

    def search(self, q: str, limit: int = GROUP_LIMIT) -> dict:
        keyword = " ".join(str(q or "").split())
        size = max(1, min(int(limit or GROUP_LIMIT), 50))
        result = {
            "query": keyword,
            "limit": size,
            "groups": _empty_groups(),
            "total": 0,
            "network": False,
            "at": now_iso(),
        }
        if not keyword:
            result["notice"] = "请输入关键词后再搜索"
            return result

        groups = result["groups"]
        groups["messages"] = self._messages(keyword, size)
        groups["todos"] = self._todos(keyword, size)
        groups["docs"] = self._docs(keyword, size)
        groups["intel"] = self._intel(keyword, size)
        result["total"] = sum(len(items) for items in groups.values())
        if not result["total"]:
            result["notice"] = "没有找到匹配内容：搜索只在本地数据与三处目录里查找"
        return result

    # ---------- 各类来源 ----------

    def _messages(self, keyword: str, limit: int) -> list[dict]:
        rows = self.query(
            "SELECT m.id, m.session_id, m.role, m.content, m.created_at, s.title AS session_title "
            "FROM chat_messages m LEFT JOIN chat_sessions s ON s.id = m.session_id "
            "WHERE m.content LIKE ? ESCAPE '\\' OR s.title LIKE ? ESCAPE '\\' "
            "ORDER BY m.id DESC LIMIT ?",
            (_like(keyword), _like(keyword), limit),
        )
        return [
            {
                "id": int(row["id"]),
                "session_id": row["session_id"],
                "session_title": row["session_title"] or "",
                "role": row["role"],
                "role_label": "我" if row["role"] == "user" else "助手",
                "snippet": _snippet(row["content"], keyword),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def _todos(self, keyword: str, limit: int) -> list[dict]:
        pattern = _like(keyword)
        rows = self.query(
            "SELECT * FROM todos WHERE name LIKE ? ESCAPE '\\' OR doc_paths LIKE ? ESCAPE '\\' "
            "ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, updated_at DESC, id DESC LIMIT ?",
            (pattern, pattern, limit),
        )
        result = []
        for row in rows:
            import json

            try:
                docs = json.loads(row["doc_paths"] or "[]")
            except (TypeError, ValueError):
                docs = []
            names = [
                Path(str(item.get("path") or "")).name
                for item in docs
                if isinstance(item, dict) and item.get("path")
            ]
            matched_docs = [name for name in names if keyword.lower() in name.lower()]
            result.append(
                {
                    "id": int(row["id"]),
                    "name": row["name"],
                    "status": row["status"],
                    "status_label": "已办结" if row["status"] == "done" else "进行中",
                    "created_date": row["created_date"],
                    "due_date": row["due_date"],
                    "doc_names": names[:5],
                    "matched_docs": matched_docs[:5],
                    "dir_path": row["dir_path"] or "",
                }
            )
        return result

    def _docs(self, keyword: str, limit: int) -> list[dict]:
        dirs = fsops.resolve_dirs(self.settings())
        needle = keyword.lower()
        result: list[dict] = []
        seen: set[str] = set()
        scanned = 0
        for role in ("todo", "output", "completed"):
            root = dirs.get(role)
            if root is None or not root.is_dir():
                continue
            for path in self._walk_docx(root):
                scanned += 1
                if scanned > DOC_MAX_FILES:
                    break
                if needle not in path.name.lower():
                    continue
                key = str(path)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    mtime = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(
                        timespec="seconds"
                    )
                except OSError:
                    mtime = ""
                result.append(
                    {
                        "name": path.name,
                        "path": str(path),
                        "role": role,
                        "role_label": fsops.ROLE_LABELS.get(role, role),
                        "mtime": mtime,
                    }
                )
                if len(result) >= limit:
                    return result
        return result

    @staticmethod
    def _walk_docx(root: Path):
        """限定深度与文件数的 .docx 遍历，避免在超大目录上卡住。"""
        stack: list[tuple[Path, int]] = [(root, 0)]
        count = 0
        while stack and count < DOC_MAX_FILES:
            current, depth = stack.pop()
            try:
                entries = sorted(os.scandir(current), key=lambda item: item.name.lower())
            except OSError:
                continue
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if depth + 1 <= DOC_MAX_DEPTH:
                            stack.append((Path(entry.path), depth + 1))
                        continue
                except OSError:
                    continue
                if entry.name.lower().endswith(".docx"):
                    count += 1
                    yield Path(entry.path)
                    if count >= DOC_MAX_FILES:
                        return

    def _intel(self, keyword: str, limit: int) -> list[dict]:
        start = (self.today() - timedelta(days=INTEL_DAYS)).isoformat()
        pattern = _like(keyword)
        rows = self.query(
            "SELECT i.*, b.batch_date FROM intel_items i JOIN intel_batches b ON b.id = i.batch_id "
            "WHERE b.batch_date >= ? AND i.withdrawn = 0 AND "
            "(i.title LIKE ? ESCAPE '\\' OR i.points LIKE ? ESCAPE '\\' OR i.advice LIKE ? ESCAPE '\\') "
            "ORDER BY b.batch_date DESC, i.id DESC LIMIT ?",
            (start, pattern, pattern, pattern, limit),
        )
        from .intel_service import TIER_LABELS, TOPIC_LABELS

        return [
            {
                "id": int(row["id"]),
                "batch_date": row["batch_date"],
                "title": row["title"],
                "snippet": _snippet(row["points"] or row["advice"], keyword),
                "source_name": row["source_name"],
                "source_tier": int(row["source_tier"] or 3),
                "tier_label": TIER_LABELS.get(int(row["source_tier"] or 3), "三档"),
                "topic": row["topic"] or "finance",
                "topic_label": TOPIC_LABELS.get(row["topic"] or "finance", "财经"),
            }
            for row in rows
        ]
