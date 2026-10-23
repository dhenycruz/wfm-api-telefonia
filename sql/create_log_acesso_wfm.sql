-- Tabela de logs de acesso ao WFM
-- Registra login e logout dos usuários com data e hora

CREATE TABLE IF NOT EXISTS log_acesso_wfm (
    id          SERIAL PRIMARY KEY,
    id_usuario  INTEGER NOT NULL REFERENCES usuarios(id),
    matricula   VARCHAR(50),
    nome        VARCHAR(100) NOT NULL,
    login       VARCHAR(50) NOT NULL,
    perfil      VARCHAR(100),
    data_login  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    data_logout TIMESTAMPTZ
);

-- Índices para consultas frequentes
CREATE INDEX IF NOT EXISTS idx_log_acesso_wfm_usuario   ON log_acesso_wfm (id_usuario);
CREATE INDEX IF NOT EXISTS idx_log_acesso_wfm_matricula ON log_acesso_wfm (matricula);
CREATE INDEX IF NOT EXISTS idx_log_acesso_wfm_login     ON log_acesso_wfm (data_login DESC);
