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
_TZ_SP = ZoneInfo("America/Sao_Paulo")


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

        is_agent_role = (classify_profile_category(user_obj.perfil) == "agents") if user_obj else True
        has_assigned_queues = bool((r.queues or "").strip())
        has_live_queues = bool(live and (live.get("activeQueues") or []))
        if not is_agent_role and not has_assigned_queues and not has_live_queues:
            continue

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
                live_state = sanitize_live_agent_state(json.loads(raw))
        except Exception:
            pass

    return {
        "ramal": ramal_cfg.ramal,
        "sip_username": ramal_cfg.sip_username,
        "sip_secret": ramal_cfg.sip_secret,
        "display_name": ramal_cfg.display_name,
        "webrtc_enabled": ramal_cfg.webrtc_enabled,
        "allow_internal_calls": bool(ramal_cfg.allow_internal_calls),
        "queues": [q.strip() for q in (ramal_cfg.queues or "").split(",") if q.strip()],
        "wss_url": Config.ASTERISK_WSS_URL,
        "sip_domain": Config.ASTERISK_SIP_DOMAIN,
        "ice_servers": get_ice_servers(),
        "status_registro": (live_state or {}).get("status_registro") or ramal_cfg.status_registro,
        "serverNow": _now_sp_aware().isoformat(),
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


BUILTIN_QUEUES = {"atendimento_n1", "suporte_n2", "retencao", "comercial"}
BUILTIN_RAMAIS = {"1001", "1002", "1003", "1004"}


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
            # 1. Filas customizadas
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
            for q in custom_queues:
                if q.asterisk_queue not in BUILTIN_QUEUES:
                    queues_lines.extend(
                        [
                            f"[{q.asterisk_queue}](queue-base)",
                            f"strategy = {q.strategy or 'rrmemory'}",
                            f"timeout = {int(q.timeout or 20)}",
                            "",
                        ]
                    )
                if q.ramal_acesso and q.asterisk_queue not in BUILTIN_QUEUES:
                    extens_lines.extend(
                        [
                            f"exten => {q.ramal_acesso},1,NoOp(Entrada direta fila {q.asterisk_queue})",
                            " same => n,Answer()",
                            " same => n,MixMonitor(/var/spool/asterisk/monitor/${UNIQUEID}.wav,b)",
                            f" same => n,Queue({q.asterisk_queue},t,,,300)",
                            " same => n,Hangup()",
                            "",
                        ]
                    )

            # 2. Ramais WebRTC ativos (1001..1999) com contexto por permissao do Admin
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
            ensure_default_ura_sounds(custom_dir)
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
        "descricao": "Reproduzida ao discar 7000 ou receber chamada externa na entrada.",
        "texto_padrao": "Olá! Bem-vindo à central de atendimento. Digite 1 para Atendimento N1, 2 para Suporte Técnico, 3 para Retenção, 4 para Comercial, ou aguarde na linha.",
    },
    "invalida": {
        "slot": "invalida",
        "filename": "ura_invalida.wav",
        "titulo": "Mensagem de Opção Inválida",
        "descricao": "Reproduzida quando o chamador pressiona uma tecla fora do menu.",
        "texto_padrao": "Opção inválida. Por favor, tente novamente.",
    },
}


def _ura_bundled_sounds_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "asterisk" / "sounds"


def _ura_custom_sounds_dir(custom_dir: Optional[Path] = None) -> Path:
    base = custom_dir or Path(os.getenv("ASTERISK_CUSTOM_DIR", "/etc/asterisk/custom").strip() or "/etc/asterisk/custom")
    return base / "sounds"


def ensure_default_ura_sounds(custom_dir: Optional[Path] = None) -> List[str]:
    copied: List[str] = []
    bundled_dir = _ura_bundled_sounds_dir()
    target_dir = _ura_custom_sounds_dir(custom_dir)
    if not bundled_dir.exists():
        return copied
    target_dir.mkdir(parents=True, exist_ok=True)
    for meta in URA_SOUND_SLOTS.values():
        fname = meta["filename"]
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


def resolve_ura_sound_file(slot: str) -> Optional[Path]:
    meta = URA_SOUND_SLOTS.get(str(slot or "").strip().lower())
    if not meta:
        return None
    fname = meta["filename"]
    custom_file = _ura_custom_sounds_dir() / fname
    if custom_file.is_file() and custom_file.stat().st_size > 44:
        return custom_file
    bundled_file = _ura_bundled_sounds_dir() / fname
    if bundled_file.is_file() and bundled_file.stat().st_size > 44:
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
    except Exception:
        pass
    stat = path.stat()
    return {
        "size_bytes": stat.st_size,
        "duration_seconds": duration_sec,
        "sample_rate": sample_rate,
        "channels": channels,
        "updated_at": datetime.fromtimestamp(stat.st_mtime, _TZ_SP).isoformat(),
    }


