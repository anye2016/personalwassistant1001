"""每日收尾简报：汇总当天新增 / 办结的待办、生成的文档与今日情报要点。

边界：
- 只读本机数据（SQLite 与本地目录记录），不联网、不调用模型；
- 缺数据的段落如实写「今天没有…」，不做推测、不编造；
- 导出 .docx 仍走现有渲染与写入白名单，只写输出目录，并留痕可撤销。
"""

import json
from datetime import date
from pathlib import Path

from . import fsops, logging_service
from .db import now_iso
from .docx_render import render_docx

BRIEF_TITLE = "每日收尾简报"


class BriefError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        self.code = code
        self.message = message
        self.status = status
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message}


def _loads(raw, default):
    try:
        value = json.loads(raw) if raw else default
    except (TypeError, json.JSONDecodeError):
        return default
    return value if isinstance(value, type(default)) else default


def _same_day(value, day: str) -> bool:
    text = str(value or "")
    return bool(text) and text[:10] == day


class BriefService:
    def __init__(
        self,
        store=None,
        *,
        settings: dict | None = None,
        logger=None,
        today: str | None = None,
        intel_factory=None,
        backup_dir: Path | None = None,
    ):
        self._store = store
        self._settings = settings
        self._logger = logger
        self._today = today
        self._intel_factory = intel_factory
        self._backup_dir = backup_dir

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
        return self._logger or logging_service.log_op

    def today(self) -> str:
        return self._today or date.today().isoformat()

    def intel(self) -> dict:
        if self._intel_factory is not None:
            return self._intel_factory()
        from .intel_service import IntelService

        return IntelService().today()

    # ---------- 汇总 ----------

    def collect(self) -> dict:
        day = self.today()
        new_todos = self._new_todos(day)
        done_todos = self._done_todos(day)
        documents = self._documents(day)
        intel = self._intel_items()
        sections = [
            self._section(
                "new_todos",
                "今天新增的待办",
                new_todos,
                "今天没有新增待办。",
            ),
            self._section(
                "done_todos",
                "今天办结的待办",
                done_todos,
                "今天没有办结的待办。",
            ),
            self._section(
                "documents",
                "今天生成的文档",
                documents,
                "今天没有生成文档。",
            ),
            self._section(
                "intel",
                "今日情报要点",
                intel,
                "今天没有生成情报。",
            ),
        ]
        counts = {section["key"]: section["count"] for section in sections}
        counts["total"] = sum(counts.values())
        return {
            "date": day,
            "title": f"{day} {BRIEF_TITLE}",
            "generated_at": now_iso(),
            "sections": sections,
            "counts": counts,
            "has_data": any(section["count"] for section in sections),
            "sources": [
                "本机待办库（新增 / 办结）",
                "本机文档记录（doc_outputs 与待办产出文档）",
                "本机今日情报",
            ],
            "note": "只依据本机数据汇总；没有数据的段落如实标注，不做推测、不编造。",
            "text": self.render_text(day, sections),
        }

    def _section(self, key: str, title: str, items: list, empty_note: str) -> dict:
        return {
            "key": key,
            "title": title,
            "count": len(items),
            "items": items,
            "empty": not items,
            "note": "" if items else empty_note,
        }

    def _new_todos(self, day: str) -> list[dict]:
        rows = self.query(
            "SELECT * FROM todos WHERE created_date=? ORDER BY id ASC", (day,)
        )
        items = []
        for row in rows:
            data = dict(row)
            items.append(
                {
                    "id": data["id"],
                    "name": data["name"],
                    "status": data.get("status"),
                    "status_label": "已办结" if data.get("status") == "done" else "进行中",
                    "due_date": (data.get("due_date") or "").strip() or None,
                    "doc_count": len(_loads(data.get("doc_paths"), [])),
                }
            )
        return items

    def _done_todos(self, day: str) -> list[dict]:
        rows = self.query(
            "SELECT * FROM todos WHERE status='done' AND done_at LIKE ? ORDER BY done_at ASC",
            (f"{day}%",),
        )
        items = []
        for row in rows:
            data = dict(row)
            items.append(
                {
                    "id": data["id"],
                    "name": data["name"],
                    "done_at": data.get("done_at"),
                    "doc_count": len(_loads(data.get("doc_paths"), [])),
                    "archived_path": data.get("archived_path") or "",
                }
            )
        return items

    def _documents(self, day: str) -> list[dict]:
        items: list[dict] = []
        seen: set[str] = set()
        rows = self.query(
            "SELECT * FROM doc_outputs WHERE created_at LIKE ? ORDER BY id ASC", (f"{day}%",)
        )
        for row in rows:
            data = dict(row)
            path = data.get("path") or ""
            if path in seen:
                continue
            seen.add(path)
            items.append(
                {
                    "title": data.get("title") or Path(path).stem,
                    "path": path,
                    "filename": Path(path).name,
                    "target_label": fsops.ROLE_LABELS.get(data.get("target_role"), "输出目录"),
                    "bytes": int(data.get("bytes") or 0),
                    "source": "文档记录",
                }
            )
        for raw in self.query("SELECT * FROM todos"):
            todo = dict(raw)
            for entry in _loads(todo.get("doc_paths"), []):
                if not _same_day(entry.get("at"), day):
                    continue
                path = str(entry.get("path") or "")
                if not path or path in seen:
                    continue
                seen.add(path)
                items.append(
                    {
                        "title": entry.get("title") or Path(path).stem,
                        "path": path,
                        "filename": Path(path).name,
                        "target_label": "待办目录",
                        "bytes": 0,
                        "source": f"待办：{todo.get('name') or ''}",
                    }
                )
        return items

    def _intel_items(self) -> list[dict]:
        try:
            data = self.intel()
        except Exception:  # noqa: BLE001 - 情报不可用不影响其它段落
            return []
        items = []
        for item in (data.get("items") or [])[:10]:
            items.append(
                {
                    "id": item.get("id"),
                    "title": item.get("title") or "",
                    "advice": item.get("advice") or "",
                    "source_name": item.get("source_name") or "",
                    "tier_label": item.get("tier_label") or "",
                    "topic_label": item.get("topic_label") or "",
                    "links": item.get("links") or [],
                }
            )
        return items

    # ---------- 可读文本 ----------

    def render_text(self, day: str, sections: list[dict]) -> str:
        lines = [f"{day} {BRIEF_TITLE}", ""]
        for section in sections:
            lines.append(f"【{section['title']}】{section['count']} 条")
            if section["empty"]:
                lines.append(f"- {section['note']}")
            else:
                for item in section["items"]:
                    lines.append(self._item_line(section["key"], item))
            lines.append("")
        lines.append("说明：只依据本机数据汇总；没有数据的段落如实标注，不做推测、不编造。")
        return "\n".join(lines)

    def _item_line(self, key: str, item: dict) -> str:
        if key == "new_todos":
            extra = f"，截止 {item['due_date']}" if item.get("due_date") else ""
            return f"- {item['name']}（{item['status_label']}{extra}）"
        if key == "done_todos":
            return f"- {item['name']}（办结于 {self._clock(item.get('done_at'))}）"
        if key == "documents":
            return f"- {item['filename']}（{item['target_label']}）"
        if key == "intel":
            advice = f"｜建议：{item['advice']}" if item.get("advice") else ""
            source = f"｜来源：{item['source_name']}{item['tier_label']}" if item.get("source_name") else ""
            return f"- {item['title']}{advice}{source}"
        return f"- {item}"

    def _clock(self, iso) -> str:
        text = str(iso or "")
        if len(text) >= 16 and "T" in text:
            return text[11:16]
        return text or "—"

    # ---------- 导出 .docx ----------

    def export(self) -> dict:
        data = self.collect()
        settings = self.settings()
        dirs = fsops.resolve_dirs(settings)
        output_root = dirs.get("output")
        if output_root is None:
            raise BriefError(
                "no_dir",
                "还没有设置输出目录：请先选择工作目录，或在设置中填写输出目录",
                400,
            )
        outline = self._outline(data)
        payload = render_docx(outline)
        filename = f"{data['date']} {BRIEF_TITLE}.docx"
        target = output_root / filename
        try:
            written = fsops.write_bytes_atomic(
                target,
                payload,
                settings,
                f"导出每日收尾简报：{filename}",
                backup_dir=self._backup_dir,
                logger=self.logger(),
            )
        except fsops.PathError as exc:
            raise BriefError("write_failed", str(exc), 400) from exc
        self.execute(
            "INSERT INTO doc_outputs(session_id, title, path, backup, target_role, outline, bytes, created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                None,
                outline["title"],
                written["path"],
                written.get("backup"),
                "output",
                json.dumps(outline, ensure_ascii=False),
                written.get("bytes", 0),
                now_iso(),
            ),
        )
        self.logger()(
            "brief_export",
            summary=f"导出收尾简报：{filename}",
            detail={"path": written["path"], "counts": data["counts"]},
        )
        return {
            "path": written["path"],
            "filename": filename,
            "bytes": written.get("bytes", 0),
            "backup": written.get("backup"),
            "date": data["date"],
            "counts": data["counts"],
            "message": f"已导出简报：{written['path']}",
        }

    def _outline(self, data: dict) -> dict:
        sections = []
        for section in data["sections"]:
            bullets = []
            if section["empty"]:
                bullets.append(section["note"])
            else:
                for item in section["items"]:
                    bullets.append(self._item_line(section["key"], item).lstrip("- "))
            sections.append(
                {
                    "heading": f"{section['title']}（{section['count']}）",
                    "paragraphs": [],
                    "bullets": bullets,
                }
            )
        sections.append(
            {
                "heading": "说明",
                "paragraphs": [data["note"], f"生成时间：{data['generated_at']}"],
                "bullets": [],
            }
        )
        return {"title": data["title"], "sections": sections}
