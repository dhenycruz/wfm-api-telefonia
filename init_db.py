"""
Script de Inicialização e Verificação do Banco de Dados para o WFM API.
Cria todas as tabelas necessárias de forma idempotente, garante usuários padrão
e inicializa filas e ramais WebRTC base da Fase 1.
"""

import os
import sys
from datetime import time

from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app import app
from config import Config
from database.connection import db
from database.models import (
    FilasTelefonia,
    Funcionarios,
    PermissaoPerfil,
    TelefoniaConfig,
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
        "ALTER TABLE telefonia_filas_config ADD COLUMN IF NOT EXISTS max_wait_seconds INTEGER NOT NULL DEFAULT 300;",
        "ALTER TABLE calls_report ADD COLUMN IF NOT EXISTS hangup_by VARCHAR(30);",
        "ALTER TABLE funcionarios ADD COLUMN IF NOT EXISTS ramal VARCHAR(20);",
        "ALTER TABLE telefonia_ramais ADD COLUMN IF NOT EXISTS allow_internal_calls BOOLEAN NOT NULL DEFAULT FALSE;",
        "ALTER TABLE telefonia_config ADD COLUMN IF NOT EXISTS transfer_mode VARCHAR(30) NOT NULL DEFAULT 'ambos';",
        "ALTER TABLE telefonia_config ADD COLUMN IF NOT EXISTS transfer_targets VARCHAR(30) NOT NULL DEFAULT 'ambos';",
        "ALTER TABLE telefonia_config ADD COLUMN IF NOT EXISTS transfer_queue_announce_enabled BOOLEAN NOT NULL DEFAULT TRUE;",
    ]
    for stmt in statements:
        try:
            db.session.execute(text(stmt))
            db.session.commit()
        except Exception:
            db.session.rollback()


