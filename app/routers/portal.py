"""Portal del miembro (maqueta 2). RBAC: require_miembro en TODO endpoint.

El miembro ve sus deudas, registra una intención de pago (REGISTRADO) y comunica
su pago para que PagoOK lo concilie. El monto SIEMPRE se calcula en backend desde
pagos_detalle (regla 1); el cliente nunca fija totales.
"""

from __future__ import annotations

from datetime import datetime, time, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.database import get_db
from app.models import (
    Comprobante,
    Deuda,
    EstadoDeuda,
    EstadoPago,
    Miembro,
    MetodoPago,
    Pago,
    PagoDetalle,
)
from app.seguridad import require_miembro
from app.services import conciliacion
from app.templating import render
from app.vocabulario import vocab_para

router = APIRouter(tags=["portal"])

_TOL = Decimal("0.01")
_METODOS_PORTAL = {MetodoPago.yape, MetodoPago.plin, MetodoPago.transferencia}


def _dec(v) -> Decimal:
    return Decimal(str(v))


# ---------------------------------------------------------------------------
# Página
# ---------------------------------------------------------------------------


@router.get("/portal", response_class=HTMLResponse)
def inicio_portal(
    request: Request, miembro: Miembro = Depends(require_miembro)
):
    return render(
        request,
        "portal/inicio.html",
        {"miembro": miembro},
        organizacion=miembro.organizacion,
    )


# ---------------------------------------------------------------------------
# Datos: deudas, habilidad, historial
# ---------------------------------------------------------------------------


@router.get("/api/portal/deudas")
def mis_deudas(
    miembro: Miembro = Depends(require_miembro),
    db: Session = Depends(get_db),
) -> JSONResponse:
    cfg = miembro.organizacion.config
    permite_parcial_org = bool(cfg.permite_pago_parcial) if cfg else False
    filas = db.scalars(
        select(Deuda)
        .options(selectinload(Deuda.concepto))
        .where(
            Deuda.miembro_id == miembro.id,
            Deuda.estado.in_((EstadoDeuda.pendiente, EstadoDeuda.parcial)),
        )
        .order_by(Deuda.periodo_anio, Deuda.periodo_mes)
    ).all()
    deudas = [
        {
            "id": d.id,
            "concepto": d.concepto.nombre,
            "anio": d.periodo_anio,
            "mes": d.periodo_mes,
            "saldo": float(d.saldo),
            "acepta_parcial": bool(d.concepto.acepta_pago_parcial) and permite_parcial_org,
        }
        for d in filas
    ]
    vocab = vocab_para(miembro.organizacion.tipo_vertical)
    return JSONResponse(
        {
            "nombre": miembro.nombre_completo,
            "habilidad_vence": miembro.habilidad_vence.date().isoformat()
            if miembro.habilidad_vence
            else None,
            "habilidad_label": vocab["habilidad"],
            "deudas": deudas,
        }
    )


@router.get("/api/portal/mis-pagos")
def mis_pagos(
    miembro: Miembro = Depends(require_miembro),
    db: Session = Depends(get_db),
) -> JSONResponse:
    pagos = db.scalars(
        select(Pago)
        .where(Pago.miembro_id == miembro.id)
        .order_by(Pago.registrado_en.desc())
        .limit(50)
    ).all()
    salida = []
    for p in pagos:
        comp = db.scalar(select(Comprobante).where(Comprobante.pago_id == p.id))
        salida.append(
            {
                "pago_id": p.id,
                "fecha": p.registrado_en.isoformat(),
                "monto": float(p.monto_total),
                "metodo": p.metodo.value,
                "estado": p.estado.value,
                "pdf_url": comp.pdf_url if comp else None,
            }
        )
    return JSONResponse({"pagos": salida})


# ---------------------------------------------------------------------------
# Intención de pago (REGISTRADO) — TAREA 2
# ---------------------------------------------------------------------------


class LineaIntencion(BaseModel):
    deuda_id: int
    monto: Decimal = Field(gt=0)


class IntencionIn(BaseModel):
    metodo: MetodoPago = MetodoPago.yape
    lineas: list[LineaIntencion]
    # OJO: NO se acepta ningún 'total' del cliente; se calcula en backend.


