# Reglas de negocio de cobranza — CCPL (para el formulario de Configuración)

**Auditoría 100% diagnóstico (zzClaude-3). Cero modificaciones.** Citas `archivo:línea`
reales de `C:\ccploreto`. Objetivo: la **lista completa de parámetros y casos borde** que el
formulario de Configuración por colegio del producto nuevo debe contemplar, con la **lección
aprendida** de cada uno. Varios de estos archivos son ZONA INTOCABLE — aquí solo se leyeron.

---

## ⚠️ Hallazgo transversal crítico (leer antes de diseñar el formulario)

Las reglas de cobranza están **duplicadas e inconsistentes** en al menos 5 lugares. El producto
nuevo debe **unificar lo que CCPL tiene esparcido**. Diferencias reales hoy en producción:

| Parámetro | `fraccionamiento_service.py` (admin) | `portal_colegiado.py` (portal) | `politicas_financieras.py` (default SaaS) | JS / `asistente.py` |
|---|---|---|---|---|
| Deuda mínima fraccionable | **S/ 250** (`:36`) | **250** (`:308`) | **250** (`:44`) | `asistente.py:66`=250; varios JS usan **500** |
| Cuota inicial mín | `round(total*0.20)` (`:131`) | `round(total*0.20)` (`:311`) | 20% (`:45`) | `Math.ceil(deuda*0.20)` (congelado) |
| Cuota mensual mín | **S/ 100** (`:37`) | **100** (`:324`) | **100** (`:46`) | 100 |
| N° cuotas | **2..12** (`:84`) | hasta 12 | **1..12** (`:189`) | `Math.ceil(restante/n)`, corta si <100 |

**Lección:** el umbral "500" sobrevive en JS viejos (`backups`, `portal_inactivo copy.html:299`)
mientras el backend usa 250. El form debe tener **un solo `deuda_minima_fraccionable`** consumido
por todos los flujos, y **una sola regla de redondeo** (ver §4).

---

## 1. VITALICIO (30+ años → sin cuotas ordinarias nuevas)

**No hay cálculo automático del umbral de 30 años en código vivo.** El threshold solo existe como:
- Texto del motivo por defecto: `app/services/lote_service.py:64` → `motivo="30+ años de colegiatura"`.
- Migración SQL masiva: `app/PENDIENTES/data-137-VITALICIOS-PENDIENTES.md:5068-5070` →
  `UPDATE colegiados SET condicion='vitalicio'` para los 137 colegiados con 30+ años
  (ejecución **manual en PGAdmin**, 2026-02-19).

Cómo opera VITALICIO una vez asignado (es un valor de `colegiado.condicion`, no un cómputo):

- **Suprime generación de cuotas:** `generador_deudas.py:32`
  `CONDICIONES_EXCLUIR = {'fallecido','retirado','vitalicio','baja','suspendido'}`, aplicado en
  `:77` (`func.lower(Colegiado.condicion).notin_(...)`).
- **El cálculo de deuda lo ignora:** `deuda_cuotas_service.py:170` → si
  `condicion in ('fallecido','retirado','vitalicio')` retorna deuda 0.
- **Nunca inhabilita:** `evaluar_habilidad.py:272-274` → `if condicion == "vitalicio": return False`.
- **Sigue hábil para certificados:** `models.py:535` `es_habil → condicion in ('habil','vitalicio')`;
  `emitir_certificado_service.py:108`.
- **Al marcar vitalicio se exoneran cuotas ordinarias futuras** (no las pasadas):
  `lote_service.py:103-120` → cuotas `cuota_ordinaria` `pending` con `due_date > hoy` pasan a
  `estado_gestion='exonerada'`, `status='paid'`, con snapshot para rollback.

**Parámetros para el form:** `vitalicio_anios` (=30), `exonera_solo_cuotas_futuras` (=sí).
**Lección:** el cómputo de antigüedad NO está implementado — se hizo a mano por SQL. El producto
nuevo debe automatizarlo (desde `fecha_colegiatura`) y decidir si exonera solo cuotas **futuras**
(como CCPL) o también pendientes pasadas.

