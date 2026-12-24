"""服务状态与里程碑信息。"""

from pathlib import Path

from fastapi import APIRouter

from .. import config, fsops, logging_service, milestones, settings_store

router = APIRouter(prefix="/api", tags=["meta"])


@router.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "milestone": config.CURRENT_MILESTONE,
    }


@router.get("/milestones")
def milestone_list() -> dict:
    return {"items": milestones.MILESTONES, "current": config.CURRENT_MILESTONE}


@router.get("/status")
def status() -> dict:
    s = settings_store.get_settings()
    dirs = fsops.resolve_dirs(s)
    work_dir = s.get("work_dir") or ""
    return {
        "app": config.APP_NAME,
        "version": config.APP_VERSION,
        "milestone": config.CURRENT_MILESTONE,
        "host": config.HOST,
        "port": config.PORT,
        "url": f"http://localhost:{config.PORT}",
        "data_dir": str(config.DATA_DIR),
        "network_enabled": bool(s["network"]["enabled"]),
        "context_injection": bool(s["context_injection"]),
        "work_dir": {
            "path": work_dir,
            "configured": bool(work_dir),
            "exists": bool(work_dir) and Path(work_dir).is_dir(),
        },
        "dirs": {
            role: {
                "label": fsops.ROLE_LABELS[role],
                "path": str(dirs[role]) if dirs[role] else "",
                "exists": bool(dirs[role]) and dirs[role].is_dir(),
            }
            for role in fsops.WRITE_ROLES
        },
        "log_stats": logging_service.stats(),
    }
