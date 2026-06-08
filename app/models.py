"""Modelos ORM de PAGOS (sección 4 del diseño, con nombres NEUTROS).

Decisiones de diseño nacidas de la auditoría CCPL (ver CLAUDE.md):
- Términos neutros: `organizacion`, `miembro` (no `colegio`, `colegiado`) — regla 6.
  Las vistas traducen según `tipo_vertical` vía vocabulario.py.
- Máquina de estados ÚNICA de pagos — regla 3 (enum EstadoPago).
- Afectación IGV por concepto — regla 4 (enum AfectacionIGV).
- Credenciales cifradas con Fernet en `integraciones` — regla 5.
- Pago↔deuda siempre ligado por FK (pagos_detalle), nunca por texto en notes
  (lección casos borde 5 de reglas_negocio_colegio.md).
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Enumeraciones (vocabulario único — evita el "status fragmentado" de CCPL)
# ---------------------------------------------------------------------------


class TipoVertical(str, enum.Enum):
    colegio_profesional = "colegio_profesional"
    club = "club"
    condominio = "condominio"
    colegio_escolar = "colegio_escolar"


class EstadoOrganizacion(str, enum.Enum):
    activa = "activa"
    suspendida = "suspendida"
    inactiva = "inactiva"


class RolUsuario(str, enum.Enum):
    admin = "admin"
    cajero = "cajero"


class CondicionMiembro(str, enum.Enum):
    activo = "activo"
    vitalicio = "vitalicio"
    inactivo = "inactivo"


class AfectacionIGV(str, enum.Enum):
    """Códigos SUNAT (regla 4). Default exonerado, como CCPL amazónico."""

    gravado = "10"
    exonerado = "20"
    inafecto = "30"


class Periodicidad(str, enum.Enum):
    mensual = "mensual"
    anual = "anual"
    puntual = "puntual"


class EstadoDeuda(str, enum.Enum):
    pendiente = "pendiente"
    parcial = "parcial"
    pagada = "pagada"
    condonada = "condonada"


class EstadoPago(str, enum.Enum):
    """Máquina de estados ÚNICA de pagos — regla 3.

    Camino feliz:
        REGISTRADO -> POR_VALIDAR -> VALIDADO -> COMPROBANTE_EMITIDO
    Ramas terminales: RECHAZADO, ANULADO.
    """

    registrado = "REGISTRADO"
    por_validar = "POR_VALIDAR"
    validado = "VALIDADO"
    comprobante_emitido = "COMPROBANTE_EMITIDO"
    rechazado = "RECHAZADO"
    anulado = "ANULADO"


class MetodoPago(str, enum.Enum):
    efectivo = "efectivo"
    yape = "yape"
    plin = "plin"
    transferencia = "transferencia"
    tarjeta_presencial = "tarjeta_presencial"
    # openpay (tarjeta online) llega en F2.


class TipoComprobante(str, enum.Enum):
    boleta = "boleta"  # SUNAT 03
    factura = "factura"  # SUNAT 01


# ---------------------------------------------------------------------------
# Tenant y configuración
# ---------------------------------------------------------------------------


class Organizacion(Base):
    """Tenant. Un colegio/club/condominio/colegio escolar = una organización."""

    __tablename__ = "organizaciones"

    id: Mapped[int] = mapped_column(primary_key=True)
    razon_social: Mapped[str] = mapped_column(String(255))
    ruc: Mapped[str] = mapped_column(String(11), unique=True, index=True)
    tipo_vertical: Mapped[TipoVertical] = mapped_column(
        SAEnum(TipoVertical), default=TipoVertical.colegio_profesional
    )
    region: Mapped[str | None] = mapped_column(String(100), nullable=True)
    es_amazonia: Mapped[bool] = mapped_column(Boolean, default=False)
    logo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    estado: Mapped[EstadoOrganizacion] = mapped_column(
        SAEnum(EstadoOrganizacion), default=EstadoOrganizacion.activa
    )
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_ahora)

    config: Mapped["ConfigCobranza"] = relationship(
        back_populates="organizacion", uselist=False, cascade="all, delete-orphan"
    )
    integracion: Mapped["Integracion"] = relationship(
        back_populates="organizacion", uselist=False, cascade="all, delete-orphan"
    )
    usuarios: Mapped[list["Usuario"]] = relationship(back_populates="organizacion")
    miembros: Mapped[list["Miembro"]] = relationship(back_populates="organizacion")
    conceptos: Mapped[list["Concepto"]] = relationship(back_populates="organizacion")


class ConfigCobranza(Base):
    """Parámetros de negocio por organización (1:1). UNA fuente de verdad — regla 1.

    El backend calcula con estos valores; el front solo los muestra. Subconjunto
    F1 del catálogo completo de reglas_negocio_colegio.md (el resto llega en F2).
    """

    __tablename__ = "config_cobranza"

    id: Mapped[int] = mapped_column(primary_key=True)
    organizacion_id: Mapped[int] = mapped_column(
        ForeignKey("organizaciones.id"), unique=True, index=True
    )

    fecha_limite_dia: Mapped[int] = mapped_column(Integer, default=28)
    vitalicio_anios: Mapped[int] = mapped_column(Integer, default=30)
    habilidad_meses_ordinaria: Mapped[int] = mapped_column(Integer, default=3)
    habilidad_meses_fraccionamiento: Mapped[int] = mapped_column(Integer, default=1)
    fracc_inicial_pct: Mapped[float] = mapped_column(Numeric(5, 2), default=20)
    fracc_cuota_minima: Mapped[float] = mapped_column(Numeric(10, 2), default=100)
    fracc_plazo_max_meses: Mapped[int] = mapped_column(Integer, default=12)
    permite_pago_parcial: Mapped[bool] = mapped_column(Boolean, default=True)

    organizacion: Mapped[Organizacion] = relationship(back_populates="config")


# ---------------------------------------------------------------------------
# Staff y directorio de miembros
# ---------------------------------------------------------------------------


class Usuario(Base):
    """Staff de la organización (admin | cajero). Password Argon2 — regla 7."""

    __tablename__ = "usuarios"
    __table_args__ = (
        UniqueConstraint("organizacion_id", "usuario", name="uq_usuario_por_org"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organizacion_id: Mapped[int] = mapped_column(
        ForeignKey("organizaciones.id"), index=True
    )
    usuario: Mapped[str] = mapped_column(String(80))
    nombre: Mapped[str] = mapped_column(String(150))
    rol: Mapped[RolUsuario] = mapped_column(SAEnum(RolUsuario))
    clave_hash: Mapped[str] = mapped_column(String(255))  # Argon2
    activo: Mapped[bool] = mapped_column(Boolean, default=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_ahora)

    organizacion: Mapped[Organizacion] = relationship(back_populates="usuarios")


class Miembro(Base):
    """Directorio (colegiado/socio/propietario/alumno según vertical)."""

    __tablename__ = "miembros"
    __table_args__ = (
        UniqueConstraint("organizacion_id", "matricula", name="uq_matricula_por_org"),
        UniqueConstraint("organizacion_id", "dni", name="uq_dni_por_org"),
        Index("ix_miembro_org_apellidos", "organizacion_id", "apellidos"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organizacion_id: Mapped[int] = mapped_column(
        ForeignKey("organizaciones.id"), index=True
    )
    matricula: Mapped[str] = mapped_column(String(40))
    dni: Mapped[str] = mapped_column(String(15))
    nombres: Mapped[str] = mapped_column(String(150))
    apellidos: Mapped[str] = mapped_column(String(150))
    email: Mapped[str | None] = mapped_column(String(180), nullable=True)
    celular: Mapped[str | None] = mapped_column(String(30), nullable=True)
    condicion: Mapped[CondicionMiembro] = mapped_column(
        SAEnum(CondicionMiembro), default=CondicionMiembro.activo
    )
    habilidad_vence: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Acceso al portal (DNI/matrícula + clave). Argon2, nullable hasta que la fije.
    clave_portal: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Si el miembro factura con RUC propio -> factura en vez de boleta.
    ruc_facturacion: Mapped[str | None] = mapped_column(String(11), nullable=True)
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_ahora)

    organizacion: Mapped[Organizacion] = relationship(back_populates="miembros")
    deudas: Mapped[list["Deuda"]] = relationship(back_populates="miembro")

    @property
    def nombre_completo(self) -> str:
        return f"{self.nombres} {self.apellidos}".strip()


# ---------------------------------------------------------------------------
# Conceptos y deudas
# ---------------------------------------------------------------------------


class Concepto(Base):
    """Producto/servicio cobrable. Afectación IGV POR CONCEPTO — regla 4."""

    __tablename__ = "conceptos"

    id: Mapped[int] = mapped_column(primary_key=True)
    organizacion_id: Mapped[int] = mapped_column(
        ForeignKey("organizaciones.id"), index=True
    )
    nombre: Mapped[str] = mapped_column(String(200))
    precio: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    afectacion_igv: Mapped[AfectacionIGV] = mapped_column(
        SAEnum(AfectacionIGV), default=AfectacionIGV.exonerado
    )
    periodicidad: Mapped[Periodicidad] = mapped_column(
        SAEnum(Periodicidad), default=Periodicidad.mensual
    )
    acepta_pago_parcial: Mapped[bool] = mapped_column(Boolean, default=False)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)

    organizacion: Mapped[Organizacion] = relationship(back_populates="conceptos")
    deudas: Mapped[list["Deuda"]] = relationship(back_populates="concepto")


class Deuda(Base):
    """Adeudo de un miembro por un concepto en un periodo.

    Idempotente por (concepto, periodo, miembro) — lección caso borde 9.
    """

    __tablename__ = "deudas"
    __table_args__ = (
        UniqueConstraint(
            "miembro_id",
            "concepto_id",
            "periodo_anio",
            "periodo_mes",
            name="uq_deuda_concepto_periodo_miembro",
        ),
        Index("ix_deuda_miembro_estado", "miembro_id", "estado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    miembro_id: Mapped[int] = mapped_column(ForeignKey("miembros.id"), index=True)
    concepto_id: Mapped[int] = mapped_column(ForeignKey("conceptos.id"), index=True)
    periodo_anio: Mapped[int] = mapped_column(Integer)
    periodo_mes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    monto: Mapped[float] = mapped_column(Numeric(10, 2))
    saldo: Mapped[float] = mapped_column(Numeric(10, 2))
    estado: Mapped[EstadoDeuda] = mapped_column(
        SAEnum(EstadoDeuda), default=EstadoDeuda.pendiente
    )
    creado_en: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_ahora)

    miembro: Mapped[Miembro] = relationship(back_populates="deudas")
    concepto: Mapped[Concepto] = relationship(back_populates="deudas")


# ---------------------------------------------------------------------------
# Pagos (máquina de estados única) y su detalle
# ---------------------------------------------------------------------------


class Pago(Base):
    """Pago. Estado gobernado por EstadoPago (máquina única) — regla 3."""

    __tablename__ = "pagos"
    __table_args__ = (
        Index("ix_pago_org_estado", "organizacion_id", "estado"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    organizacion_id: Mapped[int] = mapped_column(
        ForeignKey("organizaciones.id"), index=True
    )
    miembro_id: Mapped[int] = mapped_column(ForeignKey("miembros.id"), index=True)
    estado: Mapped[EstadoPago] = mapped_column(
        SAEnum(EstadoPago), default=EstadoPago.registrado
    )
    metodo: Mapped[MetodoPago] = mapped_column(SAEnum(MetodoPago))
    monto_total: Mapped[float] = mapped_column(Numeric(10, 2))

    # Evidencia / conciliación PagoOK.
    evidencia_hora_voucher: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    operacion_codigo: Mapped[str | None] = mapped_column(String(60), nullable=True)
    pagook_match_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    validado_por: Mapped[int | None] = mapped_column(
        ForeignKey("usuarios.id"), nullable=True
    )

    # Timestamps por transición (auditoría de la máquina de estados).
    registrado_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_ahora
    )
    validado_en: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    rechazado_en: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    anulado_en: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    motivo_rechazo: Mapped[str | None] = mapped_column(Text, nullable=True)

    detalle: Mapped[list["PagoDetalle"]] = relationship(
        back_populates="pago", cascade="all, delete-orphan"
    )
    comprobante: Mapped["Comprobante"] = relationship(
        back_populates="pago", uselist=False
    )


class PagoDetalle(Base):
    """Aplicación de un pago a una deuda concreta (pago parcial por línea)."""

    __tablename__ = "pagos_detalle"

    id: Mapped[int] = mapped_column(primary_key=True)
    pago_id: Mapped[int] = mapped_column(ForeignKey("pagos.id"), index=True)
    deuda_id: Mapped[int] = mapped_column(ForeignKey("deudas.id"), index=True)
    monto_aplicado: Mapped[float] = mapped_column(Numeric(10, 2))

    pago: Mapped[Pago] = relationship(back_populates="detalle")
    deuda: Mapped[Deuda] = relationship()


# ---------------------------------------------------------------------------
# Comprobantes (espejo de facturalo.pro — la verdad vive allá)
# ---------------------------------------------------------------------------


class Comprobante(Base):
    """Espejo local del comprobante emitido en facturalo.pro."""

    __tablename__ = "comprobantes"

    id: Mapped[int] = mapped_column(primary_key=True)
    pago_id: Mapped[int] = mapped_column(
        ForeignKey("pagos.id"), unique=True, index=True
    )
    facturalo_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    tipo: Mapped[TipoComprobante] = mapped_column(SAEnum(TipoComprobante))
    serie_numero: Mapped[str | None] = mapped_column(String(40), nullable=True)
    estado_sunat: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pdf_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    xml_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    emitido_en: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    pago: Mapped[Pago] = relationship(back_populates="comprobante")


# ---------------------------------------------------------------------------
# Constancias
# ---------------------------------------------------------------------------


class ConstanciaTipo(Base):
    """Catálogo de constancias por organización (nombre, plantilla, precio)."""

    __tablename__ = "constancias_tipos"

    id: Mapped[int] = mapped_column(primary_key=True)
    organizacion_id: Mapped[int] = mapped_column(
        ForeignKey("organizaciones.id"), index=True
    )
    nombre: Mapped[str] = mapped_column(String(200))
    plantilla: Mapped[str | None] = mapped_column(Text, nullable=True)
    precio: Mapped[float] = mapped_column(Numeric(10, 2), default=0)
    activo: Mapped[bool] = mapped_column(Boolean, default=True)


class ConstanciaEmitida(Base):
    """Constancia emitida a un miembro."""

    __tablename__ = "constancias_emitidas"

    id: Mapped[int] = mapped_column(primary_key=True)
    constancia_tipo_id: Mapped[int] = mapped_column(
        ForeignKey("constancias_tipos.id"), index=True
    )
    miembro_id: Mapped[int] = mapped_column(ForeignKey("miembros.id"), index=True)
    pago_id: Mapped[int | None] = mapped_column(ForeignKey("pagos.id"), nullable=True)
    pdf_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    emitida_en: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_ahora
    )


# ---------------------------------------------------------------------------
# Integraciones (credenciales por organización, CIFRADAS — regla 5)
# ---------------------------------------------------------------------------


class Integracion(Base):
    """Credenciales y series por organización. Secretos cifrados con Fernet.

    JAMÁS texto plano. Las columnas *_cifrado guardan el ciphertext Fernet;
    services/cifrado.py descifra solo en memoria al momento de usar.
    """

    __tablename__ = "integraciones"

    id: Mapped[int] = mapped_column(primary_key=True)
    organizacion_id: Mapped[int] = mapped_column(
        ForeignKey("organizaciones.id"), unique=True, index=True
    )

    # facturalo.pro
    facturalo_api_key_cifrado: Mapped[str | None] = mapped_column(Text, nullable=True)
    facturalo_api_secret_cifrado: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    serie_boleta: Mapped[str | None] = mapped_column(String(10), nullable=True)
    serie_factura: Mapped[str | None] = mapped_column(String(10), nullable=True)

    # PagoOK
    pagook_config_cifrado: Mapped[str | None] = mapped_column(Text, nullable=True)

    # OpenPay (F2, nullable)
    openpay_config_cifrado: Mapped[str | None] = mapped_column(Text, nullable=True)

    organizacion: Mapped[Organizacion] = relationship(back_populates="integracion")
