"""
Script de Inicialização e Verificação do Banco de Dados para o WFM API.
Cria todas as tabelas necessárias de forma idempotente, garante usuários padrão
e inicializa filas e ramais WebRTC base da Fase 1.
"""

import os
import sys

from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app import app
from config import Config
from database.connection import db
from database.models import (
    FilasTelefonia,
    TelefoniaFilasConfig,
    TelefoniaPausasConfig,
    TelefoniaRamais,
    Usuarios,
)


DEFAULT_PAUSES = [
    {
        "codigo": "nr17",
        "nome": "NR-17 (10 min)",
        "descricao": "Descanso regulamentar NR-17",
        "tempo_maximo_seg": 600,
        "produtiva": False,
        "ordem": 1,
    },
    {
        "codigo": "banheiro",
        "nome": "Banheiro",
        "descricao": "Pausa fisiológica",
        "tempo_maximo_seg": 300,
        "produtiva": False,
        "ordem": 2,
    },
    {
        "codigo": "lanche",
        "nome": "Lanche / Refeição",
        "descricao": "Intervalo para refeição",
        "tempo_maximo_seg": 1200,
        "produtiva": False,
        "ordem": 3,
    },
    {
        "codigo": "feedback",
        "nome": "Feedback / 1:1",
        "descricao": "Alinhamento com supervisão",
        "tempo_maximo_seg": 900,
        "produtiva": True,
        "ordem": 4,
    },
    {
        "codigo": "treinamento",
        "nome": "Treinamento",
        "descricao": "Reciclagem ou capacitação",
        "tempo_maximo_seg": 1800,
        "produtiva": True,
        "ordem": 5,
    },
    {
        "codigo": "suporte",
        "nome": "Suporte Técnico / Sistema",
        "descricao": "Indisponibilidade de ferramenta",
        "tempo_maximo_seg": 600,
        "produtiva": True,
        "ordem": 6,
    },
]


DEFAULT_QUEUES = [
    {
        "id": 101,
        "codigo": "atendimento_n1",
        "nome_exibicao": "Atendimento N1",
        "descricao": "Fila principal de atendimento receptivo N1",
        "asterisk_queue": "atendimento_n1",
        "ramal_acesso": "6001",
        "strategy": "rrmemory",
        "timeout": 20,
    },
    {
        "id": 102,
        "codigo": "suporte_n2",
        "nome_exibicao": "Suporte Técnico N2",
        "descricao": "Fila de suporte técnico avançado",
        "asterisk_queue": "suporte_n2",
        "ramal_acesso": "6002",
        "strategy": "leastrecent",
        "timeout": 25,
    },
    {
        "id": 103,
        "codigo": "retencao",
        "nome_exibicao": "Retenção & Fidelização",
        "descricao": "Fila de retenção e relacionamento",
        "asterisk_queue": "retencao",
        "ramal_acesso": "6003",
        "strategy": "rrmemory",
        "timeout": 20,
    },
    {
        "id": 104,
        "codigo": "comercial",
        "nome_exibicao": "Comercial & Expansão",
        "descricao": "Fila comercial e vendas",
        "asterisk_queue": "comercial",
        "ramal_acesso": "6004",
        "strategy": "rrmemory",
        "timeout": 20,
    },
]


def _ensure_postgres_compat_columns():
    """Garante colunas adicionais em bases criadas via schema SQL antigo."""
    if Config.protocol not in ("postgresql", "postgres", "postgresql-preview"):
        return
    if db.engine.dialect.name != "postgresql":
        return

    statements = [
        "ALTER TABLE historico_login ADD COLUMN IF NOT EXISTS last_login_api TIMESTAMP;",
        "ALTER TABLE filas_telefonia ADD COLUMN IF NOT EXISTS servidor VARCHAR(50) NOT NULL DEFAULT 'PABX_PRINCIPAL';",
        "ALTER TABLE telefonia_filas_config ADD COLUMN IF NOT EXISTS ramal_acesso VARCHAR(20);",
    ]
    for stmt in statements:
        try:
            db.session.execute(text(stmt))
            db.session.commit()
        except Exception:
            db.session.rollback()


def _seed_default_users():
    default_password = os.getenv("WFM_DEV_PASSWORD", "dev123")
    users = [
        {
            "nome": "Desenvolvedor Admin",
            "login": "dev",
            "senha": default_password,
            "perfil": "dev",
            "equipe_filtro": "TODAS",
            "matricula": "DEV001",
        },
        {
            "nome": "Operador WebRTC 1001",
            "login": "operador.1001",
            "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456"),
            "perfil": "operador",
            "equipe_filtro": "Atendimento N1",
            "matricula": "OP1001",
        },
        {
            "nome": "Operador WebRTC 1002",
            "login": "operador.1002",
            "senha": os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456"),
            "perfil": "operador",
            "equipe_filtro": "Atendimento N1",
            "matricula": "OP1002",
        },
        {
            "nome": "Supervisor Operacional",
            "login": "supervisor",
            "senha": os.getenv("WFM_SUP_DEFAULT_PASSWORD", "sup123456"),
            "perfil": "supervisor",
            "equipe_filtro": "TODAS",
            "matricula": "SUP001",
        },
        {
            "nome": "Administrador Telefonia",
            "login": "admin",
            "senha": os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123"),
            "perfil": "admin",
            "equipe_filtro": "TODAS",
            "matricula": "ADM001",
        },
    ]

    for item in users:
        existing = Usuarios.query.filter_by(login=item["login"]).first()
        if not existing:
            new_user = Usuarios(
                nome=item["nome"],
                login=item["login"],
                senha=generate_password_hash(item["senha"]),
                perfil=item["perfil"],
                equipe_filtro=item["equipe_filtro"],
                matricula=item["matricula"],
                primeiro_login=False,
            )
            db.session.add(new_user)
            db.session.commit()
            print(f"[✓] Usuário '{item['login']}' criado com sucesso (perfil: {item['perfil']}).")
        else:
            print(f"[✓] Usuário '{item['login']}' já existe (id: {existing.id}).")


