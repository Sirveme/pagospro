"""Configuración central de la app, leída de entorno (.env).

Una sola fuente para la config de infraestructura. Las reglas de negocio NO
viven aquí: viven en la BD (config_cobranza por organización) — regla 1.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Base de datos
    database_url: str = "sqlite:///./pagos_dev.sqlite3"

    # Seguridad
    secret_key: str = "dev-insecure-change-me"
    encryption_key: str = ""  # Fernet; obligatoria en producción (regla 5)

    # Aplicación
    app_env: str = "development"  # development | production
    cookie_secure: bool = False
    session_max_age: int = 43_200  # 12 h
    session_cookie_name: str = "pagos_session"

    # facturalo.pro (default; credenciales reales cifradas en BD)
    facturalo_base_url: str = "https://facturalo.pro/api/v1"

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def allow_create_all(self) -> bool:
        """create_all solo en desarrollo (regla operativa de CLAUDE.md)."""
        return not self.is_production


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
