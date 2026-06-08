# Inventario del flujo de pagos y caja — CCPL

**Auditoría 100% diagnóstico (zzClaude-3). Cero modificaciones.** Citas `archivo:línea` reales de
`C:\ccploreto`. Plano para el módulo de caja del producto nuevo.

> ⚠️ **Nota de seguridad (hallazgo real):** `C:\ccploreto\credenciales-OpenPay.md` y
> `C:\ccploreto\DATOS-OPENPAY-CCPLORETO.txt` contienen **credenciales de producción OpenPay en
> texto plano** (Merchant ID, `sk_...`, `pk_...`) más el login del portal y creds sandbox. El
> código vivo SÍ lee de variables de entorno (ver §2); estos archivos son una **fuga a purgar**.
> El producto nuevo debe leer secretos solo de env/secret-store.

---

## 0. Modelo de datos (tablas + columnas de estado)

### `payments` — `app/models.py:375`
**Una sola tabla para TODOS los canales** (caja, portal, OpenPay, público).
- `amount`, `currency`, `payment_method` (string libre: efectivo/yape/plin/transferencia/openpay/tarjeta),
  `operation_code` (nº op bancaria), `voucher_url`
- `pagador_tipo` (titular/empresa/tercero), `pagador_nombre`, `pagador_documento` (RUC/DNI)
- **`status`** (default `"review"`) — la columna de máquina de estados central.
- `notes` (Text — **muy sobrecargado**: guarda `[CAJA]`, `[DEBT_IDS:...]`, `[CONCEPTOS_B64:...]`,
  JSON de OpenPay, y marcadores `| TX:...`)
- `related_debt_id`, `member_id`, `colegiado_id`, `reviewed_by`, `reviewed_at`, `created_at`
- **Drift modelo/DB:** el ORM NO declara `openpay_transaction_id` ni `paid_at`, pero el código
  OpenPay raw-SQL los lee/escribe (`openpay.py:243`, `:513`; `paid_at` `:604`). Existen en la DB
  viva pero no en `models.py`.

**Valores de `status` realmente usados (vocabulario fragmentado — unificar en el producto nuevo):**

| status | dónde se setea |
|---|---|
| `review` | portal/público, default — esperando validación |
| `approved` | cobro caja (`caja.py:689`), pago validado, conciliación auto |
| `pagado` | webhook OpenPay confirmado (`openpay.py:603`) |
| `rejected` | rechazo admin |
| `anulado` | anulación de caja (`caja.py:2220`) |
| `pendiente_openpay` | creando cargo OpenPay (`openpay.py:183`) |
| `esperando_pago` | OpenPay devolvió URL de checkout (`openpay.py:243`) |
| `error_openpay` | falló el cargo (`openpay.py:230`) |
| `completado` | solo se chequea para idempotencia, nunca se escribe |
| `pending` | legacy/aprobar_pago lo acepta |

### `comprobantes` — `app/models.py:628`
SUNAT. `tipo` (01=Factura, 03=Boleta, 07=NC, 08=ND), `serie`, `numero`, `total`, `igv`,
**`status`** (`pending`→`accepted`/`anulado`/`error`; el webhook escribe `accepted` mientras el UI
chequea `aceptado` — drift), `facturalo_id`, `sunat_hash`, `pdf_url`, `xml_url`, `cdr_url`,
`comprobante_ref_id` (self-FK NC→original), `payment_id`. Existe también un modelo paralelo/legacy
`ComprobanteElectronico` (`models.py:936`) **no usado** por el flujo de caja.

### `ConfiguracionFacturacion` — `app/models.py:599`
Creds facturalo.pro **por organización, en DB** (no env): `facturalo_url`, `facturalo_token`
(→`X-API-Key`), `facturalo_secret` (→`X-API-Secret`), `serie_boleta`, `serie_factura`,
`tipo_afectacion_igv` (default "20"=Exonerado), `porcentaje_igv`, `activo`.

