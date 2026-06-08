"""Seguridad: hashing Argon2, sesión por cookie firmada y dependencias RBAC.

Reglas: passwords Argon2 (regla 7), RBAC explícito en todo endpoint de dinero
(regla 2). Las dependencias require_* se aplican a nivel de ruta y el verify
(scripts/verify_zzClaude1.py) confirma por AST que ningún endpoint protegido
nace sin ellas.
"""

from __future__ import annotations

from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request, status
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import Miembro, RolUsuario, Usuario

# ---------------------------------------------------------------------------
# Passwords — Argon2 (regla 7)
# ---------------------------------------------------------------------------

_ph = PasswordHasher()


def hash_clave(clave: str) -> str:
    return _ph.hash(clave)


def verificar_clave(hash_almacenado: str, clave: str) -> bool:
    try:
        return _ph.verify(hash_almacenado, clave)
    except VerifyMismatchError:
        return False
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Sesión por cookie firmada (itsdangerous)
# ---------------------------------------------------------------------------

_SALT_STAFF = "pagos.sesion.staff"
_SALT_MIEMBRO = "pagos.sesion.miembro"


def _serializer(salt: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt=salt)


def crear_sesion_staff(usuario: Usuario) -> str:
    return _serializer(_SALT_STAFF).dumps(
        {"uid": usuario.id, "org": usuario.organizacion_id, "rol": usuario.rol.value}
    )


def crear_sesion_miembro(miembro: Miembro) -> str:
    return _serializer(_SALT_MIEMBRO).dumps(
        {"mid": miembro.id, "org": miembro.organizacion_id}
    )


def _leer_cookie(request: Request, salt: str) -> Optional[dict]:
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        return None
    try:
        return _serializer(salt).loads(token, max_age=settings.session_max_age)
    except BadSignature:
        return None


def fijar_cookie(response, token: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
    )


def borrar_cookie(response) -> None:
    response.delete_cookie(settings.session_cookie_name)


# ---------------------------------------------------------------------------
# Dependencias de autenticación / autorización (RBAC) — regla 2
# ---------------------------------------------------------------------------

_NO_AUTORIZADO = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED, detail="No autenticado."
)
_PROHIBIDO = HTTPException(
    status_code=status.HTTP_403_FORBIDDEN, detail="Rol insuficiente."
)


def usuario_actual(
    request: Request, db: Session = Depends(get_db)
) -> Usuario:
    """Staff autenticado (admin o cajero). Lanza 401 si no hay sesión válida."""
    datos = _leer_cookie(request, _SALT_STAFF)
    if not datos:
        raise _NO_AUTORIZADO
    usuario = db.get(Usuario, datos.get("uid"))
    if not usuario or not usuario.activo:
        raise _NO_AUTORIZADO
    return usuario


def require_admin(usuario: Usuario = Depends(usuario_actual)) -> Usuario:
    """Solo rol admin. Para endpoints de configuración."""
    if usuario.rol != RolUsuario.admin:
        raise _PROHIBIDO
    return usuario


def require_cajero_o_admin(usuario: Usuario = Depends(usuario_actual)) -> Usuario:
    """admin o cajero. Para endpoints de caja/dinero."""
    if usuario.rol not in (RolUsuario.admin, RolUsuario.cajero):
        raise _PROHIBIDO
    return usuario


def require_miembro(
    request: Request, db: Session = Depends(get_db)
) -> Miembro:
    """Miembro autenticado en el portal. Lanza 401 si no hay sesión válida."""
    datos = _leer_cookie(request, _SALT_MIEMBRO)
    if not datos:
        raise _NO_AUTORIZADO
    miembro = db.get(Miembro, datos.get("mid"))
    if not miembro:
        raise _NO_AUTORIZADO
    return miembro
