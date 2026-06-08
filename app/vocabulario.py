"""Vocabulario por vertical — regla 6.

El código usa términos NEUTROS (organizacion, miembro, matricula, habilidad).
Las vistas los traducen según `tipo_vertical` de la organización. Se inyecta a
todas las plantillas vía context processor (ver main.py / templates).
"""

from __future__ import annotations

from app.models import TipoVertical

# Cada vertical define cómo se nombran los términos neutros en su UI.
VOCABULARIO: dict[str, dict[str, str]] = {
    TipoVertical.colegio_profesional.value: {
        "organizacion": "Colegio",
        "miembro": "Colegiado",
        "miembros": "Colegiados",
        "matricula": "Matrícula",
        "habilidad": "Habilidad",
        "directorio": "Padrón de colegiados",
    },
    TipoVertical.club.value: {
        "organizacion": "Club",
        "miembro": "Socio",
        "miembros": "Socios",
        "matricula": "Código de socio",
        "habilidad": "Membresía vigente",
        "directorio": "Padrón de socios",
    },
    TipoVertical.condominio.value: {
        "organizacion": "Condominio",
        "miembro": "Propietario",
        "miembros": "Propietarios",
        "matricula": "Unidad",
        "habilidad": "Estado de cuenta al día",
        "directorio": "Padrón de propietarios",
    },
    TipoVertical.colegio_escolar.value: {
        "organizacion": "Colegio",
        "miembro": "Alumno",
        "miembros": "Alumnos",
        "matricula": "Código de alumno",
        "habilidad": "Matrícula vigente",
        "directorio": "Padrón de alumnos",
    },
}

# Fallback neutro si el vertical no estuviera mapeado.
_NEUTRO: dict[str, str] = {
    "organizacion": "Organización",
    "miembro": "Miembro",
    "miembros": "Miembros",
    "matricula": "Matrícula",
    "habilidad": "Habilidad",
    "directorio": "Directorio",
}


def vocab_para(tipo_vertical: TipoVertical | str | None) -> dict[str, str]:
    """Devuelve el diccionario de vocabulario para un vertical."""
    if tipo_vertical is None:
        return dict(_NEUTRO)
    clave = (
        tipo_vertical.value
        if isinstance(tipo_vertical, TipoVertical)
        else str(tipo_vertical)
    )
    return VOCABULARIO.get(clave, dict(_NEUTRO))
