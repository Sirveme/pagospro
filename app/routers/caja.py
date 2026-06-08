"""Caja — Control y consultas de pagos diarios (maqueta 1).

ROUTER DE DINERO: todo endpoint nace con RBAC (require_cajero_o_admin) — regla 2.
Una sola fuente de verdad: las validaciones de dinero (saldos, pago parcial,
totales) y el recálculo de habilidad ocurren EN EL BACKEND (regla 1); el front
solo muestra. La emisión se delega a services/emision.py.
"""

from __future__ import annotations

import calendar
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.database import get_db
from app.models import (
    Comprobante,
    Concepto,
    Deuda,
    EstadoDeuda,
    EstadoPago,
    Miembro,
    MetodoPago,
    Pago,
    PagoDetalle,
    Usuario,
)
from app.seguridad import require_cajero_o_admin
from app.services.emision import emitir_para_pago
from app.templating import render

router = APIRouter(tags=["caja"])

_TOL = Decimal("0.01")  # tolerancia de centavos
_VALIDADOS = (EstadoPago.validado, EstadoPago.comprobante_emitido)


# ---------------------------------------------------------------------------
# Helpers de dominio (backend = única fuente de verdad)
# ---------------------------------------------------------------------------


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _rango_hoy() -> tuple[datetime, datetime]:
    hoy = _ahora().date()
    inicio = datetime.combine(hoy, time.min, tzinfo=timezone.utc)
    return inicio, inicio + timedelta(days=1)


def _fin_de_mes_mas(meses: int) -> datetime:
    """Último día del mes resultante de sumar `meses` a hoy (regla habilidad)."""
    base = _ahora()
    total = base.month - 1 + meses
    anio = base.year + total // 12
    mes = total % 12 + 1
    ultimo = calendar.monthrange(anio, mes)[1]
    return datetime(anio, mes, ultimo, 23, 59, 59, tzinfo=timezone.utc)


def _dec(v) -> Decimal:
    return Decimal(str(v))


def _aplicar_detalle_a_deudas(db: Session, pago: Pago) -> None:
    """Aplica las líneas del pago a los saldos de las deudas. Idempotente por
    estado: solo se llama al momento de validar (cobro presencial o aprobación)."""
    for det in pago.detalle:
        deuda = db.get(Deuda, det.deuda_id)
        if deuda is None:
            continue
        nuevo = _dec(deuda.saldo) - _dec(det.monto_aplicado)
        deuda.saldo = float(nuevo if nuevo > 0 else Decimal("0"))
        deuda.estado = (
            EstadoDeuda.pagada if nuevo <= _TOL else EstadoDeuda.parcial
        )


def _recalcular_habilidad(db: Session, miembro: Miembro) -> None:
    cfg = miembro.organizacion.config
    meses = cfg.habilidad_meses_ordinaria if cfg else 3
    miembro.habilidad_vence = _fin_de_mes_mas(meses)


def _resumen_deuda(db: Session, miembro_id: int) -> tuple[int, float]:
    filas = db.execute(
        select(func.count(Deuda.id), func.coalesce(func.sum(Deuda.saldo), 0)).where(
            Deuda.miembro_id == miembro_id,
            Deuda.estado.in_((EstadoDeuda.pendiente, EstadoDeuda.parcial)),
        )
    ).one()
    return int(filas[0]), float(filas[1])


def _emision_pendiente(pago: Pago) -> bool:
    return pago.estado == EstadoPago.validado


# ---------------------------------------------------------------------------
# Páginas
# ---------------------------------------------------------------------------


@router.get("/caja", response_class=HTMLResponse)
def dashboard_caja(
    request: Request, usuario: Usuario = Depends(require_cajero_o_admin)
):
    return render(
        request,
        "caja.html",
        {"usuario": usuario, "rol": usuario.rol.value.capitalize()},
        organizacion=usuario.organizacion,
    )


@router.get("/caja/constancias", response_class=HTMLResponse)
def pagina_constancias(
    request: Request, usuario: Usuario = Depends(require_cajero_o_admin)
):
    """3e — Emitir constancias: módulo F2 (pantalla 'próximamente')."""
    return render(
        request,
        "constancias_proximamente.html",
        {"usuario": usuario},
        organizacion=usuario.organizacion,
    )


# ---------------------------------------------------------------------------
# 3a. Tablero del día
# ---------------------------------------------------------------------------


