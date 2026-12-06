USE veredal_db;

ALTER TABLE pqrs
    ADD COLUMN usuario_documento VARCHAR(30) NULL,
    ADD INDEX idx_pqrs_usuario_documento (usuario_documento);
