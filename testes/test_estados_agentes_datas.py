import importlib.util
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch


SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'scripts' / 'estados_agentes.py'
SPEC = importlib.util.spec_from_file_location('estados_agentes_script', SCRIPT_PATH)
MODULO = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULO)


class EstadosAgentesDatasTestCase(unittest.TestCase):
    def test_banco_sem_fuso_e_api_com_fuso_representam_mesmo_instante(self):
        data_banco = MODULO.normalizar_data_estado(datetime(2026, 7, 17, 6, 59, 59))
        data_api = MODULO.normalizar_data_estado('2026-07-17T06:59:59-03:00')

        self.assertEqual(data_banco, data_api)

    def test_converte_utc_para_horario_de_sao_paulo(self):
        data = MODULO.normalizar_data_estado('2026-07-17T09:59:59Z')

        self.assertEqual(data.isoformat(), '2026-07-17T06:59:59-03:00')

    def test_remove_microssegundos_antes_da_comparacao(self):
        data = MODULO.normalizar_data_estado('2026-07-17T06:59:59.987654-03:00')

        self.assertEqual(data.microsecond, 0)

    def test_preserva_formato_atual_gravado_no_banco(self):
        data = MODULO.data_estado_para_banco('2026-07-17T06:59:59-03:00')

        self.assertEqual(data, datetime(2026, 7, 17, 6, 59, 59))
        self.assertIsNone(data.tzinfo)

    def test_ids_iguais_em_servidores_diferentes_geram_chaves_distintas(self):
        self.assertNotEqual(
            MODULO.chave_agente('MDS', 97),
            MODULO.chave_agente('MESP', 97),
        )

    def test_estado_do_mds_nao_sobrescreve_mesmo_id_do_mesp(self):
        MODULO.estado_timeline = {
            ('MESP', 97): {
                'status': 'pause',
                'tipo_pausa': 'BACKOFFICE',
                'inicio': MODULO.normalizar_data_estado(
                    '2026-07-20T12:55:00-03:00'
                ),
            }
        }
        cursor = MagicMock()
        cursor.fetchone.return_value = None
        agente_mds = {
            'id': 97,
            'servidor': 'MDS',
            'online': True,
            'globalStatus': 'idle',
            'lastIdleAt': '2026-07-20T11:50:03-03:00',
            'matricula': '7039',
            'nome_completo': 'Operador MDS',
            'queue': 'GERAL',
        }

        with patch('builtins.print'):
            MODULO.processar_estado(agente_mds, MagicMock(), cursor)

        self.assertIn(('MESP', 97), MODULO.estado_timeline)
        self.assertIn(('MDS', 97), MODULO.estado_timeline)
        self.assertEqual(MODULO.estado_timeline[('MESP', 97)]['status'], 'pause')

        consulta_sql, consulta_parametros = cursor.execute.call_args_list[0].args
        self.assertIn("UPPER(TRIM(COALESCE(servidor, 'MDS')))", consulta_sql)
        self.assertEqual(
            consulta_parametros,
            (97, 'MDS', datetime(2026, 7, 20, 11, 50, 3)),
        )

    def test_offline_fecha_somente_o_servidor_ausente(self):
        inicio = MODULO.normalizar_data_estado('2026-07-20T07:00:00-03:00')
        MODULO.estado_timeline = {
            ('MDS', 97): {'status': 'idle', 'tipo_pausa': None, 'inicio': inicio},
            ('MESP', 97): {'status': 'idle', 'tipo_pausa': None, 'inicio': inicio},
        }
        cursor = MagicMock()

        with patch('builtins.print'):
            MODULO.verificar_deslogados(
                {('MESP', 97)},
                MagicMock(),
                cursor,
            )

        self.assertNotIn(('MDS', 97), MODULO.estado_timeline)
        self.assertIn(('MESP', 97), MODULO.estado_timeline)
        sql, parametros = cursor.execute.call_args.args
        self.assertIn("UPPER(TRIM(COALESCE(servidor, 'MDS')))", sql)
        self.assertEqual(parametros, (97, 'MDS'))


if __name__ == '__main__':
    unittest.main()
