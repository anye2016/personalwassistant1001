"""待办闭环（M6）：建夹、产出文档入袋、列表与磁盘一致性、手动办结归档。

对应需求说明 v0.4：C-1 ~ C-5、8.2 C-A ~ C-D、N-5 / N-6 / N-7、D1、R16、Q4。

边界：
- 待办文件夹只建在待办目录下，归档只移到「已完成」目录，均复用 fsops 的写入白名单；
- 状态只有进行中 / 已办结，disk_state（已落盘 / 未落盘）是独立字段；
- 办结只能由用户显式二次确认触发，系统不自动置为已办结；
- 建夹失败时先有数据记录、再标记未落盘，不丢数据。
"""

import json
import os
import re
import shutil
from datetime import date
from pathlib import Path

from . import fsops, settings_store
from .chat_service import ChatError, ChatService, DbStore
from .db import now_iso

ILLEGAL_CHARS = '\\/:*?"<>|'
ILLEGAL_RE = re.compile(r'[\\/:*?"<>|]')
NAME_MAX_CHARS = 60

STATUS_ACTIVE = "active"
STATUS_DONE = "done"
STATUS_LABELS = {STATUS_ACTIVE: "进行中", STATUS_DONE: "已办结"}
DISK_ON = "on_disk"
DISK_MISSING = "missing"
DISK_LABELS = {DISK_ON: "已落盘", DISK_MISSING: "未落盘"}
LIST_STATUS = {"active", "done", "all"}
LIST_DUE = {"all", "today", "overdue"}
DUE_LABELS = {"today": "今天到期", "overdue": "已逾期", "upcoming": "未到期", "none": ""}


class TodoError(Exception):
    def __init__(self, code: str, message: str, status: int = 400, *, details=None):
        self.code = code
        self.message = message
        self.status = status
        self.details = details or []
        super().__init__(message)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "details": self.details}


def sanitize_name(raw: str) -> tuple[str, bool]:
    """清洗待办名称：非法字符替换为 _，超长截断（需求 R4 / 8.2 C-A）。

    返回 (清洗后的名称, 是否发生截断)。
    """
    text = " ".join(str(raw or "").split())
    text = ILLEGAL_RE.sub("_", text)
    text = "".join("_" if ord(ch) < 32 else ch for ch in text).strip(" .")
    if not text:
        raise TodoError("empty_name", "请填写待办名称", 400)
    truncated = len(text) > NAME_MAX_CHARS
    if truncated:
        text = text[:NAME_MAX_CHARS].strip(" .")
    if not text:
        raise TodoError("empty_name", "待办名称去掉非法字符后为空，请换一个名称", 400)
    return text, truncated


def _loads(raw, default):
    try:
        value = json.loads(raw) if raw else default
    except (TypeError, json.JSONDecodeError):
        return default
    return value if isinstance(value, type(default)) else default


def parse_due_date(raw) -> str | None:
    """截止日期只接受 YYYY-MM-DD；空值表示不设置提醒。"""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise TodoError("bad_due", "截止日期格式应为 YYYY-MM-DD，例如 2026-12-31", 400) from exc


def due_state(due: str | None, today: str) -> str:
    """根据截止日期与今天算出提醒状态：overdue / today / upcoming / none。"""
    if not due:
        return "none"
    if due < today:
        return "overdue"
    if due == today:
        return "today"
    return "upcoming"


def _folder_files(path: Path | None) -> list[str]:
    if path is None or not path.is_dir():
        return []
    result = []
    for item in sorted(path.rglob("*")):
        if item.is_file():
            result.append(item.relative_to(path).as_posix())
    return result


