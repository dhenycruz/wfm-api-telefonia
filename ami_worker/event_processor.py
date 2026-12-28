"""
Processador determinístico de eventos AMI para Redis, PostgreSQL e Socket.IO.
Preserva os contratos WFM (filas_telefonia, historico_login, historico_estados_timeline,
calls_report e telefonia_curvas_intraday) sem dependência de XCally ou nomes fixos MDS/MESP.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional
from zoneinfo import ZoneInfo

from database.connection import db
from database.models import (
    CallsReport,
    FilasTelefonia,
    Funcionarios,
    HistoricoEstadosTimeline,
    HistoricoLogin,
    SessaoUsuario,
    TelefoniaCurvasIntraday,
    TelefoniaFilasConfig,
    TelefoniaRamais,
)
from services.ami_client import extract_ramal_from_interface

logger = logging.getLogger("ami_worker.processor")

TZ_SAO_PAULO = ZoneInfo("America/Sao_Paulo")

REDIS_KEY_QUEUES = "wfm:telephony:queues"
REDIS_KEY_AGENTS = "wfm:telephony:agents"
REDIS_KEY_CALLS_ACTIVE = "wfm:telephony:calls:active"
REDIS_KEY_HEARTBEAT = "wfm:telephony:ami_heartbeat"

# Estados PJSIP/DeviceState do Asterisk (ast_device_state)
DEVICE_STATE_TALKING = {"2", "3", "7", "8", "INUSE", "BUSY", "RINGINUSE", "ONHOLD"}
DEVICE_STATE_RINGING = {"6", "RINGING"}
DEVICE_STATE_IDLE = {"1", "NOT_INUSE", "NOTINUSE"}
DEVICE_STATE_UNAVAILABLE = {"0", "4", "5", "UNKNOWN", "INVALID", "UNAVAILABLE"}


def now_sp() -> datetime:
    """Retorna datetime naive no fuso America/Sao_Paulo para compatibilidade com colunas TIMESTAMP."""
    return datetime.now(TZ_SAO_PAULO).replace(tzinfo=None, microsecond=0)


def now_sp_iso() -> str:
    """Retorna timestamp ISO com fuso explicito (-03:00) para parse seguro no navegador."""
    return datetime.now(TZ_SAO_PAULO).replace(microsecond=0).isoformat()


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _stable_agent_id(ramal: str, funcionario: Optional[Funcionarios], ramal_cfg: Optional[TelefoniaRamais]) -> int:
    if funcionario and funcionario.id:
        return int(funcionario.id)
    if ramal_cfg and ramal_cfg.id:
        return int(ramal_cfg.id)
    digits = "".join(ch for ch in str(ramal) if ch.isdigit())
    return int(digits) if digits else 9000


class AmiEventProcessor:
    """Aplica eventos AMI no estado em tempo real (Redis) e persistência WFM (SQLAlchemy)."""

    def __init__(
        self,
        redis_client: Optional[Any] = None,
        emit_fn: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        server_name: str = "PABX_PRINCIPAL",
        disconnect_stale_cb: Optional[Callable[[str, List[str]], None]] = None,
    ) -> None:
        self.redis = redis_client
        self.emit_fn = emit_fn
        self.server_name = server_name
        self.disconnect_stale_cb = disconnect_stale_cb
        # Cache em memória para reconciliação rápida de QueueStatus e fallback quando Redis estiver ausente
        self._queue_members_snapshot: Dict[str, Dict[str, Dict[str, Any]]] = {}
        self._queue_entries_snapshot: Dict[str, set[str]] = {}
        self._queues_state: Dict[str, Dict[str, Any]] = {}
        self._agents_state: Dict[str, Dict[str, Any]] = {}
        self._active_calls: Dict[str, Dict[str, Any]] = {}
        self._internal_calls: Dict[str, Dict[str, Any]] = {}
        self._uniqueid_aliases: Dict[str, str] = {}
        self._transfer_leg_counters: Dict[str, int] = {}
        self._consult_queue_uids: set[str] = set()
        self._events_count = 0

    def _emit(self, event_name: str, payload: Dict[str, Any]) -> None:
        if self.emit_fn:
            try:
                self.emit_fn(event_name, payload)
            except Exception as exc:
                logger.warning("Falha ao emitir evento Socket.IO '%s': %s", event_name, exc)

    def _save_queue_redis(self, queue_code: str, data: Dict[str, Any]) -> None:
        self._queues_state[queue_code] = data
        if self.redis is not None:
            try:
                self.redis.hset(REDIS_KEY_QUEUES, queue_code, json.dumps(data, ensure_ascii=False))
            except Exception as exc:
                logger.warning("Erro ao gravar fila '%s' no Redis: %s", queue_code, exc)

    def _get_queue_state(self, queue_code: str) -> Dict[str, Any]:
        if queue_code in self._queues_state:
            return dict(self._queues_state[queue_code])
        if self.redis is not None:
            try:
                raw = self.redis.hget(REDIS_KEY_QUEUES, queue_code)
                if raw:
                    parsed = json.loads(raw)
                    self._queues_state[queue_code] = parsed
                    return dict(parsed)
            except Exception:
                pass
        cfg = TelefoniaFilasConfig.query.filter_by(asterisk_queue=queue_code).first()
        display_name = cfg.nome_exibicao if cfg else queue_code
        return {
            "id": cfg.id if cfg else abs(hash(queue_code)) % 100000,
            "servidor": self.server_name,
            "codigo": queue_code,
            "name": display_name,
            "description": (cfg.descricao if cfg else display_name) or display_name,
            "strategy": cfg.strategy if cfg else "rrmemory",
            "type": "voice",
            "timeout": cfg.timeout if cfg else 20,
            "paused": 0,
            "loggedInDb": 0,
            "loggedIn": 0,
            "available": 0,
            "waiting": 0,
            "talking": 0,
            "busy": 0,
            "inUse": 0,
            "invalid": 0,
            "notInUse": 0,
            "onHold": 0,
            "ringing": 0,
            "ringInUse": 0,
            "unavailable": 0,
            "unknown": 0,
            "abandoned": 0,
            "answered": 0,
            "sumBillable": 0,
            "sumHoldTime": 0,
            "total": 0,
            "atualizado_em": now_sp().isoformat(),
        }

    def _save_agent_redis(self, ramal: str, data: Dict[str, Any]) -> None:
        self._agents_state[ramal] = data
        if self.redis is not None:
            try:
                self.redis.hset(REDIS_KEY_AGENTS, ramal, json.dumps(data, ensure_ascii=False))
            except Exception as exc:
                logger.warning("Erro ao gravar agente '%s' no Redis: %s", ramal, exc)

    def _get_agent_state(self, ramal: str) -> Optional[Dict[str, Any]]:
        # Lê Redis primeiro para preservar atualizações otimistas feitas pela API HTTP (ex: lastPauseAt)
        if self.redis is not None:
            try:
                raw = self.redis.hget(REDIS_KEY_AGENTS, ramal)
                if raw:
                    parsed = json.loads(raw)
                    self._agents_state[ramal] = parsed
                    return dict(parsed)
            except Exception:
                pass
        if ramal in self._agents_state:
            return dict(self._agents_state[ramal])
        return None

    def _save_active_call(self, uniqueid: str, data: Dict[str, Any]) -> None:
        self._active_calls[uniqueid] = data
        if self.redis is not None:
            try:
                self.redis.hset(REDIS_KEY_CALLS_ACTIVE, uniqueid, json.dumps(data, ensure_ascii=False))
            except Exception as exc:
                logger.warning("Erro ao salvar chamada ativa '%s' no Redis: %s", uniqueid, exc)

    def _remove_active_call(self, uniqueid: str) -> Optional[Dict[str, Any]]:
        removed = self._active_calls.pop(uniqueid, None)
        if self.redis is not None:
            try:
                if removed is None:
                    raw = self.redis.hget(REDIS_KEY_CALLS_ACTIVE, uniqueid)
                    if raw:
                        removed = json.loads(raw)
                self.redis.hdel(REDIS_KEY_CALLS_ACTIVE, uniqueid)
            except Exception:
                pass
        return removed

    def update_heartbeat(self, connected: bool, ami_host: str, ami_port: int) -> None:
        payload = {
            "connected": connected,
            "server": self.server_name,
            "ami_host": ami_host,
            "ami_port": ami_port,
            "events_processed": self._events_count,
            "last_seen": now_sp().isoformat(),
        }
        if self.redis is not None:
            try:
                self.redis.set(REDIS_KEY_HEARTBEAT, json.dumps(payload), ex=25)
            except Exception as exc:
                logger.warning("Erro ao atualizar heartbeat AMI no Redis: %s", exc)

    def _resolve_operator(self, ramal: str) -> Dict[str, Any]:
        ramal_cfg = TelefoniaRamais.query.filter_by(ramal=ramal).first()
        func_obj = None
        if ramal_cfg and ramal_cfg.matricula:
            func_obj = Funcionarios.query.filter_by(matricula=ramal_cfg.matricula).first()

        agent_id = _stable_agent_id(ramal, func_obj, ramal_cfg)
        matricula = (func_obj.matricula if func_obj else None) or (ramal_cfg.matricula if ramal_cfg else None) or ramal
        fullname = (
            (func_obj.nome_completo if func_obj else None)
            or (ramal_cfg.display_name if ramal_cfg else None)
            or f"Ramal {ramal}"
        )
        supervisor = (func_obj.supervisor if func_obj else None) or "Operação"
        coordenador = (func_obj.coordenador if func_obj else None) or "Coordenação"
        equipe = (func_obj.equipe if func_obj else None) or supervisor
        celula = (func_obj.celula if func_obj else None) or "Atendimento"
        canal = (func_obj.canal if func_obj else None) or "Voz WebRTC"
        email = (func_obj.email_institucional if func_obj else None) or ""
        queues_str = (ramal_cfg.queues if ramal_cfg else None) or (func_obj.queue if func_obj else None) or ""

        return {
            "id": agent_id,
            "ramal": ramal,
            "matricula": matricula,
            "fullname": fullname,
            "nome_completo": fullname,
            "supervisor": supervisor,
            "coordenador": coordenador,
            "coordenacao": coordenador,
            "equipe": equipe,
            "celula": celula,
            "canal": canal,
            "email": email,
            "queue": queues_str,
            "vqs": queues_str,
            "status_registro": ramal_cfg.status_registro if ramal_cfg else "offline",
        }

    def _get_member_pause_state(self, ramal: str) -> tuple[bool, Optional[str]]:
        for members in self._queue_members_snapshot.values():
            info = members.get(ramal)
            if info and info.get("paused"):
                return True, info.get("reason") or "Pausa"
        existing = self._get_agent_state(ramal) or {}
        if existing.get("pausedInQueue") or existing.get("globalStatus") == "pause":
            return True, existing.get("suspendedPauseType") or existing.get("pauseType") or "Pausa"
        return False, None

    def _list_online_agents_across_sources(self) -> Dict[str, Dict[str, Any]]:
        merged: Dict[str, Dict[str, Any]] = {}
        for ramal, state in self._agents_state.items():
            if state.get("online"):
                merged[ramal] = dict(state)
        if self.redis is not None:
            try:
                for ramal, raw in self.redis.hgetall(REDIS_KEY_AGENTS).items():
                    parsed = json.loads(raw)
                    if parsed.get("online"):
                        merged[str(ramal)] = parsed
            except Exception:
                pass
        return merged

    def _build_agent_payload(
        self,
        ramal: str,
        online: bool,
        global_status: str,
        pause_type: Optional[str] = None,
        queues: Optional[List[str]] = None,
        voice_status_time: Optional[int] = None,
        current_call: Optional[Dict[str, Any]] = None,
        paused_in_queue: Optional[bool] = None,
        paused_reason_fallback: Optional[str] = None,
    ) -> Dict[str, Any]:
        op = self._resolve_operator(ramal)
        existing = self._get_agent_state(ramal) or {}
        now_iso = now_sp_iso()

        active_queues = queues if queues is not None else existing.get("activeQueues", [])
        queue_csv = ", ".join(active_queues) if active_queues else op["queue"]

        prev_suspended_reason = existing.get("suspendedPauseType")
        prev_suspended_at = existing.get("suspendedLastPauseAt")

        if not online or global_status == "idle":
            effective_paused_in_queue = False
        elif global_status == "pause":
            effective_paused_in_queue = True
        elif paused_in_queue is not None:
            effective_paused_in_queue = bool(paused_in_queue)
        else:
            effective_paused_in_queue = bool(existing.get("pausedInQueue")) or existing.get("globalStatus") == "pause"

        resolved_pause_type = pause_type or prev_suspended_reason or paused_reason_fallback or "Pausa"

        if not online:
            atividade = "Desconectado"
        elif global_status == "pause":
            atividade = f"Pausa ({resolved_pause_type})"
        elif global_status in ("busy", "talking", "ringing"):
            atividade = "Chamando" if global_status == "ringing" else "Em Atendimento"
        elif global_status == "acw":
            atividade = "Pós-Chamada"
        else:
            atividade = "Disponível"

        first_login = existing.get("firstLoginAt") if online else None
        if online and not first_login:
            first_login = now_iso

        last_login = existing.get("lastLoginAt") if online else None
        if online and not existing.get("online"):
            last_login = now_iso

        last_idle = existing.get("lastIdleAt") if online else None
        if online and global_status == "idle" and existing.get("globalStatus") != "idle":
            last_idle = now_iso

        if online and global_status == "pause":
            last_pause = existing.get("lastPauseAt") or prev_suspended_at or now_iso
            suspended_reason = None
            suspended_at = None
        elif online and global_status in ("busy", "talking", "ringing") and effective_paused_in_queue:
            last_pause = None
            suspended_reason = existing.get("pauseType") or prev_suspended_reason or paused_reason_fallback or "Pausa"
            suspended_at = existing.get("lastPauseAt") or prev_suspended_at or now_iso
        else:
            last_pause = None
            suspended_reason = None
            suspended_at = None

        if voice_status_time is None:
            voice_status_time = existing.get("voiceStatusTime", 0) if global_status in ("busy", "talking", "ringing") else 0

        return {
            **op,
            "queue": queue_csv,
            "vqs": queue_csv,
            "activeQueues": active_queues,
            "servidor": self.server_name,
            "status_cadastral": "ATIVO",
            "status": "Online" if online else "Offline",
            "state": "available" if (online and global_status == "idle") else global_status,
            "online": online,
            "globalStatus": global_status if online else "offline",
            "pauseType": resolved_pause_type if (online and global_status == "pause") else None,
            "pausedInQueue": effective_paused_in_queue,
            "suspendedPauseType": suspended_reason,
            "suspendedLastPauseAt": suspended_at,
            "atividade_atual": atividade,
            "firstLoginAt": first_login,
            "lastLoginAt": last_login,
            "lastIdleAt": last_idle or now_iso,
            "lastPauseAt": last_pause,
            "voiceStatusTime": voice_status_time or 0,
            "chatStatusTime": 0,
            "openchannelCapacity": 0,
            "openchannelCurrentCapacity": 0,
            "openchannelPause": False,
            "chatCurrentCapacity": 0,
            "currentCallId": current_call.get("uniqueid") if current_call else None,
            "currentCallerNum": current_call.get("calleridnum") if current_call else None,
            "serverNow": now_iso,
            "atualizado_em": now_iso,
        }

    def _open_login_if_needed(self, op: Dict[str, Any], ts: datetime) -> None:
        aberta = (
            HistoricoLogin.query.filter_by(
                id_agente=op["id"],
                servidor=self.server_name,
                logout_at=None,
            )
            .order_by(HistoricoLogin.id.desc())
            .first()
        )
        if not aberta:
            db.session.add(
                HistoricoLogin(
                    id_agente=op["id"],
                    servidor=self.server_name,
                    fullname=op["fullname"],
                    email=op["email"],
                    matricula=op["matricula"],
                    supervisor=op["supervisor"],
                    coordenador=op["coordenador"],
                    login_at=ts,
                    last_login_api=ts,
                )
            )

    def _close_login(self, op: Dict[str, Any], ts: datetime) -> None:
        abertas = HistoricoLogin.query.filter_by(
            id_agente=op["id"],
            servidor=self.server_name,
            logout_at=None,
        ).all()
        for sess in abertas:
            sess.logout_at = ts

    def _transition_timeline(
        self,
        op: Dict[str, Any],
        new_status: str,
        ts: datetime,
        tipo_pausa: Optional[str] = None,
        motivo_pausa: Optional[str] = None,
        close_only: bool = False,
    ) -> None:
        abertas = HistoricoEstadosTimeline.query.filter_by(
            id_agente=op["id"],
            servidor=self.server_name,
            fim_estado=None,
        ).all()
        for row in abertas:
            if (
                not close_only
                and row.status_geral == new_status
                and (row.tipo_pausa or "") == (tipo_pausa or "")
            ):
                return
            row.fim_estado = ts
            row.duracao_segundos = max(0, int((ts - row.inicio_estado).total_seconds()))

        if close_only:
            return

        db.session.add(
            HistoricoEstadosTimeline(
                id_agente=op["id"],
                fullname=op["fullname"],
                matricula=op["matricula"],
                servidor=self.server_name,
                status_geral=new_status,
                tipo_pausa=tipo_pausa,
                motivo_pausa=motivo_pausa,
                inicio_estado=ts,
            )
        )

    def _persist_queue_snapshot(self, queue_code: str, data: Dict[str, Any]) -> None:
        cfg = TelefoniaFilasConfig.query.filter_by(asterisk_queue=queue_code).first()
        fila_id = cfg.id if cfg else data.get("id") or (abs(hash(queue_code)) % 100000)

        row = FilasTelefonia.query.filter_by(id=fila_id, servidor=self.server_name).first()
        if not row:
            row = FilasTelefonia(
                id=fila_id,
                servidor=self.server_name,
                name=data.get("name") or queue_code,
                description=data.get("description") or queue_code,
            )
            db.session.add(row)

        row.name = data.get("name") or queue_code
        row.description = data.get("description") or row.name
        row.strategy = data.get("strategy") or row.strategy
        row.type = data.get("type") or "voice"
        row.timeout = _to_int(data.get("timeout"), 20)
        row.paused = _to_int(data.get("paused"))
        row.loggedindb = _to_int(data.get("loggedInDb"))
        row.loggedin = _to_int(data.get("loggedIn"))
        row.available = _to_int(data.get("available"))
        row.waiting = _to_int(data.get("waiting"))
        row.talking = _to_int(data.get("talking"))
        row.busy = _to_int(data.get("busy"))
        row.inuse = _to_int(data.get("inUse"))
        row.notinuse = _to_int(data.get("notInUse"))
        row.unavailable = _to_int(data.get("unavailable"))
        row.abandoned = _to_int(data.get("abandoned"))
        row.answered = _to_int(data.get("answered"))
        row.sumbillable = _to_int(data.get("sumBillable"))
        row.sumholdtime = _to_int(data.get("sumHoldTime"))
        row.total = _to_int(data.get("total"))
        row.atualizado_em = now_sp()

    def process_event(self, event: Dict[str, str]) -> None:
        """Processa um único pacote Event recebido da AMI."""
        evt_name = (event.get("Event") or "").strip()
        if not evt_name:
            return

        self._events_count += 1
        handler = {
            "ContactStatus": self._on_contact_status,
            "PeerStatus": self._on_peer_status,
            "DialBegin": self._on_dial_begin,
            "DialEnd": self._on_dial_end,
            "HangupRequest": self._on_hangup_request,
            "SoftHangupRequest": self._on_hangup_request,
            "Hangup": self._on_hangup,
            "BlindTransfer": self._on_blind_transfer,
            "AttendedTransfer": self._on_attended_transfer,
            "QueueMemberAdded": self._on_queue_member_added,
            "QueueMemberRemoved": self._on_queue_member_removed,
            "QueueMemberPause": self._on_queue_member_pause,
            "QueueMemberStatus": self._on_queue_member_status,
            "QueueCallerJoin": self._on_queue_caller_join,
            "QueueCallerLeave": self._on_queue_caller_leave,
            "AgentCalled": self._on_agent_called,
            "AgentConnect": self._on_agent_connect,
            "AgentComplete": self._on_agent_complete,
            "AgentRingNoAnswer": self._on_agent_ring_no_answer,
            "QueueCallerAbandon": self._on_queue_caller_abandon,
            "QueueParams": self._on_queue_params,
            "QueueEntry": self._on_queue_entry,
            "QueueMember": self._on_queue_member,
            "QueueStatusComplete": self._on_queue_status_complete,
        }.get(evt_name)

        if not handler:
            return

        try:
            handler(event)
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            logger.exception("Erro ao processar evento AMI '%s': %s", evt_name, exc)

    def _on_contact_status(self, event: Dict[str, str]) -> None:
        ramal = extract_ramal_from_interface(event.get("AOR") or event.get("EndpointName") or event.get("URI"))
        if not ramal:
            return
        status_raw = (event.get("ContactStatus") or "").strip().lower()
        if status_raw in ("reachable", "created", "updated"):
            reg_status = "registered"
        elif status_raw in ("unreachable", "nonqualified"):
            reg_status = "unavailable"
        elif status_raw in ("removed", "expired"):
            reg_status = "offline"
        else:
            return

        ramal_cfg = TelefoniaRamais.query.filter_by(ramal=ramal).first()
        if ramal_cfg:
            ramal_cfg.status_registro = reg_status
            if reg_status == "registered":
                ramal_cfg.ultimo_registro_em = now_sp()
                uri = event.get("URI") or ""
                if "@" in uri:
                    host_part = uri.split("@", 1)[1].split(":", 1)[0].split(";", 1)[0]
                    ramal_cfg.ultimo_ip = host_part[:64]

        agent = self._get_agent_state(ramal)
        if agent:
            agent["status_registro"] = reg_status
            self._save_agent_redis(ramal, agent)

    def _is_queue_call_context(self, uniqueid: str, linkedid: str) -> bool:
        if uniqueid in self._active_calls:
            return True
        if linkedid:
            if linkedid in self._active_calls:
                return True
            for c in self._active_calls.values():
                if (c.get("linkedid") or "") == linkedid:
                    return True
        existing_inbound = (
            CallsReport.query.filter(
                ((CallsReport.uniqueid == uniqueid) | (CallsReport.linkedid == linkedid))
                & (CallsReport.type == "inbound")
            ).first()
            if linkedid
            else CallsReport.query.filter_by(uniqueid=uniqueid, type="inbound").first()
        )
        return existing_inbound is not None

    def _find_internal_call(self, uniqueid: str, linkedid: str) -> tuple[Optional[Dict[str, Any]], Optional[CallsReport]]:
        info = self._internal_calls.get(uniqueid)
        if not info:
            for item in self._internal_calls.values():
                if uniqueid and item.get("dest_uniqueid") == uniqueid:
                    info = item
                    break
                if linkedid and item.get("linkedid") == linkedid:
                    info = item
                    break
        target_uid = info["uniqueid"] if info else uniqueid
        call_row = CallsReport.query.filter(
            CallsReport.uniqueid == target_uid,
            CallsReport.type.in_(("internal", "outbound")),
        ).first()
        if not call_row and linkedid:
            call_row = CallsReport.query.filter(
                CallsReport.linkedid == linkedid,
                CallsReport.type.in_(("internal", "outbound")),
            ).first()
        return info, call_row

    def _on_dial_begin(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        linkedid = (event.get("Linkedid") or uniqueid).strip()
        channel = (event.get("Channel") or "").strip()
        if not uniqueid or channel.startswith("Local/"):
            return

        context = (event.get("Context") or "").strip()
        raw_exten = (event.get("Exten") or "").strip()
        exten = raw_exten[2:] if raw_exten.startswith("*9") else raw_exten
        application = (event.get("Application") or "").strip()
        if application == "AppQueue" or context.startswith("ura-") or exten in ("*43", "7000"):
            return
        if self._is_queue_call_context(uniqueid, linkedid):
            return

        dest_channel = (event.get("DestChannel") or "").strip()
        dial_string = (event.get("DialString") or "").strip()
        dest_ramal = (
            extract_ramal_from_interface(dest_channel)
            or (event.get("DestCallerIDNum") or "").strip()
            or extract_ramal_from_interface(dial_string)
            or exten
        )
        caller_ramal = (event.get("CallerIDNum") or "").strip() or extract_ramal_from_interface(channel)
        if not dest_ramal:
            return

        dest_cfg = TelefoniaRamais.query.filter_by(ramal=dest_ramal).first()
        is_outbound_trunk = bool(
            not dest_cfg
            and exten
            and len(exten.lstrip("+")) >= 7
            and context in ("from-internal", "from-internal-restricted", "outbound-trunk")
        )
        if not dest_cfg and not is_outbound_trunk and context not in ("from-internal", "from-transfer", "from-transfer-consult"):
            return
        # Ignora discagem direta para ramal de acesso a fila (6001..6004 etc.)
        if TelefoniaFilasConfig.query.filter_by(ramal_acesso=dest_ramal).first():
            return
        if TelefoniaFilasConfig.query.filter(
            (TelefoniaFilasConfig.ramal_acesso == exten) | (TelefoniaFilasConfig.codigo == exten)
        ).first():
            return

        ts = now_sp()
        caller_op = self._resolve_operator(caller_ramal) if caller_ramal else None
        raw_caller_name = (event.get("CallerIDName") or "").strip()
        caller_name = (
            raw_caller_name
            if raw_caller_name and raw_caller_name.lower() not in ("unknown", "<unknown>")
            else (caller_op["fullname"] if caller_op else caller_ramal)
        )
        if is_outbound_trunk:
            call_type = "outbound"
            report_dest_num = exten
            raw_dest_name = (event.get("DestCallerIDName") or "").strip()
            dest_name = (
                raw_dest_name
                if raw_dest_name and raw_dest_name.lower() not in ("unknown", "<unknown>")
                else f"Externo {exten}"
            )
            assigned_matricula = caller_op["matricula"] if caller_op else None
        else:
            call_type = "internal"
            report_dest_num = dest_ramal
            dest_op = self._resolve_operator(dest_ramal)
            dest_name = dest_op["fullname"] if dest_op else ((event.get("DestCallerIDName") or "").strip() or dest_ramal)
            assigned_matricula = dest_op["matricula"] if dest_op else None

        call_row = CallsReport.query.filter_by(uniqueid=uniqueid).first()
        if not call_row:
            call_row = CallsReport(
                uniqueid=uniqueid,
                linkedid=linkedid or uniqueid,
                type=call_type,
                calleridnum=caller_ramal or None,
                calleridname=caller_name,
                connectedlinenum=report_dest_num,
                connectedlinename=dest_name,
                lastassignedto=assigned_matricula,
                channel=channel or None,
                context=context or None,
                exten=exten or report_dest_num,
                queue=None,
                queuecallerjoinat=None,
                assigned=False,
                queuecallerabandon=False,
                queuecallercomplete=False,
                queuecallerexit=False,
                disposition="RINGING",
                createdat=ts,
                updatedat=ts,
            )
            db.session.add(call_row)
        else:
            call_row.type = call_type
            call_row.connectedlinenum = report_dest_num
            call_row.connectedlinename = dest_name
            call_row.disposition = "RINGING"
            call_row.updatedat = ts

        self._internal_calls[uniqueid] = {
            "uniqueid": uniqueid,
            "linkedid": linkedid or uniqueid,
            "dest_uniqueid": (event.get("DestUniqueid") or "").strip(),
            "call_type": call_type,
            "caller": caller_ramal,
            "callee": report_dest_num,
            "started_at": ts,
            "answered_at": None,
            "first_hangup_by": None,
            "ended": False,
        }
        if call_type == "internal" and report_dest_num:
            self._set_agent_incoming_hint(report_dest_num, incoming_kind="direct", ringing_queue=None)
        self._emit(
            "call_event",
            {
                "event": "internal_ringing",
                "incoming_kind": "direct" if call_type == "internal" else "outbound",
                "uniqueid": uniqueid,
                "calleridnum": caller_ramal,
                "calleridname": caller_name,
                "ramal": report_dest_num,
                "timestamp": ts.isoformat(),
            },
        )

    def _on_dial_end(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        linkedid = (event.get("Linkedid") or uniqueid).strip()
        if not uniqueid:
            return
        info, call_row = self._find_internal_call(uniqueid, linkedid)
        if not call_row:
            return

        ts = now_sp()
        dial_status = (event.get("DialStatus") or "").strip().upper()
        started_at = (info.get("started_at") if info else None) or call_row.createdat or ts
        ring_sec = max(0, int((ts - started_at).total_seconds()))

        if dial_status == "ANSWER":
            if info:
                info["answered_at"] = ts
            call_row.holdtime = ring_sec
            call_row.queuecallerleaveat = ts
            call_row.assigned = True
            call_row.disposition = "ANSWERED"
            call_row.updatedat = ts
            self._emit(
                "call_event",
                {
                    "event": "internal_connected",
                    "uniqueid": call_row.uniqueid,
                    "calleridnum": call_row.calleridnum,
                    "ramal": call_row.connectedlinenum,
                    "holdtime": ring_sec,
                    "timestamp": ts.isoformat(),
                },
            )
        else:
            mapped_disp = (
                "BUSY"
                if dial_status == "BUSY"
                else "NO ANSWER"
                if dial_status in ("CANCEL", "NOANSWER")
                else (dial_status or "NO ANSWER")
            )
            call_row.holdtime = ring_sec
            call_row.assigned = False
            call_row.disposition = mapped_disp
            call_row.queuecallerexit = True
            call_row.queuecallerexitat = ts
            call_row.queuecallerexitreason = dial_status or mapped_disp
            call_row.updatedat = ts
            if info:
                info["ended"] = True
            self._emit(
                "call_event",
                {
                    "event": "internal_missed",
                    "uniqueid": call_row.uniqueid,
                    "calleridnum": call_row.calleridnum,
                    "ramal": call_row.connectedlinenum,
                    "disposition": mapped_disp,
                    "holdtime": ring_sec,
                    "timestamp": ts.isoformat(),
                },
            )

    def _set_agent_incoming_hint(
        self,
        ramal: Optional[str],
        *,
        incoming_kind: Optional[str],
        ringing_queue: Optional[str] = None,
    ) -> None:
        clean = str(ramal or "").strip()
        if not clean:
            return
        agent = self._get_agent_state(clean)
        if not agent:
            return
        agent["incomingCallKind"] = incoming_kind
        agent["ringingQueue"] = ringing_queue
        self._save_agent_redis(clean, agent)

    @staticmethod
    def _resolve_internal_hangup_by(
        info: Optional[Dict[str, Any]],
        call_row: CallsReport,
        event: Dict[str, str],
    ) -> Optional[str]:
        if info and info.get("first_hangup_by"):
            return str(info["first_hangup_by"])
        ev_uid = (event.get("Uniqueid") or "").strip()
        ev_chan = (event.get("Channel") or "").strip()
        call_type = (info.get("call_type") if info else None) or call_row.type
        caller_num = (info.get("caller") if info else None) or (call_row.calleridnum or "")
        origin_uid = (info.get("uniqueid") if info else None) or (call_row.uniqueid or "")
        dest_uid = (info.get("dest_uniqueid") if info else None) or ""
        callee_num = (info.get("callee") if info else None) or (call_row.connectedlinenum or "")

        is_origin_leg = bool(
            (ev_uid and origin_uid and ev_uid == origin_uid)
            or (caller_num and ev_chan.startswith(f"PJSIP/{caller_num}-"))
        )
        is_dest_leg = bool(
            (ev_uid and dest_uid and ev_uid == dest_uid)
            or (callee_num and ev_chan.startswith(f"PJSIP/{callee_num}-"))
            or (call_type == "outbound" and ev_chan and caller_num and not ev_chan.startswith(f"PJSIP/{caller_num}-"))
        )
        if call_type == "outbound":
            if is_origin_leg and not is_dest_leg:
                return "agent"
            if is_dest_leg:
                return "caller"
            return "agent" if ev_uid == origin_uid else None
        if call_type == "internal":
            if is_dest_leg and not is_origin_leg:
                return "agent"
            if is_origin_leg:
                return "caller"
        return None

    def _on_hangup_request(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        linkedid = (event.get("Linkedid") or uniqueid).strip()
        if not uniqueid:
            return
        info, call_row = self._find_internal_call(uniqueid, linkedid)
        if not call_row or not info or info.get("first_hangup_by"):
            return
        if call_row.disposition == "ANSWERED" or info.get("answered_at"):
            resolved = self._resolve_internal_hangup_by(info, call_row, event)
            if resolved:
                info["first_hangup_by"] = resolved

    def _on_hangup(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        linkedid = (event.get("Linkedid") or uniqueid).strip()
        if not uniqueid:
            return
        info, call_row = self._find_internal_call(uniqueid, linkedid)
        if not call_row:
            return

        if info:
            self._set_agent_incoming_hint(info.get("callee"), incoming_kind=None, ringing_queue=None)
            self._internal_calls.pop(info["uniqueid"], None)
            if info.get("ended"):
                return

        if call_row.queuecallercomplete or call_row.queuecallerexit:
            return

        ts = now_sp()
        if call_row.disposition == "ANSWERED" or (info and info.get("answered_at")):
            answered_at = (info.get("answered_at") if info else None) or call_row.queuecallerleaveat or call_row.createdat or ts
            talk_sec = max(0, int((ts - answered_at).total_seconds()))
            if not call_row.hangup_by:
                call_row.hangup_by = self._resolve_internal_hangup_by(info, call_row, event)
            call_row.queuecallercomplete = True
            call_row.queuecallercompleteat = ts
            call_row.assigned = True
            call_row.disposition = "ANSWERED"
            call_row.updatedat = ts
            self._emit(
                "call_event",
                {
                    "event": "internal_completed",
                    "uniqueid": call_row.uniqueid,
                    "calleridnum": call_row.calleridnum,
                    "ramal": call_row.connectedlinenum,
                    "hangup_by": call_row.hangup_by,
                    "talktime": talk_sec,
                    "holdtime": call_row.holdtime or 0,
                    "timestamp": ts.isoformat(),
                },
            )
        else:
            started_at = (info.get("started_at") if info else None) or call_row.createdat or ts
            call_row.holdtime = max(0, int((ts - started_at).total_seconds()))
            call_row.assigned = False
            call_row.disposition = "NO ANSWER"
            call_row.queuecallerexit = True
            call_row.queuecallerexitat = ts
            call_row.queuecallerexitreason = (event.get("Cause-txt") or "HANGUP").strip()
            call_row.updatedat = ts
            self._emit(
                "call_event",
                {
                    "event": "internal_missed",
                    "uniqueid": call_row.uniqueid,
                    "calleridnum": call_row.calleridnum,
                    "ramal": call_row.connectedlinenum,
                    "disposition": "NO ANSWER",
                    "holdtime": call_row.holdtime or 0,
                    "timestamp": ts.isoformat(),
                },
            )

    def _on_peer_status(self, event: Dict[str, str]) -> None:
        ramal = extract_ramal_from_interface(event.get("Peer"))
        if not ramal:
            return
        peer_status = (event.get("PeerStatus") or "").strip().lower()
        reg_status = "registered" if peer_status in ("registered", "reachable") else "offline"
        ramal_cfg = TelefoniaRamais.query.filter_by(ramal=ramal).first()
        if ramal_cfg:
            ramal_cfg.status_registro = reg_status
            if reg_status == "registered":
                ramal_cfg.ultimo_registro_em = now_sp()

    def _on_queue_member_added(self, event: Dict[str, str]) -> None:
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("Interface") or event.get("StateInterface") or event.get("MemberName"))
        if not queue_code or not ramal:
            return

        paused = str(event.get("Paused", "0")).strip() in ("1", "true", "True")
        reason = (event.get("PausedReason") or event.get("Reason") or "").strip() or None
        ts = now_sp()
        op = self._resolve_operator(ramal)

        existing = self._get_agent_state(ramal) or {}
        queues = list(existing.get("activeQueues") or [])
        if queue_code not in queues:
            queues.append(queue_code)

        bucket = self._queue_members_snapshot.setdefault(queue_code, {})
        bucket[ramal] = {
            "ramal": ramal,
            "paused": paused,
            "reason": reason,
            "dev_status": "1",
        }

        global_status = "pause" if paused else "idle"
        self._open_login_if_needed(op, ts)
        self._transition_timeline(op, global_status, ts, tipo_pausa=reason, motivo_pausa=reason)

        agent_payload = self._build_agent_payload(
            ramal=ramal,
            online=True,
            global_status=global_status,
            pause_type=reason,
            queues=queues,
        )
        self._save_agent_redis(ramal, agent_payload)
        self._recompute_queue_counters(queue_code)
        self._emit("agent_status_change", agent_payload)

    def _on_queue_member_removed(self, event: Dict[str, str]) -> None:
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("Interface") or event.get("StateInterface") or event.get("MemberName"))
        if not queue_code or not ramal:
            return

        ts = now_sp()
        op = self._resolve_operator(ramal)
        if queue_code in self._queue_members_snapshot:
            self._queue_members_snapshot[queue_code].pop(ramal, None)
        existing = self._get_agent_state(ramal) or {}
        queues = [q for q in (existing.get("activeQueues") or []) if q != queue_code]

        if queues:
            agent_payload = self._build_agent_payload(
                ramal=ramal,
                online=True,
                global_status=existing.get("globalStatus") or "idle",
                pause_type=existing.get("pauseType"),
                queues=queues,
            )
        else:
            self._transition_timeline(op, "offline", ts, close_only=True)
            self._close_login(op, ts)
            agent_payload = self._build_agent_payload(
                ramal=ramal,
                online=False,
                global_status="offline",
                pause_type=None,
                queues=[],
            )

        self._save_agent_redis(ramal, agent_payload)
        self._recompute_queue_counters(queue_code)
        self._emit("agent_status_change", agent_payload)

    def _on_queue_member_pause(self, event: Dict[str, str]) -> None:
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("Interface") or event.get("StateInterface") or event.get("MemberName"))
        if not ramal:
            return

        paused = str(event.get("Paused", "0")).strip() in ("1", "true", "True")
        reason = (event.get("PausedReason") or event.get("Reason") or "").strip() or ("Pausa" if paused else None)
        ts = now_sp()
        op = self._resolve_operator(ramal)

        existing = self._get_agent_state(ramal) or {}
        queues = list(existing.get("activeQueues") or [])
        if queue_code and queue_code not in queues:
            queues.append(queue_code)

        if queue_code:
            bucket = self._queue_members_snapshot.setdefault(queue_code, {})
            prev_info = bucket.get(ramal, {})
            bucket[ramal] = {
                "ramal": ramal,
                "paused": paused,
                "reason": reason if paused else None,
                "dev_status": prev_info.get("dev_status", "1"),
            }
        else:
            for members in self._queue_members_snapshot.values():
                if ramal in members:
                    members[ramal]["paused"] = paused
                    members[ramal]["reason"] = reason if paused else None

        if paused:
            self._open_login_if_needed(op, ts)
            self._transition_timeline(op, "pause", ts, tipo_pausa=reason, motivo_pausa=reason)
            agent_payload = self._build_agent_payload(
                ramal=ramal,
                online=True,
                global_status="pause",
                pause_type=reason,
                queues=queues,
            )
        else:
            self._transition_timeline(op, "idle", ts)
            agent_payload = self._build_agent_payload(
                ramal=ramal,
                online=True,
                global_status="idle",
                pause_type=None,
                queues=queues,
            )

        self._save_agent_redis(ramal, agent_payload)
        for q_code in queues or ([queue_code] if queue_code else []):
            self._recompute_queue_counters(q_code)
        self._emit("agent_status_change", agent_payload)

    def _on_queue_member_status(self, event: Dict[str, str]) -> None:
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("Interface") or event.get("StateInterface") or event.get("MemberName"))
        if not ramal:
            return

        dev_status = str(event.get("Status") or "").strip().upper()
        paused = str(event.get("Paused", "0")).strip() in ("1", "true", "True")
        reason = (event.get("PausedReason") or event.get("Reason") or "").strip() or None
        existing = self._get_agent_state(ramal) or {}
        queues = list(existing.get("activeQueues") or [])
        if queue_code and queue_code not in queues:
            queues.append(queue_code)

        if queue_code:
            self._queue_members_snapshot.setdefault(queue_code, {})[ramal] = {
                "ramal": ramal,
                "paused": paused,
                "reason": reason,
                "dev_status": dev_status or "1",
            }

        if dev_status in DEVICE_STATE_TALKING:
            global_status = "busy"
            voice_ts = existing.get("voiceStatusTime") or int(datetime.now(TZ_SAO_PAULO).timestamp() * 1000)
        elif paused:
            # Se o operador está pausado, receber toque direto não o retira da pausa
            global_status = "pause"
            voice_ts = 0
        elif dev_status in DEVICE_STATE_RINGING:
            global_status = "ringing"
            voice_ts = existing.get("voiceStatusTime") or int(datetime.now(TZ_SAO_PAULO).timestamp() * 1000)
        elif dev_status in DEVICE_STATE_IDLE:
            global_status = "idle"
            voice_ts = 0
        else:
            global_status = existing.get("globalStatus") or "idle"
            voice_ts = existing.get("voiceStatusTime") or 0

        agent_payload = self._build_agent_payload(
            ramal=ramal,
            online=True,
            global_status=global_status,
            pause_type=reason if (global_status == "pause" or paused) else None,
            queues=queues,
            voice_status_time=voice_ts,
            paused_in_queue=paused,
            paused_reason_fallback=reason,
        )
        self._save_agent_redis(ramal, agent_payload)
        if queue_code:
            self._recompute_queue_counters(queue_code)
        self._emit("agent_status_change", agent_payload)

    def _resolve_report_uid(self, uniqueid: str) -> str:
        return self._uniqueid_aliases.get(uniqueid, uniqueid)

    def _resolve_transfer_destination_label(
        self,
        raw_exten: Optional[str],
        channel_raw: Optional[str] = None,
    ) -> str:
        clean = str(raw_exten or "").strip()
        if clean.startswith("*9"):
            clean = clean[2:].strip()
        if clean:
            cfg = TelefoniaFilasConfig.query.filter(
                (TelefoniaFilasConfig.ramal_acesso == clean)
                | (TelefoniaFilasConfig.codigo == clean.lower())
                | (TelefoniaFilasConfig.asterisk_queue == clean.lower())
            ).first()
            if cfg:
                return cfg.codigo
            return clean
        ext_from_chan = extract_ramal_from_interface(channel_raw)
        if ext_from_chan:
            cfg = TelefoniaFilasConfig.query.filter(
                (TelefoniaFilasConfig.ramal_acesso == ext_from_chan)
                | (TelefoniaFilasConfig.codigo == ext_from_chan.lower())
            ).first()
            return cfg.codigo if cfg else ext_from_chan
        return ""

    def _find_transfer_call_row(
        self,
        candidate_uids: List[str],
        linkedid: str,
        exclude_uids: Optional[List[str]] = None,
    ) -> Optional[CallsReport]:
        excluded = {u for u in (exclude_uids or []) if u}
        for uid in candidate_uids:
            if not uid or uid in excluded:
                continue
            resolved = self._resolve_report_uid(uid)
            row = CallsReport.query.filter_by(uniqueid=resolved).first()
            if row:
                return row
            row = CallsReport.query.filter_by(uniqueid=uid).first()
            if row:
                return row
        if linkedid:
            q = CallsReport.query.filter_by(linkedid=linkedid)
            for ex in excluded:
                q = q.filter(CallsReport.uniqueid != ex)
            row = q.order_by(CallsReport.createdat.desc(), CallsReport.id_bd.desc()).first()
            if row:
                return row
        return None

    def _on_blind_transfer(self, event: Dict[str, str]) -> None:
        result = (event.get("Result") or "").strip().lower()
        if result and result != "success":
            return

        transferee_uid = (event.get("TransfereeUniqueid") or "").strip()
        transferer_uid = (event.get("TransfererUniqueid") or "").strip()
        linkedid = (event.get("TransfereeLinkedid") or event.get("TransfererLinkedid") or transferee_uid).strip()
        transferer_ramal = (
            (event.get("TransfererCallerIDNum") or "").strip()
            or extract_ramal_from_interface(event.get("TransfererChannel"))
        )
        dest_label = self._resolve_transfer_destination_label(
            event.get("Extension"),
            event.get("TransferTargetChannel"),
        )
        if not dest_label:
            return

        ts = now_sp()
        call_row = self._find_transfer_call_row([transferee_uid, transferer_uid], linkedid)
        if call_row:
            call_row.transfer = True
            call_row.transfertype = "BLIND"
            call_row.transferexten = dest_label[:100]
            call_row.transferuniqueid = (transferee_uid or linkedid)[:100]
            call_row.updatedat = ts

        self._emit(
            "call_event",
            {
                "event": "transferred",
                "transfertype": "BLIND",
                "uniqueid": call_row.uniqueid if call_row else transferee_uid,
                "linkedid": linkedid,
                "dest": dest_label,
                "ramal": transferer_ramal,
                "timestamp": ts.isoformat(),
            },
        )

    def _on_attended_transfer(self, event: Dict[str, str]) -> None:
        result = (event.get("Result") or "").strip().lower()
        if result and result != "success":
            return

        transferee_uid = (event.get("TransfereeUniqueid") or "").strip()
        orig_uid = (event.get("OrigTransfererUniqueid") or "").strip()
        second_uid = (event.get("SecondTransfererUniqueid") or "").strip()
        target_uid = (event.get("TransferTargetUniqueid") or "").strip()
        linkedid = (
            event.get("TransfereeLinkedid")
            or event.get("OrigTransfererLinkedid")
            or transferee_uid
            or orig_uid
        ).strip()
        transferer_ramal = (
            (event.get("OrigTransfererCallerIDNum") or "").strip()
            or extract_ramal_from_interface(event.get("OrigTransfererChannel"))
        )
        dest_label = self._resolve_transfer_destination_label(
            event.get("SecondTransfererExten") or event.get("Extension") or event.get("TransferTargetCallerIDNum"),
            event.get("TransferTargetChannel"),
        )
        if not dest_label:
            dest_label = extract_ramal_from_interface(event.get("DestTransfererChannel"))

        ts = now_sp()
        call_row = self._find_transfer_call_row(
            [transferee_uid, orig_uid],
            linkedid,
            exclude_uids=[second_uid, target_uid],
        )
        if call_row:
            call_row.transfer = True
            call_row.transfertype = "ATTENDED"
            if dest_label:
                call_row.transferexten = dest_label[:100]
            call_row.transferuniqueid = (target_uid or second_uid or linkedid)[:100]
            call_row.updatedat = ts

        self._emit(
            "call_event",
            {
                "event": "transferred",
                "transfertype": "ATTENDED",
                "uniqueid": call_row.uniqueid if call_row else transferee_uid,
                "linkedid": linkedid,
                "dest": dest_label,
                "ramal": transferer_ramal,
                "timestamp": ts.isoformat(),
            },
        )

    def _on_queue_caller_join(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        queue_code = (event.get("Queue") or "").strip()
        if not uniqueid or not queue_code:
            return
        if (event.get("Context") or "").strip() == "from-transfer-consult":
            self._consult_queue_uids.add(uniqueid)
            return

        ts = now_sp()
        caller_num = (event.get("CallerIDNum") or "").strip()
        caller_name = (event.get("CallerIDName") or "").strip()
        position = _to_int(event.get("Position"), 1)
        count = _to_int(event.get("Count"), 1)
        linkedid = (event.get("Linkedid") or uniqueid).strip()

        existing = CallsReport.query.filter_by(uniqueid=uniqueid).first()
        report_uid = uniqueid
        if existing and existing.queue and (
            existing.queue != queue_code or existing.transfer or existing.queuecallercomplete
        ):
            leg = self._transfer_leg_counters.get(uniqueid, 1) + 1
            while CallsReport.query.filter_by(uniqueid=f"{uniqueid}:t{leg}").first():
                leg += 1
            self._transfer_leg_counters[uniqueid] = leg
            report_uid = f"{uniqueid}:t{leg}"
            self._uniqueid_aliases[uniqueid] = report_uid
            call_row = None
        else:
            call_row = existing
            self._uniqueid_aliases.pop(uniqueid, None)

        if not call_row:
            call_row = CallsReport(
                uniqueid=report_uid,
                linkedid=linkedid,
                type="inbound",
                calleridnum=caller_num,
                calleridname=caller_name,
                queue=queue_code,
                queuecallerjoinat=ts,
                position=position,
                originalposition=position,
                count=count,
                channel=event.get("Channel"),
                context=event.get("Context"),
                exten=event.get("Exten"),
                assigned=False,
                queuecallerabandon=False,
                queuecallercomplete=False,
                queuecallerexit=False,
                createdat=ts,
                updatedat=ts,
            )
            db.session.add(call_row)
        else:
            call_row.queue = queue_code
            call_row.queuecallerjoinat = call_row.queuecallerjoinat or ts
            call_row.position = position
            call_row.updatedat = ts

        active_call = {
            "uniqueid": report_uid,
            "raw_uniqueid": uniqueid,
            "linkedid": linkedid,
            "queue": queue_code,
            "calleridnum": caller_num,
            "calleridname": caller_name,
            "channel": event.get("Channel"),
            "position": position,
            "status": "waiting",
            "joined_at": ts.isoformat(),
        }
        self._save_active_call(report_uid, active_call)

        q_state = self._get_queue_state(queue_code)
        q_state["waiting"] = max(_to_int(q_state.get("waiting")) + 1, count)
        q_state["atualizado_em"] = ts.isoformat()
        self._save_queue_redis(queue_code, q_state)
        self._persist_queue_snapshot(queue_code, q_state)

        self._emit("queue_update", {"type": "telephony", "servidor": self.server_name, "queue": queue_code, "data": q_state})
        self._emit("call_event", {"event": "joined", **active_call})

    def _on_agent_called(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        if uniqueid in self._consult_queue_uids:
            return
        report_uid = self._resolve_report_uid(uniqueid)
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("Interface") or event.get("DestChannel") or event.get("MemberName"))
        if not ramal:
            return

        self._set_agent_incoming_hint(ramal, incoming_kind="queue", ringing_queue=queue_code or None)
        payload = {
            "event": "ringing",
            "incoming_kind": "queue",
            "uniqueid": report_uid,
            "queue": queue_code,
            "ramal": ramal,
            "calleridnum": (event.get("CallerIDNum") or "").strip(),
            "calleridname": (event.get("CallerIDName") or "").strip(),
            "timestamp": now_sp().isoformat(),
        }
        self._emit("call_event", payload)

    def _on_agent_ring_no_answer(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        if uniqueid in self._consult_queue_uids:
            return
        report_uid = self._resolve_report_uid(uniqueid)
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("Interface") or event.get("MemberName"))
        if not ramal:
            return
        self._set_agent_incoming_hint(ramal, incoming_kind=None, ringing_queue=None)
        self._emit(
            "call_event",
            {
                "event": "ring_no_answer",
                "incoming_kind": "queue",
                "uniqueid": report_uid,
                "queue": queue_code,
                "ramal": ramal,
                "ringtime": _to_int(event.get("RingTime"), 0),
                "timestamp": now_sp().isoformat(),
            },
        )

    def _on_agent_connect(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        if uniqueid in self._consult_queue_uids:
            return
        report_uid = self._resolve_report_uid(uniqueid)
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("Interface") or event.get("MemberName") or event.get("DestChannel"))
        if not uniqueid or not ramal:
            return

        ts = now_sp()
        hold_time = _to_int(event.get("HoldTime"), 0)
        op = self._resolve_operator(ramal)

        call_row = CallsReport.query.filter_by(uniqueid=report_uid).first()
        if not call_row:
            call_row = CallsReport(
                uniqueid=report_uid,
                linkedid=event.get("Linkedid") or uniqueid,
                type="inbound",
                calleridnum=event.get("CallerIDNum"),
                calleridname=event.get("CallerIDName"),
                queue=queue_code,
                queuecallerjoinat=ts - timedelta(seconds=hold_time),
                createdat=ts,
            )
            db.session.add(call_row)

        call_row.queuecallerleaveat = ts
        call_row.holdtime = hold_time
        call_row.assigned = True
        call_row.lastassignedto = op["matricula"]
        call_row.connectedlinenum = ramal
        call_row.connectedlinename = op["fullname"]
        call_row.disposition = "ANSWERED"
        call_row.updatedat = ts

        self._open_login_if_needed(op, ts)
        self._transition_timeline(op, "talking", ts, motivo_pausa=queue_code)

        active_call = {
            "uniqueid": report_uid,
            "raw_uniqueid": uniqueid,
            "queue": queue_code,
            "ramal": ramal,
            "matricula": op["matricula"],
            "calleridnum": call_row.calleridnum,
            "calleridname": call_row.calleridname,
            "status": "talking",
            "holdtime": hold_time,
            "answered_at": ts.isoformat(),
        }
        self._save_active_call(report_uid, active_call)

        existing = self._get_agent_state(ramal) or {}
        queues = list(existing.get("activeQueues") or [])
        if queue_code and queue_code not in queues:
            queues.append(queue_code)

        agent_payload = self._build_agent_payload(
            ramal=ramal,
            online=True,
            global_status="busy",
            queues=queues,
            voice_status_time=int(datetime.now(TZ_SAO_PAULO).timestamp() * 1000),
            current_call=active_call,
        )
        agent_payload["incomingCallKind"] = None
        agent_payload["ringingQueue"] = None
        self._save_agent_redis(ramal, agent_payload)

        if queue_code:
            q_state = self._get_queue_state(queue_code)
            q_state["waiting"] = max(0, _to_int(q_state.get("waiting")) - 1)
            q_state["atualizado_em"] = ts.isoformat()
            self._save_queue_redis(queue_code, q_state)
            self._recompute_queue_counters(queue_code)

        self._emit("agent_status_change", agent_payload)
        self._emit("call_event", {"event": "connected", **active_call})

    def _on_agent_complete(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        if uniqueid in self._consult_queue_uids:
            self._consult_queue_uids.discard(uniqueid)
            return
        report_uid = self._resolve_report_uid(uniqueid)
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("Interface") or event.get("MemberName"))
        if not uniqueid:
            return

        ts = now_sp()
        hold_time = _to_int(event.get("HoldTime"), 0)
        talk_time = _to_int(event.get("TalkTime"), 0)
        reason = (event.get("Reason") or "").strip().lower()

        call_row = CallsReport.query.filter_by(uniqueid=report_uid).first()
        if call_row:
            call_row.queuecallercomplete = True
            call_row.queuecallercompleteat = ts
            if call_row.holdtime is None:
                call_row.holdtime = hold_time
            if call_row.queuecallerleaveat is None:
                call_row.queuecallerleaveat = ts - timedelta(seconds=talk_time)
            call_row.assigned = True
            call_row.disposition = "ANSWERED"
            if reason in ("caller", "agent", "transfer"):
                call_row.hangup_by = reason
            if reason == "transfer":
                call_row.transfer = True
                if not call_row.transfertype:
                    call_row.transfertype = "TRANSFER"
            call_row.updatedat = ts

        self._remove_active_call(report_uid)
        self._uniqueid_aliases.pop(uniqueid, None)

        if ramal:
            op = self._resolve_operator(ramal)
            existing = self._get_agent_state(ramal) or {}
            queues = list(existing.get("activeQueues") or [])
            still_paused, pause_reason = self._get_member_pause_state(ramal)
            if still_paused:
                self._transition_timeline(op, "pause", ts, tipo_pausa=pause_reason, motivo_pausa=pause_reason)
                agent_payload = self._build_agent_payload(
                    ramal=ramal,
                    online=True,
                    global_status="pause",
                    pause_type=pause_reason,
                    queues=queues,
                    voice_status_time=0,
                    current_call=None,
                    paused_in_queue=True,
                )
            else:
                self._transition_timeline(op, "idle", ts)
                agent_payload = self._build_agent_payload(
                    ramal=ramal,
                    online=True,
                    global_status="idle",
                    queues=queues,
                    voice_status_time=0,
                    current_call=None,
                    paused_in_queue=False,
                )
            self._save_agent_redis(ramal, agent_payload)
            self._emit("agent_status_change", agent_payload)

        if queue_code:
            q_state = self._get_queue_state(queue_code)
            q_state["answered"] = _to_int(q_state.get("answered")) + 1
            q_state["total"] = _to_int(q_state.get("answered")) + _to_int(q_state.get("abandoned"))
            q_state["sumBillable"] = _to_int(q_state.get("sumBillable")) + talk_time
            q_state["sumHoldTime"] = _to_int(q_state.get("sumHoldTime")) + hold_time
            q_state["atualizado_em"] = ts.isoformat()
            self._save_queue_redis(queue_code, q_state)
            self._recompute_queue_counters(queue_code)

        self._emit(
            "call_event",
            {
                "event": "completed",
                "uniqueid": report_uid,
                "queue": queue_code,
                "ramal": ramal,
                "hangup_by": call_row.hangup_by if call_row else (reason if reason in ("caller", "agent", "transfer") else None),
                "talktime": talk_time,
                "holdtime": hold_time,
                "timestamp": ts.isoformat(),
            },
        )

    def _on_queue_caller_abandon(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        if uniqueid in self._consult_queue_uids:
            self._consult_queue_uids.discard(uniqueid)
            return
        report_uid = self._resolve_report_uid(uniqueid)
        queue_code = (event.get("Queue") or "").strip()
        if not uniqueid or not queue_code:
            return

        ts = now_sp()
        hold_time = _to_int(event.get("HoldTime"), 0)
        position = _to_int(event.get("Position"), 1)
        orig_pos = _to_int(event.get("OriginalPosition"), position)

        call_row = CallsReport.query.filter_by(uniqueid=report_uid).first()
        if not call_row:
            call_row = CallsReport(
                uniqueid=report_uid,
                linkedid=event.get("Linkedid") or uniqueid,
                type="inbound",
                calleridnum=event.get("CallerIDNum"),
                calleridname=event.get("CallerIDName"),
                queue=queue_code,
                queuecallerjoinat=ts - timedelta(seconds=hold_time),
                originalposition=orig_pos,
                createdat=ts,
            )
            db.session.add(call_row)

        call_row.queuecallerabandon = True
        call_row.queuecallerabandonat = ts
        call_row.queuecallerleaveat = ts
        call_row.queuecallerexit = True
        call_row.queuecallerexitat = ts
        call_row.queuecallerexitreason = "ABANDONED"
        call_row.position = position
        call_row.holdtime = hold_time
        call_row.assigned = False
        call_row.disposition = "ABANDONED"
        call_row.updatedat = ts

        self._remove_active_call(report_uid)
        self._uniqueid_aliases.pop(uniqueid, None)

        q_state = self._get_queue_state(queue_code)
        q_state["waiting"] = max(0, _to_int(q_state.get("waiting")) - 1)
        q_state["abandoned"] = _to_int(q_state.get("abandoned")) + 1
        q_state["total"] = _to_int(q_state.get("answered")) + _to_int(q_state.get("abandoned"))
        q_state["sumHoldTime"] = _to_int(q_state.get("sumHoldTime")) + hold_time
        q_state["atualizado_em"] = ts.isoformat()
        self._save_queue_redis(queue_code, q_state)
        self._persist_queue_snapshot(queue_code, q_state)

        self._emit("queue_update", {"type": "telephony", "servidor": self.server_name, "queue": queue_code, "data": q_state})
        self._emit(
            "call_event",
            {
                "event": "abandoned",
                "uniqueid": report_uid,
                "queue": queue_code,
                "holdtime": hold_time,
                "timestamp": ts.isoformat(),
            },
        )

    def _on_queue_caller_leave(self, event: Dict[str, str]) -> None:
        uniqueid = (event.get("Uniqueid") or "").strip()
        if uniqueid in self._consult_queue_uids:
            self._consult_queue_uids.discard(uniqueid)
            return
        report_uid = self._resolve_report_uid(uniqueid) if uniqueid else ""
        queue_code = (event.get("Queue") or "").strip()
        if not queue_code:
            return
        if report_uid:
            self._remove_active_call(report_uid)

        q_state = self._get_queue_state(queue_code)
        q_state["waiting"] = _to_int(event.get("Count"), max(0, _to_int(q_state.get("waiting")) - 1))
        q_state["atualizado_em"] = now_sp().isoformat()
        self._save_queue_redis(queue_code, q_state)
        self._persist_queue_snapshot(queue_code, q_state)
        self._emit("queue_update", {"type": "telephony", "servidor": self.server_name, "queue": queue_code, "data": q_state})

    def _on_queue_params(self, event: Dict[str, str]) -> None:
        queue_code = (event.get("Queue") or "").strip()
        if not queue_code or queue_code == "default":
            return

        self._queue_members_snapshot[queue_code] = {}
        self._queue_entries_snapshot[queue_code] = set()
        q_state = self._get_queue_state(queue_code)
        completed = _to_int(event.get("Completed"), q_state.get("answered", 0))
        abandoned = _to_int(event.get("Abandoned"), q_state.get("abandoned", 0))
        q_state["strategy"] = event.get("Strategy") or q_state.get("strategy") or "rrmemory"
        q_state["waiting"] = _to_int(event.get("Calls"), 0)
        q_state["answered"] = max(_to_int(q_state.get("answered")), completed)
        q_state["abandoned"] = max(_to_int(q_state.get("abandoned")), abandoned)
        q_state["total"] = q_state["answered"] + q_state["abandoned"]
        q_state["atualizado_em"] = now_sp().isoformat()
        self._save_queue_redis(queue_code, q_state)

    def _on_queue_entry(self, event: Dict[str, str]) -> None:
        queue_code = (event.get("Queue") or "").strip()
        uniqueid = (event.get("Uniqueid") or "").strip()
        if not queue_code or not uniqueid:
            return
        self._queue_entries_snapshot.setdefault(queue_code, set()).add(uniqueid)

    def _on_queue_member(self, event: Dict[str, str]) -> None:
        queue_code = (event.get("Queue") or "").strip()
        ramal = extract_ramal_from_interface(event.get("StateInterface") or event.get("Location") or event.get("Name"))
        if not queue_code or not ramal or queue_code == "default":
            return

        paused = str(event.get("Paused", "0")).strip() in ("1", "true", "True")
        dev_status = str(event.get("Status") or "1").strip().upper()
        reason = (event.get("PausedReason") or "").strip() or None

        bucket = self._queue_members_snapshot.setdefault(queue_code, {})
        bucket[ramal] = {
            "ramal": ramal,
            "paused": paused,
            "reason": reason,
            "dev_status": dev_status,
        }

    def _on_queue_status_complete(self, event: Dict[str, str]) -> None:
        ts = now_sp()
        ramal_queues: Dict[str, List[str]] = {}
        ramal_meta: Dict[str, Dict[str, Any]] = {}

        if self.disconnect_stale_cb is not None:
            candidate_queues: Dict[str, List[str]] = {}
            unavailable_ramais: set[str] = set()
            for q_code, members in self._queue_members_snapshot.items():
                for ramal, info in members.items():
                    candidate_queues.setdefault(ramal, []).append(q_code)
                    if info["dev_status"] in DEVICE_STATE_UNAVAILABLE:
                        unavailable_ramais.add(ramal)

            stale_ramais: set[str] = set()
            for ramal in unavailable_ramais:
                ramal_cfg = TelefoniaRamais.query.filter_by(ramal=ramal).first()
                if not ramal_cfg or not ramal_cfg.usuario_id:
                    continue
                has_active_session = (
                    SessaoUsuario.query.filter(
                        SessaoUsuario.usuario_id == ramal_cfg.usuario_id,
                        SessaoUsuario.status == "active",
                        SessaoUsuario.encerrada_em.is_(None),
                    ).first()
                    is not None
                )
                if not has_active_session:
                    stale_ramais.add(ramal)

            for ramal in stale_ramais:
                q_list = candidate_queues.get(ramal, [])
                try:
                    self.disconnect_stale_cb(ramal, q_list)
                except Exception as exc:
                    logger.warning("Falha ao remover ramal offline '%s' das filas: %s", ramal, exc)
                for q_code in q_list:
                    self._queue_members_snapshot.get(q_code, {}).pop(ramal, None)

        for queue_code, members in self._queue_members_snapshot.items():
            q_state = self._get_queue_state(queue_code)
            live_entries = self._queue_entries_snapshot.get(queue_code, set())
            if live_entries:
                q_state["waiting"] = max(_to_int(q_state.get("waiting")), len(live_entries))
            # Remove chamadas presas em Redis (status=waiting) que já não existem no Asterisk
            stale_waiting_uids = [
                uid
                for uid, c in list(self._active_calls.items())
                if c.get("queue") == queue_code and c.get("status") == "waiting" and uid not in live_entries
            ]
            for uid in stale_waiting_uids:
                self._remove_active_call(uid)

            logged_in = len(members)
            paused_count = 0
            talking_count = 0
            available_count = 0
            unavailable_count = 0

            for ramal, info in members.items():
                ramal_queues.setdefault(ramal, []).append(queue_code)
                ramal_meta[ramal] = info
                if info["dev_status"] in DEVICE_STATE_TALKING or (not info["paused"] and info["dev_status"] in DEVICE_STATE_RINGING):
                    talking_count += 1
                elif info["paused"]:
                    paused_count += 1
                elif info["dev_status"] in DEVICE_STATE_UNAVAILABLE:
                    unavailable_count += 1
                    available_count += 1
                else:
                    available_count += 1

            q_state["loggedIn"] = logged_in
            q_state["loggedInDb"] = logged_in
            q_state["paused"] = paused_count
            q_state["talking"] = talking_count
            q_state["busy"] = talking_count
            q_state["inUse"] = talking_count
            q_state["available"] = available_count
            q_state["notInUse"] = available_count
            q_state["unavailable"] = unavailable_count
            q_state["atualizado_em"] = ts.isoformat()

            self._save_queue_redis(queue_code, q_state)
            self._persist_queue_snapshot(queue_code, q_state)
            self._emit("queue_update", {"type": "telephony", "servidor": self.server_name, "queue": queue_code, "data": q_state})

        # Atualiza estado agregado dos agentes ativos vistos no QueueStatus
        for ramal, queues in ramal_queues.items():
            info = ramal_meta[ramal]
            if info["dev_status"] in DEVICE_STATE_TALKING:
                st = "busy"
            elif info["paused"]:
                st = "pause"
            elif info["dev_status"] in DEVICE_STATE_RINGING:
                st = "ringing"
            else:
                st = "idle"
            agent_payload = self._build_agent_payload(
                ramal=ramal,
                online=True,
                global_status=st,
                pause_type=info["reason"] if (st == "pause" or info["paused"]) else None,
                queues=queues,
                paused_in_queue=bool(info["paused"]),
                paused_reason_fallback=info["reason"],
            )
            self._save_agent_redis(ramal, agent_payload)

        # Marca como offline agentes (inclusive chaves otimistas no Redis) que não constam mais em filas do Asterisk
        for ramal, prev_agent in self._list_online_agents_across_sources().items():
            if prev_agent.get("online") and ramal not in ramal_queues:
                op = self._resolve_operator(ramal)
                self._transition_timeline(op, "offline", ts, close_only=True)
                self._close_login(op, ts)
                offline_payload = self._build_agent_payload(
                    ramal=ramal,
                    online=False,
                    global_status="offline",
                    pause_type=None,
                    queues=[],
                    paused_in_queue=False,
                )
                self._save_agent_redis(ramal, offline_payload)
                self._emit("agent_status_change", offline_payload)

    def _recompute_queue_counters(self, queue_code: str) -> None:
        if not queue_code:
            return
        agents_in_queue = []
        for agent in self._agents_state.values():
            if not agent.get("online"):
                continue
            if queue_code in (agent.get("activeQueues") or []):
                agents_in_queue.append(agent)

        q_state = self._get_queue_state(queue_code)
        logged = len(agents_in_queue)
        paused = sum(1 for a in agents_in_queue if a.get("globalStatus") == "pause")
        talking = sum(1 for a in agents_in_queue if a.get("globalStatus") in ("busy", "talking", "ringing"))
        available = max(0, logged - paused - talking)

        q_state["loggedIn"] = logged
        q_state["loggedInDb"] = logged
        q_state["paused"] = paused
        q_state["talking"] = talking
        q_state["busy"] = talking
        q_state["inUse"] = talking
        q_state["available"] = available
        q_state["notInUse"] = available
        q_state["atualizado_em"] = now_sp().isoformat()

        self._save_queue_redis(queue_code, q_state)
        self._persist_queue_snapshot(queue_code, q_state)
        self._emit("queue_update", {"type": "telephony", "servidor": self.server_name, "queue": queue_code, "data": q_state})

    def persist_intraday_snapshot(self) -> int:
        """Persiste o retrato atual das filas na tabela unificada telefonia_curvas_intraday."""
        now = now_sp()
        data_coleta = now.date()
        hora_coleta = now.time().replace(second=0, microsecond=0)
        saved = 0

        for queue_code, q_state in self._queues_state.items():
            row = TelefoniaCurvasIntraday.query.filter_by(
                queue_codigo=queue_code,
                Data_Coleta=data_coleta,
                Hora_Coleta=hora_coleta,
            ).first()
            if not row:
                row = TelefoniaCurvasIntraday(
                    queue_codigo=queue_code,
                    servidor=self.server_name,
                    Data_Coleta=data_coleta,
                    Hora_Coleta=hora_coleta,
                )
                db.session.add(row)

            row.Data_Hora_Completa = now
            row.strategy = q_state.get("strategy")
            row.id_fila = _to_int(q_state.get("id"))
            row.name = q_state.get("name") or queue_code
            row.type = q_state.get("type") or "voice"
            row.timeout = _to_int(q_state.get("timeout"), 20)
            row.description = q_state.get("description") or row.name
            row.paused = _to_int(q_state.get("paused"))
            row.loggedInDb = _to_int(q_state.get("loggedInDb"))
            row.loggedIn = _to_int(q_state.get("loggedIn"))
            row.available = _to_int(q_state.get("available"))
            row.waiting = _to_int(q_state.get("waiting"))
            row.talking = _to_int(q_state.get("talking"))
            row.busy = _to_int(q_state.get("busy"))
            row.inUse = _to_int(q_state.get("inUse"))
            row.notInUse = _to_int(q_state.get("notInUse"))
            row.unavailable = _to_int(q_state.get("unavailable"))
            row.abandoned = _to_int(q_state.get("abandoned"))
            row.answered = _to_int(q_state.get("answered"))
            row.sumBillable = _to_int(q_state.get("sumBillable"))
            row.sumHoldTime = _to_int(q_state.get("sumHoldTime"))
            row.total = _to_int(q_state.get("total"))
            saved += 1

        if saved:
            db.session.commit()
        return saved