### `sesiones_caja` — `app/models.py:860`
Sesiones de cajón. `estado` (`abierta`→`cerrada`), `monto_apertura`, `total_cobros_efectivo`,
`total_cobros_digital`, `total_egresos`, `total_esperado`, `monto_cierre`, `diferencia`,
`centro_costo_id`, `usuario_admin_id`. Una sesión abierta por `centro_costo`.

### `egresos_caja` — `app/models.py:905`
Salidas de efectivo. `estado` (`pendiente`→`liquidado`), `monto`, `monto_factura`,
`monto_devuelto` (vuelto), `responsable`.

### `notificaciones_bancarias` — `app/models.py:1041`
Emails bancarios parseados (Yape/Plin/transfers). `estado`
(`pendiente`→`conciliado`/`sin_match`/`ignorado`), `monto`, `codigo_operacion`, `fecha_operacion`,
`banco`, `tipo_operacion`, `payment_id` (matcheado), `conciliado_por`, `email_message_id` (unique
→ dedupe).

### `cuentas_receptoras` — `app/models.py:1017`
Cuentas receptoras del colegio; `email_remitente` mapea el remitente del banco a una cuenta.

### Tablas vía raw SQL (no en models.py)
`debts` (modelo `Debt` en `models_debt_management.py`, protegido): `status`
`pending/partial/paid/pagado/parcial`, `balance`, `amount`, `estado_gestion`.
`payment_debts` (junction: `payment_id`, `debt_id`, `amount_applied` — trazabilidad de parciales,
`caja.py:737`). `openpay_webhooks_pendientes` (`transaction_id` UNIQUE, `order_id`, `amount`,
`payload`, `procesado`, `procesado_at`). `operaciones_pendientes` (cola de aprobación por
sobre-límite, `caja.py:2061`). `limites_operacion` (límites monetarios RBAC).

---

## 1. FLUJO DE PAGO DE PUNTA A PUNTA

### 1A. CAJA PRESENCIAL — `app/routers/caja.py`

**Página:** `GET /caja` → `caja.py:94`. **API prefix:** `/api/caja`.

**Flujo: buscar → deudas → cobrar → comprobante**
1. **Buscar colegiado** — `GET /api/caja/buscar-colegiado` (`:230`). Por DNI/matrícula/nombre;
   devuelve resumen de deuda (count + suma de `Debt.status in pending,partial`).
2. **Obtener deudas** — `GET /api/caja/deudas/{colegiado_id}` (`:282`). `pending` saldo=amount;
   `partial` saldo=balance (defensivo contra balance corrupto). Corre
   `clasificar_deuda_para_fraccionamiento`.
3. **(Opcional) alta rápida** de colegiado — `POST /api/caja/colegiado/alta-rapida` (`:334`) —
   asigna siguiente matrícula 10-NNNN, gated por rol (`cajero/secretaria/tesorero/admin/sote`).
4. **Listar conceptos/categorías** — `GET /api/caja/conceptos`, `/categorias` (`:472`, `:503`).
5. **(Opcional) Preview** — `POST /api/caja/cobrar/preview` (`:827`): mismo pipeline cliente+items
   y renderiza PDF (`generar_pdf_preview`) **sin** tocar DB/SUNAT/correlativo. Devuelve PDF base64.
6. **COBRAR (núcleo)** — `POST /api/caja/cobrar` (`:531`, `registrar_cobro`):
   - Valida cada ítem: `deuda` (rango `monto_aplicar` ≤ saldo+0.01, soporta **parciales** zClaude-96),
     `concepto` (monto libre, chequeo stock), o `libre`.
   - Cruza `total_calculado` vs `cobro.total` (tolerancia 0.02) → `:647`.
   - **Crea Payment con `status="approved"` inmediato** (`:682-691`) — los pagos de caja están
     pre-validados, sin estado review. `notes = [CAJA] {desc} [DEBT_IDS:ids] [CONCEPTOS_B64:...]`;
     `reviewed_at=now`.
   - Si ítem `CONST-HAB` → emite certificado de habilidad, actualiza `colegiado.habilidad_vence` (`:707`).
   - **Aplica pagos a deudas** (`:726`): `balance = saldo_previo - aplicar`; `status = paid` si
     ≤0.01 si no `partial`; inserta `payment_debts(payment_id, debt_id, amount_applied)`.
   - Genera filas Debt `paid` para conceptos con `genera_deuda=True` (`:753`).
   - `db.commit()`.
   - **Emite comprobante** vía
     `FacturacionService.emitir_comprobante_por_pago(payment_id, tipo, sede_id="1", ...)` (`:784`).
     **`sede_id="1"` ⇒ series B400/F400 (Caja Oficina)** (CLAUDE.md regla 4; `obtener_serie`
     `facturacion.py:87`). Default `tipo="03"` (Boleta); `"01"` Factura si hay `cliente_ruc`.