---

## 2. HABILIDAD (`habilidad_vence` y meses que otorga cada pago)

Campos: `colegiado.habilidad_vence` (`models.py:513`, `DateTime`) y
`colegiado.tiene_fraccionamiento` (`models.py:514`). Se computa en varios sitios con **valores
distintos de meses**:

- **Pago de cuota ordinaria normal → vigencia 3 meses** (último día del mes resultante):
  `emitir_certificado_service.py:32-46`, `meses = 1 if en_fraccionamiento else 3`. Duplicado
  idéntico en `router_certificados.py:27`.
- **Pago de fraccionamiento → vigencia 1 mes:** misma función, rama `en_fraccionamiento`.
- **Habilidad temporal por cuota de fracc → hasta próximo vencimiento + 5 días de gracia:**
  `politicas_financieras.py:527` `vence = proxima_cuota_vencimiento + timedelta(days=dias_gracia)`,
  `dias_gracia` default 5 (`:57`). La cuota de fracc graba `habilidad_hasta = fin de mes` en
  `fraccionamiento_service.py:228`.
- **Regla especial "pago de Diciembre":** `secretaria.py:537-551` → si paga la cuota `-12`
  completa y **sin multas pendientes**, `habilidad_vence = 31/03 del año siguiente` (extensión de
  3 meses al cierre de año). NO aplica a pagos parciales (`:537 and not es_parcial`).
- **Re-habilitación por normalización de deuda:** `evaluar_habilidad.py:298` →
  `habilidad_vence = date(year, 12, 31)`.

**El "motor de habilidad" (`evaluar_habilidad.py`) NO usa fechas — usa conteos** (umbrales
configurables JSONB `org.config.finanzas.habilidad`):
- `cuotas_para_inhabilitar` default **3** (`:55`)
- `extraordinarias_para_inhabilitar` default **1** (`:56`)
- `multas_para_inhabilitar` default **1** (`:57`)
- `fracc_cuotas_para_inhabilitar` default **3** (`:58`)
- `cuotas_para_retiro` default **24** (Art. 114°, `:59`)

Lógica de inhabilidad (`evaluar_habilidad.py:169-216`): cualquier multa (`:173`), cualquier
extraordinaria (`:184`), fracc con ≥ umbral atrasadas (`:195`), o cuotas ordinarias ≥ umbral
**solo si no tiene fracc al día** (`:203-204` `fracc_al_dia = tiene_fracc and fracc_atrasadas < umbral`).
Retiro automático en `:212`.

**Parámetros para el form:** `habilidad_meses_cuota_ordinaria` (=3),
`habilidad_meses_fraccionamiento` (=1), `dias_gracia_fracc` (=5),
`regla_diciembre_extiende_a_31mar` (=sí), y los 5 umbrales de conteo:
`cuotas_inhabilita`(3), `extraordinarias`(1), `multas`(1), `fracc_atrasadas`(3), `cuotas_retiro`(24).
**Lección:** "X meses al pagar ordinaria / Y al pagar fracc" SÍ coincide con CCPL (3 vs 1), pero
hay una 3ª regla oculta (Diciembre→31/03) y la gracia de 5 días que el form debe contemplar como
parámetros separados.

---

## 3. GRACIA de nuevos colegiados (3 meses calendario incl. mes de inscripción)

`generador_deudas.py:86-104`:
```python
mes_inscripcion  = date(fc.year, fc.month, 1)
primer_mes_pago  = mes_inscripcion + relativedelta(months=3)
primer_dia_mes   = date(anio, mes, 1)
if primer_dia_mes < primer_mes_pago:
    omitidas += 1 ; continue   # en período de gracia, no genera cuota
```
El primer mes que paga = mes de inscripción + 3 meses. Ej.: inscrito en enero → primera cuota
generada es abril (gracia ene/feb/mar).

**Parámetro:** `gracia_meses` (=3, semántica "incluyendo el mes de inscripción").
**Lección:** la gracia se evalúa **al generar** la cuota, no al cobrar; depende de
`fecha_colegiatura` (si es NULL no hay gracia → genera siempre). El form debe definir el
comportamiento ante `fecha_colegiatura` faltante.

