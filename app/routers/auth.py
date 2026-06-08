"""Autenticación: login/logout de staff y de miembros (portal).

No es un router "de dinero": expone formularios de acceso. La autorización por
rol vive en seguridad.py y se aplica en admin/caja/portal/api_config.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Miembro, Usuario
from app.seguridad import (
    borrar_cookie,
    crear_sesion_miembro,
    crear_sesion_staff,
    fijar_cookie,
    verificar_clave,
)
from app.templating import render

router = APIRouter(tags=["auth"])


@router.get("/", include_in_schema=False)
def raiz() -> RedirectResponse:
    return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)


# --- Staff -----------------------------------------------------------------


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return render(request, "login_staff.html", {"error": None})


@router.post("/login")
def login_post(
    request: Request,
    usuario: str = Form(...),
    clave: str = Form(...),
    db: Session = Depends(get_db),
):
    fila = db.scalar(select(Usuario).where(Usuario.usuario == usuario))
    if not fila or not fila.activo or not verificar_clave(fila.clave_hash, clave):
        return render(
            request,
            "login_staff.html",
            {"error": "Usuario o clave incorrectos."},
        )
    destino = "/admin" if fila.rol.value == "admin" else "/caja"
    resp = RedirectResponse(url=destino, status_code=status.HTTP_302_FOUND)
    fijar_cookie(resp, crear_sesion_staff(fila))
    return resp


@router.get("/logout")
def logout() -> RedirectResponse:
    resp = RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    borrar_cookie(resp)
    return resp


# --- Miembros (portal) -----------------------------------------------------


@router.get("/portal/login", response_class=HTMLResponse)
def portal_login_form(request: Request):
    return render(request, "login_miembro.html", {"error": None})


@router.post("/portal/login")
def portal_login_post(
    request: Request,
    identificador: str = Form(...),  # DNI o matrícula
    clave: str = Form(...),
    db: Session = Depends(get_db),
):
    fila = db.scalar(
        select(Miembro).where(
            (Miembro.dni == identificador) | (Miembro.matricula == identificador)
        )
    )
    if (
        not fila
        or not fila.clave_portal
        or not verificar_clave(fila.clave_portal, clave)
    ):
        return render(
            request,
            "login_miembro.html",
            {"error": "Identificación o clave incorrectas."},
        )
    resp = RedirectResponse(url="/portal", status_code=status.HTTP_302_FOUND)
    fijar_cookie(resp, crear_sesion_miembro(fila))
    return resp


@router.get("/portal/recuperar", response_class=HTMLResponse)
def portal_recuperar(request: Request):
    """Stub de 'olvidé clave' — el flujo real (token por correo) llega en F1."""
    return render(request, "recuperar_stub.html", {})
