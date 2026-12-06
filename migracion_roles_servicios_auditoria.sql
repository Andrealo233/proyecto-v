USE veredal_db;

CREATE TABLE IF NOT EXISTS organizaciones (
    id INT AUTO_INCREMENT PRIMARY KEY,
    nombre VARCHAR(160) NOT NULL UNIQUE,
    municipio VARCHAR(100) NOT NULL DEFAULT '',
    vereda VARCHAR(100) NOT NULL DEFAULT '',
    activo TINYINT NOT NULL DEFAULT 1,
    creado_por VARCHAR(100) NOT NULL,
    creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO organizaciones (nombre, municipio, vereda, creado_por)
VALUES ('Organización principal', '', '', 'Migración inicial')
ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id);
SET @organizacion_principal = LAST_INSERT_ID();

CREATE TABLE IF NOT EXISTS administradores (
    id INT AUTO_INCREMENT PRIMARY KEY,
    usuario VARCHAR(80) NOT NULL UNIQUE,
    nombre VARCHAR(100) NOT NULL,
    clave VARCHAR(255) NOT NULL,
    activo TINYINT NOT NULL DEFAULT 1,
    creado_por VARCHAR(80) NOT NULL,
    creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS auditoria (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    usuario VARCHAR(100) NOT NULL,
    rol VARCHAR(30) NOT NULL,
    accion VARCHAR(100) NOT NULL,
    metodo VARCHAR(10) NOT NULL,
    ruta VARCHAR(255) NOT NULL,
    codigo_respuesta SMALLINT UNSIGNED NOT NULL,
    creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    INDEX idx_auditoria_fecha (creado_en),
    INDEX idx_auditoria_usuario (usuario, creado_en)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS servicios_comunitarios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    titulo VARCHAR(160) NOT NULL,
    descripcion VARCHAR(2000) NOT NULL,
    activo TINYINT NOT NULL DEFAULT 1,
    creado_por VARCHAR(100) NOT NULL,
    creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actualizado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_servicios_comunitarios_activos (activo, creado_en)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS solicitudes_servicios (
    id INT AUTO_INCREMENT PRIMARY KEY,
    servicio_id INT NOT NULL,
    usuario_documento VARCHAR(30) NOT NULL,
    detalle VARCHAR(500) NOT NULL DEFAULT '',
    estado ENUM('Pendiente', 'Aprobada', 'Rechazada', 'Completada') NOT NULL DEFAULT 'Pendiente',
    creado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actualizado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    CONSTRAINT fk_solicitudes_servicio
        FOREIGN KEY (servicio_id) REFERENCES servicios_comunitarios(id) ON DELETE CASCADE,
    INDEX idx_solicitudes_servicios_usuario (usuario_documento, creado_en),
    INDEX idx_solicitudes_servicios_estado (estado, creado_en)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE servicios_comunitarios ADD COLUMN organizacion_id INT NULL;
UPDATE servicios_comunitarios
SET organizacion_id=@organizacion_principal
WHERE organizacion_id IS NULL;
ALTER TABLE servicios_comunitarios
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_servicios_organizacion (organizacion_id, activo, creado_en),
    ADD CONSTRAINT fk_servicios_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);

ALTER TABLE usuarios ADD COLUMN organizacion_id INT NULL;
UPDATE usuarios SET organizacion_id=@organizacion_principal WHERE organizacion_id IS NULL;
ALTER TABLE usuarios
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_usuarios_organizacion (organizacion_id),
    ADD CONSTRAINT fk_usuarios_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);

ALTER TABLE asociados ADD COLUMN organizacion_id INT NULL;
UPDATE asociados SET organizacion_id=@organizacion_principal WHERE organizacion_id IS NULL;
ALTER TABLE asociados
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_asociados_organizacion (organizacion_id),
    ADD CONSTRAINT fk_asociados_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);

ALTER TABLE facturas ADD COLUMN organizacion_id INT NULL;
UPDATE facturas SET organizacion_id=@organizacion_principal WHERE organizacion_id IS NULL;
ALTER TABLE facturas
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_facturas_organizacion (organizacion_id, documento, periodo),
    ADD CONSTRAINT fk_facturas_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);

ALTER TABLE pqrs ADD COLUMN organizacion_id INT NULL;
UPDATE pqrs SET organizacion_id=@organizacion_principal WHERE organizacion_id IS NULL;
ALTER TABLE pqrs
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_pqrs_organizacion (organizacion_id, usuario_documento),
    ADD CONSTRAINT fk_pqrs_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);

ALTER TABLE publicaciones ADD COLUMN organizacion_id INT NULL;
UPDATE publicaciones SET organizacion_id=@organizacion_principal WHERE organizacion_id IS NULL;
ALTER TABLE publicaciones
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_publicaciones_organizacion (organizacion_id, activo, actualizado_en),
    ADD CONSTRAINT fk_publicaciones_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);

ALTER TABLE telemetria ADD COLUMN organizacion_id INT NULL;
UPDATE telemetria SET organizacion_id=@organizacion_principal WHERE organizacion_id IS NULL;
ALTER TABLE telemetria
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_telemetria_organizacion (organizacion_id, id),
    ADD CONSTRAINT fk_telemetria_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);

ALTER TABLE instalaciones ADD COLUMN organizacion_id INT NULL;
UPDATE instalaciones SET organizacion_id=@organizacion_principal WHERE organizacion_id IS NULL;
ALTER TABLE instalaciones
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_instalaciones_organizacion (organizacion_id),
    ADD CONSTRAINT fk_instalaciones_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);

ALTER TABLE actividad_reciente ADD COLUMN organizacion_id INT NULL;
UPDATE actividad_reciente SET organizacion_id=@organizacion_principal WHERE organizacion_id IS NULL;
ALTER TABLE actividad_reciente
    MODIFY organizacion_id INT NOT NULL,
    ADD INDEX idx_actividad_organizacion (organizacion_id, fecha),
    ADD CONSTRAINT fk_actividad_organizacion
        FOREIGN KEY (organizacion_id) REFERENCES organizaciones(id);