---

## 4. FRACCIONAMIENTO (fórmula congelada)

Constantes canónicas (`fraccionamiento_service.py:36-39`):
```python
DEUDA_MIN = 250.0 ; CUOTA_MENSUAL_MIN = 100.0 ; MAX_CUOTAS = 12 ; CUOTA_INICIAL_PCT = 0.20
```
Validación backend (`fraccionamiento_service.py`):
- N° cuotas 2..12: `:84`
- Total ≥ 250: `:124`
- inicial ≥ `round(total*0.20,2)`: `:131-132`
- inicial < total: `:138`
- `monto_mensual = round(saldo/n_cuotas,2)`: `:146`
- mensual ≥ 100: `:158`

**Fórmula CONGELADA del prompt (CLAUDE.md, `Math.ceil`)** en front/asistente:
- `cuotaMin = Math.ceil(deuda*0.20)`: `grabar_videos_pagos.html:1191`,
  `asistente.py:65` `math.ceil(deuda_real*0.20)`, `reactivarse.html:578`.
- `cuotaMes = Math.ceil(restante/n)`, corta si `<100`: `grabar_videos_pagos.html:1193`,
  `backup ...:721-722`.

Cronograma: cuota 0 = inicial vence **hoy** (`fraccionamiento_service.py:209`); cuotas 1..N vencen
el **día 15** del mes (`:168` `hoy.replace(day=15)+relativedelta(months=1)`).
`politicas_financieras.py:50` define `dia_vencimiento=15` configurable y `simular_fraccionamiento`
(`:257`) lista opciones n=2..12.

> **Discrepancia crítica:** el backend usa `round(...,2)` (céntimos); el front usa `Math.ceil`
> (entero hacia arriba). **Producen montos distintos.** La fórmula `Math.ceil` está marcada como
> intocable en CLAUDE.md, pero el backend que graba el cronograma usa `round`. El form del producto
> nuevo debe declarar **una sola regla de redondeo** y aplicarla en front Y backend.

**Pérdida de fracc:** **2 cuotas consecutivas impagas = alerta, NO pérdida automática**
(`generador_deudas.py:275`, `_contar_consecutivas_vencidas:351`; modelo comenta "2 consecutivas"
`models_debt_management.py:609`). Marcar `perdido` es **decisión manual**.

**Parámetros para el form:** `pct_inicial`(20), `cuota_minima`(100), `plazo_max_cuotas`(12),
`cuotas_min`(2), `deuda_minima`(250), `dia_vencimiento`(15), `interes_mensual_pct`(0,
`politicas_financieras.py:48`), `redondeo`(ceil/round), `consecutivas_para_riesgo`(2),
`perdida_automatica`(no).
**Lección:** "deuda mínima 500" obsoleta sigue viva en JS; el n° mínimo de cuotas es 2 en backend
pero 1 en el validador SaaS (`politicas_financieras.py:189`). La condonación 007 se dispara
**automáticamente** al fraccionar (ver §7).

---

## 5. FECHA LÍMITE mensual de pago

- **Generación de cuota ordinaria:** vence día **28** (`generador_deudas.py:46`
  `dia_vencimiento=28`, `:59` ajustado al último día del mes vía `monthrange`).
- **Cuotas de fraccionamiento:** día **15** (`fraccionamiento_service.py:168`;
  `politicas_financieras.py:50`).

**Parámetros:** `dia_limite_cuota_ordinaria` (=28) y `dia_limite_cuota_fracc` (=15).
**Lección:** CCPL maneja **dos fechas límite separadas**; el form debe permitir ambas, no una sola.

---

## 6. PAGO PARCIAL / amortización parcial por concepto

**Sí está soportado, parcialmente.** Estado: `Debt.status` admite `partial`
(`models_debt_management.py:38`, `DebtStatus.PARTIAL`).

- **Secretaría (caja admin):** `secretaria.py:432-453` — pago parcial **solo para 1 deuda a la
  vez** (`:436` lanza error si `len(deudas)!=1`); valida `0 < monto ≤ saldo`; marca
  `status='partial'`, reduce `balance` (`:501-512`).