7. **Recuperar/proxy comprobante** — `GET /api/caja/comprobante/{payment_id}` (`:1100`, resync
   desde facturalo si no hay pdf), `/comprobante/{payment_id}/pdf` (`:1177` proxy con
   X-API-Key/Secret), `/comprobantes/{comprobante_id}/pdf` (`:1239`).

**Sesiones / cierre de caja:**
- `POST /api/caja/abrir-caja` (`:1369`) — una sesión abierta por centro_costo.
- `GET /api/caja/sesion-actual` (`:1470`) — totales en vivo.
- `POST /api/caja/cerrar-caja/{sesion_id}` (`:1522`) — el cajero declara `monto_cierre`;
  `diferencia = declarado - esperado`; **diff > S/50 exige observación obligatoria** (`:1567`).
- **Cálculo de totales** — `_calcular_totales_sesion` (`:1428`): suma pagos **solo los que tienen
  Comprobante `accepted` (tipo 01/03) desde la apertura** (subquery join — excluye pagos sin
  comprobante emitido). `total_esperado = apertura + efectivo − egresos`. Métodos cash
  `{efectivo, cash, en efectivo}` (`:1425`).
- `GET /api/caja/cierre-caja/{sesion_id}/pdf` (`:1591`) → `generar_pdf_cierre`.

**Egresos:** `POST /api/caja/egreso` (`:1726`, status `pendiente`, corre `verificar_limite`);
`/egreso/{id}/liquidar` (`:1854`, factura + vuelto).

**Anulación** — `POST /api/caja/anular-cobro` (`:2020`): corre `verificar_limite('anular_cobro')`
(sobre-límite → cola en `operaciones_pendientes`, 403); emite **Nota de Crédito** vía
`emitir_nota_credito`; restaura deudas vía `restaurar_deudas_por_anulacion` (usa `[DEBT_IDS:]` en
notes — fix zClaude-82); revierte stock; setea `payment.status="anulado"` solo si la NC tuvo éxito
o no había comprobante (si no, rollback).

### 1B. PORTAL ONLINE (colegiado logueado)

**(i) Reporte manual con voucher** — `POST /api/portal/reportar-pago` (`portal_pagos.py:58`):
- Valida método ∈ `{yape, plin, transferencia, bbva, bcp, interbank, scotiabank}`; sube voucher a GCS.
- Crea `Payment(status="review")` con `notes` JSON
  `{deuda_ids, fracc_codigo, concepto, tipo_comprobante, factura_*}`.
- Corre **`matching_al_reportar`** (`motor_matching.py:25`) → (notif, **nivel 0-3**):
  - **nivel 3** (op-code exacto) → `aplicar_match` + `status="approved"` + emite comprobante.
  - **nivel 2** (monto+día+banco) → `aplicar_match` pero queda `review` para confirmación del cajero.
  - **nivel ≤1** → queda `review`, "caja validará en 24h".
- OCR: `POST /api/portal/analizar-voucher` (`:327`) — GPT-4o-mini extrae monto/op/banco de la imagen.
  RUC: `GET /api/portal/ruc/{ruc}` (apis.net.pe).

**(ii) OpenPay online (tarjeta/redirect)** — ver §2.

**Lectura:** `GET /api/colegiado/mis-pagos` (`api_colegiado_pagos.py:63`) — resumen + deudas +
catálogo + historial. `GET /api/colegiado/mi-fraccionamiento` (`:324`).
`GET /api/colegiado/pago/{id}` (`pagos_colegiado.py:64`).

