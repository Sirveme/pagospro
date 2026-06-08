"""Verificación de zzClaude-2 (Configuración + Caja + emisión).

Comprueba (TAREA 5):
  1. RBAC en CADA endpoint de los routers nuevos/tocados (AST), incl. async.
  2. La app arranca, seed corre.
  3. Tests de integración pasan (flujo presencial con guard, CSV, parcial, RBAC).
  4. Ningún cálculo de dinero en el JS de static/ (solo formateo/UX) — regla 1.
  5. Pago parcial bloqueado cuando el toggle de la organización está apagado.

Uso:  python -m scripts.verify_zzClaude2
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

_RES: list[tuple[bool, str]] = []


def chequear(ok: bool, desc: str, detalle: str = "") -> None:
    _RES.append((ok, desc))
    print(f"[{'OK  ' if ok else 'FALLA'}] {desc}" + (f"\n        -> {detalle}" if detalle and not ok else ""))


def preparar_entorno() -> None:
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp.name}"
    os.environ["APP_ENV"] = "development"
    os.environ["SECRET_KEY"] = "verify2-secret"
    from cryptography.fernet import Fernet

    os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()


# ---------------------------------------------------------------------------
# 1. AST RBAC en routers (incluye funciones async)
# ---------------------------------------------------------------------------

_METODOS = {"get", "post", "put", "delete", "patch"}
_DEPS = {"require_admin", "require_cajero_o_admin", "require_miembro"}
_ROUTERS = ["app/routers/caja.py", "app/routers/api_config.py", "app/routers/admin.py"]


def _es_endpoint(func) -> bool:
    for dec in func.decorator_list:
        if (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Attribute)
            and dec.func.attr in _METODOS
            and isinstance(dec.func.value, ast.Name)
            and dec.func.value.id == "router"
        ):
            return True
    return False


def _tiene_rbac(func) -> bool:
    for d in func.args.defaults + func.args.kw_defaults:
        if (
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Name)
            and d.func.id == "Depends"
            and d.args
            and isinstance(d.args[0], ast.Name)
            and d.args[0].id in _DEPS
        ):
            return True
    return False


def verificar_rbac() -> None:
    sin: list[str] = []
    total = 0
    for rel in _ROUTERS:
        arbol = ast.parse((RAIZ / rel).read_text(encoding="utf-8"))
        for n in ast.walk(arbol):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _es_endpoint(n):
                total += 1
                if not _tiene_rbac(n):
                    sin.append(f"{rel}:{n.name}")
    chequear(not sin and total > 0, f"RBAC en los {total} endpoints (caja, api_config, admin)",
             f"sin RBAC: {sin}")


# ---------------------------------------------------------------------------
# 2-3. App + seed + tests pytest
# ---------------------------------------------------------------------------


def verificar_app_seed() -> None:
    try:
        from app.database import SessionLocal, crear_tablas
        from app.main import app  # noqa: F401
        from scripts.seed_demo import sembrar

        crear_tablas()
        with SessionLocal() as db:
            org = sembrar(db)
        chequear(org is not None, "App arranca y seed corre")
    except Exception as exc:  # noqa: BLE001
        chequear(False, "App arranca y seed corre", repr(exc))


def verificar_render() -> None:
    """Las pantallas renderizan (200) para un admin con sesión."""
    try:
        from fastapi.testclient import TestClient

        from app.main import app

        cli = TestClient(app)
        cli.post("/login", data={"usuario": "admin", "clave": "admin123"}, follow_redirects=False)
        paginas = ["/admin", "/admin/configuracion", "/caja", "/caja/constancias", "/login"]
        malas = [u for u in paginas if cli.get(u).status_code != 200]
        chequear(not malas, "Pantallas renderizan (200)", f"fallaron: {malas}")
    except Exception as exc:  # noqa: BLE001
        chequear(False, "Pantallas renderizan (200)", repr(exc))


def verificar_tests() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "-q"],
        cwd=str(RAIZ), capture_output=True, text=True,
    )
    detalle = (proc.stdout + proc.stderr).strip()[-1800:]
    chequear(proc.returncode == 0, "Tests de integración pasan (pytest tests/)", detalle)


# ---------------------------------------------------------------------------
# 4. Sin cálculo de dinero en JS
# ---------------------------------------------------------------------------

_PROHIBIDO_JS = ["0.18", "1.18", "math.ceil(", "math.round(", "* 0.", "*0.", "/1.18"]


def verificar_js_sin_dinero() -> None:
    hallazgos: list[str] = []
    for js in (RAIZ / "app" / "static").glob("*.js"):
        bajo = js.read_text(encoding="utf-8").lower()
        for tok in _PROHIBIDO_JS:
            if tok in bajo:
                hallazgos.append(f"{js.name}: '{tok}'")
    chequear(not hallazgos, "Sin cálculo de dinero en JS (solo formateo/UX)", "; ".join(hallazgos))


# ---------------------------------------------------------------------------
# 5. Pago parcial bloqueado cuando el toggle de la organización está apagado
# ---------------------------------------------------------------------------


def verificar_parcial_toggle() -> None:
    try:
        from fastapi.testclient import TestClient

        from app.database import SessionLocal
        from app.main import app
        from app.models import Concepto, Deuda, EstadoDeuda, Miembro, Organizacion

        cli = TestClient(app)
        cli.post("/login", data={"usuario": "admin", "clave": "admin123"}, follow_redirects=False)

        # Apagar el toggle de la organización.
        cfg = {
            "fecha_limite_dia": 28, "vitalicio_anios": 30,
            "habilidad_meses_ordinaria": 3, "habilidad_meses_fraccionamiento": 1,
            "fracc_inicial_pct": 20, "fracc_cuota_minima": 50,
            "fracc_plazo_max_meses": 12, "permite_pago_parcial": False,
        }
        assert cli.put("/api/config/cobranza", json=cfg).status_code == 200

        # Buscar una deuda de un concepto que SÍ acepta parcial (cuota), de modo
        # que el único bloqueo provenga del toggle de la organización.
        with SessionLocal() as db:
            cuota = db.scalar(
                __import__("sqlalchemy").select(Deuda)
                .join(Concepto, Deuda.concepto_id == Concepto.id)
                .where(Concepto.acepta_pago_parcial == True,  # noqa: E712
                       Deuda.estado.in_((EstadoDeuda.pendiente, EstadoDeuda.parcial)))
                .limit(1)
            )
            assert cuota is not None
            deuda_id, miembro_id, saldo = cuota.id, cuota.miembro_id, float(cuota.saldo)

        r = cli.post("/api/caja/cobrar", json={
            "miembro_id": miembro_id, "metodo": "efectivo",
            "lineas": [{"deuda_id": deuda_id, "monto": round(saldo / 2, 2)}],
        })
        ok = r.status_code == 400
        # Restaurar toggle.
        cfg["permite_pago_parcial"] = True
        cli.put("/api/config/cobranza", json=cfg)
        chequear(ok, "Pago parcial bloqueado con toggle de organización apagado",
                 f"status={r.status_code}")
    except Exception as exc:  # noqa: BLE001
        chequear(False, "Pago parcial bloqueado con toggle apagado", repr(exc))


def main() -> int:
    print("=== Verificación zzClaude-2 ===")
    preparar_entorno()
    verificar_rbac()
    verificar_app_seed()
    verificar_js_sin_dinero()
    verificar_render()
    verificar_parcial_toggle()
    verificar_tests()  # al final (subproceso pytest)

    fallas = [d for ok, d in _RES if not ok]
    print("\n=== Resumen ===")
    print(f"{len(_RES) - len(fallas)}/{len(_RES)} checks OK")
    if fallas:
        print("FALLARON:")
        for d in fallas:
            print(f"  - {d}")
        return 1
    print("Todo OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