- **Caja:** `caja.py:725,864` "zClaude-96: soporta pagos parciales".
- **OpenPay (online):** imputación automática vía `imputar_pago_a_deudas`
  (`deuda_cuotas_service.py:402`), orden **más antigua primero** (cuotas ordinarias por periodo
  ASC, luego otras por due_date ASC, `:434-455`); deja `status='partial'` si queda saldo (`:464`).

**Parámetros:** `pago_parcial_por_concepto` (sí/no) + sub-opción `parcial_multi_deuda` (hoy NO,
solo 1) + `orden_imputacion` (antigua primero).
**Lección:** el parcial multi-deuda solo existe en el flujo online (imputación automática); en
ventanilla está restringido a una deuda — **inconsistencia a unificar** en el producto nuevo.

---

## 7. CONDONACIÓN (Acuerdo 007-2026)

`servicio_condona_007.py`. Constantes `:34-49`:
```python
ACUERDO_FECHA = 2026-02-26 ; ACUERDO_VIGENCIA = 2027-12-31
PERIODO_CORTE = "2019" ; MULT_ASAMBLEA_CODIGO="MULT-INA" ; MULT_ELECCION_CODIGO="MULT-ELE"
```
Se dispara **automáticamente** al crear fraccionamiento (`fraccionamiento_service.py:274-289`,
`aplicar_acuerdo_007=True` default `:72`).

Qué condona (SQL `:90-129`):
- Cuotas ordinarias con periodo ≤ **2019**: `LENGTH(periodo)=4 AND periodo<='2019'` o
  `LENGTH>4 AND LEFT(periodo,4)<='2019'` (maneja formatos anuales y rangos `2019-07:12`).
- Multas de asamblea `MULT-INA` con `LEFT(periodo,4)<='2019'`.

Qué NO condona: multas de elección `MULT-ELE` (nunca), cuotas 2020+, deudas con `balance=0`, ya
condonadas (`:106`).

Vigencia: si `hoy > 2027-12-31` retorna `fuera_vigencia` (`:80`). Cada fila → `balance=0,
status='paid', estado_gestion='condonada'` + `DebtAction` de auditoría (`:150-184`).

**Variante por texto (no por código de concepto):** `asistente.py:54-62` y `api_publico.py:167-172`
clasifican condonable por **substring** `"elecci"/"votaci"` en el nombre del concepto y
`periodo<=2019`. Es una **2ª implementación paralela**.

**Parámetros para el form:** `condonacion_activa` (bool), `condonacion_periodo_corte` (=2019),
`condonacion_vigencia_desde/hasta`, lista `conceptos_condonables` (cuotas ord. + multas asamblea),
lista `conceptos_nunca_condonables` (elecciones), `condona_al_fraccionar` (=sí).
**Lección:** la regla "sin 'elecci'" se implementa de **dos formas** (código de concepto
`MULT-ELE` vs substring `"elecci"`). El form debe permitir **clasificar conceptos como
condonables/no-condonables explícitamente**, no por nombre.

---

## 8. CASOS BORDE de producción (con lección aprendida)

1. **Prorrateo de descuento estacional** (`deuda_cuotas_service.py:342-398`): Ene-Feb 20%, Marzo
   10%, después 0%, **solo a cuotas futuras** del año en curso, no a deuda atrasada.
   *Lección:* el descuento por pago anticipado prorratea sobre periodos futuros — parámetro extra
   no contemplado en el spec inicial del form.

2. **Periodos en formatos heterogéneos** (`deuda_cuotas_service.py:196-235`): `'YYYY'`,
   `'YYYY-MM'`, `'YYYY-MM:MM'` (rango), `'YYYY-MM,MM:MM'` (complejo).
   *Lección:* la deuda histórica migrada del Excel no tiene periodo limpio; el parsing debe
   tolerar rangos. Un `periodo` malformado (`'0225'`) se **descarta silenciosamente** (`:204`).

