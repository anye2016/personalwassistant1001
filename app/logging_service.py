"""操作日志：所有写操作与模型调用留痕（需求 G-2 / N-7 / 8.2 C-D）。"""

import json

from . import db

KIND_FILE = "file"
KIND_MODEL = "model"
KIND_INTEL = "intel"


def log_op(
    action: str,
    *,
    kind: str = KIND_FILE,
    result: str = "ok",
    summary: str = "",
    detail: dict | None = None,
    undoable: bool = False,
) -> int:
    return db.execute(
        "INSERT INTO ops_log(at, action, kind, result, summary, detail, undoable) VALUES(?,?,?,?,?,?,?)",
        (
            db.now_iso(),
            action,
            kind,
            result,
            summary,
            json.dumps(detail or {}, ensure_ascii=False),
            1 if undoable else 0,
        ),
    )


def _row_to_dict(row) -> dict:
    data = dict(row)
    try:
        data["detail"] = json.loads(data.get("detail") or "{}")
    except json.JSONDecodeError:
        data["detail"] = {}
    data["undoable"] = bool(data.get("undoable"))
    return data


def list_logs(limit: int = 100, kind: str | None = None) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    if kind:
        rows = db.query("SELECT * FROM ops_log WHERE kind=? ORDER BY id DESC LIMIT ?", (kind, limit))
    else:
        rows = db.query("SELECT * FROM ops_log ORDER BY id DESC LIMIT ?", (limit,))
    return [_row_to_dict(r) for r in rows]


def get_log(log_id: int) -> dict | None:
    rows = db.query("SELECT * FROM ops_log WHERE id=?", (log_id,))
    return _row_to_dict(rows[0]) if rows else None


def mark_undone(log_id: int, error: str | None = None) -> None:
    db.execute(
        "UPDATE ops_log SET undone_at=?, undo_error=? WHERE id=?",
        (db.now_iso() if error is None else None, error, log_id),
    )


def stats() -> dict:
    rows = db.query("SELECT kind, COUNT(*) AS n FROM ops_log GROUP BY kind")
    return {r["kind"]: r["n"] for r in rows}
