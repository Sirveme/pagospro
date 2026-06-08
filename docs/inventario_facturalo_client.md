# Inventario del cliente Facturalo.pro (api/v1) — CCPL

**Auditoría 100% diagnóstico (zzClaude-3). Cero modificaciones.** Todas las citas son
`archivo:línea` reales del repo `C:\ccploreto`. Este documento es el plano para extraer
un `facturalo_client.py` genérico y reutilizable para el producto nuevo de Colegios.

---

## 0. Hechos arquitectónicos clave (leer antes de diseñar)

- **Un solo punto de integración HTTP real:** `app/services/facturacion.py`. Todo lo demás
  o llama a `FacturacionService` (emisión) o hace un `httpx.GET` crudo contra la misma
  base URL para proxear PDF/XML/estado.
- **Las credenciales NO están en `.env`.** En `.env` solo vive `FACTURALO_SERIES` (el JSON
  serie→sede). El base URL, token y secret se leen de la tabla DB `configuracion_facturacion`
  **por organización**.
- **Base URL:** `config.facturalo_url` (default del modelo `https://facturalo.pro/api/v1`,
  `app/models.py:613`; default rbac `app/rbac/comprobante.py:109`). Existe **un literal
  hardcodeado**: `app/routers/pagos_publicos.py:1194`.
- **Auth:** siempre dos headers: `X-API-Key: config.facturalo_token` y
  `X-API-Secret: config.facturalo_secret` (en `pagos_publicos.py:1200-1201` van en minúsculas
  `x-api-key`/`x-api-secret`).
- **Drift de modelos:** existen DOS definiciones ORM de la misma tabla `configuracion_facturacion`.
  `app/models.py:615` declara `facturalo_secret`; el modelo de `app/rbac/comprobante.py` NO lo
  tiene (solo `facturalo_token`, `facturalo_empresa_id`). El cliente genérico debe estandarizar
  una sola definición.

---

## 1. MAPA — archivo:función → endpoint facturalo → qué hace

Todos los endpoints son relativos a `config.facturalo_url` (= `.../api/v1`).

### Emisión — `POST /comprobantes`

| archivo:línea | función | endpoint | qué hace |
|---|---|---|---|
| `app/services/facturacion.py:1162` | `_enviar_a_facturalo` | `POST {url}/comprobantes` | **Sender central.** Emite boleta/factura y reenvía NC/ND (`07`/`08`) con referencia. Arma payload de campos planos, postea con X-API-Key/Secret, parsea respuesta, retorna éxito/CDR/hash/urls. POST en `:1251-1259`; parseo en `:1265-1283`. |
| `app/services/facturacion.py:160` | `emitir_comprobante_por_pago` | (vía `_enviar_a_facturalo`) | **Orquestador.** Guarda contra duplicado (`:181`), valida pago aprobado (`:191`), resuelve cliente + serie + correlativo, arma items, crea fila `Comprobante`, envía, y al éxito persiste `facturalo_id/response/sunat_code/hash/pdf_url/xml_url/cdr_url` y **resincroniza serie/numero a los valores reales de facturalo** (`:320-327`), incrementa `ultimo_numero_*` (`:329-332`). |
| `app/services/facturacion.py:352` | `emitir_nota_credito` | `POST {url}/comprobantes` (bloque httpx propio `:536-545`) | Emite **Nota de Crédito `07`** referenciando el original. Resuelve la **serie/numero SUNAT real** desde `original.facturalo_response.comprobante` (`:471-479`) para evitar `REFERENCIA_REQUERIDA`. Envía `documento_ref_tipo/serie/numero` + `motivo_nota`. Soporta NC **parcial** vía `monto`. |
| `app/services/facturacion.py:1339` | `emitir_comprobante_automatico` | (vía service) | Auto-emite al aprobar pago si `config.emitir_automatico`; tipo `01` si `pagador_tipo=="empresa"`, si no `03`. |

### Estado / archivos — `GET`