### 1C. PÚBLICO (sin login) — `app/routers/pagos_publicos.py`
- `GET /pagos/deuda/{identificador}` (`:141`) — lookup DNI/matrícula, deuda + eval habilidad + beneficios.
- `POST /pagos/registrar` (`:197`) — crea `Payment(status="review")`. **Si org config
  `finanzas.validacion_automatica=True`** (`:290`): auto-aprueba, imputa FIFO inline (`:303-319`),
  vuelve al colegiado `habil`, opcionalmente emite certificado + boleta/factura. Si no, queda `review`.
- `POST /pagos/admin/validar/{pago_id}` (`:1125`) — `accion=aprobar` llama `aprobar_pago()`;
  `accion=rechazar` setea `rejected`. **TODO en el código: "Verificar que es admin" — hoy NO se
  aplica.**
- OpenPay público: `POST /pagos/openpay/iniciar-publico` (`openpay.py:282`).

---

## 2. Integración OpenPay

### Config / credenciales — `app/services/openpay_service.py:35`
Se leen **solo de entorno** (al cargar el módulo): `OPENPAY_MERCHANT_ID`, `OPENPAY_SK` (secret,
usuario de Basic-auth con password vacío — `:124`), `OPENPAY_PK`, `OPENPAY_SANDBOX` (default
"true"), `APP_BASE_URL`. Endurecimiento opcional de webhook:
`OPENPAY_WEBHOOK_HMAC_SECRET` / `_HEADER` (default `X-Openpay-Signature`) / `_ALGO` (sha256),
`OPENPAY_WEBHOOK_ALLOWED_IPS` (CIDRs).
- **Config global única — NO por organización** (a diferencia de las creds facturalo que son
  per-org en DB). Un solo merchant OpenPay para toda la app. ⚠️ El producto nuevo multi-colegio
  necesita esto **por organización**.
- Base URL centralizado y cacheado: `get_openpay_base_url()` (`:51`) → `sandbox-api.openpay.pe`
  vs `api.openpay.pe` + `/v1/{merchant}`. `reset_base_url_cache()` para invalidar.

### Creación de cargo — `crear_cargo_redirect()` (`openpay_service.py:79`)
POST `/charges` con `method=card`, `currency=PEN`, `order_id`, `redirect_url`, `due_date`
(default +48h), `confirm=false`, `send_email=false`, nombre/email del cliente. `payment_method.url`
= URL de checkout. `order_id` formato `CCPL-{id:06d}` (`construir_order_id`, `:146`).

### Endpoints — `app/routers/openpay.py`
| path | handler | propósito |
|---|---|---|
| `POST /pagos/openpay/iniciar` | `:54` | logueado. 3 flujos: **A** deuda_ids, **B** monto_directo, **C** cuota inicial de fracc. Crea `Payment(status=pendiente_openpay)`, llama OpenPay, setea `esperando_pago` + `openpay_transaction_id`, inserta `payment_debts`, HX-Redirect/302 al checkout. |
| `POST /pagos/openpay/iniciar-publico` | `:282` | igual sin login. |
| `POST /pagos/openpay/webhook` | `:432` | **handler de confirmación** (abajo). |
| `GET /pagos/openpay/webhook` | `:1128` | echo del verification-code para setup. |
| `GET /portal/pago-resultado` | `:768` | página resultado (logueado, polling). |
| `GET /pagos/resultado` | `:813` | página resultado (público). |
| `GET /pagos/resultado/estado` | `:847` | poll estado del pago (JS). |
| `GET /pagos/resultado/comprobante` | `:867` | poll comprobante emitido (zClaude-86). |
| `GET /comprobantes/payment/{id}/pdf` & `/xml` | `:1001`, `:1010` | proxy a facturalo.pro. |
| `GET /pagos/openpay/consultar/{payment_id}` | `:1020` | **fallback poll:** GET cargo directo; si OpenPay dice `completed` y la DB no, procesa ahora. |
| `GET /debug/openpay-base` | `:1146` | debug (marcado para remover en zClaude-93). |

