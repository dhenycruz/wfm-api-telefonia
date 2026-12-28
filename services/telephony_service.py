"""
Serviço de Telefonia (WebRTC + Asterisk AMI + Redis).
Centraliza leitura de estado em tempo real, provisionamento de estação do operador
e envio de comandos AMI sem depender de XCally ou nomes fixos MDS/MESP.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import wave
from datetime import datetime, time
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import redis
from sqlalchemy import text

from config import Config
from database.connection import db
from database.models import (
    FilasTelefonia,
    Funcionarios,
    FuncionariosLog,
    HistoricoEstadosTimeline,
    HistoricoLogin,
    SessaoUsuario,
    TelefoniaConfig,
    TelefoniaCurvasIntraday,
    TelefoniaFilasConfig,
    TelefoniaPausasConfig,
    TelefoniaRamais,
    Usuarios,
)
from services.ami_client import AmiError, AmiSyncClient

REDIS_KEY_QUEUES = "wfm:telephony:queues"
REDIS_KEY_AGENTS = "wfm:telephony:agents"
REDIS_KEY_CALLS_ACTIVE = "wfm:telephony:calls:active"
REDIS_KEY_HEARTBEAT = "wfm:telephony:ami_heartbeat"
REDIS_KEY_QUEUE_HOLD = "wfm:telephony:queue_hold"
_LOCAL_QUEUE_HOLD: Dict[str, List[str]] = {}
_TZ_SP = ZoneInfo("America/Sao_Paulo")
TRANSFER_MODES = {"desativado", "cega", "assistida", "ambos"}
TRANSFER_TARGETS = {"filas", "ramais", "ambos"}
CONSULT_DIAL_PREFIX = "*9"


def _resolve_active_session_ids(
    usuario_id: Optional[int] = None,
    matricula: Optional[str] = None,
    ramal: Optional[str] = None,
) -> List[str]:
    user_ids: List[int] = []
    if usuario_id is not None:
        user_ids.append(int(usuario_id))
    clean_mat = str(matricula or "").strip()
    if not user_ids and clean_mat:
        for row in Usuarios.query.filter_by(matricula=clean_mat).all():
            user_ids.append(row.id)
    if not user_ids and ramal:
        ext = TelefoniaRamais.query.filter_by(ramal=str(ramal).strip()).first()
        if ext:
            if ext.usuario_id:
                user_ids.append(int(ext.usuario_id))
            elif ext.matricula:
                for row in Usuarios.query.filter_by(matricula=str(ext.matricula).strip()).all():
                    user_ids.append(row.id)
    if not user_ids:
        return []
    sessions = SessaoUsuario.query.filter(
        SessaoUsuario.usuario_id.in_(list(dict.fromkeys(user_ids))),
        SessaoUsuario.status == "active",
        SessaoUsuario.encerrada_em.is_(None),
    ).all()
    return [str(s.id) for s in sessions if getattr(s, "id", None)]


def set_supervisor_queue_hold(
    ramal: str,
    usuario_id: Optional[int] = None,
    matricula: Optional[str] = None,
) -> List[str]:
    """Marca retirada manual pelo supervisor apenas para as sessões ativas atuais do operador."""
    clean_ramal = str(ramal or "").strip()
    if not clean_ramal:
        return []
    session_ids = _resolve_active_session_ids(
        usuario_id=usuario_id,
        matricula=matricula,
        ramal=clean_ramal,
    )
    if not session_ids:
        clear_supervisor_queue_hold(clean_ramal)
        return []
    _LOCAL_QUEUE_HOLD[clean_ramal] = list(session_ids)
    client = get_redis_client()
    if client is not None:
        try:
            client.hset(
                REDIS_KEY_QUEUE_HOLD,
                clean_ramal,
                json.dumps({"session_ids": session_ids}),
            )
        except Exception:
            pass
    return session_ids


def clear_supervisor_queue_hold(ramal: str) -> None:
    clean_ramal = str(ramal or "").strip()
    if not clean_ramal:
        return
    _LOCAL_QUEUE_HOLD.pop(clean_ramal, None)
    client = get_redis_client()
    if client is not None:
        try:
            client.hdel(REDIS_KEY_QUEUE_HOLD, clean_ramal)
        except Exception:
            pass


def is_supervisor_queue_hold_active(ramal: str, session_id: Optional[str]) -> bool:
    clean_ramal = str(ramal or "").strip()
    if not clean_ramal or not session_id:
        return False
    session_key = str(session_id)
    client = get_redis_client()
    if client is not None:
        try:
            raw = client.hget(REDIS_KEY_QUEUE_HOLD, clean_ramal)
            if not raw:
                return False
            parsed = json.loads(raw)
            return session_key in [str(x) for x in (parsed.get("session_ids") or [])]
        except Exception:
            pass
    return session_key in _LOCAL_QUEUE_HOLD.get(clean_ramal, [])


def parse_queue_codes(queues_raw: Any) -> List[str]:
    if queues_raw is None:
        return []
    if isinstance(queues_raw, (list, tuple, set)):
        items = [str(q).strip() for q in queues_raw if str(q).strip()]
    else:
        items = [q.strip() for q in str(queues_raw).split(",") if q.strip()]
    return list(dict.fromkeys(items))


def get_active_queue_codes() -> Optional[set[str]]:
    """Retorna os códigos/filas Asterisk ativos em TelefoniaFilasConfig (ou None se tabela vazia)."""
    configs = TelefoniaFilasConfig.query.all()
    if not configs:
        return None
    active: set[str] = set()
    for cfg in configs:
        if not cfg.ativo:
            continue
        if cfg.codigo:
            active.add(str(cfg.codigo).strip())
        if cfg.asterisk_queue:
            active.add(str(cfg.asterisk_queue).strip())
    return active


def filter_active_queue_codes(
    queues_raw: Any,
    active_codes: Optional[set[str]] = None,
) -> List[str]:
    parsed = parse_queue_codes(queues_raw)
    resolved = get_active_queue_codes() if active_codes is None else active_codes
    if resolved is None:
        return parsed
    return [q for q in parsed if q in resolved]


def find_inactive_queue_codes(
    queues_raw: Any,
    active_codes: Optional[set[str]] = None,
) -> List[str]:
    parsed = parse_queue_codes(queues_raw)
    resolved = get_active_queue_codes() if active_codes is None else active_codes
    if resolved is None:
        return []
    return [q for q in parsed if q not in resolved]


def resolve_default_active_queue_csv(preferred: str = "atendimento_n1") -> str:
    active_codes = get_active_queue_codes()
    if active_codes is None:
        return preferred
    if preferred in active_codes:
        return preferred
    first_active = (
        TelefoniaFilasConfig.query.filter_by(ativo=True)
        .order_by(TelefoniaFilasConfig.id.asc())
        .first()
    )
    return str(first_active.codigo).strip() if first_active and first_active.codigo else ""


def is_ramal_webrtc_registered(ramal_cfg: Optional[TelefoniaRamais]) -> bool:
    if not ramal_cfg or not ramal_cfg.ativo:
        return False
    if str(getattr(ramal_cfg, "status_registro", "") or "").strip().lower() == "registered":
        return True
    live = get_redis_agent_state(str(ramal_cfg.ramal or "").strip())
    if live:
        if str(live.get("status_registro") or "").strip().lower() == "registered":
            return True
        if bool(live.get("online")):
            return True
    return False


def deactivate_queue_cleanup(queue_cfg: TelefoniaFilasConfig) -> Dict[str, Any]:
    """Remove vínculos persistidos e membros ativos no Asterisk/Redis quando uma fila é inativada."""
    targets = {
        str(queue_cfg.codigo or "").strip(),
        str(queue_cfg.asterisk_queue or "").strip(),
    } - {""}
    if not targets:
        return {"removed_ramais": [], "ami_removed": []}

    updated_ramais: List[str] = []
    for r in TelefoniaRamais.query.all():
        current = parse_queue_codes(r.queues)
        cleaned = [q for q in current if q not in targets]
        if len(cleaned) != len(current):
            r.queues = ",".join(cleaned)
            updated_ramais.append(r.ramal)

    for func in Funcionarios.query.all():
        if not func.queue:
            continue
        current = parse_queue_codes(func.queue)
        cleaned = [q for q in current if q not in targets]
        if len(cleaned) != len(current):
            func.queue = ", ".join(cleaned) if cleaned else None

    ami_removed: List[str] = []
    client = get_redis_client()
    live_to_remove: Dict[str, List[str]] = {}
    if client is not None:
        try:
            for ramal, raw in client.hgetall(REDIS_KEY_AGENTS).items():
                parsed = json.loads(raw)
                active_q = parse_queue_codes(parsed.get("activeQueues") or [])
                matched = [q for q in active_q if q in targets]
                if matched:
                    live_to_remove[str(ramal)] = [q for q in active_q if q not in targets]
        except Exception:
            pass

    if live_to_remove:
        try:
            with open_ami_client() as ami:
                for ramal in live_to_remove:
                    for t in targets:
                        ami.queue_remove(queue=t, interface=f"PJSIP/{ramal}")
                    ami_removed.append(ramal)
        except (AmiError, OSError):
            pass

        for ramal, remaining in live_to_remove.items():
            if remaining:
                updated = update_agent_redis_optimistic(
                    ramal,
                    online=True,
                    active_queues=remaining,
                )
            else:
                updated = update_agent_redis_optimistic(
                    ramal,
                    online=False,
                    global_status="offline",
                    active_queues=[],
                )
            if updated:
                emit_telephony_socket("agent_status_change", updated)

    if client is not None:
        try:
            for t in targets:
                client.hdel(REDIS_KEY_QUEUES, t)
        except Exception:
            pass

    emit_telephony_socket(
        "queue_update",
        {"type": "telephony", "servidor": Config.ASTERISK_SERVER_NAME},
    )
    return {"removed_ramais": updated_ramais, "ami_removed": ami_removed}


def _now_sp_aware() -> datetime:
    return datetime.now(_TZ_SP).replace(microsecond=0)


def _compute_pause_elapsed_seconds(last_pause_raw: Any, now_dt: datetime) -> int:
    if not last_pause_raw:
        return 0
    try:
        parsed = datetime.fromisoformat(str(last_pause_raw).strip())
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_TZ_SP)
        return max(0, int((now_dt - parsed).total_seconds()))
    except (TypeError, ValueError):
        return 0


def get_redis_client() -> Optional[redis.Redis]:
    if not Config.REDIS_URL:
        return None
    try:
        return redis.from_url(Config.REDIS_URL, decode_responses=True, socket_connect_timeout=1.5)
    except Exception:
        return None


def get_ami_heartbeat() -> Dict[str, Any]:
    client = get_redis_client()
    if client is None:
        return {"connected": False, "reason": "Redis não configurado"}
    try:
        raw = client.get(REDIS_KEY_HEARTBEAT)
        if not raw:
            return {"connected": False, "reason": "Worker AMI sem heartbeat recente"}
        return json.loads(raw)
    except Exception as exc:
        return {"connected": False, "reason": str(exc)}


def get_live_queues(servidor: Optional[str] = None, include_inactive: bool = False) -> List[Dict[str, Any]]:
    """Retorna filas ao vivo do Redis (Worker AMI) enriquecidas com config do banco."""
    configs = TelefoniaFilasConfig.query.order_by(TelefoniaFilasConfig.id).all()
    cfg_by_code = {c.codigo: c for c in configs}
    cfg_by_ast = {c.asterisk_queue: c for c in configs}

    raw_queues: List[Dict[str, Any]] = []
    client = get_redis_client()
    if client is not None:
        try:
            raw_map = client.hgetall(REDIS_KEY_QUEUES)
            if raw_map:
                raw_queues = [json.loads(val) for val in raw_map.values()]
                if servidor:
                    raw_queues = [q for q in raw_queues if (q.get("servidor") or "").upper() == servidor.upper()]
        except Exception:
            raw_queues = []

    if not raw_queues:
        query = FilasTelefonia.query
        if servidor:
            query = query.filter_by(servidor=servidor)
        else:
            server_rows = query.filter_by(servidor=Config.ASTERISK_SERVER_NAME).all()
            if server_rows:
                raw_queues = [f.to_dict() for f in server_rows]
            else:
                raw_queues = [f.to_dict() for f in query.all()]

    merged: List[Dict[str, Any]] = []
    seen_codes = set()
    for q in raw_queues:
        item = dict(q)
        code = str(item.get("codigo") or item.get("asterisk_queue") or item.get("name") or "").strip()
        cfg = cfg_by_code.get(code) or cfg_by_ast.get(code)
        if not cfg and item.get("name"):
            cfg = next((c for c in configs if c.nome_exibicao.lower() == str(item["name"]).lower()), None)
        if cfg:
            if not include_inactive and not cfg.ativo:
                continue
            item["codigo"] = cfg.codigo
            item["config_id"] = cfg.id
            item["name"] = cfg.nome_exibicao
            item["description"] = cfg.descricao or cfg.nome_exibicao
            item["ramal_acesso"] = cfg.ramal_acesso
            item["strategy"] = cfg.strategy
            item["timeout"] = cfg.timeout
            item["service_level_seconds"] = cfg.service_level_seconds
            item["max_wait_seconds"] = resolve_queue_max_wait_seconds(cfg)
            item["ativo"] = cfg.ativo
            seen_codes.add(cfg.codigo)
        merged.append(item)

    for cfg in configs:
        if cfg.codigo in seen_codes:
            continue
        if not include_inactive and not cfg.ativo:
            continue
        merged.append({
            "id": cfg.id + 100,
            "config_id": cfg.id,
            "servidor": Config.ASTERISK_SERVER_NAME,
            "codigo": cfg.codigo,
            "name": cfg.nome_exibicao,
            "description": cfg.descricao or cfg.nome_exibicao,
            "ramal_acesso": cfg.ramal_acesso,
            "strategy": cfg.strategy,
            "timeout": cfg.timeout,
            "service_level_seconds": cfg.service_level_seconds,
            "max_wait_seconds": resolve_queue_max_wait_seconds(cfg),
            "ativo": cfg.ativo,
            "loggedIn": 0,
            "available": 0,
            "talking": 0,
            "paused": 0,
            "waiting": 0,
            "answered": 0,
            "abandoned": 0,
            "sumBillable": 0,
            "sumHoldTime": 0,
            "total": 0,
        })

    merged.sort(key=lambda item: int(item.get("config_id") or item.get("id") or 0))
    return merged


def get_live_active_calls() -> List[Dict[str, Any]]:
    client = get_redis_client()
    if client is None:
        return []
    try:
        raw_map = client.hgetall(REDIS_KEY_CALLS_ACTIVE)
        calls = [json.loads(val) for val in raw_map.values()]
        calls.sort(key=lambda c: c.get("joined_at") or "", reverse=True)
        return calls
    except Exception:
        return []


def get_live_agents_payload() -> Dict[str, Any]:
    """
    Monta o payload em tempo real de operadores no formato esperado por /realtime e /vq,
    combinando o estado vivo no Redis (alimentado pela AMI) com os ramais/funcionários do banco.
    """
    now_iso = _now_sp_aware().isoformat()
    redis_agents_by_ramal: Dict[str, Dict[str, Any]] = {}
    redis_agents_by_mat: Dict[str, Dict[str, Any]] = {}

    client = get_redis_client()
    if client is not None:
        try:
            for ramal, raw in client.hgetall(REDIS_KEY_AGENTS).items():
                parsed = json.loads(raw)
                redis_agents_by_ramal[str(ramal)] = parsed
                mat = str(parsed.get("matricula") or "").strip()
                if mat:
                    redis_agents_by_mat[mat] = parsed
        except Exception:
            pass

    ramais = TelefoniaRamais.query.filter_by(ativo=True).order_by(TelefoniaRamais.ramal).all()
    active_codes = get_active_queue_codes()
    users_by_id = {u.id: u for u in Usuarios.query.all()}
    funcionarios = {
        str(f.matricula).strip(): f
        for f in Funcionarios.query.filter(Funcionarios.status_atual == "Ativo").all()
    }

    rows: List[Dict[str, Any]] = []
    seen_ramais = set()
    seen_matriculas = set()

    for r in ramais:
        seen_ramais.add(r.ramal)
        mat = (r.matricula or "").strip()
        if mat:
            seen_matriculas.add(mat)
        user_obj = users_by_id.get(r.usuario_id) if r.usuario_id else None
        raw_live = redis_agents_by_ramal.get(r.ramal) or (redis_agents_by_mat.get(mat) if mat else None)
        live = sanitize_live_agent_state(raw_live) if raw_live else None
        filtered_assigned = filter_active_queue_codes(r.queues, active_codes=active_codes)

        is_agent_role = (classify_profile_category(user_obj.perfil) == "agents") if user_obj else True
        has_assigned_queues = bool(filtered_assigned)
        filtered_live_queues = (
            filter_active_queue_codes(live.get("activeQueues") or [], active_codes=active_codes)
            if live
            else []
        )
        has_live_queues = bool(filtered_live_queues)
        if not is_agent_role and not has_assigned_queues and not has_live_queues:
            continue

        if live:
            live_copy = dict(live)
            live_copy["activeQueues"] = filtered_live_queues
            if filtered_live_queues or filtered_assigned:
                q_str = ", ".join(filtered_live_queues or filtered_assigned)
                live_copy["queue"] = q_str
                live_copy["vqs"] = q_str
            else:
                live_copy["queue"] = ""
                live_copy["vqs"] = ""
            rows.append(live_copy)
            continue

        func_obj = funcionarios.get(mat) if mat else None
        fullname = (func_obj.nome_completo if func_obj else None) or r.display_name or f"Ramal {r.ramal}"
        assigned_csv = ", ".join(filtered_assigned)
        rows.append(
            {
                "id": func_obj.id if func_obj else r.id,
                "ramal": r.ramal,
                "matricula": mat or r.ramal,
                "fullname": fullname,
                "nome_completo": fullname,
                "supervisor": (func_obj.supervisor if func_obj else None) or "Operação",
                "coordenador": (func_obj.coordenador if func_obj else None) or "Coordenação",
                "coordenacao": (func_obj.coordenador if func_obj else None) or "Coordenação",
                "equipe": (func_obj.equipe if func_obj else None) or "Operação",
                "celula": (func_obj.celula if func_obj else None) or "Atendimento",
                "canal": (func_obj.canal if func_obj else None) or "Voz WebRTC",
                "queue": assigned_csv,
                "vqs": assigned_csv,
                "servidor": Config.ASTERISK_SERVER_NAME,
                "status_cadastral": "ATIVO",
                "status_registro": r.status_registro or "offline",
                "status": "Offline",
                "state": "offline",
                "online": False,
                "globalStatus": "offline",
                "pauseType": None,
                "atividade_atual": "Desconectado",
                "firstLoginAt": None,
                "lastLoginAt": None,
                "lastIdleAt": now_iso,
                "lastPauseAt": None,
                "voiceStatusTime": 0,
                "chatStatusTime": 0,
                "openchannelCapacity": 0,
                "openchannelCurrentCapacity": 0,
                "openchannelPause": False,
                "chatCurrentCapacity": 0,
                "atualizado_em": now_iso,
            }
        )

    # Inclui eventuais agentes online detectados pela AMI que ainda não têm registro na tabela de ramais
    for ramal, raw_live in redis_agents_by_ramal.items():
        if ramal not in seen_ramais:
            rows.append(sanitize_live_agent_state(raw_live))

    supervisores: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        sup = row.get("supervisor") or "Operação"
        supervisores.setdefault(sup, []).append(row)

    return {
        "timestamp": now_iso,
        "serverNow": now_iso,
        "count": len(rows),
        "rows": rows,
        "linhas": rows,
        "supervisores": supervisores,
    }


def get_ice_servers() -> List[Dict[str, Any]]:
    servers: List[Dict[str, Any]] = []
    if Config.ASTERISK_STUN_URL:
        stun_url = Config.ASTERISK_STUN_URL
        if not stun_url.startswith("stun:"):
            stun_url = f"stun:{stun_url}"
        servers.append({"urls": stun_url})
    if Config.ASTERISK_TURN_URL:
        turn_entry: Dict[str, Any] = {"urls": Config.ASTERISK_TURN_URL}
        if Config.ASTERISK_TURN_USER:
            turn_entry["username"] = Config.ASTERISK_TURN_USER
        if Config.ASTERISK_TURN_CREDENTIAL:
            turn_entry["credential"] = Config.ASTERISK_TURN_CREDENTIAL
        servers.append(turn_entry)
    return servers


def resolve_user_extension(usuario: Any, ramal_override: Optional[str] = None) -> Optional[TelefoniaRamais]:
    if ramal_override:
        return TelefoniaRamais.query.filter_by(ramal=str(ramal_override).strip(), ativo=True).first()
    user_id = getattr(usuario, "id", None)
    matricula = getattr(usuario, "matricula", None)
    if user_id:
        by_user = TelefoniaRamais.query.filter_by(usuario_id=user_id, ativo=True).first()
        if by_user:
            return by_user
    if matricula:
        by_mat = TelefoniaRamais.query.filter_by(matricula=str(matricula).strip(), ativo=True).first()
        if by_mat:
            return by_mat
    return None


def get_station_payload(
    usuario: Any,
    ramal_override: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    ramal_cfg = resolve_user_extension(usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return None

    active_codes = get_active_queue_codes()
    client = get_redis_client()
    live_state = None
    if client is not None:
        try:
            raw = client.hget(REDIS_KEY_AGENTS, ramal_cfg.ramal)
            if raw:
                live_state = sanitize_live_agent_state(json.loads(raw))
                if live_state is not None:
                    active_live_q = filter_active_queue_codes(
                        live_state.get("activeQueues") or live_state.get("queues") or [],
                        active_codes=active_codes,
                    )
                    live_state["activeQueues"] = active_live_q
                    live_state["queues"] = active_live_q
        except Exception:
            pass

    resolved_matricula = (
        getattr(ramal_cfg, "matricula", None) or getattr(usuario, "matricula", None) or ""
    ).strip() or None

    return {
        "ramal": ramal_cfg.ramal,
        "matricula": resolved_matricula,
        "sip_username": ramal_cfg.sip_username,
        "sip_secret": ramal_cfg.sip_secret,
        "display_name": ramal_cfg.display_name,
        "webrtc_enabled": ramal_cfg.webrtc_enabled,
        "allow_internal_calls": bool(ramal_cfg.allow_internal_calls),
        "queues": filter_active_queue_codes(ramal_cfg.queues, active_codes=active_codes),
        "wss_url": Config.ASTERISK_WSS_URL,
        "sip_domain": Config.ASTERISK_SIP_DOMAIN,
        "ice_servers": get_ice_servers(),
        "status_registro": (live_state or {}).get("status_registro") or ramal_cfg.status_registro,
        "held_by_supervisor": is_supervisor_queue_hold_active(ramal_cfg.ramal, session_id),
        "transfer_config": get_telephony_transfer_config(),
        "serverNow": _now_sp_aware().isoformat(),
        "live_state": live_state,
    }


def get_telephony_transfer_config() -> Dict[str, Any]:
    """Lê a política global de transferência configurada pelo Administrador."""
    try:
        cfg = TelefoniaConfig.query.filter_by(chave="default").first()
        if cfg:
            mode = (cfg.transfer_mode or "ambos").strip().lower()
            targets = (cfg.transfer_targets or "ambos").strip().lower()
            return {
                "transfer_mode": mode if mode in TRANSFER_MODES else "ambos",
                "transfer_targets": targets if targets in TRANSFER_TARGETS else "ambos",
                "transfer_queue_announce_enabled": bool(cfg.transfer_queue_announce_enabled),
                "updated_at": cfg.atualizado_em.isoformat() if cfg.atualizado_em else None,
            }
    except Exception:
        pass
    return {
        "transfer_mode": "ambos",
        "transfer_targets": "ambos",
        "transfer_queue_announce_enabled": True,
        "updated_at": None,
    }


def update_telephony_transfer_config(
    transfer_mode: Optional[str] = None,
    transfer_targets: Optional[str] = None,
    transfer_queue_announce_enabled: Optional[bool] = None,
    reload_ami: bool = True,
) -> Dict[str, Any]:
    """Atualiza política global de transferência e resincroniza dialplan Asterisk + Socket.IO."""
    cfg = TelefoniaConfig.query.filter_by(chave="default").first()
    if not cfg:
        cfg = TelefoniaConfig(
            chave="default",
            transfer_mode="ambos",
            transfer_targets="ambos",
            transfer_queue_announce_enabled=True,
        )
        db.session.add(cfg)

    if transfer_mode is not None:
        normalized_mode = str(transfer_mode).strip().lower()
        if normalized_mode not in TRANSFER_MODES:
            raise ValueError("Modo de transferência inválido. Use: desativado, cega, assistida ou ambos.")
        cfg.transfer_mode = normalized_mode

    if transfer_targets is not None:
        normalized_targets = str(transfer_targets).strip().lower()
        if normalized_targets not in TRANSFER_TARGETS:
            raise ValueError("Destinos de transferência inválidos. Use: filas, ramais ou ambos.")
        cfg.transfer_targets = normalized_targets

    if transfer_queue_announce_enabled is not None:
        cfg.transfer_queue_announce_enabled = bool(transfer_queue_announce_enabled)

    db.session.commit()
    sync_asterisk_custom_configs(reload_ami=reload_ami)
    payload = cfg.to_dict()
    emit_telephony_socket("telephony_config_change", payload)
    return payload


def open_ami_client() -> AmiSyncClient:
    return AmiSyncClient(
        host=Config.AMI_HOST,
        port=Config.AMI_PORT,
        username=Config.AMI_USER,
        secret=Config.AMI_SECRET,
        timeout=5.0,
    )


def get_intraday_curve(queue_codigo: str) -> List[Dict[str, Any]]:
    slug = (queue_codigo or "").strip().lower()
    if slug in ("todas", "todas-as-filas", "all"):
        rows = TelefoniaCurvasIntraday.query.order_by(
            TelefoniaCurvasIntraday.Data_Coleta.desc(),
            TelefoniaCurvasIntraday.Hora_Coleta.desc(),
        ).all()
        aggregated: Dict[str, Dict[str, Any]] = {}
        for item in rows:
            d = item.to_dict()
            key = f"{d.get('Data_Coleta')}_{d.get('Hora_Coleta')}"
            if key not in aggregated:
                aggregated[key] = dict(d)
            else:
                agg = aggregated[key]
                for field in (
                    "total", "answered", "abandoned", "sumBillable", "sumHoldTime",
                    "talking", "loggedIn", "paused", "waiting", "available",
                ):
                    agg[field] = int(agg.get(field) or 0) + int(d.get(field) or 0)
        return sorted(
            aggregated.values(),
            key=lambda x: str(x.get("Data_Hora_Completa") or ""),
            reverse=True,
        )

    rows = (
        TelefoniaCurvasIntraday.query.filter(
            db.func.lower(TelefoniaCurvasIntraday.queue_codigo) == slug
        )
        .order_by(TelefoniaCurvasIntraday.Data_Hora_Completa.desc())
        .all()
    )
    return [r.to_dict() for r in rows]


def check_system_health() -> Dict[str, Any]:
    db_ok = False
    db_error = None
    try:
        db.session.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        db_error = str(exc)

    redis_ok = False
    redis_error = None
    client = get_redis_client()
    if client is not None:
        try:
            client.ping()
            redis_ok = True
        except Exception as exc:
            redis_error = str(exc)
    else:
        redis_error = "REDIS_URL não configurada"

    ami_hb = get_ami_heartbeat()
    return {
        "status": "ok" if (db_ok and redis_ok) else "degraded",
        "port": Config.API_PORT,
        "telephony_provider": Config.TELEPHONY_PROVIDER,
        "database": {"ok": db_ok, "protocol": Config.protocol, "error": db_error},
        "redis": {"ok": redis_ok, "error": redis_error},
        "ami_worker": ami_hb,
    }


BUILTIN_QUEUES = {"atendimento_n1", "suporte_n2", "retencao", "comercial"}
BUILTIN_RAMAIS = {"1001", "1002", "1003", "1004"}
TELEPHONY_VOICE_CHANNELS = {"", "voz", "telefonia", "voice", "receptivo", "ativo"}
DEFAULT_QUEUE_MAX_WAIT_SECONDS = 300
MIN_QUEUE_MAX_WAIT_SECONDS = 15
MAX_QUEUE_MAX_WAIT_SECONDS = 3600

DEFAULT_URA_INTRO_TEXT = (
    "Olá! Você está no canal de atendimento da Avlis Tech. "
    "A Avlis Tech é uma empresa de tecnologia voltada para o desenvolvimento de sistemas, "
    "com soluções prontas para call center. "
    "Não oferecemos apenas um PABX, mas um sistema de gestão completa para conduzir toda a sua operação: "
    "atendimento receptivo, recursos humanos, planejamento e tráfego, coordenação, "
    "relatórios gerenciais, campanhas, planos de ação e muito mais."
)

DEFAULT_URA_INVALID_TEXT = (
    "Opção inválida. Por favor, escolha uma das opções informadas no menu e tente novamente."
)

DEFAULT_URA_QUEUE_OVERFLOW_TEXT = (
    "No momento todos os nossos atendentes estão ocupados. Por favor, tente novamente mais tarde."
)


def normalize_queue_max_wait_seconds(value: Any, *, default: int = DEFAULT_QUEUE_MAX_WAIT_SECONDS) -> int:
    """Valida tempo máximo de espera em fila: 0 (sem limite) ou entre 15 e 3600 segundos."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return default
    if isinstance(value, bool):
        raise ValueError(
            f"Tempo máximo de espera deve ser 0 (sem limite) ou entre "
            f"{MIN_QUEUE_MAX_WAIT_SECONDS} e {MAX_QUEUE_MAX_WAIT_SECONDS} segundos."
        )
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Tempo máximo de espera deve ser um número inteiro de segundos.") from exc
    if parsed == 0:
        return 0
    if parsed < MIN_QUEUE_MAX_WAIT_SECONDS or parsed > MAX_QUEUE_MAX_WAIT_SECONDS:
        raise ValueError(
            f"Tempo máximo de espera deve ser 0 (sem limite) ou entre "
            f"{MIN_QUEUE_MAX_WAIT_SECONDS} e {MAX_QUEUE_MAX_WAIT_SECONDS} segundos."
        )
    return parsed


