"""Instancia Jinja2 compartida + inyección del vocabulario por vertical (regla 6).

`render` añade automáticamente el diccionario `vocab` al contexto según el
tipo_vertical de la organización, de modo que base.html y las vistas usen
términos del vertical sin que cada router lo repita.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.models import Organizacion
from app.vocabulario import vocab_para

_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(_DIR))


def render(
    request: Request,
    nombre: str,
    contexto: Optional[dict] = None,
    *,
    organizacion: Optional[Organizacion] = None,
):
    ctx = dict(contexto or {})
    ctx["vocab"] = vocab_para(organizacion.tipo_vertical if organizacion else None)
    ctx["organizacion"] = organizacion
    # Starlette actual: firma (request, name, context).
    return templates.TemplateResponse(request, nombre, ctx)
