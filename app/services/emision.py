"""Servicio de emisión de comprobantes (orquesta facturalo_client).

emitir_para_pago(db, pago_id):
  - Arma el comprobante desde pagos_detalle (boleta por defecto; factura si el
    miembro tiene ruc_facturacion), con afectación POR LÍNEA según el concepto
    y es_amazonia de la organización (regla 4).
  - Llama facturalo_client, persiste en `comprobantes` y transiciona el pago a
    COMPROBANTE_EMITIDO.

GUARDAS (nunca perder un pago por fallo de emisión):
  - Sin integración Facturalo (credenciales ausentes) -> NO falla: el pago queda
    VALIDADO con emisión pendiente y un Comprobante placeholder que registra el
    motivo. Permite operar la demo y los pilotos antes del alta SUNAT.
  - Error de Facturalo -> el pago queda VALIDADO + emisión pendiente, se loguea,
    y caja ofrece "Reintentar emisión".

Nota de diseño: como models.py es zona intocable en zzClaude-2, "emisión
pendiente" NO es una columna: se deriva de `pago.estado == VALIDADO` (validado
pero sin comprobante emitido). El motivo se guarda en Comprobante.estado_sunat.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    Comprobante,
    Deuda,
    EstadoPago,
    Integracion,
    Miembro,
    Organizacion,
    Pago,
    TipoComprobante,
)
from app.services.cifrado import CifradoError, descifrar
from app.services.facturalo_client import (
    Adquirente,
    FacturaloClient,
    FacturaloConfig,
    FacturaloError,
    ItemComprobante,
)

logger = logging.getLogger("pagos.emision")

# Códigos cortos para Comprobante.estado_sunat (String(40)).
SIN_INTEGRACION = "EMISION_PENDIENTE_SIN_INTEGRACION"
ERROR_EMISION = "EMISION_PENDIENTE_ERROR"
ACEPTADO = "ACEPTADO"


@dataclass
class ResultadoEmisionPago:
    emitido: bool
    emision_pendiente: bool
    motivo: Optional[str] = None
    pdf_url: Optional[str] = None
    comprobante_id: Optional[int] = None


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _periodo_txt(anio: int, mes: Optional[int]) -> str:
    return f"{anio}-{mes:02d}" if mes else str(anio)


def _tipo_para(miembro: Miembro) -> TipoComprobante:
    ruc = (miembro.ruc_facturacion or "").strip()
    return TipoComprobante.factura if ruc else TipoComprobante.boleta


def _comprobante_de(db: Session, pago: Pago, miembro: Miembro) -> Comprobante:
    """Devuelve el Comprobante del pago, creándolo si no existe."""
    comp = pago.comprobante
    if comp is None:
        comp = Comprobante(pago_id=pago.id, tipo=_tipo_para(miembro))
        db.add(comp)
        db.flush()
    return comp


def _marcar_pendiente(
    db: Session, pago: Pago, miembro: Miembro, codigo: str, motivo: str
) -> ResultadoEmisionPago:
    comp = _comprobante_de(db, pago, miembro)
    comp.tipo = _tipo_para(miembro)
    comp.estado_sunat = codigo
    # El pago permanece VALIDADO (emisión pendiente).
    db.commit()
    logger.warning("emisión pendiente pago=%s motivo=%s", pago.id, motivo)
    return ResultadoEmisionPago(
        emitido=False, emision_pendiente=True, motivo=motivo, comprobante_id=comp.id
    )


def _config_facturalo(org, integ: Integracion) -> Optional[FacturaloConfig]:
    """Construye la config inyectada o None si faltan credenciales."""
    try:
        api_key = descifrar(integ.facturalo_api_key_cifrado)
        api_secret = descifrar(integ.facturalo_api_secret_cifrado)
    except CifradoError as exc:
        logger.error("no se pudo descifrar credenciales org=%s: %s", org.id, exc)
        return None
    if not api_key or not api_secret:
        return None
    series: dict[tuple[str, str], str] = {}
    if integ.serie_boleta:
        series[("oficina", "03")] = integ.serie_boleta
    if integ.serie_factura:
        series[("oficina", "01")] = integ.serie_factura
    return FacturaloConfig(
        base_url=settings.facturalo_base_url,
        api_key=api_key,
        api_secret=api_secret,
        ruc=org.ruc,
        razon_social=org.razon_social,
        es_amazonia=org.es_amazonia,
        series=series,
    )


def _adquirente_de(m: Miembro) -> Adquirente:
    ruc = (m.ruc_facturacion or "").strip()
    if ruc:
        return Adquirente(tipo_doc="6", num_doc=ruc, nombre=m.nombre_completo, email=m.email)
    if (m.dni or "").strip():
        return Adquirente(tipo_doc="1", num_doc=m.dni, nombre=m.nombre_completo, email=m.email)
    return Adquirente(tipo_doc="0", num_doc="00000000", nombre=m.nombre_completo or "CLIENTE VARIOS")


def _items_de(db: Session, pago: Pago) -> list[ItemComprobante]:
    items: list[ItemComprobante] = []
    for det in pago.detalle:
        deuda = db.get(Deuda, det.deuda_id)
        concepto = deuda.concepto
        periodo = _periodo_txt(deuda.periodo_anio, deuda.periodo_mes)
        items.append(
            ItemComprobante(
                descripcion=f"{concepto.nombre} {periodo}".strip(),
                cantidad=Decimal("1"),
                valor_unitario=Decimal(str(det.monto_aplicado)),
                afectacion=concepto.afectacion_igv.value,  # 10 / 20 / 30 por línea
            )
        )
    return items


def emitir_para_pago(db: Session, pago_id: int) -> ResultadoEmisionPago:
    """Emite (o deja pendiente) el comprobante de un pago VALIDADO."""
    pago = db.get(Pago, pago_id)
    if pago is None:
        raise ValueError(f"Pago {pago_id} no existe.")
    if pago.estado == EstadoPago.comprobante_emitido:
        comp = pago.comprobante
        return ResultadoEmisionPago(
            emitido=True,
            emision_pendiente=False,
            pdf_url=comp.pdf_url if comp else None,
            comprobante_id=comp.id if comp else None,
        )
    if pago.estado != EstadoPago.validado:
        raise ValueError(
            f"Solo se emite desde VALIDADO; pago {pago_id} está {pago.estado.value}."
        )

    miembro = db.get(Miembro, pago.miembro_id)
    org = db.get(Organizacion, pago.organizacion_id)
    integ = org.integracion if org else None

    # GUARD 1: sin integración / sin credenciales.
    if integ is None:
        return _marcar_pendiente(
            db, pago, miembro, SIN_INTEGRACION,
            "La organización no tiene integración Facturalo configurada.",
        )
    config = _config_facturalo(org, integ)
    if config is None:
        return _marcar_pendiente(
            db, pago, miembro, SIN_INTEGRACION,
            "Faltan credenciales Facturalo (alta SUNAT pendiente).",
        )

    tipo = _tipo_para(miembro)
    tipo_sunat = "01" if tipo == TipoComprobante.factura else "03"
    cliente = FacturaloClient(config)
    try:
        resultado = asyncio.run(
            cliente.emitir(
                tipo=tipo_sunat,
                canal="oficina",
                adquirente=_adquirente_de(miembro),
                items=_items_de(db, pago),
                referencia_externa=f"PAGO-{pago.id}",
            )
        )
    except FacturaloError as exc:
        # GUARD 2: error de red/SUNAT -> pendiente, nunca perder el pago.
        return _marcar_pendiente(db, pago, miembro, ERROR_EMISION, f"Error de emisión: {exc}")

    if not resultado.exito:
        return _marcar_pendiente(
            db, pago, miembro, ERROR_EMISION,
            resultado.error or "Facturalo rechazó el comprobante.",
        )

    # Éxito: persiste y transiciona el pago.
    comp = _comprobante_de(db, pago, miembro)
    comp.tipo = tipo
    comp.facturalo_id = resultado.facturalo_id
    comp.serie_numero = resultado.numero_formato or (
        f"{resultado.serie}-{resultado.numero}" if resultado.serie else None
    )
    comp.estado_sunat = ACEPTADO if resultado.codigo_sunat == "0" else (
        resultado.codigo_sunat or "ENVIADO"
    )
    comp.pdf_url = resultado.pdf_url
    comp.xml_url = resultado.xml_url
    comp.emitido_en = _ahora()
    pago.estado = EstadoPago.comprobante_emitido
    db.commit()
    logger.info("comprobante emitido pago=%s facturalo_id=%s", pago.id, comp.facturalo_id)
    return ResultadoEmisionPago(
        emitido=True,
        emision_pendiente=False,
        pdf_url=comp.pdf_url,
        comprobante_id=comp.id,
    )
