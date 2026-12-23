from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.db.session import engine, init_db
from app.routers import app_settings, builder, builds, controller, health, hil, qemu, sites


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.ensure_dirs()
    init_db()
    try:
        yield
    finally:
        engine.dispose()


app = FastAPI(
    title="OpenWrt Forge & Fleet Controller",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(app_settings.router)
app.include_router(builder.router)
app.include_router(sites.router)
app.include_router(builds.router)
app.include_router(controller.router)
app.include_router(qemu.router)
app.include_router(hil.router)
