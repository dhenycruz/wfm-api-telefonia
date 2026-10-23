from flask import Blueprint, request, jsonify
from database.models import HistoricoEstadosTimeline
from sqlalchemy import desc, func
from datetime import datetime, timedelta

timeline_bp = Blueprint('timeline_bp', __name__)

# ------------------------------------------------------------------
# 1. ROTA GERAL (Monitoramento em Tempo Real / Relatório Geral)
# ------------------------------------------------------------------
@timeline_bp.route('/timeline', methods=['GET'])
def get_timeline_geral():
    """
    Retorna timeline geral de estados (paginada).
    ---
    tags:
      - Timeline Estados
    parameters:
      - in: query
        name: page
        type: integer
      - in: query
        name: per_page
        type: integer
      - in: query
        name: data_inicio
        type: string
        format: date
      - in: query
        name: data_fim
        type: string
        format: date
      - in: query
        name: status
        type: string
      - in: query
        name: matricula
        type: string
      - in: query
        name: search
        type: string
    responses:
      200:
        description: Timeline paginada
      500:
        description: Erro interno
    """
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)
        
        # Filtros
        data_inicio = request.args.get('data_inicio')
        data_fim = request.args.get('data_fim')
        status = request.args.get('status')
        matricula = request.args.get('matricula')
        search = request.args.get('search') # Nome ou ID

        query = HistoricoEstadosTimeline.query

        # Aplica Filtros
        if data_inicio:
            dt_ini = datetime.strptime(data_inicio, '%Y-%m-%d')
            query = query.filter(HistoricoEstadosTimeline.inicio_estado >= dt_ini)
        
        if data_fim:
            dt_fim = datetime.strptime(data_fim, '%Y-%m-%d') + timedelta(days=1)
            query = query.filter(HistoricoEstadosTimeline.inicio_estado < dt_fim)

        if status:
            query = query.filter(HistoricoEstadosTimeline.status_geral == status)
            
        if matricula:
            query = query.filter(HistoricoEstadosTimeline.matricula == matricula)

        if search:
            query = query.filter(HistoricoEstadosTimeline.fullname.ilike(f"%{search}%"))

        # Ordenação: Do evento mais recente para o mais antigo
        query = query.order_by(desc(HistoricoEstadosTimeline.inicio_estado))

        pagination = query.paginate(page=page, per_page=per_page, error_out=False)

        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "data": [item.to_dict() for item in pagination.items]
        }), 200

    except Exception as e:
        return jsonify({"error": str(e)}), 500

@timeline_bp.route('/timeline/all', methods=['GET'])
def get_timeline_total():
    """
    Retorna timeline total de estados (sem paginação).
    ---
    tags:
      - Timeline Estados
    parameters:
      - in: query
        name: data_inicio
        type: string
        format: date
      - in: query
        name: data_fim
        type: string
        format: date
      - in: query
        name: status
        type: string
      - in: query
        name: matricula
        type: string
    responses:
      200:
        description: Lista completa de estados
      500:
        description: Erro interno
    """
    try:
        data_inicio = request.args.get('data_inicio')
        data_fim    = request.args.get('data_fim')
        status      = request.args.get('status')
        matricula   = request.args.get('matricula')

        # Se data_inicio não fornecido, assume data atual
        if not data_inicio:
            data_inicio = datetime.now().strftime('%Y-%m-%d')

        dt_ini = datetime.strptime(data_inicio, '%Y-%m-%d')

        if data_fim:
            dt_fim = datetime.strptime(data_fim, '%Y-%m-%d').replace(hour=23, minute=59, second=59)
            # Limita intervalo máximo a 7 dias para evitar sobrecarga
            if (dt_fim - dt_ini).days > 7:
                return jsonify({"error": "Intervalo máximo permitido é de 7 dias. Use filtros menores ou a rota paginada /timeline."}), 400
        else:
            dt_fim = dt_ini.replace(hour=23, minute=59, second=59)

        query = HistoricoEstadosTimeline.query\
            .filter(HistoricoEstadosTimeline.inicio_estado >= dt_ini)\
            .filter(HistoricoEstadosTimeline.inicio_estado <= dt_fim)

        if status:
            query = query.filter(HistoricoEstadosTimeline.status_geral == status)
        if matricula:
            query = query.filter(HistoricoEstadosTimeline.matricula == matricula)

        query = query.order_by(desc(HistoricoEstadosTimeline.inicio_estado))

        resultados = query.all()

        return jsonify({
            "count": len(resultados),
            "data_inicio": data_inicio,
            "data_fim": data_fim or data_inicio,
            "data": [item.to_dict() for item in resultados]
        }), 200

    except Exception as e:
        return jsonify({"error": str(e)}), 500

# ------------------------------------------------------------------
# 2. ROTA SNAPSHOT (Ponto no Tempo) - Deve vir antes da rota por matricula
# ------------------------------------------------------------------

