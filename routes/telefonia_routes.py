"""
Rotas canônicas de Telefonia WebRTC + Asterisk AMI + Estação de Operador.
Substitui o legado XCally e remove nomes fixos MDS/MESP preservando contratos WFM.
"""

from __future__ import annotations

import os
import re
import time
from flask import Blueprint, g, jsonify, request, send_file

from config import Config
from database.connection import db
from database.models import (
    FilasTelefonia,
    Funcionarios,
    TelefoniaFilasConfig,
    TelefoniaPausasConfig,
    TelefoniaRamais,
    Usuarios,
)
from services.ami_client import AmiError
from services.auth_middleware import require_profiles
from services.telephony_service import (
    check_system_health,
    clear_supervisor_queue_hold,
    deactivate_queue_cleanup,
    emit_telephony_socket,
    enrich_user_dict,
    filter_active_queue_codes,
    find_inactive_queue_codes,
    generate_queue_announce_audios,
    generate_ura_auto_audio,
    get_active_queue_codes,
    get_live_active_calls,
    get_live_agents_payload,
    get_live_pauses,
    get_live_queues,
    get_next_queue_extension,
    get_queue_announce_sounds_status,
    get_redis_agent_state,
    get_station_payload,
    get_team_extensions_summary,
    get_telephony_transfer_config,
    get_transfer_targets_payload,
    get_ura_automation_options,
    get_ura_sounds_status,
    is_ramal_webrtc_registered,
    is_supervisor_queue_hold_active,
    normalize_queue_max_wait_seconds,
    open_ami_client,
    parse_queue_codes,
    resolve_default_active_queue_csv,
    resolve_queue_announce_sound_file,
    resolve_transfer_destination,
    resolve_ura_sound_file,
    resolve_user_extension,
    restore_ura_sound,
    save_ura_sound,
    set_supervisor_queue_hold,
    sync_asterisk_custom_configs,
    sync_collaborator_bindings,
    update_agent_redis_optimistic,
    update_telephony_transfer_config,
    CONSULT_DIAL_PREFIX,
)

telefonia_bp = Blueprint("telefonia_bp", __name__)


def _is_manager() -> bool:
    perfil = (getattr(g, "perfil", None) or "").strip().lower()
    return perfil in ("dev", "admin", "administrador", "supervisor", "coordenacao", "gerencial", "planejamento_trafego")


def _is_admin() -> bool:
    perfil = (getattr(g, "perfil", None) or "").strip().lower()
    return perfil in ("dev", "admin", "administrador")


def _is_internal_extension_target(destino: str) -> bool:
    clean = str(destino or "").strip()
    if not re.fullmatch(r"\d{3,5}", clean):
        return False
    is_queue_ext = TelefoniaFilasConfig.query.filter_by(ramal_acesso=clean, ativo=True).first() is not None
    return not is_queue_ext


def _ami_succeeded(resp: object) -> bool:
    return isinstance(resp, dict) and str(resp.get("Response") or "").strip().lower() == "success"


def _ami_queue_add_ok(resp: object) -> bool:
    if _ami_succeeded(resp):
        return True
    msg = str(resp.get("Message") or "").lower() if isinstance(resp, dict) else ""
    return "already there" in msg or "already in queue" in msg


def _apply_operator_queues_ami(
    ramal_cfg: TelefoniaRamais,
    target_queues: list[str],
    prev_queues: list[str] | None = None,
    status_registro: str | None = None,
) -> dict[str, object]:
    """Adiciona (e opcionalmente remove) o ramal nas filas do Asterisk e valida resposta da AMI."""
    interface = f"PJSIP/{ramal_cfg.ramal}"
    member_name = ramal_cfg.display_name or ramal_cfg.ramal
    live = get_redis_agent_state(ramal_cfg.ramal)
    was_paused = bool(live and live.get("online") and live.get("globalStatus") == "pause")
    prev_pause_type = (live.get("pauseType") if live else None) if was_paused else None

    ami_result: dict[str, object] = {}
    failed_messages: list[str] = []
    with open_ami_client() as ami:
        for q in prev_queues or []:
            if q not in target_queues:
                ami_result[f"remove:{q}"] = ami.queue_remove(queue=q, interface=interface)
        for q in target_queues:
            resp = ami.queue_add(queue=q, interface=interface, member_name=member_name, paused=was_paused)
            ami_result[f"add:{q}"] = resp
            if not _ami_queue_add_ok(resp):
                err_txt = str((resp or {}).get("Message") or "erro ao adicionar na fila") if isinstance(resp, dict) else "erro AMI"
                failed_messages.append(f"{q}: {err_txt}")
            elif was_paused and prev_pause_type:
                ami.queue_pause(interface=interface, paused=True, reason=prev_pause_type, queue=q)

    if failed_messages and len(failed_messages) == len(target_queues):
        raise ValueError("; ".join(failed_messages))

    connected_queues = [
        q for q in target_queues
        if _ami_queue_add_ok(ami_result.get(f"add:{q}"))
    ]
    if connected_queues:
        clear_supervisor_queue_hold(ramal_cfg.ramal)
    update_agent_redis_optimistic(
        ramal_cfg.ramal,
        online=bool(connected_queues),
        global_status="pause" if (connected_queues and was_paused) else ("idle" if connected_queues else "offline"),
        pause_type=prev_pause_type if (connected_queues and was_paused) else None,
        active_queues=connected_queues,
        status_registro=status_registro,
        emit_socket=True,
    )
    return ami_result


@telefonia_bp.route("/health", methods=["GET"])
@telefonia_bp.route("/telefonia/health", methods=["GET"])
def telefonia_health():
    status = check_system_health()
    code = 200 if status["database"]["ok"] else 503
    return jsonify(status), code


@telefonia_bp.route("/telefonia/filas", methods=["GET"])
def listar_filas_telefonia():
    servidor = request.args.get("servidor")
    include_inactive = request.args.get("include_inactive") in ("1", "true", "True")
    return jsonify(get_live_queues(servidor=servidor, include_inactive=include_inactive)), 200