### Handler del webhook — `openpay.py:432`
1. Resuelve IP real (CF-Connecting-IP → X-Forwarded-For → client) → `verificar_webhook_ip` (`:455`).
2. `verificar_webhook_signature(body, headers)` (`:464`) — HMAC si hay secret, si no devuelve True
   con WARN.
3. Parsea; maneja `type="verification"` (echo); solo procesa `charge.succeeded` +
   `transaction.status="completed"`.
4. **Defensa en profundidad:** re-consulta OpenPay con su propio SK (`consultar_cargo`, `:499`) —
   procesa igual si está inalcanzable, marcado para revisión manual.
5. **Encuentra el pago** (`:510`): primario por `openpay_transaction_id`; **fallback A** por tx_id
   en notes (y rellena la columna); **fallback B** por order_id. Si no lo halla → inserta en
   `openpay_webhooks_pendientes` y devuelve 200 (para que OpenPay deje de reintentar).
6. Idempotencia: salta si status ya `completado/pagado/approved` (`:564`).
7. **Rama tienda pública** (`flujo=="tienda_publica_openpay"`): `_emitir_cpe_tienda_y_stock`,
   sede_id=8 (B800/F800).
8. **Rama default:** setea `status="pagado"`, `paid_at=now`; cierra deudas ligadas (FLUJO A) o
   **`imputar_pago_a_deudas` FIFO** (FLUJO B/C, excedente anotado); recalcula habilidad vía
   `evaluar_habilidad`; **emite comprobante sede_id="8" ⇒ B800/F800 (Portal Web)** (`:734`) —
   default Boleta si colegiado y sin tipo especificado.

### Procesador reutilizable — `procesar_pago_confirmado()` (`openpay_service.py:255`)
Idempotente (`FOR UPDATE` + chequeo de status). Misma lógica que la rama default del webhook,
llamable desde webhook / reproceso / consulta directa. **Nota:** aquí la rama default **NO** setea
sede_id="8" (llama con sede default "1") — inconsistencia sutil vs el webhook inline.

### Lecciones de producción (zClaude-81b / -85 / -86)
- **zClaude-81b** (`zClaude-81b-OpenPay-Producción.md`): paso a producción; base URL centralizado;
  HMAC + IP whitelist opcionales; re-consulta como 2ª barrera; orden de switch sandbox→prod (env
  vars primero, `OPENPAY_SANDBOX=false` al final); concepto "PRUEBA TÉCNICA - NO COBRAR" S/1 para
  test en vivo + NC/refund al día siguiente.
- **zClaude-85** (`zClaude-85.md`): **bug raíz** — los endpoints de iniciar guardaban el tx_id
  solo en `notes`, no en la columna `openpay_transaction_id` → el webhook no podía matchear →
  pagos atascados en `pending`, sin imputación/SUNAT, webhooks volcados a
  `openpay_webhooks_pendientes`. Fix: persistir tx_id en columna; búsqueda robusta;
  `backfill_openpay_tx_id.py` (lee tx de notes JSON para columnas NULL);
  `reprocesar_webhooks_pendientes.py` (reproduce pendientes vía `procesar_pago_confirmado`,
  idempotente). Pagos afectados: 695/696/697/701.
- **zClaude-86** (`zClaude-86.md`): la página de agradecimiento no mostraba el comprobante;
  se agregó `/pagos/resultado/comprobante` + polling; el chequeo de status acepta `approved` y `pagado`.

### Culqi — `app/services/culqi_service.py`
Gateway alternativo completamente escrito (tokens de tarjeta + órdenes Yape/Plin + webhook HMAC)
pero **NO conectado a ningún router** — no hay router Culqi. Inactivo (confirmado en CLAUDE.md/notas).
Referencia para el producto nuevo.

---

## 3. Métodos de pago soportados — cómo se registra cada uno

