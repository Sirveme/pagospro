"""Verificación de zzClaude-3 (portal del miembro + Comunicar Pagos).

Comprueba (TAREA 6):
  1. RBAC require_miembro en CADA endpoint del portal (AST, incl. async).
  2. App + seed corren.
  3. Tests del portal pasan (match único / empate / API caída / no-reuso /
     total recalculado en backend / RBAC).
  4. Mobile: viewport en base.html + botones táctiles ≥44px en los estilos.
  5. Pantalla del portal renderiza (200) para un miembro con sesión.

Uso:  python -m scripts.verify_zzClaude3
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
    os.environ["SECRET_KEY"] = "verify3-secret"
    from cryptography.fernet import Fernet

    os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()


# ---------------------------------------------------------------------------
# 1. AST RBAC require_miembro en portal.py
# ---------------------------------------------------------------------------

_METODOS = {"get", "post", "put", "delete", "patch"}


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


def _tiene_require_miembro(func) -> bool:
    for d in func.args.defaults + func.args.kw_defaults:
        if (
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Name)
            and d.func.id == "Depends"
            and d.args
            and isinstance(d.args[0], ast.Name)
            and d.args[0].id == "require_miembro"
        ):
            return True
    return False


def verificar_rbac_portal() -> None:
    arbol = ast.parse((RAIZ / "app/routers/portal.py").read_text(encoding="utf-8"))
    sin, total = [], 0
    for n in ast.walk(arbol):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and _es_endpoint(n):
            total += 1
            if not _tiene_require_miembro(n):
                sin.append(n.name)
    chequear(not sin and total > 0, f"RBAC require_miembro en los {total} endpoints del portal",
             f"sin RBAC: {sin}")


# ---------------------------------------------------------------------------
# 2. App + seed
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


# ---------------------------------------------------------------------------
# 4. Mobile
# ---------------------------------------------------------------------------


def verificar_mobile() -> None:
    base = (RAIZ / "app/templates/base.html").read_text(encoding="utf-8").lower()
    viewport = "name=\"viewport\"" in base or "name='viewport'" in base
    css = (RAIZ / "app/static/estilos.css").read_text(encoding="utf-8")
    tactil = "44px" in css
    chequear(viewport and tactil, "Mobile: viewport en base.html + botones >=44px",
             f"viewport={viewport} 44px={tactil}")


# ---------------------------------------------------------------------------
# 5. Render del portal
# ---------------------------------------------------------------------------


def verificar_render_portal() -> None:
    try:
        from fastapi.testclient import TestClient

        from app.main import app

        cli = TestClient(app)
        r = cli.post(
            "/portal/login",
            data={"identificador": "10-0001", "clave": "portal123"},
            follow_redirects=False,
        )
        ok_login = r.status_code in (302, 303)
        ok_page = cli.get("/portal").status_code == 200
        chequear(ok_login and ok_page, "Portal renderiza (200) con sesión de miembro",
                 f"login={r.status_code}")
    except Exception as exc:  # noqa: BLE001
        chequear(False, "Portal renderiza (200) con sesión de miembro", repr(exc))


# ---------------------------------------------------------------------------
# 3. Tests
# ---------------------------------------------------------------------------


def verificar_tests() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "-q"],
        cwd=str(RAIZ), capture_output=True, text=True,
    )
    detalle = (proc.stdout + proc.stderr).strip()[-1800:]
    chequear(proc.returncode == 0, "Tests pasan (pytest tests/)", detalle)


def main() -> int:
    print("=== Verificación zzClaude-3 ===")
    preparar_entorno()
    verificar_rbac_portal()
    verificar_app_seed()
    verificar_mobile()
    verificar_render_portal()
    verificar_tests()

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
