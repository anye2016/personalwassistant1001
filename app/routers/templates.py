"""模板库接口：列表、新增、编辑、删除与自检。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import template_selftest
from ..template_service import TemplateError, TemplateService

router = APIRouter(prefix="/api/templates", tags=["templates"])


class CreateBody(BaseModel):
    name: str = ""
    prompt: str = ""
    category: str = ""
    summary: str = ""


class UpdateBody(BaseModel):
    name: str | None = None
    prompt: str | None = None
    category: str | None = None
    summary: str | None = None


def _fail(exc: TemplateError):
    raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.get("")
def list_templates() -> dict:
    return TemplateService().list()


@router.post("")
def create_template(body: CreateBody) -> dict:
    try:
        return TemplateService().create(body.name, body.prompt, category=body.category, summary=body.summary)
    except TemplateError as exc:
        _fail(exc)


@router.patch("/{template_id}")
def update_template(template_id: int, body: UpdateBody) -> dict:
    try:
        return TemplateService().update(
            template_id,
            name=body.name,
            prompt=body.prompt,
            category=body.category,
            summary=body.summary,
        )
    except TemplateError as exc:
        _fail(exc)


@router.delete("/{template_id}")
def delete_template(template_id: int) -> dict:
    try:
        return TemplateService().remove(template_id)
    except TemplateError as exc:
        _fail(exc)


@router.post("/selftest")
def run_selftest() -> dict:
    return template_selftest.run_selftest()
