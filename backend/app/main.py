import asyncio
import importlib
import importlib.util
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import search_hooks
from .api import router
from .config import APP_VERSION, ROOT, get_settings
from .db import init_db, now
from .jobs import recover_jobs, worker_loop
from .settings_service import get_llm_config

logger = logging.getLogger("whimnote")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    init_db()
    search_hooks.rebuild_all()
    recover_jobs()
    stop_event = asyncio.Event()
    worker = asyncio.create_task(worker_loop(stop_event))
    extra_tasks: list[asyncio.Task] = []
    # v0.6 提醒调度与同一 worker 共存；模块尚未就绪时跳过（首次启动/旧测试）。
    if importlib.util.find_spec("app.life.reminders") is not None:
        try:
            from .life.reminders import reminder_loop
        except Exception as exc:  # noqa: BLE001 - 启动日志明确记录，不静默隐藏导入错误
            logger.warning("reminder_loop 加载失败：%s", exc)
        else:
            extra_tasks.append(asyncio.create_task(reminder_loop(stop_event)))
    logger.info(
        "WhimNote 启动完成（免登录本机模式；数据库=%s，LLM=%s，mock=%s）",
        settings.database_path,
        "已配置" if settings.llm_configured else "未配置",
        settings.llm_mock,
    )
    try:
        yield
    finally:
        stop_event.set()
        for task in extra_tasks:
            task.cancel()
        for task in [worker, *extra_tasks]:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=3)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                task.cancel()


settings = get_settings()
app = FastAPI(title="WhimNote", version=APP_VERSION, lifespan=lifespan)

if settings.app_env != "production":
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(router)


def _include_feature_routers(target: FastAPI) -> None:
    """v0.6 新路由：文件就绪即挂载；只忽略“模块文件尚不存在”，其它导入错误要暴露。"""
    for module_name in ("api_changes", "api_life", "api_memory", "api_travel", "api_agent", "api_backup"):
        full_name = f"{__package__}.{module_name}"
        if importlib.util.find_spec(full_name) is None:
            continue
        module = importlib.import_module(full_name)
        target.include_router(module.router)


_include_feature_routers(app)


@app.get("/api/health")
async def health() -> dict:
    llm = get_llm_config()
    return {
        "ok": True,
        "version": APP_VERSION,
        "time": now(),
        "llm": {
            "configured": llm.configured,
            "mock": llm.mock,
            "model_fast": llm.model_fast,
            "model_strong": llm.model_strong,
        },
    }


dist_dir = ROOT / "frontend" / "dist"
if dist_dir.exists():
    app.mount("/", StaticFiles(directory=str(dist_dir), html=True), name="web")
else:
    @app.get("/")
    async def index() -> dict:
        return {
            "app": "WhimNote",
            "message": "前端尚未构建：请进入 frontend 执行 npm run build，或用 npm run dev 启动开发服务器（/api 代理到 8000）。",
            "health": "/api/health",
        }