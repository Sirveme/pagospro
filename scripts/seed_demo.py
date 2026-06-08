"""Seed de demostración: "Colegio Demo de Loreto" (vertical colegio_profesional).

Crea una organización amazónica con config de ejemplo, 1 admin, 1 cajero,
10 miembros, 4 conceptos y deudas de ejemplo. Idempotente por RUC: si la
organización demo ya existe, no la duplica.

Uso:
    python -m scripts.seed_demo
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

# Permite ejecutar como script suelto (python scripts/seed_demo.py).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.database import SessionLocal, crear_tablas  # noqa: E402
from app.models import (  # noqa: E402
    AfectacionIGV,
    Concepto,
    CondicionMiembro,
    ConfigCobranza,
    Deuda,
    EstadoDeuda,
    EstadoPago,
    Integracion,
    Miembro,
    MetodoPago,
    Organizacion,
    Pago,
    PagoDetalle,
    Periodicidad,
    RolUsuario,
    TipoVertical,
    Usuario,
)
from app.seguridad import hash_clave  # noqa: E402

RUC_DEMO = "20531234567"


def sembrar(db: Session) -> Organizacion:
    existente = db.scalar(select(Organizacion).where(Organizacion.ruc == RUC_DEMO))
    if existente:
        print(f"[seed] La organización demo ya existe (id={existente.id}). Nada que hacer.")
        return existente

    org = Organizacion(
        razon_social="Colegio Demo de Loreto",
        ruc=RUC_DEMO,
        tipo_vertical=TipoVertical.colegio_profesional,
        region="Loreto",
        es_amazonia=True,
    )
    db.add(org)
    db.flush()

    db.add(
        ConfigCobranza(
            organizacion_id=org.id,
            fecha_limite_dia=28,
            vitalicio_anios=30,
            habilidad_meses_ordinaria=3,
            habilidad_meses_fraccionamiento=1,
            fracc_inicial_pct=20,
            fracc_cuota_minima=50,
            fracc_plazo_max_meses=12,
            permite_pago_parcial=True,
        )
    )
    # Integración vacía (credenciales se cargan cifradas en el onboarding).
    db.add(Integracion(organizacion_id=org.id, serie_boleta="B001", serie_factura="F001"))

    # Staff.
    db.add(
        Usuario(
            organizacion_id=org.id,
            usuario="admin",
            nombre="Administrador Demo",
            rol=RolUsuario.admin,
            clave_hash=hash_clave("admin123"),
        )
    )
    db.add(
        Usuario(
            organizacion_id=org.id,
            usuario="cajero",
            nombre="Cajero Demo",
            rol=RolUsuario.cajero,
            clave_hash=hash_clave("cajero123"),
        )
    )

    # 10 miembros (el primero con clave de portal para probar login).
    miembros: list[Miembro] = []
    for i in range(1, 11):
        m = Miembro(
            organizacion_id=org.id,
            matricula=f"10-{i:04d}",
            dni=f"7000000{i:02d}",
            nombres=f"Miembro{i}",
            apellidos=f"Apellido{i}",
            email=f"miembro{i}@demo.pe",
            celular=f"95900{i:04d}",
            condicion=CondicionMiembro.activo,
            clave_portal=hash_clave("portal123") if i == 1 else None,
        )
        miembros.append(m)
        db.add(m)
    db.flush()

    # 4 conceptos (afectación por concepto — regla 4).
    cuota = Concepto(
        organizacion_id=org.id,
        nombre="Cuota ordinaria mensual",
        precio=30,
        afectacion_igv=AfectacionIGV.inafecto,  # 30
        periodicidad=Periodicidad.mensual,
        acepta_pago_parcial=True,
    )
    constancia = Concepto(
        organizacion_id=org.id,
        nombre="Constancia de habilidad",
        precio=25,
        afectacion_igv=AfectacionIGV.exonerado,  # 20
        periodicidad=Periodicidad.puntual,
        acepta_pago_parcial=False,
    )
    colegiatura = Concepto(
        organizacion_id=org.id,
        nombre="Derecho de colegiatura",
        precio=350,
        afectacion_igv=AfectacionIGV.exonerado,
        periodicidad=Periodicidad.puntual,
        acepta_pago_parcial=False,
    )
    multa = Concepto(
        organizacion_id=org.id,
        nombre="Multa por inasistencia",
        precio=50,
        afectacion_igv=AfectacionIGV.inafecto,
        periodicidad=Periodicidad.puntual,
        acepta_pago_parcial=False,
    )
    db.add_all([cuota, constancia, colegiatura, multa])
    db.flush()

    # Deudas de ejemplo: cuota ordinaria de 3 meses a los primeros 5 miembros.
    anio = datetime.now(timezone.utc).year
    for m in miembros[:5]:
        for mes in (1, 2, 3):
            db.add(
                Deuda(
                    miembro_id=m.id,
                    concepto_id=cuota.id,
                    periodo_anio=anio,
                    periodo_mes=mes,
                    monto=30,
                    saldo=30,
                    estado=EstadoDeuda.pendiente,
                )
            )
    # Una deuda de multa puntual al miembro 1.
    db.add(
        Deuda(
            miembro_id=miembros[0].id,
            concepto_id=multa.id,
            periodo_anio=anio,
            periodo_mes=None,
            monto=50,
            saldo=50,
            estado=EstadoDeuda.pendiente,
        )
    )

    # Un pago POR_VALIDAR de ejemplo (simula un reporte del portal) para que la
    # cola "Validar pagos" de caja no esté vacía en la demo.
    db.flush()  # asegura ids de las deudas
    deuda_demo = db.scalar(
        select(Deuda).where(Deuda.miembro_id == miembros[1].id).limit(1)
    )
    if deuda_demo:
        pv = Pago(
            organizacion_id=org.id,
            miembro_id=miembros[1].id,
            estado=EstadoPago.por_validar,
            metodo=MetodoPago.yape,
            monto_total=float(deuda_demo.saldo),
            evidencia_hora_voucher=datetime.now(timezone.utc),
            operacion_codigo="YAPE-DEMO-001",
        )
        db.add(pv)
        db.flush()
        db.add(
            PagoDetalle(
                pago_id=pv.id,
                deuda_id=deuda_demo.id,
                monto_aplicado=float(deuda_demo.saldo),
            )
        )

    # Datos de cobro demo (PagoOK queda deshabilitado: la demo usa el guard
    # manual, que es justamente lo que opera un piloto sin alta PagoOK).
    integ_demo = db.scalar(
        select(Integracion).where(Integracion.organizacion_id == org.id)
    )
    if integ_demo is not None:
        try:
            import json as _json

            from app.services.cifrado import cifrar as _cifrar

            integ_demo.pagook_config_cifrado = _cifrar(
                _json.dumps(
                    {
                        "cobro": {
                            "yape": "999-111-222",
                            "plin": "999-111-222",
                            "titular": "Colegio Demo de Loreto",
                            "banco": "BCP",
                        }
                    }
                )
            )
        except Exception:  # noqa: BLE001  (sin ENCRYPTION_KEY: omitir, no fatal)
            pass

    db.commit()
    print(f"[seed] Organización demo creada (id={org.id}).")
    print("[seed] Staff:  admin/admin123  ·  cajero/cajero123")
    print("[seed] Portal: miembro 10-0001 (DNI 70000001) / portal123")
    return org


def main() -> None:
    crear_tablas()
    with SessionLocal() as db:
        sembrar(db)


if __name__ == "__main__":
    main()
