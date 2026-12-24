"""FastAPI 应用入口：仅本机回环访问。"""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import config, db, intel_scheduler, logging_service, scan_service
from .routers import (
    brief,
    chat,
    inbox,
    intel,
    logs,
    meta,
    model,
    overview,
    profile,
    scan,
    search,
    settings,
    templates,
    todos,
    workdir,
)

if config.HOST not in config.LOOPBACK_HOSTS:
    raise SystemExit("安全限制：本服务只允许监听本机回环地址（127.0.0.1 / localhost）")


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    # 上次进程退出时仍在扫描的任务标记为已中断，用户可续跑；不影响其它功能
    scan_service.mark_interrupted()
    # 服务启动时做一次待办与磁盘的一致性检查（需求 Q4 的三个时机之一）
    try:
        from .todo_service import TodoService

        TodoService().check_disk()
    except Exception as exc:  # noqa: BLE001 - 启动检查失败不应阻断服务
        logging_service.log_op(
            "disk_check",
            result="fail",
            summary=f"启动时待办一致性检查失败：{exc}",
            detail={"error": str(exc)},
        )
    # 每日情报：后台线程负责 08:30 触发与当天补跑，不阻塞启动
    intel_scheduler.start()
    yield
    intel_scheduler.stop()


app = FastAPI(
    title=config.APP_NAME,
    version=config.APP_VERSION,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)


@app.middleware("http")
async def loopback_only(request: Request, call_next):
    """拒绝非 localhost 的 Host 头，避免被其它域名指向本机端口后误访问。"""
    host = (request.headers.get("host") or "").lower()
    if host and host not in config.trusted_hosts():
        return JSONResponse({"detail": "仅允许通过 localhost 访问本服务"}, status_code=421)
    return await call_next(request)


app.include_router(meta.router)
app.include_router(settings.router)
app.include_router(workdir.router)
app.include_router(model.router)
app.include_router(scan.router)
app.include_router(profile.router)
app.include_router(chat.router)
app.include_router(todos.router)
app.include_router(intel.router)
app.include_router(logs.router)
app.include_router(overview.router)
app.include_router(search.router)
app.include_router(inbox.router)
app.include_router(templates.router)
app.include_router(brief.router)

class _NoCacheStatic(StaticFiles):
    """本地静态资源禁用强缓存：升级后浏览器不会继续用旧 app.js/styles.css。"""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


app.mount("/static", _NoCacheStatic(directory=str(config.STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(config.STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)