3. **Parser de texto libre de periodos** (`periodo_parser.py`): convierte "enero a diciembre 2017",
   "nov y dic 2018", "ene, marz-dic 2009", datetimes.
   *Lección:* la migración trae meses escritos en prosa con abreviaturas inconsistentes
   (`set/sep/setiembre`, `marz`). El producto nuevo necesita un normalizador equivalente o
   **forzar formato canónico al importar**.

4. **Cuotas ordinarias NO estaban en filas hasta migración** (`deuda_cuotas_service.py:8`):
   originalmente se **inferían** (Meses obligados − pagados − exceptuados); ahora están
   materializadas en `debts`.
   *Lección:* conviven dos modelos mentales (inferida vs registrada). El producto nuevo debe
   elegir uno desde el día 1.

5. **Pago de caja sin deuda vinculada** (`deuda_cuotas_service.py:88-105`): el periodo pagado se
   detecta por **regex en `Payment.notes`** (`"[CAJA] Cuota Ordinaria 2024-03"`).
   *Lección:* pagos manuales antiguos no tienen `related_debt_id`; el "está pagado" depende de
   parsear texto libre — **frágil**. El producto nuevo debe ligar pago↔deuda con FK siempre.

6. **Filas espejo de fracc en `debts`** (`fraccionamiento_cuotas_service.py`, zClaude-84): el
   cronograma vive en `fraccionamiento_cuotas` Y se duplica en `debts`
   (`debt_type='fraccionamiento'`), con idempotencia **solo por código** (regex `num:N` en notes,
   sin UNIQUE en BD, `:20-21`).
   *Lección:* doble fuente de verdad para cuotas de fracc; riesgo de duplicados si falla el parsing
   de notes.

7. **Amortización parcial en cierre de año** (`secretaria.py:536-537`): un pago parcial sobre
   diciembre NO otorga la extensión a 31/03.
   *Lección:* las reglas de habilidad tienen excepciones por "pago completo vs parcial".

8. **Fracc cobrado como "cuota_ordinaria"** (`generador_deudas.py:314`): al generar la Debt de una
   cuota de fracc vencida, `debt_type="cuota_ordinaria"` (comentario "se cobra como cuota").
   *Lección:* el tipo de deuda no siempre refleja su origen → **contaminación de los conteos de
   habilidad**.

9. **Race condition en generación** (`generador_deudas.py:158`): `IntegrityError` → rollback +
   cuenta como omitida (idempotencia por `UniqueConstraint uq_deuda_concepto_periodo_colegiado`,
   `models_debt_management.py:169`).
   *Lección:* la generación debe ser idempotente por (concepto, periodo, colegiado).

10. **`fail-open` de límites** (`limites_operacion.py:78`): sin config → permite.
    *Lección:* ausencia de regla = permitir, no bloquear. Decidir conscientemente esta política
    en el producto nuevo.

---

## 9. Tabla `limites_operacion` (qué controla)

No es de cobranza per se; controla **autorizaciones por monto y rol** en operaciones de caja
(`limites_operacion.py`). Columnas: `limite_cajero`, `limite_admin`, `limite_finanzas`,
`aprobador_siguiente`, `activo`, `descripcion`, `base_legal`, `operacion`, `organization_id`
(`:65-75`, `:136-143`). Semántica: `-1`=sin límite (`:87`), `0`=no permitido→cola salvo aprobador
'ninguno' (`:97`), monto≤límite→permitido, monto>límite→cola de aprobación (`:115-131`). Roles en
`_COL_ROL` (`:39-48`). Operaciones típicas: `anular_cobro`, devoluciones, fraccionamientos.

**Para el form:** matriz `operacion × rol → límite S/` con `aprobador_siguiente`.
**Lección:** anular/condonar/devolver caros escalan; toda condonación además requiere doble firma
(`models_debt_management.py:457 REQUIERE_APROBACION`).

---

## 10. Generación de deuda (`generador_deudas.py`)