def _seed_default_telephony():
    server_name = Config.ASTERISK_SERVER_NAME
    for q in DEFAULT_QUEUES:
        cfg = TelefoniaFilasConfig.query.filter_by(codigo=q["codigo"]).first()
        if not cfg:
            db.session.add(
                TelefoniaFilasConfig(
                    codigo=q["codigo"],
                    nome_exibicao=q["nome_exibicao"],
                    descricao=q["descricao"],
                    asterisk_queue=q["asterisk_queue"],
                    ramal_acesso=q.get("ramal_acesso"),
                    strategy=q["strategy"],
                    timeout=q["timeout"],
                    canal="voz",
                    ativo=True,
                )
            )
        elif not cfg.ramal_acesso and q.get("ramal_acesso"):
            cfg.ramal_acesso = q["ramal_acesso"]

        fila = FilasTelefonia.query.filter_by(id=q["id"], servidor=server_name).first()
        if not fila:
            db.session.add(
                FilasTelefonia(
                    id=q["id"],
                    servidor=server_name,
                    name=q["nome_exibicao"],
                    description=q["descricao"],
                    strategy=q["strategy"],
                    type="voice",
                    timeout=q["timeout"],
                    paused=0,
                    loggedindb=0,
                    loggedin=0,
                    available=0,
                    waiting=0,
                    talking=0,
                    busy=0,
                    inuse=0,
                    invalid=0,
                    notinuse=0,
                    onhold=0,
                    ringing=0,
                    ringinuse=0,
                    unavailable=0,
                    unknown=0,
                    abandoned=0,
                    answered=0,
                    sumbillable=0,
                    sumholdtime=0,
                    total=0,
                )
            )

    default_sip_secret = os.getenv("ASTERISK_SIP_DEFAULT_SECRET", "AvlisSip2026!")
    ramais_seed = [
        ("1001", "Operador WebRTC 1001", "OP1001", "operador.1001", "atendimento_n1"),
        ("1002", "Operador WebRTC 1002", "OP1002", "operador.1002", "atendimento_n1,suporte_n2"),
        ("1003", "Operador WebRTC 1003", None, None, "atendimento_n1"),
        ("1004", "Operador WebRTC 1004", None, None, "suporte_n2,retencao"),
    ]
    for ramal, display_name, matricula, login_user, queues in ramais_seed:
        if not TelefoniaRamais.query.filter_by(ramal=ramal).first():
            user_obj = Usuarios.query.filter_by(login=login_user).first() if login_user else None
            db.session.add(
                TelefoniaRamais(
                    ramal=ramal,
                    sip_username=ramal,
                    sip_secret=default_sip_secret,
                    display_name=display_name,
                    webrtc_enabled=True,
                    matricula=matricula,
                    usuario_id=user_obj.id if user_obj else None,
                    queues=queues,
                    status_registro="offline",
                    ativo=True,
                )
            )

    for p in DEFAULT_PAUSES:
        if not TelefoniaPausasConfig.query.filter_by(codigo=p["codigo"]).first():
            db.session.add(
                TelefoniaPausasConfig(
                    codigo=p["codigo"],
                    nome=p["nome"],
                    descricao=p["descricao"],
                    tempo_maximo_seg=p["tempo_maximo_seg"],
                    produtiva=p["produtiva"],
                    ordem=p["ordem"],
                    ativa=True,
                )
            )

    db.session.commit()
    try:
        from services.telephony_service import sync_asterisk_custom_configs
        sync_asterisk_custom_configs(reload_ami=False)
    except Exception:
        pass
    print("[✓] Filas, pausas e ramais WebRTC base inicializados com sucesso.")


def init_database():
    print("=" * 60)
    print("  INICIALIZANDO BANCO DE DADOS WFM API (PORTA 5002)")
    print("=" * 60)

    print(f"[*] Protocolo: {Config.protocol}")
    print(f"[*] Host:      {Config.host}")
    print(f"[*] Porta:     {Config.port}")
    print(f"[*] Usuário:   {Config.user}")
    print(f"[*] Banco:     {Config.db_name}")
    print(f"[*] TLS/SSL:   {Config.tls_verify}")
    print("-" * 60)

    if Config.host in ("localhost", "127.0.0.1") and os.path.exists("/.dockerenv"):
        print("[!] ATENÇÃO: Executando no Docker com host 'localhost'.")
        print("    No docker-compose use WFM_DB_HOST=postgres (ou host externo).")
        print("-" * 60)

    with app.app_context():
        try:
            print("[*] Conectando e criando tabelas no banco de dados...")
            db.create_all()
            _ensure_postgres_compat_columns()
            print("[✓] Tabelas criadas / verificadas com sucesso.")
        except Exception as e:
            print(f"[!] Erro ao criar tabelas: {e}")
            return False

        try:
            _seed_default_users()
            _seed_default_telephony()
        except Exception as e:
            db.session.rollback()
            print(f"[!] Erro ao verificar/criar registros iniciais: {e}")
            return False

    print("=" * 60)
    print("  BANCO DE DADOS PRONTO PARA OPERAÇÃO!")
    print("=" * 60)
    return True


if __name__ == "__main__":
    success = init_database()
    sys.exit(0 if success else 1)