| archivo:línea | endpoint | qué hace |
|---|---|---|
| `app/routers/caja.py:1133` (`obtener_comprobante_pago`) | `GET /comprobantes/{facturalo_id}` | Lazy-fetch: si no hay `pdf_url` o sigue pendiente, jala el comprobante, guarda `pdf_url/xml_url/hash_cpe`, voltea `pending→accepted` cuando `estado=="aceptado"` (`:1150-1153`). |
| `app/routers/caja.py:1212` (`descargar_pdf_comprobante`) | `GET /comprobantes/{facturalo_id}/pdf` | Proxy autenticado → streamea PDF al navegador. |
| `app/routers/caja.py:1261` (`descargar_pdf_por_comprobante`) | `GET /comprobantes/{facturalo_id}/pdf` | Mismo proxy por id de comprobante (sirve también PDFs de NC/ND). |
| `app/routers/caja.py:3011` (`sync_sunat_estados`) | `GET /comprobantes/{facturalo_id}` | **Batch poller.** Para comprobantes aceptados sin `codigo_sunat`, jala y mergea `codigo_sunat/mensaje_sunat/estado` dentro de `facturalo_response.comprobante` (`flag_modified`). |
| `app/routers/pagos_publicos.py:1194` | `GET https://facturalo.pro/api/v1/comprobantes/{id}/pdf` (**URL hardcodeada**) | Proxy PDF del portal usando token/secret de DB. |
| `app/routers/openpay.py:945` `_proxy_facturalo_archivo` (usado `:1007` pdf, `:1016` xml) | proxea `pdf_url`/`xml_url` | Streamea los archivos almacenados con headers de auth. |
| `app/routers/caja.py:2437` (`reenviar_comprobante`) | (re-POST vía `_enviar_a_facturalo`) | Reenvío manual de pendientes/rechazados. |

### Anulación / NC

- `app/routers/caja.py:2020` `anular_cobro` → llama `emitir_nota_credito` (`:2101`), marca el original
  `anulado`, restaura deudas vía `restaurar_deudas_por_anulacion`. Soporta parcial (`monto`) y total.
  Hace rollback si la NC falla y existía un comprobante (`:2235-2241`).
- `app/services/comprobante_anulacion_service.py:42` `restaurar_deudas_por_anulacion` —
  **NO llama a facturalo**; restaura `debts` desde el marcador `[DEBT_IDS:...]` en `payment.notes`.
  Idempotente, omite fraccionamiento.

### Quién llama a `emitir_comprobante_por_pago`

`app/routers/caja.py:784` (cobro caja, sede 1), `app/routers/openpay.py:731` (webhook, sede 8),
`app/routers/api_tienda.py:222` y `:453` (tienda, sede 8), `app/routers/pagos_publicos.py:373`
(portal), `app/services/validacion_pagos.py:254`, y scripts raíz `reemitir_cpe_820.py:20`,
`reemitir_cpe_820_v2.py:26`.

### Endpoints facturalo que NO se usan

No hay llamada a `/comprobantes/anular`, `/comunicacion-baja`, `/resumen-diario`, `/resumenes`,
`/notas`, ni `/buscar`. La anulación de boletas se hace **solo** emitiendo una NC (`07`); **no
hay comunicación de baja** ni **resumen diario de boletas**. La búsqueda por referencia externa
se envía (`referencia_externa`) pero nunca se consulta de vuelta.

---

## 2. Datos por-colegio que el cliente necesita (y de dónde se leen)

