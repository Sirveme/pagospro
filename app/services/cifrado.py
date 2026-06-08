"""Cifrado simétrico de credenciales por organización (Fernet) — regla 5.

Los secretos (api_key/secret de facturalo, config PagoOK/OpenPay) se guardan
CIFRADOS en la BD. Aquí se cifran/descifran en memoria con ENCRYPTION_KEY.
JAMÁS se persiste ni se loguea el texto plano.
"""

from __future__ import annotations

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


class CifradoError(RuntimeError):
    """Falla al cifrar/descifrar (clave ausente o token inválido)."""


@lru_cache
def _fernet() -> Fernet:
    clave = settings.encryption_key
    if not clave:
        raise CifradoError(
            "ENCRYPTION_KEY no está configurada. Genera una con "
            "Fernet.generate_key() y ponla en .env (regla 5)."
        )
    try:
        return Fernet(clave.encode() if isinstance(clave, str) else clave)
    except (ValueError, TypeError) as exc:
        raise CifradoError("ENCRYPTION_KEY no es una clave Fernet válida.") from exc


def cifrar(texto_plano: str | None) -> str | None:
    """Devuelve el ciphertext (str) o None si la entrada es None/vacía."""
    if not texto_plano:
        return None
    return _fernet().encrypt(texto_plano.encode()).decode()


def descifrar(texto_cifrado: str | None) -> str | None:
    """Devuelve el texto plano o None si la entrada es None/vacía."""
    if not texto_cifrado:
        return None
    try:
        return _fernet().decrypt(texto_cifrado.encode()).decode()
    except InvalidToken as exc:
        raise CifradoError("No se pudo descifrar: token inválido.") from exc


def generar_clave() -> str:
    """Helper para generar una clave Fernet nueva (uso en setup/onboarding)."""
    return Fernet.generate_key().decode()
