import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Configura ambiente isolado em memória antes de importar app/Config
os.environ["WFM_DATABASE_URL"] = "sqlite:///:memory:"
os.environ["WFM_REDIS_URL"] = "none"
os.environ["WFM_TELEPHONY_PROVIDER"] = "asterisk"
os.environ["WFM_AUTH_ENABLED"] = "true"
os.environ["WFM_API_PORT"] = "5002"

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app import app
from ami_worker.event_processor import AmiEventProcessor
from database.connection import db
from database.models import (
    CallsReport,
    FilasTelefonia,
    Funcionarios,
    HistoricoEstadosTimeline,
    HistoricoLogin,
    TelefoniaCurvasIntraday,
    TelefoniaFilasConfig,
    TelefoniaPausasConfig,
    TelefoniaRamais,
    Usuarios,
)
from init_db import _seed_default_telephony, _seed_default_users
from services.ami_client import extract_ramal_from_interface, format_ami_action, parse_ami_packet


class FakeRedis:
    def __init__(self):
        self.kv = {}
        self.hashes = {}

    def ping(self):
        return True

    def set(self, key, value, ex=None):
        self.kv[key] = value

    def get(self, key):
        return self.kv.get(key)

    def hset(self, name, key, value):
        self.hashes.setdefault(name, {})[str(key)] = value

    def hget(self, name, key):
        return self.hashes.get(name, {}).get(str(key))

    def hgetall(self, name):
        return dict(self.hashes.get(name, {}))

    def hdel(self, name, key):
        self.hashes.get(name, {}).pop(str(key), None)