@timeline_bp.route('/timeline/snapshot', methods=['GET'])
def get_timeline_snapshot():
    """
    Verifica a quantidade de operadores em pausa em um determinado horário 
    e quais pausas estavam acionadas naquele momento.
    ---
    tags:
      - Timeline Estados
    parameters:
      - in: query
        name: data_hora
        type: string
        description: Formato YYYY-MM-DD HH:MM:SS (Ex: 2024-05-07 15:00:00)
        required: true
    responses:
      200:
        description: Resumo de pausas no momento solicitado
      400:
        description: Parâmetro obrigatório ausente
      500:
        description: Erro interno
    """
    try:
        data_hora_str = request.args.get('data_hora')
        
        if not data_hora_str:
            return jsonify({"error": "Parâmetro 'data_hora' (YYYY-MM-DD HH:MM:SS) é obrigatório."}), 400

        try:
            target_dt = datetime.strptime(data_hora_str, '%Y-%m-%d %H:%M:%S')
        except ValueError:
            return jsonify({"error": "Formato de data_hora inválido. Use YYYY-MM-DD HH:MM:SS"}), 400

        # Busca registros onde o momento solicitado está entre o início e o fim do estado
        # status_geral deve ser 'pause'
        query = HistoricoEstadosTimeline.query.filter(
            HistoricoEstadosTimeline.inicio_estado <= target_dt,
            (HistoricoEstadosTimeline.fim_estado >= target_dt) | (HistoricoEstadosTimeline.fim_estado == None),
            HistoricoEstadosTimeline.status_geral == 'pause'
        )

        pausas_ativas = query.all()

        # Agrupamento e Resumo
        total_em_pausa = len(pausas_ativas)
        resumo_por_tipo = {}
        detalhes_operadores = []

        for item in pausas_ativas:
            tipo = item.tipo_pausa or "Não Identificada"
            resumo_por_tipo[tipo] = resumo_por_tipo.get(tipo, 0) + 1
            
            detalhes_operadores.append({
                "matricula": item.matricula,
                "fullname": item.fullname,
                "status": item.status_geral,
                "tipo_pausa": item.tipo_pausa,
                "motivo": item.motivo_pausa,
                "inicio": item.inicio_estado.strftime('%Y-%m-%d %H:%M:%S'),
                "fim": item.fim_estado.strftime('%Y-%m-%d %H:%M:%S') if item.fim_estado else None
            })

        return jsonify({
            "momento_consulta": data_hora_str,
            "total_operadores_em_pausa": total_em_pausa,
            "resumo_pausas": resumo_por_tipo,
            "operadores": detalhes_operadores
        }), 200

    except Exception as e:
        print(f"Erro Snapshot Timeline: {e}")
        return jsonify({"error": str(e)}), 500

# ------------------------------------------------------------------
# 3. ROTA DETALHADA POR OPERADOR (Jornada Diária)
# ------------------------------------------------------------------

@timeline_bp.route('/timeline/<string:matricula>', methods=['GET'])
def get_timeline_operador(matricula):
    """
    Retorna timeline detalhada de um operador.
    ---
    tags:
      - Timeline Estados
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
      - in: query
        name: data
        type: string
        format: date
    responses:
      200:
        description: Timeline detalhada com resumo
      500:
        description: Erro interno
    """
    try:
        data_filtro = request.args.get('data', datetime.now().strftime('%Y-%m-%d'))
        dt_ini = datetime.strptime(data_filtro, '%Y-%m-%d')
        dt_fim = dt_ini + timedelta(days=1)

        registros = HistoricoEstadosTimeline.query.filter(
            HistoricoEstadosTimeline.matricula == matricula,
            HistoricoEstadosTimeline.inicio_estado >= dt_ini,
            HistoricoEstadosTimeline.inicio_estado < dt_fim
        ).order_by(desc(HistoricoEstadosTimeline.inicio_estado)).all()

        if not registros:
            return jsonify({"message": "Sem dados", "resumo": {}, "timeline": []}), 200

        resumo = {
            "total_logado": 0, "total_pause": 0,
            "total_talking": 0, "total_idle": 0, "total_busy": 0
        }

        timeline_data = []
        
        for item in registros:
            dic = item.to_dict()
            
            # --- CORREÇÃO DO CÁLCULO ---
            segundos = dic.get('duracao_segundos')
            
            # Se for o estado ATUAL (sem duração no banco), calculamos dinamicamente
            if segundos is None and item.inicio_estado:
                delta = datetime.now() - item.inicio_estado
                segundos = int(delta.total_seconds())
                # Opcional: injeta a duração atual no JSON para o front mostrar "Em andamento (5m)"
                dic['duracao_formatada'] = str(timedelta(seconds=segundos)).split('.')[0]
                dic['duracao_segundos'] = segundos

            timeline_data.append(dic)
            
            # Soma segura (se segundos ainda for None por algum erro, usa 0)
            segundos_safe = segundos or 0
            
            resumo["total_logado"] += segundos_safe
            
            chave = f"total_{item.status_geral}"
            if chave in resumo:
                resumo[chave] += segundos_safe
            else:
                resumo[chave] = segundos_safe

        # Formatação H:M:S
        resumo_fmt = {k: str(timedelta(seconds=v)) for k, v in resumo.items()}

        return jsonify({
            "operador": registros[0].fullname,
            "matricula": matricula,
            "data_referencia": data_filtro,
            "resumo_tempos": resumo_fmt,
            "resumo_segundos": resumo,
            "timeline": timeline_data
        }), 200

    except Exception as e:
        print(f"Erro Timeline: {e}") # Log no terminal
        return jsonify({"error": str(e)}), 500