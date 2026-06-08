"""API de configuración por organización. RBAC: require_admin en TODO endpoint.

Toca config de cobranza, directorio de miembros y conceptos (afectación IGV por
concepto — regla 4). Importación CSV con csv stdlib (NO pandas): vista previa +
importación transaccional todo-o-nada + reporte de filas rechazadas.
Las validaciones de negocio viven en el backend (regla 1).
"""

from __future__ import annotations

import csv
import io
import json

from fastapi import APIRouter, Depends, HTTPException, UploadFile, status
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    AfectacionIGV,
    Concepto,
    CondicionMiembro,
    Integracion,
    Miembro,
    Periodicidad,
    Usuario,
)
from app.seguridad import require_admin
from app.services import conciliacion
from app.services.cifrado import cifrar

router = APIRouter(prefix="/api/config", tags=["config"])


# ---------------------------------------------------------------------------
# 1a. Cobranza / Habilidad / Fraccionamiento
# ---------------------------------------------------------------------------


def _config_dict(cfg) -> dict:
    return {
        "fecha_limite_dia": cfg.fecha_limite_dia,
        "vitalicio_anios": cfg.vitalicio_anios,
        "habilidad_meses_ordinaria": cfg.habilidad_meses_ordinaria,
        "habilidad_meses_fraccionamiento": cfg.habilidad_meses_fraccionamiento,
        "fracc_inicial_pct": float(cfg.fracc_inicial_pct),
        "fracc_cuota_minima": float(cfg.fracc_cuota_minima),
        "fracc_plazo_max_meses": cfg.fracc_plazo_max_meses,
        "permite_pago_parcial": cfg.permite_pago_parcial,
    }


@router.get("/cobranza")
def ver_config_cobranza(usuario: Usuario = Depends(require_admin)) -> JSONResponse:
    cfg = usuario.organizacion.config
    if cfg is None:
        return JSONResponse({"detail": "Sin configuración."}, status_code=404)
    return JSONResponse(_config_dict(cfg))


class ConfigCobranzaIn(BaseModel):
    # Rangos sensatos validados en backend (el front no calcula nada).
    fecha_limite_dia: int = Field(ge=1, le=28)
    vitalicio_anios: int = Field(ge=1, le=100)
    habilidad_meses_ordinaria: int = Field(ge=0, le=60)
    habilidad_meses_fraccionamiento: int = Field(ge=0, le=60)
    fracc_inicial_pct: float = Field(ge=0, le=100)
    fracc_cuota_minima: float = Field(ge=0, le=100_000)
    fracc_plazo_max_meses: int = Field(ge=1, le=120)
    permite_pago_parcial: bool


