BEGIN;

ALTER TABLE usuarios
    ALTER COLUMN senha TYPE VARCHAR(255);

CREATE TABLE permissoes_perfil (
    id BIGSERIAL PRIMARY KEY,
    perfil VARCHAR(100) NOT NULL,
    permissao VARCHAR(100) NOT NULL,
    subpermissao VARCHAR(100) NOT NULL DEFAULT '',
    permitido BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT uq_permissao_perfil UNIQUE (perfil, permissao, subpermissao)
);
CREATE INDEX ix_permissoes_perfil_perfil ON permissoes_perfil(perfil);
CREATE INDEX ix_permissoes_perfil_permissao ON permissoes_perfil(permissao);

INSERT INTO permissoes_perfil (perfil, permissao, subpermissao)
VALUES
    ('dev', 'usuarios', 'gerenciar'),
    ('dev', 'abonos', 'aprovar'),
    ('dev', 'abonos', 'criar_global')
ON CONFLICT DO NOTHING;

CREATE TABLE sessoes_usuario (
    id VARCHAR(36) PRIMARY KEY,
    legacy_log_id INTEGER UNIQUE REFERENCES log_acesso_wfm(id) ON DELETE SET NULL,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id) ON DELETE RESTRICT,
    token_hash VARCHAR(64),
    criada_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ultima_atividade_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    encerrada_em TIMESTAMPTZ,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    motivo_encerramento VARCHAR(100),
    ip_criacao VARCHAR(45),
    user_agent VARCHAR(255),
    login VARCHAR(50) NOT NULL,
    matricula VARCHAR(50),
    nome VARCHAR(100) NOT NULL,
    perfil VARCHAR(100),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT ck_sessoes_usuario_status
        CHECK (status IN ('active', 'logged_out', 'expired', 'revoked')),
    CONSTRAINT ck_sessoes_usuario_encerramento CHECK (
        (status = 'active' AND encerrada_em IS NULL)
        OR (status <> 'active' AND encerrada_em IS NOT NULL)
    )
);

CREATE UNIQUE INDEX uq_sessoes_usuario_token_hash
    ON sessoes_usuario(token_hash) WHERE token_hash IS NOT NULL;
CREATE INDEX ix_sessoes_usuario_usuario_id ON sessoes_usuario(usuario_id);
CREATE INDEX ix_sessoes_usuario_status ON sessoes_usuario(status);
CREATE INDEX ix_sessoes_usuario_ultima_atividade ON sessoes_usuario(ultima_atividade_em);
CREATE INDEX ix_sessoes_usuario_active_presence
    ON sessoes_usuario(usuario_id, ultima_atividade_em)
    WHERE status = 'active' AND encerrada_em IS NULL;

-- Migra o histórico sem excluir ou alterar a tabela legada. Para registros sem
-- logout, data_login é a última atividade confiável disponível.
INSERT INTO sessoes_usuario (
    id, legacy_log_id, usuario_id, token_hash, criada_em, ultima_atividade_em,
    encerrada_em, status, motivo_encerramento, login, matricula, nome, perfil,
    created_at, updated_at
)
SELECT
    CONCAT(
        SUBSTRING(seed, 1, 8), '-', SUBSTRING(seed, 9, 4), '-',
        '4', SUBSTRING(seed, 14, 3), '-', 'a', SUBSTRING(seed, 18, 3), '-',
        SUBSTRING(seed, 21, 12)
    ),
    source.id,
    source.id_usuario,
    NULL,
    source.data_login,
    COALESCE(source.data_logout, source.data_login),
    CASE
        WHEN source.data_logout IS NOT NULL THEN source.data_logout
        WHEN source.data_login <= NOW() - make_interval(mins => COALESCE(
            NULLIF(current_setting('wfm.session_inactivity_minutes', TRUE), '')::INTEGER, 5
        )) THEN source.data_login
        ELSE NULL
    END,
    CASE
        WHEN source.data_logout IS NOT NULL THEN 'logged_out'
        WHEN source.data_login <= NOW() - make_interval(mins => COALESCE(
            NULLIF(current_setting('wfm.session_inactivity_minutes', TRUE), '')::INTEGER, 5
        )) THEN 'expired'
        ELSE 'active'
    END,
    CASE
        WHEN source.data_logout IS NOT NULL THEN 'logout_legado'
        WHEN source.data_login <= NOW() - make_interval(mins => COALESCE(
            NULLIF(current_setting('wfm.session_inactivity_minutes', TRUE), '')::INTEGER, 5
        )) THEN 'inatividade_migracao'
        ELSE NULL
    END,
    source.login, source.matricula, source.nome, source.perfil, NOW(), NOW()
FROM (
    SELECT legacy.*, MD5(legacy.id::TEXT || ':' || legacy.data_login::TEXT) AS seed
    FROM log_acesso_wfm legacy
) source
ON CONFLICT (legacy_log_id) DO NOTHING;

COMMIT;
