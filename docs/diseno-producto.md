# Diseño del Producto: Cobranza y Emisión para Colegios Profesionales
*Documento de trabajo v1 — Junio 2026 · Codename: PagosColegios (nombre por definir)*

## 1. Visión y alcance

Un producto específico y puntual: **control de pagos corrientes y pasivo de deudas
de colegiados, correctamente identificados, con validación automática de pagos
(PagoOK) y emisión automática de comprobantes (Facturalo)**. Nada más en el MVP.

- Vertical inicial: Colegios Profesionales. Futuro (misma base): colegios
  escolares, condominios, clubes — solo cambia el vocabulario (colegiado →
  alumno/propietario/socio).
- Lo que NO es: no es el SaaS completo CCPL (sin CMS, sin asambleas, sin mesa de
  partes — esos son otros subdominios de la suite).

## 2. Arquitectura

- **Proyecto nuevo e independiente** (carpeta y repo propios, servicio Railway
  propio). Stack de la casa: FastAPI + PostgreSQL + Jinja2 + Vanilla JS.
- **Dominio:** pagos.colegiospro.org.pe (subdominio → servicio Railway propio;
  colegiospro.org.pe sigue siendo el hub comercial).
- **Multi-tenant por login** (patrón QueVendi): un colegio = un tenant; el
  usuario entra y su sesión resuelve el colegio. Subdominio blanco por colegio
  = feature premium futura, no complejidad del MVP.
- **Integraciones:** facturalo.pro api/v1 (emisión) · PagoOK (validación
  Yape/Plin/transferencias) · Fase 2: OpenPay (tarjetas online).

## 3. Lecciones de la auditoría CCPL → reglas de diseño (innegociables)

| Hallazgo en CCPL | Regla en el producto nuevo |
|---|---|
| Reglas duplicadas en 5 lugares, inconsistentes (250 vs 500; round vs ceil) | UNA fuente de verdad: tabla de configuración; el backend calcula, el front solo muestra |
| Vitalicio de 30 años aplicado por SQL manual | Vitalicio computado por el sistema (job nocturno) desde el parámetro N años |
| Afectación IGV global "20" para todo | Afectación POR CONCEPTO (10/20/30), definida por el contador del colegio; es_amazonia por colegio |
| Series en JSON global de .env | Series por colegio, en BD, parte del onboarding |
| OpenPay/credenciales en config global y archivos en texto plano | Credenciales por colegio, cifradas en BD (patrón Fernet de Facturalo); JAMÁS en archivos |
| Endpoints de dinero solo verifican login (sin RBAC) | RBAC desde el día uno: roles Administrador / Cajero / Colegiado con permisos explícitos |
| Tabla payments con estados fragmentados, 3 rutas de aprobación | Máquina de estados única: REGISTRADO → POR_VALIDAR → VALIDADO → COMPROBANTE_EMITIDO (+ RECHAZADO, ANULADO); una sola ruta de validación |
| Cliente Facturalo sin retry, sin baja, sin resumen, sin búsqueda por referencia | facturalo_client.py completo: retry con backoff, emitir/anular/baja, PDF/XML, búsqueda por referencia, es_amazonia |

## 4. Modelo de datos (núcleo)

- **colegios** — tenant: razón social, RUC, región, es_amazonia, logo, estado.
- **config_cobranza** (1:1 colegio) — los parámetros de la pantalla Configuración:
  fecha_limite_dia, vitalicio_anios, habilidad_meses_ordinaria,
  habilidad_meses_fraccionamiento, fracc_inicial_pct, fracc_cuota_minima,
  fracc_plazo_max_meses, permite_pago_parcial (bool).
- **usuarios** — por colegio, con rol (admin/cajero) + colegiados con clave de
  portal (DNI/matrícula + clave, recuperación incluida — modal Identificación).
- **colegiados** (directorio) — matrícula, DNI, nombres, contacto, condición
  (activo/vitalicio/...), habilidad_vence. Importable (CSV/Excel) y editable.
- **conceptos** (productos & servicios) — nombre, precio, afectacion_igv
  (10/20/30), periodico (bool: genera deuda mensual/anual) o puntual
  (constancias, derechos), acepta_pago_parcial (bool).
- **deudas** — colegiado + concepto + periodo (año/mes) + monto + saldo + estado.
- **pagos** — máquina de estados única; método (efectivo / yape / plin /
  transferencia / tarjeta_presencial / [openpay]); evidencia (hora voucher,
  match PagoOK); validado_por (usuario), timestamps.
- **pagos_detalle** — aplicación del pago a deudas concretas ("A pagar HOY"
  editable por línea = pago parcial por concepto).
- **comprobantes** — referencia al ID en Facturalo + tipo + serie-número +
  estado SUNAT + enlaces PDF/XML (la verdad vive en Facturalo; aquí el espejo).
