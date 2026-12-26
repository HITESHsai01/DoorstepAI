import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.chat_routes import router as chat_router
from app.api.eval_routes import router as eval_router
from app.api.ops_routes import router as ops_router
from app.api.voice_routes import router as voice_router
from app.config import settings
from app.db import SessionLocal, init_db
from app.services.background import background_worker_loop
from app.services.brands import seed_brand_configs


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        seed_brand_configs(db)
    finally:
        db.close()
    bg_task = asyncio.create_task(background_worker_loop())
    try:
        yield
    finally:
        bg_task.cancel()
        await asyncio.gather(bg_task, return_exceptions=True)


app = FastAPI(title="Doorstep AI - NDR Rescue", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(eval_router)
app.include_router(ops_router)
app.include_router(chat_router)
app.include_router(voice_router)


@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "env": settings.app_env,
        "eval_hooks_enabled": settings.enable_eval_hooks,
    }


FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def _mount_frontend(target_app: FastAPI, dist_dir: Path) -> None:
    if not dist_dir.is_dir():
        return

    dist_root = dist_dir.resolve()
    assets_dir = dist_root / "assets"
    if assets_dir.is_dir():
        target_app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")

    @target_app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")

        if full_path:
            candidate = (dist_root / full_path).resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)

        index_file = dist_root / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        raise HTTPException(status_code=404, detail="Frontend bundle not found")


_mount_frontend(app, FRONTEND_DIST)



FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def _mount_frontend(target_app: FastAPI, dist_dir: Path) -> None:
    if not dist_dir.is_dir():
        return

    dist_root = dist_dir.resolve()
    assets_dir = dist_root / "assets"
    if assets_dir.is_dir():
        target_app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")

    @target_app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")

        if full_path:
            candidate = (dist_root / full_path).resolve()
            if candidate.is_relative_to(dist_root) and candidate.is_file():
                return FileResponse(candidate)

        index_file = dist_root / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        raise HTTPException(status_code=404, detail="Frontend bundle not found")


_mount_frontend(app, FRONTEND_DIST)