"""对话接口：状态、会话、发送、中止、导出 .docx、打开位置与自检。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import chat_selftest
from ..chat_service import ChatError, ChatService, request_cancel

router = APIRouter(prefix="/api/chat", tags=["chat"])


class SessionBody(BaseModel):
    title: str = ""


class SendBody(BaseModel):
    content: str = ""
    client_msg_id: str | None = None
    model_override: str | None = None
    acks: dict | None = None


class DocxBody(BaseModel):
    session_id: str
    target: str = "output"
    title: str = ""
    filename: str = ""
    message_id: int | None = None


class RevealBody(BaseModel):
    path: str
    dry_run: bool = False


def _fail(exc: ChatError):
    raise HTTPException(status_code=exc.status, detail=exc.to_dict()) from exc


@router.get("/status")
def read_status() -> dict:
    return ChatService().status()


@router.get("/sessions")
def list_sessions(limit: int = 60) -> dict:
    return {"items": ChatService().list_sessions(limit=limit)}


@router.post("/sessions")
def create_session(body: SessionBody | None = None) -> dict:
    body = body or SessionBody()
    return {"session": ChatService().create_session(body.title)}


@router.get("/sessions/{session_id}")
def read_session(session_id: str) -> dict:
    try:
        return ChatService().get_session(session_id)
    except ChatError as exc:
        _fail(exc)


@router.post("/sessions/{session_id}/messages")
def send_message(session_id: str, body: SendBody) -> dict:
    try:
        return ChatService().send(
            session_id,
            body.content,
            client_msg_id=body.client_msg_id,
            model_override=body.model_override,
            acks=body.acks or {},
        )
    except ChatError as exc:
        _fail(exc)


@router.post("/sessions/{session_id}/cancel")
def cancel(session_id: str) -> dict:
    request_cancel(session_id)
    return {"cancelled": True, "session_id": session_id}


@router.post("/docx")
def create_docx(body: DocxBody) -> dict:
    try:
        return ChatService().create_docx(
            body.session_id,
            target=body.target,
            title=body.title,
            filename=body.filename,
            message_id=body.message_id,
        )
    except ChatError as exc:
        _fail(exc)


@router.post("/reveal")
def reveal(body: RevealBody) -> dict:
    try:
        return ChatService().reveal(body.path, dry_run=body.dry_run)
    except ChatError as exc:
        _fail(exc)


@router.post("/selftest")
def run_selftest() -> dict:
    return chat_selftest.run_selftest()