| Método | Canal | `payment_method` | `status` inicial | Cómo se registra |
|---|---|---|---|---|
| **Efectivo** | Caja | `efectivo` (de `cobro.metodo_pago`, default) | `approved` inmediato | `caja.py:682` Payment + comprobante B400/F400. Cuenta como cash en cierre. |
| **Tarjeta presencial** | Caja | `tarjeta`/string libre del frontend | `approved` | Misma ruta `/cobrar`; cuenta como `digital` en cierre (no está en `_METODOS_EFECTIVO`). |
| **Yape/Plin manual** | Portal/Público | `yape`/`plin` (+transferencia/bancos) | `review` (o `approved` si matching nivel 3 o auto-validación org) | `portal_pagos.py:154` / `pagos_publicos.py:260`. Voucher → GCS (portal) o data-URI base64 (público, `:257`). Conciliado contra `notificaciones_bancarias` vía `motor_matching`/`conciliacion`. |
| **OpenPay (tarjeta online)** | Portal/Público/Tienda | `openpay` | `pendiente_openpay`→`esperando_pago`→`pagado` | INSERT raw-SQL (`openpay.py:177`); `openpay_transaction_id` + `payment_debts`. Confirmado por webhook. |
| **Culqi** | — | (reusaría `openpay_transaction_id`) | n/a | Servicio existe, no conectado. |

**Pipeline de matching de email Yape/Plin (DOS parsers, DOS callers — unificar):**
- **`app/services/email_parser.py`** (`parsear_email`, dataclass `PagoParseado`) — usado por el
  **IMAP IDLE listener** vivo (`imap_listener.py`). Clases regex por banco (BBVA/BCP/genérico),
  DKIM (Capa 1) + allowlist de dominios `DOMINIOS_BANCARIOS_VALIDOS` (Capa 2, `:62`), descarta
  "operación propia" (yapeo enviado), score 0-100. `imap_listener.py:51 guardar_notificacion` →
  inserta `NotificacionBancaria(estado=pendiente)` (dedupe por `email_message_id`) y
  `intentar_matching_automatico`.
- **`app/services/email_parsers.py`** (`detectar_y_parsear`, `ParseResult`) — usado por
  **`ConciliacionService.procesar_emails`** (path Gmail/IMAP, `conciliacion_service.py:80`).
  Parsers Scotiabank-Plin & Interbank completos; BCP/BBVA stubs ("modo estimado"). `PARSER_MAP`
  por dominio (`:294`).
- **Niveles de matching** (`motor_matching.py:25`): 3=op-code exacto→auto-conciliado;
  2=monto+día+banco→conciliado con aviso al cajero; 1=monto+semana; 0=ninguno.
- **Auto-aprobación al match:** `conciliacion.py:319` (verificar-pago realtime) y
  `portal_pagos.py:184` (nivel 3) llaman `aprobar_pago()`.

---

## 4. Qué significa "VALIDAR" un pago + quién puede (RBAC)

### Qué hace "validar/aprobar"
Hay **tres** rutas de aprobación (el producto nuevo debe consolidarlas en una):

**Primaria: `aprobar_pago()` — `app/services/aprobar_pago.py:27`** (la canónica; usada por
validar-admin + conciliación auto-realtime + auto-público):
1. Guard: solo desde `review`/`pending`; idempotente si ya `approved` (`:46-50`).
2. `status="approved"`, `reviewed_at`, `reviewed_by` (`:53`).
3. **Imputa FIFO** por `due_date asc, created_at asc` (`:57`): completo → `balance=0, status=paid`;
   parcial → `status=partial`. Excedente = `saldo_a_favor`.
4. **Recalcula habilidad** (`:84`): 0 deudas pendientes → `habil` permanente
   (`habilidad_vence=None`). Si no, `_procesar_fraccionamiento` (`:185`) — lee `notes` JSON
   `{fraccionamiento_id, numero_cuota}`; marca `FraccionamientoCuota.pagada`, avanza el plan, setea
   `habilidad_vence` temporal; si el plan se completa → todas las deudas de fracc `paid` + habil
   permanente. Fallback `_habilitar_por_fracc_generico` (`:309`) para pagos sin meta.
5. **Emite certificado** `emitir_certificado_automatico` (`:128`).
6. `commit` + **push notifications** (`:139`, `:151`).

