import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from flask import Blueprint, g, jsonify, request, send_file
from sqlalchemy import func, or_

from config import Config
from database.connection import db
from database.models import CallsReport
from services.auth_middleware import require_profiles

calls_bp = Blueprint('calls_bp', __name__)

RECORDING_ALLOWED_PROFILES = {
    'dev',
    'planejamento_trafego',
    'admin',
    'administrador',
    'gerencial',
    'coordenacao',
    'coordenador',
    'supervisor',
    'supervisor_treinamento',
}
SAFE_UID_RE = re.compile(r'^[A-Za-z0-9._-]+$')
AUDIO_EXTENSIONS = ('.wav', '.gsm', '.ogg', '.mp3')
MIME_BY_SUFFIX = {
    '.wav': 'audio/wav',
    '.gsm': 'audio/x-gsm',
    '.ogg': 'audio/ogg',
    '.mp3': 'audio/mpeg',
}


def _can_access_recordings() -> bool:
    perfil = str(getattr(g, 'perfil', None) or '').strip().lower()
    return perfil in RECORDING_ALLOWED_PROFILES


def _recordings_base_dir() -> Path:
    raw = os.getenv('ASTERISK_RECORDINGS_DIR') or getattr(Config, 'ASTERISK_RECORDINGS_DIR', '/var/spool/asterisk/monitor')
    return Path(raw)


def _find_recording_file(uniqueid: str | None, linkedid: str | None = None) -> Path | None:
    base_dir = _recordings_base_dir()
    if not base_dir.exists() or not base_dir.is_dir():
        return None
    try:
        base_resolved = base_dir.resolve()
    except OSError:
        return None

    candidates = []
    for token in (uniqueid, linkedid):
        clean = str(token or '').strip()
        if clean and SAFE_UID_RE.match(clean) and '..' not in clean and clean not in candidates:
            candidates.append(clean)

    for token in candidates:
        for ext in AUDIO_EXTENSIONS:
            candidate = base_resolved / f"{token}{ext}"
            try:
                resolved = candidate.resolve()
                if resolved.parent != base_resolved:
                    continue
                min_bytes = 128 if ext == ".wav" else 1
                if resolved.is_file() and resolved.stat().st_size > min_bytes:
                    return resolved
            except OSError:
                continue
    return None

def _format_hangup_by_label(hangup_by):
    mapping = {
        'agent': 'Atendente',
        'caller': 'Demandante',
        'transfer': 'Transferência',
    }
    clean = str(hangup_by or '').strip().lower()
    return mapping.get(clean)


def format_seconds(seconds):
    """Formata segundos para HH:MM:SS"""
    if not seconds:
        return "00:00:00"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"

