"""每日情报接口：当日状态、按当前时间重新判定、已读、撤下显示与自检。

v1 不提供按日期回看历史的接口（需求 R14 / 8.3 D-C）。
"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import intel_selftest
from ..intel_service import IntelError, IntelService

router = APIRouter(prefix="/api/intel", tags=["intel"])


class TickBody(BaseModel):
    now: str | None = None


@router.get("/today")
def read_today() -> dict:
    return IntelService().today()


@router.post("/tick")
def tick(body: TickBody | None = None) -> dict:
    body = body or TickBody()
    service = IntelService()
    result = service.tick(body.now, trigger="manual")
    return {"result": result, "today": service.today(body.now)}


@router.post("/seen")
def mark_seen() -> dict:
    return {"marked": IntelService().mark_seen(), "today": IntelService().today()}


@router.post("/items/{item_id}/withdraw")
def withdraw(item_id: int) -> dict:
    try:
        return IntelService().withdraw(item_id)
    except IntelError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.get("/history")
def history() -> dict:
    raise HTTPException(
        status_code=400,
        detail={"code": "no_history", "message": "v1 不提供历史回看：仅展示当日情报，库内数据保留 30 天用于去重与排障"},
    )


@router.post("/selftest")
def run_selftest() -> dict:
    return intel_selftest.run_selftest()
