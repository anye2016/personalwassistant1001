"""撤销服务：只允许最近 50 条或 7 天内的文件类写操作（需求 8.2 C-D）。"""

from datetime import datetime, timedelta, timezone

from . import config, fsops, logging_service


class UndoError(ValueError):
    pass


def undo(log_id: int) -> tuple[str, dict]:
    record = logging_service.get_log(log_id)
    if record is None:
        raise UndoError("找不到该条日志")

    if record["kind"] != logging_service.KIND_FILE:
        raise UndoError("模型调用与情报抓取只留痕，不提供撤销")
    if not record["undoable"]:
        raise UndoError("该条记录不支持撤销")

    window = logging_service.list_logs(limit=config.UNDO_WINDOW_COUNT, kind=logging_service.KIND_FILE)
    window_ids = {row["id"] for row in window if row["undoable"] and not row["undone_at"]}
    if log_id not in window_ids:
        raise UndoError(f"超出可撤销范围（仅最近 {config.UNDO_WINDOW_COUNT} 条文件写操作）")

    try:
        at = datetime.fromisoformat(record["at"])
    except ValueError:
        at = None
    if at is not None:
        if at.tzinfo is None:
            at = at.astimezone()
        if datetime.now(timezone.utc) - at.astimezone(timezone.utc) > timedelta(days=config.UNDO_WINDOW_DAYS):
            raise UndoError(f"超出可撤销范围（仅最近 {config.UNDO_WINDOW_DAYS} 天）")

    try:
        message = fsops.undo_log(record)
    except fsops.PathError as exc:
        logging_service.mark_undone(log_id, error=str(exc))
        logging_service.log_op(
            "undo", result="fail", summary=f"撤销失败：{exc}", detail={"log_id": log_id}
        )
        raise UndoError(str(exc)) from exc

    logging_service.mark_undone(log_id)
    logging_service.log_op("undo", summary=message, detail={"log_id": log_id})
    # 归档 / 移动被撤销后，把对应待办状态改回进行中，避免界面仍显示已办结
    try:
        from .todo_service import TodoService

        TodoService().sync_after_undo(record)
    except Exception as exc:  # noqa: BLE001 - 文件已回滚，状态同步失败只留痕
        logging_service.log_op(
            "undo", result="fail", summary=f"撤销后待办状态同步失败：{exc}", detail={"log_id": log_id}
        )
    return message, logging_service.get_log(log_id) or record
