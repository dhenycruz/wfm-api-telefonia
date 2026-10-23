BEGIN;

-- Reaplica os horários das sessões migradas às suas linhas originais.
UPDATE log_acesso_wfm legacy
SET data_logout = sessions.encerrada_em
FROM sessoes_usuario sessions
WHERE sessions.legacy_log_id = legacy.id;

-- Preserva no histórico legado as sessões criadas depois da migração.
INSERT INTO log_acesso_wfm (
    id_usuario, matricula, nome, login, perfil, data_login, data_logout
)
SELECT
    usuario_id, matricula, nome, login, perfil, criada_em, encerrada_em
FROM sessoes_usuario
WHERE legacy_log_id IS NULL;

DROP TABLE sessoes_usuario;
DROP TABLE permissoes_perfil;

-- O VARCHAR(255) é mantido porque hashes seguros não podem ser reduzidos sem
-- truncamento. A conversão de senha é propositalmente irreversível.

COMMIT;
