BEGIN;

DELETE FROM permissoes_perfil
WHERE permissao = 'usuarios'
  AND subpermissao = 'encerrar_sessoes';

COMMIT;
