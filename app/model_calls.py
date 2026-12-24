"""模型调用记录：用量、费用、耗时与降级原因（需求 E-7 / N-8 / 8.1 B-E）。"""

import json
from datetime import datetime

from . import db


def record(
    *,
    task: str,
    channel: str,
    provider: str,
    model: str,
    degraded: bool,
    degrade_reasons: list[dict] | None,
    input_tokens: int,
    output_tokens: int,
    cost_cny: float,
    duration_ms: int,
    result: str,
    error_kind: str | None = None,
    error_message: str | None = None,
    session_id: str | None = None,
) -> int:
    return db.execute(
        "INSERT INTO model_calls(at, task, channel, provider, model, degraded, degrade_reasons, "
        "input_tokens, output_tokens, cost_cny, duration_ms, result, error_kind, error_message, session_id) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            db.now_iso(),
            task,
            channel,
            provider,
            model,
            1 if degraded else 0,
            json.dumps(degrade_reasons or [], ensure_ascii=False),
            int(input_tokens or 0),
            int(output_tokens or 0),
            float(cost_cny or 0),
            int(duration_ms or 0),
            result,
            error_kind,
            error_message,
            session_id,
        ),
    )


def _today_prefix() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def list_calls(limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    rows = db.query("SELECT * FROM model_calls ORDER BY id DESC LIMIT ?", (limit,))
    items = []
    for row in rows:
        data = dict(row)
        data["degraded"] = bool(data["degraded"])
        try:
            data["degrade_reasons"] = json.loads(data["degrade_reasons"] or "[]")
        except json.JSONDecodeError:
            data["degrade_reasons"] = []
        items.append(data)
    return items


def today_cost() -> float:
    rows = db.query(
        "SELECT COALESCE(SUM(cost_cny), 0) AS total FROM model_calls WHERE result='ok' AND at LIKE ?",
        (f"{_today_prefix()}%",),
    )
    return round(float(rows[0]["total"] or 0), 6) if rows else 0.0


def today_stats() -> dict:
    rows = db.query(
        "SELECT COUNT(*) AS calls, "
        "SUM(CASE WHEN result='ok' THEN 1 ELSE 0 END) AS ok_calls, "
        "SUM(CASE WHEN result<>'ok' THEN 1 ELSE 0 END) AS failed_calls, "
        "COALESCE(SUM(CASE WHEN result='ok' THEN cost_cny ELSE 0 END), 0) AS cost "
        "FROM model_calls WHERE at LIKE ?",
        (f"{_today_prefix()}%",),
    )
    row = rows[0]
    return {
        "calls": int(row["calls"] or 0),
        "ok": int(row["ok_calls"] or 0),
        "failed": int(row["failed_calls"] or 0),
        "cost_cny": round(float(row["cost"] or 0), 6),
    }