def resolve_queue_max_wait_seconds(row_or_value: Any) -> int:
    """Retorna o tempo máximo de espera configurado preservando 0 (sem limite)."""
    raw = getattr(row_or_value, "max_wait_seconds", row_or_value)
    if raw is None:
        return DEFAULT_QUEUE_MAX_WAIT_SECONDS
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_QUEUE_MAX_WAIT_SECONDS
    if parsed <= 0:
        return 0
    return min(MAX_QUEUE_MAX_WAIT_SECONDS, parsed)


def _build_queue_execution_lines(
    queue_code: str,
    max_wait_seconds: int,
    step_label: str = "",
) -> List[str]:
    """Gera linhas Queue() do dialplan respeitando tempo máximo de espera por fila."""
    prefix = f"({step_label})," if step_label else ","
    if max_wait_seconds > 0:
        overflow_base = "/etc/asterisk/custom/sounds/ura_fila_lotada"
        return [
            f" same => n{prefix}Queue({queue_code},t,,,{max_wait_seconds})",
            (
                ' same => n,ExecIf($["${QUEUESTATUS}" = "TIMEOUT"]?'
                f"Playback(${{IF($[${{STAT(e,{overflow_base}.wav)}} = 1]?{overflow_base}:vm-goodbye)}}))"
            ),
        ]
    return [f" same => n{prefix}Queue({queue_code},t)"]