class TestTelephonyPhase1(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.ctx = app.app_context()
        self.ctx.push()
        db.create_all()
        _seed_default_users()
        _seed_default_telephony()

        if not Funcionarios.query.filter_by(matricula="OP1001").first():
            db.session.add(
                Funcionarios(
                    matricula="OP1001",
                    nome_completo="Ana Paula Costa",
                    status_atual="Ativo",
                    supervisor="Supervisor Teste",
                    coordenador="Coordenação Teste",
                    equipe="Equipe Teste",
                    celula="Atendimento N1",
                    canal="Voz WebRTC",
                    queue="atendimento_n1",
                )
            )
            db.session.commit()

        self.fake_redis = FakeRedis()
        self.emitted = []
        self.processor = AmiEventProcessor(
            redis_client=self.fake_redis,
            emit_fn=lambda name, payload: self.emitted.append((name, payload)),
            server_name="PABX_PRINCIPAL",
        )
        self.client = app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_ami_protocol_helpers(self):
        raw = "Event: QueueMemberPause\r\nQueue: atendimento_n1\r\nInterface: PJSIP/1001\r\nPaused: 1\r\nPausedReason: Lanche\r\n"
        pkt = parse_ami_packet(raw)
        self.assertEqual(pkt["Event"], "QueueMemberPause")
        self.assertEqual(pkt["PausedReason"], "Lanche")
        self.assertEqual(extract_ramal_from_interface("PJSIP/1001-0000000a"), "1001")

        action_bytes = format_ami_action("Ping", {"ActionID": "abc123"})
        self.assertEqual(action_bytes, b"Action: Ping\r\nActionID: abc123\r\n\r\n")

    def test_ami_lifecycle_login_pause_call_abandon_and_intraday(self):
        # 1. Registro SIP WebRTC
        self.processor.process_event({
            "Event": "ContactStatus",
            "AOR": "1001",
            "URI": "sip:1001@192.168.1.50:54321;transport=ws",
            "ContactStatus": "Reachable",
        })
        ramal_db = TelefoniaRamais.query.filter_by(ramal="1001").first()
        self.assertEqual(ramal_db.status_registro, "registered")
        self.assertEqual(ramal_db.ultimo_ip, "192.168.1.50")

        # 2. Operador entra na fila (login)
        self.processor.process_event({
            "Event": "QueueMemberAdded",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "Paused": "0",
        })
        login_row = HistoricoLogin.query.filter_by(matricula="OP1001", logout_at=None).first()
        self.assertIsNotNone(login_row)
        timeline_idle = HistoricoEstadosTimeline.query.filter_by(matricula="OP1001", fim_estado=None).first()
        self.assertEqual(timeline_idle.status_geral, "idle")

        # 3. Operador entra em pausa e retorna
        self.processor.process_event({
            "Event": "QueueMemberPause",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "Paused": "1",
            "PausedReason": "Descanso 1 NR17",
        })
        timeline_pause = HistoricoEstadosTimeline.query.filter_by(matricula="OP1001", fim_estado=None).first()
        self.assertEqual(timeline_pause.status_geral, "pause")
        self.assertEqual(timeline_pause.tipo_pausa, "Descanso 1 NR17")

        self.processor.process_event({
            "Event": "QueueMemberPause",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "Paused": "0",
        })
        timeline_idle_2 = HistoricoEstadosTimeline.query.filter_by(matricula="OP1001", fim_estado=None).first()
        self.assertEqual(timeline_idle_2.status_geral, "idle")

        # 4. Chamada entra, é atendida e finalizada
        self.processor.process_event({
            "Event": "QueueCallerJoin",
            "Queue": "atendimento_n1",
            "Uniqueid": "1734500001.1",
            "CallerIDNum": "11999998888",
            "CallerIDName": "Cliente Teste",
            "Position": "1",
            "Count": "1",
            "Channel": "PJSIP/trunk-0001",
        })
        self.processor.process_event({
            "Event": "AgentConnect",
            "Queue": "atendimento_n1",
            "Uniqueid": "1734500001.1",
            "Interface": "PJSIP/1001",
            "HoldTime": "12",
            "RingTime": "3",
        })
        call_talking = CallsReport.query.filter_by(uniqueid="1734500001.1").first()
        self.assertTrue(call_talking.assigned)
        self.assertEqual(call_talking.lastassignedto, "OP1001")

        self.processor.process_event({
            "Event": "AgentComplete",
            "Queue": "atendimento_n1",
            "Uniqueid": "1734500001.1",
            "Interface": "PJSIP/1001",
            "HoldTime": "12",
            "TalkTime": "145",
            "Reason": "caller",
        })
        call_done = CallsReport.query.filter_by(uniqueid="1734500001.1").first()
        self.assertTrue(call_done.queuecallercomplete)
        self.assertEqual(call_done.disposition, "ANSWERED")

        # 5. Chamada abandonada
        self.processor.process_event({
            "Event": "QueueCallerJoin",
            "Queue": "atendimento_n1",
            "Uniqueid": "1734500002.2",
            "CallerIDNum": "11988887777",
            "Position": "1",
            "Count": "1",
        })
        self.processor.process_event({
            "Event": "QueueCallerAbandon",
            "Queue": "atendimento_n1",
            "Uniqueid": "1734500002.2",
            "Position": "1",
            "OriginalPosition": "1",
            "HoldTime": "35",
        })
        call_aband = CallsReport.query.filter_by(uniqueid="1734500002.2").first()
        self.assertTrue(call_aband.queuecallerabandon)
        self.assertEqual(call_aband.queuecallerexitreason, "ABANDONED")

        # 6. Snapshot intraday
        saved_curves = self.processor.persist_intraday_snapshot()
        self.assertGreaterEqual(saved_curves, 1)
        curve_row = TelefoniaCurvasIntraday.query.filter_by(queue_codigo="atendimento_n1").first()
        self.assertEqual(curve_row.answered, 1)
        self.assertEqual(curve_row.abandoned, 1)
        self.assertEqual(curve_row.sumBillable, 145)
        self.assertEqual(curve_row.sumHoldTime, 47)

        # 7. Operador sai da fila (logout)
        self.processor.process_event({
            "Event": "QueueMemberRemoved",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
        })
        login_closed = HistoricoLogin.query.filter_by(matricula="OP1001").first()
        self.assertIsNotNone(login_closed.logout_at)

    def test_auth_and_station_routes(self):
        # /health público responde mesmo sem Bearer token
        resp_health = self.client.get("/health")
        self.assertEqual(resp_health.status_code, 200)
        self.assertTrue(resp_health.get_json()["database"]["ok"])

        # Login da operadora Ana Paula Costa (ramal 1001) e consulta da própria estação WebRTC
        resp_login = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_login.status_code, 200)
        token = resp_login.get_json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        resp_station = self.client.get("/api/telefonia/estacao", headers=headers)
        self.assertEqual(resp_station.status_code, 200)
        station = resp_station.get_json()
        self.assertEqual(station["ramal"], "1001")
        self.assertIn("wss_url", station)
        self.assertIn("ice_servers", station)

        # Filas e agentes preservam contratos WFM
        resp_filas = self.client.get("/api/telefonia/filas", headers=headers)
        self.assertEqual(resp_filas.status_code, 200)
        self.assertGreaterEqual(len(resp_filas.get_json()), 4)

        resp_ag = self.client.get("/api/colaboradores_detalhes_teste")
        self.assertEqual(resp_ag.status_code, 200)
        self.assertIn("rows", resp_ag.get_json())

    def test_operator_ami_control_and_wfm_contracts(self):
        # Gera eventos completos para popular contratos WFM
        self.processor.process_event({
            "Event": "QueueMemberAdded",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "Paused": "0",
        })
        self.processor.process_event({
            "Event": "QueueMemberPause",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "Paused": "1",
            "PausedReason": "Descanso 1 NR17",
        })
        self.processor.process_event({
            "Event": "QueueCallerJoin",
            "Queue": "atendimento_n1",
            "Uniqueid": "1734500003.3",
            "CallerIDNum": "11977776666",
            "Position": "1",
            "Count": "1",
        })
        # Simula que a chamada entrou na fila 48s antes do abandono
        from datetime import timedelta
        join_call = CallsReport.query.filter_by(uniqueid="1734500003.3").first()
        join_call.queuecallerjoinat = join_call.queuecallerjoinat - timedelta(seconds=48)
        db.session.commit()
        self.processor.process_event({
            "Event": "QueueCallerAbandon",
            "Queue": "atendimento_n1",
            "Uniqueid": "1734500003.3",
            "Position": "1",
            "OriginalPosition": "1",
            "HoldTime": "48",
        })
        self.processor.persist_intraday_snapshot()

        # Login da operadora Ana Paula Costa
        resp_login = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        token = resp_login.get_json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Valida curvas intraday e rotas de contratos WFM
        resp_curva = self.client.get("/api/telefonia/curvas/atendimento_n1", headers=headers)
        self.assertEqual(resp_curva.status_code, 200)
        self.assertEqual(len(resp_curva.get_json()), 1)

        resp_curva_legacy = self.client.get("/api/curva-historica-bd/atendimento_n1", headers=headers)
        self.assertEqual(resp_curva_legacy.status_code, 200)
        self.assertEqual(len(resp_curva_legacy.get_json()), 1)

        resp_hist_login = self.client.get("/api/historico-login", headers=headers)
        self.assertEqual(resp_hist_login.status_code, 200)
        self.assertGreaterEqual(resp_hist_login.get_json()["total"], 1)

        resp_timeline = self.client.get("/api/timeline/all", headers=headers)
        self.assertEqual(resp_timeline.status_code, 200)
        self.assertGreaterEqual(resp_timeline.get_json()["count"], 2)

        resp_aband = self.client.get("/api/reports-abandoned-day", headers=headers)
        self.assertEqual(resp_aband.status_code, 200)
        self.assertEqual(resp_aband.get_json()["count"], 1)
        self.assertEqual(resp_aband.get_json()["abandonos_mais_45s"], 1)

        # Valida rotas de controle AMI do operador com cliente AMI simulado
        fake_ami = MagicMock()
        fake_ami.__enter__.return_value = fake_ami
        fake_ami.__exit__.return_value = None
        fake_ami.queue_add.return_value = {"Response": "Success"}
        fake_ami.queue_pause.return_value = {"Response": "Success"}
        fake_ami.originate.return_value = {"Response": "Success"}
        fake_ami.queue_remove.return_value = {"Response": "Success"}

        with patch("routes.telefonia_routes.open_ami_client", return_value=fake_ami):
            # Operador NAO pode entrar/sair da fila sozinho
            self.assertEqual(self.client.post("/api/telefonia/operador/login", json={}, headers=headers).status_code, 403)
            self.assertEqual(self.client.post("/api/telefonia/operador/logout", json={}, headers=headers).status_code, 403)
            # Pausa exige confirmação da matrícula do operador para evitar acionamento acidental
            self.assertEqual(
                self.client.post("/api/telefonia/operador/pausa", json={"motivo": "Lanche"}, headers=headers).status_code,
                400,
            )
            self.assertEqual(
                self.client.post(
                    "/api/telefonia/operador/pausa",
                    json={"motivo": "Lanche", "matricula": "OP9999"},
                    headers=headers,
                ).status_code,
                403,
            )
            fake_ami.queue_pause.assert_not_called()
            # Operador pode pausar com matrícula correta (case-insensitive), retornar e discar
            self.assertEqual(
                self.client.post(
                    "/api/telefonia/operador/pausa",
                    json={"motivo": "Lanche", "matricula": "op1001"},
                    headers=headers,
                ).status_code,
                200,
            )
            self.assertEqual(self.client.post("/api/telefonia/operador/despausar", json={}, headers=headers).status_code, 200)
            self.assertEqual(self.client.post("/api/telefonia/operador/discar", json={"destino": "*43"}, headers=headers).status_code, 200)

        fake_ami.queue_pause.assert_any_call(interface="PJSIP/1001", paused=True, reason="Lanche", queue=None)
        fake_ami.originate.assert_called_once()

    def test_admin_pauses_queues_sync_and_supervisor_controls(self):
        import tempfile

        resp_admin = self.client.post(
            "/api/login",
            json={"login": "rafael.admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin.status_code, 200)
        resp_admin_legacy = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin_legacy.status_code, 200)
        admin_headers = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}

        resp_sup = self.client.post(
            "/api/login",
            json={"login": "supervisor", "senha": os.getenv("WFM_SUP_DEFAULT_PASSWORD", "sup123456")},
        )
        self.assertEqual(resp_sup.status_code, 200)
        sup_headers = {"Authorization": f"Bearer {resp_sup.get_json()['token']}"}

        # Admin: opcoes de usuarios, pausas seedadas + CRUD de pausa
        users_opts = self.client.get("/api/telefonia/usuarios-opcoes", headers=admin_headers)
        self.assertEqual(users_opts.status_code, 200)
        self.assertGreaterEqual(len(users_opts.get_json()), 4)

        pauses_list = self.client.get("/api/telefonia/pausas", headers=admin_headers)
        self.assertEqual(pauses_list.status_code, 200)
        self.assertGreaterEqual(len(pauses_list.get_json()), 6)

        created_pause = self.client.post(
            "/api/telefonia/pausas",
            json={"nome": "Café Rápido", "tempo_maximo_seg": 300, "produtiva": False},
            headers=admin_headers,
        )
        self.assertEqual(created_pause.status_code, 201)
        pause_id = created_pause.get_json()["id"]
        self.assertEqual(
            self.client.put(f"/api/telefonia/pausas/{pause_id}", json={"tempo_maximo_seg": 420}, headers=admin_headers).status_code,
            200,
        )

        # Admin: criar nova fila gera ramal 6005 e grava arquivos customizados do Asterisk
        fake_ami = MagicMock()
        fake_ami.__enter__.return_value = fake_ami
        fake_ami.__exit__.return_value = None
        fake_ami.command.return_value = {"Response": "Success"}
        fake_ami.queue_add.return_value = {"Response": "Success"}
        fake_ami.queue_remove.return_value = {"Response": "Success"}
        fake_ami.queue_pause.return_value = {"Response": "Success"}

        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(
            os.environ, {"ASTERISK_CUSTOM_DIR": tmp_dir}
        ), patch("services.telephony_service.open_ami_client", return_value=fake_ami), patch(
            "routes.telefonia_routes.open_ami_client", return_value=fake_ami
        ):
            created_fila = self.client.post(
                "/api/telefonia/filas",
                json={"codigo": "vip_atendimento", "nome_exibicao": "Atendimento VIP", "strategy": "rrmemory"},
                headers=admin_headers,
            )
            self.assertEqual(created_fila.status_code, 201)
            fila_json = created_fila.get_json()
            self.assertEqual(fila_json["ramal_acesso"], "6005")
            queues_conf = Path(tmp_dir, "queues_custom.conf").read_text(encoding="utf-8")
            ext_conf = Path(tmp_dir, "extensions_custom.conf").read_text(encoding="utf-8")
            self.assertIn("[vip_atendimento](queue-base)", queues_conf)
            self.assertIn("exten => 6005,1,", ext_conf)

            # Supervisor: vincula fila, coloca (apos WebRTC registrar) e remove operador da fila
            ana_ramal = TelefoniaRamais.query.filter_by(ramal="1001").first()
            ana_ramal.status_registro = "registered"
            db.session.commit()

            resp_team = self.client.get("/api/telefonia/supervisor/operadores", headers=sup_headers)
            self.assertEqual(resp_team.status_code, 200)
            self.assertGreaterEqual(len(resp_team.get_json()), 2)

            resp_assign = self.client.put(
                "/api/telefonia/supervisor/operadores/1001/queues",
                json={"queues": ["atendimento_n1", "vip_atendimento"], "aplicar_agora": True},
                headers=sup_headers,
            )
            self.assertEqual(resp_assign.status_code, 200)
            self.assertEqual(
                self.client.post("/api/telefonia/supervisor/operadores/1001/entrar-fila", json={}, headers=sup_headers).status_code,
                200,
            )
            self.assertEqual(
                self.client.post(
                    "/api/telefonia/supervisor/operadores/1001/pausa",
                    json={"motivo": "Café Rápido"},
                    headers=sup_headers,
                ).status_code,
                200,
            )
            self.assertEqual(
                self.client.post("/api/telefonia/supervisor/operadores/1001/sair-fila", json={}, headers=sup_headers).status_code,
                200,
            )

        # Supervisor nao consegue cadastrar fila ou pausa (restrito a admin/planejamento/dev)
        self.assertEqual(
            self.client.post("/api/telefonia/pausas", json={"nome": "Indevida"}, headers=sup_headers).status_code,
            403,
        )

    def test_operator_single_browser_and_logout_disconnects_queue(self):
        # 1. Operadora faz login no Navegador A
        resp_a = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_a.status_code, 200)
        token_a = resp_a.get_json()["token"]
        headers_a = {"Authorization": f"Bearer {token_a}"}

        # Simula operadora ativa em fila no Asterisk + timeline/login abertos
        self.processor.process_event({
            "Event": "QueueMemberAdded",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "Paused": "0",
        })
        self.assertTrue(self.client.get("/api/telefonia/estacao", headers=headers_a).status_code == 200)

        # 2. Mesmo usuario logando no Navegador B revoga sessao A automaticamente
        resp_b = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_b.status_code, 200)
        body_b = resp_b.get_json()
        self.assertEqual(body_b["sessoes_anteriores_encerradas"], 1)
        token_b = body_b["token"]
        headers_b = {"Authorization": f"Bearer {token_b}"}

        # Navegador A recebe 401 ao validar heartbeat; Navegador B segue ativo
        self.assertEqual(self.client.post("/api/session/heartbeat", json={}, headers=headers_a).status_code, 401)
        self.assertEqual(self.client.post("/api/session/heartbeat", json={}, headers=headers_b).status_code, 200)

        # 3. Logout no Navegador B remove operador das filas Asterisk e fecha timeline/login
        fake_ami = MagicMock()
        fake_ami.__enter__.return_value = fake_ami
        fake_ami.__exit__.return_value = None
        fake_ami.queue_remove.return_value = {"Response": "Success"}

        with patch("services.telephony_service.open_ami_client", return_value=fake_ami):
            resp_logout = self.client.post("/api/logout", json={"motivo": "logout"}, headers=headers_b)
            self.assertEqual(resp_logout.status_code, 200)

        self.assertGreaterEqual(fake_ami.queue_remove.call_count, 1)
        ramal_db = TelefoniaRamais.query.filter_by(ramal="1001").first()
        self.assertEqual(ramal_db.status_registro, "offline")
        self.assertIsNone(HistoricoLogin.query.filter_by(matricula="OP1001", logout_at=None).first())
        self.assertIsNone(HistoricoEstadosTimeline.query.filter_by(matricula="OP1001", fim_estado=None).first())

    def test_unified_binding_users_rh_extensions_and_categories(self):
        import tempfile

        resp_admin = self.client.post(
            "/api/login",
            json={"login": "rafael.admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin.status_code, 200)
        admin_headers = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}

        fake_ami = MagicMock()
        fake_ami.__enter__.return_value = fake_ami
        fake_ami.__exit__.return_value = None
        fake_ami.command.return_value = {"Response": "Success"}

        with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(
            os.environ, {"ASTERISK_CUSTOM_DIR": tmp_dir}
        ), patch("services.telephony_service.open_ami_client", return_value=fake_ami):
            # Admin cria novo Agent (operador) com auto-cadastro no RH e ramal 1050
            resp_create = self.client.post(
                "/api/usuarios",
                json={
                    "nome": "Fernanda Alves Pereira",
                    "login": "fernanda.pereira",
                    "senha": "op123456",
                    "perfil": "operador",
                    "matricula": "OP1050",
                    "ramal": "1050",
                    "queues": ["atendimento_n1"],
                    "supervisor": "Mariana Ribeiro",
                    "celula": "Atendimento N1",
                    "canal": "Receptivo",
                    "horario_entrada": "08:00",
                    "horario_saida": "14:20",
                    "carga_horaria": "06:20",
                    "primeiro_login": False,
                    "force_reset": False,
                    "criar_no_rh": True,
                },
                headers=admin_headers,
            )
            self.assertEqual(resp_create.status_code, 201)
            created_json = resp_create.get_json()
            self.assertEqual(created_json["ramal"], "1050")
            self.assertTrue(created_json["rh_criado"])

            # Verifica se aparece no RH com matricula, ramal, canal e horario
            resp_rh = self.client.get("/api/funcionarios/OP1050", headers=admin_headers)
            self.assertEqual(resp_rh.status_code, 200)
            rh_data = resp_rh.get_json()
            self.assertEqual(rh_data["ramal"], "1050")
            self.assertEqual(rh_data["canal"], "Receptivo")
            self.assertEqual(rh_data["cargo"], "Operador de Atendimento")

            # Verifica listagem /api/usuarios com categorias (agents, supervisores, staff) e backfill automatico para usuarios existentes
            resp_users = self.client.get("/api/usuarios", headers=admin_headers)
            self.assertEqual(resp_users.status_code, 200)
            users_list = resp_users.get_json()
            cats = {u["login"]: u["categoria_perfil"] for u in users_list}
            self.assertEqual(cats.get("fernanda.pereira"), "agents")
            self.assertEqual(cats.get("supervisor"), "supervisores")
            self.assertEqual(cats.get("camila.planejamento"), "staff")
            fernanda_user = next(u for u in users_list if u["login"] == "fernanda.pereira")
            sup_seeded = next(u for u in users_list if u["login"] == "supervisor")
            self.assertEqual(fernanda_user["ramal"], "1050")
            self.assertTrue(sup_seeded["ramal"])
            self.assertFalse(sup_seeded["allow_internal_calls"])
            self.assertTrue(fernanda_user["funcionario_vinculado"])

            # Funcionario criado via RH com ramal 1051 cria automaticamente TelefoniaRamais 1051
            resp_func = self.client.post(
                "/api/funcionarios",
                json={
                    "matricula": "OP1051",
                    "nome_completo": "Gustavo Nunes",
                    "cargo": "Operador de Atendimento",
                    "supervisor": "Mariana Ribeiro",
                    "celula": "Suporte Técnico N2",
                    "canal": "Receptivo",
                    "ramal": "1051",
                    "queue": "suporte_n2",
                    "horario_entrada": "10:00",
                    "horario_saida": "16:20",
                    "carga_horaria": "06:20",
                },
                headers=admin_headers,
            )
            self.assertEqual(resp_func.status_code, 201)
            ramal_1051 = TelefoniaRamais.query.filter_by(ramal="1051").first()
            self.assertIsNotNone(ramal_1051)
            self.assertEqual(ramal_1051.matricula, "OP1051")
            self.assertEqual(ramal_1051.queues, "suporte_n2")

            # Regressao: atualizar nome no RH enviando id_usuario_editor string (ex: ADM001) nao pode falhar no log INTEGER
            resp_rename = self.client.put(
                "/api/funcionarios/OP1001",
                json={
                    "nome_completo": "Ana Paula Costa Silva",
                    "nome_usuario_editor": "Rafael Monteiro",
                    "id_usuario_editor": "ADM001",
                },
                headers=admin_headers,
            )
            self.assertEqual(resp_rename.status_code, 200)
            ana_user = Usuarios.query.filter_by(login="ana.costa").first()
            ana_ramal = TelefoniaRamais.query.filter_by(ramal="1001").first()
            self.assertEqual(ana_user.nome, "Ana Paula Costa Silva")
            self.assertEqual(ana_ramal.display_name, "Ana Paula Costa Silva")

    def test_pause_elapsed_and_redis_optimistic_sync(self):
        import json
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from services import telephony_service as ts

        fake_redis = FakeRedis()
        with app.app_context():
            processor = AmiEventProcessor(redis_client=fake_redis, server_name="PABX_TEST")
            # Warm cache in memory with idle state
            processor.process_event({
                "Event": "QueueMemberAdded",
                "Queue": "atendimento_n1",
                "Interface": "PJSIP/1001",
                "Paused": "0",
            })

            # API sets optimistic pause 45s ago in Redis directly
            pause_dt = (datetime.now(ZoneInfo("America/Sao_Paulo")) - timedelta(seconds=45)).replace(microsecond=0)
            pause_iso = pause_dt.isoformat()
            cached = json.loads(fake_redis.hget("wfm:telephony:agents", "1001"))
            cached["globalStatus"] = "pause"
            cached["pauseType"] = "NR-17 (10 min)"
            cached["lastPauseAt"] = pause_iso
            fake_redis.hset("wfm:telephony:agents", "1001", json.dumps(cached))

            # AMI worker must read Redis first so it preserves lastPauseAt instead of overwriting from memory cache
            processor.process_event({
                "Event": "QueueMemberPause",
                "Queue": "atendimento_n1",
                "Interface": "PJSIP/1001",
                "Paused": "1",
                "PausedReason": "NR-17 (10 min)",
            })
            after_ami = json.loads(fake_redis.hget("wfm:telephony:agents", "1001"))
            self.assertEqual(after_ami["lastPauseAt"], pause_iso)
            self.assertIn("serverNow", after_ami)

            with patch("services.telephony_service.get_redis_client", return_value=fake_redis):
                summary = ts.get_team_extensions_summary()
                op_1001 = next(r for r in summary if r["ramal"] == "1001")
                self.assertEqual(op_1001["lastPauseAt"], pause_iso)
                self.assertIn("serverNow", op_1001)
                self.assertGreaterEqual(op_1001["pauseElapsedSeconds"], 44)
                self.assertLessEqual(op_1001["pauseElapsedSeconds"], 48)

                live_payload = ts.get_live_agents_payload()
                self.assertIn("serverNow", live_payload)
                self.assertIn("-03:00", live_payload["serverNow"])

    def test_pause_rejected_when_offline_or_ami_fails_no_ghost_banheiro(self):
        import json
        from services import telephony_service as ts

        resp_op = self.client.post(
            "/api/login",
            json={"login": "carla.souza", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_op.status_code, 200)
        op_headers = {"Authorization": f"Bearer {resp_op.get_json()['token']}"}

        resp_sup = self.client.post(
            "/api/login",
            json={"login": "supervisor", "senha": os.getenv("WFM_SUP_DEFAULT_PASSWORD", "sup123456")},
        )
        self.assertEqual(resp_sup.status_code, 200)
        sup_headers = {"Authorization": f"Bearer {resp_sup.get_json()['token']}"}

        # Carla offline / sem fila no Redis: tentativa de pausar deve falhar (409) e NUNCA gravar Banheiro
        self.fake_redis.hset(
            ts.REDIS_KEY_AGENTS,
            "1003",
            json.dumps({"ramal": "1003", "online": False, "globalStatus": "offline", "activeQueues": []}),
        )
        with patch("services.telephony_service.get_redis_client", return_value=self.fake_redis):
            with patch("routes.telefonia_routes.open_ami_client") as mock_ami:
                r1 = self.client.post(
                    "/api/telefonia/operador/pausa",
                    json={"motivo": "Banheiro", "matricula": "OP1003"},
                    headers=op_headers,
                )
                r2 = self.client.post(
                    "/api/telefonia/supervisor/operadores/1003/pausa",
                    json={"motivo": "Banheiro"},
                    headers=sup_headers,
                )
                self.assertEqual(r1.status_code, 409)
                self.assertEqual(r2.status_code, 409)
                mock_ami.assert_not_called()

            saved = json.loads(self.fake_redis.hget(ts.REDIS_KEY_AGENTS, "1003"))
            self.assertFalse(saved["online"])
            self.assertEqual(saved["globalStatus"], "offline")
            self.assertIsNone(saved.get("pauseType"))

        # Mesmo com Redis frio, se AMI retornar Error (Interface not found), não grava Banheiro no Redis
        cold_redis = FakeRedis()
        fake_ami = MagicMock()
        fake_ami.__enter__.return_value = fake_ami
        fake_ami.__exit__.return_value = None
        fake_ami.queue_pause.return_value = {"Response": "Error", "Message": "Interface not found"}
        with patch("services.telephony_service.get_redis_client", return_value=cold_redis):
            with patch("routes.telefonia_routes.open_ami_client", return_value=fake_ami):
                r3 = self.client.post(
                    "/api/telefonia/operador/pausa",
                    json={"motivo": "Banheiro", "matricula": "OP1003"},
                    headers=op_headers,
                )
                self.assertEqual(r3.status_code, 409)
        self.assertIsNone(cold_redis.hget(ts.REDIS_KEY_AGENTS, "1003"))

    def test_pause_preserved_when_receiving_call_and_ghost_reconciled(self):
        import json

        fake_redis = FakeRedis()
        removed_calls = []

        def fake_disconnect(ramal, queues):
            removed_calls.append((ramal, list(queues)))

        with app.app_context():
            processor = AmiEventProcessor(
                redis_client=fake_redis,
                server_name="PABX_TEST",
                disconnect_stale_cb=fake_disconnect,
            )
            # 1. Ramal 1001 entra em fila e ativa pausa Banheiro
            processor.process_event({
                "Event": "QueueMemberAdded",
                "Queue": "atendimento_n1",
                "Interface": "PJSIP/1001",
                "Paused": "0",
            })
            processor.process_event({
                "Event": "QueueMemberPause",
                "Queue": "atendimento_n1",
                "Interface": "PJSIP/1001",
                "Paused": "1",
                "PausedReason": "Banheiro",
            })
            started_pause_at = json.loads(fake_redis.hget("wfm:telephony:agents", "1001"))["lastPauseAt"]

            # 2. Recebe ligação direta enquanto está pausado: tocando mantém pausa, falando suspende e ao terminar restaura Banheiro
            processor.process_event({
                "Event": "QueueMemberStatus",
                "Queue": "atendimento_n1",
                "Interface": "PJSIP/1001",
                "Status": "6",  # RINGING
                "Paused": "1",
                "PausedReason": "Banheiro",
            })
            while_ringing = json.loads(fake_redis.hget("wfm:telephony:agents", "1001"))
            self.assertEqual(while_ringing["globalStatus"], "pause")
            self.assertEqual(while_ringing["pauseType"], "Banheiro")

            processor.process_event({
                "Event": "QueueMemberStatus",
                "Queue": "atendimento_n1",
                "Interface": "PJSIP/1001",
                "Status": "2",  # INUSE / falando
                "Paused": "1",
                "PausedReason": "Banheiro",
            })
            while_busy = json.loads(fake_redis.hget("wfm:telephony:agents", "1001"))
            self.assertEqual(while_busy["globalStatus"], "busy")
            self.assertTrue(while_busy["pausedInQueue"])

            processor.process_event({
                "Event": "QueueMemberStatus",
                "Queue": "atendimento_n1",
                "Interface": "PJSIP/1001",
                "Status": "1",  # NOT_INUSE após encerrar
                "Paused": "1",
                "PausedReason": "Banheiro",
            })
            restored = json.loads(fake_redis.hget("wfm:telephony:agents", "1001"))
            self.assertEqual(restored["globalStatus"], "pause")
            self.assertEqual(restored["pauseType"], "Banheiro")
            self.assertEqual(restored["lastPauseAt"], started_pause_at)

            # 3. Carla (1003) órfã em Redis ou UNAVAILABLE sem sessão web ativa deve ser desconectada no QueueStatusComplete
            fake_redis.hset(
                "wfm:telephony:agents",
                "1003",
                json.dumps({
                    "ramal": "1003",
                    "online": True,
                    "globalStatus": "pause",
                    "pauseType": "Banheiro",
                    "activeQueues": ["atendimento_n1"],
                }),
            )
            processor.process_event({"Event": "QueueParams", "Queue": "atendimento_n1", "Calls": "0"})
            processor.process_event({
                "Event": "QueueMember",
                "Queue": "atendimento_n1",
                "Location": "PJSIP/1001",
                "Status": "1",
                "Paused": "1",
                "PausedReason": "Banheiro",
            })
            processor.process_event({
                "Event": "QueueMember",
                "Queue": "atendimento_n1",
                "Location": "PJSIP/1003",
                "Status": "5",  # UNAVAILABLE e sem SessaoUsuario ativa
                "Paused": "1",
                "PausedReason": "Banheiro",
            })
            processor.process_event({"Event": "QueueStatusComplete"})

            carla_after = json.loads(fake_redis.hget("wfm:telephony:agents", "1003"))
            self.assertFalse(carla_after["online"])

            # 4. Chamada fantasma 'waiting' presa no Redis deve ser limpa quando QueueParams traz Calls=0
            processor._save_active_call(
                "1734999999.1",
                {"uniqueid": "1734999999.1", "queue": "atendimento_n1", "status": "waiting"},
            )
            q_before = processor._get_queue_state("atendimento_n1")
            q_before["waiting"] = 1
            processor._save_queue_redis("atendimento_n1", q_before)

            processor.process_event({"Event": "QueueParams", "Queue": "atendimento_n1", "Calls": "0"})
            processor.process_event({"Event": "QueueStatusComplete"})
            q_after = json.loads(fake_redis.hget("wfm:telephony:queues", "atendimento_n1"))
            self.assertEqual(q_after["waiting"], 0)
            self.assertIsNone(fake_redis.hget("wfm:telephony:calls:active", "1734999999.1"))
            self.assertEqual(carla_after["globalStatus"], "offline")
            self.assertIsNone(carla_after.get("pauseType"))
            self.assertIn(("1003", ["atendimento_n1"]), removed_calls)

    def test_staff_internal_extension_and_internal_calls_report(self):
        with app.app_context():
            resp_adm = self.client.post(
                "/api/login",
                json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
            )
            admin_headers = {"Authorization": f"Bearer {resp_adm.get_json()['token']}"}

            # 1. Cadastra supervisor/staff com ramal WebRTC interno automatico sem entrar em filas
            with patch("services.telephony_service.open_ami_client"):
                resp_sup = self.client.post(
                    "/api/usuarios",
                    json={
                        "matricula": "SUP002",
                        "nome": "Henrique Bastos",
                        "login": "henrique.sup",
                        "senha": "sup123456",
                        "perfil": "supervisor",
                        "ramal": "auto",
                        "queues": [],
                        "celula": "Supervisão N1",
                        "canal": "Gestão",
                        "criar_no_rh": True,
                    },
                    headers=admin_headers,
                )
            self.assertEqual(resp_sup.status_code, 201)
            sup_json = resp_sup.get_json()
            sup_ramal = sup_json["ramal"]
            self.assertTrue(sup_ramal)
            ramal_obj = TelefoniaRamais.query.filter_by(ramal=sup_ramal).first()
            self.assertIsNotNone(ramal_obj)
            self.assertEqual(ramal_obj.queues or "", "")

            # Nao polui painel WFM /api/telefonia/agentes enquanto estiver sem fila,
            # mas retorna estacao para usar WebRTC interno e aparece em /telefonia/supervisor/operadores como supervisores
            ag_resp = self.client.get("/api/telefonia/agentes", headers=admin_headers)
            self.assertEqual(ag_resp.status_code, 200)
            ag_ramais = {row.get("ramal") for row in ag_resp.get_json().get("rows", [])}
            self.assertNotIn(sup_ramal, ag_ramais)

            team_resp = self.client.get("/api/telefonia/supervisor/operadores", headers=admin_headers)
            self.assertEqual(team_resp.status_code, 200)
            sup_item = next(item for item in team_resp.get_json() if item["ramal"] == sup_ramal)
            self.assertEqual(sup_item["categoria_perfil"], "supervisores")

            # Supervisor consegue buscar /api/telefonia/estacao para registrar SIP WebRTC interno
            resp_sup_login = self.client.post(
                "/api/login",
                json={"login": "henrique.sup", "senha": "sup123456"},
            )
            sup_headers = {"Authorization": f"Bearer {resp_sup_login.get_json()['token']}"}
            station_resp = self.client.get("/api/telefonia/estacao", headers=sup_headers)
            self.assertEqual(station_resp.status_code, 200)
            self.assertEqual(station_resp.get_json()["ramal"], sup_ramal)

            # 2. Simula ligacao interna direta (ramal sup -> 1001) e ligacao de fila, validando calls_report
            self.processor.process_event({
                "Event": "DialBegin",
                "Context": "from-internal",
                "Channel": f"PJSIP/{sup_ramal}-00000021",
                "DestChannel": "PJSIP/1001-00000022",
                "Uniqueid": "1734600001.1",
                "Linkedid": "1734600001.1",
                "DestUniqueid": "1734600001.2",
                "CallerIDNum": sup_ramal,
                "CallerIDName": "Henrique Bastos",
                "DestCallerIDNum": "1001",
                "Exten": "1001",
            })
            self.processor.process_event({
                "Event": "DialEnd",
                "Uniqueid": "1734600001.1",
                "Linkedid": "1734600001.1",
                "DialStatus": "ANSWER",
            })
            from datetime import timedelta
            int_row = CallsReport.query.filter_by(uniqueid="1734600001.1").first()
            int_row.queuecallerleaveat = int_row.queuecallerleaveat - timedelta(seconds=12)
            db.session.commit()
            self.processor.process_event({
                "Event": "Hangup",
                "Uniqueid": "1734600001.2",
                "Linkedid": "1734600001.1",
            })

            # Second internal call (nao atendida)
            self.processor.process_event({
                "Event": "DialBegin",
                "Context": "from-internal",
                "Channel": f"PJSIP/{sup_ramal}-00000023",
                "DestChannel": "PJSIP/1002-00000024",
                "Uniqueid": "1734600002.1",
                "Linkedid": "1734600002.1",
                "CallerIDNum": sup_ramal,
                "DestCallerIDNum": "1002",
                "Exten": "1002",
            })
            self.processor.process_event({
                "Event": "DialEnd",
                "Uniqueid": "1734600002.1",
                "Linkedid": "1734600002.1",
                "DialStatus": "NOANSWER",
            })

            rep_internal = self.client.get("/api/calls_report?type=internal", headers=admin_headers)
            self.assertEqual(rep_internal.status_code, 200)
            rep_data = rep_internal.get_json()
            self.assertEqual(rep_data["total_registros"], 2)
            # Chamadas internas nao devem contaminar agregados de fila (queuecallerjoinat == None)
            self.assertEqual(rep_data["assigned"]["true"], 0)
            by_uid = {item["uniqueid"]: item for item in rep_data["data"]}
            self.assertEqual(by_uid["1734600001.1"]["status_calculado"], "Atendida")
            self.assertEqual(by_uid["1734600001.1"]["connectedlinenum"], "1001")
            self.assertGreaterEqual(by_uid["1734600001.1"]["duracao_falada_segundos"], 12)
            self.assertEqual(by_uid["1734600002.1"]["status_calculado"], "Não Atendida")
            self.assertEqual(by_uid["1734600002.1"]["disposition"], "NO ANSWER")

    def test_auto_extension_and_admin_only_internal_call_permission(self):
        import tempfile

        with app.app_context():
            resp_adm = self.client.post(
                "/api/login",
                json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
            )
            admin_headers = {"Authorization": f"Bearer {resp_adm.get_json()['token']}"}

            resp_plan = self.client.post(
                "/api/login",
                json={"login": "camila.planejamento", "senha": os.getenv("WFM_PLAN_DEFAULT_PASSWORD", "plan123456")},
            )
            plan_headers = {"Authorization": f"Bearer {resp_plan.get_json()['token']}"}

            fake_ami = MagicMock()
            fake_ami.__enter__.return_value = fake_ami
            fake_ami.__exit__.return_value = None
            fake_ami.command.return_value = {"Response": "Success"}
            fake_ami.originate.return_value = {"Response": "Success"}

            with tempfile.TemporaryDirectory() as tmp_dir, patch.dict(
                os.environ, {"ASTERISK_CUSTOM_DIR": tmp_dir}
            ), patch("services.telephony_service.open_ami_client", return_value=fake_ami), patch(
                "routes.telefonia_routes.open_ami_client", return_value=fake_ami
            ):
                # 1. Planejamento tenta criar usuario ja liberando ligacao interna -> 403
                resp_forbid = self.client.post(
                    "/api/usuarios",
                    json={
                        "nome": "Usuario Tentativa",
                        "login": "tentativa.user",
                        "senha": "op123456",
                        "perfil": "supervisor",
                        "allow_internal_calls": True,
                    },
                    headers=plan_headers,
                )
                self.assertEqual(resp_forbid.status_code, 403)

                # 2. Planejamento cria usuario SEM informar ramal -> sistema gera ramal automatico e bloqueia ligacoes internas
                resp_auto = self.client.post(
                    "/api/usuarios",
                    json={
                        "matricula": "SUP003",
                        "nome": "Lucas Vieira",
                        "login": "lucas.sup",
                        "senha": "sup123456",
                        "perfil": "supervisor",
                    },
                    headers=plan_headers,
                )
                self.assertEqual(resp_auto.status_code, 201)
                auto_json = resp_auto.get_json()
                auto_ramal = auto_json["ramal"]
                self.assertTrue(auto_ramal)
                ramal_obj = TelefoniaRamais.query.filter_by(ramal=auto_ramal).first()
                self.assertIsNotNone(ramal_obj)
                self.assertFalse(ramal_obj.allow_internal_calls)

                # 3. RH tambem preenche ramal automaticamente quando omitido na criacao
                resp_rh = self.client.post(
                    "/api/funcionarios",
                    json={
                        "matricula": "OP1009",
                        "nome_completo": "Beatriz Rocha",
                        "cargo": "Operador de Atendimento",
                    },
                    headers=plan_headers,
                )
                self.assertEqual(resp_rh.status_code, 201)
                rh_ramal = resp_rh.get_json().get("ramal")
                self.assertTrue(rh_ramal)
                self.assertNotEqual(rh_ramal, auto_ramal)

                # 4. PJSIP custom gerado com context=from-internal-restricted enquanto bloqueado
                pjsip_conf = Path(tmp_dir, "pjsip_custom.conf").read_text(encoding="utf-8")
                self.assertIn(f"[{auto_ramal}](webrtc-endpoint)", pjsip_conf)
                self.assertIn("context=from-internal-restricted", pjsip_conf)

                # 5. Usuario sem permissao nao consegue discar para ramal interno (1001 -> 403), mas consegue *43
                resp_lucas = self.client.post("/api/login", json={"login": "lucas.sup", "senha": "sup123456"})
                lucas_headers = {"Authorization": f"Bearer {resp_lucas.get_json()['token']}"}
                self.assertEqual(
                    self.client.post("/api/telefonia/operador/discar", json={"destino": "1001"}, headers=lucas_headers).status_code,
                    403,
                )
                self.assertEqual(
                    self.client.post("/api/telefonia/operador/discar", json={"destino": "*43"}, headers=lucas_headers).status_code,
                    200,
                )

                # 6. Planejamento nao pode chamar rota do Admin /ligacao-interna (403)
                self.assertEqual(
                    self.client.put(
                        f"/api/telefonia/ramais/{ramal_obj.id}/ligacao-interna",
                        json={"allow_internal_calls": True},
                        headers=plan_headers,
                    ).status_code,
                    403,
                )

                # 7. Admin libera ligacao interna -> PJSIP muda para from-internal e discagem para 1001 passa (200)
                resp_grant = self.client.put(
                    f"/api/telefonia/ramais/{ramal_obj.id}/ligacao-interna",
                    json={"allow_internal_calls": True},
                    headers=admin_headers,
                )
                self.assertEqual(resp_grant.status_code, 200)
                self.assertTrue(resp_grant.get_json()["allow_internal_calls"])

                pjsip_conf_after = Path(tmp_dir, "pjsip_custom.conf").read_text(encoding="utf-8")
                self.assertIn("context=from-internal\n", pjsip_conf_after)
                self.assertEqual(
                    self.client.post("/api/telefonia/operador/discar", json={"destino": "1001"}, headers=lucas_headers).status_code,
                    200,
                )

    def test_call_recordings_access_control_and_mixmonitor_config(self):
        import tempfile

        with app.app_context():
            # Cria ligacao interna concluida no banco
            self.processor.process_event({
                "Event": "DialBegin",
                "Context": "from-internal",
                "Channel": "PJSIP/1001-00000031",
                "DestChannel": "PJSIP/1002-00000032",
                "Uniqueid": "1734700099.1",
                "Linkedid": "1734700099.1",
                "CallerIDNum": "1001",
                "CallerIDName": "Ana Paula Costa",
                "DestCallerIDNum": "1002",
                "Exten": "1002",
            })
            self.processor.process_event({
                "Event": "DialEnd",
                "Uniqueid": "1734700099.1",
                "Linkedid": "1734700099.1",
                "DialStatus": "ANSWER",
            })
            self.processor.process_event({
                "Event": "Hangup",
                "Uniqueid": "1734700099.1",
                "Linkedid": "1734700099.1",
            })

            resp_op = self.client.post(
                "/api/login",
                json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
            )
            op_headers = {"Authorization": f"Bearer {resp_op.get_json()['token']}"}

            resp_sup = self.client.post(
                "/api/login",
                json={"login": "supervisor", "senha": os.getenv("WFM_SUP_DEFAULT_PASSWORD", "sup123456")},
            )
            sup_headers = {"Authorization": f"Bearer {resp_sup.get_json()['token']}"}

            with tempfile.TemporaryDirectory() as rec_dir, patch.dict(
                os.environ, {"ASTERISK_RECORDINGS_DIR": rec_dir}
            ):
                wav_path = Path(rec_dir, "1734700099.1.wav")
                wav_bytes = (
                    b"RIFF\xa4\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00"
                    + b"\x40\x1f\x00\x00\x80\x3e\x00\x00\x02\x00\x10\x00data\x80\x00\x00\x00"
                    + (b"\x01\x00" * 64)
                )
                wav_path.write_bytes(wav_bytes)

                # Arquivo WAV apenas com cabecalho vazio (44 bytes de MixMonitor ,b sem atendimento) nao deve aparecer como gravacao tocavel
                empty_hdr_path = Path(rec_dir, "1734700099.empty.wav")
                empty_hdr_path.write_bytes(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x40\x1f\x00\x00\x80\x3e\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00")
                from routes.calls_routes import _find_recording_file
                self.assertIsNone(_find_recording_file("1734700099.empty"))

                # Operador NAO enxerga URL/existencia de gravacao nem pode baixar audio (403)
                rep_op = self.client.get("/api/calls_report?type=internal", headers=op_headers)
                self.assertEqual(rep_op.status_code, 200)
                op_json = rep_op.get_json()
                self.assertFalse(op_json["pode_ouvir_gravacao"])
                self.assertFalse(op_json["data"][0]["has_recording"])
                self.assertIsNone(op_json["data"][0]["recording_url"])

                self.assertEqual(
                    self.client.get("/api/calls_report/1734700099.1/recording", headers=op_headers).status_code,
                    403,
                )

                # Supervisor+ enxerga gravacao, filtra por busca e faz streaming/download (200)
                rep_sup = self.client.get("/api/calls_report?busca=1734700099", headers=sup_headers)
                self.assertEqual(rep_sup.status_code, 200)
                sup_json = rep_sup.get_json()
                self.assertTrue(sup_json["pode_ouvir_gravacao"])
                self.assertEqual(sup_json["total_registros"], 1)
                self.assertTrue(sup_json["data"][0]["has_recording"])
                self.assertEqual(sup_json["data"][0]["recording_url"], "/api/calls_report/1734700099.1/recording")

                with self.client.get("/api/calls_report/1734700099.1/recording", headers=sup_headers) as audio_resp:
                    self.assertEqual(audio_resp.status_code, 200)
                    self.assertIn("audio/wav", audio_resp.content_type)
                    self.assertEqual(audio_resp.data, wav_bytes)

                # Path traversal bloqueado (400 no validador ou 404 no roteador)
                self.assertEqual(
                    self.client.get("/api/calls_report/..invalid/recording", headers=sup_headers).status_code,
                    400,
                )
                self.assertIn(
                    self.client.get("/api/calls_report/..%2Fetc%2Fpasswd/recording", headers=sup_headers).status_code,
                    (400, 404),
                )

    def test_ura_audio_listing_upload_preview_and_restore(self):
        import io
        import tempfile
        import wave

        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin.status_code, 200)
        admin_headers = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}

        resp_op = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_op.status_code, 200)
        op_headers = {"Authorization": f"Bearer {resp_op.get_json()['token']}"}

        # Cria WAV PCM mono 8kHz valido em memoria para upload de teste
        wav_buf = io.BytesIO()
        with wave.open(wav_buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 4000)  # 0.5 segundo de silencio
        custom_wav_bytes = wav_buf.getvalue()

        with tempfile.TemporaryDirectory() as custom_dir, patch.dict(
            os.environ, {"ASTERISK_CUSTOM_DIR": custom_dir}
        ):
            # Operador nao pode gerenciar nem baixar endpoints administrativos da URA
            self.assertEqual(self.client.get("/api/telefonia/ura", headers=op_headers).status_code, 403)
            self.assertEqual(
                self.client.post("/api/telefonia/ura/audio/principal/restaurar", headers=op_headers).status_code,
                403,
            )

            # Admin visualiza os 3 slots padrao (principal, invalida, moh)
            list_resp = self.client.get("/api/telefonia/ura", headers=admin_headers)
            self.assertEqual(list_resp.status_code, 200)
            slots = list_resp.get_json()
            self.assertEqual([item["slot"] for item in slots], ["principal", "invalida", "moh"])
            principal = slots[0]
            self.assertTrue(principal["exists"])
            self.assertFalse(principal["is_custom"])
            self.assertEqual(principal["source"], "default")
            self.assertEqual(principal["sample_rate"], 8000)
            self.assertEqual(principal["channels"], 1)
            self.assertGreater(principal["duration_seconds"], 1.0)

            # Preview streaming WAV padrao
            with self.client.get("/api/telefonia/ura/audio/principal", headers=admin_headers) as wav_resp:
                self.assertEqual(wav_resp.status_code, 200)
                self.assertIn("audio/wav", wav_resp.content_type)
                self.assertTrue(wav_resp.data.startswith(b"RIFF"))

            # Arquivo invalido retorna 400
            bad_resp = self.client.post(
                "/api/telefonia/ura/audio/principal",
                headers=admin_headers,
                data={"file": (io.BytesIO(b"not-a-wav"), "invalido.mp3")},
                content_type="multipart/form-data",
            )
            self.assertEqual(bad_resp.status_code, 400)

            # Upload de WAV PCM Mono 8kHz personalizado atualiza status para custom
            ok_resp = self.client.post(
                "/api/telefonia/ura/audio/principal",
                headers=admin_headers,
                data={"file": (io.BytesIO(custom_wav_bytes), "saudacao.wav")},
                content_type="multipart/form-data",
            )
            self.assertEqual(ok_resp.status_code, 200)
            ok_audio = ok_resp.get_json()["audio"]
            self.assertTrue(ok_audio["is_custom"])
            self.assertEqual(ok_audio["source"], "custom")
            self.assertEqual(ok_audio["duration_seconds"], 0.5)

            with self.client.get("/api/telefonia/ura/audio/principal", headers=admin_headers) as custom_stream:
                self.assertEqual(custom_stream.status_code, 200)
                self.assertEqual(custom_stream.data, custom_wav_bytes)

            # Restauracao volta imediatamente para a voz padrao PT-BR (sem depender de internet em testes)
            with patch(
                "services.tts_service.synthesize_speech_wav",
                side_effect=RuntimeError("offline_test_fallback"),
            ):
                rest_resp = self.client.post(
                    "/api/telefonia/ura/audio/principal/restaurar",
                    headers=admin_headers,
                )
            self.assertEqual(rest_resp.status_code, 200)
            restored = rest_resp.get_json()["audio"]
            self.assertFalse(restored["is_custom"])
            self.assertEqual(restored["source"], "default")
            self.assertGreater(restored["duration_seconds"], 1.0)

    def test_ura_dynamic_queues_dialplan_and_tts_sync(self):
        import io
        import tempfile
        import wave

        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin.status_code, 200)
        admin_headers = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}

        resp_op = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_op.status_code, 200)
        op_headers = {"Authorization": f"Bearer {resp_op.get_json()['token']}"}

        # Prepara WAV sintetico minimo para mock do TTS neural
        wav_buf = io.BytesIO()
        with wave.open(wav_buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            w.writeframes(b"\x00\x00" * 8000)
        sample_wav = wav_buf.getvalue()

        def fake_tts(text, target_wav, **_kwargs):
            Path(target_wav).parent.mkdir(parents=True, exist_ok=True)
            Path(target_wav).write_bytes(sample_wav)
            return Path(target_wav)

        with tempfile.TemporaryDirectory() as custom_dir, patch.dict(
            os.environ, {"ASTERISK_CUSTOM_DIR": custom_dir}
        ), patch("services.tts_service.synthesize_speech_wav", side_effect=fake_tts) as mock_tts:
            # Adiciona fila omnichannel de WhatsApp (nao deve entrar na URA de voz) e fila de voz Financeiro
            r_wa = self.client.post(
                "/api/telefonia/filas",
                headers=admin_headers,
                json={"nome_exibicao": "WhatsApp Geral", "codigo": "whatsapp_geral", "canal": "whatsapp"},
            )
            self.assertEqual(r_wa.status_code, 201)

            r_fin = self.client.post(
                "/api/telefonia/filas",
                headers=admin_headers,
                json={"nome_exibicao": "Financeiro & Cobrança", "codigo": "financeiro_voz", "canal": "voz"},
            )
            self.assertEqual(r_fin.status_code, 201)

            # Desativa uma fila padrao ('retencao') para verificar exclusao dinamica da URA
            ret_cfg = TelefoniaFilasConfig.query.filter_by(codigo="retencao").first()
            self.assertIsNotNone(ret_cfg)
            self.assertEqual(
                self.client.delete(f"/api/telefonia/filas/{ret_cfg.id}", headers=admin_headers).status_code,
                200,
            )

            # Operador consegue ler /api/telefonia/ura/opcoes para exibir botoes durante chamada 7000
            op_opts_resp = self.client.get("/api/telefonia/ura/opcoes", headers=op_headers)
            self.assertEqual(op_opts_resp.status_code, 200)
            op_opts = op_opts_resp.get_json()
            queue_names = [q["nome_exibicao"] for q in op_opts["queues"]]
            self.assertIn("Financeiro & Cobrança", queue_names)
            self.assertNotIn("WhatsApp Geral", queue_names)
            self.assertNotIn("Retenção & Fidelização", queue_names)
            self.assertIn("Avlis Tech", op_opts["generated_text"])
            self.assertIn("Financeiro e Cobrança", op_opts["generated_text"])
            self.assertNotIn("WhatsApp Geral", op_opts["generated_text"])

            # Verifica extensions_custom.conf gerado com [ura-custom] apontando apenas para as filas de voz ativas
            ext_conf = Path(custom_dir, "extensions_custom.conf").read_text(encoding="utf-8")
            self.assertIn("[ura-custom]", ext_conf)
            self.assertIn("Queue(financeiro_voz,t,,,300)", ext_conf)
            self.assertNotIn("whatsapp_geral", ext_conf)
            self.assertNotIn("Queue(retencao,", ext_conf)

            # Operador NAO pode gerar áudio neural (403); Admin gera com sucesso (200)
            self.assertEqual(
                self.client.post("/api/telefonia/ura/gerar", headers=op_headers, json={}).status_code,
                403,
            )
            gen_resp = self.client.post(
                "/api/telefonia/ura/gerar",
                headers=admin_headers,
                json={
                    "intro_text": "Olá, você está no canal oficial da Avlis Tech.",
                    "voice": "pt-BR-FranciscaNeural",
                    "include_music": True,
                },
            )
            self.assertEqual(gen_resp.status_code, 200)
            self.assertTrue(mock_tts.called)
            spoken_calls = [c.kwargs.get("text") or c.args[0] for c in mock_tts.call_args_list]
            self.assertTrue(any("Avlis Tech" in txt and "Financeiro e Cobrança" in txt for txt in spoken_calls))

    def test_ramal_apply_now_and_queue_add_validation(self):
        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin.status_code, 200)
        admin_headers = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}

        ana_ext = TelefoniaRamais.query.filter_by(ramal="1001").first()
        self.assertIsNotNone(ana_ext)

        # 0. Enquanto operadora esta desconectada no WebRTC, entrar-fila e bloqueado (409) e salvar com aplicar_agora fica pendente
        resp_offline_enter = self.client.post(
            "/api/telefonia/supervisor/operadores/1001/entrar-fila",
            headers=admin_headers,
            json={},
        )
        self.assertEqual(resp_offline_enter.status_code, 409)

        offline_ami = MagicMock()
        offline_ami.__enter__.return_value = offline_ami
        with patch("routes.telefonia_routes.open_ami_client", return_value=offline_ami):
            resp_put_offline = self.client.put(
                f"/api/telefonia/ramais/{ana_ext.id}",
                headers=admin_headers,
                json={"queues": ["atendimento_n1", "suporte_n2"], "aplicar_agora": True},
            )
        self.assertEqual(resp_put_offline.status_code, 200)
        self.assertFalse(resp_put_offline.get_json().get("connected_live"))
        self.assertTrue(resp_put_offline.get_json().get("pending_webrtc"))
        offline_ami.queue_add.assert_not_called()

        # Simula operadora conectada no WebRTC
        ana_ext.status_registro = "registered"
        db.session.commit()

        # 1. Atualizar ramal no Admin com aplicar_agora=True conecta nas filas quando AMI responde Success / Already there
        fake_ami = MagicMock()
        fake_ami.__enter__.return_value = fake_ami
        fake_ami.queue_add.side_effect = [
            {"Response": "Error", "Message": "Unable to add interface: Already there"},
            {"Response": "Success", "Message": "Added interface to queue"},
        ]
        with patch("routes.telefonia_routes.open_ami_client", return_value=fake_ami):
            resp_put = self.client.put(
                f"/api/telefonia/ramais/{ana_ext.id}",
                headers=admin_headers,
                json={"queues": ["atendimento_n1", "suporte_n2"], "aplicar_agora": True},
            )
        self.assertEqual(resp_put.status_code, 200)
        self.assertTrue(resp_put.get_json().get("connected_live"))
        self.assertEqual(fake_ami.queue_add.call_count, 2)

        # 2. Supervisor entrar-fila falha com 409 quando Asterisk AMI recusa (ex: fila inexistente), nao finge 200
        fail_ami = MagicMock()
        fail_ami.__enter__.return_value = fail_ami
        fail_ami.queue_add.return_value = {"Response": "Error", "Message": "No such queue"}
        with patch("routes.telefonia_routes.open_ami_client", return_value=fail_ami):
            resp_fail = self.client.post(
                "/api/telefonia/supervisor/operadores/1001/entrar-fila",
                headers=admin_headers,
                json={},
            )
        self.assertEqual(resp_fail.status_code, 409)

    def test_operator_auto_rejoin_supervisor_queues_after_relogin(self):
        resp_sup = self.client.post(
            "/api/login",
            json={"login": "supervisor", "senha": os.getenv("WFM_SUP_DEFAULT_PASSWORD", "sup123456")},
        )
        self.assertEqual(resp_sup.status_code, 200)
        sup_headers = {"Authorization": f"Bearer {resp_sup.get_json()['token']}"}

        # Supervisor define filas para Ana (1001) sem conectar imediatamente
        resp_set = self.client.put(
            "/api/telefonia/supervisor/operadores/1001/queues",
            headers=sup_headers,
            json={"queues": ["atendimento_n1", "suporte_n2"], "aplicar_agora": False},
        )
        self.assertEqual(resp_set.status_code, 200)

        # 1. Ana faz login -> sincronizar-filas reconecta automaticamente APENAS nas filas do supervisor
        resp_ana_1 = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_ana_1.status_code, 200)
        ana_h1 = {"Authorization": f"Bearer {resp_ana_1.get_json()['token']}"}

        join_ami = MagicMock()
        join_ami.__enter__.return_value = join_ami
        join_ami.queue_add.return_value = {"Response": "Success", "Message": "Added interface to queue"}
        with patch("routes.telefonia_routes.open_ami_client", return_value=join_ami):
            resp_sync1 = self.client.post(
                "/api/telefonia/operador/sincronizar-filas",
                headers=ana_h1,
                json={"queues": ["retencao"]},
            )
        self.assertEqual(resp_sync1.status_code, 200)
        sync1_body = resp_sync1.get_json()
        self.assertTrue(sync1_body["synced"])
        self.assertEqual(sync1_body["queues"], ["atendimento_n1", "suporte_n2"])
        added_queues = [c.kwargs["queue"] for c in join_ami.queue_add.call_args_list]
        self.assertEqual(added_queues, ["atendimento_n1", "suporte_n2"])

        # 2. Se supervisor retirar manualmente na sessao atual, auto-sync respeita ate o supervisor liberar ou novo login
        leave_ami = MagicMock()
        leave_ami.__enter__.return_value = leave_ami
        leave_ami.queue_remove.return_value = {"Response": "Success"}
        with patch("routes.telefonia_routes.open_ami_client", return_value=leave_ami):
            resp_leave = self.client.post(
                "/api/telefonia/supervisor/operadores/1001/sair-fila",
                headers=sup_headers,
                json={},
            )
        self.assertEqual(resp_leave.status_code, 200)

        resp_station_held = self.client.get("/api/telefonia/estacao", headers=ana_h1)
        self.assertEqual(resp_station_held.status_code, 200)
        self.assertTrue(resp_station_held.get_json()["held_by_supervisor"])

        blocked_ami = MagicMock()
        blocked_ami.__enter__.return_value = blocked_ami
        with patch("routes.telefonia_routes.open_ami_client", return_value=blocked_ami):
            resp_sync_held = self.client.post(
                "/api/telefonia/operador/sincronizar-filas",
                headers=ana_h1,
                json={},
            )
        self.assertEqual(resp_sync_held.status_code, 200)
        self.assertFalse(resp_sync_held.get_json()["synced"])
        self.assertTrue(resp_sync_held.get_json()["held_by_supervisor"])
        blocked_ami.queue_add.assert_not_called()

        # 3. Ana desloga e loga novamente -> vinculo permanece e auto-sync volta a conecta-la nas duas filas
        out_ami = MagicMock()
        out_ami.__enter__.return_value = out_ami
        out_ami.queue_remove.return_value = {"Response": "Success"}
        with patch("services.telephony_service.open_ami_client", return_value=out_ami):
            self.assertEqual(self.client.post("/api/logout", headers=ana_h1, json={}).status_code, 200)

        ana_ext = TelefoniaRamais.query.filter_by(ramal="1001").first()
        self.assertEqual(ana_ext.to_dict()["queues"], ["atendimento_n1", "suporte_n2"])

        resp_ana_2 = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_ana_2.status_code, 200)
        ana_h2 = {"Authorization": f"Bearer {resp_ana_2.get_json()['token']}"}

        rejoin_ami = MagicMock()
        rejoin_ami.__enter__.return_value = rejoin_ami
        rejoin_ami.queue_add.return_value = {"Response": "Success", "Message": "Added interface to queue"}
        with patch("routes.telefonia_routes.open_ami_client", return_value=rejoin_ami):
            resp_sync2 = self.client.post(
                "/api/telefonia/operador/sincronizar-filas",
                headers=ana_h2,
                json={},
            )
        self.assertEqual(resp_sync2.status_code, 200)
        self.assertTrue(resp_sync2.get_json()["synced"])
        self.assertFalse(resp_sync2.get_json()["held_by_supervisor"])
        self.assertEqual(resp_sync2.get_json()["queues"], ["atendimento_n1", "suporte_n2"])
        self.assertEqual([c.kwargs["queue"] for c in rejoin_ami.queue_add.call_args_list], ["atendimento_n1", "suporte_n2"])

    def test_inactive_queue_excluded_from_bindings_and_rejected_on_assign(self):
        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin.status_code, 200)
        admin_h = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}

        # 1. Diego (1004) comeca com suporte_n2 e retencao no seed
        resp_ops_before = self.client.get("/api/telefonia/supervisor/operadores", headers=admin_h)
        self.assertEqual(resp_ops_before.status_code, 200)
        diego_before = next(o for o in resp_ops_before.get_json() if o["ramal"] == "1004")
        self.assertIn("retencao", diego_before["queues_vinculadas"])

        # 2. Admin inativa a fila 'retencao' -> ela some imediatamente de supervisor/ramais/estacao/sincronizar
        ret_cfg = TelefoniaFilasConfig.query.filter_by(codigo="retencao").first()
        self.assertIsNotNone(ret_cfg)
        resp_deact = self.client.delete(f"/api/telefonia/filas/{ret_cfg.id}", headers=admin_h)
        self.assertEqual(resp_deact.status_code, 200)

        resp_ops_after = self.client.get("/api/telefonia/supervisor/operadores", headers=admin_h)
        diego_after = next(o for o in resp_ops_after.get_json() if o["ramal"] == "1004")
        self.assertEqual(diego_after["queues_vinculadas"], ["suporte_n2"])

        resp_ramais = self.client.get("/api/telefonia/ramais", headers=admin_h)
        diego_ramal = next(r for r in resp_ramais.get_json() if r["ramal"] == "1004")
        self.assertEqual(diego_ramal["queues"], ["suporte_n2"])

        resp_diego = self.client.post(
            "/api/login",
            json={"login": "diego.alves", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_diego.status_code, 200)
        diego_h = {"Authorization": f"Bearer {resp_diego.get_json()['token']}"}

        resp_station = self.client.get("/api/telefonia/estacao", headers=diego_h)
        self.assertEqual(resp_station.status_code, 200)
        self.assertEqual(resp_station.get_json()["queues"], ["suporte_n2"])

        # 3. Tentar vincular fila inativa diretamente via supervisor/admin/usuarios/RH retorna 400
        resp_bind_sup = self.client.put(
            "/api/telefonia/supervisor/operadores/1004/queues",
            headers=admin_h,
            json={"queues": ["suporte_n2", "retencao"]},
        )
        self.assertEqual(resp_bind_sup.status_code, 400)

        resp_bind_ext = self.client.put(
            f"/api/telefonia/ramais/{diego_ramal['id']}",
            headers=admin_h,
            json={"queues": ["suporte_n2", "retencao"]},
        )
        self.assertEqual(resp_bind_ext.status_code, 400)

        resp_bind_rh = self.client.put(
            "/api/funcionarios/OP1004",
            headers=admin_h,
            json={"queue": "suporte_n2, retencao"},
        )
        self.assertEqual(resp_bind_rh.status_code, 400)

    def test_transfer_config_admin_policy_and_operator_targets_filtering(self):
        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin.status_code, 200)
        admin_h = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}

        resp_ana = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        self.assertEqual(resp_ana.status_code, 200)
        ana_h = {"Authorization": f"Bearer {resp_ana.get_json()['token']}"}

        # 1. Padrao inicial inclui ambas opcoes e estacao devolve transfer_config
        resp_cfg = self.client.get("/api/telefonia/config", headers=ana_h)
        self.assertEqual(resp_cfg.status_code, 200)
        cfg_body = resp_cfg.get_json()
        self.assertEqual(cfg_body["transfer_mode"], "ambos")
        self.assertEqual(cfg_body["transfer_targets"], "ambos")
        self.assertTrue(cfg_body["transfer_queue_announce_enabled"])

        resp_station = self.client.get("/api/telefonia/estacao", headers=ana_h)
        self.assertEqual(resp_station.status_code, 200)
        self.assertEqual(resp_station.get_json()["transfer_config"]["transfer_mode"], "ambos")

        # Operador nao pode alterar politica
        resp_op_forbidden = self.client.put(
            "/api/telefonia/config",
            headers=ana_h,
            json={"transfer_mode": "cega"},
        )
        self.assertEqual(resp_op_forbidden.status_code, 403)

        # 2. Admin restringe para SOMENTE Transferencia Cega e SOMENTE Filas
        resp_upd = self.client.put(
            "/api/telefonia/config",
            headers=admin_h,
            json={
                "transfer_mode": "cega",
                "transfer_targets": "filas",
                "transfer_queue_announce_enabled": True,
            },
        )
        self.assertEqual(resp_upd.status_code, 200)
        self.assertEqual(resp_upd.get_json()["transfer_mode"], "cega")
        self.assertEqual(resp_upd.get_json()["transfer_targets"], "filas")

        resp_dest = self.client.get("/api/telefonia/transferir/destinos", headers=ana_h)
        self.assertEqual(resp_dest.status_code, 200)
        dest_data = resp_dest.get_json()
        self.assertTrue(any(f["codigo"] == "suporte_n2" for f in dest_data["filas"]))
        self.assertEqual(dest_data["ramais"], [])

        # Consulta assistida deve ser bloqueada no modo 'cega'
        resp_consult_blocked = self.client.post(
            "/api/telefonia/operador/transferir/consulta",
            headers=ana_h,
            json={"destino": "suporte_n2"},
        )
        self.assertEqual(resp_consult_blocked.status_code, 403)

        # Transferencia cega para ramal deve ser bloqueada em 'filas'
        resp_ext_blocked = self.client.post(
            "/api/telefonia/operador/transferir",
            headers=ana_h,
            json={"destino": "1004"},
        )
        self.assertEqual(resp_ext_blocked.status_code, 403)

        # Transferencia cega para fila suporte_n2 aciona AMI BlindTransfer no contexto from-transfer
        fake_ami = MagicMock()
        fake_ami.__enter__.return_value = fake_ami
        fake_ami.core_show_channels.return_value = [
            {
                "Channel": "PJSIP/1001-00000001",
                "Uniqueid": "17348.2",
                "BridgeId": "br-100",
                "ChannelStateDesc": "Up",
            },
            {
                "Channel": "PJSIP/1002-00000000",
                "Uniqueid": "17348.1",
                "BridgeId": "br-100",
                "ChannelStateDesc": "Up",
            },
        ]
        fake_ami.blind_transfer.return_value = {"Response": "Success", "Message": "BlindTransfer queued"}
        with patch("routes.telefonia_routes.open_ami_client", return_value=fake_ami):
            resp_blind_ok = self.client.post(
                "/api/telefonia/operador/transferir",
                headers=ana_h,
                json={"destino": "suporte_n2"},
            )
        self.assertEqual(resp_blind_ok.status_code, 200)
        fake_ami.blind_transfer.assert_called_once_with(
            channel="PJSIP/1001-00000001",
            context="from-transfer",
            exten="6002",
        )

        # 3. Admin troca para SOMENTE Assistida e SOMENTE Ramais
        resp_upd2 = self.client.put(
            "/api/telefonia/config",
            headers=admin_h,
            json={"transfer_mode": "assistida", "transfer_targets": "ramais"},
        )
        self.assertEqual(resp_upd2.status_code, 200)

        resp_dest2 = self.client.get("/api/telefonia/transferir/destinos", headers=ana_h)
        dest2 = resp_dest2.get_json()
        self.assertEqual(dest2["filas"], [])
        self.assertTrue(any(r["ramal"] == "1004" for r in dest2["ramais"]))
        self.assertFalse(any(r["ramal"] == "1001" for r in dest2["ramais"]))

        # Cega bloqueada no modo 'assistida'
        self.assertEqual(
            self.client.post(
                "/api/telefonia/operador/transferir",
                headers=ana_h,
                json={"destino": "1004"},
            ).status_code,
            403,
        )

        # Consulta assistida para ramal 1004 grava token AstDB e retorna *91004
        consult_ami = MagicMock()
        consult_ami.__enter__.return_value = consult_ami
        consult_ami.core_show_channels.return_value = [
            {
                "Channel": "PJSIP/1001-00000001",
                "Uniqueid": "17348.2",
                "BridgeId": "br-100",
                "ChannelStateDesc": "Up",
            }
        ]
        consult_ami.db_put.return_value = {"Response": "Success"}
        with patch("routes.telefonia_routes.open_ami_client", return_value=consult_ami):
            resp_consult_ok = self.client.post(
                "/api/telefonia/operador/transferir/consulta",
                headers=ana_h,
                json={"destino": "1004"},
            )
        self.assertEqual(resp_consult_ok.status_code, 200)
        consult_body = resp_consult_ok.get_json()
        self.assertEqual(consult_body["dial_target"], "*91004")
        consult_ami.db_put.assert_called_once()
        self.assertEqual(consult_ami.db_put.call_args.kwargs["family"], "transfer_auth")
        self.assertEqual(consult_ami.db_put.call_args.kwargs["key"], "1001_1004")

        # 4. Admin desativa transferencias
        self.assertEqual(
            self.client.put(
                "/api/telefonia/config",
                headers=admin_h,
                json={"transfer_mode": "desativado"},
            ).status_code,
            200,
        )
        resp_dest3 = self.client.get("/api/telefonia/transferir/destinos", headers=ana_h).get_json()
        self.assertEqual(resp_dest3["filas"], [])
        self.assertEqual(resp_dest3["ramais"], [])
        self.assertEqual(
            self.client.post(
                "/api/telefonia/operador/transferir/consulta",
                headers=ana_h,
                json={"destino": "1004"},
            ).status_code,
            403,
        )

    def test_sync_asterisk_generates_transfer_contexts_and_queue_announce_configs(self):
        import tempfile
        from services.telephony_service import (
            sync_asterisk_custom_configs,
            update_telephony_transfer_config,
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            custom_path = Path(tmp_dir)
            sounds_dir = custom_path / "sounds"
            sounds_dir.mkdir(parents=True, exist_ok=True)
            # Cria WAVs ficticios > 44 bytes para validar inclusao no dialplan e periodic-announce
            (sounds_dir / "fila_atendimento_n1.wav").write_bytes(b"RIFF" + (b"\x00" * 120))
            (sounds_dir / "fila_suporte_n2.wav").write_bytes(b"RIFF" + (b"\x00" * 120))

            old_env = os.environ.get("ASTERISK_CUSTOM_DIR")
            os.environ["ASTERISK_CUSTOM_DIR"] = str(custom_path)
            try:
                with (
                    patch("services.telephony_service._sync_queue_announce_audios_best_effort"),
                    patch("services.telephony_service._sync_ura_auto_audio_best_effort"),
                ):
                    sync_asterisk_custom_configs(reload_ami=False)
                    ext_txt = (custom_path / "extensions_custom.conf").read_text(encoding="utf-8")
                    q_txt = (custom_path / "queues_custom.conf").read_text(encoding="utf-8")

                    self.assertIn("[from-transfer]", ext_txt)
                    self.assertIn("[from-transfer-consult]", ext_txt)
                    self.assertIn("[queues-custom]", ext_txt)
                    self.assertIn("exten => _*9X.", ext_txt)
                    self.assertIn("Playback(/etc/asterisk/custom/sounds/fila_suporte_n2)", ext_txt)
                    self.assertIn("Queue(suporte_n2,t,,,300)", ext_txt)
                    self.assertIn("periodic-announce = /etc/asterisk/custom/sounds/fila_suporte_n2", q_txt)

                    update_telephony_transfer_config(
                        transfer_queue_announce_enabled=False,
                        reload_ami=False,
                    )
                    ext_txt_off = (custom_path / "extensions_custom.conf").read_text(encoding="utf-8")
                    q_txt_off = (custom_path / "queues_custom.conf").read_text(encoding="utf-8")
                    self.assertNotIn("Playback(/etc/asterisk/custom/sounds/fila_suporte_n2)", ext_txt_off)
                    self.assertNotIn("periodic-announce = /etc/asterisk/custom/sounds/fila_suporte_n2", q_txt_off)
            finally:
                if old_env is None:
                    os.environ.pop("ASTERISK_CUSTOM_DIR", None)
                else:
                    os.environ["ASTERISK_CUSTOM_DIR"] = old_env

    def test_ami_blind_and_attended_transfer_preserve_legs_and_report_status(self):
        # 1. Chamador entra em atendimento_n1 -> Ana (1001) atende -> BlindTransfer p/ 6002 (suporte_n2)
        self.processor.process_event({
            "Event": "QueueCallerJoin",
            "Queue": "atendimento_n1",
            "Uniqueid": "17348.10",
            "Linkedid": "17348.10",
            "CallerIDNum": "11999990001",
            "CallerIDName": "Cliente Teste",
            "Channel": "PJSIP/1002-00000010",
            "Context": "ura-custom",
            "Exten": "1",
            "Position": "1",
            "Count": "1",
        })
        self.processor.process_event({
            "Event": "AgentConnect",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "MemberName": "Ana Paula Costa",
            "Uniqueid": "17348.10",
            "Linkedid": "17348.10",
            "HoldTime": "4",
        })
        self.processor.process_event({
            "Event": "BlindTransfer",
            "Result": "Success",
            "TransfererChannel": "PJSIP/1001-00000011",
            "TransfererUniqueid": "17348.11",
            "TransfererLinkedid": "17348.10",
            "TransfererCallerIDNum": "1001",
            "TransfereeChannel": "PJSIP/1002-00000010",
            "TransfereeUniqueid": "17348.10",
            "TransfereeLinkedid": "17348.10",
            "Extension": "6002",
            "Context": "from-transfer",
        })
        self.processor.process_event({
            "Event": "AgentComplete",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "Uniqueid": "17348.10",
            "Reason": "transfer",
            "HoldTime": "4",
            "TalkTime": "18",
        })

        # 2. Chamador entra na fila destino suporte_n2 com mesmo Uniqueid; consulta assistida NAO polui fila
        self.processor.process_event({
            "Event": "QueueCallerJoin",
            "Queue": "suporte_n2",
            "Uniqueid": "17348.99",
            "Linkedid": "17348.99",
            "CallerIDNum": "1001",
            "Context": "from-transfer-consult",
            "Exten": "6002",
        })
        self.assertIsNone(CallsReport.query.filter_by(uniqueid="17348.99").first())

        self.processor.process_event({
            "Event": "QueueCallerJoin",
            "Queue": "suporte_n2",
            "Uniqueid": "17348.10",
            "Linkedid": "17348.10",
            "CallerIDNum": "11999990001",
            "CallerIDName": "Cliente Teste",
            "Channel": "PJSIP/1002-00000010",
            "Context": "from-transfer",
            "Exten": "6002",
            "Position": "1",
            "Count": "1",
        })
        self.processor.process_event({
            "Event": "AgentConnect",
            "Queue": "suporte_n2",
            "Interface": "PJSIP/1004",
            "MemberName": "Diego Ferreira Alves",
            "Uniqueid": "17348.10",
            "Linkedid": "17348.10",
            "HoldTime": "6",
        })
        self.processor.process_event({
            "Event": "AgentComplete",
            "Queue": "suporte_n2",
            "Interface": "PJSIP/1004",
            "Uniqueid": "17348.10",
            "Reason": "caller",
            "HoldTime": "6",
            "TalkTime": "42",
        })

        leg1 = CallsReport.query.filter_by(uniqueid="17348.10").first()
        leg2 = CallsReport.query.filter_by(uniqueid="17348.10:t2").first()
        self.assertIsNotNone(leg1)
        self.assertIsNotNone(leg2)
        self.assertEqual(leg1.queue, "atendimento_n1")
        self.assertTrue(leg1.transfer)
        self.assertEqual(leg1.transfertype, "BLIND")
        self.assertEqual(leg1.transferexten, "suporte_n2")
        self.assertEqual(leg1.connectedlinenum, "1001")

        self.assertEqual(leg2.queue, "suporte_n2")
        self.assertEqual(leg2.connectedlinenum, "1004")
        self.assertTrue(leg2.queuecallercomplete)
        self.assertFalse(bool(leg2.transfer))

        # 3. Relatorio /api/calls_report exibe 'Transferida' + destino para Perna 1 e 'Atendida' para Perna 2
        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        admin_h = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}
        resp_rep = self.client.get("/api/calls_report?busca=11999990001", headers=admin_h)
        self.assertEqual(resp_rep.status_code, 200)
        rows = resp_rep.get_json()["data"]
        row_leg1 = next(r for r in rows if r["uniqueid"] == "17348.10")
        row_leg2 = next(r for r in rows if r["uniqueid"] == "17348.10:t2")
        self.assertEqual(row_leg1["status_calculado"], "Transferida")
        self.assertEqual(row_leg1["fila_destino_transferencia"], "suporte_n2")
        self.assertEqual(row_leg2["status_calculado"], "Atendida")

        # 4. AttendedTransfer para ramal 1004 registra transfertype='ATTENDED' e transferexten='1004'
        self.processor.process_event({
            "Event": "QueueCallerJoin",
            "Queue": "atendimento_n1",
            "Uniqueid": "17348.50",
            "Linkedid": "17348.50",
            "CallerIDNum": "11999990002",
            "Context": "ura-custom",
            "Exten": "1",
        })
        self.processor.process_event({
            "Event": "AgentConnect",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "Uniqueid": "17348.50",
            "Linkedid": "17348.50",
            "HoldTime": "2",
        })
        self.processor.process_event({
            "Event": "AttendedTransfer",
            "Result": "Success",
            "TransfereeUniqueid": "17348.50",
            "TransfereeLinkedid": "17348.50",
            "OrigTransfererChannel": "PJSIP/1001-00000051",
            "OrigTransfererUniqueid": "17348.51",
            "OrigTransfererCallerIDNum": "1001",
            "SecondTransfererUniqueid": "17348.52",
            "SecondTransfererExten": "*91004",
            "TransferTargetChannel": "PJSIP/1004-00000053",
            "TransferTargetUniqueid": "17348.53",
            "TransferTargetCallerIDNum": "1004",
        })
        att_row = CallsReport.query.filter_by(uniqueid="17348.50").first()
        self.assertTrue(att_row.transfer)
        self.assertEqual(att_row.transfertype, "ATTENDED")
        self.assertEqual(att_row.transferexten, "1004")

    def test_outbound_trunk_dial_recorded_and_templates_include_trunk_hooks(self):
        from pathlib import Path
        from database.models import CallsReport

        root = Path(__file__).resolve().parent.parent
        pjsip_tmpl = (root / "asterisk" / "templates" / "pjsip.conf.tmpl").read_text(encoding="utf-8")
        ext_tmpl = (root / "asterisk" / "templates" / "extensions.conf.tmpl").read_text(encoding="utf-8")
        entrypoint = (root / "asterisk" / "entrypoint.sh").read_text(encoding="utf-8")

        self.assertIn("#tryinclude pjsip_trunk.conf", pjsip_tmpl)
        self.assertIn("#tryinclude extensions_trunk.conf", ext_tmpl)
        self.assertIn("exten => _+X.", ext_tmpl)
        self.assertIn("SIP_TRUNK_ENABLED", entrypoint)
        self.assertIn("pjsip_trunk.conf", entrypoint)

        # Operadora Ana (1001) disca para numero externo pelo tronco numera_trunk
        self.processor.process_event({
            "Event": "DialBegin",
            "Uniqueid": "17984.10",
            "Linkedid": "17984.10",
            "Channel": "PJSIP/1001-00000010",
            "DestChannel": "PJSIP/numera_trunk-00000011",
            "CallerIDNum": "1001",
            "CallerIDName": "Ana Paula Costa",
            "Context": "from-internal",
            "Exten": "61999998888",
        })
        self.processor.process_event({
            "Event": "DialEnd",
            "Uniqueid": "17984.10",
            "Linkedid": "17984.10",
            "DialStatus": "ANSWER",
        })
        self.processor.process_event({
            "Event": "Hangup",
            "Uniqueid": "17984.10",
            "Linkedid": "17984.10",
            "Cause-txt": "Normal Clearing",
        })

        outbound = CallsReport.query.filter_by(uniqueid="17984.10").first()
        self.assertIsNotNone(outbound)
        self.assertEqual(outbound.type, "outbound")
        self.assertEqual(outbound.connectedlinenum, "61999998888")
        self.assertEqual(outbound.lastassignedto, "OP1001")
        self.assertEqual(outbound.disposition, "ANSWERED")
        self.assertTrue(outbound.queuecallercomplete)

        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        admin_h = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}
        resp_rep = self.client.get("/api/calls_report?type=outbound&busca=61999998888", headers=admin_h)
        self.assertEqual(resp_rep.status_code, 200)
        rows = resp_rep.get_json()["data"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status_calculado"], "Atendida")

    def test_queue_max_wait_seconds_validation_and_dialplan_generation(self):
        import tempfile

        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        self.assertEqual(resp_admin.status_code, 200)
        admin_headers = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}

        with tempfile.TemporaryDirectory() as custom_dir, patch.dict(
            os.environ, {"ASTERISK_CUSTOM_DIR": custom_dir}
        ), patch("services.telephony_service._sync_ura_auto_audio_best_effort"), patch(
            "services.telephony_service._sync_queue_announce_audios_best_effort"
        ):
            # Valores invalidos (entre 1 e 14 ou negativos ou > 3600) devem retornar 400
            for bad_val in (-5, 5, 14, 3601, True, "abc"):
                r_bad = self.client.post(
                    "/api/telefonia/filas",
                    headers=admin_headers,
                    json={"codigo": "fila_bad", "nome_exibicao": "Fila Bad", "max_wait_seconds": bad_val},
                )
                self.assertEqual(r_bad.status_code, 400)

            # Criacao com tempo finito de 90s reflete no banco, /telefonia/filas e extensions_custom.conf
            r_finite = self.client.post(
                "/api/telefonia/filas",
                headers=admin_headers,
                json={
                    "codigo": "ouvidoria_vip",
                    "nome_exibicao": "Ouvidoria VIP",
                    "max_wait_seconds": 90,
                },
            )
            self.assertEqual(r_finite.status_code, 201)
            created = r_finite.get_json()
            self.assertEqual(created["max_wait_seconds"], 90)
            ext_txt = Path(custom_dir, "extensions_custom.conf").read_text(encoding="utf-8")
            self.assertIn("Queue(ouvidoria_vip,t,,,90)", ext_txt)
            self.assertIn("ura_fila_lotada", ext_txt)

            # Atualizacao para 0 = sem limite remove o argumento timeout de Queue(ouvidoria_vip,t)
            r_inf = self.client.put(
                f"/api/telefonia/filas/{created['id']}",
                headers=admin_headers,
                json={"max_wait_seconds": 0},
            )
            self.assertEqual(r_inf.status_code, 200)
            self.assertEqual(r_inf.get_json()["max_wait_seconds"], 0)
            ext_inf = Path(custom_dir, "extensions_custom.conf").read_text(encoding="utf-8")
            self.assertIn("Queue(ouvidoria_vip,t)\n", ext_inf)
            self.assertNotIn("Queue(ouvidoria_vip,t,,,0)", ext_inf)

            # GET /api/telefonia/filas preserva 0 sem fazer fallback para 300
            r_list = self.client.get("/api/telefonia/filas", headers=admin_headers)
            self.assertEqual(r_list.status_code, 200)
            vip_row = next((q for q in r_list.get_json() if q["codigo"] == "ouvidoria_vip"), None)
            self.assertIsNotNone(vip_row)
            self.assertEqual(vip_row["max_wait_seconds"], 0)

    def test_hangup_by_persistence_rona_events_and_safe_ami_hangup_fallback(self):
        from database.models import CallsReport
        from routes.telefonia_routes import open_ami_client

        # 1. Chamada em fila encerrada pelo demandante (Reason=caller) -> Demandante
        self.processor.process_event({
            "Event": "AgentCalled",
            "Uniqueid": "17985.1",
            "Linkedid": "17985.1",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "CallerIDNum": "61988887777",
            "CallerIDName": "Cliente Externo",
        })
        self.processor.process_event({
            "Event": "AgentRingNoAnswer",
            "Uniqueid": "17985.1",
            "Linkedid": "17985.1",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "RingTime": "20",
        })
        self.processor.process_event({
            "Event": "AgentConnect",
            "Uniqueid": "17985.1",
            "Linkedid": "17985.1",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "CallerIDNum": "61988887777",
            "CallerIDName": "Cliente Externo",
            "HoldTime": "22",
        })
        self.processor.process_event({
            "Event": "AgentComplete",
            "Uniqueid": "17985.1",
            "Linkedid": "17985.1",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "HoldTime": "22",
            "TalkTime": "45",
            "Reason": "caller",
        })
        q_caller = CallsReport.query.filter_by(uniqueid="17985.1").first()
        self.assertIsNotNone(q_caller)
        self.assertEqual(q_caller.hangup_by, "caller")

        # 2. Chamada em fila encerrada pelo atendente (Reason=agent) -> Atendente
        self.processor.process_event({
            "Event": "AgentConnect",
            "Uniqueid": "17985.2",
            "Linkedid": "17985.2",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "CallerIDNum": "61977776666",
            "HoldTime": "5",
        })
        self.processor.process_event({
            "Event": "AgentComplete",
            "Uniqueid": "17985.2",
            "Linkedid": "17985.2",
            "Queue": "atendimento_n1",
            "Interface": "PJSIP/1001",
            "HoldTime": "5",
            "TalkTime": "30",
            "Reason": "agent",
        })
        q_agent = CallsReport.query.filter_by(uniqueid="17985.2").first()
        self.assertEqual(q_agent.hangup_by, "agent")

        # 3. Chamada externa de saida encerrada primeiro pelo tronco -> Demandante
        self.processor.process_event({
            "Event": "DialBegin",
            "Uniqueid": "17985.3",
            "Linkedid": "17985.3",
            "DestUniqueid": "17985.4",
            "Channel": "PJSIP/1001-00000020",
            "DestChannel": "PJSIP/numera_trunk-00000021",
            "CallerIDNum": "1001",
            "Context": "from-internal",
            "Exten": "61966665555",
        })
        self.processor.process_event({
            "Event": "DialEnd",
            "Uniqueid": "17985.3",
            "Linkedid": "17985.3",
            "DialStatus": "ANSWER",
        })
        self.processor.process_event({
            "Event": "Hangup",
            "Uniqueid": "17985.4",
            "Linkedid": "17985.3",
            "Channel": "PJSIP/numera_trunk-00000021",
            "Cause-txt": "Normal Clearing",
        })
        out_caller = CallsReport.query.filter_by(uniqueid="17985.3").first()
        self.assertEqual(out_caller.hangup_by, "caller")

        # 4. /api/calls_report expoe hangup_by e hangup_by_label
        resp_admin = self.client.post(
            "/api/login",
            json={"login": "admin", "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")},
        )
        admin_h = {"Authorization": f"Bearer {resp_admin.get_json()['token']}"}
        rep = self.client.get("/api/calls_report?busca=61988887777", headers=admin_h)
        self.assertEqual(rep.status_code, 200)
        row = rep.get_json()["data"][0]
        self.assertEqual(row["hangup_by"], "caller")
        self.assertEqual(row["hangup_by_label"], "Demandante")

        # 5. POST /api/telefonia/operador/desligar sem 'channel' resolve canal ativo da operadora na AMI
        resp_op = self.client.post(
            "/api/login",
            json={"login": "ana.costa", "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")},
        )
        op_h = {"Authorization": f"Bearer {resp_op.get_json()['token']}"}

        # Bloqueia operador tentar desligar canal de outro ramal
        r_forbid = self.client.post(
            "/api/telefonia/operador/desligar",
            headers=op_h,
            json={"channel": "PJSIP/1002-00000099"},
        )
        self.assertEqual(r_forbid.status_code, 403)

        fake_ami = MagicMock()
        fake_ami.core_show_channels.return_value = [
            {
                "Channel": "PJSIP/1001-000000aa",
                "ChannelStateDesc": "Up",
                "BridgeId": "br-1",
                "Uniqueid": "17985.50",
            },
            {
                "Channel": "PJSIP/numera_trunk-000000bb",
                "ChannelStateDesc": "Up",
                "BridgeId": "br-1",
                "Uniqueid": "17985.51",
            },
        ]
        fake_ami.hangup.return_value = {"Response": "Success"}
        fake_cm = MagicMock()
        fake_cm.__enter__.return_value = fake_ami
        fake_cm.__exit__.return_value = False

        with patch("routes.telefonia_routes.open_ami_client", return_value=fake_cm):
            r_hang = self.client.post("/api/telefonia/operador/desligar", headers=op_h, json={})
        self.assertEqual(r_hang.status_code, 200)
        self.assertTrue(r_hang.get_json()["ended"])
        fake_ami.hangup.assert_called_once_with(channel="PJSIP/1001-000000aa")


if __name__ == "__main__":
    unittest.main()
