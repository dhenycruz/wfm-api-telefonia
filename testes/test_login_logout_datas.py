import importlib.util
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch


SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'scripts' / 'login_logout.py'
SPEC = importlib.util.spec_from_file_location('login_logout_script', SCRIPT_PATH)
MODULO = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULO)


class LoginLogoutDatasTestCase(unittest.TestCase):
    def test_banco_sem_fuso_e_api_com_fuso_representam_mesmo_instante(self):
        data_banco = MODULO.normalizar_data_login(datetime(2026, 7, 20, 7, 0, 40))
        data_api = MODULO.normalizar_data_login('2026-07-20T07:00:40-03:00')

        self.assertEqual(data_banco, data_api)

    def test_converte_utc_para_horario_de_sao_paulo(self):
        data = MODULO.normalizar_data_login('2026-07-20T10:00:40Z')

        self.assertEqual(data.isoformat(), '2026-07-20T07:00:40-03:00')

    def test_remove_microssegundos_antes_da_comparacao(self):
        data = MODULO.normalizar_data_login('2026-07-20T07:00:40.987654-03:00')

        self.assertEqual(data.microsecond, 0)

    def test_preserva_formato_atual_gravado_no_banco(self):
        data = MODULO.data_login_para_banco('2026-07-20T07:00:40-03:00')

        self.assertEqual(data, datetime(2026, 7, 20, 7, 0, 40))
        self.assertIsNone(data.tzinfo)

    def test_ids_iguais_em_servidores_diferentes_geram_chaves_distintas(self):
        self.assertNotEqual(
            MODULO.chave_agente('MDS', 97),
            MODULO.chave_agente('MESP', 97),
        )

    def test_nome_do_servidor_e_normalizado_na_chave(self):
        self.assertEqual(
            MODULO.chave_agente(' mesp ', 97),
            MODULO.chave_agente('MESP', 97),
        )

    def test_mesmo_login_em_formatos_diferentes_nao_gera_evento(self):
        MODULO.estado_anterior = {
            ('MESP', 97): {
                'online': True,
                'last_login': MODULO.normalizar_data_login(
                    datetime(2026, 7, 20, 7, 2, 7)
                ),
            }
        }
        conexao = MagicMock()
        cursor = conexao.cursor.return_value
        agente = {
            'id': 97,
            'servidor': 'MESP',
            'online': True,
            'lastLoginAt': '2026-07-20T07:02:07-03:00',
            'nome_completo': 'Operador teste',
        }

        with (
            patch.object(MODULO.psycopg2, 'connect', return_value=conexao),
            patch('builtins.print'),
        ):
            MODULO.registrar_evento(agente)

        cursor.execute.assert_not_called()
        conexao.commit.assert_called_once()

    def test_logout_filtra_id_e_servidor(self):
        MODULO.estado_anterior = {
            ('MESP', 97): {
                'online': True,
                'last_login': MODULO.normalizar_data_login(
                    '2026-07-20T07:02:07-03:00'
                ),
            }
        }
        conexao = MagicMock()
        cursor = conexao.cursor.return_value
        agente = {
            'id': 97,
            'servidor': ' mesp ',
            'online': False,
            'lastLoginAt': '2026-07-20T07:02:07-03:00',
            'nome_completo': 'Operador teste',
        }

        with (
            patch.object(MODULO.psycopg2, 'connect', return_value=conexao),
            patch('builtins.print'),
        ):
            MODULO.registrar_evento(agente)

        sql, parametros = cursor.execute.call_args.args
        self.assertIn("UPPER(TRIM(COALESCE(servidor, 'MDS')))", sql)
        self.assertEqual(parametros, (97, 'MESP'))


if __name__ == '__main__':
    unittest.main()
