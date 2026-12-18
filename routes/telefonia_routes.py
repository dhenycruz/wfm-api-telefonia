"""
Rotas canônicas de Telefonia WebRTC + Asterisk AMI + Estação de Operador.
Substitui o legado XCally e remove nomes fixos MDS/MESP preservando contratos WFM.
"""

from __future__ import annotations

import os
from flask import Blueprint, g, jsonify, request

from config import Config
from database.connection import db
from database.models import FilasTelefonia, TelefoniaFilasConfig, TelefoniaRamais
from services.ami_client import AmiError
from services.auth_middleware import require_profiles
from services.telephony_service import (
    check_system_health,
    get_live_active_calls,
    get_live_agents_payload,
    get_live_queues,
    get_station_payload,
    open_ami_client,
    resolve_user_extension,
)

telefonia_bp = Blueprint("telefonia_bp", __name__)


def _is_manager() -> bool:
    perfil = (getattr(g, "perfil", None) or "").strip().lower()
    return perfil in ("dev", "admin", "administrador", "supervisor", "coordenacao", "gerencial", "planejamento_trafego")


@telefonia_bp.route("/health", methods=["GET"])
@telefonia_bp.route("/telefonia/health", methods=["GET"])
def telefonia_health():
    status = check_system_health()
    code = 200 if status["database"]["ok"] else 503
    return jsonify(status), code


@telefonia_bp.route("/telefonia/filas", methods=["GET"])
def listar_filas_telefonia():
    servidor = request.args.get("servidor")
    return jsonify(get_live_queues(servidor=servidor)), 200


