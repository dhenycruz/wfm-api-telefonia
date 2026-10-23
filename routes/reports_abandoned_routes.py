from flask import Blueprint, jsonify, request
from database.models import CallsReport
from datetime import datetime, timedelta
from utils.function_tratar_abandonos_por_tempo import tratar_abandonos_por_tempo
from sqlalchemy import desc

# Cria um Blueprint para as rotas relacionadas a filas
reports_abandoned_bp = Blueprint('reports_abandoned_bp', __name__)

@reports_abandoned_bp.route('/reports-abandoned-day', methods=['GET'])
def obter_fila_telefonia_mds():
    """
    Retorna relatório de chamadas abandonadas.
    Se data_inicio e data_fim forem fornecidos, filtra por esse intervalo.
    Caso contrário, retorna apenas do dia atual.
    ---
    tags:
      - Relatorios Abandonadas
    parameters:
      - name: data_inicio
        in: query
        type: string
        format: date
        description: Data de início (YYYY-MM-DD)
      - name: data_fim
        in: query
        type: string
        format: date
        description: Data de fim (YYYY-MM-DD)
    responses:
      200:
        description: Relatório de abandonos tratado por tempo
      500:
        description: Erro interno
    """
    try:
        # Obtém parâmetros de data da query string
        data_inicio_str = request.args.get('data_inicio')
        data_fim_str = request.args.get('data_fim')
        
        # Query base: apenas chamadas marcadas como abandonadas
        query = CallsReport.query.filter(CallsReport.queuecallerabandon == True)

        if data_inicio_str:
            try:
                data_inicio = datetime.strptime(data_inicio_str, '%Y-%m-%d')
                query = query.filter(CallsReport.createdat >= data_inicio)
            except ValueError:
                return jsonify({"erro": "Formato de data_inicio inválido. Use YYYY-MM-DD."}), 400
        else:
            # Se não passar data_inicio, define padrão como HOJE (inicio do dia)
            # Para manter consistência com o nome da rota original "today" se não houver filtro
            hj = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
            query = query.filter(CallsReport.createdat >= hj)

        if data_fim_str:
            try:
                data_fim = datetime.strptime(data_fim_str, '%Y-%m-%d')
                # Ajusta para o final do dia (23:59:59)
                data_fim = data_fim + timedelta(days=1) - timedelta(seconds=1)
                query = query.filter(CallsReport.createdat <= data_fim)
            except ValueError:
                return jsonify({"erro": "Formato de data_fim inválido. Use YYYY-MM-DD."}), 400
        
        # Ordenação: mais recentes primeiro
        query = query.order_by(desc(CallsReport.createdat))
        
        # Executa a query
        calls = query.all()
        
        # Converte para lista de dicionários para processamento
        rows = [call.to_dict() for call in calls]
        
        # Formata para estrutura esperada pela função de tratamento
        # A função espera um dict com chave "rows"
        dados_input = {"rows": rows}
        
        # Processa os dados
        resultado = tratar_abandonos_por_tempo(dados_input)
        
        return jsonify(resultado)

    except Exception as e:
        print(f"Erro em obter_fila_telefonia_mds: {e}")
        return jsonify({"erro": "Erro interno ao processar relatório"}), 500