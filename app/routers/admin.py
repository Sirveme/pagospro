"""Administración: dashboard + pantalla de Configuración. RBAC: require_admin."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.models import Usuario
from app.seguridad import require_admin
from app.templating import render

router = APIRouter(tags=["admin"])


@router.get("/admin", response_class=HTMLResponse)
def dashboard_admin(
    request: Request, usuario: Usuario = Depends(require_admin)
):
    return render(
        request,
        "dashboard_admin.html",
        {"usuario": usuario, "rol": "Administrador"},
        organizacion=usuario.organizacion,
    )


@router.get("/admin/configuracion", response_class=HTMLResponse)
def pantalla_configuracion(
    request: Request, usuario: Usuario = Depends(require_admin)
):
    return render(
        request,
        "configuracion.html",
        {"usuario": usuario},
        organizacion=usuario.organizacion,
    )
