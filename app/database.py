"""Motor SQLAlchemy, sesión y Base declarativa.

Soporta SQLite (desarrollo / tests en memoria) y PostgreSQL (Railway).
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings


class Base(DeclarativeBase):
    """Base declarativa común a todos los modelos."""


def _engine_kwargs(url: str) -> dict:
    # SQLite necesita check_same_thread=False para servir múltiples requests.
    if url.startswith("sqlite"):
        return {"connect_args": {"check_same_thread": False}}
    # PostgreSQL: pool con pre-ping para conexiones de Railway.
    return {"pool_pre_ping": True}


engine = create_engine(settings.database_url, **_engine_kwargs(settings.database_url))

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Iterator[Session]:
    """Dependencia FastAPI: una sesión por request, siempre cerrada."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def crear_tablas() -> None:
    """create_all — solo permitido fuera de producción (regla operativa).

    Desde el primer cliente real: SQL para PGAdmin primero, deploy después, y
    esto se desactiva. Ver sql/schema_v1.sql para el equivalente de referencia.
    """
    if not settings.allow_create_all:
        raise RuntimeError(
            "create_all está deshabilitado en producción. "
            "Aplica sql/schema_v1.sql vía PGAdmin."
        )
    # Importa los modelos para registrarlos en Base.metadata.
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
