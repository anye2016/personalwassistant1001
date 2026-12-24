"""待办接口：状态、列表、建待办、产出文档入袋、办结归档、打开位置与自检。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import reminder_selftest, todo_selftest
from ..todo_service import TodoError, TodoService

router = APIRouter(prefix="/api/todos", tags=["todos"])


class CreateBody(BaseModel):
    name: str = ""
    session_id: str | None = None
    message_id: int | None = None
    attach_doc: bool = True
    title: str = ""
    filename: str = ""
    due_date: str | None = None


class DueBody(BaseModel):
    due_date: str | None = None


class DocumentBody(BaseModel):
    session_id: str
    message_id: int | None = None
    title: str = ""
    filename: str = ""


class CompleteBody(BaseModel):
    confirm: bool = False


class RevealBody(BaseModel):
    dry_run: bool = False


def _fail(exc: TodoError):
    raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.get("/status")
def read_status() -> dict:
    return TodoService().status()


@router.get("")
def list_todos(status: str | None = None, check: int = 1, due: str | None = None) -> dict:
    try:
        return TodoService().list(status, check=bool(check), due=due)
    except TodoError as exc:
        _fail(exc)


@router.post("")
def create_todo(body: CreateBody) -> dict:
    try:
        return TodoService().create(
            body.name,
            session_id=body.session_id,
            attach_doc=body.attach_doc,
            message_id=body.message_id,
            title=body.title,
            filename=body.filename,
            due_date=body.due_date,
        )
    except TodoError as exc:
        _fail(exc)


@router.post("/check")
def check_disk() -> dict:
    return TodoService().check_disk()


@router.get("/{todo_id}")
def read_todo(todo_id: int) -> dict:
    try:
        return {"todo": TodoService().get(todo_id)}
    except TodoError as exc:
        _fail(exc)


@router.post("/{todo_id}/documents")
def attach_document(todo_id: int, body: DocumentBody) -> dict:
    try:
        return TodoService().attach_document(
            todo_id,
            session_id=body.session_id,
            message_id=body.message_id,
            title=body.title,
            filename=body.filename,
        )
    except TodoError as exc:
        _fail(exc)


@router.post("/{todo_id}/complete")
def complete_todo(todo_id: int, body: CompleteBody | None = None) -> dict:
    body = body or CompleteBody()
    try:
        return TodoService().complete(todo_id, confirm=body.confirm)
    except TodoError as exc:
        _fail(exc)


@router.post("/{todo_id}/reveal")
def reveal_todo(todo_id: int, body: RevealBody | None = None) -> dict:
    body = body or RevealBody()
    try:
        return TodoService().reveal(todo_id, dry_run=body.dry_run)
    except TodoError as exc:
        _fail(exc)


@router.post("/selftest")
def run_selftest() -> dict:
    return todo_selftest.run_selftest()


@router.post("/reminders/selftest")
def run_reminder_selftest() -> dict:
    return reminder_selftest.run_selftest()


@router.patch("/{todo_id}")
def update_todo(todo_id: int, body: DueBody) -> dict:
    try:
        return {"todo": TodoService().set_due(todo_id, body.due_date)}
    except TodoError as exc:
        _fail(exc)