@calls_bp.route('/calls_report', methods=['GET'])
def get_calls_report():
    """
    Retorna relatório de chamadas com filtros e tratamento de dados.
    """
    try:
        # Filtros básicos
        queue = request.args.get('queue')
        call_type = request.args.get('type')
        uniqueid = request.args.get('uniqueid')
        calleridnum = request.args.get('calleridnum')
        ramal = request.args.get('ramal')
        disposition = request.args.get('disposition')
        busca = (request.args.get('busca') or '').strip()
        connectedlinename = request.args.get('connectedlinename')
        transfertype = request.args.get('transfertype')
        
        # Filtros Booleanos (converter string 'true'/'false' para bool)
        def parse_bool(val):
            if val is None: return None
            return val.lower() == 'true'

        queuecallerabandon = parse_bool(request.args.get('queuecallerabandon'))
        queuecallercomplete = parse_bool(request.args.get('queuecallercomplete'))
        queuecallerexit = parse_bool(request.args.get('queuecallerexit'))
        
        # Filtros de Data (opcional, mas recomendado)
        data_inicio = request.args.get('data_inicio')
        data_fim = request.args.get('data_fim')

        # Query Base
        query = CallsReport.query

        # Aplicação dos Filtros
        if queue:
            query = query.filter(CallsReport.queue == queue)
        if call_type:
            query = query.filter(CallsReport.type == call_type)
        if uniqueid:
            query = query.filter(CallsReport.uniqueid == uniqueid)
        if calleridnum:
            query = query.filter(CallsReport.calleridnum == calleridnum)
        if ramal:
            query = query.filter(or_(CallsReport.calleridnum == ramal, CallsReport.connectedlinenum == ramal))
        if disposition:
            query = query.filter(CallsReport.disposition == disposition)
        if busca:
            like = f"%{busca}%"
            query = query.filter(
                or_(
                    CallsReport.calleridnum.ilike(like),
                    CallsReport.calleridname.ilike(like),
                    CallsReport.connectedlinenum.ilike(like),
                    CallsReport.connectedlinename.ilike(like),
                    CallsReport.queue.ilike(like),
                    CallsReport.transferexten.ilike(like),
                    CallsReport.uniqueid.ilike(like),
                )
            )
        if connectedlinename:
            query = query.filter(CallsReport.connectedlinename.ilike(f"%{connectedlinename}%"))
        if transfertype:
            query = query.filter(CallsReport.transfertype == transfertype)
        
        if queuecallerabandon is not None:
            query = query.filter(CallsReport.queuecallerabandon == queuecallerabandon)
        if queuecallercomplete is not None:
            query = query.filter(CallsReport.queuecallercomplete == queuecallercomplete)
        if queuecallerexit is not None:
            query = query.filter(CallsReport.queuecallerexit == queuecallerexit)

        if data_inicio:
            try:
                # Espera formato YYYY-MM-DD
                dt_ini = datetime.strptime(data_inicio, '%Y-%m-%d')
                query = query.filter(CallsReport.createdat >= dt_ini)
            except ValueError:
                pass # Ignora se data inválida
        
        if data_fim:
            try:
                dt_fim = datetime.strptime(data_fim, '%Y-%m-%d')
                # Ajusta para final do dia
                dt_fim = dt_fim + timedelta(days=1) - timedelta(seconds=1)
                query = query.filter(CallsReport.createdat <= dt_fim)
            except ValueError:
                pass

        # === CÁLCULO DE AGREGADOS (Antes da Paginação) ===
        # TMA (Tempo Médio de Atendimento) e TME (Tempo Médio de Espera)
        # Considerando apenas chamadas completadas para ambos por padrão de mercado (ou ajustar conforme necessidade)
        
        # === CÁLCULO DE AGREGADOS (Antes da Paginação) ===
        # Ajuste Solicitado (Step 377):
        # assigned: { "true": X, "false": Y }
        # transfer: { "true": X, "false": Y }
        # tma_assigned_true: TMA onde assigned=True
        # tma_geral: TMA Geral
        # total: count(assigned=True)
        # total_tempo_falado: Soma(TalkTime) assigned=True

        from sqlalchemy import case
        
        assigned_true = 0
        assigned_false = 0
        transfer_true = 0
        transfer_false = 0
        tma_assigned_seconds = 0
        tma_geral_seconds = 0
        total_seconds_falado = 0

        if db.engine.dialect.name == 'sqlite':
            agg_rows = query.filter(CallsReport.queuecallerjoinat != None).with_entities(
                CallsReport.assigned,
                CallsReport.transfer,
                CallsReport.queuecallerjoinat,
                CallsReport.queuecallerleaveat,
                CallsReport.queuecallercompleteat,
                CallsReport.queuecallerexitat,
                CallsReport.queuecallerabandonat,
                CallsReport.updatedat,
            ).all()
            dur_assigned_sec = 0.0
            dur_geral_sec = 0.0
            talk_sec = 0.0
            count_geral = len(agg_rows)
            for row in agg_rows:
                if row.assigned:
                    assigned_true += 1
                else:
                    assigned_false += 1
                if row.transfer:
                    transfer_true += 1
                else:
                    transfer_false += 1
                end_dt = (
                    row.queuecallercompleteat
                    or row.queuecallerexitat
                    or row.queuecallerabandonat
                    or row.updatedat
                )
                if end_dt and row.queuecallerjoinat:
                    delta_sec = max(0.0, (end_dt - row.queuecallerjoinat).total_seconds())
                    dur_geral_sec += delta_sec
                    if row.assigned:
                        dur_assigned_sec += delta_sec
                if row.assigned and row.queuecallercompleteat and row.queuecallerleaveat:
                    talk_sec += max(0.0, (row.queuecallercompleteat - row.queuecallerleaveat).total_seconds())
            if assigned_true > 0:
                tma_assigned_seconds = dur_assigned_sec / assigned_true
            if count_geral > 0:
                tma_geral_seconds = dur_geral_sec / count_geral
            total_seconds_falado = talk_sec
        else:
            # Definição de Coluna de Fim (End Time)
            end_time_col = func.coalesce(
                CallsReport.queuecallercompleteat,
                CallsReport.queuecallerexitat,
                CallsReport.queuecallerabandonat,
                CallsReport.updatedat
            )
            duration_col = end_time_col - CallsReport.queuecallerjoinat
            talk_duration_col = CallsReport.queuecallercompleteat - CallsReport.queuecallerleaveat

            # Query Única de Agregação (Mais performática)
            aggs = query.with_entities(
                func.count(case((CallsReport.assigned == True, 1))).label('assigned_true'),
                func.count(case((CallsReport.assigned == False, 1))).label('assigned_false'),
                func.count(case((CallsReport.transfer == True, 1))).label('transfer_true'),
                func.count(case((CallsReport.transfer == False, 1))).label('transfer_false'),
                func.sum(case((CallsReport.assigned == True, duration_col))).label('dur_assigned'),
                func.count(case((CallsReport.assigned == True, 1))).label('count_assigned_calc'),
                func.sum(duration_col).label('dur_geral'),
                func.count(CallsReport.id_bd).label('count_geral'),
                func.sum(case((CallsReport.assigned == True, talk_duration_col))).label('talk_assigned')
            ).filter(
                CallsReport.queuecallerjoinat != None
            ).first()

            if aggs:
                assigned_true = aggs.assigned_true or 0
                assigned_false = aggs.assigned_false or 0
                transfer_true = aggs.transfer_true or 0
                transfer_false = aggs.transfer_false or 0

                dur_assigned = aggs.dur_assigned
                count_assigned = aggs.assigned_true or 0
                if dur_assigned and count_assigned > 0:
                    tma_assigned_seconds = dur_assigned.total_seconds() / count_assigned

                dur_geral = aggs.dur_geral
                count_geral = aggs.count_geral or 0
                if dur_geral and count_geral > 0:
                    tma_geral_seconds = dur_geral.total_seconds() / count_geral

                talk_assigned = aggs.talk_assigned
                if talk_assigned:
                    total_seconds_falado = talk_assigned.total_seconds()

        # Formatando
        tma_assigned_str = format_seconds(tma_assigned_seconds)
        tma_geral_str = format_seconds(tma_geral_seconds)
        total_tempo_falado_str = format_seconds(total_seconds_falado)

        # Ordenação padrão: mais recentes primeiro
        internal_rows = (
            query.filter(CallsReport.type == 'internal')
            .with_entities(
                CallsReport.queuecallercomplete,
                CallsReport.queuecallerleaveat,
                CallsReport.queuecallercompleteat,
            )
            .all()
        )
        internal_total = len(internal_rows)
        internal_answered = 0
        internal_talk_sec = 0
        for row in internal_rows:
            if row.queuecallercomplete:
                internal_answered += 1
            if row.queuecallerleaveat and row.queuecallercompleteat:
                internal_talk_sec += max(0, int((row.queuecallercompleteat - row.queuecallerleaveat).total_seconds()))
        internal_tma_sec = (internal_talk_sec / internal_answered) if internal_answered > 0 else 0

        query = query.order_by(CallsReport.createdat.desc())
        
        # Paginação simples
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 100, type=int)
        
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)
        calls = pagination.items
        can_listen = _can_access_recordings()

        results = []
        for call in calls:
            data = call.to_dict()
            
            # --- TRATAMENTO DE DADOS ---
            status_chamada = "Desconhecido"
            if call.transfer:
                status_chamada = "Transferida"
            elif call.queuecallercomplete:
                status_chamada = "Atendida"
            elif call.type in ("internal", "outbound"):
                if call.disposition == "BUSY":
                    status_chamada = "Ocupado"
                elif call.disposition == "RINGING":
                    status_chamada = "Chamando"
                else:
                    status_chamada = "Não Atendida"
            elif (call.queuecallerabandon and 
                  call.queuecallerexitreason == 'ABANDONED' and 
                  not call.queuecallercomplete and 
                  not call.transfer):
                status_chamada = "Abandonada"
            elif call.queuecallerexit and not call.queuecallercomplete:
                status_chamada = "Não Atendida / Saiu da Fila"

            fila_destino = None
            if call.transfer and call.transferexten:
                PREFIXO_LEGADO = "xcallyQueueExtension"
                if PREFIXO_LEGADO in call.transferexten:
                    fila_destino = call.transferexten.replace(PREFIXO_LEGADO, "")
                else:
                    fila_destino = call.transferexten
            
            duracao_fila = 0
            if call.holdtime:
                duracao_fila = call.holdtime
            elif call.queuecallerleaveat and call.queuecallerjoinat:
                 delta = call.queuecallerleaveat - call.queuecallerjoinat
                 duracao_fila = int(delta.total_seconds())
            
            duracao_falada = 0
            if call.queuecallercompleteat and call.queuecallerleaveat:
                duracao_falada = max(0, int((call.queuecallercompleteat - call.queuecallerleaveat).total_seconds()))

            data['status_calculado'] = status_chamada
            data['hangup_by'] = call.hangup_by
            data['hangup_by_label'] = _format_hangup_by_label(call.hangup_by)
            data['fila_destino_transferencia'] = fila_destino
            data['duracao_fila_segundos'] = duracao_fila
            data['duracao_falada_segundos'] = duracao_falada
            rec_path = _find_recording_file(call.uniqueid, call.linkedid) if can_listen else None
            data['has_recording'] = bool(rec_path)
            data['recording_url'] = f"/api/calls_report/{call.uniqueid}/recording" if rec_path else None
            
            results.append(data)

        # Retorno Estruturado
        return jsonify({
            'current_page': page,
            'pages': pagination.pages,
            'total_registros': pagination.total, # Total da paginação (Geral)
            'pode_ouvir_gravacao': can_listen,
            'internal_summary': {
                'total': internal_total,
                'answered': internal_answered,
                'missed': max(0, internal_total - internal_answered),
                'total_tempo_falado': format_seconds(internal_talk_sec),
                'tma': format_seconds(internal_tma_sec),
            },
            
            # Métricas Solicitadas
            'assigned': {
                'true': assigned_true,
                'false': assigned_false
            },
            'transfer': {
                'true': transfer_true,
                'false': transfer_false
            },
            'tma_assigned_true': tma_assigned_str,
            'tma_geral': tma_geral_str,
            'total': assigned_true, # Total solicitado (assigned=true)
            'total_tempo_falado': total_tempo_falado_str,
            
            'data': results
        })

    except Exception as e:
        print(f"Erro ao buscar report chamadas: {e}")
        return jsonify({'error': 'Erro interno ao processar requisição'}), 500


@calls_bp.route('/calls_report/<string:uniqueid>/recording', methods=['GET'])
@require_profiles(
    'supervisor',
    'supervisor_treinamento',
    'coordenacao',
    'coordenador',
    'gerencial',
    'admin',
    'administrador',
    'planejamento_trafego',
)
def get_call_recording(uniqueid: str):
    clean_uid = str(uniqueid or '').strip()
    if not clean_uid or not SAFE_UID_RE.match(clean_uid) or '..' in clean_uid:
        return jsonify({'erro': 'Identificador de chamada inválido.'}), 400

    call = CallsReport.query.filter_by(uniqueid=clean_uid).first()
    rec_path = _find_recording_file(clean_uid, call.linkedid if call else None)
    if not rec_path:
        return jsonify({'erro': 'Gravação de áudio não encontrada para esta chamada.'}), 404

    as_download = request.args.get('download') in ('1', 'true', 'True')
    mimetype = MIME_BY_SUFFIX.get(rec_path.suffix.lower(), 'audio/wav')
    return send_file(
        rec_path,
        mimetype=mimetype,
        as_attachment=as_download,
        download_name=f"ligacao_{clean_uid}{rec_path.suffix.lower()}",
        conditional=True,
    )