def _seed_default_users():
    default_password = os.getenv("WFM_DEV_PASSWORD", "dev123")
    op_password = os.getenv("WFM_OP_DEFAULT_PASSWORD", "op123456")
    sup_password = os.getenv("WFM_SUP_DEFAULT_PASSWORD", "sup123456")
    admin_password = os.getenv("WFM_ADMIN_DEFAULT_PASSWORD", "admin123")

    users = [
        {
            "nome": "Desenvolvedor Master",
            "login": "dev",
            "senha": default_password,
            "perfil": "dev",
            "equipe_filtro": "TODAS",
            "matricula": "DEV001",
            "legacy_logins": [],
            "legacy_names": [],
        },
        {
            "nome": "Ana Paula Costa",
            "login": "ana.costa",
            "senha": op_password,
            "perfil": "operador",
            "equipe_filtro": "Atendimento N1",
            "matricula": "OP1001",
            "legacy_logins": ["operador.1001"],
            "legacy_names": ["Operador WebRTC 1001"],
        },
        {
            "nome": "Bruno Henrique Lima",
            "login": "bruno.lima",
            "senha": op_password,
            "perfil": "operador",
            "equipe_filtro": "Atendimento N1",
            "matricula": "OP1002",
            "legacy_logins": ["operador.1002"],
            "legacy_names": ["Operador WebRTC 1002"],
        },
        {
            "nome": "Carla Mendes Souza",
            "login": "carla.souza",
            "senha": op_password,
            "perfil": "operador",
            "equipe_filtro": "Atendimento N1",
            "matricula": "OP1003",
            "legacy_logins": ["operador.1003"],
            "legacy_names": ["Operador WebRTC 1003"],
        },
        {
            "nome": "Diego Ferreira Alves",
            "login": "diego.alves",
            "senha": op_password,
            "perfil": "operador",
            "equipe_filtro": "Suporte Técnico N2",
            "matricula": "OP1004",
            "legacy_logins": ["operador.1004"],
            "legacy_names": ["Operador WebRTC 1004"],
        },
        {
            "nome": "Mariana Ribeiro",
            "login": "supervisor",
            "senha": sup_password,
            "perfil": "supervisor",
            "equipe_filtro": "TODAS",
            "matricula": "SUP001",
            "legacy_logins": [],
            "legacy_names": ["Supervisor Operacional"],
        },
        {
            "nome": "Rafael Monteiro",
            "login": "admin",
            "senha": admin_password,
            "perfil": "admin",
            "equipe_filtro": "TODAS",
            "matricula": "ADM001",
            "legacy_logins": [],
            "legacy_names": ["Administrador Telefonia"],
        },
        {
            "nome": "Rafael Monteiro (Admin)",
            "login": "rafael.admin",
            "senha": admin_password,
            "perfil": "admin",
            "equipe_filtro": "TODAS",
            "matricula": "ADM002",
            "legacy_logins": [],
            "legacy_names": [],
        },
        {
            "nome": "Camila Duarte",
            "login": "camila.planejamento",
            "senha": os.getenv("WFM_PLAN_DEFAULT_PASSWORD", "plan123456"),
            "perfil": "planejamento_trafego",
            "equipe_filtro": "TODAS",
            "matricula": "PLF001",
            "legacy_logins": [],
            "legacy_names": [],
        },
    ]

    for item in users:
        existing = Usuarios.query.filter_by(login=item["login"]).first()
        if not existing and item["legacy_logins"]:
            for old_login in item["legacy_logins"]:
                legacy_user = Usuarios.query.filter_by(login=old_login).first()
                if legacy_user:
                    legacy_user.login = item["login"]
                    legacy_user.nome = item["nome"]
                    existing = legacy_user
                    db.session.commit()
                    print(f"[✓] Usuário '{old_login}' atualizado para '{item['login']}' ({item['nome']}).")
                    break

        if not existing:
            matricula_val = item["matricula"]
            if matricula_val and Usuarios.query.filter_by(matricula=matricula_val).first():
                matricula_val = None
            new_user = Usuarios(
                nome=item["nome"],
                login=item["login"],
                senha=generate_password_hash(item["senha"]),
                perfil=item["perfil"],
                equipe_filtro=item["equipe_filtro"],
                matricula=matricula_val,
                primeiro_login=False,
                force_reset=False,
            )
            db.session.add(new_user)
            db.session.commit()
            print(f"[✓] Usuário '{item['login']}' criado com sucesso (perfil: {item['perfil']}).")
        else:
            changed = False
            if existing.nome in item["legacy_names"]:
                existing.nome = item["nome"]
                changed = True
            if existing.force_reset:
                existing.force_reset = False
                changed = True
            if changed:
                db.session.commit()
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
        ("1001", "Ana Paula Costa", "OP1001", "ana.costa", "atendimento_n1", "Atendimento N1", time(8, 0), time(14, 20), "06:20"),
        ("1002", "Bruno Henrique Lima", "OP1002", "bruno.lima", "atendimento_n1,suporte_n2", "Atendimento N1", time(8, 0), time(14, 20), "06:20"),
        ("1003", "Carla Mendes Souza", "OP1003", "carla.souza", "atendimento_n1", "Atendimento N1", time(9, 0), time(15, 20), "06:20"),
        ("1004", "Diego Ferreira Alves", "OP1004", "diego.alves", "suporte_n2,retencao", "Suporte Técnico N2", time(12, 0), time(18, 20), "06:20"),
    ]
    for ramal, display_name, matricula, login_user, queues, celula, ent_t, sai_t, carga_h in ramais_seed:
        user_obj = Usuarios.query.filter_by(login=login_user).first() if login_user else None
        existing_ramal = TelefoniaRamais.query.filter_by(ramal=ramal).first()
        if not existing_ramal:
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
        else:
            if not existing_ramal.display_name or existing_ramal.display_name.startswith(("Operador WebRTC", "Operador 10")):
                existing_ramal.display_name = display_name
            if user_obj and not existing_ramal.usuario_id:
                existing_ramal.usuario_id = user_obj.id
            if matricula and not existing_ramal.matricula:
                existing_ramal.matricula = matricula

        existing_func = Funcionarios.query.filter_by(matricula=matricula).first()
        if not existing_func:
            db.session.add(
                Funcionarios(
                    matricula=matricula,
                    nome_completo=display_name,
                    status_atual="Ativo",
                    cargo="Operador de Atendimento",
                    supervisor="Mariana Ribeiro",
                    coordenador="Rafael Monteiro",
                    equipe="Operação Telefonia",
                    celula=celula,
                    canal="Receptivo",
                    ramal=ramal,
                    login_xcally=ramal,
                    horario_entrada=ent_t,
                    horario_saida=sai_t,
                    carga_horaria=carga_h,
                    queue=queues,
                )
            )
        else:
            if existing_func.nome_completo and existing_func.nome_completo.startswith("Operador WebRTC"):
                existing_func.nome_completo = display_name
            if not existing_func.ramal:
                existing_func.ramal = ramal
                existing_func.login_xcally = ramal
            if not existing_func.canal or existing_func.canal == "Voz WebRTC":
                existing_func.canal = "Receptivo"
            if not existing_func.horario_entrada:
                existing_func.horario_entrada = ent_t
                existing_func.horario_saida = sai_t
                existing_func.carga_horaria = carga_h
            if not existing_func.queue:
                existing_func.queue = queues

    # Garante também Supervisores e Staff cadastrados no RH para filtros e estudos
    leadership_rh = [
        ("SUP001", "Mariana Ribeiro", "Supervisor de Atendimento", "Atendimento N1", "Operação Telefonia", "Receptivo", "Mariana Ribeiro", "Rafael Monteiro", time(8, 0), time(17, 48), "08:48"),
        ("ADM001", "Rafael Monteiro", "Coordenador de Operações", "Gestão", "Staff / Gestão", "Gestão", None, "Rafael Monteiro", time(8, 0), time(17, 48), "08:48"),
        ("PLF001", "Camila Duarte", "Analista de Planejamento WFM", "Planejamento & Tráfego", "Staff / Planejamento", "Gestão", None, "Rafael Monteiro", time(9, 0), time(18, 0), "09:00"),
    ]
    for mat, nome_comp, cargo_rh, celula_rh, eq_rh, canal_rh, sup_rh, coord_rh, ent_t, sai_t, carga_h in leadership_rh:
        if not Funcionarios.query.filter_by(matricula=mat).first():
            db.session.add(
                Funcionarios(
                    matricula=mat,
                    nome_completo=nome_comp,
                    status_atual="Ativo",
                    cargo=cargo_rh,
                    celula=celula_rh,
                    equipe=eq_rh,
                    canal=canal_rh,
                    supervisor=sup_rh,
                    coordenador=coord_rh,
                    horario_entrada=ent_t,
                    horario_saida=sai_t,
                    carga_horaria=carga_h,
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

    if not TelefoniaConfig.query.filter_by(chave="default").first():
        db.session.add(
            TelefoniaConfig(
                chave="default",
                transfer_mode="ambos",
                transfer_targets="ambos",
                transfer_queue_announce_enabled=True,
            )
        )

    # Garante permissao de gestao de usuarios para Admin e Planejamento no backend
    for prof, perm, sub in (
        ("admin", "usuarios", "gerenciar"),
        ("admin", "usuarios", "encerrar_sessoes"),
        ("planejamento_trafego", "usuarios", "gerenciar"),
        ("planejamento_trafego", "usuarios", "encerrar_sessoes"),
    ):
        if not PermissaoPerfil.query.filter_by(perfil=prof, permissao=perm, subpermissao=sub).first():
            db.session.add(PermissaoPerfil(perfil=prof, permissao=perm, subpermissao=sub, permitido=True))

    db.session.commit()
    _backfill_missing_extensions()
    try:
        from services.telephony_service import sync_asterisk_custom_configs
        sync_asterisk_custom_configs(reload_ami=os.path.exists("/.dockerenv"))
    except Exception as exc:
        print(f"[!] Aviso ao sincronizar configuracoes do Asterisk na inicializacao: {exc}", flush=True)
    print("[✓] Filas, pausas e ramais WebRTC base inicializados com sucesso.")


def _backfill_missing_extensions():
    """Garante ramal automatico (com ligacao interna bloqueada por padrao) para usuarios e ativos sem ramal."""
    from services.telephony_service import get_next_free_extension, sync_collaborator_bindings

    created_count = 0
    for u in Usuarios.query.order_by(Usuarios.id).all():
        perfil_val = str(u.perfil or "").strip().lower()
        if perfil_val == "tv":
            continue

        mat = str(u.matricula or "").strip() or None
        existing = TelefoniaRamais.query.filter_by(usuario_id=u.id).first()
        if not existing and mat:
            existing = TelefoniaRamais.query.filter_by(matricula=mat).first()
            if existing and not existing.usuario_id:
                existing.usuario_id = u.id
        if existing:
            continue

        func_obj = Funcionarios.query.filter_by(matricula=mat).first() if mat else None
        candidate = None
        if func_obj and func_obj.ramal:
            raw_func_ramal = str(func_obj.ramal).strip()
            if raw_func_ramal and not TelefoniaRamais.query.filter_by(ramal=raw_func_ramal).first():
                candidate = raw_func_ramal
        if not candidate:
            candidate = get_next_free_extension()

        sync_collaborator_bindings(
            usuario=u,
            funcionario=func_obj,
            ramal_number=candidate,
            queues=(["atendimento_n1"] if perfil_val == "operador" else []),
            criar_no_rh=False,
            nome_completo=u.nome,
            matricula=mat,
            perfil=perfil_val or "operador",
            allow_internal_calls=False,
            reload_ami=False,
        )
        created_count += 1

    for func_obj in Funcionarios.query.filter(Funcionarios.status_atual == "Ativo").order_by(Funcionarios.id).all():
        cargo_lower = str(func_obj.cargo or "").lower()
        if "tv" in cargo_lower or "visualizador" in cargo_lower:
            continue
        mat = str(func_obj.matricula or "").strip() or None
        if mat and TelefoniaRamais.query.filter_by(matricula=mat).first():
            continue
        if func_obj.ramal and TelefoniaRamais.query.filter_by(ramal=str(func_obj.ramal).strip()).first():
            continue

        perfil_cargo = "operador" if "operador" in cargo_lower else ("supervisor" if "supervisor" in cargo_lower else "staff")
        candidate = str(func_obj.ramal or "").strip() or get_next_free_extension()
        sync_collaborator_bindings(
            funcionario=func_obj,
            ramal_number=candidate,
            queues=func_obj.queue if func_obj.queue else ([] if perfil_cargo != "operador" else ["atendimento_n1"]),
            criar_no_rh=False,
            nome_completo=func_obj.nome_completo,
            matricula=mat,
            perfil=perfil_cargo,
            allow_internal_calls=False,
            reload_ami=False,
        )
        created_count += 1

    if created_count:
        db.session.commit()
        print(f"[✓] {created_count} ramal(is) preenchido(s) automaticamente para cadastros existentes (internas bloqueadas ate liberacao do Admin).")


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