@telefonia_bp.route("/telefonia/filas", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def cadastrar_fila_telefonia():
    data = request.get_json(silent=True) or {}
    codigo = (data.get("codigo") or "").strip().lower().replace(" ", "_")
    nome = (data.get("nome_exibicao") or data.get("name") or "").strip()
    asterisk_queue = (data.get("asterisk_queue") or codigo).strip().lower().replace(" ", "_")
    if not codigo or not nome:
        return jsonify({"erro": "Campos 'codigo' e 'nome_exibicao' são obrigatórios."}), 400

    if TelefoniaFilasConfig.query.filter_by(codigo=codigo).first():
        return jsonify({"erro": f"Fila '{codigo}' já existe."}), 409

    ramal_acesso = str(data.get("ramal_acesso") or "").strip() or get_next_queue_extension()
    try:
        max_wait_seconds = normalize_queue_max_wait_seconds(data.get("max_wait_seconds"))
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400

    cfg = TelefoniaFilasConfig(
        codigo=codigo,
        nome_exibicao=nome,
        descricao=data.get("descricao") or nome,
        asterisk_queue=asterisk_queue,
        ramal_acesso=ramal_acesso,
        strategy=data.get("strategy") or "rrmemory",
        timeout=int(data.get("timeout") or 20),
        service_level_seconds=int(data.get("service_level_seconds") or 20),
        max_wait_seconds=max_wait_seconds,
        canal=data.get("canal") or "voz",
        ativo=bool(data.get("ativo", True)),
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
    sync_result = sync_asterisk_custom_configs(reload_ami=True)
    payload = cfg.to_dict()
    payload["asterisk_sync"] = sync_result
    return jsonify(payload), 201


@telefonia_bp.route("/telefonia/filas/<int:fila_id>", methods=["PUT", "PATCH"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def atualizar_fila_telefonia(fila_id: int):
    cfg = TelefoniaFilasConfig.query.get(fila_id)
    if not cfg:
        return jsonify({"erro": "Fila não encontrada."}), 404

    data = request.get_json(silent=True) or {}
    if "nome_exibicao" in data or "name" in data:
        novo_nome = (data.get("nome_exibicao") or data.get("name") or "").strip()
        if novo_nome:
            cfg.nome_exibicao = novo_nome
    if "descricao" in data:
        cfg.descricao = (data.get("descricao") or "").strip() or cfg.nome_exibicao
    if "ramal_acesso" in data:
        cfg.ramal_acesso = str(data.get("ramal_acesso") or "").strip() or None
    if "strategy" in data and data["strategy"]:
        cfg.strategy = str(data["strategy"]).strip()
    if "timeout" in data and data["timeout"] is not None:
        cfg.timeout = int(data["timeout"])
    if "service_level_seconds" in data and data["service_level_seconds"] is not None:
        cfg.service_level_seconds = int(data["service_level_seconds"])
    if "max_wait_seconds" in data:
        try:
            cfg.max_wait_seconds = normalize_queue_max_wait_seconds(data.get("max_wait_seconds"))
        except ValueError as exc:
            return jsonify({"erro": str(exc)}), 400
    was_active = bool(cfg.ativo)
    if "ativo" in data:
        cfg.ativo = bool(data["ativo"])
    if was_active and not cfg.ativo:
        deactivate_queue_cleanup(cfg)

    db.session.commit()
    sync_asterisk_custom_configs(reload_ami=True)
    return jsonify(cfg.to_dict()), 200


@telefonia_bp.route("/telefonia/filas/<int:fila_id>", methods=["DELETE"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def desativar_fila_telefonia(fila_id: int):
    cfg = TelefoniaFilasConfig.query.get(fila_id)
    if not cfg:
        return jsonify({"erro": "Fila não encontrada."}), 404
    cfg.ativo = False
    deactivate_queue_cleanup(cfg)
    db.session.commit()
    sync_asterisk_custom_configs(reload_ami=True)
    return jsonify({"mensagem": "Fila desativada.", "id": fila_id}), 200


@telefonia_bp.route("/telefonia/pausas", methods=["GET"])
def listar_pausas_telefonia():
    include_inactive = _is_manager() and request.args.get("include_inactive") in ("1", "true", "True")
    return jsonify(get_live_pauses(include_inactive=include_inactive)), 200


@telefonia_bp.route("/telefonia/pausas", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def cadastrar_pausa_telefonia():
    data = request.get_json(silent=True) or {}
    nome = (data.get("nome") or "").strip()
    codigo = (data.get("codigo") or nome).strip().lower().replace(" ", "_")
    codigo = "".join(ch for ch in codigo if ch.isalnum() or ch in ("_", "-"))
    if not nome or not codigo:
        return jsonify({"erro": "Campo 'nome' é obrigatório."}), 400
    if TelefoniaPausasConfig.query.filter_by(codigo=codigo).first():
        return jsonify({"erro": f"Pausa com código '{codigo}' já existe."}), 409

    tempo_max = data.get("tempo_maximo_seg")
    pausa = TelefoniaPausasConfig(
        codigo=codigo,
        nome=nome,
        descricao=(data.get("descricao") or nome).strip(),
        tempo_maximo_seg=int(tempo_max) if tempo_max not in (None, "") else None,
        produtiva=bool(data.get("produtiva", False)),
        ativa=bool(data.get("ativa", True)),
        ordem=int(data.get("ordem") or 0),
    )
    db.session.add(pausa)
    db.session.commit()
    return jsonify(pausa.to_dict()), 201


@telefonia_bp.route("/telefonia/pausas/<int:pausa_id>", methods=["PUT", "PATCH"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def atualizar_pausa_telefonia(pausa_id: int):
    pausa = TelefoniaPausasConfig.query.get(pausa_id)
    if not pausa:
        return jsonify({"erro": "Pausa não encontrada."}), 404
    data = request.get_json(silent=True) or {}
    if "nome" in data and str(data["nome"]).strip():
        pausa.nome = str(data["nome"]).strip()
    if "descricao" in data:
        pausa.descricao = (data.get("descricao") or "").strip() or pausa.nome
    if "tempo_maximo_seg" in data:
        val = data.get("tempo_maximo_seg")
        pausa.tempo_maximo_seg = int(val) if val not in (None, "") else None
    if "produtiva" in data:
        pausa.produtiva = bool(data["produtiva"])
    if "ativa" in data:
        pausa.ativa = bool(data["ativa"])
    if "ordem" in data and data["ordem"] is not None:
        pausa.ordem = int(data["ordem"])
    db.session.commit()
    return jsonify(pausa.to_dict()), 200


@telefonia_bp.route("/telefonia/pausas/<int:pausa_id>", methods=["DELETE"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def remover_pausa_telefonia(pausa_id: int):
    pausa = TelefoniaPausasConfig.query.get(pausa_id)
    if not pausa:
        return jsonify({"erro": "Pausa não encontrada."}), 404
    pausa.ativa = False
    db.session.commit()
    return jsonify({"mensagem": "Pausa desativada.", "id": pausa_id}), 200


@telefonia_bp.route("/telefonia/usuarios-opcoes", methods=["GET"])
@require_profiles("admin", "administrador", "supervisor", "coordenacao", "gerencial", "planejamento_trafego")
def listar_usuarios_telefonia():
    users = Usuarios.query.order_by(Usuarios.nome).all()
    active_codes = get_active_queue_codes()
    ramais_all = TelefoniaRamais.query.all()
    ramais_by_uid = {r.usuario_id: r for r in ramais_all if r.usuario_id}
    ramais_by_mat = {str(r.matricula).strip(): r for r in ramais_all if r.matricula}
    funcs_by_mat = {str(f.matricula).strip(): f for f in Funcionarios.query.all() if f.matricula}
    return jsonify([
        enrich_user_dict(u, ramais_by_uid, ramais_by_mat, funcs_by_mat, active_codes=active_codes)
        for u in users
    ]), 200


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
    active_codes = get_active_queue_codes()
    users_by_id = {u.id: u for u in Usuarios.query.all()}
    result = []
    for r in ramais:
        item = r.to_dict(include_secret=False)
        item["queues"] = filter_active_queue_codes(item.get("queues"), active_codes=active_codes)
        u = users_by_id.get(r.usuario_id) if r.usuario_id else None
        item["usuario_nome"] = u.nome if u else None
        item["usuario_login"] = u.login if u else None
        result.append(item)
    return jsonify(result), 200


@telefonia_bp.route("/telefonia/ramais/<int:ramal_id>", methods=["PUT", "PATCH"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def atualizar_ramal(ramal_id: int):
    ramal_cfg = TelefoniaRamais.query.get(ramal_id)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não encontrado."}), 404

    data = request.get_json(silent=True) or {}
    if "allow_internal_calls" in data and not _is_admin():
        return jsonify({"erro": "Somente o administrador pode alterar a permissão de ligações internas."}), 403
    if "display_name" in data:
        ramal_cfg.display_name = data["display_name"]
    if "sip_secret" in data and data["sip_secret"]:
        ramal_cfg.sip_secret = str(data["sip_secret"])
    if "matricula" in data:
        ramal_cfg.matricula = data["matricula"] or None
    if "usuario_id" in data:
        ramal_cfg.usuario_id = int(data["usuario_id"]) if data["usuario_id"] not in (None, "") else None
    if "queues" in data:
        inactive_queues = find_inactive_queue_codes(data.get("queues"))
        if inactive_queues:
            return jsonify({"erro": f"Não é permitido vincular filas inativas: {', '.join(inactive_queues)}."}), 400
        ramal_cfg.queues = ",".join(parse_queue_codes(data.get("queues")))
    if "webrtc_enabled" in data:
        ramal_cfg.webrtc_enabled = bool(data["webrtc_enabled"])
    if "allow_internal_calls" in data:
        ramal_cfg.allow_internal_calls = bool(data["allow_internal_calls"])
    if "ativo" in data:
        ramal_cfg.ativo = bool(data["ativo"])

    db.session.flush()
    sync_collaborator_bindings(
        usuario=db.session.get(Usuarios, ramal_cfg.usuario_id) if ramal_cfg.usuario_id else None,
        ramal_number=ramal_cfg.ramal,
        queues=ramal_cfg.queues,
        criar_no_rh=bool(data.get("criar_no_rh", False)),
        nome_completo=ramal_cfg.display_name,
        matricula=ramal_cfg.matricula,
        reload_ami=False,
    )
    db.session.commit()
    sync_asterisk_custom_configs(reload_ami=True)

    live_before = get_redis_agent_state(ramal_cfg.ramal)
    is_registered = is_ramal_webrtc_registered(ramal_cfg)
    should_apply_live = (
        (bool(data.get("aplicar_agora", False)) and is_registered)
        or bool(live_before and live_before.get("online"))
    )
    payload = ramal_cfg.to_dict(include_secret=False)
    payload["queues"] = filter_active_queue_codes(ramal_cfg.queues)
    if should_apply_live and ramal_cfg.ativo:
        clean_queues = filter_active_queue_codes(ramal_cfg.queues)
        try:
            _apply_operator_queues_ami(ramal_cfg, clean_queues)
            payload["connected_live"] = bool(clean_queues)
        except (AmiError, OSError, ValueError) as exc:
            payload["ami_warning"] = str(exc)
    elif bool(data.get("aplicar_agora", False)) and not is_registered:
        payload["connected_live"] = False
        payload["pending_webrtc"] = bool(payload["queues"])

    if "allow_internal_calls" in data:
        emit_telephony_socket(
            "station_permission_change",
            {"ramal": ramal_cfg.ramal, "allow_internal_calls": bool(ramal_cfg.allow_internal_calls)},
        )
    return jsonify(payload), 200


@telefonia_bp.route("/telefonia/ramais/<int:ramal_id>/ligacao-interna", methods=["PUT", "PATCH"])
@require_profiles("admin", "administrador")
def atualizar_permissao_ligacao_interna(ramal_id: int):
    ramal_cfg = TelefoniaRamais.query.get(ramal_id)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não encontrado."}), 404

    data = request.get_json(silent=True) or {}
    allowed = bool(data.get("allow_internal_calls", not ramal_cfg.allow_internal_calls))
    ramal_cfg.allow_internal_calls = allowed
    db.session.commit()
    sync_asterisk_custom_configs(reload_ami=True)
    emit_telephony_socket(
        "station_permission_change",
        {"ramal": ramal_cfg.ramal, "allow_internal_calls": allowed},
    )
    return jsonify(ramal_cfg.to_dict(include_secret=False)), 200


@telefonia_bp.route("/telefonia/ramais/<int:ramal_id>", methods=["DELETE"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def desativar_ramal(ramal_id: int):
    ramal_cfg = TelefoniaRamais.query.get(ramal_id)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não encontrado."}), 404
    ramal_cfg.ativo = False
    db.session.commit()
    sync_asterisk_custom_configs(reload_ami=True)
    return jsonify({"mensagem": "Ramal desativado.", "id": ramal_id}), 200


@telefonia_bp.route("/telefonia/ramais", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def criar_ou_atualizar_ramal():
    data = request.get_json(silent=True) or {}
    if "allow_internal_calls" in data and bool(data.get("allow_internal_calls")) and not _is_admin():
        return jsonify({"erro": "Somente o administrador pode conceder permissão para ligações internas."}), 403
    ramal = str(data.get("ramal") or "").strip()
    if not ramal:
        return jsonify({"erro": "Campo 'ramal' é obrigatório."}), 400

    existing = TelefoniaRamais.query.filter_by(ramal=ramal).first()
    if "queues" in data:
        inactive_queues = find_inactive_queue_codes(data.get("queues"))
        if inactive_queues:
            return jsonify({"erro": f"Não é permitido vincular filas inativas: {', '.join(inactive_queues)}."}), 400
        queues_str = ",".join(parse_queue_codes(data.get("queues")))
    else:
        queues_str = resolve_default_active_queue_csv()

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
        if "allow_internal_calls" in data and _is_admin():
            existing.allow_internal_calls = bool(data["allow_internal_calls"])
        if "ativo" in data:
            existing.ativo = bool(data["ativo"])
        db.session.flush()
        sync_collaborator_bindings(
            usuario=db.session.get(Usuarios, existing.usuario_id) if existing.usuario_id else None,
            ramal_number=existing.ramal,
            queues=existing.queues,
            criar_no_rh=bool(data.get("criar_no_rh", False)),
            nome_completo=existing.display_name,
            matricula=existing.matricula,
            reload_ami=False,
        )
        db.session.commit()
        sync_asterisk_custom_configs(reload_ami=True)
        return jsonify(existing.to_dict(include_secret=False)), 200

    novo = TelefoniaRamais(
        ramal=ramal,
        sip_username=str(data.get("sip_username") or ramal).strip(),
        sip_secret=str(data.get("sip_secret") or os.getenv("ASTERISK_SIP_DEFAULT_SECRET", "AvlisSip2026!")),
        display_name=data.get("display_name") or f"Ramal {ramal}",
        webrtc_enabled=bool(data.get("webrtc_enabled", True)),
        allow_internal_calls=bool(data.get("allow_internal_calls", False)) if _is_admin() else False,
        matricula=data.get("matricula"),
        usuario_id=data.get("usuario_id"),
        queues=queues_str,
        ativo=True,
    )
    db.session.add(novo)
    db.session.flush()
    sync_collaborator_bindings(
        usuario=db.session.get(Usuarios, novo.usuario_id) if novo.usuario_id else None,
        ramal_number=novo.ramal,
        queues=novo.queues,
        criar_no_rh=bool(data.get("criar_no_rh", False)),
        nome_completo=novo.display_name,
        matricula=novo.matricula,
        reload_ami=False,
    )
    db.session.commit()
    sync_asterisk_custom_configs(reload_ami=True)
    return jsonify(novo.to_dict(include_secret=False)), 201


@telefonia_bp.route("/telefonia/estacao", methods=["GET"])
def obter_estacao_operador():
    """Retorna credenciais WebRTC/SIP e ICE servers da estação do usuário autenticado."""
    ramal_param = request.args.get("ramal") if _is_manager() else None
    station = get_station_payload(
        g.usuario,
        ramal_override=ramal_param,
        session_id=getattr(g, "session_id", None),
    )
    if not station:
        return jsonify({"erro": "Nenhum ramal WebRTC vinculado a este usuário."}), 404
    return jsonify(station), 200


@telefonia_bp.route("/telefonia/operador/sincronizar-filas", methods=["POST"])
def operador_sincronizar_filas_vinculadas():
    """Reconecta automaticamente o ramal às filas já vinculadas pelo supervisor."""
    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao usuário."}), 404
    if not ramal_cfg.webrtc_enabled:
        return jsonify({"synced": False, "reason": "webrtc_disabled", "ramal": ramal_cfg.ramal, "queues": []}), 200

    assigned_queues = filter_active_queue_codes(ramal_cfg.queues)
    if not assigned_queues:
        return jsonify({"synced": False, "reason": "no_queues", "ramal": ramal_cfg.ramal, "queues": []}), 200

    session_id = getattr(g, "session_id", None)
    if is_supervisor_queue_hold_active(ramal_cfg.ramal, session_id):
        return jsonify(
            {
                "synced": False,
                "held_by_supervisor": True,
                "reason": "held_by_supervisor",
                "ramal": ramal_cfg.ramal,
                "queues": [],
                "mensagem": "Operador retirado manualmente da fila pelo supervisor nesta sessão.",
            }
        ), 200

    if ramal_cfg.status_registro != "registered":
        ramal_cfg.status_registro = "registered"
        db.session.commit()

    live = get_redis_agent_state(ramal_cfg.ramal)
    live_queues = [str(q).strip() for q in ((live or {}).get("activeQueues") or []) if str(q).strip()]
    already_synced = bool(live and live.get("online") and set(assigned_queues) == set(live_queues))
    if already_synced and not bool(data.get("force", False)):
        if str(live.get("status_registro") or "").strip().lower() != "registered":
            update_agent_redis_optimistic(ramal_cfg.ramal, status_registro="registered", emit_socket=True)
        return jsonify(
            {
                "synced": True,
                "already_active": True,
                "held_by_supervisor": False,
                "ramal": ramal_cfg.ramal,
                "queues": live_queues,
                "paused": live.get("globalStatus") == "pause",
            }
        ), 200

    try:
        responses = _apply_operator_queues_ami(ramal_cfg, assigned_queues, status_registro="registered")
        return jsonify(
            {
                "synced": True,
                "already_active": False,
                "held_by_supervisor": False,
                "ramal": ramal_cfg.ramal,
                "queues": assigned_queues,
                "ami": responses,
                "mensagem": "Operador conectado automaticamente às filas vinculadas.",
            }
        ), 200
    except ValueError as exc:
        return jsonify({"erro": f"Asterisk recusou entrada automática na fila: {exc}"}), 409
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/operador/login", methods=["POST"])
def operador_entrar_filas():
    if not _is_manager():
        return jsonify({"erro": "Somente o supervisor pode colocar ou alterar filas do operador."}), 403

    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal")
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    queues = data.get("queues") or [q.strip() for q in (ramal_cfg.queues or "atendimento_n1").split(",") if q.strip()]
    interface = f"PJSIP/{ramal_cfg.ramal}"
    member_name = ramal_cfg.display_name or ramal_cfg.ramal

    try:
        with open_ami_client() as ami:
            responses = {}
            for q in queues:
                responses[q] = ami.queue_add(queue=q, interface=interface, member_name=member_name, paused=False)
        update_agent_redis_optimistic(ramal_cfg.ramal, online=True, global_status="idle", active_queues=queues, emit_socket=True)
        return jsonify({"mensagem": "Operador logado nas filas.", "ramal": ramal_cfg.ramal, "queues": queues, "ami": responses}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/operador/logout", methods=["POST"])
def operador_sair_filas():
    if not _is_manager():
        return jsonify({"erro": "Somente o supervisor pode retirar operadores da fila."}), 403

    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal")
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
        update_agent_redis_optimistic(ramal_cfg.ramal, online=False, global_status="offline", active_queues=[], emit_socket=True)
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

    expected_matricula = (
        getattr(ramal_cfg, "matricula", None) or getattr(g.usuario, "matricula", None) or ""
    ).strip()
    if expected_matricula and not (_is_manager() and ramal_override):
        typed_matricula = str(data.get("matricula") or "").strip()
        if not typed_matricula:
            return jsonify({"erro": "Informe sua matrícula para confirmar a pausa."}), 400
        if typed_matricula.casefold() != expected_matricula.casefold():
            return jsonify({"erro": "Matrícula incorreta. Verifique sua matrícula para acionar a pausa."}), 403

    live = get_redis_agent_state(ramal_cfg.ramal)
    if live is not None and (not live.get("online") or not (live.get("activeQueues") or [])):
        return jsonify({"erro": "Operador fora das filas (deslogado). Aguarde o supervisor colocá-lo na fila."}), 409

    motivo = (data.get("motivo") or data.get("reason") or "Pausa").strip()
    queue = data.get("queue")
    interface = f"PJSIP/{ramal_cfg.ramal}"

    try:
        with open_ami_client() as ami:
            resp = ami.queue_pause(interface=interface, paused=True, reason=motivo, queue=queue)
        if not _ami_succeeded(resp):
            return jsonify({"erro": (resp or {}).get("Message") or "Operador fora das filas no Asterisk; pausa não aplicada."}), 409
        update_agent_redis_optimistic(ramal_cfg.ramal, online=True, global_status="pause", pause_type=motivo, emit_socket=True)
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

    live = get_redis_agent_state(ramal_cfg.ramal)
    queue = data.get("queue")
    interface = f"PJSIP/{ramal_cfg.ramal}"

    try:
        with open_ami_client() as ami:
            resp = ami.queue_pause(interface=interface, paused=False, reason="Disponível", queue=queue)
        if not _ami_succeeded(resp):
            msg = str((resp or {}).get("Message") or "")
            if "not found" in msg.lower() or (live is not None and not (live.get("activeQueues") or [])):
                update_agent_redis_optimistic(ramal_cfg.ramal, online=False, global_status="offline", active_queues=[], emit_socket=True)
                return jsonify({"mensagem": "Operador fora das filas; estado sincronizado como offline.", "ramal": ramal_cfg.ramal, "ami": resp}), 200
            return jsonify({"erro": msg or "Não foi possível retornar da pausa na AMI."}), 409
        update_agent_redis_optimistic(ramal_cfg.ramal, online=True, global_status="idle", emit_socket=True)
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

    if _is_internal_extension_target(destino) and not bool(ramal_cfg.allow_internal_calls):
        return jsonify({"erro": "Permissão para ligações internas não liberada pelo administrador."}), 403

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


def _find_agent_active_channel_and_peer(channels: list, ramal: str) -> tuple[str | None, str | None, str | None]:
    prefix = f"PJSIP/{ramal}-"

    def _bridge_of(ch: dict) -> str:
        return str(ch.get("BridgeId") or ch.get("Bridgeid") or "").strip()

    def _is_consult_ch(ch: dict) -> int:
        ctx = str(ch.get("Context") or "").strip().lower()
        ext = str(ch.get("Exten") or "").strip()
        return 1 if (ctx == "from-transfer-consult" or ext.startswith(CONSULT_DIAL_PREFIX)) else 0

    candidates = [
        ch
        for ch in channels or []
        if str(ch.get("Channel") or "").startswith(prefix) and _bridge_of(ch)
    ]
    if not candidates:
        candidates = [
            ch
            for ch in channels or []
            if str(ch.get("Channel") or "").startswith(prefix)
            and str(ch.get("ChannelStateDesc") or ch.get("ChannelState") or "").strip().lower()
            in ("up", "6", "ring", "ringing", "4", "5", "dialing")
        ]
    if not candidates:
        return None, None, None

    candidates.sort(key=lambda ch: (_is_consult_ch(ch), str(ch.get("Uniqueid") or "")))
    chosen = candidates[0]
    agent_ch = str(chosen.get("Channel") or "").strip()
    bridge_id = _bridge_of(chosen) or None
    peer_ch = None
    if bridge_id:
        for ch in channels or []:
            other_name = str(ch.get("Channel") or "").strip()
            if _bridge_of(ch) == bridge_id and other_name and other_name != agent_ch:
                peer_ch = other_name
                break
    return agent_ch, peer_ch, bridge_id


@telefonia_bp.route("/telefonia/operador/desligar", methods=["POST"])
def operador_desligar():
    data = request.get_json(silent=True) or {}
    channel = str(data.get("channel") or "").strip()
    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)

    if channel:
        if not _is_manager() and ramal_cfg and not channel.startswith(f"PJSIP/{ramal_cfg.ramal}-"):
            return jsonify({"erro": "Sem permissão para encerrar canal de outro ramal."}), 403
        try:
            with open_ami_client() as ami:
                resp = ami.hangup(channel=channel)
            return jsonify({"mensagem": "Chamada encerrada.", "channel": channel, "ended": True, "ami": resp}), 200
        except (AmiError, OSError) as exc:
            return jsonify({"erro": f"Falha ao encerrar canal na AMI: {exc}"}), 503

    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    try:
        with open_ami_client() as ami:
            channels = ami.core_show_channels()
            agent_ch, _, _ = _find_agent_active_channel_and_peer(channels, ramal_cfg.ramal)
            if not agent_ch:
                return jsonify({"mensagem": "Nenhum canal ativo encontrado no Asterisk.", "ramal": ramal_cfg.ramal, "ended": False}), 200
            resp = ami.hangup(channel=agent_ch)
        return jsonify({"mensagem": "Chamada encerrada via AMI.", "ramal": ramal_cfg.ramal, "channel": agent_ch, "ended": True, "ami": resp}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao encerrar canal na AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/config", methods=["GET"])
def obter_configuracao_telefonia():
    payload = get_telephony_transfer_config()
    if _is_manager() or request.args.get("include_sounds") in ("1", "true", "True"):
        payload["queue_announces"] = get_queue_announce_sounds_status()
    return jsonify(payload), 200


@telefonia_bp.route("/telefonia/config", methods=["PUT", "PATCH"])
@require_profiles("admin", "administrador")
def atualizar_configuracao_telefonia():
    data = request.get_json(silent=True) or {}
    try:
        updated = update_telephony_transfer_config(
            transfer_mode=data.get("transfer_mode"),
            transfer_targets=data.get("transfer_targets"),
            transfer_queue_announce_enabled=data.get("transfer_queue_announce_enabled"),
            reload_ami=True,
        )
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400

    return jsonify(
        {
            "mensagem": "Política de transferências atualizada e aplicada na operação.",
            **updated,
            "queue_announces": get_queue_announce_sounds_status(),
        }
    ), 200


@telefonia_bp.route("/telefonia/filas/audios/gerar", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def gerar_audios_filas():
    data = request.get_json(silent=True) or {}
    try:
        audios = generate_queue_announce_audios(
            voice=data.get("voice"),
            force=bool(data.get("force", True)),
        )
        sync_asterisk_custom_configs(reload_ami=True)
        return jsonify(
            {
                "mensagem": "Locuções de identificação das filas geradas e sincronizadas.",
                "audios": audios,
            }
        ), 200
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"erro": str(exc)}), 503


@telefonia_bp.route("/telefonia/filas/<string:queue_code>/audio", methods=["GET"])
@require_profiles("admin", "administrador", "planejamento_trafego", "supervisor", "coordenacao", "gerencial")
def baixar_audio_fila(queue_code: str):
    file_path = resolve_queue_announce_sound_file(queue_code)
    if not file_path:
        return jsonify({"erro": "Áudio informativo desta fila ainda não foi gerado."}), 404
    as_download = request.args.get("download") in ("1", "true", "True")
    return send_file(
        file_path,
        mimetype="audio/wav",
        as_attachment=as_download,
        download_name=file_path.name,
        conditional=True,
    )


@telefonia_bp.route("/telefonia/transferir/destinos", methods=["GET"])
def listar_destinos_transferencia():
    ramal_param = request.args.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_param)
    if not ramal_cfg:
        return jsonify({"erro": "Nenhum ramal WebRTC vinculado a este usuário."}), 404
    return jsonify(get_transfer_targets_payload(ramal_cfg.ramal)), 200


@telefonia_bp.route("/telefonia/operador/transferir", methods=["POST"])
def operador_transferencia_cega():
    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    cfg = get_telephony_transfer_config()
    mode = str(cfg.get("transfer_mode") or "ambos").strip().lower()
    if mode == "desativado":
        return jsonify({"erro": "Transferências estão desativadas pelo administrador."}), 403
    if mode == "assistida":
        return jsonify({"erro": "O administrador liberou apenas Transferência Assistida para esta operação."}), 403

    try:
        target = resolve_transfer_destination(
            data.get("destino"),
            data.get("tipo_destino"),
            ramal_cfg.ramal,
            transfer_cfg=cfg,
        )
    except PermissionError as exc:
        return jsonify({"erro": str(exc)}), 403
    except LookupError as exc:
        return jsonify({"erro": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400

    try:
        with open_ami_client() as ami:
            channels = ami.core_show_channels()
            agent_ch, peer_ch, _bridge_id = _find_agent_active_channel_and_peer(channels, ramal_cfg.ramal)
            if not agent_ch:
                return jsonify({"erro": "Nenhuma chamada ativa conectada neste ramal para transferir."}), 409

            resp = ami.blind_transfer(
                channel=agent_ch,
                context="from-transfer",
                exten=target["exten"],
            )
            if not _ami_succeeded(resp):
                if peer_ch:
                    redir = ami.redirect(
                        channel=peer_ch,
                        context="from-transfer",
                        exten=target["exten"],
                        priority=1,
                    )
                    if not _ami_succeeded(redir):
                        return jsonify(
                            {"erro": (redir or {}).get("Message") or (resp or {}).get("Message") or "Falha ao transferir chamada no Asterisk."}
                        ), 409
                    try:
                        ami.hangup(channel=agent_ch)
                    except Exception:
                        pass
                    resp = redir
                else:
                    return jsonify(
                        {"erro": (resp or {}).get("Message") or "Chamada ainda não está em ponte para transferência."}
                    ), 409

        return jsonify(
            {
                "mensagem": f"Chamada transferida para {target['label']}.",
                "modo": "cega",
                "destino": target,
                "channel": agent_ch,
                "ami": resp,
            }
        ), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/operador/transferir/consulta", methods=["POST"])
def operador_iniciar_consulta_transferencia():
    data = request.get_json(silent=True) or {}
    ramal_override = data.get("ramal") if _is_manager() else None
    ramal_cfg = resolve_user_extension(g.usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return jsonify({"erro": "Ramal não vinculado ao operador."}), 404

    cfg = get_telephony_transfer_config()
    mode = str(cfg.get("transfer_mode") or "ambos").strip().lower()
    if mode == "desativado":
        return jsonify({"erro": "Transferências estão desativadas pelo administrador."}), 403
    if mode == "cega":
        return jsonify({"erro": "O administrador liberou apenas Transferência Cega para esta operação."}), 403

    try:
        target = resolve_transfer_destination(
            data.get("destino"),
            data.get("tipo_destino"),
            ramal_cfg.ramal,
            transfer_cfg=cfg,
        )
    except PermissionError as exc:
        return jsonify({"erro": str(exc)}), 403
    except LookupError as exc:
        return jsonify({"erro": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400

    try:
        with open_ami_client() as ami:
            channels = ami.core_show_channels()
            agent_ch, _peer_ch, _bridge_id = _find_agent_active_channel_and_peer(channels, ramal_cfg.ramal)
            if not agent_ch:
                return jsonify({"erro": "Nenhuma chamada ativa conectada neste ramal para iniciar consulta."}), 409

            auth_resp = ami.db_put(
                family="transfer_auth",
                key=f"{ramal_cfg.ramal}_{target['exten']}",
                val=str(int(time.time())),
            )
            if not _ami_succeeded(auth_resp):
                return jsonify({"erro": (auth_resp or {}).get("Message") or "Falha ao autorizar consulta no Asterisk."}), 502

        return jsonify(
            {
                "autorizado": True,
                "modo": "assistida",
                "dial_target": f"{CONSULT_DIAL_PREFIX}{target['exten']}",
                "destino": target,
            }
        ), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/supervisor/operadores", methods=["GET"])
@require_profiles("supervisor", "coordenacao", "gerencial", "admin", "administrador", "planejamento_trafego")
def supervisor_listar_operadores():
    return jsonify(get_team_extensions_summary()), 200


@telefonia_bp.route("/telefonia/supervisor/operadores/<ramal>/queues", methods=["PUT", "POST"])
@require_profiles("supervisor", "coordenacao", "gerencial", "admin", "administrador", "planejamento_trafego")
def supervisor_definir_filas_operador(ramal: str):
    ramal_cfg = TelefoniaRamais.query.filter_by(ramal=str(ramal).strip(), ativo=True).first()
    if not ramal_cfg:
        return jsonify({"erro": f"Ramal '{ramal}' não encontrado."}), 404

    data = request.get_json(silent=True) or {}
    raw_queues = data.get("queues")
    if not isinstance(raw_queues, list):
        return jsonify({"erro": "Campo 'queues' deve ser uma lista de códigos de fila."}), 400

    inactive_queues = find_inactive_queue_codes(raw_queues)
    if inactive_queues:
        return jsonify({"erro": f"Não é permitido vincular filas inativas: {', '.join(inactive_queues)}."}), 400

    clean_queues = parse_queue_codes(raw_queues)
    prev_queues = parse_queue_codes(ramal_cfg.queues)
    ramal_cfg.queues = ",".join(clean_queues)

    if ramal_cfg.matricula:
        func = Funcionarios.query.filter_by(matricula=str(ramal_cfg.matricula).strip()).first()
        if func:
            func.queue = ", ".join(clean_queues)
    db.session.commit()

    aplicar_agora = bool(data.get("aplicar_agora", False))
    live_before = get_redis_agent_state(ramal_cfg.ramal)
    is_registered = is_ramal_webrtc_registered(ramal_cfg)
    should_apply_live = (
        (aplicar_agora and is_registered)
        or bool(live_before and live_before.get("online"))
    )
    ami_result: Dict[str, Any] = {}
    connected_live = False
    if should_apply_live:
        try:
            ami_result = _apply_operator_queues_ami(ramal_cfg, clean_queues, prev_queues=prev_queues)
            connected_live = bool(clean_queues)
        except ValueError as exc:
            return jsonify({"erro": f"Filas salvas no banco, mas o Asterisk recusou a entrada na fila: {exc}"}), 409
        except (AmiError, OSError) as exc:
            return jsonify({"erro": f"Filas salvas no banco, mas houve erro ao aplicar no Asterisk: {exc}"}), 503

    return jsonify(
        {
            "mensagem": (
                "Filas do operador atualizadas e conectadas."
                if connected_live
                else "Filas vinculadas. O operador entrará automaticamente assim que conectar o WebRTC."
            ),
            "ramal": ramal_cfg.ramal,
            "queues": clean_queues,
            "connected_live": connected_live,
            "ami": ami_result,
        }
    ), 200


@telefonia_bp.route("/telefonia/supervisor/operadores/<ramal>/entrar-fila", methods=["POST"])
@require_profiles("supervisor", "coordenacao", "gerencial", "admin", "administrador", "planejamento_trafego")
def supervisor_colocar_operador_fila(ramal: str):
    ramal_cfg = TelefoniaRamais.query.filter_by(ramal=str(ramal).strip(), ativo=True).first()
    if not ramal_cfg:
        return jsonify({"erro": f"Ramal '{ramal}' não encontrado."}), 404

    if not is_ramal_webrtc_registered(ramal_cfg):
        return jsonify(
            {
                "erro": f"Operador {ramal_cfg.ramal} está desconectado no WebRTC. Aguarde ele abrir a estação para entrar na fila."
            }
        ), 409

    data = request.get_json(silent=True) or {}
    if "queues" in data and data.get("queues") is not None:
        inactive_queues = find_inactive_queue_codes(data.get("queues"))
        if inactive_queues:
            return jsonify({"erro": f"Não é permitido conectar operador em filas inativas: {', '.join(inactive_queues)}."}), 400
        queues = parse_queue_codes(data.get("queues"))
    else:
        queues = filter_active_queue_codes(ramal_cfg.queues)
    if not queues:
        return jsonify({"erro": "Operador não possui nenhuma fila ativa vinculada."}), 400

    try:
        responses = _apply_operator_queues_ami(ramal_cfg, queues)
        return jsonify({"mensagem": "Operador colocado nas filas.", "ramal": ramal_cfg.ramal, "queues": queues, "ami": responses}), 200
    except ValueError as exc:
        return jsonify({"erro": f"Asterisk recusou entrada na fila: {exc}"}), 409
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/supervisor/operadores/<ramal>/sair-fila", methods=["POST"])
@require_profiles("supervisor", "coordenacao", "gerencial", "admin", "administrador", "planejamento_trafego")
def supervisor_retirar_operador_fila(ramal: str):
    ramal_cfg = TelefoniaRamais.query.filter_by(ramal=str(ramal).strip(), ativo=True).first()
    if not ramal_cfg:
        return jsonify({"erro": f"Ramal '{ramal}' não encontrado."}), 404

    data = request.get_json(silent=True) or {}
    all_queues = [c.asterisk_queue for c in TelefoniaFilasConfig.query.all()]
    queues = data.get("queues") or list(
        dict.fromkeys([*(q.strip() for q in (ramal_cfg.queues or "").split(",") if q.strip()), *all_queues])
    )
    interface = f"PJSIP/{ramal_cfg.ramal}"
    try:
        with open_ami_client() as ami:
            responses = {q: ami.queue_remove(queue=q, interface=interface) for q in queues}
        set_supervisor_queue_hold(
            ramal_cfg.ramal,
            usuario_id=ramal_cfg.usuario_id,
            matricula=ramal_cfg.matricula,
        )
        update_agent_redis_optimistic(ramal_cfg.ramal, online=False, global_status="offline", active_queues=[], emit_socket=True)
        return jsonify({"mensagem": "Operador retirado das filas.", "ramal": ramal_cfg.ramal, "ami": responses}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/supervisor/operadores/<ramal>/pausa", methods=["POST"])
@require_profiles("supervisor", "coordenacao", "gerencial", "admin", "administrador", "planejamento_trafego")
def supervisor_pausar_operador(ramal: str):
    ramal_cfg = TelefoniaRamais.query.filter_by(ramal=str(ramal).strip(), ativo=True).first()
    if not ramal_cfg:
        return jsonify({"erro": f"Ramal '{ramal}' não encontrado."}), 404

    live = get_redis_agent_state(ramal_cfg.ramal)
    if live is not None and (not live.get("online") or not (live.get("activeQueues") or [])):
        return jsonify({"erro": f"Operador {ramal_cfg.ramal} está fora das filas (offline). Coloque-o na fila antes de pausar."}), 409

    data = request.get_json(silent=True) or {}
    motivo = (data.get("motivo") or "Pausa Supervisão").strip()
    queue = data.get("queue")
    interface = f"PJSIP/{ramal_cfg.ramal}"
    try:
        with open_ami_client() as ami:
            resp = ami.queue_pause(interface=interface, paused=True, reason=motivo, queue=queue)
        if not _ami_succeeded(resp):
            return jsonify({"erro": (resp or {}).get("Message") or f"Ramal {ramal_cfg.ramal} não está ativo em fila no Asterisk."}), 409
        update_agent_redis_optimistic(ramal_cfg.ramal, online=True, global_status="pause", pause_type=motivo, emit_socket=True)
        return jsonify({"mensagem": "Pausa aplicada ao operador.", "ramal": ramal_cfg.ramal, "motivo": motivo, "ami": resp}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/supervisor/operadores/<ramal>/despausar", methods=["POST"])
@require_profiles("supervisor", "coordenacao", "gerencial", "admin", "administrador", "planejamento_trafego")
def supervisor_despausar_operador(ramal: str):
    ramal_cfg = TelefoniaRamais.query.filter_by(ramal=str(ramal).strip(), ativo=True).first()
    if not ramal_cfg:
        return jsonify({"erro": f"Ramal '{ramal}' não encontrado."}), 404

    live = get_redis_agent_state(ramal_cfg.ramal)
    data = request.get_json(silent=True) or {}
    queue = data.get("queue")
    interface = f"PJSIP/{ramal_cfg.ramal}"
    try:
        with open_ami_client() as ami:
            resp = ami.queue_pause(interface=interface, paused=False, reason="Disponível", queue=queue)
        if not _ami_succeeded(resp):
            msg = str((resp or {}).get("Message") or "")
            if "not found" in msg.lower() or (live is not None and not (live.get("activeQueues") or [])):
                update_agent_redis_optimistic(ramal_cfg.ramal, online=False, global_status="offline", active_queues=[], emit_socket=True)
                return jsonify({"mensagem": "Operador fora das filas; estado sincronizado para offline.", "ramal": ramal_cfg.ramal, "ami": resp}), 200
            return jsonify({"erro": msg or "Não foi possível liberar operador na AMI."}), 409
        update_agent_redis_optimistic(ramal_cfg.ramal, online=True, global_status="idle", emit_socket=True)
        return jsonify({"mensagem": "Operador liberado para atendimento.", "ramal": ramal_cfg.ramal, "ami": resp}), 200
    except (AmiError, OSError) as exc:
        return jsonify({"erro": f"Falha ao comunicar com Asterisk AMI: {exc}"}), 503


@telefonia_bp.route("/telefonia/ura", methods=["GET"])
@require_profiles("admin", "administrador", "planejamento_trafego", "supervisor", "coordenacao", "gerencial")
def listar_audios_ura():
    return jsonify(get_ura_sounds_status()), 200


@telefonia_bp.route("/telefonia/ura/opcoes", methods=["GET"])
def listar_opcoes_ura():
    """Retorna filas de telefonia ativas mapeadas na URA (1..9) e configuração de voz."""
    return jsonify(get_ura_automation_options()), 200


@telefonia_bp.route("/telefonia/ura/gerar", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def gerar_audio_ura_automatico():
    data = request.get_json(silent=True) or {}
    intro_text = data.get("intro_text")
    voice = data.get("voice")
    include_music = data.get("include_music")
    try:
        generated = generate_ura_auto_audio(
            intro_text=intro_text,
            voice=voice,
            include_music=include_music,
        )
        sync_asterisk_custom_configs(reload_ami=True)
        return jsonify({
            "mensagem": "Áudio da URA gerado com voz neural PT-BR e filas ativas sincronizadas.",
            **generated,
        }), 200
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400
    except RuntimeError as exc:
        return jsonify({"erro": str(exc)}), 503


@telefonia_bp.route("/telefonia/ura/audio/<string:slot>", methods=["GET"])
@require_profiles("admin", "administrador", "planejamento_trafego", "supervisor", "coordenacao", "gerencial")
def baixar_audio_ura(slot: str):
    file_path = resolve_ura_sound_file(slot)
    if not file_path:
        return jsonify({"erro": "Áudio da URA não encontrado."}), 404
    as_download = request.args.get("download") in ("1", "true", "True")
    return send_file(
        file_path,
        mimetype="audio/wav",
        as_attachment=as_download,
        download_name=file_path.name,
        conditional=True,
    )


@telefonia_bp.route("/telefonia/ura/audio/<string:slot>", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def enviar_audio_ura(slot: str):
    upload = request.files.get("file")
    if not upload:
        return jsonify({"erro": "Envie o arquivo de áudio no campo 'file'."}), 400
    try:
        updated = save_ura_sound(
            slot,
            upload.read(),
            source_filename=upload.filename or "upload.wav",
        )
        return jsonify({"mensagem": "Áudio da URA atualizado com sucesso.", "audio": updated}), 200
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400


@telefonia_bp.route("/telefonia/ura/audio/<string:slot>/restaurar", methods=["POST"])
@require_profiles("admin", "administrador", "planejamento_trafego")
def restaurar_audio_ura(slot: str):
    try:
        restored = restore_ura_sound(slot)
        return jsonify({"mensagem": "Áudio padrão restaurado.", "audio": restored}), 200
    except (ValueError, FileNotFoundError) as exc:
        return jsonify({"erro": str(exc)}), 400