@router.get("/api/caja/resumen-dia")
def resumen_dia(
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    org_id = usuario.organizacion_id
    inicio, fin = _rango_hoy()
    base = select(Pago).where(
        Pago.organizacion_id == org_id,
        Pago.registrado_en >= inicio,
        Pago.registrado_en < fin,
    )
    pagos = db.scalars(base).all()

    validados = [p for p in pagos if p.estado in _VALIDADOS]
    por_validar = [p for p in pagos if p.estado == EstadoPago.por_validar]

    por_metodo: dict[str, dict] = {}
    for m in MetodoPago:
        por_metodo[m.value] = {"cantidad": 0, "monto": 0.0}
    pagado_total = 0.0
    for p in validados:
        pagado_total += float(p.monto_total)
        celda = por_metodo[p.metodo.value]
        celda["cantidad"] += 1
        celda["monto"] += float(p.monto_total)

    return JSONResponse(
        {
            "pagado_monto": round(pagado_total, 2),
            "pagado_cantidad": len(validados),
            "por_metodo": por_metodo,
            "estado": {
                "validados": {
                    "cantidad": len(validados),
                    "monto": round(pagado_total, 2),
                },
                "por_validar": {
                    "cantidad": len(por_validar),
                    "monto": round(sum(float(p.monto_total) for p in por_validar), 2),
                },
            },
        }
    )


# ---------------------------------------------------------------------------
# 3b. Registrar pago presencial
# ---------------------------------------------------------------------------


@router.get("/api/caja/buscar-miembro")
def buscar_miembro(
    q: str = "",
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    q = (q or "").strip()
    if not q:
        return JSONResponse({"miembros": []})
    patron = f"%{q}%"
    filas = db.scalars(
        select(Miembro)
        .where(
            Miembro.organizacion_id == usuario.organizacion_id,
            (Miembro.dni.ilike(patron))
            | (Miembro.matricula.ilike(patron))
            | (Miembro.nombres.ilike(patron))
            | (Miembro.apellidos.ilike(patron)),
        )
        .limit(20)
    ).all()
    resultado = []
    for m in filas:
        cant, saldo = _resumen_deuda(db, m.id)
        resultado.append(
            {
                "id": m.id,
                "matricula": m.matricula,
                "dni": m.dni,
                "nombre": m.nombre_completo,
                "deudas_pendientes": cant,
                "saldo_total": saldo,
                "tiene_ruc": bool((m.ruc_facturacion or "").strip()),
            }
        )
    return JSONResponse({"miembros": resultado})


@router.get("/api/caja/deudas/{miembro_id}")
def deudas_de_miembro(
    miembro_id: int,
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    miembro = db.get(Miembro, miembro_id)
    if miembro is None or miembro.organizacion_id != usuario.organizacion_id:
        raise HTTPException(status_code=404, detail="Miembro no encontrado.")
    cfg = miembro.organizacion.config
    permite_parcial_org = bool(cfg.permite_pago_parcial) if cfg else False
    filas = db.scalars(
        select(Deuda)
        .options(selectinload(Deuda.concepto))
        .where(
            Deuda.miembro_id == miembro_id,
            Deuda.estado.in_((EstadoDeuda.pendiente, EstadoDeuda.parcial)),
        )
        .order_by(Deuda.periodo_anio, Deuda.periodo_mes)
    ).all()
    deudas = []
    for d in filas:
        periodo = f"{d.periodo_anio}-{d.periodo_mes:02d}" if d.periodo_mes else str(d.periodo_anio)
        deudas.append(
            {
                "id": d.id,
                "concepto": d.concepto.nombre,
                "periodo": periodo,
                "saldo": float(d.saldo),
                # Pago parcial permitido solo si el concepto Y la organización lo permiten.
                "acepta_parcial": bool(d.concepto.acepta_pago_parcial) and permite_parcial_org,
            }
        )
    return JSONResponse(
        {
            "miembro": {"id": miembro.id, "nombre": miembro.nombre_completo},
            "permite_pago_parcial": permite_parcial_org,
            "deudas": deudas,
        }
    )


class LineaCobro(BaseModel):
    deuda_id: int
    monto: Decimal = Field(gt=0)


class CobroIn(BaseModel):
    miembro_id: int
    metodo: MetodoPago
    lineas: list[LineaCobro]
    operacion_codigo: str | None = None


@router.post("/api/caja/cobrar")
def cobrar(
    datos: CobroIn,
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Registra un cobro presencial. Nace VALIDADO (el cajero ES la validación)."""
    if not datos.lineas:
        raise HTTPException(status_code=400, detail="No hay líneas a cobrar.")
    miembro = db.get(Miembro, datos.miembro_id)
    if miembro is None or miembro.organizacion_id != usuario.organizacion_id:
        raise HTTPException(status_code=404, detail="Miembro no encontrado.")
    cfg = miembro.organizacion.config
    permite_parcial_org = bool(cfg.permite_pago_parcial) if cfg else False

    total = Decimal("0")
    aplicaciones: list[tuple[Deuda, Decimal]] = []
    for linea in datos.lineas:
        deuda = db.get(Deuda, linea.deuda_id)
        if (
            deuda is None
            or deuda.miembro_id != miembro.id
            or deuda.estado not in (EstadoDeuda.pendiente, EstadoDeuda.parcial)
        ):
            raise HTTPException(
                status_code=400, detail=f"Deuda {linea.deuda_id} inválida."
            )
        monto = _dec(linea.monto)
        saldo = _dec(deuda.saldo)
        if monto <= 0 or monto > saldo + _TOL:
            raise HTTPException(
                status_code=400,
                detail=f"Monto fuera de rango para la deuda {deuda.id} (saldo {saldo}).",
            )
        # Pago parcial: bloqueado si el toggle (concepto u organización) está apagado.
        es_parcial = monto < saldo - _TOL
        if es_parcial and not (deuda.concepto.acepta_pago_parcial and permite_parcial_org):
            raise HTTPException(
                status_code=400,
                detail=f"El pago parcial no está permitido para «{deuda.concepto.nombre}».",
            )
        total += monto
        aplicaciones.append((deuda, monto))

    pago = Pago(
        organizacion_id=usuario.organizacion_id,
        miembro_id=miembro.id,
        estado=EstadoPago.validado,
        metodo=datos.metodo,
        monto_total=float(total),
        operacion_codigo=datos.operacion_codigo,
        validado_por=usuario.id,
        validado_en=_ahora(),
    )
    db.add(pago)
    db.flush()
    for deuda, monto in aplicaciones:
        db.add(
            PagoDetalle(pago_id=pago.id, deuda_id=deuda.id, monto_aplicado=float(monto))
        )
    db.flush()
    _aplicar_detalle_a_deudas(db, pago)
    _recalcular_habilidad(db, miembro)
    db.commit()

    # Dispara emisión (con guardas: nunca pierde el pago).
    resultado = emitir_para_pago(db, pago.id)
    return JSONResponse(
        {
            "pago_id": pago.id,
            "estado": pago.estado.value,
            "total": float(total),
            "emitido": resultado.emitido,
            "emision_pendiente": resultado.emision_pendiente,
            "motivo": resultado.motivo,
            "pdf_url": resultado.pdf_url,
        },
        status_code=status.HTTP_201_CREATED,
    )


# ---------------------------------------------------------------------------
# 3c. Validar pagos (cola POR_VALIDAR — del portal en zzClaude-3)
# ---------------------------------------------------------------------------


@router.get("/api/caja/por-validar")
def cola_por_validar(
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    filas = db.scalars(
        select(Pago)
        .options(selectinload(Pago.detalle))
        .where(
            Pago.organizacion_id == usuario.organizacion_id,
            Pago.estado == EstadoPago.por_validar,
        )
        .order_by(Pago.registrado_en)
    ).all()
    cola = []
    for p in filas:
        m = db.get(Miembro, p.miembro_id)
        cola.append(
            {
                "pago_id": p.id,
                "miembro": m.nombre_completo if m else "—",
                "monto": float(p.monto_total),
                "metodo": p.metodo.value,
                "evidencia_hora": p.evidencia_hora_voucher.isoformat()
                if p.evidencia_hora_voucher
                else None,
                "operacion_codigo": p.operacion_codigo,
            }
        )
    return JSONResponse({"pagos": cola})


class ValidarIn(BaseModel):
    pago_id: int
    accion: str  # "aprobar" | "rechazar"
    motivo: str | None = None


@router.post("/api/caja/validar-pago")
def validar_pago(
    datos: ValidarIn,
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    pago = db.get(Pago, datos.pago_id)
    if pago is None or pago.organizacion_id != usuario.organizacion_id:
        raise HTTPException(status_code=404, detail="Pago no encontrado.")
    if pago.estado != EstadoPago.por_validar:
        raise HTTPException(
            status_code=409, detail=f"El pago está {pago.estado.value}, no POR_VALIDAR."
        )

    if datos.accion == "rechazar":
        motivo = (datos.motivo or "").strip()
        if not motivo:
            raise HTTPException(status_code=400, detail="El motivo es obligatorio.")
        pago.estado = EstadoPago.rechazado
        pago.rechazado_en = _ahora()
        pago.motivo_rechazo = motivo
        pago.validado_por = usuario.id
        db.commit()
        return JSONResponse({"pago_id": pago.id, "estado": pago.estado.value})

    if datos.accion == "aprobar":
        pago.estado = EstadoPago.validado
        pago.validado_en = _ahora()
        pago.validado_por = usuario.id
        _aplicar_detalle_a_deudas(db, pago)
        miembro = db.get(Miembro, pago.miembro_id)
        if miembro:
            _recalcular_habilidad(db, miembro)
        db.commit()
        resultado = emitir_para_pago(db, pago.id)
        return JSONResponse(
            {
                "pago_id": pago.id,
                "estado": pago.estado.value,
                "emitido": resultado.emitido,
                "emision_pendiente": resultado.emision_pendiente,
                "pdf_url": resultado.pdf_url,
            }
        )

    raise HTTPException(status_code=400, detail="Acción inválida.")


@router.post("/api/caja/reintentar-emision/{pago_id}")
def reintentar_emision(
    pago_id: int,
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    pago = db.get(Pago, pago_id)
    if pago is None or pago.organizacion_id != usuario.organizacion_id:
        raise HTTPException(status_code=404, detail="Pago no encontrado.")
    resultado = emitir_para_pago(db, pago_id)
    return JSONResponse(
        {
            "pago_id": pago_id,
            "estado": pago.estado.value,
            "emitido": resultado.emitido,
            "emision_pendiente": resultado.emision_pendiente,
            "motivo": resultado.motivo,
            "pdf_url": resultado.pdf_url,
        }
    )


# ---------------------------------------------------------------------------
# 3d. Consultar pagos
# ---------------------------------------------------------------------------


@router.get("/api/caja/pagos")
def consultar_pagos(
    fecha_desde: str | None = None,
    fecha_hasta: str | None = None,
    q: str | None = None,
    estado: str | None = None,
    metodo: str | None = None,
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    consulta = select(Pago).where(Pago.organizacion_id == usuario.organizacion_id)
    if fecha_desde:
        try:
            ini = datetime.fromisoformat(fecha_desde).replace(tzinfo=timezone.utc)
            consulta = consulta.where(Pago.registrado_en >= ini)
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_desde inválida.")
    if fecha_hasta:
        try:
            fin = datetime.fromisoformat(fecha_hasta).replace(tzinfo=timezone.utc)
            consulta = consulta.where(Pago.registrado_en < fin + timedelta(days=1))
        except ValueError:
            raise HTTPException(status_code=400, detail="fecha_hasta inválida.")
    if estado:
        try:
            consulta = consulta.where(Pago.estado == EstadoPago(estado))
        except ValueError:
            raise HTTPException(status_code=400, detail="estado inválido.")
    if metodo:
        try:
            consulta = consulta.where(Pago.metodo == MetodoPago(metodo))
        except ValueError:
            raise HTTPException(status_code=400, detail="método inválido.")

    pagos = db.scalars(consulta.order_by(Pago.registrado_en.desc()).limit(200)).all()
    # Filtro por miembro (texto) en memoria sobre el conjunto limitado.
    qn = (q or "").strip().lower()
    salida = []
    for p in pagos:
        m = db.get(Miembro, p.miembro_id)
        nombre = m.nombre_completo if m else ""
        if qn and qn not in nombre.lower() and qn not in (m.dni if m else "") and qn not in (m.matricula if m else ""):
            continue
        salida.append(
            {
                "pago_id": p.id,
                "fecha": p.registrado_en.isoformat(),
                "miembro": nombre,
                "monto": float(p.monto_total),
                "metodo": p.metodo.value,
                "estado": p.estado.value,
                "emision_pendiente": _emision_pendiente(p),
            }
        )
    return JSONResponse({"pagos": salida})


@router.get("/api/caja/pago/{pago_id}")
def detalle_pago(
    pago_id: int,
    usuario: Usuario = Depends(require_cajero_o_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    pago = db.get(Pago, pago_id)
    if pago is None or pago.organizacion_id != usuario.organizacion_id:
        raise HTTPException(status_code=404, detail="Pago no encontrado.")
    m = db.get(Miembro, pago.miembro_id)
    lineas = []
    for det in pago.detalle:
        deuda = db.get(Deuda, det.deuda_id)
        concepto = deuda.concepto.nombre if deuda else "—"
        periodo = (
            (f"{deuda.periodo_anio}-{deuda.periodo_mes:02d}" if deuda.periodo_mes else str(deuda.periodo_anio))
            if deuda
            else "—"
        )
        lineas.append(
            {
                "concepto": concepto,
                "periodo": periodo,
                "monto_aplicado": float(det.monto_aplicado),
            }
        )
    comp = pago.comprobante
    comprobante = None
    if comp:
        comprobante = {
            "tipo": comp.tipo.value,
            "serie_numero": comp.serie_numero,
            "estado_sunat": comp.estado_sunat,
            "pdf_url": comp.pdf_url,
        }
    return JSONResponse(
        {
            "pago_id": pago.id,
            "fecha": pago.registrado_en.isoformat(),
            "miembro": m.nombre_completo if m else "—",
            "monto": float(pago.monto_total),
            "metodo": pago.metodo.value,
            "estado": pago.estado.value,
            "emision_pendiente": _emision_pendiente(pago),
            "motivo_rechazo": pago.motivo_rechazo,
            "lineas": lineas,
            "comprobante": comprobante,
        }
    )
