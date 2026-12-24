"""设置读写。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import settings_store

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SettingsPatch(BaseModel):
    payload: dict


@router.get("")
def read_settings() -> dict:
    return {
        "settings": settings_store.public_settings(),
        "defaults": settings_store.DEFAULTS,
        "route_tasks": settings_store.ROUTE_TASKS,
    }


@router.patch("")
def update_settings(body: SettingsPatch) -> dict:
    try:
        return {"settings": settings_store.patch(body.payload)}
    except settings_store.SettingsError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
