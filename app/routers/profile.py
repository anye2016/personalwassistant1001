"""画像与风格接口：查看、版本链、差异预览、保存、回滚、生成与自检。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import profile_selftest
from ..profile_service import ProfileError, ProfileService

router = APIRouter(prefix="/api/profile", tags=["profile"])


class KindBody(BaseModel):
    kind: str


class PreviewBody(BaseModel):
    kind: str
    content: str = ""


class SaveBody(BaseModel):
    kind: str
    content: str = ""
    base_version: int | None = None
    summary: str = ""
    source: str = "manual"


class GenerateBody(BaseModel):
    kind: str = "both"
    acks: dict | None = None


class RollbackBody(BaseModel):
    kind: str
    version: int
    confirm: bool = False


def _fail(exc: ProfileError):
    raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.get("")
def read_profile() -> dict:
    return ProfileService().status()


@router.get("/versions")
def read_versions(kind: str, limit: int = 100) -> dict:
    try:
        return {"kind": kind, "items": ProfileService().versions(kind, limit=limit)}
    except ProfileError as exc:
        _fail(exc)


@router.get("/versions/{kind}/{version}")
def read_version(kind: str, version: int) -> dict:
    try:
        return {"item": ProfileService().get_version(kind, version)}
    except ProfileError as exc:
        _fail(exc)


@router.post("/preview")
def preview(body: PreviewBody) -> dict:
    try:
        return ProfileService().preview(body.kind, body.content)
    except ProfileError as exc:
        _fail(exc)


@router.post("/save")
def save(body: SaveBody) -> dict:
    try:
        return ProfileService().save(
            body.kind,
            body.content,
            base_version=body.base_version,
            summary=body.summary,
            source=body.source if body.source in {"manual", "model", "rule"} else "manual",
        )
    except ProfileError as exc:
        _fail(exc)


@router.post("/generate")
def generate(body: GenerateBody | None = None) -> dict:
    body = body or GenerateBody()
    try:
        return ProfileService().generate(body.kind, acks=body.acks or {})
    except ProfileError as exc:
        _fail(exc)


@router.post("/extract")
def extract(body: KindBody) -> dict:
    try:
        return ProfileService().extract(body.kind)
    except ProfileError as exc:
        _fail(exc)


@router.post("/rollback")
def rollback(body: RollbackBody) -> dict:
    try:
        return ProfileService().rollback(body.kind, body.version, confirm=body.confirm)
    except ProfileError as exc:
        _fail(exc)


@router.post("/selftest")
def run_selftest() -> dict:
    return profile_selftest.run_selftest()
