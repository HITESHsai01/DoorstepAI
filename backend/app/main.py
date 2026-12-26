from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.chat_routes import router as chat_router
from app.api.eval_routes import router as eval_router
from app.api.ops_routes import router as ops_router
from app.api.voice_routes import router as voice_router
from app.config import settings
from app.db import SessionLocal, init_db
from app.services.brands import seed_brand_configs


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        seed_brand_configs(db)
    finally:
        db.close()
    yield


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