def _clean_queue_name_for_speech(name: str) -> str:
    cleaned = " ".join(str(name or "").split())
    cleaned = cleaned.replace("&", " e ").replace("/", " ou ")
    return " ".join(cleaned.split())


def build_queue_announce_text(nome_exibicao: str) -> str:
    spoken = _clean_queue_name_for_speech(nome_exibicao)
    return f"Você está na fila de {spoken}. Um dos nossos atendentes já vai atendê-lo."


def get_active_ura_queues(limit: int = 9) -> List[Dict[str, Any]]:
    rows = (
        TelefoniaFilasConfig.query.filter_by(ativo=True)
        .order_by(TelefoniaFilasConfig.id.asc())
        .all()
    )
    queues: List[Dict[str, Any]] = []
    for row in rows:
        channel = str(row.canal or "voz").strip().lower()
        if channel not in TELEPHONY_VOICE_CHANNELS:
            continue
        queues.append(
            {
                "digit": str(len(queues) + 1),
                "id": row.id,
                "codigo": row.codigo,
                "nome_exibicao": row.nome_exibicao,
                "asterisk_queue": row.asterisk_queue,
                "ramal_acesso": row.ramal_acesso,
                "max_wait_seconds": resolve_queue_max_wait_seconds(row),
                "canal": row.canal or "voz",
            }
        )
        if len(queues) >= limit:
            break
    return queues


def build_ura_menu_text(intro_text: Optional[str], queues: List[Dict[str, Any]]) -> str:
    base = " ".join(str(intro_text or DEFAULT_URA_INTRO_TEXT).split())
    if not queues:
        return f"{base} No momento não há filas disponíveis. Por favor, aguarde na linha."
    parts: List[str] = []
    for idx, q in enumerate(queues):
        spoken_name = _clean_queue_name_for_speech(q.get("nome_exibicao") or q.get("codigo") or "")
        if idx == 0:
            parts.append(f"digite {q['digit']} para falar com um consultor em {spoken_name}")
        else:
            parts.append(f"digite {q['digit']} para {spoken_name}")
    return f"{base} Para direcionar o seu atendimento: {'; '.join(parts)}. Ou aguarde na linha que já iremos atender."


def get_live_pauses(include_inactive: bool = False) -> List[Dict[str, Any]]:
    query = TelefoniaPausasConfig.query
    if not include_inactive:
        query = query.filter_by(ativa=True)
    rows = query.order_by(TelefoniaPausasConfig.ordem, TelefoniaPausasConfig.nome).all()
    return [r.to_dict() for r in rows]


def get_next_queue_extension() -> str:
    used = set()
    for c in TelefoniaFilasConfig.query.all():
        if c.ramal_acesso and str(c.ramal_acesso).isdigit():
            used.add(int(c.ramal_acesso))
    candidate = max([6004, *used]) + 1
    return str(candidate)


