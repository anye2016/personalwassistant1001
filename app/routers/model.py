"""模型层接口：状态、连通性检测、预估、执行、调用记录与自检。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import model_calls, selftest
from ..db import now_iso
from ..model_service import ConsentRequired, ModelError, ModelService

router = APIRouter(prefix="/api/model", tags=["model"])


class CheckBody(BaseModel):
    channels: list[str] | None = None


class EstimateBody(BaseModel):
    task: str
    input: str = ""
    model_override: str | None = None


class RunBody(BaseModel):
    task: str
    input: str = ""
    messages: list[dict] | None = None
    model_override: str | None = None
    acks: dict | None = None
    session_id: str | None = None


@router.get("/status")
def read_status() -> dict:
    return ModelService().status()


@router.post("/check")
def check_channels(body: CheckBody | None = None) -> dict:
    service = ModelService()
    channels = service.check(body.channels if body else None)
    return {"channels": channels, "at": now_iso()}


@router.post("/estimate")
def estimate(body: EstimateBody) -> dict:
    try:
        return ModelService().preflight(
            task=body.task, text=body.input, model_override=body.model_override
        )
    except ModelError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.post("/run")
def run_model(body: RunBody) -> dict:
    service = ModelService()
    try:
        return service.run(
            task=body.task,
            input=body.input,
            messages=body.messages,
            model_override=body.model_override,
            acks=body.acks or {},
            session_id=body.session_id,
        )
    except ConsentRequired as exc:
        raise HTTPException(status_code=409, detail=exc.payload) from exc
    except ModelError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.get("/calls")
def list_calls(limit: int = 30) -> dict:
    return {"items": model_calls.list_calls(limit=limit), "today": model_calls.today_stats()}


@router.post("/selftest")
def run_selftest() -> dict:
    return selftest.run_selftest()
