STATUS_VOZ_ATIVOS = {
    "talking", "ringing", "dialing", "hold", "onhold",
    "falando", "chamando", "incall",
}


def _normalizar_status(valor):
    return str(valor or "").strip().lower()


def _capacidade(valor):
    try:
        return int(valor or 0)
    except (TypeError, ValueError):
        return 0


def classificar_atividade(
    status_geral,
    voice_status=None,
    openchannel_current_capacity=0,
    chat_current_capacity=0,
    pause_type=None,
):
    """Identifica o canal pela evidência técnica, sem inferir pela fila do RH."""
    status = _normalizar_status(status_geral)
    voz = _normalizar_status(voice_status) in STATUS_VOZ_ATIVOS
    texto = (
        _capacidade(openchannel_current_capacity) > 0
        or _capacidade(chat_current_capacity) > 0
    )

    if status in {"pause", "paused"}:
        return "pause", pause_type or "Pausa"
    if voz and texto:
        return "busy", "Em Atendimento (Voz + Texto)"
    if voz:
        return "busy", "Em Atendimento (Voz)"
    if texto:
        return "busy", "Em Atendimento (Texto)"
    if status in {"talking", "ringing", "incall"}:
        return "busy", "Em Atendimento (Voz)"
    if status == "busy":
        return "busy", "Ocupado (Canal não identificado)"
    return status or "idle", None
