"""每日收尾简报接口：今日汇总、导出 .docx 与自检。"""

from fastapi import APIRouter, HTTPException

from .. import brief_selftest
from ..brief_service import BriefError, BriefService

router = APIRouter(prefix="/api/brief", tags=["brief"])


def _fail(exc: BriefError):
    raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.get("/today")
def today_brief() -> dict:
    return BriefService().collect()


@router.post("/export")
def export_brief() -> dict:
    try:
        return BriefService().export()
    except BriefError as exc:
        _fail(exc)


@router.post("/selftest")
def run_selftest() -> dict:
    return brief_selftest.run_selftest()