- **Cuotas ordinarias** (`:39`): periodicidad **mensual**, monto de
  `ConceptoCobro.codigo='CUOT-ORD'.monto_base` (`:72`; default **20.0** si falta,
  `deuda_cuotas_service.py:154`). Vence día 28 (`:46`). Excluye `CONDICIONES_EXCLUIR` (`:77`),
  respeta gracia (`:86`), omite si ya existe deuda del periodo (`:107`) o ya pagó (`:119`). Tras
  generar, **sincroniza condiciones** de todos (`:170-190`).
- **Cuotas de fraccionamiento vencidas** (`:222`): por cada cuota `fecha_vencimiento < hoy` no
  pagada genera Debt (`CUOT-FRAC`), actualiza `cuotas_atrasadas`, alerta si ≥2 consecutivas. No
  marca perdido.

**Parámetros para el form:** `monto_cuota_ordinaria` (con historial por periodo — comentado pero
no implementado, `deuda_cuotas_service.py:143-148`), `periodicidad` (=mensual),
`dia_generacion/vencimiento`, `condiciones_excluidas` (lista).
**Lección:** el monto de cuota es **único y global** (no hay versionado temporal real ni por
colegio en código); si históricamente cambió, hoy se aplica el `monto_base` actual a todos los
periodos. El producto nuevo debería versionar el monto por periodo.

---

## RESUMEN — parámetros que el formulario de Configuración debe exponer

**Vitalicio:** `vitalicio_anios` (=30), `exonera_solo_cuotas_futuras` (=sí).

**Habilidad:** `meses_pago_ordinaria` (=3), `meses_pago_fraccionamiento` (=1),
`dias_gracia_fracc` (=5), `regla_diciembre_extiende_a_31mar` (=sí), umbrales de conteo:
`cuotas_inhabilita`(3), `extraordinarias`(1), `multas`(1), `fracc_atrasadas`(3), `cuotas_retiro`(24).

**Gracia nuevos:** `gracia_meses` (=3, incl. mes inscripción).

**Fraccionamiento:** `pct_inicial`(20), `cuota_minima`(100), `plazo_max_cuotas`(12),
`cuotas_min`(2), `deuda_minima`(250), `dia_vencimiento`(15), `interes_pct`(0),
`redondeo`(ceil/round), `consecutivas_para_riesgo`(2), `perdida_automatica`(no).

**Fecha límite:** `dia_limite_ordinaria`(28), `dia_limite_fracc`(15).

**Pago parcial:** `permite_parcial`(sí), `parcial_multi_deuda`(no),
`orden_imputacion`(antigua primero).

**Condonación:** `activa`, `periodo_corte`(2019), `vigencia_desde/hasta`,
`conceptos_condonables`, `conceptos_nunca_condonables`, `auto_al_fraccionar`(sí).

**Descuento estacional:** `ene_feb_pct`(20), `marzo_pct`(10), `solo_futuras`(sí).

**Generación:** `monto_cuota_ordinaria` (versionable por periodo), `periodicidad`(mensual),
`condiciones_excluidas`.

**Límites de operación:** matriz `operacion × rol`, `aprobador_siguiente`,
`doble_firma_para`(condonación/exoneración/devolución).

---

## Archivos clave (rutas relativas a `C:\ccploreto\`)

`app/services/evaluar_habilidad.py`, `deuda_cuotas_service.py`, `fraccionamiento_service.py`,
`fraccionamiento_cuotas_service.py`, `generador_deudas.py`, `colegiado_alta_service.py`,
`servicio_condona_007.py`, `limites_operacion.py`, `politicas_financieras.py`,
`emitir_certificado_service.py`, `lote_service.py`, `periodo_parser.py`,
`app/utils/fraccionamiento_clasif.py`, `app/models_debt_management.py`, `app/models.py`,
`app/routers/{portal_colegiado,secretaria,caja,openpay,asistente,api_publico}.py`.

> **ZONA INTOCABLE recordatorio:** `evaluar_habilidad.py`, `deuda_cuotas_service.py`,
> `models_debt_management.py` y la fórmula `Math.ceil` de fraccionamiento son intocables (CLAUDE.md).
> Este documento solo los leyó para extraer el conocimiento — el producto nuevo es un proyecto aparte.
