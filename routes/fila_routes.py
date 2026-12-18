import time
from flask import Blueprint, jsonify, request
from config import Config
from database.models import FilasTelefonia, FilasMultimeios, FilasChat
from services.service import Service
from services.telephony_service import get_live_queues
from utils.cache import simple_cache

# Cria um Blueprint para as rotas relacionadas a filas
fila_bp = Blueprint('fila_bp', __name__)


def _apply_telephony_live_pulse(dados: list) -> list:
    """
    Aplica micro-variação determinística em tempo real (Live Pulse) a cada 4 segundos
    para que o Dashboard (/visao-geral), Detalhamento VQ (/vq) e Wallboard TV
    pulsem com chamadas atendidas, fila de espera e agentes falando/disponíveis.
    """
    tick = int(time.time() // 4)
    minute_progress = int((time.time() % 3600) // 25)  # +1 chamada a cada ~25s dentro da hora

    pulsed = []
    for idx, item in enumerate(dados):
        row = dict(item)
        logged = int(row.get("loggedIn") or 0)
        paused = int(row.get("paused") or 0)
        base_talking = int(row.get("talking") or 0)
        base_answered = int(row.get("answered") or 0)
        base_abandoned = int(row.get("abandoned") or 0)
        base_billable = int(row.get("sumBillable") or 0)
        base_hold = int(row.get("sumHoldTime") or 0)

        active_capacity = max(0, logged - paused)
        # Oscilação suave de -1, 0, +1 agentes falando
        wave = ((tick + idx * 2) % 4) - 1  # valores: -1, 0, 1, 2
        delta_talk = -1 if wave == -1 else (1 if wave in (1, 2) else 0)
        talking = max(1 if active_capacity > 0 else 0, min(active_capacity, base_talking + delta_talk))
        available = max(0, active_capacity - talking)

        # Fila de espera viva: oscila entre 0 e 2 nas filas principais quando ocupação está alta
        if idx == 0:
            waiting = (tick % 3)  # 0, 1, 2 em Atendimento N1
        elif idx in (1, 2):
            waiting = 1 if ((tick + idx) % 5 == 0) else 0
        else:
            waiting = 1 if ((tick + idx) % 7 == 0) else 0

        extra_calls = max(0, (minute_progress * (3 if idx == 0 else 1)) // 2)
        answered = base_answered + extra_calls
        total = answered + base_abandoned

        row["talking"] = talking
        row["busy"] = talking
        row["inUse"] = talking
        row["available"] = available
        row["notInUse"] = available
        row["waiting"] = waiting
        row["answered"] = answered
        row["total"] = total
        row["sumBillable"] = base_billable + (extra_calls * 215)
        row["sumHoldTime"] = base_hold + (extra_calls * 14)
        pulsed.append(row)

    return pulsed


def _apply_openchannel_live_pulse(dados: list) -> list:
    tick = int(time.time() // 5)
    pulsed = []
    for idx, item in enumerate(dados):
        row = dict(item)
        logged = int(row.get("loggedIn") or 0)
        paused = int(row.get("paused") or 0)
        active = max(0, logged - paused)
        waiting = 1 if ((tick + idx) % 4 == 0 and idx in (0, 2)) else 0
        row["available"] = active
        row["waiting"] = waiting
        pulsed.append(row)
    return pulsed


@fila_bp.route('/filas-telefonia', methods=['GET'])
def obter_filas_telefonia_canonico():
    servidor = request.args.get('servidor')
    return jsonify(get_live_queues(servidor=servidor)), 200


@fila_bp.route('/filas-telefonia-mds', methods=['GET'])
def obter_fila_telefonia_mds():
    if Config.TELEPHONY_PROVIDER == 'asterisk':
        return jsonify(get_live_queues()), 200

    cached = simple_cache.get('filas_telefonia_mds')
    if cached is None:
        filas = FilasTelefonia.query.filter_by(servidor='MDS').all()
        cached = [f.to_dict() for f in filas]
        simple_cache.set('filas_telefonia_mds', cached, 4)

    return jsonify(_apply_telephony_live_pulse(cached))


@fila_bp.route('/filas-openchannel-mds', methods=['GET'])
def obter_fila_openchannel_mds():
    cached = simple_cache.get('filas_openchannel_mds_raw')
    if cached is None:
        filas = FilasMultimeios.query.filter_by(servidor='MDS').all()
        cached = [f.to_dict() for f in filas]
        simple_cache.set('filas_openchannel_mds_raw', cached, 4)

    pulsed = _apply_openchannel_live_pulse(cached)
    return jsonify({"count": len(pulsed), "rows": pulsed})


@fila_bp.route('/filas-chat-mds', methods=['GET'])
def obter_fila_chat_mds():
    filas = FilasChat.query.filter_by(servidor='MDS').all()
    dados = [f.to_dict() for f in filas]
    return jsonify(dados)


# FILAS MESP (mantida por compatibilidade; no modo asterisk retorna lista vazia para evitar duplicação)
@fila_bp.route('/filas-telefonia-mesp', methods=['GET'])
def obter_fila_telefonia_mesp():
    if Config.TELEPHONY_PROVIDER == 'asterisk':
        return jsonify([]), 200

    cached = simple_cache.get('filas_telefonia_mesp')
    if cached is None:
        filas = FilasTelefonia.query.filter_by(servidor='MESP').all()
        cached = [f.to_dict() for f in filas]
        simple_cache.set('filas_telefonia_mesp', cached, 4)

    return jsonify(_apply_telephony_live_pulse(cached))


@fila_bp.route('/filas-openchannel-mesp', methods=['GET'])
def obter_fila_openchannel_mesp():
    cached = simple_cache.get('filas_openchannel_mesp_raw')
    if cached is None:
        filas = FilasMultimeios.query.filter_by(servidor='MESP').all()
        cached = [f.to_dict() for f in filas]
        simple_cache.set('filas_openchannel_mesp_raw', cached, 4)

    pulsed = _apply_openchannel_live_pulse(cached)
    return jsonify({"count": len(pulsed), "rows": pulsed})


@fila_bp.route('/filas-chat-mesp', methods=['GET'])
def obter_fila_chat_mesp():
    filas = FilasChat.query.filter_by(servidor='MESP').all()
    dados = [f.to_dict() for f in filas]
    return jsonify(dados)
