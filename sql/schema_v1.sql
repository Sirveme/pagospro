-- sql/schema_v1.sql -- esquema de referencia (PostgreSQL) generado desde app/models.py
-- En produccion: aplicar ESTE SQL en PGAdmin antes del deploy (create_all desactivado).
-- Generado por scripts (no editar a mano).

-- ===========================================================================
-- Tipos ENUM (deben crearse ANTES de las tablas que los usan).
-- CREATE TYPE no admite IF NOT EXISTS -> patron idempotente con DO/EXCEPTION.
-- Los valores son los NOMBRES de los miembros del Enum de Python, que es lo
-- que SQLAlchemy persiste por defecto (coincide con lo que escribe el ORM).
-- ===========================================================================

DO $$ BEGIN
    CREATE TYPE tipovertical AS ENUM ('colegio_profesional', 'club', 'condominio', 'colegio_escolar');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE estadoorganizacion AS ENUM ('activa', 'suspendida', 'inactiva');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE afectacionigv AS ENUM ('gravado', 'exonerado', 'inafecto');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE periodicidad AS ENUM ('mensual', 'anual', 'puntual');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE condicionmiembro AS ENUM ('activo', 'vitalicio', 'inactivo');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE rolusuario AS ENUM ('admin', 'cajero');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE estadodeuda AS ENUM ('pendiente', 'parcial', 'pagada', 'condonada');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE estadopago AS ENUM ('registrado', 'por_validar', 'validado', 'comprobante_emitido', 'rechazado', 'anulado');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE metodopago AS ENUM ('efectivo', 'yape', 'plin', 'transferencia', 'tarjeta_presencial');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

DO $$ BEGIN
    CREATE TYPE tipocomprobante AS ENUM ('boleta', 'factura');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- ===========================================================================
-- Tablas e indices
-- ===========================================================================

CREATE TABLE organizaciones (
	id SERIAL NOT NULL, 
	razon_social VARCHAR(255) NOT NULL, 
	ruc VARCHAR(11) NOT NULL, 
	tipo_vertical tipovertical NOT NULL, 
	region VARCHAR(100), 
	es_amazonia BOOLEAN NOT NULL, 
	logo_url VARCHAR(500), 
	estado estadoorganizacion NOT NULL, 
	creado_en TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id)
);
CREATE UNIQUE INDEX ix_organizaciones_ruc ON organizaciones (ruc);

CREATE TABLE conceptos (
	id SERIAL NOT NULL, 
	organizacion_id INTEGER NOT NULL, 
	nombre VARCHAR(200) NOT NULL, 
	precio NUMERIC(10, 2) NOT NULL, 
	afectacion_igv afectacionigv NOT NULL, 
	periodicidad periodicidad NOT NULL, 
	acepta_pago_parcial BOOLEAN NOT NULL, 
	activo BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(organizacion_id) REFERENCES organizaciones (id)
);
CREATE INDEX ix_conceptos_organizacion_id ON conceptos (organizacion_id);

CREATE TABLE config_cobranza (
	id SERIAL NOT NULL, 
	organizacion_id INTEGER NOT NULL, 
	fecha_limite_dia INTEGER NOT NULL, 
	vitalicio_anios INTEGER NOT NULL, 
	habilidad_meses_ordinaria INTEGER NOT NULL, 
	habilidad_meses_fraccionamiento INTEGER NOT NULL, 
	fracc_inicial_pct NUMERIC(5, 2) NOT NULL, 
	fracc_cuota_minima NUMERIC(10, 2) NOT NULL, 
	fracc_plazo_max_meses INTEGER NOT NULL, 
	permite_pago_parcial BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(organizacion_id) REFERENCES organizaciones (id)
);
CREATE UNIQUE INDEX ix_config_cobranza_organizacion_id ON config_cobranza (organizacion_id);

CREATE TABLE constancias_tipos (
	id SERIAL NOT NULL, 
	organizacion_id INTEGER NOT NULL, 
	nombre VARCHAR(200) NOT NULL, 
	plantilla TEXT, 
	precio NUMERIC(10, 2) NOT NULL, 
	activo BOOLEAN NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(organizacion_id) REFERENCES organizaciones (id)
);
CREATE INDEX ix_constancias_tipos_organizacion_id ON constancias_tipos (organizacion_id);

CREATE TABLE integraciones (
	id SERIAL NOT NULL, 
	organizacion_id INTEGER NOT NULL, 
	facturalo_api_key_cifrado TEXT, 
	facturalo_api_secret_cifrado TEXT, 
	serie_boleta VARCHAR(10), 
	serie_factura VARCHAR(10), 
	pagook_config_cifrado TEXT, 
	openpay_config_cifrado TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(organizacion_id) REFERENCES organizaciones (id)
);
CREATE UNIQUE INDEX ix_integraciones_organizacion_id ON integraciones (organizacion_id);

CREATE TABLE miembros (
	id SERIAL NOT NULL, 
	organizacion_id INTEGER NOT NULL, 
	matricula VARCHAR(40) NOT NULL, 
	dni VARCHAR(15) NOT NULL, 
	nombres VARCHAR(150) NOT NULL, 
	apellidos VARCHAR(150) NOT NULL, 
	email VARCHAR(180), 
	celular VARCHAR(30), 
	condicion condicionmiembro NOT NULL, 
	habilidad_vence TIMESTAMP WITH TIME ZONE, 
	clave_portal VARCHAR(255), 
	ruc_facturacion VARCHAR(11), 
	creado_en TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_matricula_por_org UNIQUE (organizacion_id, matricula), 
	CONSTRAINT uq_dni_por_org UNIQUE (organizacion_id, dni), 
	FOREIGN KEY(organizacion_id) REFERENCES organizaciones (id)
);
CREATE INDEX ix_miembros_organizacion_id ON miembros (organizacion_id);
CREATE INDEX ix_miembro_org_apellidos ON miembros (organizacion_id, apellidos);