def get_ura_sounds_status() -> List[Dict[str, Any]]:
    bundled_dir = _ura_bundled_sounds_dir()
    custom_dir = _ura_custom_sounds_dir()
    rows: List[Dict[str, Any]] = []
    for slot_key, meta in URA_SOUND_SLOTS.items():
        fname = meta["filename"]
        active_file = resolve_ura_sound_file(slot_key)
        bundled_file = bundled_dir / fname
        custom_file = custom_dir / fname
        is_custom = False
        if custom_file.is_file() and bundled_file.is_file():
            try:
                is_custom = _file_sha256(custom_file) != _file_sha256(bundled_file)
            except OSError:
                is_custom = False
        elif custom_file.is_file():
            is_custom = True

        info: Dict[str, Any] = {
            **meta,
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


def save_ura_sound(slot: str, raw_bytes: bytes) -> Dict[str, Any]:
    meta = URA_SOUND_SLOTS.get(str(slot or "").strip().lower())
    if not meta:
        raise ValueError("Slot de URA inválido. Use 'principal' ou 'invalida'.")
    if not raw_bytes or len(raw_bytes) <= 44:
        raise ValueError("Arquivo de áudio vazio ou inválido.")
    if len(raw_bytes) > 10 * 1024 * 1024:
        raise ValueError("Arquivo excede o limite de 10 MB.")

    try:
        with wave.open(io.BytesIO(raw_bytes), "rb") as w:
            channels = w.getnchannels()
            sampwidth = w.getsampwidth()
            framerate = w.getframerate()
            nframes = w.getnframes()
    except wave.Error as exc:
        raise ValueError(f"Formato inválido: envie um WAV PCM válido ({exc}).") from exc

    if channels != 1 or sampwidth != 2 or framerate not in (8000, 16000) or nframes <= 0:
        raise ValueError("O arquivo WAV deve estar em PCM 16-bit Mono (8000 Hz ou 16000 Hz).")

    target_dir = _ura_custom_sounds_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / meta["filename"]
    target_path.write_bytes(raw_bytes)
    try:
        os.chmod(target_path, 0o644)
    except OSError:
        pass
    return next(item for item in get_ura_sounds_status() if item["slot"] == meta["slot"])


def restore_ura_sound(slot: str) -> Dict[str, Any]:
    meta = URA_SOUND_SLOTS.get(str(slot or "").strip().lower())
    if not meta:
        raise ValueError("Slot de URA inválido. Use 'principal' ou 'invalida'.")
    bundled_file = _ura_bundled_sounds_dir() / meta["filename"]
    if not bundled_file.is_file():
        raise FileNotFoundError("Áudio padrão da URA não encontrado no servidor.")
    target_dir = _ura_custom_sounds_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / meta["filename"]
    shutil.copyfile(bundled_file, target_path)
    try:
        os.chmod(target_path, 0o644)
    except OSError:
        pass
    return next(item for item in get_ura_sounds_status() if item["slot"] == meta["slot"])


def emit_telephony_socket(event_name: str, payload: Dict[str, Any]) -> None:
    """Emite evento Socket.IO de forma segura sem falhar em scripts/testes isolados."""
    try:
        from app import socketio
        socketio.emit(event_name, payload)
    except Exception:
        pass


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
        assigned = [q.strip() for q in (r.queues or "").split(",") if q.strip()]
        active_queues = live.get("activeQueues") if isinstance(live.get("activeQueues"), list) else []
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
    queues_val = [
        q.strip()
        for q in ((ramal_obj.queues if ramal_obj else None) or (func_obj.queue if func_obj else None) or "").split(",")
        if q.strip()
    ]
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
        if isinstance(queues, list):
            queues_csv = ",".join(str(q).strip() for q in queues if str(q).strip())
        else:
            queues_csv = ",".join(q.strip() for q in str(queues).split(",") if q.strip())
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
            queue=queues_csv if queues_csv is not None else ("atendimento_n1" if resolved_perfil == "operador" else None),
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
        default_queue = "atendimento_n1" if resolved_perfil == "operador" else ""
        effective_queues = (
            queues_csv
            if queues_csv is not None
            else (
                (ramal_cfg.queues if ramal_cfg else None)
                or (funcionario.queue if funcionario else None)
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
