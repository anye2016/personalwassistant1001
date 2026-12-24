"""操作日志查询与撤销。"""

from fastapi import APIRouter, HTTPException

from .. import logging_service, undo

router = APIRouter(prefix="/api/logs", tags=["logs"])


@router.get("")
def list_logs(limit: int = 100, kind: str | None = None) -> dict:
    if kind and kind not in {logging_service.KIND_FILE, logging_service.KIND_MODEL, logging_service.KIND_INTEL}:
        raise HTTPException(status_code=400, detail="未知的日志类型")
    return {
        "items": logging_service.list_logs(limit=limit, kind=kind),
        "stats": logging_service.stats(),
        "undo_window": {"count": 50, "days": 7},
    }


@router.post("/{log_id}/undo")
def undo_log(log_id: int) -> dict:
    try:
        message, record = undo.undo(log_id)
    except undo.UndoError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"message": message, "record": record}