| Dato | Origen |
|---|---|
| RUC, razón social, nombre comercial, dirección, ubigeo | DB `configuracion_facturacion` (`models.py:604-608`). Usado en `pdf_preview_boleta` y reportes; **NO se envía en el payload de emisión** (facturalo tiene los datos del emisor ligados a la cuenta/token). |
| API base URL | `config.facturalo_url` (`models.py:613`; default rbac `https://facturalo.pro/api/v1` `comprobante.py:109`). |
| API Key / Secret | `config.facturalo_token` (→ `X-API-Key`) / `config.facturalo_secret` (→ `X-API-Secret`) (`models.py:614-615`). `facturalo_empresa_id` (`:616`) existe pero **nunca se referencia** (campo muerto). |
| **Series** | `.env` `FACTURALO_SERIES` JSON (`.env:43`): sede `"1"`=Oficina (B400/F400, NC BC40/FC40), sede `"8"`=Portal Web (B800/F800, NC BC80/FC80). Parseado `facturacion.py:67-84`, resuelto en `obtener_serie` `:87-131`. Fallback a `config.serie_boleta/serie_factura` (`:122-131`). También columnas por-`CentroCosto` `serie_boleta/serie_factura` (`models.py:737-738`) **no usadas**. |
| **`es_amazonia`** | **NO EXISTE en todo el código.** No hay manejo de amazonía en absoluto. ⚠️ Crítico: CCPL es Loreto = zona amazónica; ver brechas §5. |
| Datos del adquirente | `_obtener_datos_cliente` `facturacion.py:646-695`: empresa→`tipo_doc 6` (RUC) desde `payment.pagador_*`; tercero→`tipo_doc 1`; si no, colegiado DNI/nombre/dir/email; fallback `tipo_doc 0`/`00000000`/`CLIENTE VARIOS`. Códigos tipo-doc: `1`=DNI, `6`=RUC, `0`=sin doc. |
| Afectación IGV por concepto | `config.tipo_afectacion_igv` (default org `"20"`, `models.py:617`) Y per-`ConceptoCobro.tipo_afectacion_igv` (`app/rbac/concepto_cobro.py:818`). Ver §3. |
| `porcentaje_igv` | `config.porcentaje_igv` (`models.py:618`, default 0). |

---

## 3. Manejo de afectaciones (inafecto 30 / exonerado 20 / gravado 10)

**Catálogo de códigos:** `app/routers/catalogo.py:32` →
`TIPOS_AFECTACION_IGV = ("10","20","30")` (10=Gravado, 20=Exonerado, 30=Inafecto). El UI
ofrece los tres (`templates/pages/admin/catalogo.html:476-478`). El **default en todos lados
es `"20"` (exonerado)** — fallback `catalogo.py:241`, defaults de modelo, seeds.

**Cómo llega un código al ítem del comprobante** (lógica real en `facturacion.py`):

- El **valor a nivel-org** `self.config.tipo_afectacion_igv` es el que se estampa en la mayoría
  de los ítems, **NO el valor per-concepto**:
  - Ítems de deuda/concepto: `_construir_items` `:904` `tipo_afect = self.config.tipo_afectacion_igv`,
    aplicado `:937`; IGV `:938` = `0 if tipo_afect=="20" else round(valor_venta*0.18,2)`.
  - Ítem único fallback `:1010-1011`.
  - Ítems NC `:431-437`, `:636-637`.
  - Payload final `:1204` cae al `config.tipo_afectacion_igv`.
- El **override per-ítem solo existe en la ruta JSON de tienda OpenPay** (`_construir_items` Caso B,
  `:964-970`): lee flag de ítem `afecto_igv` → `True→"10"`, `False→"20"`, si no, default.
  IGV `:987` = `*0.18 if "10" else 0`.