@telefonia_bp.route("/telefonia/filas", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def cadastrar_fila_telefonia():
    data = request.get_json(silent=True) or {}
    codigo = (data.get("codigo") or "").strip().lower()
    nome = (data.get("nome_exibicao") or data.get("name") or "").strip()
    asterisk_queue = (data.get("asterisk_queue") or codigo).strip()
    if not codigo or not nome:
        return jsonify({"erro": "Campos 'codigo' e 'nome_exibicao' são obrigatórios."}), 400

    if TelefoniaFilasConfig.query.filter_by(codigo=codigo).first():
        return jsonify({"erro": f"Fila '{codigo}' já existe."}), 409

    cfg = TelefoniaFilasConfig(
        codigo=codigo,
        nome_exibicao=nome,
        descricao=data.get("descricao") or nome,
        asterisk_queue=asterisk_queue,
        strategy=data.get("strategy") or "rrmemory",
        timeout=int(data.get("timeout") or 20),
        service_level_seconds=int(data.get("service_level_seconds") or 20),
        canal=data.get("canal") or "voz",
        ativo=True,
    )
    db.session.add(cfg)
    db.session.flush()

    fila_rt = FilasTelefonia(
        id=cfg.id + 100,
        servidor=Config.ASTERISK_SERVER_NAME,
        name=nome,
        description=cfg.descricao,
        strategy=cfg.strategy,
        type="voice",
        timeout=cfg.timeout,
        paused=0,
        loggedindb=0,
        loggedin=0,
        available=0,
        waiting=0,
        talking=0,
        abandoned=0,
        answered=0,
        sumbillable=0,
        sumholdtime=0,
        total=0,
    )
    db.session.add(fila_rt)
    db.session.commit()
    return jsonify(cfg.to_dict()), 201


@telefonia_bp.route("/telefonia/agentes", methods=["GET"])
def listar_agentes_telefonia():
    return jsonify(get_live_agents_payload()), 200


@telefonia_bp.route("/telefonia/chamadas-ativas", methods=["GET"])
def listar_chamadas_ativas():
    calls = get_live_active_calls()
    return jsonify({"count": len(calls), "rows": calls}), 200


@telefonia_bp.route("/telefonia/ramais", methods=["GET"])
@require_profiles("admin", "administrador", "supervisor", "coordenacao", "gerencial", "planejamento_trafego")
def listar_ramais():
    ramais = TelefoniaRamais.query.order_by(TelefoniaRamais.ramal).all()
    return jsonify([r.to_dict(include_secret=False) for r in ramais]), 200


@telefonia_bp.route("/telefonia/ramais", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def criar_ou_atualizar_ramal():
    data = request.get_json(silent=True) or {}
    ramal = str(data.get("ramal") or "").strip()
    if not ramal:
        return jsonify({"erro": "Campo 'ramal' é obrigatório."}), 400

    existing = TelefoniaRamais.query.filter_by(ramal=ramal).first()
    queues = data.get("queues")
    if isinstance(queues, list):
        queues_str = ",".join(str(q).strip() for q in queues if str(q).strip())
    else:
        queues_str = str(queues or "atendimento_n1")

    if existing:
        if "display_name" in data:
            existing.display_name = data["display_name"]
        if "sip_secret" in data and data["sip_secret"]:
            existing.sip_secret = str(data["sip_secret"])
        if "matricula" in data:
            existing.matricula = data["matricula"]
        if "usuario_id" in data:
            existing.usuario_id = data["usuario_id"]
        if "queues" in data:
            existing.queues = queues_str
        if "ativo" in data:
            existing.ativo = bool(data["ativo"])
        db.session.commit()
        return jsonify(existing.to_dict(include_secret=False)), 200

    novo = TelefoniaRamais(
        ramal=ramal,
        sip_username=str(data.get("sip_username") or ramal).strip(),
        sip_secret=str(data.get("sip_secret") or os.getenv("ASTERISK_SIP_DEFAULT_SECRET", "AvlisSip2026!")),
        display_name=data.get("display_name") or f"Operador {ramal}",
        webrtc_enabled=bool(data.get("webrtc_enabled", True)),
        matricula=data.get("matricula"),
        usuario_id=data.get("usuario_id"),
        queues=queues_str,
        ativo=True,
    )
    db.session.add(novo)
    db.session.commit()
    return jsonify(novo.to_dict(include_secret=False)), 201


@telefonia_bp.route("/telefonia/estacao", methods=["GET"])
def obter_estacao_operador():
    """Retorna credenciais WebRTC/SIP e ICE servers da estação do usuário autenticado."""
    ramal_param = request.args.get("ramal") if _is_manager() else None
    station = get_station_payload(g.usuario, ramal_override=ramal_param)
    if not station:
        return jsonify({"erro": "Nenhum ramal WebRTC vinculado a este usuário."}), 404
    return jsonify(station), 200


@telefonia_bp.route("/telefonia/operador/login", methods=["POST"])
def operador_entrar_filas():
    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    queues = data.get("queues") or [q.strip() for q in (ramal_cfg.queues or "atendimento_n1").split(",") if q.strip()]
    interface = f"PJSIP/{ramal_cfg.ramal}"
    member_name = getattr(g.usuario, "nome", None) or ramal_cfg.display_name or ramal_cfg.ramal

    try:
        with open_ami_client() as ami:
            responses = {}
            for q in queues:
                responses[q] = ami.queue_add(queue=q, interface=interface, member_name=member_name, paused=False)
        return jsonify({"mensagem": "Operador logado nas filas.", "ramal": ramal_cfg.ramal, "queues": queues, "ami": responses}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/operador/logout", methods=["POST"])
def operador_sair_filas():
    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    queues = data.get("queues") or [q.strip() for q in (ramal_cfg.queues or "atendimento_n1").split(",") if q.strip()]
    interface = f"PJSIP/{ramal_cfg.ramal}"

    try:
        with open_ami_client() as ami:
            responses = {}
            for q in queues:
                responses[q] = ami.queue_remove(queue=q, interface=interface)
        return jsonify({"mensagem": "Operador deslogado das filas.", "ramal": ramal_cfg.ramal, "queues": queues, "ami": responses}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/operador/pausa", methods=["POST"])
def operador_pausar():
    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    motivo = (data.get("motivo") or data.get("reason") or "Pausa").strip()
    queue = data.get("queue")
    interface = f"PJSIP/{ramal_cfg.ramal}"

    try:
        with open_ami_client() as ami:
            resp = ami.queue_pause(interface=interface, paused=True, reason=motivo, queue=queue)
        return jsonify({"mensagem": "Pausa acionada.", "ramal": ramal_cfg.ramal, "motivo": motivo, "ami": resp}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/operador/despausar", methods=["POST"])
def operador_despausar():
    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    queue = data.get("queue")
    interface = f"PJSIP/{ramal_cfg.ramal}"

    try:
        with open_ami_client() as ami:
            resp = ami.queue_pause(interface=interface, paused=False, reason="Disponível", queue=queue)
        return jsonify({"mensagem": "Operador disponível.", "ramal": ramal_cfg.ramal, "ami": resp}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/operador/discar", methods=["POST"])
def operador_discar():
    data = request.get_json(silent=True) or {}
    destino = str(data.get("destino") or "").strip()
    if not destino:
        return jsonify({"erro": "Campo 'destino' é obrigatório."}), 400

    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    try:
        with open_ami_client() as ami:
            resp = ami.originate(
                channel=f"PJSIP/{ramal_cfg.ramal}",
                exten=destino,
                context=data.get("context") or "from-internal",
                caller_id=f'"{ramal_cfg.display_name or ramal_cfg.ramal}" <{ramal_cfg.ramal}>',
            )
        return jsonify({"mensagem": "Discagem iniciada.", "ramal": ramal_cfg.ramal, "destino": destino, "ami": resp}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao iniciar chamada na AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/operador/desligar", methods=["POST"])
def operador_desligar():
    data = request.get_json(silent=True) or {}
    channel = str(data.get("channel") or "").strip()
    if not channel:
        return jsonify({"erro": "Campo 'channel' é obrigatório."}), 400

    try:
        with open_ami_client() as ami:
            resp = ami.hangup(channel=channel)
        return jsonify({"mensagem": "Chamada encerrada.", "channel": channel, "ami": resp}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao encerrar canal na AMI: {exc}"}), 503
