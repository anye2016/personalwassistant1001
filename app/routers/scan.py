"""目录扫描与归类接口：开始 / 暂停 / 继续 / 进度 / 结果 / 自检。"""

from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import scan_selftest, scan_service, settings_store
from ..scan_service import ScanError

router = APIRouter(prefix="/api/scan", tags=["scan"])


class StartBody(BaseModel):
    force: bool = False
    use_model: bool | None = None
    batch_size: int | None = None


def _current_job() -> dict | None:
    """只认当前工作目录的任务，避免切换目录后看到旧结果。"""
    work_dir = (settings_store.get_settings().get("work_dir") or "").strip()
    if not work_dir:
        return None
    try:
        canonical = str(Path(work_dir).expanduser().resolve())
    except OSError:
        return None
    return scan_service.job_for_dir(canonical)


def _current_status() -> dict:
    job = _current_job()
    return scan_service.status(job["id"]) if job else scan_service.empty_status()


def _handle(exc: ScanError):
    raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.get("/status")
def read_status() -> dict:
    return _current_status()


@router.post("/start")
def start(body: StartBody | None = None) -> dict:
    body = body or StartBody()
    try:
        return scan_service.start(force=body.force, use_model=body.use_model, batch_size=body.batch_size)
    except ScanError as exc:
        _handle(exc)


@router.post("/pause")
def pause() -> dict:
    job = _current_job()
    if not job:
        raise HTTPException(status_code=400, detail={"code": "no_job", "message": "还没有扫描任务"})
    try:
        return {"job": scan_service.pause(job["id"])}
    except ScanError as exc:
        _handle(exc)


@router.post("/resume")
def resume() -> dict:
    job = _current_job()
    if not job:
        raise HTTPException(status_code=400, detail={"code": "no_job", "message": "还没有扫描任务"})
    try:
        return scan_service.resume(job["id"])
    except ScanError as exc:
        _handle(exc)


@router.get("/summary")
def read_summary() -> dict:
    job = _current_job()
    return scan_service.summary(job["id"]) if job else {
        "job": scan_service.empty_status(),
        "categories": [],
        "unsupported": 0,
        "methods": {},
    }


@router.get("/files")
def read_files(per_category: int = 300, unsupported_limit: int = 500) -> dict:
    job = _current_job()
    if not job:
        return {
            "has_job": False,
            "categories": [],
            "unsupported": {"count": 0, "items": [], "truncated": False},
            "excluded": {"count": 0, "reasons": [], "dirs": 0},
        }
    return scan_service.files(
        job["id"],
        per_category=max(1, min(int(per_category), 1000)),
        unsupported_limit=max(1, min(int(unsupported_limit), 2000)),
    )


@router.post("/selftest")
def run_selftest() -> dict:
    return scan_selftest.run_selftest()