CREATE TABLE usuarios (
	id SERIAL NOT NULL, 
	organizacion_id INTEGER NOT NULL, 
	usuario VARCHAR(80) NOT NULL, 
	nombre VARCHAR(150) NOT NULL, 
	rol rolusuario NOT NULL, 
	clave_hash VARCHAR(255) NOT NULL, 
	activo BOOLEAN NOT NULL, 
	creado_en TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_usuario_por_org UNIQUE (organizacion_id, usuario), 
	FOREIGN KEY(organizacion_id) REFERENCES organizaciones (id)
);
CREATE INDEX ix_usuarios_organizacion_id ON usuarios (organizacion_id);

CREATE TABLE deudas (
	id SERIAL NOT NULL, 
	miembro_id INTEGER NOT NULL, 
	concepto_id INTEGER NOT NULL, 
	periodo_anio INTEGER NOT NULL, 
	periodo_mes INTEGER, 
	monto NUMERIC(10, 2) NOT NULL, 
	saldo NUMERIC(10, 2) NOT NULL, 
	estado estadodeuda NOT NULL, 
	creado_en TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_deuda_concepto_periodo_miembro UNIQUE (miembro_id, concepto_id, periodo_anio, periodo_mes), 
	FOREIGN KEY(miembro_id) REFERENCES miembros (id), 
	FOREIGN KEY(concepto_id) REFERENCES conceptos (id)
);
CREATE INDEX ix_deudas_concepto_id ON deudas (concepto_id);
CREATE INDEX ix_deudas_miembro_id ON deudas (miembro_id);
CREATE INDEX ix_deuda_miembro_estado ON deudas (miembro_id, estado);

CREATE TABLE pagos (
	id SERIAL NOT NULL, 
	organizacion_id INTEGER NOT NULL, 
	miembro_id INTEGER NOT NULL, 
	estado estadopago NOT NULL, 
	metodo metodopago NOT NULL, 
	monto_total NUMERIC(10, 2) NOT NULL, 
	evidencia_hora_voucher TIMESTAMP WITH TIME ZONE, 
	operacion_codigo VARCHAR(60), 
	pagook_match_id VARCHAR(80), 
	validado_por INTEGER, 
	registrado_en TIMESTAMP WITH TIME ZONE NOT NULL, 
	validado_en TIMESTAMP WITH TIME ZONE, 
	rechazado_en TIMESTAMP WITH TIME ZONE, 
	anulado_en TIMESTAMP WITH TIME ZONE, 
	motivo_rechazo TEXT, 
	PRIMARY KEY (id), 
	FOREIGN KEY(organizacion_id) REFERENCES organizaciones (id), 
	FOREIGN KEY(miembro_id) REFERENCES miembros (id), 
	FOREIGN KEY(validado_por) REFERENCES usuarios (id)
);
CREATE INDEX ix_pagos_organizacion_id ON pagos (organizacion_id);
CREATE INDEX ix_pagos_miembro_id ON pagos (miembro_id);
CREATE INDEX ix_pago_org_estado ON pagos (organizacion_id, estado);

CREATE TABLE comprobantes (
	id SERIAL NOT NULL, 
	pago_id INTEGER NOT NULL, 
	facturalo_id VARCHAR(80), 
	tipo tipocomprobante NOT NULL, 
	serie_numero VARCHAR(40), 
	estado_sunat VARCHAR(40), 
	pdf_url VARCHAR(500), 
	xml_url VARCHAR(500), 
	emitido_en TIMESTAMP WITH TIME ZONE, 
	PRIMARY KEY (id), 
	FOREIGN KEY(pago_id) REFERENCES pagos (id)
);
CREATE UNIQUE INDEX ix_comprobantes_pago_id ON comprobantes (pago_id);

CREATE TABLE constancias_emitidas (
	id SERIAL NOT NULL, 
	constancia_tipo_id INTEGER NOT NULL, 
	miembro_id INTEGER NOT NULL, 
	pago_id INTEGER, 
	pdf_url VARCHAR(500), 
	emitida_en TIMESTAMP WITH TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(constancia_tipo_id) REFERENCES constancias_tipos (id), 
	FOREIGN KEY(miembro_id) REFERENCES miembros (id), 
	FOREIGN KEY(pago_id) REFERENCES pagos (id)
);
CREATE INDEX ix_constancias_emitidas_constancia_tipo_id ON constancias_emitidas (constancia_tipo_id);
CREATE INDEX ix_constancias_emitidas_miembro_id ON constancias_emitidas (miembro_id);

CREATE TABLE pagos_detalle (
	id SERIAL NOT NULL, 
	pago_id INTEGER NOT NULL, 
	deuda_id INTEGER NOT NULL, 
	monto_aplicado NUMERIC(10, 2) NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(pago_id) REFERENCES pagos (id), 
	FOREIGN KEY(deuda_id) REFERENCES deudas (id)
);
CREATE INDEX ix_pagos_detalle_deuda_id ON pagos_detalle (deuda_id);
CREATE INDEX ix_pagos_detalle_pago_id ON pagos_detalle (pago_id);
