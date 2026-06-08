"""Punto de entrada FastAPI de PAGOS.

Monta routers, estáticos y, en desarrollo, crea tablas. En producción NO se
crea el esquema desde aquí (regla operativa): se aplica sql/schema_v1.sql.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import crear_tablas
from app.routers import admin, api_config, auth, caja, portal


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Solo en desarrollo; en producción create_all está deshabilitado.
    if settings.allow_create_all:
        crear_tablas()
    yield


app = FastAPI(title="PAGOS", version="0.1.0", lifespan=lifespan)

_static = Path(__file__).parent / "static"
_static.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(_static)), name="static")

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(caja.router)
app.include_router(portal.router)
app.include_router(api_config.router)


@app.get("/salud", include_in_schema=False)
def salud() -> dict:
    return {"estado": "ok", "entorno": settings.app_env}
