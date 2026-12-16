import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .api import router
from .config import APP_VERSION, ROOT, get_settings
from .db import init_db, now
from .jobs import recover_jobs, worker_loop
from .settings_service import get_llm_config

logger = logging.getLogger("whimnote")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if not settings.access_token:
        logger.warning("APP_ACCESS_TOKEN 未配置，所有 API 将返回 401")
    init_db()
    recover_jobs()
    stop_event = asyncio.Event()
    worker = asyncio.create_task(worker_loop(stop_event))
    logger.info(
        "WhimNote 启动完成（数据库=%s，LLM=%s，mock=%s）",
        settings.database_path,
        "已配置" if settings.llm_configured else "未配置",
        settings.llm_mock,
    )
    try:
        yield
    finally:
        stop_event.set()
        try:
            await asyncio.wait_for(worker, timeout=5)
        except asyncio.TimeoutError:
            worker.cancel()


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