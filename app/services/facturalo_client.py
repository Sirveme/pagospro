"""Cliente genérico y reutilizable de facturalo.pro api/v1.

Implementa la interfaz propuesta en docs/inventario_facturalo_client.md y cubre
las brechas detectadas en CCPL:
  - retry con backoff exponencial (config.reintentos) para red/5xx; NUNCA 4xx.
  - auth X-API-Key / X-API-Secret por organización (config inyectada).
  - es_amazonia + afectación POR ÍTEM (no default global) — regla 4.
  - excepciones propias (FacturaloError, FacturaloRechazado).
  - logging de cada llamada SIN credenciales.

Un FacturaloClient = una organización. Sin estado global, sin lectura de .env,
sin org_id=1. La config (incl. credenciales ya descifradas) se inyecta.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal, Optional

import httpx

logger = logging.getLogger("pagos.facturalo")

# Mapa tipo de comprobante SUNAT.
TIPO_FACTURA = "01"
TIPO_BOLETA = "03"
TIPO_NOTA_CREDITO = "07"
TIPO_NOTA_DEBITO = "08"

_IGV_TASA = Decimal("0.18")
_CENT = Decimal("0.01")


# ---------------------------------------------------------------------------
# Excepciones propias
# ---------------------------------------------------------------------------


class FacturaloError(Exception):
    """Error de comunicación o inesperado con facturalo.pro."""


class FacturaloRechazado(FacturaloError):
    """facturalo/SUNAT rechazó el comprobante (4xx o exito=False). No reintentar."""

    def __init__(self, mensaje: str, *, status_code: int | None = None, raw: dict | None = None):
        super().__init__(mensaje)
        self.status_code = status_code
        self.raw = raw or {}


# ---------------------------------------------------------------------------
# Configuración por-organización (inyectada)
# ---------------------------------------------------------------------------


@dataclass
class FacturaloConfig:
    """Credenciales y parámetros tributarios de UNA organización."""

    base_url: str
    api_key: str  # -> X-API-Key
    api_secret: str  # -> X-API-Secret
    ruc: str
    razon_social: str
    es_amazonia: bool = False
    afectacion_default: Literal["10", "20", "30"] = "20"
    porcentaje_igv: Decimal = Decimal("0")
    # series[(canal, tipo)] = serie. Ej.: ("oficina","03") -> "B400".
    series: dict[tuple[str, str], str] = field(default_factory=dict)
    timeout_emision: float = 30.0
    timeout_consulta: float = 15.0
    reintentos: int = 3  # nº de reintentos para red/5xx (CCPL tenía 0)
    backoff_base: float = 0.5  # segundos; espera = backoff_base * 2**intento


@dataclass
class Adquirente:
    """Datos del cliente del comprobante."""

    tipo_doc: Literal["0", "1", "6"]  # 0 sin doc / 1 DNI / 6 RUC
    num_doc: str
    nombre: str
    direccion: Optional[str] = None
    email: Optional[str] = None


@dataclass
class ItemComprobante:
    """Línea del comprobante. Afectación POR ÍTEM (regla 4)."""

    descripcion: str
    cantidad: Decimal
    valor_unitario: Decimal  # IGV-incluido si afectacion == "10"
    afectacion: Literal["10", "20", "30"]
    codigo_producto: str = "SRV001"
    unidad: str = "ZZ"  # ZZ servicios / NIU bienes


@dataclass
class ResultadoEmision:
    """Respuesta normalizada de facturalo."""

    exito: bool
    facturalo_id: Optional[str] = None
    serie: Optional[str] = None
    numero: Optional[str] = None
    numero_formato: Optional[str] = None
    codigo_sunat: Optional[str] = None  # "0" = aceptado
    mensaje_sunat: Optional[str] = None
    hash_cpe: Optional[str] = None
    pdf_url: Optional[str] = None
    xml_url: Optional[str] = None
    cdr_url: Optional[str] = None
    raw: dict = field(default_factory=dict)
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# Cliente
# ---------------------------------------------------------------------------


class FacturaloClient:
    """Cliente facturalo.pro api/v1. Un cliente = una organización."""

    def __init__(self, config: FacturaloConfig) -> None:
        self.config = config

    # -- infra HTTP ---------------------------------------------------------

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "X-API-Key": self.config.api_key,
            "X-API-Secret": self.config.api_secret,
        }

    def _url(self, path: str) -> str:
        return f"{self.config.base_url.rstrip('/')}/{path.lstrip('/')}"

    async def _request(
        self,
        metodo: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        timeout: float | None = None,
        espera_binario: bool = False,
    ) -> httpx.Response:
        """HTTP con retry/backoff para red y 5xx. NUNCA reintenta 4xx (regla)."""
        url = self._url(path)
        to = timeout or self.config.timeout_consulta
        intentos = max(0, self.config.reintentos) + 1
        ultimo_exc: Exception | None = None

        for intento in range(intentos):
            try:
                logger.info(
                    "facturalo %s %s (intento %d/%d) ruc=%s",
                    metodo, path, intento + 1, intentos, self.config.ruc,
                )
                async with httpx.AsyncClient(timeout=to) as client:
                    resp = await client.request(
                        metodo, url, headers=self._headers, json=json, params=params
                    )
                # 4xx: error del cliente -> rechazo, no reintentar.
                if 400 <= resp.status_code < 500:
                    raise FacturaloRechazado(
                        self._mensaje_error(resp),
                        status_code=resp.status_code,
                        raw=self._safe_json(resp),
                    )
                # 5xx: error del servidor -> reintentar.
                if resp.status_code >= 500:
                    raise httpx.HTTPStatusError(
                        f"5xx: {resp.status_code}", request=resp.request, response=resp
                    )
                return resp
            except FacturaloRechazado:
                raise  # 4xx: burbujea sin reintentar
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                ultimo_exc = exc
                if intento < intentos - 1:
                    await asyncio.sleep(self.config.backoff_base * (2 ** intento))
                    continue
                logger.warning("facturalo %s %s agotó reintentos: %s", metodo, path, exc)

        raise FacturaloError(
            f"Sin respuesta de facturalo tras {intentos} intento(s): {ultimo_exc}"
        )

    @staticmethod
    def _safe_json(resp: httpx.Response) -> dict:
        try:
            data = resp.json()
            return data if isinstance(data, dict) else {"data": data}
        except (ValueError, TypeError):
            return {}

    @classmethod
    def _mensaje_error(cls, resp: httpx.Response) -> str:
        data = cls._safe_json(resp)
        return data.get("mensaje") or data.get("error") or f"HTTP {resp.status_code}"

    # -- payload ------------------------------------------------------------

    def _resolver_serie(self, canal: str, tipo: str) -> Optional[str]:
        return self.config.series.get((canal, tipo))

    def _item_payload(self, item: ItemComprobante) -> dict:
        """Arma una línea con su afectación e IGV. Gravado = IGV-incluido."""
        afect = item.afectacion or self.config.afectacion_default
        cantidad = Decimal(item.cantidad)
        unit = Decimal(item.valor_unitario)
        bruto = (cantidad * unit).quantize(_CENT, rounding=ROUND_HALF_UP)
        if afect == "10":  # gravado: el monto guardado incluye IGV
            valor_venta = (bruto / (Decimal("1") + _IGV_TASA)).quantize(_CENT, ROUND_HALF_UP)
            igv = (bruto - valor_venta).quantize(_CENT, ROUND_HALF_UP)
        else:  # exonerado (20) / inafecto (30): sin IGV
            valor_venta = bruto
            igv = Decimal("0")
        return {
            "codigo": item.codigo_producto,
            "descripcion": item.descripcion,
            "unidad": item.unidad,
            "cantidad": float(cantidad),
            "valor_unitario": float((valor_venta / cantidad).quantize(_CENT, ROUND_HALF_UP)) if cantidad else 0.0,
            "valor_venta": float(valor_venta),
            "igv": float(igv),
            "tipo_afectacion_igv": afect,
        }

    def _emision_payload(
        self,
        tipo: str,
        adquirente: Adquirente,
        items: list[ItemComprobante],
        forma_pago: str,
        moneda: str,
        observaciones: Optional[str],
        referencia_externa: Optional[str],
    ) -> dict:
        lineas = [self._item_payload(i) for i in items]
        total = round(sum(l["valor_venta"] + l["igv"] for l in lineas), 2)
        igv_total = round(sum(l["igv"] for l in lineas), 2)
        payload: dict = {
            "tipo_comprobante": tipo,
            "moneda": moneda,
            "forma_pago": forma_pago,
            "es_amazonia": self.config.es_amazonia,
            "cliente": {
                "tipo_documento": adquirente.tipo_doc,
                "numero_documento": adquirente.num_doc,
                "nombre": adquirente.nombre,
                "direccion": adquirente.direccion,
                "email": adquirente.email,
            },
            "items": lineas,
            "igv_total": igv_total,
            "total": total,
        }
        if observaciones:
            payload["observaciones"] = observaciones
        if referencia_externa:
            payload["referencia_externa"] = referencia_externa
        return payload

    @staticmethod
    def _parsear_emision(resp: httpx.Response) -> ResultadoEmision:
        data = FacturaloClient._safe_json(resp)
        exito = resp.status_code in (200, 201) and bool(data.get("exito"))
        comp = data.get("comprobante", {}) or {}
        arch = data.get("archivos", {}) or {}
        if not exito:
            return ResultadoEmision(
                exito=False,
                raw=data,
                error=data.get("mensaje") or data.get("error") or "Error desconocido",
            )
        return ResultadoEmision(
            exito=True,
            facturalo_id=str(comp.get("id")) if comp.get("id") is not None else None,
            serie=comp.get("serie"),
            numero=str(comp.get("numero")) if comp.get("numero") is not None else None,
            numero_formato=comp.get("numero_formato"),
            codigo_sunat=comp.get("codigo_sunat"),
            mensaje_sunat=comp.get("mensaje_sunat"),
            hash_cpe=comp.get("hash_cpe"),
            pdf_url=arch.get("pdf_url"),
            xml_url=arch.get("xml_url"),
            cdr_url=arch.get("cdr_url"),
            raw=data,
        )

    # -- API pública --------------------------------------------------------

    async def emitir(
        self,
        tipo: Literal["01", "03"],
        canal: str,
        adquirente: Adquirente,
        items: list[ItemComprobante],
        forma_pago: str = "Contado",
        moneda: str = "PEN",
        observaciones: Optional[str] = None,
        referencia_externa: Optional[str] = None,
    ) -> ResultadoEmision:
        """POST /comprobantes. Boleta (03) o Factura (01)."""
        if not items:
            raise FacturaloRechazado("No hay ítems para emitir.")
        payload = self._emision_payload(
            tipo, adquirente, items, forma_pago, moneda, observaciones, referencia_externa
        )
        serie = self._resolver_serie(canal, tipo)
        if serie:
            payload["serie"] = serie
        resp = await self._request(
            "POST", "comprobantes", json=payload, timeout=self.config.timeout_emision
        )
        return self._parsear_emision(resp)

    async def emitir_nota_credito(
        self,
        comprobante_original: ResultadoEmision,
        motivo: str,
        items: Optional[list[ItemComprobante]] = None,
        monto_parcial: Optional[Decimal] = None,
    ) -> ResultadoEmision:
        """POST /comprobantes tipo 07. Referencia serie/numero SUNAT reales."""
        payload: dict = {
            "tipo_comprobante": TIPO_NOTA_CREDITO,
            "motivo_nota": motivo,
            "documento_ref_serie": comprobante_original.serie,
            "documento_ref_numero": comprobante_original.numero,
            "es_amazonia": self.config.es_amazonia,
        }
        if items is not None:
            payload["items"] = [self._item_payload(i) for i in items]
        if monto_parcial is not None:
            payload["monto"] = float(monto_parcial)
        resp = await self._request(
            "POST", "comprobantes", json=payload, timeout=self.config.timeout_emision
        )
        return self._parsear_emision(resp)

    async def emitir_nota_debito(
        self,
        comprobante_original: ResultadoEmision,
        motivo: str,
        items: list[ItemComprobante],
    ) -> ResultadoEmision:
        """POST /comprobantes tipo 08 (brecha que CCPL no cubría)."""
        payload = {
            "tipo_comprobante": TIPO_NOTA_DEBITO,
            "motivo_nota": motivo,
            "documento_ref_serie": comprobante_original.serie,
            "documento_ref_numero": comprobante_original.numero,
            "es_amazonia": self.config.es_amazonia,
            "items": [self._item_payload(i) for i in items],
        }
        resp = await self._request(
            "POST", "comprobantes", json=payload, timeout=self.config.timeout_emision
        )
        return self._parsear_emision(resp)

    async def estado(self, facturalo_id: str) -> ResultadoEmision:
        """GET /comprobantes/{id}. Refresca estado/codigo_sunat/urls."""
        resp = await self._request("GET", f"comprobantes/{facturalo_id}")
        return self._parsear_emision(resp)

    async def anular(
        self, comprobante_original: ResultadoEmision, motivo: str
    ) -> ResultadoEmision:
        """Anula emitiendo Nota de Crédito total (patrón CCPL)."""
        return await self.emitir_nota_credito(comprobante_original, motivo)

    async def comunicar_baja(
        self, comprobantes: list[ResultadoEmision], motivo: str
    ) -> dict:
        """POST comunicación de baja SUNAT (facturas)."""
        payload = {
            "motivo": motivo,
            "comprobantes": [
                {"serie": c.serie, "numero": c.numero} for c in comprobantes
            ],
        }
        resp = await self._request(
            "POST", "comunicaciones-baja", json=payload, timeout=self.config.timeout_emision
        )
        return self._safe_json(resp)

    async def buscar_por_referencia(
        self, referencia_externa: str
    ) -> Optional[ResultadoEmision]:
        """GET /comprobantes?referencia_externa=... Detección de duplicados."""
        resp = await self._request(
            "GET", "comprobantes", params={"referencia_externa": referencia_externa}
        )
        data = self._safe_json(resp)
        resultados = data.get("comprobantes") or data.get("data") or []
        if not resultados:
            return None
        comp = resultados[0]
        return ResultadoEmision(
            exito=True,
            facturalo_id=str(comp.get("id")) if comp.get("id") is not None else None,
            serie=comp.get("serie"),
            numero=str(comp.get("numero")) if comp.get("numero") is not None else None,
            codigo_sunat=comp.get("codigo_sunat"),
            pdf_url=(comp.get("archivos") or {}).get("pdf_url"),
            raw=comp,
        )

    async def obtener_pdf(self, facturalo_id: str) -> bytes:
        """GET /comprobantes/{id}/pdf con auth."""
        resp = await self._request(
            "GET", f"comprobantes/{facturalo_id}/pdf", espera_binario=True
        )
        return resp.content

    async def obtener_xml(self, facturalo_id: str) -> bytes:
        """GET /comprobantes/{id}/xml con auth."""
        resp = await self._request(
            "GET", f"comprobantes/{facturalo_id}/xml", espera_binario=True
        )
        return resp.content