def sync_asterisk_custom_configs(reload_ami: bool = True) -> Dict[str, Any]:
    """Gera arquivos customizados para o Asterisk e recarrega PJSIP/Filas/Dialplan via AMI."""
    custom_dir_raw = os.getenv("ASTERISK_CUSTOM_DIR", "/etc/asterisk/custom").strip()
    custom_dir = Path(custom_dir_raw) if custom_dir_raw else None
    written_files: List[str] = []

    if custom_dir and custom_dir.exists() and custom_dir.is_dir():
        try:
            transfer_cfg = get_telephony_transfer_config()
            announce_enabled = bool(transfer_cfg.get("transfer_queue_announce_enabled", True))
            active_ura_queues = get_active_ura_queues(limit=50)
            ensure_default_ura_sounds(custom_dir)
            if announce_enabled:
                _sync_queue_announce_audios_best_effort(custom_dir, active_ura_queues)
            sounds_dir = _ura_custom_sounds_dir(custom_dir)

            # 1. Filas customizadas + anúncios periódicos
            queues_lines = ["; Gerado automaticamente pela WFM API - nao editar manualmente"]
            extens_lines = [
                "; Gerado automaticamente pela WFM API - nao editar manualmente",
                "[from-internal](+)",
            ]
            custom_queues = (
                TelefoniaFilasConfig.query.filter_by(ativo=True)
                .order_by(TelefoniaFilasConfig.id)
                .all()
            )
            voice_queues: List[TelefoniaFilasConfig] = []
            for q in custom_queues:
                channel = str(q.canal or "voz").strip().lower()
                if channel not in TELEPHONY_VOICE_CHANNELS:
                    continue
                voice_queues.append(q)
                announce_wav = sounds_dir / f"fila_{q.asterisk_queue}.wav"
                announce_base = f"/etc/asterisk/custom/sounds/fila_{q.asterisk_queue}"
                has_announce_wav = announce_enabled and announce_wav.is_file() and announce_wav.stat().st_size > 44

                if q.asterisk_queue in BUILTIN_QUEUES:
                    queues_lines.extend(
                        [
                            f"[{q.asterisk_queue}](+)",
                            f"strategy = {q.strategy or 'rrmemory'}",
                            f"timeout = {int(q.timeout or 20)}",
                        ]
                    )
                else:
                    queues_lines.extend(
                        [
                            f"[{q.asterisk_queue}](queue-base)",
                            f"strategy = {q.strategy or 'rrmemory'}",
                            f"timeout = {int(q.timeout or 20)}",
                        ]
                    )
                if has_announce_wav:
                    queues_lines.extend(
                        [
                            f"periodic-announce = {announce_base}",
                            "periodic-announce-frequency = 35",
                            "relative-periodic-announce = yes",
                        ]
                    )
                queues_lines.append("")

                if q.ramal_acesso and q.asterisk_queue not in BUILTIN_QUEUES:
                    extens_lines.extend(
                        [
                            f"exten => {q.ramal_acesso},1,Goto(queues-custom,{q.ramal_acesso},1)",
                            "",
                        ]
                    )

            def _build_consult_rule_lines() -> List[str]:
                return [
                    "; Consulta de transferencia assistida autorizada pela API via AstDB",
                    f"exten => _{CONSULT_DIAL_PREFIX}X.,1,NoOp(Consulta autorizada ${{CALLERID(num)}} -> ${{EXTEN:2}})",
                    " same => n,Set(T_TARGET=${EXTEN:2})",
                    " same => n,GotoIf($[\"${DB_EXISTS(transfer_auth/${CALLERID(num)}_${T_TARGET})}\" = \"1\"]?ok:blocked)",
                    " same => n(ok),Set(TMP=${DB_DELETE(transfer_auth/${CALLERID(num)}_${T_TARGET})})",
                    " same => n,Set(__AV_CONSULT_TRANSFER=1)",
                    " same => n,Goto(from-transfer-consult,${T_TARGET},1)",
                    " same => n(blocked),Playback(ss-noservice)",
                    " same => n,Hangup(21)",
                    "",
                ]

            extens_lines.extend(_build_consult_rule_lines())
            extens_lines.append("[from-internal-restricted](+)")
            extens_lines.extend(_build_consult_rule_lines())

            def _append_queue_entry_block(
                buf: List[str],
                ext_pattern: str,
                queue_code: str,
                label_prefix: str,
                max_wait_seconds: int = DEFAULT_QUEUE_MAX_WAIT_SECONDS,
            ) -> None:
                announce_base = f"/etc/asterisk/custom/sounds/fila_{queue_code}"
                skip_lbl = f"skip_rec_{queue_code}_{ext_pattern}"
                play_lbl = f"play_q_{queue_code}_{ext_pattern}"
                enter_lbl = f"enter_q_{queue_code}_{ext_pattern}"
                buf.extend(
                    [
                        f"exten => {ext_pattern},1,NoOp({label_prefix} {queue_code})",
                        " same => n,Answer()",
                        " same => n,Set(CHANNEL(musicclass)=default)",
                        f" same => n,GotoIf($[\"${{AV_REC_STARTED}}\" = \"1\"]?{skip_lbl})",
                        " same => n,Set(__AV_REC_STARTED=1)",
                        " same => n,MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,ab)",
                    ]
                )
                if announce_enabled:
                    buf.extend(
                        [
                            f" same => n({skip_lbl}),GotoIf($[${{STAT(e,{announce_base}.wav)}} = 1]?{play_lbl}:{enter_lbl})",
                            f" same => n({play_lbl}),Playback({announce_base})",
                            *_build_queue_execution_lines(queue_code, max_wait_seconds, step_label=enter_lbl),
                        ]
                    )
                else:
                    buf.extend(_build_queue_execution_lines(queue_code, max_wait_seconds, step_label=skip_lbl))
                buf.extend([" same => n,Hangup()", ""])

            extens_lines.append("[queues-custom]")
            for q in voice_queues:
                if q.ramal_acesso:
                    _append_queue_entry_block(
                        extens_lines,
                        str(q.ramal_acesso),
                        q.asterisk_queue,
                        "Entrada fila",
                        resolve_queue_max_wait_seconds(q),
                    )

            extens_lines.append("[from-transfer]")
            for q in voice_queues:
                q_wait = resolve_queue_max_wait_seconds(q)
                if q.ramal_acesso:
                    _append_queue_entry_block(
                        extens_lines,
                        str(q.ramal_acesso),
                        q.asterisk_queue,
                        "Transferencia para fila",
                        q_wait,
                    )
                if q.asterisk_queue and q.asterisk_queue != q.ramal_acesso:
                    if q.ramal_acesso:
                        extens_lines.extend(
                            [
                                f"exten => {q.asterisk_queue},1,Goto(from-transfer,{q.ramal_acesso},1)",
                                "",
                            ]
                        )
                    else:
                        _append_queue_entry_block(
                            extens_lines,
                            q.asterisk_queue,
                            q.asterisk_queue,
                            "Transferencia para fila",
                            q_wait,
                        )

            extens_lines.extend(
                [
                    "exten => _1XXX,1,NoOp(Transferencia para ramal ${EXTEN})",
                    " same => n,Set(CHANNEL(musicclass)=default)",
                    " same => n,GotoIf($[\"${AV_REC_STARTED}\" = \"1\"]?skip_rec_ext)",
                    " same => n,Set(__AV_REC_STARTED=1)",
                    " same => n,MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,ab)",
                    " same => n(skip_rec_ext),Dial(PJSIP/${EXTEN},35,m(default)tT)",
                    " same => n,Hangup()",
                    "",
                    "[from-transfer-consult]",
                ]
            )
            for q in voice_queues:
                if q.ramal_acesso:
                    extens_lines.extend(
                        [
                            f"exten => {q.ramal_acesso},1,NoOp(Consulta assistida fila {q.asterisk_queue})",
                            " same => n,Answer()",
                            " same => n,Set(CHANNEL(musicclass)=default)",
                            f" same => n,Queue({q.asterisk_queue},t,,,120)",
                            " same => n,Hangup()",
                            "",
                        ]
                    )
                if q.asterisk_queue and q.asterisk_queue != q.ramal_acesso:
                    target_ext = q.ramal_acesso or q.asterisk_queue
                    if q.ramal_acesso:
                        extens_lines.extend(
                            [
                                f"exten => {q.asterisk_queue},1,Goto(from-transfer-consult,{target_ext},1)",
                                "",
                            ]
                        )
                    else:
                        extens_lines.extend(
                            [
                                f"exten => {q.asterisk_queue},1,NoOp(Consulta assistida fila {q.asterisk_queue})",
                                " same => n,Answer()",
                                " same => n,Set(CHANNEL(musicclass)=default)",
                                f" same => n,Queue({q.asterisk_queue},t,,,120)",
                                " same => n,Hangup()",
                                "",
                            ]
                        )
            extens_lines.extend(
                [
                    "exten => _1XXX,1,NoOp(Consulta assistida para ramal ${EXTEN})",
                    " same => n,Dial(PJSIP/${EXTEN},35,tT)",
                    " same => n,Hangup()",
                    "",
                ]
            )

            # 2. URA dinâmica automática a partir das filas de telefonia ativas no sistema
            ura_menu_queues = get_active_ura_queues(limit=9)
            extens_lines.extend(
                [
                    "",
                    "[ura-custom]",
                    "exten => s,1,NoOp(URA Dinamica Avlis Tech - Entrada ${CALLERID(num)})",
                    " same => n,Answer()",
                    " same => n,Wait(0.5)",
                    " same => n,Background(/etc/asterisk/custom/sounds/ura_principal)",
                    " same => n,WaitExten(8)",
                    "",
                ]
            )
            for q_item in ura_menu_queues:
                digit = q_item["digit"]
                q_name = q_item["asterisk_queue"]
                q_wait = resolve_queue_max_wait_seconds(q_item.get("max_wait_seconds"))
                confirm_base = f"/etc/asterisk/custom/sounds/ura_confirm_{digit}"
                extens_lines.extend(
                    [
                        f"exten => {digit},1,NoOp(URA Opcao {digit} -> {q_name})",
                        f" same => n,Playback(${{IF($[${{STAT(e,{confirm_base}.wav)}} = 1]?{confirm_base}:beep)}})",
                        " same => n,Set(__AV_REC_STARTED=1)",
                        " same => n,MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,ab)",
                        *_build_queue_execution_lines(q_name, q_wait),
                        " same => n,Hangup()",
                        "",
                    ]
                )
            if ura_menu_queues:
                first_q = ura_menu_queues[0]
                first_confirm = f"/etc/asterisk/custom/sounds/ura_confirm_{first_q['digit']}"
                first_wait = resolve_queue_max_wait_seconds(first_q.get("max_wait_seconds"))
                extens_lines.extend(
                    [
                        f"exten => t,1,NoOp(URA Timeout -> Primeira fila ativa {first_q['asterisk_queue']})",
                        f" same => n,Playback(${{IF($[${{STAT(e,{first_confirm}.wav)}} = 1]?{first_confirm}:beep)}})",
                        " same => n,Set(__AV_REC_STARTED=1)",
                        " same => n,MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,ab)",
                        *_build_queue_execution_lines(first_q["asterisk_queue"], first_wait),
                        " same => n,Hangup()",
                        "",
                    ]
                )
            else:
                extens_lines.extend(
                    [
                        "exten => t,1,NoOp(URA Timeout - Nenhuma fila de telefonia ativa)",
                        " same => n,Playback(vm-goodbye)",
                        " same => n,Hangup()",
                        "",
                    ]
                )
            extens_lines.extend(
                [
                    "exten => i,1,Playback(/etc/asterisk/custom/sounds/ura_invalida)",
                    " same => n,Goto(s,3)",
                ]
            )

            # 3. Ramais WebRTC ativos (1001..1999) com contexto por permissao do Admin
            pjsip_lines = ["; Gerado automaticamente pela WFM API - nao editar manualmente"]
            custom_ramais = (
                TelefoniaRamais.query.filter_by(ativo=True)
                .order_by(TelefoniaRamais.ramal)
                .all()
            )
            for r in custom_ramais:
                display = (r.display_name or f"Operador {r.ramal}").replace('"', "")
                endpoint_context = "from-internal" if r.allow_internal_calls else "from-internal-restricted"
                pjsip_lines.extend(
                    [
                        f"[{r.ramal}](webrtc-endpoint)",
                        f"auth={r.ramal}",
                        f"aors={r.ramal}",
                        f'callerid="{display}" <{r.ramal}>',
                        f"context={endpoint_context}",
                        "",
                        f"[{r.ramal}](webrtc-auth)",
                        f"username={r.sip_username}",
                        f"password={r.sip_secret}",
                        "",
                        f"[{r.ramal}](webrtc-aor)",
                        "",
                    ]
                )

            (custom_dir / "queues_custom.conf").write_text("\n".join(queues_lines) + "\n", encoding="utf-8")
            (custom_dir / "extensions_custom.conf").write_text("\n".join(extens_lines) + "\n", encoding="utf-8")
            (custom_dir / "pjsip_custom.conf").write_text("\n".join(pjsip_lines) + "\n", encoding="utf-8")
            _sync_ura_auto_audio_best_effort(custom_dir, ura_menu_queues)
            written_files = ["queues_custom.conf", "extensions_custom.conf", "pjsip_custom.conf"]
        except OSError:
            pass

    reloaded: Dict[str, Any] = {}
    if reload_ami and written_files:
        try:
            with open_ami_client() as ami:
                for cmd in ("pjsip reload", "queue reload all", "dialplan reload"):
                    reloaded[cmd] = ami.command(cmd).get("Response")
        except (AmiError, OSError) as exc:
            reloaded["error"] = str(exc)

    return {"written": written_files, "reloaded": reloaded}


URA_SOUND_SLOTS: Dict[str, Dict[str, str]] = {
    "principal": {
        "slot": "principal",
        "filename": "ura_principal.wav",
        "titulo": "Menu Principal da URA (7000)",
        "descricao": "Reproduzida ao discar 7000 ou receber chamada externa na entrada (com música suave de fundo opcional).",
        "texto_padrao": DEFAULT_URA_INTRO_TEXT,
    },
    "invalida": {
        "slot": "invalida",
        "filename": "ura_invalida.wav",
        "titulo": "Mensagem de Opção Inválida",
        "descricao": "Reproduzida quando o chamador pressiona uma tecla fora das filas ativas.",
        "texto_padrao": DEFAULT_URA_INVALID_TEXT,
    },
    "moh": {
        "slot": "moh",
        "filename": "hold_music.wav",
        "titulo": "Música de Espera e Fundo (MOH)",
        "descricao": "Música instrumental tocada enquanto o chamador aguarda na fila e usada de fundo na URA.",
        "texto_padrao": "Trilha instrumental padrão para espera em fila e fundo suave da URA.",
    },
}


def _ura_bundled_sounds_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "asterisk" / "sounds"


def _asterisk_custom_base_dir(custom_dir: Optional[Path] = None) -> Path:
    return custom_dir or Path(os.getenv("ASTERISK_CUSTOM_DIR", "/etc/asterisk/custom").strip() or "/etc/asterisk/custom")


def _ura_custom_sounds_dir(custom_dir: Optional[Path] = None) -> Path:
    return _asterisk_custom_base_dir(custom_dir) / "sounds"


def _ura_custom_moh_dir(custom_dir: Optional[Path] = None) -> Path:
    return _asterisk_custom_base_dir(custom_dir) / "moh"


def _ura_custom_defaults_dir(custom_dir: Optional[Path] = None) -> Path:
    return _asterisk_custom_base_dir(custom_dir) / ".defaults"


def _ura_config_path(custom_dir: Optional[Path] = None) -> Path:
    return _ura_custom_sounds_dir(custom_dir) / ".ura_config.json"


def _load_ura_config(custom_dir: Optional[Path] = None) -> Dict[str, Any]:
    from services.tts_service import DEFAULT_TTS_VOICE

    cfg: Dict[str, Any] = {
        "mode": "auto",
        "invalida_custom": False,
        "intro_text": DEFAULT_URA_INTRO_TEXT,
        "voice": DEFAULT_TTS_VOICE,
        "include_music": True,
        "music_volume": 0.13,
        "active_signature": None,
        "updated_at": None,
    }
    path = _ura_config_path(custom_dir)
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    return cfg