- **constancias_tipos** (catálogo por colegio: nombre, plantilla, precio) y
  **constancias_emitidas**.
- **integraciones** (1:1 colegio) — credenciales Facturalo (key/secret cifradas),
  series asignadas, config PagoOK, [OpenPay fase 2].

## 5. Flujo de un pago, de punta a punta

**Portal del colegiado (maqueta 2):**
1. Identificación (DNI/matrícula + clave) → "Deudas pendientes — Sr(a) Nombre".
2. Edita "A pagar HOY" por línea (si el concepto y la config lo permiten) →
   TOTAL del día.
3. Elige método: **Yape/Plin/Otros** → paga en su app → modal "Comunicar Pagos":
   indica hora del voucher → PagoOK busca candidatos por monto+ventana horaria →
   muestra nombres enmascarados → el colegiado se reconoce → pago queda
   VALIDADO automáticamente. *Empate (2 pagos mismo monto y ventana): pasa a
   POR_VALIDAR para la cajera — nunca auto-asignar en ambigüedad.*
   [Tarjeta → OpenPay, fase 2.]
4. Pago VALIDADO → emisión automática vía Facturalo: boleta por defecto,
   factura si el colegiado registró RUC. Comprobante por correo + descargable.
5. Habilidad del colegiado se recalcula según config (X meses por ordinaria,
   Y por fraccionamiento).

**Caja presencial (maqueta 1, derecha):**
- Cajero registra pago (efectivo / POS físico del colegio = tarjeta_presencial /
  voucher Yape mostrado en ventanilla) → VALIDADO directo (el cajero ES la
  validación) → emisión automática.
- Tablero diario: totales por método, validados vs por-validar, arqueo en vivo.
- "Validar pagos": cola de los POR_VALIDAR del portal (empates PagoOK, casos
  manuales).
- "Emitir constancias": catálogo del colegio; si tiene precio, genera deuda
  puntual → cobra → boleta → PDF de la constancia.

## 6. Integraciones

**facturalo_client.py** (se implementa desde la interfaz propuesta en la
auditoría): emitir(comprobante) con retry/backoff, anular, comunicar_baja,
obtener_pdf/xml, buscar_por_referencia(pago_id), estado(comprobante_id).
Por colegio: RUC, series, key/secret, es_amazonia, afectación por concepto.
*Verificar con Facturalo: manejo del resumen diario para boletas (¿lo automatiza
el servidor de facturalo.pro o debe invocarlo el cliente?).*

**PagoOK:** endpoint de matching (monto, ventana horaria ±N min, colegio) →
candidatos con nombre enmascarado. Regla de oro: ambigüedad = humano decide.

**OpenPay (fase 2):** cuenta propia de CADA colegio (sus fondos van a sus
cuentas); credenciales en `integraciones`; parte del onboarding premium.

## 7. Roadmap

- **F1 — MVP vendible:** Configuración + Directorio (import) + Conceptos +
  Deudas + Portal colegiado con PagoOK + Caja + emisión Facturalo + reporte
  diario. RBAC incluido.
- **F2:** OpenPay online · constancias con plantillas por colegio ·
  fraccionamiento automatizado (hoy: deuda fraccionada se carga como cuotas) ·
  notificaciones (recordatorio de vencimiento por correo/WhatsApp link).
- **F3:** subdominio blanco por colegio · reportes contables/SIRE ·
  verticales nuevos (escolares, condominios, clubes) · app del cajero.

## 8. Onboarding por colegio (el checklist comercial de Sandra)

1. Convenio/contrato firmado (plan + setup).
2. Certificado digital tributario del colegio.
3. Usuario SOL secundario con permisos de web service (lección FACTURAL).
4. Alta como emisor en Facturalo: RUC, series asignadas, key/secret, es_amazonia.
5. Formulario de Configuración llenado CON el contador del colegio
   (incluida la afectación IGV por concepto — firma él).
6. Importación del padrón (plantilla CSV) y de la lista de conceptos/deudas.
7. Pago de prueba de punta a punta (Yape real de S/1 + boleta de control).
8. Capacitación a cajera (30 min) y comunicado de lanzamiento a colegiados.

## 9. Decisiones abiertas

- Nombre del producto y de la carpeta del proyecto (define la serie zzClaude).
- Colegio #2 candidato (¿ICAL? ¿Tier 1 de Sandra?) — su realidad prioriza el MVP.
- Pricing: ¿los planes ilimitados ya definidos (S/99/199/349 + setup) aplican
  tal cual a este producto, o este producto ES lo que esos planes venden?
- Migración CCPL: NO en el horizonte cercano (CCPL sigue en su plataforma);
  evaluar recién cuando el producto supere en madurez al sistema a medida.