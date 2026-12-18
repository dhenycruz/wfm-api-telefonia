"""
Serviço de Telefonia (WebRTC + Asterisk AMI + Redis).
Centraliza leitura de estado em tempo real, provisionamento de estação do operador
e envio de comandos AMI sem depender de XCally ou nomes fixos MDS/MESP.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional

import redis
from sqlalchemy import text

from config import Config
from database.connection import db
from database.models import (
    FilasTelefonia,
    Funcionarios,
    TelefoniaCurvasIntraday,
    TelefoniaFilasConfig,
    TelefoniaRamais,
)
from services.ami_client import AmiError, AmiSyncClient

REDIS_KEY_QUEUES = "wfm:telephony:queues"
REDIS_KEY_AGENTS = "wfm:telephony:agents"
REDIS_KEY_CALLS_ACTIVE = "wfm:telephony:calls:active"
REDIS_KEY_HEARTBEAT = "wfm:telephony:ami_heartbeat"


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


def get_live_queues(servidor: Optional[str] = None) -> List[Dict[str, Any]]:
    """Retorna filas ao vivo do Redis (Worker AMI) com fallback para o banco de dados."""
    client = get_redis_client()
    if client is not None:
        try:
            raw_map = client.hgetall(REDIS_KEY_QUEUES)
            if raw_map:
                queues = [json.loads(val) for val in raw_map.values()]
                if servidor:
                    queues = [q for q in queues if (q.get("servidor") or "").upper() == servidor.upper()]
                queues.sort(key=lambda q: int(q.get("id") or 0))
                if queues:
                    return queues
        except Exception:
            pass

    query = FilasTelefonia.query
    if servidor:
        query = query.filter_by(servidor=servidor)
    else:
        server_rows = query.filter_by(servidor=Config.ASTERISK_SERVER_NAME).all()
        if server_rows:
            return [f.to_dict() for f in server_rows]
    return [f.to_dict() for f in query.all()]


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
    now_iso = datetime.now().isoformat()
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
        live = redis_agents_by_ramal.get(r.ramal) or (redis_agents_by_mat.get(mat) if mat else None)
        if live:
            rows.append(live)
            continue

        func_obj = funcionarios.get(mat) if mat else None
        fullname = (func_obj.nome_completo if func_obj else None) or r.display_name or f"Ramal {r.ramal}"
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
                "queue": r.queues or "",
                "vqs": r.queues or "",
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
    for ramal, live in redis_agents_by_ramal.items():
        if ramal not in seen_ramais:
            rows.append(live)

    supervisores: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        sup = row.get("supervisor") or "Operação"
        supervisores.setdefault(sup, []).append(row)

    return {
        "timestamp": now_iso,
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


def get_station_payload(usuario: Any, ramal_override: Optional[str] = None) -> Optional[Dict[str, Any]]:
    ramal_cfg = resolve_user_extension(usuario, ramal_override=ramal_override)
    if not ramal_cfg:
        return None

    client = get_redis_client()
    live_state = None
    if client is not None:
        try:
            raw = client.hget(REDIS_KEY_AGENTS, ramal_cfg.ramal)
            if raw:
                live_state = json.loads(raw)
        except Exception:
            pass

    return {
        "ramal": ramal_cfg.ramal,
        "sip_username": ramal_cfg.sip_username,
        "sip_secret": ramal_cfg.sip_secret,
        "display_name": ramal_cfg.display_name,
        "webrtc_enabled": ramal_cfg.webrtc_enabled,
        "queues": [q.strip() for q in (ramal_cfg.queues or "").split(",") if q.strip()],
        "wss_url": Config.ASTERISK_WSS_URL,
        "sip_domain": Config.ASTERISK_SIP_DOMAIN,
        "ice_servers": get_ice_servers(),
        "status_registro": (live_state or {}).get("status_registro") or ramal_cfg.status_registro,
        "live_state": live_state,
    }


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
