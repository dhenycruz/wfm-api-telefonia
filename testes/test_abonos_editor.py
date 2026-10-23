import unittest
from types import SimpleNamespace

from flask import Flask, g

from routes.abonos_routes import _nome_real_editor


class AbonosEditorTestCase(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)

    def test_usa_usuario_autenticado_quando_autenticacao_esta_ativa(self):
        self.app.config['AUTH_ENABLED'] = True

        with self.app.app_context():
            g.usuario = SimpleNamespace(nome='Usuario Autenticado')
            nome = _nome_real_editor({'nome_usuario_editor': 'Nome Informado'})

        self.assertEqual(nome, 'Usuario Autenticado')

    def test_usa_nome_enviado_pelo_painel_quando_api_esta_publica(self):
        self.app.config['AUTH_ENABLED'] = False

        with self.app.app_context():
            g.usuario = SimpleNamespace(nome='Sistema')
            nome = _nome_real_editor({'nome_usuario_editor': 'Maria Solicitante'})

        self.assertEqual(nome, 'Maria Solicitante')

    def test_nao_inventa_usuario_quando_nome_nao_foi_enviado(self):
        self.app.config['AUTH_ENABLED'] = False

        with self.app.app_context():
            g.usuario = SimpleNamespace(nome='Sistema')
            nome = _nome_real_editor({})

        self.assertEqual(nome, '')


if __name__ == '__main__':
    unittest.main()
