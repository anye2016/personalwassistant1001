"""工作目录接入：目录浏览、设置与三处落盘目录初始化。"""

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import config, fsops, settings_store

router = APIRouter(prefix="/api", tags=["workdir"])


class WorkDirIn(BaseModel):
    path: str


def _workdir_status() -> dict:
    s = settings_store.get_settings()
    dirs = fsops.resolve_dirs(s)
    work_dir = (s.get("work_dir") or "").strip()
    base = Path(work_dir) if work_dir else None
    return {
        "work_dir": work_dir,
        "configured": bool(work_dir),
        "exists": bool(base and base.is_dir()),
        "data_dir": str(config.DATA_DIR),
        "dirs": {
            role: {
                "label": fsops.ROLE_LABELS[role],
                "path": str(dirs[role]) if dirs[role] else "",
                "exists": bool(dirs[role]) and dirs[role].is_dir(),
                "is_default": bool(base and dirs[role] and dirs[role] == base / s["dirs"][role]),
            }
            for role in fsops.WRITE_ROLES
        },
    }


def _ensure_write_dirs(settings: dict) -> list[str]:
    created = []
    dirs = fsops.resolve_dirs(settings)
    for role in fsops.WRITE_ROLES:
        target = dirs[role]
        if target is None:
            continue
        _, is_new = fsops.ensure_dir(target, settings, f"初始化{fsops.ROLE_LABELS[role]}")
        if is_new:
            created.append(str(target))
    return created


@router.get("/workdir")
def read_workdir() -> dict:
    return _workdir_status()


@router.post("/workdir")
def set_workdir(body: WorkDirIn) -> dict:
    raw = (body.path or "").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="请填写工作目录路径")
    try:
        path = Path(raw).expanduser().resolve()
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"路径无法解析：{exc}") from exc

    if not path.exists():
        raise HTTPException(status_code=400, detail="该路径不存在，请检查后重试")
    if not path.is_dir():
        raise HTTPException(status_code=400, detail="该路径不是文件夹")
    if not os.access(path, os.R_OK | os.X_OK):
        raise HTTPException(status_code=400, detail="没有读取该文件夹的权限")
    if fsops.is_inside(path, config.DATA_DIR) or path == config.DATA_DIR:
        raise HTTPException(status_code=400, detail="不能把程序自己的数据目录当作工作目录")

    settings_store.set_work_dir(str(path))
    s = settings_store.get_settings()

    try:
        created = _ensure_write_dirs(s)
    except fsops.PathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {"workdir": _workdir_status(), "created": created}


@router.post("/workdir/dirs")
def recreate_dirs() -> dict:
    s = settings_store.get_settings()
    if not (s.get("work_dir") or "").strip():
        raise HTTPException(status_code=400, detail="请先选择工作目录")
    try:
        created = _ensure_write_dirs(s)
    except fsops.PathError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"workdir": _workdir_status(), "created": created}


@router.get("/fs/dirs")
def list_dirs(path: str | None = None) -> dict:
    """目录选择器用：只列子目录，不列文件。"""
    if path:
        try:
            base = Path(path).expanduser().resolve()
        except OSError as exc:
            raise HTTPException(status_code=400, detail=f"路径无法解析：{exc}") from exc
    else:
        base = Path.home()

    if not base.is_dir():
        raise HTTPException(status_code=400, detail="该路径不是可访问的文件夹")
    if not os.access(base, os.R_OK | os.X_OK):
        raise HTTPException(status_code=400, detail="没有读取该文件夹的权限")

    items = []
    try:
        for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
            if entry.name.startswith("."):
                continue
            try:
                if not entry.is_dir():
                    continue
            except OSError:
                continue
            items.append({"name": entry.name, "path": str(entry)})
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail="没有读取该文件夹的权限") from exc

    parent = str(base.parent) if base.parent != base else None
    shortcuts = []
    for label, folder in (("主目录", None), ("桌面", "Desktop"), ("文档", "Documents"), ("下载", "Downloads")):
        candidate = Path.home() if folder is None else Path.home() / folder
        if candidate.is_dir():
            shortcuts.append({"name": label, "path": str(candidate)})
    return {
        "path": str(base),
        "parent": parent,
        "home": str(Path.home()),
        "shortcuts": shortcuts,
        "dirs": items,
    }