@router.post("/api/portal/intencion")
def registrar_intencion(
    datos: IntencionIn,
    miembro: Miembro = Depends(require_miembro),
    db: Session = Depends(get_db),
) -> JSONResponse:
    if datos.metodo not in _METODOS_PORTAL:
        raise HTTPException(status_code=400, detail="Método no permitido en el portal.")
    if not datos.lineas:
        raise HTTPException(status_code=400, detail="Selecciona al menos una deuda.")
    cfg = miembro.organizacion.config
    permite_parcial_org = bool(cfg.permite_pago_parcial) if cfg else False

    total = Decimal("0")
    aplic: list[tuple[int, Decimal]] = []
    for linea in datos.lineas:
        deuda = db.get(Deuda, linea.deuda_id)
        if (
            deuda is None
            or deuda.miembro_id != miembro.id
            or deuda.estado not in (EstadoDeuda.pendiente, EstadoDeuda.parcial)
        ):
            raise HTTPException(status_code=400, detail=f"Deuda {linea.deuda_id} inválida.")
        monto = _dec(linea.monto)
        saldo = _dec(deuda.saldo)
        if monto <= 0 or monto > saldo + _TOL:
            raise HTTPException(status_code=400, detail=f"Monto fuera de rango (deuda {deuda.id}).")
        if monto < saldo - _TOL and not (deuda.concepto.acepta_pago_parcial and permite_parcial_org):
            raise HTTPException(
                status_code=400,
                detail=f"El pago parcial no está permitido para «{deuda.concepto.nombre}».",
            )
        total += monto
        aplic.append((deuda.id, monto))

    pago = Pago(
        organizacion_id=miembro.organizacion_id,
        miembro_id=miembro.id,
        estado=EstadoPago.registrado,
        metodo=datos.metodo,
        monto_total=float(total),
    )
    db.add(pago)
    db.flush()
    for deuda_id, monto in aplic:
        db.add(PagoDetalle(pago_id=pago.id, deuda_id=deuda_id, monto_aplicado=float(monto)))
    db.commit()

    integ = miembro.organizacion.integracion
    return JSONResponse(
        {
            "pago_id": pago.id,
            "total": float(total),  # autoritativo (backend)
            "metodo": pago.metodo.value,
            "pagook_habilitado": conciliacion.pagook_habilitado(integ),
            "instrucciones": conciliacion.datos_cobro(integ),
        },
        status_code=status.HTTP_201_CREATED,
    )


# ---------------------------------------------------------------------------
# Comunicar pago — TAREA 3
# ---------------------------------------------------------------------------


def _hora_voucher(hh: int, mm: int) -> datetime:
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise HTTPException(status_code=400, detail="Hora inválida.")
    hoy = datetime.now(timezone.utc).date()
    return datetime.combine(hoy, time(hour=hh, minute=mm), tzinfo=timezone.utc)


def _pago_del_miembro(db: Session, miembro: Miembro, pago_id: int) -> Pago:
    pago = db.get(Pago, pago_id)
    if pago is None or pago.miembro_id != miembro.id:
        raise HTTPException(status_code=404, detail="Pago no encontrado.")
    if pago.estado != EstadoPago.registrado:
        raise HTTPException(
            status_code=409, detail=f"El pago ya está {pago.estado.value}."
        )
    return pago


class CandidatosIn(BaseModel):
    pago_id: int
    hora_hh: int
    hora_mm: int


@router.post("/api/portal/comunicar/candidatos")
async def comunicar_candidatos(
    datos: CandidatosIn,
    miembro: Miembro = Depends(require_miembro),
    db: Session = Depends(get_db),
) -> JSONResponse:
    pago = _pago_del_miembro(db, miembro, datos.pago_id)
    hora = _hora_voucher(datos.hora_hh, datos.hora_mm)
    integ = miembro.organizacion.integracion
    resultado = await conciliacion.buscar_candidatos(
        db, miembro.organizacion_id, integ, _dec(pago.monto_total), hora, excluir_pago=pago.id
    )
    return JSONResponse(resultado)


class ConfirmarIn(BaseModel):
    pago_id: int
    hora_hh: int
    hora_mm: int
    match_id: str | None = None
    origen_digitos: str | None = None


@router.post("/api/portal/comunicar/confirmar")
async def comunicar_confirmar(
    datos: ConfirmarIn,
    miembro: Miembro = Depends(require_miembro),
    db: Session = Depends(get_db),
) -> JSONResponse:
    pago = _pago_del_miembro(db, miembro, datos.pago_id)
    hora = _hora_voucher(datos.hora_hh, datos.hora_mm)
    integ = miembro.organizacion.integracion
    resultado = await conciliacion.confirmar(
        db, pago, integ, hora,
        match_id=datos.match_id, origen_digitos=datos.origen_digitos,
    )
    return JSONResponse(resultado)