@router.put("/cobranza")
def actualizar_config_cobranza(
    datos: ConfigCobranzaIn,
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    cfg = usuario.organizacion.config
    if cfg is None:
        raise HTTPException(status_code=404, detail="Sin configuración.")
    for campo, valor in datos.model_dump().items():
        setattr(cfg, campo, valor)
    db.commit()
    return JSONResponse(_config_dict(cfg))


# ---------------------------------------------------------------------------
# 1b. Directorio (miembros)
# ---------------------------------------------------------------------------

MIEMBRO_CABECERAS = [
    "matricula", "dni", "nombres", "apellidos", "email", "celular",
    "condicion", "ruc_facturacion",
]


@router.get("/miembros")
def listar_miembros(
    q: str = "",
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    consulta = select(Miembro).where(Miembro.organizacion_id == usuario.organizacion_id)
    q = (q or "").strip()
    if q:
        patron = f"%{q}%"
        consulta = consulta.where(
            (Miembro.dni.ilike(patron))
            | (Miembro.matricula.ilike(patron))
            | (Miembro.nombres.ilike(patron))
            | (Miembro.apellidos.ilike(patron))
        )
    filas = db.scalars(consulta.order_by(Miembro.apellidos).limit(100)).all()
    return JSONResponse(
        {
            "miembros": [
                {
                    "id": m.id,
                    "matricula": m.matricula,
                    "dni": m.dni,
                    "nombre": m.nombre_completo,
                    "email": m.email,
                    "celular": m.celular,
                    "condicion": m.condicion.value,
                    "ruc_facturacion": m.ruc_facturacion,
                }
                for m in filas
            ]
        }
    )


class MiembroIn(BaseModel):
    matricula: str = Field(min_length=1, max_length=40)
    dni: str = Field(min_length=1, max_length=15)
    nombres: str = Field(min_length=1, max_length=150)
    apellidos: str = Field(min_length=1, max_length=150)
    email: str | None = None
    celular: str | None = None
    condicion: CondicionMiembro = CondicionMiembro.activo
    ruc_facturacion: str | None = None


@router.post("/miembros")
def crear_miembro(
    datos: MiembroIn,
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    org_id = usuario.organizacion_id
    dup = db.scalar(
        select(Miembro).where(
            Miembro.organizacion_id == org_id,
            (Miembro.dni == datos.dni) | (Miembro.matricula == datos.matricula),
        )
    )
    if dup:
        raise HTTPException(
            status_code=409, detail="Ya existe un miembro con ese DNI o matrícula."
        )
    m = Miembro(
        organizacion_id=org_id,
        matricula=datos.matricula.strip(),
        dni=datos.dni.strip(),
        nombres=datos.nombres.strip(),
        apellidos=datos.apellidos.strip(),
        email=(datos.email or "").strip() or None,
        celular=(datos.celular or "").strip() or None,
        condicion=datos.condicion,
        ruc_facturacion=(datos.ruc_facturacion or "").strip() or None,
    )
    db.add(m)
    db.commit()
    return JSONResponse({"id": m.id}, status_code=status.HTTP_201_CREATED)


@router.get("/miembros/plantilla.csv")
def plantilla_miembros(usuario: Usuario = Depends(require_admin)) -> PlainTextResponse:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(MIEMBRO_CABECERAS)
    w.writerow(["10-0001", "70000001", "Juan", "Pérez", "juan@correo.pe", "999111222", "activo", ""])
    return PlainTextResponse(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=plantilla_miembros.csv"},
    )


def _leer_csv(contenido: bytes, cabeceras: list[str]) -> list[dict]:
    texto = contenido.decode("utf-8-sig")
    lector = csv.DictReader(io.StringIO(texto))
    faltan = [c for c in cabeceras if c not in (lector.fieldnames or [])]
    if faltan:
        raise HTTPException(
            status_code=400, detail=f"Faltan cabeceras en el CSV: {', '.join(faltan)}"
        )
    return list(lector)


def _validar_miembros(
    filas: list[dict], db: Session, org_id: int
) -> tuple[list[dict], list[dict]]:
    """Devuelve (validas, rechazadas[{fila, motivo}]). Detecta duplicados en BD
    y dentro del propio archivo."""
    dnis_db = set(
        db.scalars(select(Miembro.dni).where(Miembro.organizacion_id == org_id)).all()
    )
    mats_db = set(
        db.scalars(
            select(Miembro.matricula).where(Miembro.organizacion_id == org_id)
        ).all()
    )
    vistos_dni: set[str] = set()
    vistos_mat: set[str] = set()
    validas: list[dict] = []
    rechazadas: list[dict] = []

    for i, fila in enumerate(filas, start=2):  # fila 1 = cabecera
        mat = (fila.get("matricula") or "").strip()
        dni = (fila.get("dni") or "").strip()
        nombres = (fila.get("nombres") or "").strip()
        apellidos = (fila.get("apellidos") or "").strip()
        condicion = (fila.get("condicion") or "activo").strip().lower()
        motivos = []
        if not mat:
            motivos.append("matrícula vacía")
        if not dni:
            motivos.append("DNI vacío")
        if not nombres:
            motivos.append("nombres vacíos")
        if not apellidos:
            motivos.append("apellidos vacíos")
        if dni and (dni in dnis_db):
            motivos.append("DNI duplicado (ya existe)")
        if mat and (mat in mats_db):
            motivos.append("matrícula existente")
        if dni and dni in vistos_dni:
            motivos.append("DNI repetido en el archivo")
        if mat and mat in vistos_mat:
            motivos.append("matrícula repetida en el archivo")
        if condicion not in {c.value for c in CondicionMiembro}:
            motivos.append(f"condición inválida ({condicion})")
        if motivos:
            rechazadas.append({"fila": i, "motivo": "; ".join(motivos)})
            continue
        vistos_dni.add(dni)
        vistos_mat.add(mat)
        validas.append(
            {
                "matricula": mat, "dni": dni, "nombres": nombres,
                "apellidos": apellidos,
                "email": (fila.get("email") or "").strip() or None,
                "celular": (fila.get("celular") or "").strip() or None,
                "condicion": condicion,
                "ruc_facturacion": (fila.get("ruc_facturacion") or "").strip() or None,
            }
        )
    return validas, rechazadas


@router.post("/miembros/importar/preview")
async def preview_importar_miembros(
    archivo: UploadFile,
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    filas = _leer_csv(await archivo.read(), MIEMBRO_CABECERAS)
    validas, rechazadas = _validar_miembros(filas, db, usuario.organizacion_id)
    return JSONResponse(
        {
            "total": len(filas),
            "validas": len(validas),
            "errores": len(rechazadas),
            "muestra": filas[:10],
            "rechazadas": rechazadas,
        }
    )


@router.post("/miembros/importar")
async def importar_miembros(
    archivo: UploadFile,
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    org_id = usuario.organizacion_id
    filas = _leer_csv(await archivo.read(), MIEMBRO_CABECERAS)
    validas, rechazadas = _validar_miembros(filas, db, org_id)
    # Todo o nada: si hay errores, no se inserta nada.
    if rechazadas:
        return JSONResponse(
            {"insertadas": 0, "rechazadas": rechazadas, "detalle": "Importación cancelada (todo o nada)."},
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    for v in validas:
        db.add(
            Miembro(
                organizacion_id=org_id,
                matricula=v["matricula"],
                dni=v["dni"],
                nombres=v["nombres"],
                apellidos=v["apellidos"],
                email=v["email"],
                celular=v["celular"],
                condicion=CondicionMiembro(v["condicion"]),
                ruc_facturacion=v["ruc_facturacion"],
            )
        )
    db.commit()
    return JSONResponse({"insertadas": len(validas), "rechazadas": []})


# ---------------------------------------------------------------------------
# 1c. Productos & Servicios (conceptos)
# ---------------------------------------------------------------------------

CONCEPTO_CABECERAS = ["nombre", "precio", "afectacion_igv", "periodicidad", "acepta_pago_parcial"]


@router.get("/conceptos")
def listar_conceptos(
    q: str = "",
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    consulta = select(Concepto).where(Concepto.organizacion_id == usuario.organizacion_id)
    q = (q or "").strip()
    if q:
        consulta = consulta.where(Concepto.nombre.ilike(f"%{q}%"))
    filas = db.scalars(consulta.order_by(Concepto.nombre).limit(100)).all()
    return JSONResponse(
        {
            "conceptos": [
                {
                    "id": c.id,
                    "nombre": c.nombre,
                    "precio": float(c.precio),
                    "afectacion_igv": c.afectacion_igv.value,
                    "periodicidad": c.periodicidad.value,
                    "acepta_pago_parcial": c.acepta_pago_parcial,
                    "activo": c.activo,
                }
                for c in filas
            ]
        }
    )


class ConceptoIn(BaseModel):
    nombre: str = Field(min_length=1, max_length=200)
    precio: float = Field(ge=0, le=1_000_000)
    afectacion_igv: AfectacionIGV
    periodicidad: Periodicidad
    acepta_pago_parcial: bool = False


@router.post("/conceptos")
def crear_concepto(
    datos: ConceptoIn,
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    c = Concepto(
        organizacion_id=usuario.organizacion_id,
        nombre=datos.nombre.strip(),
        precio=datos.precio,
        afectacion_igv=datos.afectacion_igv,
        periodicidad=datos.periodicidad,
        acepta_pago_parcial=datos.acepta_pago_parcial,
    )
    db.add(c)
    db.commit()
    return JSONResponse({"id": c.id}, status_code=status.HTTP_201_CREATED)


@router.get("/conceptos/plantilla.csv")
def plantilla_conceptos(usuario: Usuario = Depends(require_admin)) -> PlainTextResponse:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CONCEPTO_CABECERAS)
    w.writerow(["Cuota ordinaria mensual", "30.00", "30", "mensual", "si"])
    return PlainTextResponse(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=plantilla_conceptos.csv"},
    )


_SI = {"si", "sí", "true", "1", "x", "yes"}


def _validar_conceptos(filas: list[dict]) -> tuple[list[dict], list[dict]]:
    afect_validas = {a.value for a in AfectacionIGV}
    periodos_validos = {p.value for p in Periodicidad}
    validas: list[dict] = []
    rechazadas: list[dict] = []
    for i, fila in enumerate(filas, start=2):
        nombre = (fila.get("nombre") or "").strip()
        precio_txt = (fila.get("precio") or "").strip()
        afect = (fila.get("afectacion_igv") or "").strip()
        periodo = (fila.get("periodicidad") or "").strip().lower()
        parcial = (fila.get("acepta_pago_parcial") or "").strip().lower()
        motivos = []
        if not nombre:
            motivos.append("nombre vacío")
        try:
            precio = float(precio_txt)
            if precio < 0:
                motivos.append("precio negativo")
        except ValueError:
            precio = 0.0
            motivos.append(f"precio inválido ({precio_txt})")
        if afect not in afect_validas:
            motivos.append(f"afectación IGV inválida ({afect}); use 10/20/30")
        if periodo not in periodos_validos:
            motivos.append(f"periodicidad inválida ({periodo})")
        if motivos:
            rechazadas.append({"fila": i, "motivo": "; ".join(motivos)})
            continue
        validas.append(
            {
                "nombre": nombre,
                "precio": precio,
                "afectacion_igv": afect,
                "periodicidad": periodo,
                "acepta_pago_parcial": parcial in _SI,
            }
        )
    return validas, rechazadas


@router.post("/conceptos/importar/preview")
async def preview_importar_conceptos(
    archivo: UploadFile,
    usuario: Usuario = Depends(require_admin),
) -> JSONResponse:
    filas = _leer_csv(await archivo.read(), CONCEPTO_CABECERAS)
    validas, rechazadas = _validar_conceptos(filas)
    return JSONResponse(
        {
            "total": len(filas),
            "validas": len(validas),
            "errores": len(rechazadas),
            "muestra": filas[:10],
            "rechazadas": rechazadas,
        }
    )


@router.post("/conceptos/importar")
async def importar_conceptos(
    archivo: UploadFile,
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    filas = _leer_csv(await archivo.read(), CONCEPTO_CABECERAS)
    validas, rechazadas = _validar_conceptos(filas)
    if rechazadas:
        return JSONResponse(
            {"insertadas": 0, "rechazadas": rechazadas, "detalle": "Importación cancelada (todo o nada)."},
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        )
    for v in validas:
        db.add(
            Concepto(
                organizacion_id=usuario.organizacion_id,
                nombre=v["nombre"],
                precio=v["precio"],
                afectacion_igv=AfectacionIGV(v["afectacion_igv"]),
                periodicidad=Periodicidad(v["periodicidad"]),
                acepta_pago_parcial=v["acepta_pago_parcial"],
            )
        )
    db.commit()
    return JSONResponse({"insertadas": len(validas), "rechazadas": []})


# ---------------------------------------------------------------------------
# 1d. Datos de cobro / PagoOK (TAREA 2 de zzClaude-3)
# ---------------------------------------------------------------------------
# Persisten CIFRADOS en integraciones.pagook_config (regla 5). El portal lee solo
# los datos de cobro públicos; las credenciales PagoOK nunca se devuelven.


@router.get("/cobro")
def ver_datos_cobro(usuario: Usuario = Depends(require_admin)) -> JSONResponse:
    integ = usuario.organizacion.integracion
    datos = conciliacion.datos_cobro(integ)
    datos["pagook_habilitado"] = conciliacion.pagook_habilitado(integ)
    return JSONResponse(datos)


class CobroIn(BaseModel):
    yape: str | None = None
    plin: str | None = None
    titular: str | None = None
    banco: str | None = None
    cuenta: str | None = None
    cci: str | None = None
    qr_url: str | None = None
    # Credenciales PagoOK (opcionales; si se omiten, se conservan las actuales).
    pagook_base_url: str | None = None
    pagook_api_key: str | None = None
    ventana_minutos: int | None = Field(default=None, ge=1, le=120)


@router.put("/cobro")
def actualizar_datos_cobro(
    datos: CobroIn,
    usuario: Usuario = Depends(require_admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    org = usuario.organizacion
    integ = org.integracion
    if integ is None:
        integ = Integracion(organizacion_id=org.id)
        db.add(integ)
        db.flush()
    # Conserva la config previa (incl. credenciales) y actualiza lo provisto.
    cfg = conciliacion.parse_config(integ) or {}
    cfg["cobro"] = {
        "yape": (datos.yape or "").strip() or None,
        "plin": (datos.plin or "").strip() or None,
        "titular": (datos.titular or "").strip() or None,
        "banco": (datos.banco or "").strip() or None,
        "cuenta": (datos.cuenta or "").strip() or None,
        "cci": (datos.cci or "").strip() or None,
        "qr_url": (datos.qr_url or "").strip() or None,
    }
    if datos.pagook_base_url is not None:
        cfg["base_url"] = datos.pagook_base_url.strip() or None
    if datos.pagook_api_key:  # solo se sobrescribe si llega una nueva
        cfg["api_key"] = datos.pagook_api_key.strip()
    if datos.ventana_minutos is not None:
        cfg["ventana_minutos"] = datos.ventana_minutos

    integ.pagook_config_cifrado = cifrar(json.dumps(cfg))
    db.commit()
    salida = conciliacion.datos_cobro(integ)
    salida["pagook_habilitado"] = conciliacion.pagook_habilitado(integ)
    return JSONResponse(salida)
