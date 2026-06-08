"""Conciliación de pagos del portal con PagoOK (decisión de validación).

Orquesta pagook_client y aplica las REGLAS DE DECISIÓN (zzClaude-3 TAREA 3):
  a) Un candidato + similitud razonable de nombre  -> VALIDADO automático.
  b) Empate (varios del mismo monto) o similitud baja -> POR_VALIDAR (cola caja).
  c) Sin PagoOK / API caída -> POR_VALIDAR (guard manual).
REGLA DE ORO (CLAUDE.md #8): ante ambigüedad, decide un humano.

Unicidad: un match_id de PagoOK solo puede pertenecer a UN pago (constraint
lógico, ya que no podemos alterar el esquema). Se valida aquí.

No toca models.py ni caja.py: reutiliza los helpers de caja (única fuente de
verdad de saldos/habilidad — regla 1) e invoca emision.emitir_para_pago.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EstadoPago, Integracion, Miembro, Pago
from app.routers.caja import _aplicar_detalle_a_deudas, _recalcular_habilidad
from app.services.emision import emitir_para_pago
from app.services.pagook_client import (
    PagookClient,
    PagookConfig,
    PagoOKNoDisponible,
)

logger = logging.getLogger("pagos.conciliacion")

VENTANA_MIN_DEFAULT = 15


# ---------------------------------------------------------------------------
# Config PagoOK / datos de cobro (cifrados en integraciones)
# ---------------------------------------------------------------------------


def parse_config(integ: Optional[Integracion]) -> Optional[dict]:
    """Descifra y parsea integraciones.pagook_config (JSON) o None."""
    if integ is None or not integ.pagook_config_cifrado:
        return None
    from app.services.cifrado import CifradoError, descifrar

    try:
        crudo = descifrar(integ.pagook_config_cifrado)
    except CifradoError:
        return None
    if not crudo:
        return None
    try:
        return json.loads(crudo)
    except json.JSONDecodeError:
        return None


def pagook_habilitado(integ: Optional[Integracion]) -> bool:
    cfg = parse_config(integ)
    return bool(cfg and cfg.get("api_key") and cfg.get("base_url"))


def datos_cobro(integ: Optional[Integracion]) -> dict:
    """Datos de cobro PÚBLICOS para las instrucciones del portal (sin secretos)."""
    cfg = parse_config(integ) or {}
    cobro = cfg.get("cobro", {}) if isinstance(cfg, dict) else {}
    return {
        "yape": cobro.get("yape"),
        "plin": cobro.get("plin"),
        "titular": cobro.get("titular"),
        "banco": cobro.get("banco"),
        "cuenta": cobro.get("cuenta"),
        "cci": cobro.get("cci"),
        "qr_url": cobro.get("qr_url"),
    }


def _cliente(integ: Integracion) -> PagookClient:
    cfg = parse_config(integ) or {}
    return PagookClient(
        PagookConfig(
            api_key=cfg["api_key"],
            base_url=cfg["base_url"],
            ventana_minutos=int(cfg.get("ventana_minutos", VENTANA_MIN_DEFAULT)),
        )
    )


# ---------------------------------------------------------------------------
# Enmascarado y similitud de nombres
# ---------------------------------------------------------------------------


def enmascarar(nombre: str) -> str:
    """'Luis Restrepo' -> 'Luis Rest******' (como la maqueta)."""
    partes = (nombre or "").split()
    if not partes:
        return "***"
    out = [partes[0]]
    for p in partes[1:]:
        visible = p[:4]
        out.append(visible + "*" * max(3, len(p) - len(visible)))
    if len(partes) == 1:
        p = partes[0]
        return p[:4] + "*" * max(3, len(p) - 4)
    return " ".join(out)


def _normalizar(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.lower()


def _tokens(s: str) -> set[str]:
    return {t for t in _normalizar(s).split() if len(t) >= 3}


def nombres_similares(detectado: str, miembro: str) -> bool:
    """Comparación por tokens: comparten al menos un token significativo."""
    a, b = _tokens(detectado), _tokens(miembro)
    if not a or not b:
        return False
    return bool(a & b)


# ---------------------------------------------------------------------------
# Búsqueda de candidatos
# ---------------------------------------------------------------------------


def _match_id_en_uso(db: Session, organizacion_id: int, match_id: str, excluir_pago: int) -> bool:
    """True si OTRO pago (no terminal) ya reclamó este match_id (unicidad)."""
    otro = db.scalar(
        select(Pago).where(
            Pago.organizacion_id == organizacion_id,
            Pago.pagook_match_id == match_id,
            Pago.id != excluir_pago,
            Pago.estado.notin_((EstadoPago.rechazado, EstadoPago.anulado)),
        )
    )
    return otro is not None


async def buscar_candidatos(
    db: Session,
    organizacion_id: int,
    integ: Optional[Integracion],
    monto: Decimal,
    hora: datetime,
    excluir_pago: int,
) -> dict:
    """Devuelve {modo, candidatos:[{match_id, nombre_enmascarado, banco}]}.

    modo: 'pagook' si hay candidatos consultables; 'manual' si PagoOK no está
    configurado o no está disponible (el flujo cae al guard)."""
    if not pagook_habilitado(integ):
        return {"modo": "manual", "candidatos": [], "razon": "pagook_no_configurado"}

    cliente = _cliente(integ)
    cfg = parse_config(integ) or {}
    ventana = int(cfg.get("ventana_minutos", VENTANA_MIN_DEFAULT))
    desde, hasta = hora - timedelta(minutes=ventana), hora + timedelta(minutes=ventana)
    try:
        detectados = await cliente.buscar_pagos(monto, desde, hasta)
    except PagoOKNoDisponible:
        return {"modo": "manual", "candidatos": [], "razon": "pagook_no_disponible"}

    candidatos = []
    for p in detectados:
        if _match_id_en_uso(db, organizacion_id, p.id, excluir_pago):
            continue  # ya reclamado por otro miembro: no ofrecerlo
        candidatos.append(
            {"match_id": p.id, "nombre_enmascarado": enmascarar(p.nombre), "banco": p.banco}
        )
    return {"modo": "pagook", "candidatos": candidatos}


# ---------------------------------------------------------------------------
# Confirmación (decisión de validación)
# ---------------------------------------------------------------------------


def _a_cola(
    db: Session, pago: Pago, hora: datetime, *, match_id: Optional[str], evidencia: Optional[str], mensaje: str
) -> dict:
    pago.estado = EstadoPago.por_validar
    pago.evidencia_hora_voucher = hora
    if match_id:
        pago.pagook_match_id = match_id
    if evidencia:
        pago.operacion_codigo = evidencia[:60]
    db.commit()
    return {"estado": pago.estado.value, "emitido": False, "mensaje": mensaje}


def _validar_y_emitir(db: Session, pago: Pago, hora: datetime, match_id: str, evidencia: str) -> dict:
    """Reutiliza los helpers de caja (única fuente de verdad) + emisión."""
    pago.estado = EstadoPago.validado
    pago.evidencia_hora_voucher = hora
    pago.pagook_match_id = match_id
    pago.operacion_codigo = evidencia[:60]
    pago.validado_en = datetime.now(timezone.utc)
    _aplicar_detalle_a_deudas(db, pago)
    miembro = db.get(Miembro, pago.miembro_id)
    if miembro:
        _recalcular_habilidad(db, miembro)
    db.commit()
    resultado = emitir_para_pago(db, pago.id)
    return {
        "estado": pago.estado.value,
        "emitido": resultado.emitido,
        "emision_pendiente": resultado.emision_pendiente,
        "pdf_url": resultado.pdf_url,
        "mensaje": "Pago validado." if resultado.emitido else "Pago validado; comprobante en proceso.",
    }


_MSG_COLA = "Tu pago está en verificación; recibirás tu comprobante al confirmarse."


async def confirmar(
    db: Session,
    pago: Pago,
    integ: Optional[Integracion],
    hora: datetime,
    *,
    match_id: Optional[str] = None,
    origen_digitos: Optional[str] = None,
) -> dict:
    """Aplica las reglas de decisión. El monto es SIEMPRE pago.monto_total
    (derivado de pagos_detalle en backend), nunca un valor del cliente."""
    miembro = db.get(Miembro, pago.miembro_id)
    monto = Decimal(str(pago.monto_total))

    # Modo manual: sin PagoOK o el miembro no eligió candidato -> cola.
    if not pagook_habilitado(integ) or not match_id:
        evidencia = f"Manual · origen ...{origen_digitos}" if origen_digitos else "Manual"
        return _a_cola(db, pago, hora, match_id=None, evidencia=evidencia, mensaje=_MSG_COLA)

    # Unicidad: el match no puede pertenecer a otro pago.
    if _match_id_en_uso(db, pago.organizacion_id, match_id, pago.id):
        return _a_cola(
            db, pago, hora, match_id=None,
            evidencia=f"Match en disputa: {match_id}", mensaje=_MSG_COLA,
        )

    # Re-consultar PagoOK (no confiar en el cliente): empate y similitud.
    cliente = _cliente(integ)
    cfg = parse_config(integ) or {}
    ventana = int(cfg.get("ventana_minutos", VENTANA_MIN_DEFAULT))
    desde, hasta = hora - timedelta(minutes=ventana), hora + timedelta(minutes=ventana)
    try:
        detectados = await cliente.buscar_pagos(monto, desde, hasta)
    except PagoOKNoDisponible:
        return _a_cola(db, pago, hora, match_id=match_id, evidencia="PagoOK caído", mensaje=_MSG_COLA)

    mismo_monto = [p for p in detectados if p.monto == monto]
    elegido = next((p for p in detectados if p.id == match_id), None)
    if elegido is None:
        return _a_cola(db, pago, hora, match_id=None, evidencia="Candidato no hallado", mensaje=_MSG_COLA)

    # (b) Empate: varios del mismo monto en la ventana -> humano decide.
    if len(mismo_monto) > 1:
        return _a_cola(
            db, pago, hora, match_id=match_id,
            evidencia=f"Empate PagoOK ({enmascarar(elegido.nombre)})", mensaje=_MSG_COLA,
        )

    # (b) Similitud insuficiente -> humano decide.
    if not nombres_similares(elegido.nombre, miembro.nombre_completo if miembro else ""):
        return _a_cola(
            db, pago, hora, match_id=match_id,
            evidencia=f"Revisar nombre ({enmascarar(elegido.nombre)})", mensaje=_MSG_COLA,
        )

    # (a) Único + similitud razonable -> VALIDADO automático.
    # Best-effort: reclamar en PagoOK; si no se puede, basta la unicidad local.
    try:
        reclamado = await cliente.reclamar(match_id)
        if reclamado is False:  # PagoOK dice que ya está reclamado
            return _a_cola(
                db, pago, hora, match_id=None,
                evidencia=f"Reclamado por otro: {match_id}", mensaje=_MSG_COLA,
            )
    except PagoOKNoDisponible:
        pass  # garantía de unicidad local ya validada arriba

    return _validar_y_emitir(
        db, pago, hora, match_id, f"PagoOK {enmascarar(elegido.nombre)}"
    )
