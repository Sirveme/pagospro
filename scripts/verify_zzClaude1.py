"""Verificación de la fundación zzClaude-1.

Comprueba (TAREA 7):
  1. La app importa y arranca con SQLite (modelos crean tablas).
  2. El seed corre sin error.
  3. Los tests offline de facturalo_client pasan (respx, sin red).
  4. AST: TODO endpoint de routers de dinero (caja, api_config) tiene RBAC — regla 2.
  5. Argon2 en uso (hash con prefijo $argon2).
  6. No hay cadenas que parezcan credenciales en el código (regla 5).
  7. .gitignore cubre .env.

Uso:
    python -m scripts.verify_zzClaude1
Devuelve código de salida 0 si todo pasa, !=0 si algo falla.
"""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

_RESULTADOS: list[tuple[bool, str]] = []


def chequear(ok: bool, descripcion: str, detalle: str = "") -> None:
    _RESULTADOS.append((ok, descripcion))
    marca = "OK  " if ok else "FALLA"
    linea = f"[{marca}] {descripcion}"
    if detalle and not ok:
        linea += f"\n        -> {detalle}"
    print(linea)


# ---------------------------------------------------------------------------
# 1-2. App arranca, tablas y seed
# ---------------------------------------------------------------------------


def preparar_entorno() -> str:
    """Configura env hacia un SQLite temporal ANTES de importar app."""
    tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp.name}"
    os.environ["APP_ENV"] = "development"
    os.environ["SECRET_KEY"] = "verify-secret-key"
    # Clave Fernet válida solo para el verify (no es un secreto real).
    from cryptography.fernet import Fernet

    os.environ["ENCRYPTION_KEY"] = Fernet.generate_key().decode()
    return tmp.name


def verificar_app_y_seed() -> None:
    try:
        from app.database import SessionLocal, crear_tablas
        from app.main import app  # importar monta routers
        from scripts.seed_demo import sembrar

        crear_tablas()
        chequear(True, "App importa y modelos crean tablas (SQLite)")

        with SessionLocal() as db:
            org = sembrar(db)
        chequear(org is not None, "Seed demo corre y crea la organización")

        # Argon2 en uso: el hash del admin tiene prefijo $argon2.
        from sqlalchemy import select

        from app.models import Usuario

        with SessionLocal() as db:
            admin = db.scalar(select(Usuario).where(Usuario.usuario == "admin"))
            ok_argon = bool(admin and admin.clave_hash.startswith("$argon2"))
        chequear(ok_argon, "Passwords con Argon2 (hash $argon2...)")

        verificar_arranque_http(app)
    except Exception as exc:  # noqa: BLE001
        chequear(False, "App importa y arranca", repr(exc))


def verificar_arranque_http(app) -> None:
    try:
        from fastapi.testclient import TestClient

        with TestClient(app) as cli:
            salud = cli.get("/salud")
            chequear(salud.status_code == 200, "Endpoint /salud responde 200")
            # Sin sesión, un endpoint protegido debe rechazar (401), no 200.
            protegido = cli.get("/admin", follow_redirects=False)
            chequear(
                protegido.status_code == 401,
                "Endpoint protegido /admin exige auth (401 sin sesión)",
                f"status={protegido.status_code}",
            )
    except Exception as exc:  # noqa: BLE001
        chequear(False, "Arranque HTTP (TestClient)", repr(exc))


# ---------------------------------------------------------------------------
# 3. Tests offline de facturalo_client
# ---------------------------------------------------------------------------


def verificar_tests_facturalo() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_facturalo_client.py", "-q"],
        cwd=str(RAIZ),
        capture_output=True,
        text=True,
    )
    ok = proc.returncode == 0
    detalle = (proc.stdout + proc.stderr).strip()[-1500:]
    chequear(ok, "Tests offline de facturalo_client pasan (respx)", detalle)


# ---------------------------------------------------------------------------
# 4. AST: RBAC en routers de dinero
# ---------------------------------------------------------------------------

_METODOS_HTTP = {"get", "post", "put", "delete", "patch"}
_DEPS_RBAC = {"require_admin", "require_cajero_o_admin", "require_miembro"}
# Routers que tocan dinero/credenciales: cada endpoint DEBE tener RBAC.
_ROUTERS_DINERO = ["app/routers/caja.py", "app/routers/api_config.py"]


def _tiene_dependencia_rbac(func: ast.FunctionDef) -> bool:
    for arg_default in func.args.defaults + func.args.kw_defaults:
        if (
            isinstance(arg_default, ast.Call)
            and isinstance(arg_default.func, ast.Name)
            and arg_default.func.id == "Depends"
            and arg_default.args
            and isinstance(arg_default.args[0], ast.Name)
            and arg_default.args[0].id in _DEPS_RBAC
        ):
            return True
    return False


def _es_endpoint(func: ast.FunctionDef) -> bool:
    for dec in func.decorator_list:
        if (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Attribute)
            and dec.func.attr in _METODOS_HTTP
            and isinstance(dec.func.value, ast.Name)
            and dec.func.value.id == "router"
        ):
            return True
    return False