class TodoService:
    def __init__(
        self,
        store=None,
        *,
        settings: dict | None = None,
        logger=None,
        backup_dir: Path | None = None,
        chat_factory=None,
        today: str | None = None,
    ):
        self._store = store
        self._settings = settings
        self._logger = logger
        self._backup_dir = backup_dir
        self._chat_factory = chat_factory
        self._today = today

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

    def chat(self) -> ChatService:
        if self._chat_factory is not None:
            return self._chat_factory()
        return ChatService(settings=self.settings(), logger=self.logger(), backup_dir=self._backup_dir)

    def today(self) -> str:
        return self._today or date.today().isoformat()

    def dirs(self) -> dict[str, Path | None]:
        return fsops.resolve_dirs(self.settings())

    # ---------- 状态 ----------

    def status(self) -> dict:
        dirs = self.dirs()
        counts = self.counts()
        last = self.store().query("SELECT MAX(last_checked_at) AS at FROM todos")
        return {
            "dirs": {
                role: {
                    "label": fsops.ROLE_LABELS[role],
                    "path": str(dirs[role]) if dirs.get(role) else "",
                    "exists": bool(dirs.get(role)) and dirs[role].is_dir(),
                }
                for role in ("todo", "output", "completed")
            },
            "counts": counts,
            "labels": {"status": STATUS_LABELS, "disk_state": DISK_LABELS},
            "can_create": bool(dirs.get("todo")),
            "name_max_chars": NAME_MAX_CHARS,
            "illegal_chars": ILLEGAL_CHARS,
            "last_checked_at": (last[0]["at"] if last else None),
            "undo_window": {"count": 50, "days": 7},
            "at": now_iso(),
        }

    def counts(self) -> dict:
        rows = self.store().query("SELECT status, COUNT(*) AS n FROM todos GROUP BY status")
        by_status = {row["status"]: int(row["n"]) for row in rows}
        missing = self.store().query("SELECT COUNT(*) AS n FROM todos WHERE disk_state='missing'")
        total = sum(by_status.values())
        return {
            "total": total,
            STATUS_ACTIVE: by_status.get(STATUS_ACTIVE, 0),
            STATUS_DONE: by_status.get(STATUS_DONE, 0),
            "missing": int(missing[0]["n"]) if missing else 0,
        }

    # ---------- 建待办 ----------

    def create(
        self,
        name: str,
        *,
        session_id: str | None = None,
        attach_doc: bool = False,
        message_id: int | None = None,
        title: str = "",
        filename: str = "",
        due_date: str | None = None,
    ) -> dict:
        safe_name, truncated = sanitize_name(name)
        due = parse_due_date(due_date)
        created_date = self.today()
        folder_name = f"{created_date} {safe_name}"
        settings = self.settings()
        dirs = self.dirs()
        todo_root = dirs.get("todo")
        target: Path | None = None
        warnings: list[str] = []
        if todo_root is not None:
            try:
                target = fsops.safe_child(todo_root, folder_name)
            except fsops.PathError as exc:
                raise TodoError("bad_name", str(exc), 400) from exc
        else:
            warnings.append("尚未设置工作目录 / 待办目录：待办已记录，但当前标记为「未落盘」。")

        existing = self._find_active(folder_name)
        merged = existing is not None
        if merged and existing.get("dir_path") and Path(existing["dir_path"]).is_dir():
            # 同名待办复用既有目录，避免因设置变动把同一事情拆成两处
            target = Path(existing["dir_path"])
        now = now_iso()
        if merged:
            todo_id = existing["id"]
            self.store().execute(
                "UPDATE todos SET merged=merged+1, updated_at=?, "
                "session_id=CASE WHEN session_id='' THEN ? ELSE session_id END WHERE id=?",
                (now, session_id or "", todo_id),
            )
            todo_id = int(todo_id)
        else:
            # 先落数据，再尝试建目录：建夹失败也不会丢待办
            todo_id = self.store().execute(
                "INSERT INTO todos(name, folder_name, created_date, status, disk_state, dir_path, "
                "archived_path, session_id, doc_paths, note, merged, created_at, done_at, updated_at, "
                "last_checked_at, due_date) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    safe_name,
                    folder_name,
                    created_date,
                    STATUS_ACTIVE,
                    DISK_MISSING,
                    str(target) if target else "",
                    None,
                    session_id or "",
                    "[]",
                    "",
                    0,
                    now,
                    None,
                    now,
                    None,
                    due,
                ),
            )

        disk_state = DISK_MISSING
        if target is not None:
            try:
                fsops.ensure_dir(
                    target, settings, f"新建待办文件夹：{folder_name}", logger=self.logger()
                )
                disk_state = DISK_ON
            except fsops.PathError as exc:
                warnings.append(f"待办文件夹创建失败：{exc}")
                disk_state = DISK_MISSING
        self.store().execute(
            "UPDATE todos SET disk_state=?, dir_path=?, updated_at=?, last_checked_at=? WHERE id=?",
            (disk_state, str(target) if target else "", now_iso(), now_iso(), todo_id),
        )

        document = None
        doc_error = None
        if attach_doc:
            if not session_id:
                doc_error = "没有可关联的会话，本次未生成产出文档"
            elif disk_state != DISK_ON:
                doc_error = "待办文件夹未落盘，本次未能写入产出文档"
            else:
                try:
                    document = self.attach_document(
                        todo_id,
                        session_id=session_id,
                        message_id=message_id,
                        title=title or safe_name,
                        filename=filename,
                    )
                except TodoError as exc:
                    doc_error = exc.message
            if doc_error:
                warnings.append(doc_error)

        todo = self.get(todo_id)
        if merged:
            message = f"已归并到既有待办：{folder_name}"
        elif disk_state == DISK_ON:
            message = f"已新建待办文件夹：{folder_name}"
        else:
            message = f"待办已记录，但文件夹未落盘：{folder_name}"
        return {
            "todo": todo,
            "created": not merged,
            "merged": merged,
            "name": safe_name,
            "folder_name": folder_name,
            "truncated": truncated,
            "message": message,
            "warnings": warnings,
            "document": document,
            "doc_error": doc_error,
        }

    def _find_active(self, folder_name: str) -> dict | None:
        rows = self.store().query(
            "SELECT * FROM todos WHERE folder_name=? AND status=? ORDER BY id DESC LIMIT 1",
            (folder_name, STATUS_ACTIVE),
        )
        return dict(rows[0]) if rows else None

    # ---------- 产出文档 ----------

    def attach_document(
        self,
        todo_id: int,
        *,
        session_id: str,
        message_id: int | None = None,
        title: str = "",
        filename: str = "",
    ) -> dict:
        todo = self.get(todo_id)
        if todo["status"] != STATUS_ACTIVE:
            raise TodoError("done", "已办结的待办不能再写入文档", 400)
        if not session_id:
            raise TodoError("no_session", "没有关联会话，无法生成产出文档", 400)
        if todo["disk_state"] != DISK_ON:
            self._ensure_folder(todo)
            todo = self.get(todo_id)
            if todo["disk_state"] != DISK_ON:
                raise TodoError("missing", "待办文件夹未落盘：请检查待办目录的权限或设置后重试", 400)
        try:
            result = self.chat().create_docx(
                session_id,
                target="todo",
                subdir=todo["folder_name"],
                title=title or todo["name"],
                message_id=message_id,
                filename=filename,
            )
        except ChatError as exc:
            raise TodoError(exc.code, exc.message, exc.status) from exc

        docs = list(todo.get("doc_paths") or [])
        docs.append(
            {
                "path": result["path"],
                "title": result.get("title", ""),
                "at": now_iso(),
                "session_id": session_id,
            }
        )
        self.store().execute(
            "UPDATE todos SET doc_paths=?, updated_at=? WHERE id=?",
            (json.dumps(docs, ensure_ascii=False), now_iso(), todo_id),
        )
        return result

    def _ensure_folder(self, todo: dict) -> str:
        raw = todo.get("dir_path") or ""
        if not raw:
            return DISK_MISSING
        target = Path(raw)
        try:
            fsops.ensure_dir(
                target,
                self.settings(),
                f"补建待办文件夹：{todo.get('folder_name') or todo.get('name')}",
                logger=self.logger(),
            )
            state = DISK_ON if target.is_dir() else DISK_MISSING
        except fsops.PathError:
            state = DISK_MISSING
        self.store().execute(
            "UPDATE todos SET disk_state=?, last_checked_at=?, updated_at=? WHERE id=?",
            (state, now_iso(), now_iso(), todo["id"]),
        )
        return state

    # ---------- 列表与磁盘一致性 ----------

    def check_disk(self, todo_id: int | None = None) -> dict:
        if todo_id is None:
            rows = [dict(row) for row in self.store().query("SELECT * FROM todos")]
        else:
            rows = [self.get(todo_id)]
        changed = []
        missing = 0
        now = now_iso()
        for row in rows:
            raw = row.get("archived_path") if row.get("status") == STATUS_DONE else row.get("dir_path")
            path = Path(raw) if raw else None
            exists = bool(path and path.is_dir())
            state = DISK_ON if exists else DISK_MISSING
            if state == DISK_MISSING:
                missing += 1
            if state != row.get("disk_state"):
                changed.append(
                    {
                        "id": row["id"],
                        "name": row["name"],
                        "from": row.get("disk_state"),
                        "to": state,
                        "path": str(path) if path else "",
                    }
                )
            self.store().execute(
                "UPDATE todos SET disk_state=?, last_checked_at=? WHERE id=?",
                (state, now, row["id"]),
            )
        return {"checked": len(rows), "missing": missing, "changed": changed, "at": now}

    def list(self, status: str | None = None, *, check: bool = False, due: str | None = None) -> dict:
        key = (status or "all").strip() or "all"
        if key not in LIST_STATUS:
            raise TodoError("bad_status", "状态筛选只能是 all / active / done", 400)
        due_key = (due or "all").strip() or "all"
        if due_key not in LIST_DUE:
            raise TodoError("bad_due", "提醒筛选只能是 all / today / overdue", 400)
        if check:
            self.check_disk()
        if key == "all":
            rows = self.store().query(
                "SELECT * FROM todos ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, "
                "created_date DESC, id DESC"
            )
        else:
            rows = self.store().query(
                "SELECT * FROM todos WHERE status=? ORDER BY created_date DESC, id DESC", (key,)
            )
        items = [self._row_dict(row) for row in rows]
        if due_key != "all":
            items = [item for item in items if item["due_state"] == due_key]
        return {
            "items": items,
            "counts": self.counts(),
            "filter": key,
            "due_filter": due_key,
            "reminders": self._reminders_from(items if due_key == "all" else None),
            "checked_at": now_iso(),
            "budget": {"undo_window": {"count": 50, "days": 7}},
        }

    def _reminders_from(self, items=None) -> dict:
        if items is None:
            rows = self.store().query("SELECT * FROM todos WHERE status=?", (STATUS_ACTIVE,))
            items = [self._row_dict(row) for row in rows]
        active = [item for item in items if item["status"] == STATUS_ACTIVE]
        today_items = [item for item in active if item["due_state"] == "today"]
        overdue_items = [item for item in active if item["due_state"] == "overdue"]
        brief = lambda item: {  # noqa: E731 - 只为裁剪提醒列表字段
            "id": item["id"],
            "name": item["name"],
            "due_date": item["due_date"],
            "due_state": item["due_state"],
        }
        return {
            "today": [brief(item) for item in today_items],
            "overdue": [brief(item) for item in overdue_items],
            "counts": {"today": len(today_items), "overdue": len(overdue_items)},
        }

    def reminders(self) -> dict:
        return self._reminders_from()

    def get(self, todo_id: int) -> dict:
        rows = self.store().query("SELECT * FROM todos WHERE id=?", (int(todo_id),))
        if not rows:
            raise TodoError("not_found", "待办不存在，可能已被删除", 404)
        return self._row_dict(rows[0])

    def _row_dict(self, row) -> dict:
        data = dict(row)
        data["doc_paths"] = _loads(data.get("doc_paths"), [])
        data["merged"] = int(data.get("merged") or 0)
        data["status_label"] = STATUS_LABELS.get(data.get("status"), data.get("status"))
        data["disk_label"] = DISK_LABELS.get(data.get("disk_state"), data.get("disk_state"))
        current = data.get("archived_path") if data.get("status") == STATUS_DONE else data.get("dir_path")
        data["current_path"] = current or ""
        data["doc_count"] = len(data["doc_paths"])
        due = (data.get("due_date") or "").strip() or None
        data["due_date"] = due
        state = due_state(due, self.today()) if data["status"] == STATUS_ACTIVE else "none"
        data["due_state"] = state
        data["due_label"] = DUE_LABELS.get(state, "")
        return data

    def set_due(self, todo_id: int, due_date: str | None) -> dict:
        """设置或清空截止日期；只影响提醒，不改变待办状态。"""
        todo = self.get(todo_id)
        due = parse_due_date(due_date)
        self.store().execute(
            "UPDATE todos SET due_date=?, updated_at=? WHERE id=?",
            (due, now_iso(), todo["id"]),
        )
        return self.get(todo_id)

    # ---------- 办结与归档 ----------

    def complete(self, todo_id: int, *, confirm: bool = False) -> dict:
        todo = self.get(todo_id)
        if todo["status"] == STATUS_DONE:
            raise TodoError("already_done", "该待办已办结，无需重复操作", 400)
        settings = self.settings()
        dirs = self.dirs()
        completed_root = dirs.get("completed")
        if completed_root is None:
            raise TodoError("no_dir", "还没有设置「已完成」归档目录：请先选择工作目录，或在设置中填写", 400)

        src = Path(todo["dir_path"]) if todo.get("dir_path") else None
        if src is None or not src.is_dir():
            self.check_disk(todo_id)
            raise TodoError(
                "missing",
                "待办文件夹已不存在（disk_state=未落盘），无法归档；请先在磁盘上恢复该文件夹",
                400,
            )

        desired = completed_root / todo["folder_name"]
        target = self._archive_target(completed_root, todo["folder_name"])
        files = _folder_files(src)
        preview = {
            "from": str(src),
            "to": str(target),
            "file_count": len(files),
            "files": files[:50],
            "archive_dir": str(completed_root),
            "archive_exists": completed_root.is_dir(),
            "conflict": target != desired,
            "todo": todo,
        }
        if not confirm:
            return {
                "confirm": False,
                "preview": preview,
                "message": f"将把整个文件夹移动到「已完成」：{target}（{len(files)} 个文件），请再次确认",
            }

        created_archive_dir = False
        try:
            _, created_archive_dir = fsops.ensure_dir(
                completed_root, settings, "创建「已完成」归档目录", logger=self.logger()
            )
        except fsops.PathError as exc:
            raise TodoError("archive_failed", f"归档目录创建失败，待办仍保持「进行中」：{exc}", 400) from exc

        try:
            fsops.move_path(
                src,
                target,
                settings,
                f"办结归档：{todo['folder_name']}",
                action="archive",
                extra={"todo_id": int(todo_id), "todo_name": todo["name"]},
                logger=self.logger(),
            )
        except fsops.PathError as exc:
            self._cleanup_partial(target, src)
            self.check_disk(todo_id)
            raise TodoError("archive_failed", f"归档失败，待办仍保持「进行中」：{exc}", 400) from exc

        done_at = now_iso()
        docs = []
        for item in todo.get("doc_paths") or []:
            path = str(item.get("path") or "")
            if path and (path == str(src) or path.startswith(str(src) + os.sep)):
                relative = os.path.relpath(path, str(src))
                item = {**item, "path": str(target / relative), "moved_with_folder": True}
            docs.append(item)
        self.store().execute(
            "UPDATE todos SET status=?, disk_state=?, archived_path=?, done_at=?, updated_at=?, "
            "last_checked_at=?, doc_paths=? WHERE id=?",
            (
                STATUS_DONE,
                DISK_ON,
                str(target),
                done_at,
                done_at,
                done_at,
                json.dumps(docs, ensure_ascii=False),
                int(todo_id),
            ),
        )
        return {
            "confirm": True,
            "preview": preview,
            "todo": self.get(todo_id),
            "archive_created": created_archive_dir,
            "done_at": done_at,
            "message": f"已办结并归档到：{target}",
        }

    def _archive_target(self, root: Path, folder_name: str) -> Path:
        candidate = Path(root) / folder_name
        counter = 2
        while candidate.exists():
            candidate = Path(root) / f"{folder_name}({counter})"
            counter += 1
        return candidate

    def _cleanup_partial(self, target: Path, source: Path) -> None:
        """移动失败时清理已产生的半成品目标，原位置保持不动。"""
        if not target.exists() or not source.exists():
            return
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        except OSError:
            pass

    # ---------- 打开位置与撤销联动 ----------

    def reveal(self, todo_id: int, *, dry_run: bool = False) -> dict:
        todo = self.get(todo_id)
        raw = todo.get("archived_path") if todo["status"] == STATUS_DONE else todo.get("dir_path")
        if not raw:
            raise TodoError("no_dir", "该待办还没有落盘目录", 400)
        target = Path(raw)
        try:
            fsops.assert_writable(target, self.settings(), allow_root=True)
        except fsops.PathError as exc:
            raise TodoError("out_of_scope", str(exc), 400) from exc
        if not target.is_dir():
            raise TodoError("not_found", "目录不存在，可能已被移动或删除", 404)
        return fsops.open_folder(target, dry_run=dry_run)

    def sync_after_undo(self, record: dict) -> None:
        """撤销文件类操作后同步待办数据，避免界面与磁盘不一致。"""
        detail = record.get("detail") or {}
        action = record.get("action")

        if action == "dir_create":
            path = str(detail.get("path") or "")
            if path:
                self.store().execute(
                    "UPDATE todos SET disk_state=?, updated_at=?, last_checked_at=? "
                    "WHERE status=? AND dir_path=?",
                    (DISK_MISSING, now_iso(), now_iso(), STATUS_ACTIVE, path),
                )
            return

        if action == "file_write":
            path = str(detail.get("path") or "")
            if not path:
                return
            for row in self.store().query("SELECT * FROM todos"):
                docs = _loads(row.get("doc_paths"), [])
                kept = [item for item in docs if str(item.get("path") or "") != path]
                if len(kept) != len(docs):
                    self.store().execute(
                        "UPDATE todos SET doc_paths=?, updated_at=? WHERE id=?",
                        (json.dumps(kept, ensure_ascii=False), now_iso(), row["id"]),
                    )
            return

        todo_id = detail.get("todo_id")
        if not todo_id or action not in ("move", "archive"):
            return
        rows = self.store().query("SELECT * FROM todos WHERE id=?", (int(todo_id),))
        if not rows:
            return
        row = rows[0]
        docs = _loads(row.get("doc_paths"), [])
        src = str(detail.get("src") or "")
        dst = str(detail.get("dst") or "")
        if src and dst:
            moved = []
            for item in docs:
                path = str(item.get("path") or "")
                if path and path.startswith(dst + os.sep):
                    item = {**item, "path": os.path.join(src, os.path.relpath(path, dst))}
                moved.append(item)
            docs = moved
        self.store().execute(
            "UPDATE todos SET status=?, archived_path=?, done_at=?, disk_state=?, doc_paths=?, "
            "updated_at=?, last_checked_at=? WHERE id=?",
            (
                STATUS_ACTIVE,
                None,
                None,
                DISK_ON,
                json.dumps(docs, ensure_ascii=False),
                now_iso(),
                now_iso(),
                int(todo_id),
            ),
        )