- El valor per-`ConceptoCobro.tipo_afectacion_igv` (p.ej. alquileres = `"10"` en
  `concepto_cobro.py:269,283,297`) se guarda en el concepto pero **NO se lee** al armar ítems
  desde deudas. CCPL corre `tipo_afectacion_igv="20"` global (`reportes.py:94` "IGV: por defecto
  exonerado (CCPL tipo_afectacion = 20)"), así que los códigos gravados per-concepto nunca fluyen.
- **El inafecto `"30"` es aceptado por catálogo/UI pero nunca manejado en la matemática de
  emisión** — solo existen chequeos `"10"` vs no-`"10"` y `"20"`. Un ítem `"30"` se trata como
  IGV 0 (igual que exonerado): el monto sale bien pero el código 30 va verbatim en el campo.

**Descomposición de gravado (`"10"`):** el monto guardado se trata como **IGV-incluido**:
`subtotal = monto/1.18`, `igv = monto - subtotal` (`facturacion.py:433-434`, `:637`; preview caja
`:1019-1021` usa `config.porcentaje_igv`).

> **Lección para el producto nuevo:** un colegio amazónico (como CCPL) opera mayormente **exonerado/inafecto**.
> El cliente genérico debe (a) respetar el `tipo_afectacion_igv` **por concepto**, no solo el default org,
> (b) manejar explícitamente el código `30` (inafecto), y (c) tener un flag `es_amazonia` que ajuste la
> afectación por defecto. Hoy CCPL "resuelve" todo con un `"20"` global, lo que es un atajo, no una regla.

---

## 4. Cliente HTTP / base URL / auth / parseo / almacenamiento

- **Librería:** `httpx.AsyncClient` en todo. Timeout de emisión `30.0s`
  (`facturacion.py:536`, `:1250`); GET proxies `10–15s` (`caja.py:1131,1210,1259,3007`).
- **Construcción base URL:** f-string `f"{self.config.facturalo_url}/comprobantes"`
  (+ `/{facturalo_id}` y `/{facturalo_id}/pdf`). Un único URL completo hardcodeado en
  `pagos_publicos.py:1194`.
- **Headers de auth:** `Content-Type: application/json` + `X-API-Key` + `X-API-Secret`.
- **Retry:** **NINGUNO.** Sin backoff ni reintento. `reenviar_comprobante` (`caja.py:2387`) es
  reenvío manual del usuario; `sync_sunat_estados` es batch poller de `codigo_sunat` faltante.
  No hay reintento automático ante timeout/5xx.
- **Parseo de éxito** (`facturacion.py:1267`): éxito requiere
  `status_code in [200,201] AND data.get("exito")`. Lee `data["comprobante"]` →
  `id, codigo_sunat, mensaje_sunat, hash_cpe, numero, serie, numero_formato`; y `data["archivos"]`
  → `pdf_url, xml_url, cdr_url`.
- **Parseo de error** (`:1285`): `data.get("mensaje", data.get("error","Error desconocido"))`.
  Excepciones mapeadas: `TimeoutException`→"Timeout…", `RequestError`→"Error de conexión…",
  genérico→"Error inesperado…" (`:1294-1299`; variante NC `:587-602` deja status `error`).
- **Almacenamiento de CDR + hash + estado SUNAT** (fila `Comprobante`, `models.py:628-665`):
  `facturalo_id`, `facturalo_response` (JSON completo), `sunat_response_code` (`codigo_sunat`,
  "0"=aceptado), `sunat_response_description` (`mensaje_sunat`), `sunat_hash` (`hash_cpe`),
  `pdf_url`, `xml_url`, `cdr_url` (la **Constancia de Recepción / CDR**). La serie/numero SUNAT
  reales viven **dentro** de `facturalo_response.comprobante`; `comprobantes.numero` es solo un
  contador interno CCPL — ver `utils/comprobantes.py:14-30` (`get_numero_display` prefiere
  `facturalo_response.comprobante.numero_formato`) y `get_estado_display:33-57` (mapea
  `codigo_sunat`: 0→ACEPTADO, ≠0→OBSERVADO, accepted-sin-code→ENVIADO, si no PENDIENTE/ANULADO).

---

## 5. Lo que el cliente actual NO cubre (y un colegio necesitará)

**Endpoints / capacidades faltantes:**

1. **No hay comunicación de baja.** SUNAT anula boletas vía resumen y facturas vía comunicación
   de baja. CCPL solo emite NC `07` — correcto contablemente, pero no es una baja SUNAT real.
2. **No hay resumen diario de boletas.** Según la config del emisor, las boletas pueden requerir
   resumen diario — no implementado.
3. **Notas de débito (`08`) a medias:** `obtener_serie` maneja `"08"` (`:116-120`) y
   `_enviar_a_facturalo` agrega ref para `("07","08")` (`:1217`), pero **no existe método
   `emitir_nota_debito`** ni caller — la ND no puede crearse hoy.
4. **No hay "buscar por referencia externa":** `referencia_externa` (`PAGO-{id}`, `NC-PAGO-{id}`)
   se envía pero nunca se consulta; la detección de duplicados depende solo de la DB local.
5. **No hay retry/backoff automático**; el reenvío es manual.

**Hardcodeado / específico de CCPL:**

6. **`org_id`/organización efectivamente hardcodeado a `1`** en varias rutas de dinero
   (`caja.py:2375`, `:2395`, scripts raíz). No es genérico.
7. **`es_amazonia` no existe** — sin lógica de exoneración amazónica. CCPL usa un `tipo_afectacion_igv="20"`
   global en su lugar. Un colegio amazónico necesita manejo explícito.
8. **`config.facturalo_secret` ausente del modelo `app/rbac/comprobante.py`** (sí está en `models.py`).
   Dos definiciones ORM rivales de `configuracion_facturacion`/`comprobantes` — estandarizar una.
9. **`facturalo_empresa_id`** existe pero nunca se usa — campo muerto.
10. **El `tipo_afectacion_igv` per-concepto se ignora en emisión** (solo el flag `afecto_igv` de la
    tienda OpenPay lo sobreescribe). El cliente genérico debe respetar el código de cada concepto.
11. **Código de ítem hardcodeado** `"SRV001"` (servicios) / `"PRD001"`/`"PRD"` (tienda); unidad
    `"ZZ"` para servicios, `"NIU"` para bienes. Sin códigos de producto desde catálogo.
12. **Correlativos `numero`/`serie` poco confiables localmente** — facturalo es la fuente de
    verdad (ya manejado, pero el cliente genérico debe leer siempre `facturalo_response.comprobante`).
13. **Datos del emisor (RUC/dirección) NO van en el payload** — se asumen ligados a la cuenta/token.
    No soporta multi-emisor bajo un mismo token.
14. **Mapeo de series es un JSON global de env** keyed por `sede_id` (string), no per-org en DB —
    no es multi-tenant seguro para un cliente genérico.
15. **Moneda hardcodeada `"PEN"`**, `forma_pago` casi siempre `"Contado"`; descripciones con nombres
    de meses peruanos y formato de ítem de 4 líneas específico de CCPL (`_construir_items`).

---

## 6. Propuesta de interfaz `facturalo_client.py` genérico (solo firmas + docstrings)

> Sin implementar. Captura todo lo que CCPL hace HOY más lo que le falta a un colegio.
> La config por-colegio se inyecta (no se lee de globals/env).

```python
from dataclasses import dataclass
from typing import Optional, Literal
from decimal import Decimal

# ---------------------------------------------------------------------------
# Configuración por-colegio (lo que hoy está disperso en .env + DB + hardcode)
# ---------------------------------------------------------------------------

@dataclass
class FacturaloConfig:
    """Credenciales y parámetros tributarios de UN colegio.

    Reemplaza la lectura dispersa de configuracion_facturacion (DB) + FACTURALO_SERIES
    (.env) + literales hardcodeados. Todo per-org, inyectado, nada global.
    """
    base_url: str                 # default "https://facturalo.pro/api/v1"
    api_key: str                  # -> header X-API-Key  (hoy facturalo_token)
    api_secret: str               # -> header X-API-Secret (hoy facturalo_secret)
    ruc: str
    razon_social: str
    es_amazonia: bool = False     # ⚠️ HOY NO EXISTE; ajusta afectación por defecto
    afectacion_default: Literal["10", "20", "30"] = "20"  # 10 grav / 20 exo / 30 inaf
    porcentaje_igv: Decimal = Decimal("0")
    # Mapeo serie por sede/canal y tipo de comprobante (hoy JSON global por sede):
    #   series[("oficina","03")] = "B400" ; series[("web","01")] = "F800" ; etc.
    series: dict[tuple[str, str], str] = None
    timeout_emision: float = 30.0
    timeout_consulta: float = 15.0
    reintentos: int = 0           # ⚠️ HOY 0; el genérico debe permitir >0


@dataclass
class Adquirente:
    """Datos del cliente del comprobante (boleta/factura)."""
    tipo_doc: Literal["0", "1", "6"]   # 0 sin doc / 1 DNI / 6 RUC
    num_doc: str
    nombre: str
    direccion: Optional[str] = None
    email: Optional[str] = None


@dataclass
class ItemComprobante:
    """Una línea del comprobante. afectacion per-ítem (hoy se ignora salvo tienda)."""
    descripcion: str
    cantidad: Decimal
    valor_unitario: Decimal            # interpretado IGV-incluido si afectacion=="10"
    afectacion: Literal["10", "20", "30"]
    codigo_producto: str = "SRV001"    # hoy hardcode; debe venir del catálogo
    unidad: str = "ZZ"                 # ZZ servicios / NIU bienes


@dataclass
class ResultadoEmision:
    """Respuesta normalizada (hoy esparcida en columnas de Comprobante)."""
    exito: bool
    facturalo_id: Optional[str]        # UUID en facturalo.pro
    serie: Optional[str]               # serie SUNAT REAL (de facturalo_response)
    numero: Optional[str]
    numero_formato: Optional[str]
    codigo_sunat: Optional[str]        # "0" = aceptado
    mensaje_sunat: Optional[str]
    hash_cpe: Optional[str]
    pdf_url: Optional[str]
    xml_url: Optional[str]
    cdr_url: Optional[str]             # Constancia de Recepción
    raw: dict                          # facturalo_response completo
    error: Optional[str] = None


class FacturaloClient:
    """Cliente genérico y reutilizable de facturalo.pro api/v1.

    Reemplaza app/services/facturacion.py. Un FacturaloClient = un colegio
    (config inyectada). Sin estado global, sin lectura de .env, sin org_id=1.
    """

    def __init__(self, config: FacturaloConfig) -> None:
        """Guarda la config inyectada. NO toca DB ni env."""

    async def emitir(
        self,
        tipo: Literal["01", "03"],     # 01 Factura / 03 Boleta
        canal: str,                    # "oficina" | "web" | ...  -> resuelve serie
        adquirente: Adquirente,
        items: list[ItemComprobante],
        forma_pago: str = "Contado",
        moneda: str = "PEN",
        observaciones: Optional[str] = None,
        referencia_externa: Optional[str] = None,
    ) -> ResultadoEmision:
        """POST /comprobantes. Resuelve serie por (canal,tipo), arma payload,
        envía con X-API-Key/Secret, parsea CDR/hash/estado. Aplica afectacion
        per-ítem y el ajuste es_amazonia. Con reintentos si config.reintentos>0."""

    async def emitir_nota_credito(
        self,
        comprobante_original: ResultadoEmision,
        motivo: str,
        items: Optional[list[ItemComprobante]] = None,  # None = NC total
        monto_parcial: Optional[Decimal] = None,
    ) -> ResultadoEmision:
        """POST /comprobantes tipo 07. Resuelve serie/numero SUNAT REALES del
        original (evita REFERENCIA_REQUERIDA). Soporta NC total y parcial."""

    async def emitir_nota_debito(                         # ⚠️ HOY NO IMPLEMENTADO
        self,
        comprobante_original: ResultadoEmision,
        motivo: str,
        items: list[ItemComprobante],
    ) -> ResultadoEmision:
        """POST /comprobantes tipo 08. Brecha actual: CCPL no puede emitir ND."""

    async def consultar(self, facturalo_id: str) -> ResultadoEmision:
        """GET /comprobantes/{id}. Refresca estado/codigo_sunat/urls (lazy-fetch)."""

    async def buscar_por_referencia(                      # ⚠️ HOY NO IMPLEMENTADO
        self, referencia_externa: str
    ) -> Optional[ResultadoEmision]:
        """GET /comprobantes?referencia_externa=... Detección de duplicados
        contra facturalo, no solo DB local. Brecha actual."""

    async def obtener_pdf(self, facturalo_id: str) -> bytes:
        """GET /comprobantes/{id}/pdf con auth. Para proxear al navegador."""

    async def obtener_xml(self, facturalo_id: str) -> bytes:
        """GET /comprobantes/{id}/xml con auth."""

    async def anular(                                    # ⚠️ HOY = NC; falta baja real
        self,
        comprobante_original: ResultadoEmision,
        motivo: str,
    ) -> ResultadoEmision:
        """Anula. HOY CCPL solo emite NC 07. Un colegio puede necesitar
        comunicación de baja (facturas) / resumen de anulación (boletas)."""

    async def comunicacion_baja(                          # ⚠️ HOY NO IMPLEMENTADO
        self, comprobantes: list[ResultadoEmision], motivo: str
    ) -> dict:
        """POST comunicación de baja SUNAT para facturas. Brecha actual."""

    async def resumen_diario(                             # ⚠️ HOY NO IMPLEMENTADO
        self, fecha: str, comprobantes: list[ResultadoEmision]
    ) -> dict:
        """POST resumen diario de boletas. Brecha actual (puede ser obligatorio
        según config del emisor)."""
```

### Resumen de brechas a cubrir por el cliente genérico

| Capacidad | CCPL hoy | Producto nuevo |
|---|---|---|
| Emitir boleta/factura | ✅ `_enviar_a_facturalo` | ✅ `emitir` |
| Nota de crédito (total/parcial) | ✅ `emitir_nota_credito` | ✅ `emitir_nota_credito` |
| Nota de débito | ⚠️ a medias (sin método) | ✅ `emitir_nota_debito` |
| Consultar estado/CDR/hash | ✅ lazy-fetch + batch | ✅ `consultar` |
| Obtener PDF/XML | ✅ proxy | ✅ `obtener_pdf/xml` |
| Buscar por referencia | ❌ se envía, no se consulta | ✅ `buscar_por_referencia` |
| Comunicación de baja | ❌ | ✅ `comunicacion_baja` |
| Resumen diario boletas | ❌ | ✅ `resumen_diario` |
| Retry/backoff | ❌ manual | ✅ `config.reintentos` |
| Afectación per-concepto | ❌ usa default org | ✅ per-ítem |
| `es_amazonia` | ❌ inexistente | ✅ flag de config |
| Multi-org (no org_id=1) | ❌ | ✅ config inyectada |

---

## Archivos clave (rutas absolutas)

- `C:\ccploreto\app\services\facturacion.py` — **el cliente entero a genericizar**
- `C:\ccploreto\app\services\comprobante_anulacion_service.py`
- `C:\ccploreto\app\utils\comprobantes.py`
- `C:\ccploreto\app\services\pdf_preview_boleta.py`
- `C:\ccploreto\app\models.py` (líneas 599-665), `C:\ccploreto\app\rbac\comprobante.py`
- `C:\ccploreto\app\rbac\concepto_cobro.py` (seed de afectación)
- `C:\ccploreto\app\routers\catalogo.py` (`TIPOS_AFECTACION_IGV`), `caja.py`, `openpay.py`,
  `pagos_publicos.py`, `api_tienda.py`, `app\services\validacion_pagos.py`
- `C:\ccploreto\.env` (solo la clave `FACTURALO_SERIES`)
- Scripts raíz: `reemitir_cpe_820.py`, `reemitir_cpe_820_v2.py`, `test_items_820.py`, `test_ref_nc.py`