**Secundaria: `ValidacionPagosService.aprobar_pago()` — `validacion_pagos.py:34`** — versión más
vieja basada en clase, requiere status `review`, aplica a `related_debt_id` primero y luego FIFO,
setea `condicion="Hábil"` (capitalizado — inconsistente), emite comprobante (Factura si
`pagador_tipo=="empresa"`). El wiring de ejemplo está comentado (`:273`); el endpoint admin vivo
(`pagos_publicos.py:1150`) usa `aprobar_pago()`.

**Rechazo:** `status="rejected"`, `rejection_reason` (`validacion_pagos.py:130`;
`pagos_publicos.py:1143`).

**Caja `/cobrar` NO pasa por "validar"** — escribe `status="approved"` directo (cobrado en
ventanilla ⇒ pre-confiable).

### Conciliación como disparador de validación — `app/routers/conciliacion.py` (prefix `/api/conciliacion`)
- `POST /verificar-pago` (`:273`) — realtime: matchea notificación por monto + ventana 15 min; al
  match **auto-aprueba el pago review vía `aprobar_pago(aprobado_por="auto_realtime")`** (`:324`).
- `POST /sincronizar` (`:197`) — jala Gmail/IMAP, corre `ConciliacionService.procesar_emails`
  (auto-concilia por monto + ±30min + método compatible, `conciliacion_service.py:136`).
- `POST /manual` (`:227`), `/ignorar` (`:249`), `GET /resumen`, `/notificaciones`,
  `/pagos-sin-verificar`, CRUD cuentas, `/email/*`.
- ⚠️ **`_org_id()` hardcodeado a `1` (`conciliacion.py:85`)** y **ningún endpoint de conciliación
  aplica RBAC** — abierto a cualquier caller.

### Roles & RBAC — `app/rbac/roles_permisos.py`
**5 roles base** (`ROLES_BASE`, `:351`): `admin`(100), `tesorero`(80), `cajero`(50),
`secretaria`(40), `colegiado`(10).

**Permisos** (`PERMISOS_SISTEMA` `:213`, `PERMISOS_POR_ROL` `:291`):

| Rol | ¿Puede validar/registrar pagos? |
|---|---|
| **admin** | `*` — todo (registrar, aprobar, rechazar, anular). |
| **tesorero** | `caja.*` (cobrar/anular/cierre/egresos), `pagos.*` (incl. `pagos.aprobar`, `pagos.rechazar`), `comprobantes.*`, `deudas.*`. **Autoridad total de validación.** |
| **cajero** | `caja.ver`, `caja.cobrar`, `comprobantes.emitir`, `constancias.emitir`, `pagos.ver` (NO `caja.anular`, NO `pagos.aprobar`). Registra cobros pero **no aprueba pagos del portal ni anula**. |
| **secretaria** | `pagos.ver`, `colegiados.*`, `tramites.*`, `constancias.*`. Sin aprobación de pagos. (Pero `alta-rapida` la incluye en whitelist.) |
| **colegiado** | solo lectura de sus deudas/pagos/comprobantes. |

**Mecanismos de enforcement (tres, inconsistentes):**
1. **`app/middleware/autorizacion.py`** — `requiere_permiso(modulo, accion)` (`:83`),
   `requiere_rol(*roles)` (`:103`), `requiere_nivel(n)` (`:121`), `requiere_centro_costo()` (`:135`);
   admin bypassa chequeos de permiso (`:88`). ⚠️ **Estas dependencies están definidas pero los
   routers caja/conciliacion/openpay NO las usan** — dependen de `get_current_member` (solo
   presencia de login).
2. **Chequeos inline `member.role`** — p.ej. alta-rápida `caja.py:346`
   (`cajero/secretaria/tesorero/admin/sote`).
3. **Límites monetarios** — `verificar_limite(db, org_id, operacion, monto, rol)`
   (`limites_operacion.py:51`) lee tabla `limites_operacion`; sobre-límite → 403 + cola en
   `operaciones_pendientes`. Usado por `/egreso` (`caja.py:1751`) y `/anular-cobro` (`:2051`).
   `-1`=ilimitado, `0`=bloqueado-a-cola, fail-open si no hay config. Overrides por usuario en
   `UsuarioAdmin`: `monto_maximo_sin_aprobacion`, `puede_anular`, `puede_hacer_descuentos`
   (`roles_permisos.py:175`).

