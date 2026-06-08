"""Cliente PagoOK — valida pagos Yape/Plin/transferencias por monto + ventana.

Implementado sobre el stub de zzClaude-1. Un PagookClient = una organización
(config inyectada, credenciales ya descifradas). Sin estado global, sin .env.

Regla de oro (CLAUDE.md #8): la ambigüedad la resuelve un humano. Este cliente
SOLO consulta candidatos y (si la API lo permite) reclama uno; la DECISIÓN de
validar/dejar en cola vive en conciliacion.py.

Tolerancia a backend incompleto: si PagoOK aún no expone estos endpoints (404 /
501) o está caído (timeout / error de red), se lanza PagoOKNoDisponible para que
el flujo caiga al guard manual. El portal funciona en pilotos sin PagoOK.

Contrato esperado del backend PagoOK (insumo del zzClaude de PagoOK):
  GET  {base_url}/pagos?monto=&desde=&hasta=
       -> 200 {"pagos": [{"id","nombre","monto","hora","banco"}]}
  POST {base_url}/pagos/{id}/reclamar
       -> 200 (reclamado) | 409 (ya reclamado) | 404 (no existe)
  Auth: header X-API-Key con la credencial de la organización.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

import httpx

logger = logging.getLogger("pagos.pagook")


class PagoOKError(Exception):
    """Error genérico de PagoOK."""


class PagoOKNoDisponible(PagoOKError):
    """PagoOK no está disponible (endpoint ausente, caída o timeout).

    El flujo debe degradar al guard manual (pago POR_VALIDAR)."""


@dataclass
class PagookConfig:
    """Credenciales/parámetros PagoOK por organización (inyectada, descifrada)."""

    api_key: str
    base_url: str
    ventana_minutos: int = 15  # ±N min alrededor de la hora del voucher
    timeout: float = 6.0  # corto: el miembro espera mirando el modal


@dataclass
class PagoExterno:
    """Un pago detectado por PagoOK (Yape/Plin/transferencia)."""

    id: str
    nombre: str  # remitente detectado (para similitud y enmascarado)
    monto: Decimal
    hora: Optional[datetime] = None
    banco: Optional[str] = None


class PagookClient:
    """Cliente PagoOK api. Un cliente = una organización."""

    def __init__(self, config: PagookConfig) -> None:
        self.config = config

    @property
    def _headers(self) -> dict[str, str]:
        return {"X-API-Key": self.config.api_key, "Accept": "application/json"}

    def _url(self, path: str) -> str:
        return f"{self.config.base_url.rstrip('/')}/{path.lstrip('/')}"

    async def buscar_pagos(
        self, monto: Decimal, desde: datetime, hasta: datetime
    ) -> list[PagoExterno]:
        """Lista pagos detectados por monto y ventana [desde, hasta]."""
        params = {
            "monto": str(monto),
            "desde": desde.isoformat(),
            "hasta": hasta.isoformat(),
        }
        try:
            async with httpx.AsyncClient(timeout=self.config.timeout) as cli:
                resp = await cli.get(self._url("pagos"), headers=self._headers, params=params)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            logger.warning("PagoOK no alcanzable: %s", exc)
            raise PagoOKNoDisponible(str(exc)) from exc

        # Endpoint inexistente / no implementado -> tratar como no disponible.
        if resp.status_code in (404, 501):
            raise PagoOKNoDisponible(f"PagoOK respondió {resp.status_code}")
        if resp.status_code >= 500:
            raise PagoOKNoDisponible(f"PagoOK error {resp.status_code}")
        if resp.status_code != 200:
            raise PagoOKError(f"PagoOK respondió {resp.status_code}")

        data = resp.json() if resp.content else {}
        pagos = data.get("pagos", []) if isinstance(data, dict) else []
        salida: list[PagoExterno] = []
        for p in pagos:
            hora = None
            if p.get("hora"):
                try:
                    hora = datetime.fromisoformat(p["hora"])
                except (ValueError, TypeError):
                    hora = None
            salida.append(
                PagoExterno(
                    id=str(p.get("id")),
                    nombre=p.get("nombre", ""),
                    monto=Decimal(str(p.get("monto", "0"))),
                    hora=hora,
                    banco=p.get("banco"),
                )
            )
        return salida

    async def reclamar(self, pago_externo_id: str) -> bool:
        """Reclama un pago para que no se ofrezca a otro miembro.

        Devuelve True si quedó reclamado. 409 -> False (ya estaba reclamado).
        Si el endpoint no existe, lanza PagoOKNoDisponible: el llamador debe
        garantizar la unicidad del match_id de su lado (constraint lógico)."""
        try:
            async with httpx.AsyncClient(timeout=self.config.timeout) as cli:
                resp = await cli.post(
                    self._url(f"pagos/{pago_externo_id}/reclamar"), headers=self._headers
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise PagoOKNoDisponible(str(exc)) from exc

        if resp.status_code in (404, 501):
            raise PagoOKNoDisponible(f"reclamar no disponible ({resp.status_code})")
        if resp.status_code == 409:
            return False  # ya reclamado por otro
        if resp.status_code in (200, 201, 204):
            return True
        raise PagoOKError(f"reclamar respondió {resp.status_code}")
