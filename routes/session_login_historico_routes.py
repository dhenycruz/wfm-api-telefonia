from flask import Blueprint, request, jsonify
from database.models import HistoricoLogin, db
from sqlalchemy import or_, desc, asc
from datetime import datetime, timedelta

session_login_historico_bp = Blueprint('session_login_historico_bp', __name__)

@session_login_historico_bp.route('/historico-login', methods=['GET'])
def get_historico_geral():
    """
    Retorna histórico geral de logins (Paginado ou Total).
    ---
    tags:
      - Historico Login
    parameters:
      - in: query
        name: page
        type: integer
      - in: query
        name: per_page
        type: integer
      - in: query
        name: all
        type: boolean
        description: Se true, retorna tudo sem paginação
      - in: query
        name: search
        type: string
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
        enum: [online, offline, todos]
    responses:
      200:
        description: Lista de logins
      500:
        description: Erro interno
    """
    try:
        # 1. Captura parâmetros
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        all_data = request.args.get('all', 'false').lower() == 'true' # Novo parâmetro
        
        search = request.args.get('search', '')
        data_inicio = request.args.get('data_inicio')
        data_fim = request.args.get('data_fim')
        status = request.args.get('status', 'todos')

        # 2. Inicia a Query Base
        query = HistoricoLogin.query

        # 3. Aplica Filtro de Busca (Nome ou Matrícula)
        if search:
            search_term = f"%{search}%"
            query = query.filter(
                or_(
                    HistoricoLogin.fullname.ilike(search_term),
                    HistoricoLogin.matricula.ilike(search_term)
                )
            )

        # 4. Aplica Filtro de Data
        if data_inicio:
            dt_ini = datetime.strptime(data_inicio, '%Y-%m-%d')
            query = query.filter(HistoricoLogin.login_at >= dt_ini)
        
        if data_fim:
            dt_fim = datetime.strptime(data_fim, '%Y-%m-%d') + timedelta(days=1) - timedelta(seconds=1)
            query = query.filter(HistoricoLogin.login_at <= dt_fim)

        # 5. Aplica Filtro de Status
        if status == 'online':
            query = query.filter(HistoricoLogin.logout_at == None)
        elif status == 'offline':
            query = query.filter(HistoricoLogin.logout_at != None)

        # 6. Ordenação
        query = query.order_by(desc(HistoricoLogin.login_at))

        # 7. Lógica de Resposta (Paginada vs Total)
        if all_data:
            # Exige filtro de data para evitar retornar toda a tabela
            if not data_inicio:
                return jsonify({"error": "O parâmetro 'data_inicio' é obrigatório quando 'all=true'."}), 400
            results = query.all()
            return jsonify({
                "total": len(results),
                "data": [item.to_dict() for item in results]
            }), 200
        else:
            pagination = query.paginate(page=page, per_page=per_page, error_out=False)
            return jsonify({
                "total": pagination.total,
                "pages": pagination.pages,
                "current_page": page,
                "per_page": per_page,
                "data": [item.to_dict() for item in pagination.items]
            }), 200

    except Exception as e:
        return jsonify({"error": str(e)}), 500

""" @session_login_historico_bp.route('/historico-login', methods=['GET'])
def get_historico_geral():
    
    Retorna lista paginada de logins.
    Query Params:
        page (int): Página atual (default 1)
        per_page (int): Itens por página (default 20)
        search (str): Busca por nome ou matrícula
        data_inicio (str): YYYY-MM-DD
        data_fim (str): YYYY-MM-DD
        status (str): 'online', 'offline' ou 'todos'
    
    try:
        # 1. Captura parâmetros
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        search = request.args.get('search', '')
        data_inicio = request.args.get('data_inicio')
        data_fim = request.args.get('data_fim')
        status = request.args.get('status', 'todos')

        # 2. Inicia a Query Base
        query = HistoricoLogin.query

        # 3. Aplica Filtro de Busca (Nome ou Matrícula)
        if search:
            search_term = f"%{search}%"
            query = query.filter(
                or_(
                    HistoricoLogin.fullname.ilike(search_term),
                    HistoricoLogin.matricula.ilike(search_term)
                )
            )

        # 4. Aplica Filtro de Data (Baseado no login_at)
        if data_inicio:
            dt_ini = datetime.strptime(data_inicio, '%Y-%m-%d')
            query = query.filter(HistoricoLogin.login_at >= dt_ini)
        
        if data_fim:
            # Ajusta para pegar até o final do dia (23:59:59)
            dt_fim = datetime.strptime(data_fim, '%Y-%m-%d') + timedelta(days=1) - timedelta(seconds=1)
            query = query.filter(HistoricoLogin.login_at <= dt_fim)

        # 5. Aplica Filtro de Status
        if status == 'online':
            query = query.filter(HistoricoLogin.logout_at == None)
        elif status == 'offline':
            query = query.filter(HistoricoLogin.logout_at != None)

        # 6. Ordenação (Mais recentes primeiro)
        query = query.order_by(desc(HistoricoLogin.login_at))

        # 7. Executa Paginação
        pagination = query.paginate(page=page, per_page=per_page, error_out=False)

        # 8. Monta Resposta
        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "data": [item.to_dict() for item in pagination.items]
        }), 200

    except Exception as e:
        return jsonify({"error": str(e)}), 500
 """

@session_login_historico_bp.route('/historico-login/<string:matricula>', methods=['GET'])
def get_historico_por_matricula(matricula):
    """
    Retorna histórico de login por matrícula.
    ---
    tags:
      - Historico Login
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
      - in: query
        name: data_inicio
        type: string
        format: date
      - in: query
        name: limit
        type: integer
    responses:
      200:
        description: Histórico encontrado
      404:
        description: Não encontrado
      500:
        description: Erro interno
    """
    try:
        # Parâmetros opcionais
        data_inicio = request.args.get('data_inicio')
        limit = request.args.get('limit', 100, type=int)

        # 1. ALTERAÇÃO AQUI: Filtra pela coluna 'matricula'
        # Convertemos para string para garantir a compatibilidade
        query = HistoricoLogin.query.filter(HistoricoLogin.matricula == str(matricula))

        if data_inicio:
            try:
                dt_ini = datetime.strptime(data_inicio, '%Y-%m-%d')
                query = query.filter(HistoricoLogin.login_at >= dt_ini)
            except ValueError:
                return jsonify({"error": "Formato de data inválido. Use YYYY-MM-DD"}), 400

        # Ordena do mais recente para o mais antigo
        registros = query.order_by(desc(HistoricoLogin.login_at)).limit(limit).all()

        if not registros:
            return jsonify({
                "message": f"Nenhum histórico encontrado para a matrícula {matricula}", 
                "data": []
            }), 404

        # Resumo Estatístico
        total_registros = len(registros)
        # Pega o status do registro mais recente (índice 0)
        ultimo_status = "Online" if registros[0].logout_at is None else "Offline"
        
        # Pega os dados fixos do colaborador do registro mais recente
        colaborador_nome = registros[0].fullname
        id_agente_interno = registros[0].id_agente

        return jsonify({
            "colaborador": colaborador_nome,
            "matricula": matricula,
            "id_agente_api": id_agente_interno, # Retorna também o ID interno para referência
            "status_atual": ultimo_status,
            "total_sessoes_retornadas": total_registros,
            "historico": [r.to_dict() for r in registros]
        }), 200

    except Exception as e:
        return jsonify({"error": str(e)}), 500