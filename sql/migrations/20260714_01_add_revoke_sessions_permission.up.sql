BEGIN;

-- Perfis que já gerenciam usuários também podem encerrar suas sessões.
INSERT INTO permissoes_perfil (perfil, permissao, subpermissao, permitido)
SELECT DISTINCT perfil, 'usuarios', 'encerrar_sessoes', TRUE
FROM permissoes_perfil
WHERE permissao = 'usuarios'
  AND subpermissao = 'gerenciar'
  AND permitido IS TRUE
ON CONFLICT (perfil, permissao, subpermissao) DO NOTHING;

COMMIT;
