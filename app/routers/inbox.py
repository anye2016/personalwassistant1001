"""收集箱接口：列表、新增、删除、转待办、带入对话与自检。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import inbox_selftest
from ..inbox_service import InboxError, InboxService
from ..todo_service import TodoError

router = APIRouter(prefix="/api/inbox", tags=["inbox"])


class AddBody(BaseModel):
    content: str = ""
    kind: str = ""


class ToTodoBody(BaseModel):
    name: str = ""
    due_date: str | None = None


def _fail(exc):
    if isinstance(exc, (InboxError, TodoError)):
        raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc
    raise exc


@router.get("")
def list_inbox(limit: int = 200) -> dict:
    return InboxService().list(limit=limit)


@router.post("")
def add_inbox(body: AddBody) -> dict:
    try:
        return InboxService().add(body.content, body.kind)
    except InboxError as exc:
        _fail(exc)


@router.delete("/{item_id}")
def delete_inbox(item_id: int) -> dict:
    try:
        return InboxService().remove(item_id)
    except InboxError as exc:
        _fail(exc)


@router.post("/{item_id}/to-todo")
def to_todo(item_id: int, body: ToTodoBody | None = None) -> dict:
    body = body or ToTodoBody()
    try:
        return InboxService().to_todo(item_id, name=body.name, due_date=body.due_date)
    except (InboxError, TodoError) as exc:
        _fail(exc)


@router.post("/{item_id}/to-chat")
def to_chat(item_id: int) -> dict:
    try:
        return InboxService().to_chat(item_id)
    except InboxError as exc:
        _fail(exc)


@router.post("/selftest")
def run_selftest() -> dict:
    return inbox_selftest.run_selftest()