> ⚠️ **Brecha RBAC clave para el producto nuevo:** los routers de dinero (`/api/caja/cobrar`,
> conciliación, openpay, `/admin/validar`) solo autentican que *alguien* esté logueado
> (`get_current_member`) — **no llaman `requiere_permiso`/`requiere_rol`**. La autorización real
> solo se aplica en egresos/anulación (vía `verificar_limite`) y un par de chequeos inline. El
> sistema RBAC (`UsuarioAdmin`/`Rol`/`Permiso`) está modelado pero mayormente **desconectado** de
> los endpoints de caja/pagos.

### Centros de costo → series (`roles_permisos.py:389`)
`OFI-PRINC`→B001/F001, + REST/CAFET/HOTEL/BAZAR/RECREAC (B002-B006). La resolución viva de series
es vía env `FACTURALO_SERIES` JSON por `sede_id` (`facturacion.py:67`), con columnas DB
`ConfiguracionFacturacion` como fallback (`:122`). Caja usa `sede_id="1"` (B400/F400), web/tienda
`sede_id="8"` (B800/F800).

---

## Inconsistencias a resolver en el producto nuevo

1. **Vocabulario de `status` fragmentado** (`approved` vs `pagado` vs `completado`; deuda `paid` vs
   `pagado`, `partial` vs `parcial`) — unificar en un enum.
2. **`openpay_transaction_id`/`paid_at`** existen en DB pero no en el ORM.
3. **Dos parsers de email** + dos tipos ParseResult haciendo lo mismo.
4. **Tres rutas de aprobación** (`aprobar_pago`, `ValidacionPagosService`, inline en `pagos_publicos`).
5. **Endpoints de dinero sin RBAC** (solo login-gated); `_org_id()` hardcodeado a `1`
   (asunción single-tenant embebida en una app "multi-tenant").
6. **Drift de status de comprobante** (`accepted` vs `aceptado`).
7. **Secretos vivos commiteados** en `credenciales-OpenPay.md` / `DATOS-OPENPAY-CCPLORETO.txt`.
8. **OpenPay es config global**, no por organización — el producto multi-colegio lo necesita per-org.

---

## Archivos clave (rutas absolutas)

- Caja: `C:\ccploreto\app\routers\caja.py` (cobrar `:531`, preview `:827`, cierre `:1522`, anular `:2020`)
- OpenPay router: `C:\ccploreto\app\routers\openpay.py` (iniciar `:54`, webhook `:432`)
- OpenPay service: `C:\ccploreto\app\services\openpay_service.py` (config `:35`, cargo `:79`, procesador `:255`)
- Portal manual: `C:\ccploreto\app\routers\portal_pagos.py` (reportar `:58`)
- Público: `C:\ccploreto\app\routers\pagos_publicos.py` (registrar `:197`, validar `:1125`)
- Aprobación: `C:\ccploreto\app\services\aprobar_pago.py:27`; `validacion_pagos.py:34`
- Conciliación: `C:\ccploreto\app\routers\conciliacion.py`; `app\services\conciliacion_service.py`
- Matching: `C:\ccploreto\app\services\motor_matching.py`
- Parsers email: `email_parser.py` (IMAP), `email_parsers.py` (Gmail/conciliación), `imap_listener.py`
- Facturación/series: `C:\ccploreto\app\services\facturacion.py` (`obtener_serie:87`)
- RBAC: `app\rbac\roles_permisos.py`, `app\middleware\autorizacion.py`, `app\services\limites_operacion.py`
- Modelos: `C:\ccploreto\app\models.py` (Payment `:375`, Comprobante `:628`, SesionCaja `:860`,
  EgresoCaja `:905`, NotificacionBancaria `:1041`)
- Scripts: `C:\ccploreto\backfill_openpay_tx_id.py`, `reprocesar_webhooks_pendientes.py`
- Lecciones prod: `zClaude-81b-OpenPay-Producción.md`, `zClaude-85.md`, `zClaude-86.md`