def _save_ura_config(cfg: Dict[str, Any], custom_dir: Optional[Path] = None) -> None:
    path = _ura_config_path(custom_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _slot_target_path(slot: str, custom_dir: Optional[Path] = None) -> Optional[Path]:
    meta = URA_SOUND_SLOTS.get(str(slot or "").strip().lower())
    if not meta:
        return None
    if meta["slot"] == "moh":
        return _ura_custom_moh_dir(custom_dir) / meta["filename"]
    return _ura_custom_sounds_dir(custom_dir) / meta["filename"]


def _slot_bundled_default_path(slot: str, custom_dir: Optional[Path] = None) -> Optional[Path]:
    meta = URA_SOUND_SLOTS.get(str(slot or "").strip().lower())
    if not meta:
        return None
    if meta["slot"] == "moh":
        container_default = _ura_custom_defaults_dir(custom_dir) / "hold_music.wav"
        if container_default.is_file():
            return container_default
        fallback_bed = _ura_bundled_sounds_dir() / "ura_music_bed.wav"
        return fallback_bed if fallback_bed.is_file() else None
    candidate = _ura_bundled_sounds_dir() / meta["filename"]
    return candidate if candidate.is_file() else None


def _resolve_background_music_wav(custom_dir: Optional[Path] = None) -> Optional[Path]:
    moh_file = resolve_ura_sound_file("moh", custom_dir=custom_dir)
    if moh_file:
        return moh_file
    bed = _ura_bundled_sounds_dir() / "ura_music_bed.wav"
    return bed if bed.is_file() and bed.stat().st_size > 44 else None


def ensure_default_ura_sounds(custom_dir: Optional[Path] = None) -> List[str]:
    copied: List[str] = []
    bundled_dir = _ura_bundled_sounds_dir()
    target_dir = _ura_custom_sounds_dir(custom_dir)
    if bundled_dir.exists():
        target_dir.mkdir(parents=True, exist_ok=True)
        for slot_key in ("principal", "invalida"):
            fname = URA_SOUND_SLOTS[slot_key]["filename"]
            src = bundled_dir / fname
            dst = target_dir / fname
            if src.is_file() and not dst.exists():
                shutil.copyfile(src, dst)
                try:
                    os.chmod(dst, 0o644)
                except OSError:
                    pass
                copied.append(fname)
    return copied


def resolve_ura_sound_file(slot: str, custom_dir: Optional[Path] = None) -> Optional[Path]:
    slot_key = str(slot or "").strip().lower()
    if slot_key not in URA_SOUND_SLOTS:
        return None
    custom_file = _slot_target_path(slot_key, custom_dir)
    if custom_file and custom_file.is_file() and custom_file.stat().st_size > 44:
        return custom_file
    if slot_key == "moh":
        moh_dir = _ura_custom_moh_dir(custom_dir)
        if moh_dir.is_dir():
            for wav_candidate in sorted(moh_dir.glob("*.wav")):
                if wav_candidate.stat().st_size > 44:
                    return wav_candidate
    bundled_file = _slot_bundled_default_path(slot_key, custom_dir)
    if bundled_file and bundled_file.is_file() and bundled_file.stat().st_size > 44:
        return bundled_file
    return None


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _wav_metadata(path: Path) -> Dict[str, Any]:
    duration_sec = 0.0
    sample_rate = 0
    channels = 0
    try:
        with wave.open(str(path), "rb") as w:
            channels = w.getnchannels()
            sample_rate = w.getframerate()
            frames = w.getnframes()
            if sample_rate > 0:
                duration_sec = round(frames / float(sample_rate), 2)
    except Exception as exc:
        print(f"[URA-TTS] Não foi possível gerar áudio automático (mantendo arquivo atual): {exc}", flush=True)
    stat = path.stat()
    return {
        "size_bytes": stat.st_size,
        "duration_seconds": duration_sec,
        "sample_rate": sample_rate,
        "channels": channels,
        "updated_at": datetime.fromtimestamp(stat.st_mtime, _TZ_SP).isoformat(),
    }


def get_ura_sounds_status(custom_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    ura_cfg = _load_ura_config(custom_dir)
    queues = get_active_ura_queues()
    rows: List[Dict[str, Any]] = []
    for slot_key, meta in URA_SOUND_SLOTS.items():
        active_file = resolve_ura_sound_file(slot_key, custom_dir=custom_dir)
        bundled_file = _slot_bundled_default_path(slot_key, custom_dir=custom_dir)
        custom_file = _slot_target_path(slot_key, custom_dir=custom_dir)

        if slot_key == "principal":
            is_custom = ura_cfg.get("mode") == "custom"
            ref_text = build_ura_menu_text(ura_cfg.get("intro_text"), queues)
        else:
            ref_text = meta["texto_padrao"]
            if custom_file and custom_file.is_file() and bundled_file and bundled_file.is_file():
                try:
                    is_custom = _file_sha256(custom_file) != _file_sha256(bundled_file)
                except OSError:
                    is_custom = False
            elif custom_file and custom_file.is_file():
                is_custom = True
            else:
                is_custom = False

        info: Dict[str, Any] = {
            **meta,
            "texto_padrao": ref_text,
            "exists": bool(active_file),
            "is_custom": is_custom,
            "source": "custom" if is_custom else "default",
            "duration_seconds": 0.0,
            "size_bytes": 0,
            "sample_rate": 0,
            "channels": 0,
            "updated_at": None,
        }
        if active_file:
            info.update(_wav_metadata(active_file))
        rows.append(info)
    return rows


def get_ura_automation_options(custom_dir: Optional[Path] = None) -> Dict[str, Any]:
    from services.tts_service import ALLOWED_TTS_VOICES, DEFAULT_TTS_VOICE

    cfg = _load_ura_config(custom_dir)
    queues = get_active_ura_queues()
    return {
        "mode": cfg.get("mode") or "auto",
        "intro_text": cfg.get("intro_text") or DEFAULT_URA_INTRO_TEXT,
        "generated_text": build_ura_menu_text(cfg.get("intro_text"), queues),
        "voice": cfg.get("voice") or DEFAULT_TTS_VOICE,
        "include_music": bool(cfg.get("include_music", True)),
        "voices": [
            {"id": k, "label": v} for k, v in ALLOWED_TTS_VOICES.items()
        ],
        "queues": queues,
        "updated_at": cfg.get("updated_at"),
    }


def _compute_ura_signature(
    intro_text: str,
    voice: str,
    include_music: bool,
    queues: List[Dict[str, Any]],
    moh_path: Optional[Path],
) -> str:
    moh_sig = ""
    if include_music and moh_path and moh_path.is_file():
        try:
            moh_sig = _file_sha256(moh_path)
        except OSError:
            moh_sig = ""
    payload = {
        "intro": " ".join(str(intro_text or "").split()),
        "voice": voice,
        "include_music": bool(include_music),
        "queues": [(q.get("digit"), q.get("nome_exibicao"), q.get("asterisk_queue")) for q in queues],
        "moh": moh_sig,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def generate_ura_auto_audio(
    intro_text: Optional[str] = None,
    voice: Optional[str] = None,
    include_music: Optional[bool] = None,
    custom_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Gera locução neural PT-BR da URA a partir das filas de telefonia ativas e trilha musical."""
    from services.tts_service import ALLOWED_TTS_VOICES, DEFAULT_TTS_VOICE, synthesize_speech_wav

    cfg = _load_ura_config(custom_dir)
    chosen_intro = " ".join(str(intro_text if intro_text is not None else cfg.get("intro_text") or DEFAULT_URA_INTRO_TEXT).split())
    if not chosen_intro:
        chosen_intro = DEFAULT_URA_INTRO_TEXT
    chosen_voice = voice if (voice in ALLOWED_TTS_VOICES) else (cfg.get("voice") if cfg.get("voice") in ALLOWED_TTS_VOICES else DEFAULT_TTS_VOICE)
    use_music = bool(cfg.get("include_music", True)) if include_music is None else bool(include_music)

    queues = get_active_ura_queues()
    full_text = build_ura_menu_text(chosen_intro, queues)
    moh_wav = _resolve_background_music_wav(custom_dir) if use_music else None

    sounds_dir = _ura_custom_sounds_dir(custom_dir)
    sounds_dir.mkdir(parents=True, exist_ok=True)
    principal_path = sounds_dir / URA_SOUND_SLOTS["principal"]["filename"]
    synthesize_speech_wav(
        text=full_text,
        target_wav=principal_path,
        voice=chosen_voice,
        background_music_wav=moh_wav,
    )

    invalida_path = sounds_dir / URA_SOUND_SLOTS["invalida"]["filename"]
    if not invalida_path.exists():
        try:
            synthesize_speech_wav(
                text=DEFAULT_URA_INVALID_TEXT,
                target_wav=invalida_path,
                voice=chosen_voice,
                background_music_wav=None,
            )
        except Exception as exc:
            print(f"[URA-TTS] Aviso ao gerar audio invalida: {exc}", flush=True)

    # Cacheia confirmações por tecla+fila+voz para evitar requisições redundantes ao Edge TTS
    confirm_cache_path = sounds_dir / ".ura_confirm_cache.json"
    confirm_cache: Dict[str, str] = {}
    if confirm_cache_path.is_file():
        try:
            loaded_cc = json.loads(confirm_cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded_cc, dict):
                confirm_cache = {str(k): str(v) for k, v in loaded_cc.items()}
        except Exception:
            confirm_cache = {}

    active_digits = {str(q["digit"]) for q in queues}
    for old_confirm in sounds_dir.glob("ura_confirm_*.wav"):
        suffix = old_confirm.stem.replace("ura_confirm_", "")
        if suffix not in active_digits:
            try:
                old_confirm.unlink()
            except OSError:
                pass
            confirm_cache.pop(suffix, None)

    for q in queues:
        digit = str(q["digit"])
        q_spoken = _clean_queue_name_for_speech(q["nome_exibicao"])
        confirm_text = f"Você selecionou {q_spoken}. Aguarde na linha."
        confirm_sig = hashlib.sha256(f"{chosen_voice}|{confirm_text}".encode("utf-8")).hexdigest()
        confirm_file = sounds_dir / f"ura_confirm_{digit}.wav"
        if confirm_file.is_file() and confirm_cache.get(digit) == confirm_sig:
            continue
        try:
            synthesize_speech_wav(
                text=confirm_text,
                target_wav=confirm_file,
                voice=chosen_voice,
                rate="+2%",
                background_music_wav=None,
            )
            confirm_cache[digit] = confirm_sig
        except Exception as exc:
            print(f"[URA-TTS] Aviso ao gerar confirmacao opcao {digit}: {exc}", flush=True)

    try:
        confirm_cache_path.write_text(json.dumps(confirm_cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass

    _sync_queue_announce_audios_best_effort(custom_dir, get_active_ura_queues(limit=50), voice=chosen_voice)
    _ensure_queue_overflow_audio_best_effort(custom_dir=custom_dir, voice=chosen_voice)

    sig = _compute_ura_signature(chosen_intro, chosen_voice, use_music, queues, moh_wav)
    new_cfg = {
        "mode": "auto",
        "invalida_custom": bool(cfg.get("invalida_custom", False)),
        "intro_text": chosen_intro,
        "voice": chosen_voice,
        "include_music": use_music,
        "music_volume": 0.13,
        "active_signature": sig,
        "updated_at": _now_sp_aware().isoformat(),
    }
    _save_ura_config(new_cfg, custom_dir)
    return {
        "options": get_ura_automation_options(custom_dir),
        "audio": next(item for item in get_ura_sounds_status(custom_dir) if item["slot"] == "principal"),
    }


def _ensure_queue_overflow_audio_best_effort(
    custom_dir: Optional[Path] = None,
    voice: Optional[str] = None,
) -> None:
    try:
        from services.tts_service import ALLOWED_TTS_VOICES, DEFAULT_TTS_VOICE, synthesize_speech_wav

        sounds_dir = _ura_custom_sounds_dir(custom_dir)
        sounds_dir.mkdir(parents=True, exist_ok=True)
        overflow_path = sounds_dir / "ura_fila_lotada.wav"
        if overflow_path.is_file() and overflow_path.stat().st_size > 44:
            return
        cfg = _load_ura_config(custom_dir)
        chosen_voice = (
            voice
            if voice in ALLOWED_TTS_VOICES
            else (cfg.get("voice") if cfg.get("voice") in ALLOWED_TTS_VOICES else DEFAULT_TTS_VOICE)
        )
        synthesize_speech_wav(
            text=DEFAULT_URA_QUEUE_OVERFLOW_TEXT,
            target_wav=overflow_path,
            voice=chosen_voice,
            background_music_wav=None,
        )
    except Exception as exc:
        print(f"[URA-TTS] Aviso ao gerar audio fila lotada: {exc}", flush=True)


def _sync_ura_auto_audio_best_effort(custom_dir: Path, queues: List[Dict[str, Any]]) -> None:
    try:
        from services.tts_service import DEFAULT_TTS_VOICE

        _ensure_queue_overflow_audio_best_effort(custom_dir=custom_dir)
        cfg = _load_ura_config(custom_dir)
        if cfg.get("mode") == "custom":
            return
        use_music = bool(cfg.get("include_music", True))
        moh_wav = _resolve_background_music_wav(custom_dir) if use_music else None
        sig = _compute_ura_signature(
            cfg.get("intro_text") or DEFAULT_URA_INTRO_TEXT,
            cfg.get("voice") or DEFAULT_TTS_VOICE,
            use_music,
            queues,
            moh_wav,
        )
        principal_path = _ura_custom_sounds_dir(custom_dir) / URA_SOUND_SLOTS["principal"]["filename"]
        if cfg.get("active_signature") == sig and principal_path.is_file():
            return
        generate_ura_auto_audio(
            intro_text=cfg.get("intro_text"),
            voice=cfg.get("voice"),
            include_music=use_music,
            custom_dir=custom_dir,
        )
    except Exception as exc:
        print(f"[URA-TTS] Não foi possível gerar áudio automático (mantendo arquivo atual): {exc}", flush=True)


def get_queue_announce_sounds_status(custom_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    sounds_dir = _ura_custom_sounds_dir(custom_dir)
    queues = get_active_ura_queues(limit=50)
    rows: List[Dict[str, Any]] = []
    for q in queues:
        q_code = str(q["asterisk_queue"]).strip()
        filename = f"fila_{q_code}.wav"
        file_path = sounds_dir / filename
        exists = file_path.is_file() and file_path.stat().st_size > 44
        info: Dict[str, Any] = {
            "codigo": q["codigo"],
            "asterisk_queue": q_code,
            "nome_exibicao": q["nome_exibicao"],
            "ramal_acesso": q.get("ramal_acesso"),
            "filename": filename,
            "text": build_queue_announce_text(q["nome_exibicao"]),
            "exists": exists,
            "duration_seconds": 0.0,
            "size_bytes": 0,
            "sample_rate": 0,
            "channels": 0,
            "updated_at": None,
        }
        if exists:
            info.update(_wav_metadata(file_path))
        rows.append(info)
    return rows


def resolve_queue_announce_sound_file(queue_code: str, custom_dir: Optional[Path] = None) -> Optional[Path]:
    clean = "".join(ch for ch in str(queue_code or "").strip().lower() if ch.isalnum() or ch in ("_", "-"))
    if not clean:
        return None
    cfg = TelefoniaFilasConfig.query.filter(
        (TelefoniaFilasConfig.codigo == clean) | (TelefoniaFilasConfig.asterisk_queue == clean)
    ).first()
    ast_code = cfg.asterisk_queue if cfg else clean
    candidate = _ura_custom_sounds_dir(custom_dir) / f"fila_{ast_code}.wav"
    if candidate.is_file() and candidate.stat().st_size > 44:
        return candidate
    return None


def generate_queue_announce_audios(
    voice: Optional[str] = None,
    custom_dir: Optional[Path] = None,
    queues: Optional[List[Dict[str, Any]]] = None,
    force: bool = False,
) -> List[Dict[str, Any]]:
    """Gera locuções PT-BR individuais para cada fila ativa informando ao chamador em qual setor está."""
    from services.tts_service import ALLOWED_TTS_VOICES, DEFAULT_TTS_VOICE, synthesize_speech_wav

    ura_cfg = _load_ura_config(custom_dir)
    chosen_voice = (
        voice
        if voice in ALLOWED_TTS_VOICES
        else (ura_cfg.get("voice") if ura_cfg.get("voice") in ALLOWED_TTS_VOICES else DEFAULT_TTS_VOICE)
    )
    active_queues = queues if queues is not None else get_active_ura_queues(limit=50)
    sounds_dir = _ura_custom_sounds_dir(custom_dir)
    sounds_dir.mkdir(parents=True, exist_ok=True)

    cache_path = sounds_dir / ".fila_announce_cache.json"
    cache_map: Dict[str, str] = {}
    if cache_path.is_file() and not force:
        try:
            loaded = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cache_map = {str(k): str(v) for k, v in loaded.items()}
        except Exception:
            cache_map = {}

    active_codes = {str(q["asterisk_queue"]).strip() for q in active_queues if q.get("asterisk_queue")}
    for old_wav in sounds_dir.glob("fila_*.wav"):
        q_slug = old_wav.stem.replace("fila_", "", 1)
        if q_slug not in active_codes:
            try:
                old_wav.unlink()
            except OSError:
                pass
            cache_map.pop(q_slug, None)

    for q in active_queues:
        q_slug = str(q.get("asterisk_queue") or "").strip()
        if not q_slug:
            continue
        announce_text = build_queue_announce_text(q.get("nome_exibicao") or q_slug)
        sig = hashlib.sha256(f"{chosen_voice}|{announce_text}".encode("utf-8")).hexdigest()
        target_wav = sounds_dir / f"fila_{q_slug}.wav"
        if not force and target_wav.is_file() and target_wav.stat().st_size > 44 and cache_map.get(q_slug) == sig:
            continue
        synthesize_speech_wav(
            text=announce_text,
            target_wav=target_wav,
            voice=chosen_voice,
            rate="+2%",
            background_music_wav=None,
        )
        cache_map[q_slug] = sig

    try:
        cache_path.write_text(json.dumps(cache_map, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass

    return get_queue_announce_sounds_status(custom_dir=custom_dir)


def _sync_queue_announce_audios_best_effort(
    custom_dir: Optional[Path] = None,
    queues: Optional[List[Dict[str, Any]]] = None,
    voice: Optional[str] = None,
) -> None:
    try:
        generate_queue_announce_audios(voice=voice, custom_dir=custom_dir, queues=queues, force=False)
    except Exception as exc:
        print(f"[FILA-TTS] Não foi possível gerar áudio de anúncio da fila (mantendo atual): {exc}", flush=True)


def save_ura_sound(slot: str, raw_bytes: bytes, source_filename: str = "upload.wav") -> Dict[str, Any]:
    from services.tts_service import convert_audio_bytes_to_asterisk_wav

    slot_key = str(slot or "").strip().lower()
    if slot_key not in URA_SOUND_SLOTS:
        raise ValueError("Slot de URA inválido. Use 'principal', 'invalida' ou 'moh'.")

    wav_bytes = convert_audio_bytes_to_asterisk_wav(raw_bytes, source_filename=source_filename)
    target_path = _slot_target_path(slot_key)
    assert target_path is not None
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if slot_key == "moh":
        for existing in target_path.parent.glob("*.wav"):
            if existing.name != target_path.name:
                try:
                    existing.unlink()
                except OSError:
                    pass

    target_path.write_bytes(wav_bytes)
    try:
        os.chmod(target_path, 0o644)
    except OSError:
        pass

    if slot_key == "principal":
        cfg = _load_ura_config()
        cfg["mode"] = "custom"
        cfg["updated_at"] = _now_sp_aware().isoformat()
        _save_ura_config(cfg)
    elif slot_key == "invalida":
        cfg = _load_ura_config()
        cfg["invalida_custom"] = True
        cfg["updated_at"] = _now_sp_aware().isoformat()
        _save_ura_config(cfg)
    elif slot_key == "moh":
        try:
            with open_ami_client() as ami:
                ami.command("moh reload")
        except Exception:
            pass
        custom_base = _asterisk_custom_base_dir()
        if custom_base.exists():
            _sync_ura_auto_audio_best_effort(custom_base, get_active_ura_queues())

    return next(item for item in get_ura_sounds_status() if item["slot"] == slot_key)


def restore_ura_sound(slot: str) -> Dict[str, Any]:
    slot_key = str(slot or "").strip().lower()
    if slot_key not in URA_SOUND_SLOTS:
        raise ValueError("Slot de URA inválido. Use 'principal', 'invalida' ou 'moh'.")

    if slot_key == "principal":
        cfg = _load_ura_config()
        cfg["mode"] = "auto"
        cfg["intro_text"] = DEFAULT_URA_INTRO_TEXT
        cfg["include_music"] = True
        cfg["active_signature"] = None
        _save_ura_config(cfg)
        try:
            result = generate_ura_auto_audio(
                intro_text=DEFAULT_URA_INTRO_TEXT,
                voice=cfg.get("voice"),
                include_music=True,
            )
            return result["audio"]
        except Exception:
            pass

    bundled_file = _slot_bundled_default_path(slot_key)
    if not bundled_file or not bundled_file.is_file():
        raise FileNotFoundError("Áudio padrão da URA não encontrado no servidor.")
    target_path = _slot_target_path(slot_key)
    assert target_path is not None
    target_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(bundled_file, target_path)
    try:
        os.chmod(target_path, 0o644)
    except OSError:
        pass

    if slot_key == "moh":
        try:
            with open_ami_client() as ami:
                ami.command("moh reload")
        except Exception:
            pass
        custom_base = _asterisk_custom_base_dir()
        if custom_base.exists():
            _sync_ura_auto_audio_best_effort(custom_base, get_active_ura_queues())
    elif slot_key == "invalida":
        cfg = _load_ura_config()
        cfg["invalida_custom"] = False
        cfg["updated_at"] = _now_sp_aware().isoformat()
        _save_ura_config(cfg)

    return next(item for item in get_ura_sounds_status() if item["slot"] == slot_key)


def emit_telephony_socket(event_name: str, payload: Dict[str, Any]) -> None:
    """Emite evento Socket.IO de forma segura sem falhar em scripts/testes isolados."""
    try:
        from app import socketio
        socketio.emit(event_name, payload)
    except Exception as exc:
        print(f"[URA-TTS] Não foi possível gerar áudio automático (mantendo arquivo atual): {exc}", flush=True)


def sanitize_live_agent_state(live: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Garante coerência: agente sem nenhuma fila ativa no Asterisk nunca conta como pausado/online."""
    if not isinstance(live, dict):
        return {}
    state = dict(live)
    active_queues = state.get("activeQueues")
    no_queues = isinstance(active_queues, list) and len(active_queues) == 0
    if not state.get("online") or no_queues:
        state["online"] = False
        state["status"] = "Offline"
        state["state"] = "offline"
        state["globalStatus"] = "offline"
        state["pauseType"] = None
        state["lastPauseAt"] = None
        state["suspendedPauseType"] = None
        state["suspendedLastPauseAt"] = None
        state["pausedInQueue"] = False
        state["atividade_atual"] = "Desconectado"
    return state


def get_redis_agent_state(ramal: str) -> Optional[Dict[str, Any]]:
    client = get_redis_client()
    if client is None:
        return None
    try:
        raw = client.hget(REDIS_KEY_AGENTS, str(ramal).strip())
        if not raw:
            return None
        return sanitize_live_agent_state(json.loads(raw))
    except Exception:
        return None


def update_agent_redis_optimistic(
    ramal: str,
    *,
    online: Optional[bool] = None,
    global_status: Optional[str] = None,
    pause_type: Optional[str] = None,
    active_queues: Optional[List[str]] = None,
    status_registro: Optional[str] = None,
    emit_socket: bool = False,
) -> Optional[Dict[str, Any]]:
    client = get_redis_client()
    if client is None:
        return None
    try:
        raw = client.hget(REDIS_KEY_AGENTS, ramal)
        state = json.loads(raw) if raw else {"ramal": ramal}
        now_iso = _now_sp_aware().isoformat()
        if online is not None:
            state["online"] = online
            state["status"] = "Online" if online else "Offline"
        if status_registro is not None:
            state["status_registro"] = status_registro
        if global_status is not None:
            prev_status = state.get("globalStatus")
            state["globalStatus"] = global_status
            if global_status == "pause":
                if prev_status != "pause" or not state.get("lastPauseAt"):
                    state["lastPauseAt"] = now_iso
                state["pauseType"] = pause_type or state.get("pauseType") or "Pausa"
                state["pausedInQueue"] = True
                state["suspendedPauseType"] = None
                state["suspendedLastPauseAt"] = None
                state["atividade_atual"] = f"Pausa ({state['pauseType']})"
                state["state"] = "pause"
            elif global_status == "idle":
                state["lastPauseAt"] = None
                state["pauseType"] = None
                state["pausedInQueue"] = False
                state["suspendedPauseType"] = None
                state["suspendedLastPauseAt"] = None
                state["atividade_atual"] = "Disponível"
                state["state"] = "available"
            elif global_status == "offline":
                state["lastPauseAt"] = None
                state["pauseType"] = None
                state["pausedInQueue"] = False
                state["suspendedPauseType"] = None
                state["suspendedLastPauseAt"] = None
                state["lastLoginAt"] = None
                state["lastIdleAt"] = None
                state["voiceStatusTime"] = 0
                state["activeQueues"] = []
                state["queue"] = ""
                state["vqs"] = ""
                state["atividade_atual"] = "Desconectado"
                state["state"] = "offline"
        if active_queues is not None:
            state["activeQueues"] = active_queues
            state["queue"] = ", ".join(active_queues)
            state["vqs"] = state["queue"]
        state["atualizado_em"] = now_iso
        state["serverNow"] = now_iso
        client.hset(REDIS_KEY_AGENTS, ramal, json.dumps(state, ensure_ascii=False))
        if emit_socket:
            emit_telephony_socket("agent_status_change", state)
        return state
    except Exception:
        return None


def force_disconnect_operator_telephony(
    usuario_id: Optional[int] = None,
    matricula: Optional[str] = None,
) -> List[str]:
    """
    Ao encerrar sessão de um operador (logout, sessão revogada ou múltipla aba),
    remove PJSIP/<ramal> de todas as filas do Asterisk, marca offline no Redis/BD
    e fecha registros abertos de HistoricoLogin/HistoricoEstadosTimeline.
    """
    from sqlalchemy import or_

    conditions = []
    if usuario_id is not None:
        conditions.append(TelefoniaRamais.usuario_id == usuario_id)
    if matricula:
        conditions.append(TelefoniaRamais.matricula == str(matricula).strip())
    if not conditions:
        return []

    ramais = TelefoniaRamais.query.filter(or_(*conditions)).all()
    if not ramais:
        return []

    all_queue_codes = [
        c.asterisk_queue
        for c in TelefoniaFilasConfig.query.all()
        if getattr(c, "asterisk_queue", None)
    ]
    now_local = datetime.now(ZoneInfo("America/Sao_Paulo")).replace(tzinfo=None, microsecond=0)
    disconnected_ramais: List[str] = []

    redis_client = get_redis_client()
    for ramal_cfg in ramais:
        ramal = str(ramal_cfg.ramal).strip()
        if not ramal:
            continue

        assigned = [q.strip() for q in (ramal_cfg.queues or "").split(",") if q.strip()]
        live_queues: List[str] = []
        if redis_client is not None:
            try:
                raw_live = redis_client.hget(REDIS_KEY_AGENTS, ramal)
                if raw_live:
                    parsed = json.loads(raw_live)
                    if isinstance(parsed.get("activeQueues"), list):
                        live_queues = [str(q).strip() for q in parsed["activeQueues"] if str(q).strip()]
            except Exception:
                pass

        queues_to_remove = list(dict.fromkeys([*assigned, *live_queues, *all_queue_codes]))
        if queues_to_remove:
            try:
                with open_ami_client() as ami:
                    for q in queues_to_remove:
                        ami.queue_remove(queue=q, interface=f"PJSIP/{ramal}")
            except (AmiError, OSError):
                pass

        clear_supervisor_queue_hold(ramal)
        ramal_cfg.status_registro = "offline"
        mat_val = (ramal_cfg.matricula or matricula or "").strip()

        if mat_val:
            open_logins = HistoricoLogin.query.filter_by(matricula=mat_val, logout_at=None).all()
            for row in open_logins:
                row.logout_at = now_local

            open_timelines = HistoricoEstadosTimeline.query.filter_by(matricula=mat_val, fim_estado=None).all()
            for row in open_timelines:
                row.fim_estado = now_local
                if row.inicio_estado:
                    start_naive = (
                        row.inicio_estado.replace(tzinfo=None)
                        if getattr(row.inicio_estado, "tzinfo", None)
                        else row.inicio_estado
                    )
                    row.duracao_segundos = max(0, int((now_local - start_naive).total_seconds()))

        updated_state = update_agent_redis_optimistic(
            ramal,
            online=False,
            global_status="offline",
            active_queues=[],
            status_registro="offline",
        )
        emit_telephony_socket(
            "agent_status_change",
            updated_state
            or {
                "ramal": ramal,
                "matricula": mat_val or ramal,
                "online": False,
                "globalStatus": "offline",
                "activeQueues": [],
                "status_registro": "offline",
                "atividade_atual": "Desconectado",
            },
        )
        disconnected_ramais.append(ramal)

    if disconnected_ramais:
        emit_telephony_socket(
            "queue_update",
            {"type": "telephony", "servidor": Config.ASTERISK_SERVER_NAME},
        )
    return disconnected_ramais


def get_team_extensions_summary() -> List[Dict[str, Any]]:
    ramais = TelefoniaRamais.query.order_by(TelefoniaRamais.ramal).all()
    active_codes = get_active_queue_codes()
    users_by_id = {u.id: u for u in Usuarios.query.all()}
    funcs_by_mat = {
        str(f.matricula).strip(): f
        for f in Funcionarios.query.all()
        if f.matricula
    }

    redis_agents: Dict[str, Dict[str, Any]] = {}
    client = get_redis_client()
    if client is not None:
        try:
            for k, v in client.hgetall(REDIS_KEY_AGENTS).items():
                redis_agents[str(k)] = json.loads(v)
        except Exception:
            pass

    now_sp = _now_sp_aware()
    server_now_iso = now_sp.isoformat()
    rows: List[Dict[str, Any]] = []
    for r in ramais:
        user_obj = users_by_id.get(r.usuario_id) if r.usuario_id else None
        mat = str(r.matricula or (user_obj.matricula if user_obj else "") or "").strip()
        func_obj = funcs_by_mat.get(mat) if mat else None
        live = sanitize_live_agent_state(redis_agents.get(r.ramal) or {})
        assigned = filter_active_queue_codes(r.queues, active_codes=active_codes)
        raw_active = live.get("activeQueues") if isinstance(live.get("activeQueues"), list) else []
        active_queues = filter_active_queue_codes(raw_active, active_codes=active_codes)
        global_status = live.get("globalStatus") or ("idle" if live.get("online") else "offline")
        pause_elapsed = (
            _compute_pause_elapsed_seconds(live.get("lastPauseAt"), now_sp)
            if global_status == "pause"
            else 0
        )
        rows.append(
            {
                "id": r.id,
                "ramal": r.ramal,
                "display_name": r.display_name or (user_obj.nome if user_obj else f"Ramal {r.ramal}"),
                "usuario_id": r.usuario_id,
                "usuario_nome": user_obj.nome if user_obj else None,
                "usuario_login": user_obj.login if user_obj else None,
                "perfil": user_obj.perfil if user_obj else None,
                "categoria_perfil": classify_profile_category(user_obj.perfil) if user_obj else "agents",
                "matricula": mat or None,
                "supervisor": func_obj.supervisor if func_obj else None,
                "equipe": func_obj.equipe if func_obj else (user_obj.equipe_filtro if user_obj else None),
                "queues_vinculadas": assigned,
                "activeQueues": active_queues,
                "online": bool(live.get("online", False)),
                "globalStatus": global_status,
                "pauseType": live.get("pauseType"),
                "lastPauseAt": live.get("lastPauseAt"),
                "pauseElapsedSeconds": pause_elapsed,
                "serverNow": server_now_iso,
                "atividade_atual": live.get("atividade_atual") or ("Disponível" if live.get("online") else "Offline"),
                "status_registro": live.get("status_registro") or r.status_registro or "offline",
                "webrtc_enabled": bool(r.webrtc_enabled),
                "allow_internal_calls": bool(r.allow_internal_calls),
                "ativo": r.ativo,
            }
        )
    return rows


def resolve_transfer_destination(
    destino_raw: Any,
    tipo_destino_raw: Any,
    current_ramal: str,
    transfer_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Valida destino de transferência (fila ou ramal ativo) conforme política definida pelo Admin."""
    cfg = transfer_cfg or get_telephony_transfer_config()
    allowed_targets = str(cfg.get("transfer_targets") or "ambos").strip().lower()
    clean_dest = str(destino_raw or "").strip()
    clean_type = str(tipo_destino_raw or "").strip().lower()
    if not clean_dest:
        raise ValueError("Informe o setor (fila) ou atendente (ramal) de destino.")

    queue_match = (
        TelefoniaFilasConfig.query.filter(
            TelefoniaFilasConfig.ativo.is_(True),
            (TelefoniaFilasConfig.codigo == clean_dest.lower())
            | (TelefoniaFilasConfig.asterisk_queue == clean_dest.lower())
            | (TelefoniaFilasConfig.ramal_acesso == clean_dest),
        ).first()
        if clean_type != "ramal"
        else None
    )
    if queue_match:
        channel = str(queue_match.canal or "voz").strip().lower()
        if channel not in TELEPHONY_VOICE_CHANNELS:
            raise ValueError(f"A fila '{queue_match.nome_exibicao}' não é um setor de telefonia de voz.")
        if allowed_targets == "ramais":
            raise PermissionError("O administrador restringiu transferências apenas para ramais/atendentes.")
        exten = str(queue_match.ramal_acesso or queue_match.asterisk_queue).strip()
        return {
            "tipo_destino": "fila",
            "codigo": queue_match.codigo,
            "asterisk_queue": queue_match.asterisk_queue,
            "exten": exten,
            "label": queue_match.nome_exibicao or queue_match.codigo,
        }

    ramal_match = (
        TelefoniaRamais.query.filter_by(ramal=clean_dest, ativo=True).first()
        if clean_type != "fila"
        else None
    )
    if ramal_match:
        if allowed_targets == "filas":
            raise PermissionError("O administrador restringiu transferências apenas para filas/setores.")
        if str(ramal_match.ramal).strip() == str(current_ramal).strip():
            raise ValueError("Não é possível transferir a chamada para o seu próprio ramal.")
        if not ramal_match.webrtc_enabled:
            raise ValueError(f"O ramal {ramal_match.ramal} está com WebRTC desativado.")
        return {
            "tipo_destino": "ramal",
            "codigo": ramal_match.ramal,
            "asterisk_queue": None,
            "exten": ramal_match.ramal,
            "label": f"{ramal_match.display_name or 'Ramal'} ({ramal_match.ramal})",
        }

    raise LookupError("Destino de transferência não encontrado ou inativo.")


def get_transfer_targets_payload(current_ramal: str) -> Dict[str, Any]:
    """Lista filas e/ou atendentes disponíveis para transferência de acordo com a regra do Admin."""
    cfg = get_telephony_transfer_config()
    mode = str(cfg.get("transfer_mode") or "ambos").strip().lower()
    allowed_targets = str(cfg.get("transfer_targets") or "ambos").strip().lower()

    filas_out: List[Dict[str, Any]] = []
    if mode != "desativado" and allowed_targets in ("filas", "ambos"):
        live_by_code = {str(item.get("codigo") or ""): item for item in get_live_queues(include_inactive=False)}
        rows = (
            TelefoniaFilasConfig.query.filter_by(ativo=True)
            .order_by(TelefoniaFilasConfig.id.asc())
            .all()
        )
        for q in rows:
            channel = str(q.canal or "voz").strip().lower()
            if channel not in TELEPHONY_VOICE_CHANNELS:
                continue
            live = live_by_code.get(q.codigo) or {}
            filas_out.append(
                {
                    "id": q.id,
                    "codigo": q.codigo,
                    "asterisk_queue": q.asterisk_queue,
                    "nome": q.nome_exibicao,
                    "ramal_acesso": q.ramal_acesso,
                    "available": int(live.get("available") or 0),
                    "talking": int(live.get("talking") or 0),
                    "waiting": int(live.get("waiting") or 0),
                    "loggedIn": int(live.get("loggedIn") or 0),
                }
            )

    ramais_out: List[Dict[str, Any]] = []
    if mode != "desativado" and allowed_targets in ("ramais", "ambos"):
        active_codes = get_active_queue_codes()
        summary = get_team_extensions_summary()
        for item in summary:
            if not item.get("ativo", True) or not item.get("webrtc_enabled", True):
                continue
            if str(item.get("ramal") or "").strip() == str(current_ramal).strip():
                continue
            reg_status = str(item.get("status_registro") or "offline").strip().lower()
            is_reg = reg_status in ("registered", "reachable", "created", "updated")
            is_online = bool(item.get("online"))
            g_status = str(item.get("globalStatus") or ("idle" if is_online else "offline")).strip().lower()
            ramais_out.append(
                {
                    "id": item.get("id"),
                    "ramal": item.get("ramal"),
                    "display_name": item.get("display_name") or f"Ramal {item.get('ramal')}",
                    "perfil": item.get("perfil"),
                    "categoria_perfil": item.get("categoria_perfil"),
                    "queues": filter_active_queue_codes(item.get("queues_vinculadas") or [], active_codes=active_codes),
                    "online": is_online,
                    "globalStatus": g_status,
                    "atividade_atual": item.get("atividade_atual") or ("Disponível" if is_online else ("WebRTC Pronto" if is_reg else "Desconectado")),
                    "status_registro": reg_status,
                    "webrtc_registered": is_reg,
                }
            )
        ramais_out.sort(
            key=lambda x: (
                0 if (x["online"] and x["globalStatus"] == "idle") else (1 if x["webrtc_registered"] else 2),
                str(x.get("display_name") or ""),
            )
        )

    return {
        "config": cfg,
        "filas": filas_out,
        "ramais": ramais_out,
    }


def parse_time_value(raw: Any) -> Optional[time]:
    """Converte strings HH:MM ou HH:MM:SS para datetime.time de forma segura."""
    if raw is None:
        return None
    if isinstance(raw, time):
        return raw
    txt = str(raw).strip()
    if not txt:
        return None
    for fmt in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(txt[:8], fmt).time()
        except ValueError:
            continue
    return None


def classify_profile_category(perfil: Optional[str]) -> str:
    """Agrupa perfis de acesso em Agents, Supervisores ou Staff."""
    p = str(perfil or "").lower().strip()
    if p in ("operador", "agent", "agente"):
        return "agents"
    if p in ("supervisor", "supervisor_treinamento", "coordenacao", "coordenador"):
        return "supervisores"
    return "staff"


def default_cargo_for_profile(perfil: Optional[str]) -> str:
    p = str(perfil or "").lower().strip()
    mapping = {
        "operador": "Operador de Atendimento",
        "supervisor": "Supervisor de Atendimento",
        "supervisor_treinamento": "Supervisor de Treinamento",
        "coordenacao": "Coordenador de Operações",
        "planejamento_trafego": "Analista de Planejamento WFM",
        "gerencial": "Gerente de Operações",
        "admin": "Administrador WFM / Telefonia",
        "dev": "Desenvolvedor / Staff",
        "tv": "Visualizador Wallboard",
    }
    return mapping.get(p, "Operador de Atendimento")


def get_next_free_extension(start: int = 1001) -> str:
    existing = {str(r.ramal).strip() for r in TelefoniaRamais.query.all() if r.ramal}
    candidate = max(1001, start)
    while str(candidate) in existing:
        candidate += 1
    return str(candidate)


def enrich_user_dict(
    user_obj: Usuarios,
    ramais_by_uid: Optional[Dict[int, TelefoniaRamais]] = None,
    ramais_by_mat: Optional[Dict[str, TelefoniaRamais]] = None,
    funcs_by_mat: Optional[Dict[str, Funcionarios]] = None,
    active_codes: Optional[set[str]] = None,
) -> Dict[str, Any]:
    """Combina dados do usuario com ramal SIP vinculado e cadastro no RH."""
    base = user_obj.to_dict()
    mat = str(user_obj.matricula or "").strip()

    ramal_obj = None
    if ramais_by_uid is not None:
        ramal_obj = ramais_by_uid.get(user_obj.id)
    else:
        ramal_obj = TelefoniaRamais.query.filter_by(usuario_id=user_obj.id).first()

    if not ramal_obj and mat:
        if ramais_by_mat is not None:
            ramal_obj = ramais_by_mat.get(mat)
        else:
            ramal_obj = TelefoniaRamais.query.filter_by(matricula=mat).first()

    func_obj = None
    if mat:
        if funcs_by_mat is not None:
            func_obj = funcs_by_mat.get(mat)
        else:
            func_obj = Funcionarios.query.filter_by(matricula=mat).first()

    ramal_val = (ramal_obj.ramal if ramal_obj else None) or (func_obj.ramal if func_obj else None)
    raw_queues = (ramal_obj.queues if ramal_obj else None) or (func_obj.queue if func_obj else None) or ""
    queues_val = filter_active_queue_codes(raw_queues, active_codes=active_codes)
    base["categoria_perfil"] = classify_profile_category(user_obj.perfil)
    base["ramal"] = ramal_val
    base["ramal_id"] = ramal_obj.id if ramal_obj else None
    base["allow_internal_calls"] = bool(ramal_obj.allow_internal_calls) if ramal_obj else False
    base["queues"] = queues_val
    base["funcionario_vinculado"] = bool(func_obj)
    base["cargo"] = func_obj.cargo if func_obj else default_cargo_for_profile(user_obj.perfil)
    base["supervisor"] = func_obj.supervisor if func_obj else None
    base["coordenador"] = func_obj.coordenador if func_obj else None
    base["celula"] = func_obj.celula if func_obj else user_obj.equipe_filtro
    base["canal"] = func_obj.canal if func_obj else None
    base["horario_entrada"] = (
        func_obj.horario_entrada.strftime("%H:%M") if func_obj and func_obj.horario_entrada else None
    )
    base["horario_saida"] = (
        func_obj.horario_saida.strftime("%H:%M") if func_obj and func_obj.horario_saida else None
    )
    base["carga_horaria"] = func_obj.carga_horaria if func_obj else None
    return base


def sync_collaborator_bindings(
    *,
    usuario: Optional[Usuarios] = None,
    funcionario: Optional[Funcionarios] = None,
    ramal_number: Optional[str] = None,
    queues: Optional[Any] = None,
    criar_no_rh: bool = True,
    nome_completo: Optional[str] = None,
    matricula: Optional[str] = None,
    perfil: Optional[str] = None,
    cargo: Optional[str] = None,
    supervisor: Optional[str] = None,
    coordenador: Optional[str] = None,
    celula: Optional[str] = None,
    equipe: Optional[str] = None,
    canal: Optional[str] = None,
    horario_entrada: Optional[Any] = None,
    horario_saida: Optional[Any] = None,
    carga_horaria: Optional[str] = None,
    editor_name: str = "Sistema WFM",
    editor_id: Optional[int] = None,
    reload_ami: bool = True,
    allow_internal_calls: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Sincroniza de forma bidirecional Usuarios <-> Funcionarios (RH) <-> TelefoniaRamais (Asterisk),
    garantindo que operadores tenham matricula, ramal, cargo, supervisor, canal e filas alinhados.
    """
    resolved_mat = str(
        matricula
        or (funcionario.matricula if funcionario else None)
        or (usuario.matricula if usuario else None)
        or ""
    ).strip() or None

    resolved_nome = str(
        nome_completo
        or (funcionario.nome_completo if funcionario else None)
        or (usuario.nome if usuario else None)
        or ""
    ).strip()

    resolved_perfil = str(perfil or (usuario.perfil if usuario else None) or "operador").strip().lower()

    if queues is not None:
        queues_csv = ",".join(filter_active_queue_codes(queues))
    else:
        queues_csv = None

    raw_ramal = str(ramal_number).strip() if ramal_number is not None else ""
    if raw_ramal.lower() == "auto":
        resolved_ramal = get_next_free_extension()
    elif raw_ramal:
        resolved_ramal = raw_ramal
    else:
        resolved_ramal = None

    # 1. Localiza ou cria Funcionario (RH) se houver matricula
    if not funcionario and resolved_mat:
        funcionario = Funcionarios.query.filter_by(matricula=resolved_mat).first()

    created_rh = False
    if not funcionario and criar_no_rh and resolved_mat and resolved_nome:
        default_canal = canal or (
            "Receptivo"
            if resolved_perfil in ("operador", "supervisor", "supervisor_treinamento")
            else "Gestão"
        )
        ent_time = parse_time_value(horario_entrada)
        sai_time = parse_time_value(horario_saida)
        if not ent_time and resolved_perfil == "operador":
            ent_time = parse_time_value("08:00:00")
            sai_time = sai_time or parse_time_value("14:20:00")
            carga_horaria = carga_horaria or "06:20"

        funcionario = Funcionarios(
            matricula=resolved_mat,
            nome_completo=resolved_nome,
            status_atual="Ativo",
            cargo=cargo or default_cargo_for_profile(resolved_perfil),
            celula=celula or ("Atendimento N1" if resolved_perfil == "operador" else "Gestão"),
            equipe=equipe or celula or ("Operação Telefonia" if resolved_perfil == "operador" else "Staff / Gestão"),
            canal=default_canal,
            supervisor=supervisor or ("Mariana Ribeiro" if resolved_perfil == "operador" else None),
            coordenador=coordenador or "Rafael Monteiro",
            horario_entrada=ent_time,
            horario_saida=sai_time,
            carga_horaria=carga_horaria or ("06:20" if resolved_perfil == "operador" else "08:48"),
            ramal=resolved_ramal,
            login_xcally=resolved_ramal,
            queue=queues_csv if queues_csv is not None else (resolve_default_active_queue_csv() if resolved_perfil == "operador" else None),
        )
        db.session.add(funcionario)
        db.session.add(
            FuncionariosLog(
                metodo="CRIACAO",
                matricula_funcionario=resolved_mat,
                alterado_por=editor_name,
                id_usuario_alteracao=editor_id,
                detalhes=[],
            )
        )
        created_rh = True
    elif funcionario:
        if resolved_nome:
            funcionario.nome_completo = resolved_nome
        if cargo:
            funcionario.cargo = cargo
        if supervisor is not None and supervisor != "":
            funcionario.supervisor = supervisor
        if coordenador is not None and coordenador != "":
            funcionario.coordenador = coordenador
        if celula is not None and celula != "":
            funcionario.celula = celula
        if equipe is not None and equipe != "":
            funcionario.equipe = equipe
        if canal is not None and canal != "":
            funcionario.canal = canal
        if horario_entrada:
            parsed_e = parse_time_value(horario_entrada)
            if parsed_e:
                funcionario.horario_entrada = parsed_e
        if horario_saida:
            parsed_s = parse_time_value(horario_saida)
            if parsed_s:
                funcionario.horario_saida = parsed_s
        if carga_horaria:
            funcionario.carga_horaria = carga_horaria
        if resolved_ramal:
            funcionario.ramal = resolved_ramal
            funcionario.login_xcally = resolved_ramal
        if queues_csv is not None:
            funcionario.queue = queues_csv

    # 2. Localiza Usuarios se ainda nao passado
    if not usuario and resolved_mat:
        usuario = Usuarios.query.filter_by(matricula=resolved_mat).first()
    if usuario:
        if resolved_nome and nome_completo:
            usuario.nome = resolved_nome
        if resolved_mat and not usuario.matricula:
            conflict = Usuarios.query.filter(Usuarios.matricula == resolved_mat, Usuarios.id != usuario.id).first()
            if not conflict:
                usuario.matricula = resolved_mat

    # 3. Vincula TelefoniaRamais (Asterisk WebRTC) se informado ramal
    ramal_cfg = None
    asterisk_changed = False
    if resolved_ramal:
        # Remove vinculo antigo de outros ramais do mesmo operador para manter 1:1 limpo
        if usuario:
            for old_r in TelefoniaRamais.query.filter(
                TelefoniaRamais.usuario_id == usuario.id,
                TelefoniaRamais.ramal != resolved_ramal,
            ).all():
                old_r.usuario_id = None
                if resolved_mat and old_r.matricula == resolved_mat:
                    old_r.matricula = None
        if resolved_mat:
            for old_r in TelefoniaRamais.query.filter(
                TelefoniaRamais.matricula == resolved_mat,
                TelefoniaRamais.ramal != resolved_ramal,
            ).all():
                old_r.matricula = None

        ramal_cfg = TelefoniaRamais.query.filter_by(ramal=resolved_ramal).first()
        default_queue = resolve_default_active_queue_csv() if resolved_perfil == "operador" else ""
        active_codes = get_active_queue_codes()
        existing_ramal_csv = ",".join(filter_active_queue_codes(ramal_cfg.queues, active_codes=active_codes)) if ramal_cfg else ""
        existing_func_csv = ",".join(filter_active_queue_codes(funcionario.queue, active_codes=active_codes)) if funcionario else ""
        effective_queues = (
            queues_csv
            if queues_csv is not None
            else (
                existing_ramal_csv
                or existing_func_csv
                or default_queue
            )
        )
        if not ramal_cfg:
            ramal_cfg = TelefoniaRamais(
                ramal=resolved_ramal,
                sip_username=resolved_ramal,
                sip_secret=os.getenv("ASTERISK_SIP_DEFAULT_SECRET", "AvlisSip2026!"),
                display_name=resolved_nome or f"Ramal {resolved_ramal}",
                webrtc_enabled=True,
                allow_internal_calls=bool(allow_internal_calls) if allow_internal_calls is not None else False,
                matricula=resolved_mat,
                usuario_id=usuario.id if usuario else None,
                queues=effective_queues,
                status_registro="offline",
                ativo=True,
            )
            db.session.add(ramal_cfg)
            asterisk_changed = True
        else:
            if resolved_nome:
                ramal_cfg.display_name = resolved_nome
            if resolved_mat:
                ramal_cfg.matricula = resolved_mat
            if usuario:
                ramal_cfg.usuario_id = usuario.id
            if queues_csv is not None:
                ramal_cfg.queues = queues_csv
            if allow_internal_calls is not None:
                ramal_cfg.allow_internal_calls = bool(allow_internal_calls)
            ramal_cfg.ativo = True
            asterisk_changed = True

        if funcionario:
            funcionario.ramal = resolved_ramal
            funcionario.login_xcally = resolved_ramal
            if effective_queues and not funcionario.queue:
                funcionario.queue = effective_queues

    db.session.flush()
    if asterisk_changed:
        sync_asterisk_custom_configs(reload_ami=reload_ami)

    return {
        "usuario": usuario,
        "funcionario": funcionario,
        "ramal_cfg": ramal_cfg,
        "ramal": ramal_cfg.ramal if ramal_cfg else (funcionario.ramal if funcionario else None),
        "created_rh": created_rh,
    }