def verificar_rbac_ast() -> None:
    sin_rbac: list[str] = []
    total = 0
    for rel in _ROUTERS_DINERO:
        ruta = RAIZ / rel
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if isinstance(nodo, ast.FunctionDef) and _es_endpoint(nodo):
                total += 1
                if not _tiene_dependencia_rbac(nodo):
                    sin_rbac.append(f"{rel}:{nodo.name}")
    chequear(
        not sin_rbac and total > 0,
        f"RBAC en los {total} endpoints de dinero (caja, api_config)",
        f"sin RBAC: {sin_rbac}" if sin_rbac else "no se hallaron endpoints",
    )


# ---------------------------------------------------------------------------
# 6. Escaneo de credenciales en el código
# ---------------------------------------------------------------------------

_PATRONES_CRED = [
    re.compile(r"sk_(live|test)_\w+"),
    re.compile(r"pk_(live|test)_\w+"),
    re.compile(r"-----BEGIN (RSA |EC )?PRIVATE KEY-----"),
    re.compile(r"AKIA[0-9A-Z]{16}"),  # AWS access key id
    # api_key/secret/password = "literal no vacío" (asignación de secreto hardcodeado)
    re.compile(r"(api_secret|api_key|password|secret)\s*=\s*[\"'][^\"']{8,}[\"']", re.I),
]
# Falsos positivos aceptados (claves de demo/test explícitas, no secretos reales).
_PERMITIDOS = {"admin123", "cajero123", "portal123", "verify-secret-key"}


def verificar_sin_credenciales() -> None:
    sospechosos: list[str] = []
    for py in list((RAIZ / "app").rglob("*.py")) + list((RAIZ / "scripts").rglob("*.py")):
        # El propio verify contiene los patrones de búsqueda: se excluye.
        if py.name == "verify_zzClaude1.py":
            continue
        texto = py.read_text(encoding="utf-8")
        for patron in _PATRONES_CRED:
            for m in patron.finditer(texto):
                if any(p in m.group(0) for p in _PERMITIDOS):
                    continue
                sospechosos.append(f"{py.relative_to(RAIZ)}: {m.group(0)[:48]}")
    chequear(
        not sospechosos,
        "Sin cadenas que parezcan credenciales en el código (regla 5)",
        "; ".join(sospechosos),
    )


# ---------------------------------------------------------------------------
# 7. .gitignore cubre .env
# ---------------------------------------------------------------------------


def verificar_gitignore() -> None:
    gi = RAIZ / ".gitignore"
    contenido = gi.read_text(encoding="utf-8") if gi.exists() else ""
    cubre = ".env" in contenido
    chequear(cubre, ".gitignore cubre .env")


# ---------------------------------------------------------------------------
# 8. sql/schema_v1.sql: todo tipo ENUM se crea ANTES de usarse
# ---------------------------------------------------------------------------


def verificar_schema_enums() -> None:
    """Cada tipo ENUM referenciado en schema_v1.sql debe tener su CREATE TYPE
    antes del primer uso, con los valores EXACTOS que persiste el ORM."""
    import re

    import sqlalchemy as sa

    from app import models  # noqa: F401
    from app.database import Base

    ruta = RAIZ / "sql" / "schema_v1.sql"
    if not ruta.exists():
        chequear(False, "schema_v1.sql: ENUMs creados antes de usarse", "no existe el archivo")
        return
    txt = ruta.read_text(encoding="utf-8")

    # Tipos ENUM autoritativos del ORM: nombre -> [valores].
    orm: dict[str, list[str]] = {}
    for t in Base.metadata.sorted_tables:
        for c in t.columns:
            if isinstance(c.type, sa.Enum):
                orm[c.type.name] = list(c.type.enums)

    # CREATE TYPE hallados: nombre -> (posición, [valores]).
    creates: dict[str, tuple[int, list[str]]] = {}
    for m in re.finditer(r"CREATE TYPE\s+(\w+)\s+AS ENUM\s*\(([^)]*)\)", txt):
        vals = [v.strip().strip("'") for v in m.group(2).split(",")]
        creates[m.group(1)] = (m.start(), vals)

    pos_primera_tabla = txt.find("CREATE TABLE")
    problemas: list[str] = []
    for name, vals in orm.items():
        if name not in creates:
            problemas.append(f"falta CREATE TYPE {name}")
            continue
        pos, cvals = creates[name]
        if cvals != vals:
            problemas.append(f"{name}: valores {cvals} != ORM {vals}")
        if pos_primera_tabla != -1:
            uso = re.search(r"\s" + re.escape(name) + r"\b", txt[pos_primera_tabla:])
            if uso and pos > pos_primera_tabla + uso.start():
                problemas.append(f"{name}: CREATE TYPE después del primer uso")

    chequear(
        not problemas and len(orm) > 0,
        f"schema_v1.sql: los {len(orm)} tipos ENUM se crean antes de usarse, con valores exactos",
        "; ".join(problemas),
    )


# ---------------------------------------------------------------------------


def main() -> int:
    print("=== Verificación zzClaude-1 ===")
    preparar_entorno()
    verificar_app_y_seed()
    verificar_tests_facturalo()
    verificar_rbac_ast()
    verificar_sin_credenciales()
    verificar_gitignore()
    verificar_schema_enums()

    fallas = [d for ok, d in _RESULTADOS if not ok]
    print("\n=== Resumen ===")
    print(f"{len(_RESULTADOS) - len(fallas)}/{len(_RESULTADOS)} checks OK")
    if fallas:
        print("FALLARON:")
        for d in fallas:
            print(f"  - {d}")
        return 1
    print("Todo OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
