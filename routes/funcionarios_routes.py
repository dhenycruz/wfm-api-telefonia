from datetime import datetime
from dateutil.relativedelta import relativedelta
from flask import Blueprint, g, request, jsonify
from flask_cors import CORS
from database.connection import db
from database.models import (
    Funcionarios,
    FuncionariosLog,
    FuncionariosLogDetalhes,
    FuncionariosDesligados,
    FuncionariosFerias,
    FuncionariosFeriasAquisicao,
    FuncionariosAfastados,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import func
from sqlalchemy.orm import joinedload, subqueryload, selectinload
from services.telephony_service import (
    filter_active_queue_codes,
    find_inactive_queue_codes,
    get_active_queue_codes,
    parse_time_value,
    sync_collaborator_bindings,
)

funcionarios_bp = Blueprint("funcionarios_bp", __name__)
CORS(funcionarios_bp)

# --- FUNÇÕES AUXILIARES (HELPERS) ---

def _resolve_int_editor_id(dados):
    """Extrai ID inteiro valido do editor, ignorando matriculas/strings como ADM001."""
    if isinstance(dados, dict):
        for candidate in (dados.get('id_usuario_alteracao'), dados.get('id_usuario_editor')):
            if candidate is not None and candidate != '':
                try:
                    return int(candidate)
                except (TypeError, ValueError):
                    continue
    return getattr(g, 'usuario_id', None)


def _serialize_funcionario(func_obj, active_codes=None):
    data = func_obj.to_dict()
    if data.get('queue'):
        active_list = filter_active_queue_codes(data.get('queue'), active_codes=active_codes)
        data['queue'] = ', '.join(active_list) if active_list else None
    return data


def filtrar_dados_model(model_class, dados):
    """
    Remove chaves do dicionário 'dados' que não existem nas colunas do model.
    Evita erros ao passar **dados para o construtor.
    """
    colunas_validas = {c.name for c in model_class.__table__.columns}
    return {k: v for k, v in dados.items() if k in colunas_validas}

def processar_alteracoes(funcionario, dados_novos, nome_editor, id_editor):
    """
    Compara dados, gera logs e atualiza o objeto.
    Recebe nome e ID do editor separadamente.
    """
    # Adicionei 'id_usuario_editor' e 'nome_usuario_editor' na lista de ignorar para não logar eles como mudanças do funcionário
    # Inclui campos de relacionamento retornados pelo to_dict() que chegam como listas/dicts
    # no payload do frontend. Tentar setattr com um dict num relacionamento SQLAlchemy
    # gera o erro "'dict' object has no attribute '_sa_instance_state'"
    ignorar = [
        'id', 'criado_em', 'atualizado_em', 'matricula',
        'id_usuario_editor', 'nome_usuario_editor', 'usuario_editor',
        'id_usuario_alteracao', 'alterado_por', 'usuario_logado', 'criado_por', 'usuario',
        # Relacionamentos (retornados pelo to_dict, mas não são colunas diretas)
        'dimensionamento', 'dimensionamentos',
        'historico_desligamento', 'desligamentos',
        'historico_ferias', 'ferias',
        'aquisicoes_ferias',
    ]
    mudancas_detectadas = []

    for campo, valor_novo in dados_novos.items():
        if campo in ignorar or not hasattr(funcionario, campo):
            continue

        # Proteção extra: ignora qualquer valor que seja list ou dict
        # (relacionamentos SQLAlchemy não aceitam atribuição direta de dict/list)
        if isinstance(valor_novo, (list, dict)):
            continue

        valor_antigo = getattr(funcionario, campo)
        str_antigo = str(valor_antigo) if valor_antigo is not None else ""
        str_novo = str(valor_novo) if valor_novo is not None else ""

        if str_antigo != str_novo:
            if campo in ('horario_entrada', 'horario_saida'):
                valor_novo = parse_time_value(valor_novo)
            detalhe = FuncionariosLogDetalhes(
                campo_alterado=campo,
                valor_antigo=str_antigo,
                valor_novo=str_novo
            )
            mudancas_detectadas.append(detalhe)
            setattr(funcionario, campo, valor_novo)

    if mudancas_detectadas:
        log_pai = FuncionariosLog(
            metodo='ATUALIZACAO',
            matricula_funcionario=funcionario.matricula,
            alterado_por=nome_editor,          # Salva o Nome (String)
            id_usuario_alteracao=id_editor,    # Salva o ID (Integer)
            detalhes=mudancas_detectadas
        )
        db.session.add(log_pai)
        return True

    return False

# --- ROTAS DA API ---
@funcionarios_bp.route('/funcionarios-com-dimensionamento', methods=['GET'])
def get_funcionarios_full():
    """
    Retorna funcionários com dados de dimensionamento (Full).
    ---
    tags:
      - Funcionarios
    responses:
      200:
        description: Lista completa de funcionários
      500:
        description: Erro interno
    """
    try:
        page     = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)
        status   = request.args.get('status')  # Filtro opcional: Ativo, Desligado, FERIAS...

        query = Funcionarios.query
        if status:
            query = query.filter(Funcionarios.status_atual == status)

        # Lógica de Resposta (Paginada vs Total)
        all_data = request.args.get('all', 'false').lower() == 'true'
        
        if all_data:
            from sqlalchemy.orm import selectinload as _sl
            results = (
                query
                .options(
                    _sl(Funcionarios.dimensionamentos),
                    _sl(Funcionarios.desligamentos),
                    _sl(Funcionarios.afastamentos),
                    _sl(Funcionarios.ferias),
                    _sl(Funcionarios.aquisicoes_ferias),
                )
                .order_by(Funcionarios.nome_completo)
                .all()
            )
            active_codes = get_active_queue_codes()
            return jsonify([_serialize_funcionario(f, active_codes) for f in results]), 200

        from sqlalchemy.orm import selectinload as _sl
        pagination = (
            query
            .options(
                _sl(Funcionarios.dimensionamentos),
                _sl(Funcionarios.desligamentos),
                _sl(Funcionarios.afastamentos),
                _sl(Funcionarios.ferias),
                _sl(Funcionarios.aquisicoes_ferias),
            )
            .order_by(Funcionarios.nome_completo)
            .paginate(page=page, per_page=per_page, error_out=False)
        )

        active_codes = get_active_queue_codes()
        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "data": [_serialize_funcionario(f, active_codes) for f in pagination.items]
        }), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

@funcionarios_bp.route('/funcionarios/basico', methods=['GET'])
def listar_funcionarios_basico():
    """
    Retorna apenas os campos básicos dos funcionários (sem relacionamentos).
    Rota leve para uso em dropdowns, filtros e seletores no frontend.
    ---
    tags:
      - Funcionarios
    responses:
      200:
        description: Lista básica de colaboradores
      500:
        description: Erro interno
    """
    try:
        colaboradores = Funcionarios.query.order_by(Funcionarios.nome_completo).all()
        resultado = [
            {
                "id": c.id,
                "matricula": c.matricula,
                "nome_completo": c.nome_completo,
                "cargo": c.cargo,
                "celula": c.celula,
                "canal": c.canal,
                "equipe": c.equipe,
                "supervisor": c.supervisor,
                "coordenador": c.coordenador,
                "status_atual": c.status_atual,
                "email_institucional": c.email_institucional,
                "login_xcally": c.login_xcally,
                "horario_entrada": c.horario_entrada.strftime('%H:%M') if c.horario_entrada else None,
                "horario_saida": c.horario_saida.strftime('%H:%M') if c.horario_saida else None,
                "data_admissao": c.data_admissao.isoformat() if c.data_admissao else None,
                "inicio_afastamento": c.inicio_afastamento.isoformat() if c.inicio_afastamento else None,
                "previsao_retorno": c.previsao_retorno.isoformat() if c.previsao_retorno else None,
            }
            for c in colaboradores
        ]
        return jsonify(resultado), 200
    except Exception as e:
        return jsonify({"erro": f"Erro ao listar: {str(e)}"}), 500


@funcionarios_bp.route('/funcionarios', methods=['GET'])
def listar_funcionarios():
    """
    Lista todos os colaboradores com todos os relacionamentos.
    Usa eager loading (subqueryload) para evitar N+1 queries.
    ---
    tags:
      - Funcionarios
    responses:
      200:
        description: Lista de colaboradores
      500:
        description: Erro interno
    """
    try:
        page     = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)
        status   = request.args.get('status')
        supervisor = request.args.get('supervisor')
        equipe   = request.args.get('equipe')
        search   = request.args.get('search', '')

        query = Funcionarios.query

        if status:
            query = query.filter(Funcionarios.status_atual == status)
        if supervisor:
            query = query.filter(Funcionarios.supervisor == supervisor)
        if equipe:
            query = query.filter(Funcionarios.equipe == equipe)
        if search:
            termo = f"%{search}%"
            from sqlalchemy import or_
            query = query.filter(
                or_(
                    Funcionarios.nome_completo.ilike(termo),
                    Funcionarios.matricula.ilike(termo)
                )
            )

        all_data = request.args.get('all', 'false').lower() == 'true'

        if all_data:
            results = (
                query
                .options(
                    selectinload(Funcionarios.dimensionamentos),
                    selectinload(Funcionarios.desligamentos),
                    selectinload(Funcionarios.afastamentos),
                    selectinload(Funcionarios.ferias),
                    selectinload(Funcionarios.aquisicoes_ferias),
                )
                .order_by(Funcionarios.nome_completo)
                .all()
            )
            active_codes = get_active_queue_codes()
            return jsonify([_serialize_funcionario(c, active_codes) for c in results]), 200

        pagination = (
            query
            .options(
                selectinload(Funcionarios.dimensionamentos),
                selectinload(Funcionarios.desligamentos),
                selectinload(Funcionarios.afastamentos),
                selectinload(Funcionarios.ferias),
                selectinload(Funcionarios.aquisicoes_ferias),
            )
            .order_by(Funcionarios.nome_completo)
            .paginate(page=page, per_page=per_page, error_out=False)
        )
        active_codes = get_active_queue_codes()
        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "data": [_serialize_funcionario(c, active_codes) for c in pagination.items]
        }), 200
    except Exception as e:
        return jsonify({"erro": f"Erro ao listar: {str(e)}"}), 500


@funcionarios_bp.route('/funcionarios/desligados', methods=['GET'])
def listar_funcionarios_desligados():
    """
    Lista todos os colaboradores desligados junto com quem os desligou.
    Usa eager loading nos relacionamentos e carrega logs em batch para evitar N+1.
    ---
    tags:
      - Funcionarios
    responses:
      200:
        description: Lista de colaboradores desligados com detalhes do log
      500:
        description: Erro interno
    """
    try:
        # 1) Carrega desligados com selectinload nos relacionamentos (evita N+1)
        colaboradores = (
            Funcionarios.query
            .filter(
                Funcionarios.status_atual.in_(['Desligado', 'DESLIGADO']),
                Funcionarios.data_desligamento.isnot(None)
            )
            .options(
                selectinload(Funcionarios.dimensionamentos),
                selectinload(Funcionarios.desligamentos),
                selectinload(Funcionarios.afastamentos),
                selectinload(Funcionarios.ferias),
                selectinload(Funcionarios.aquisicoes_ferias),
            )
            .order_by(Funcionarios.nome_completo)
            .all()
        )

        if not colaboradores:
            return jsonify([]), 200

        # 2) Carrega todos os logs de DESLIGAMENTO de uma vez (1 query com IN)
        #    ao inves de 1 query por funcionario dentro do loop.
        matriculas = [c.matricula for c in colaboradores]
        todos_logs = (
            FuncionariosLog.query
            .filter(
                FuncionariosLog.matricula_funcionario.in_(matriculas),
                FuncionariosLog.metodo == 'DESLIGAMENTO'
            )
            .options(subqueryload(FuncionariosLog.detalhes))
            .order_by(FuncionariosLog.data_alteracao.desc())
            .all()
        )

        # Monta dicionario matricula -> log mais recente (ja ordenado desc, o primeiro e o mais novo)
        logs_por_matricula = {}
        for log in todos_logs:
            if log.matricula_funcionario not in logs_por_matricula:
                logs_por_matricula[log.matricula_funcionario] = log

        # 3) Monta resultado sem nenhuma query extra dentro do loop
        resultado = []
        for c in colaboradores:
            func_dict = c.to_dict()
            log = logs_por_matricula.get(c.matricula)
            if log:
                func_dict['log_desligamento'] = {
                    "alterado_por": log.alterado_por,
                    "id_usuario_alteracao": log.id_usuario_alteracao,
                    "data_alteracao": log.data_alteracao.isoformat() if log.data_alteracao else None,
                    "detalhes": [det.to_dict() for det in log.detalhes]
                }
            else:
                func_dict['log_desligamento'] = None
            resultado.append(func_dict)

        return jsonify(resultado), 200
    except Exception as e:
        return jsonify({"erro": f"Erro ao listar desligados: {str(e)}"}), 500


@funcionarios_bp.route('/funcionarios/desligados/<matricula>', methods=['GET'])
def buscar_funcionario_desligado(matricula):
    """
    Busca um funcionário desligado específico pela matrícula junto com quem o desligou.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
        description: Matrícula do funcionário
    responses:
      200:
        description: Dados do funcionário desligado com detalhes do log
      404:
        description: Funcionário desligado não encontrado
      500:
        description: Erro interno
    """
    try:
        funcionario = Funcionarios.query.filter(
            Funcionarios.matricula == matricula,
            Funcionarios.status_atual.in_(['Desligado', 'DESLIGADO']),
            Funcionarios.data_desligamento.isnot(None)
        ).first()

        if not funcionario:
            return jsonify({"erro": "Funcionário desligado não encontrado"}), 404

        func_dict = funcionario.to_dict()
        
        # Busca o log mais recente de desligamento deste funcionário específico
        log = FuncionariosLog.query.filter_by(
            matricula_funcionario=funcionario.matricula,
            metodo='DESLIGAMENTO'
        ).order_by(FuncionariosLog.data_alteracao.desc()).first()

        if log:
            func_dict['log_desligamento'] = {
                "alterado_por": log.alterado_por,
                "id_usuario_alteracao": log.id_usuario_alteracao,
                "data_alteracao": log.data_alteracao.isoformat() if log.data_alteracao else None,
                "detalhes": [det.to_dict() for det in log.detalhes]
            }
        else:
            func_dict['log_desligamento'] = None

        return jsonify(func_dict), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500


@funcionarios_bp.route('/funcionarios/<matricula>', methods=['GET'])
def buscar_funcionario(matricula):
    """
    Busca um funcionário específico pela matrícula.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
        description: Matrícula do funcionário
    responses:
      200:
        description: Dados do funcionário
      404:
        description: Funcionário não encontrado
      500:
        description: Erro interno
    """
    try:
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()
        if not funcionario:
            return jsonify({"erro": "Funcionário não encontrado"}), 404
        return jsonify(_serialize_funcionario(funcionario, get_active_queue_codes())), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

@funcionarios_bp.route('/funcionarios', methods=['POST'])
def criar_funcionario():
    """
    Cria um novo funcionário e gera log.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: body
        name: body
        schema:
          type: object
          required:
            - matricula
            - nome_completo
          properties:
            matricula:
              type: string
            nome_completo:
              type: string
            cargo:
              type: string
            celula:
              type: string
            canal:
              type: string
            equipe:
              type: string
            supervisor:
              type: string
            coordenador:
              type: string
            email_institucional:
              type: string
            id_usuario_editor:
              type: integer
              description: ID do usuário que está criando
            nome_usuario_editor:
              type: string
              description: Nome do usuário que está criando
    responses:
      201:
        description: Criado com sucesso
      400:
        description: Matrícula obrigatória
      409:
        description: Matrícula já existe
      500:
        description: Erro interno
    """
    dados = request.json
    matricula = dados.get('matricula')
    
    # --- 1. CAPTURA DOS DADOS DO USUÁRIO (AUDITORIA) ---
    id_editor = _resolve_int_editor_id(dados)
    nome_editor = dados.get('nome_usuario_editor') or dados.get('usuario_editor') or dados.get('alterado_por') or g.usuario.nome
    # ---------------------------------------------------

    if not matricula:
        return jsonify({"erro": "Matrícula é obrigatória"}), 400
    if isinstance(dados, dict) and dados.get('queue'):
        inactive_queues = find_inactive_queue_codes(dados.get('queue'))
        if inactive_queues:
            return jsonify({"erro": f"Não é permitido vincular filas inativas: {', '.join(inactive_queues)}."}), 400

    try:
        # Verifica duplicidade
        if Funcionarios.query.filter_by(matricula=matricula).first():
            return jsonify({"erro": "Matrícula já cadastrada"}), 409

        # --- 2. PREPARAÇÃO DOS DADOS DO FUNCIONÁRIO ---
        # A função filtrar_dados_model é essencial aqui para remover 
        # campos extras como 'id_usuario_editor' que não existem na tabela de Funcionários
        dados_limpos = filtrar_dados_model(Funcionarios, dados)
        for t_field in ('horario_entrada', 'horario_saida'):
            if t_field in dados_limpos:
                dados_limpos[t_field] = parse_time_value(dados_limpos[t_field])
        if dados_limpos.get('ramal') and not dados_limpos.get('login_xcally'):
            dados_limpos['login_xcally'] = str(dados_limpos['ramal']).strip()
        
        novo_funcionario = Funcionarios(**dados_limpos)
        
        # Adiciona o funcionário na sessão (ainda não salvo no banco)
        db.session.add(novo_funcionario)

        # --- 3. CRIAÇÃO DO LOG (Apenas o Pai) ---
        novo_log = FuncionariosLog(
            metodo='CRIACAO', 
            matricula_funcionario=matricula,
            alterado_por=nome_editor,
            id_usuario_alteracao=id_editor,
            detalhes=[] # Lista vazia, pois é criação (não há comparação de antes/depois)
        )
        
        # Adiciona o log na sessão
        db.session.add(novo_log)

        ramal_informado = str(dados.get('ramal') or '').strip()
        cargo_lower = str(dados.get('cargo') or '').lower()
        ramal_gerado = None
        if not ramal_informado and 'tv' not in cargo_lower and 'visualizador' not in cargo_lower:
            ramal_informado = 'auto'
        if ramal_informado or dados.get('queue'):
            perfil_cargo = 'operador' if 'operador' in cargo_lower else ('supervisor' if 'supervisor' in cargo_lower else 'staff')
            db.session.flush()
            sync_res = sync_collaborator_bindings(
                funcionario=novo_funcionario,
                ramal_number=ramal_informado or None,
                queues=dados.get('queue'),
                perfil=perfil_cargo,
                criar_no_rh=False,
                editor_name=nome_editor,
                editor_id=id_editor,
                reload_ami=bool(ramal_informado),
            )
            ramal_gerado = sync_res.get('ramal')

        # --- 4. COMMIT (Salva Funcionário e Log juntos) ---
        db.session.commit()
        
        return jsonify({
            "mensagem": "Funcionário criado com sucesso!",
            "ramal": ramal_gerado,
        }), 201

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro no banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

@funcionarios_bp.route('/funcionarios/<matricula>', methods=['PUT'])
def atualizar_funcionario(matricula):
    """
    Atualiza dados de um funcionário e gera log de alterações.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
      - in: body
        name: body
        description: Campos a serem atualizados
        schema:
          type: object
          properties:
            nome_completo:
              type: string
            cargo:
              type: string
            celula:
              type: string
            canal:
              type: string
            supervisor:
              type: string
            coordenador:
              type: string
            email_institucional:
              type: string
            horario_entrada:
              type: string
              format: time
            horario_saida:
              type: string
              format: time
            carga_horaria:
              type: string
            id_usuario_editor:
              type: integer
            nome_usuario_editor:
              type: string
    responses:
      200:
        description: Atualizado com sucesso ou sem alterações
      404:
        description: Funcionário não encontrado
      500:
        description: Erro interno
    """
    dados = request.json
    
    # --- CAPTURA DOS DADOS DO USUÁRIO ---
    # Tenta pegar ID inteiro e Nome. Se não vier, define padrão.
    id_editor = _resolve_int_editor_id(dados)
    nome_editor = dados.get('nome_usuario_editor') or dados.get('usuario_editor') or dados.get('alterado_por') or g.usuario.nome
    # ------------------------------------

    try:
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()
        if not funcionario:
            return jsonify({"erro": "Funcionário não encontrado"}), 404
        if isinstance(dados, dict) and 'queue' in dados and dados.get('queue'):
            inactive_queues = find_inactive_queue_codes(dados.get('queue'))
            if inactive_queues:
                return jsonify({"erro": f"Não é permitido vincular filas inativas: {', '.join(inactive_queues)}."}), 400

        # Passamos 4 argumentos agora: objeto, dados, nome_editor, id_editor
        houve_mudanca = processar_alteracoes(funcionario, dados, nome_editor, id_editor)

        if houve_mudanca:
            if 'ramal' in dados or 'queue' in dados or 'nome_completo' in dados:
                sync_collaborator_bindings(
                    funcionario=funcionario,
                    ramal_number=dados.get('ramal') if 'ramal' in dados else funcionario.ramal,
                    queues=dados.get('queue') if 'queue' in dados else None,
                    nome_completo=dados.get('nome_completo') or funcionario.nome_completo,
                    criar_no_rh=False,
                    editor_name=nome_editor,
                    editor_id=id_editor,
                    reload_ami=('ramal' in dados or 'queue' in dados or 'nome_completo' in dados),
                )
            db.session.commit()
            return jsonify({"mensagem": "Dados atualizados com sucesso"}), 200
        else:
            return jsonify({"mensagem": "Nenhuma alteração detectada"}), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro no banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

@funcionarios_bp.route('/funcionarios/<matricula>', methods=['DELETE'])
def deletar_funcionario(matricula):
    """
    Remove um funcionário e gera log de exclusão.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
    responses:
      200:
        description: Removido com sucesso
      404:
        description: Não encontrado
      500:
        description: Erro interno
    """
    
    # Tenta pegar o JSON. O silent=True evita erro se não tiver Body.
    # Se não tiver JSON, assume dicionário vazio.
    dados = request.get_json(silent=True) or {}
    
    # --- 1. CAPTURA DOS DADOS DO USUÁRIO ---
    id_editor = _resolve_int_editor_id(dados)
    nome_editor = dados.get('nome_usuario_editor') or dados.get('usuario_editor') or dados.get('alterado_por') or g.usuario.nome
    # ---------------------------------------

    try:
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()
        if not funcionario:
            return jsonify({"erro": "Funcionário não encontrado"}), 404
        if isinstance(dados, dict) and 'queue' in dados and dados.get('queue'):
            inactive_queues = find_inactive_queue_codes(dados.get('queue'))
            if inactive_queues:
                return jsonify({"erro": f"Não é permitido vincular filas inativas: {', '.join(inactive_queues)}."}), 400

        # --- 2. CRIAÇÃO DO LOG (Apenas o Pai) ---
        # Não precisamos criar detalhes, pois o método 'DELECAO' já explica o que houve.
        log = FuncionariosLog(
            metodo='DELECAO',
            matricula_funcionario=matricula,
            alterado_por=nome_editor,
            id_usuario_alteracao=id_editor,
            detalhes=[] # Lista vazia
        )
        
        db.session.add(log)
        
        # --- 3. REMOÇÃO ---
        db.session.delete(funcionario)
        
        # Salva o Log e confirma a Deleção na mesma transação
        db.session.commit()

        return jsonify({"mensagem": "Funcionário removido com sucesso"}), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro no banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

# --- ROTA DE COMPATIBILIDADE (UPSERT) ---
# Caso seu frontend use uma rota única para Salvar/Editar
@funcionarios_bp.route('/funcionarios/salvar', methods=['POST'])
def salvar_upsert():
    """
    Rota híbrida (Upsert): Cria ou Atualiza funcionário baseado na matrícula.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: body
        name: body
        required: true
        schema:
          type: object
    responses:
      200:
        description: Atualizado via Upsert
      201:
        description: Criado via Upsert
      400:
        description: Erro na requisição
      500:
        description: Erro interno
    """
    dados = request.json
    matricula = dados.get('matricula')

    if not matricula:
        return jsonify({"erro": "Matrícula obrigatória"}), 400

    existe = Funcionarios.query.filter_by(matricula=matricula).first()

    if existe:
        # Redireciona lógica para o update (apenas lógica interna, não redirect HTTP)
        # Precisamos garantir que o request contexto seja mantido ou chamar a lógica direta
        # A melhor prática aqui é chamar as funções, não as rotas.
        # Mas para simplificar, usarei a lógica direta:
        
        usuario_editor = dados.get('nome_usuario_editor') or dados.get('usuario_editor') or dados.get('alterado_por') or g.usuario.nome
        id_usuario_editor = _resolve_int_editor_id(dados)
        try:
            processar_alteracoes(existe, dados, usuario_editor, id_usuario_editor)
            db.session.commit()
            return jsonify({"mensagem": "Atualizado via Upsert"}), 200
        except Exception as e:
            db.session.rollback()
            return jsonify({"erro": str(e)}), 500
    else:
        # Lógica de criação
        try:
            dados_limpos = filtrar_dados_model(Funcionarios, dados)
            novo = Funcionarios(**dados_limpos)
            db.session.add(novo)
            db.session.commit()
            return jsonify({"mensagem": "Criado via Upsert"}), 201
        except Exception as e:
            db.session.rollback()
            return jsonify({"erro": str(e)}), 500

@funcionarios_bp.route('/desligar-funcionario/<string:matricula>', methods=['POST'])
def desligar_funcionario(matricula):
    """
    Registra desligamento de funcionário.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
      - in: body
        name: body
        schema:
          type: object
          required:
            - data_demissao
          properties:
            data_demissao:
              type: string
              format: date
            observacao:
              type: string
    responses:
      200:
        description: Desligado com sucesso
      400:
        description: Data de demissão obrigatória
      404:
        description: Funcionário não encontrado
      500:
        description: Erro interno
    """
    dados = request.json or {}
    observacao = dados.get('observacao')
    data_demissao = dados.get('data_demissao') # Esperado YYYY-MM-DD
    
    # Valida data se fornecida, senão usa hoje? Ou exige? 
    # O usuário não especificou se é obrigatória, mas "data_demissao" foi listado.
    # Vamos assumir que se não vier, retorna erro ou usa hoje. Melhor retornar erro se não vier.
    if not data_demissao:
         return jsonify({"erro": "A data de demissão é obrigatória."}), 400

    try:
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()
        
        if not funcionario:
            return jsonify({"erro": "Funcionário não encontrado."}), 404

        # Cria o registro histórico
        historico = FuncionariosDesligados(
            matricula=funcionario.matricula,
            nome_completo=funcionario.nome_completo,
            supervisor=funcionario.supervisor,
            coordenador=funcionario.coordenador,
            celula=funcionario.celula,
            canal=funcionario.canal,
            data_demissao=data_demissao,
            observacao=observacao
        )
        
        db.session.add(historico)
        
        # Atualiza o funcionário
        funcionario.data_desligamento = data_demissao
        funcionario.status_atual = 'Desligado' # Opcional: Atualizar status também faz sentido
        
        # Gera log de alteração para o funcionario
        # Podemos usar a função processar_alteracoes se quisermos logar isso como uma mudança normal também,
        # ou apenas deixar o histórico de desligamento falar por si.
        # Dado que alteramos data_desligamento, vamos criar um log simples manualmente ou deixar sem log detalhado
        # já que criamos uma tabela inteira para isso.
        
        # Mas para manter consistência, vamos criar um log de UPDATE simples
        log = FuncionariosLog(
            metodo='DESLIGAMENTO',
            matricula_funcionario=matricula,
            alterado_por=g.usuario.nome,
            id_usuario_alteracao=g.usuario_id,
            detalhes=[
                FuncionariosLogDetalhes(campo_alterado='data_desligamento', valor_antigo=str(funcionario.data_desligamento), valor_novo=str(data_demissao)),
                FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=str(funcionario.status_atual), valor_novo='Desligado')
            ]
        )
        db.session.add(log)

        db.session.commit()
        
        return jsonify({
            "mensagem": "Funcionário desligado com sucesso.",
            "registro_historico": historico.to_dict()
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro de banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

@funcionarios_bp.route('/reverter-desligamento/<string:matricula>', methods=['POST'])
def reverter_desligamento(matricula):
    """
    Reverte o desligamento de um funcionário.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
    responses:
      200:
        description: Desligamento revertido
      404:
        description: Histórico ou funcionário não encontrado
      500:
        description: Erro interno
    """
    dados = request.json or {}
    
    try:
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()
        if not funcionario:
            return jsonify({"erro": "Funcionário não encontrado."}), 404

        # Busca o último desligamento
        historico = FuncionariosDesligados.query.filter_by(matricula=matricula).order_by(FuncionariosDesligados.id.desc()).first()
        
        if not historico:
            return jsonify({"erro": "Histórico de desligamento não encontrado para este funcionário."}), 404

        # Remove o histórico
        db.session.delete(historico)
        
        # Atualiza o funcionário
        valor_antigo_data = str(funcionario.data_desligamento)
        valor_antigo_status = str(funcionario.status_atual)
        
        funcionario.data_desligamento = None
        funcionario.status_atual = 'Ativo'
        
        # Log
        log = FuncionariosLog(
            metodo='REVERSAO_DESLIGAMENTO',
            matricula_funcionario=matricula,
            alterado_por=g.usuario.nome,
            id_usuario_alteracao=g.usuario_id,
            detalhes=[
                FuncionariosLogDetalhes(campo_alterado='data_desligamento', valor_antigo=valor_antigo_data, valor_novo='None'),
                FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=valor_antigo_status, valor_novo='Ativo')
            ]
        )
        db.session.add(log)
        
        db.session.commit()
        
        return jsonify({"mensagem": "Desligamento revertido com sucesso."}), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro de banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

def _ferias_com_dados_atuais(registro):
    """Combina o período de férias com a estrutura organizacional atual."""
    dados = registro.to_dict()
    funcionario = getattr(registro, 'funcionario_obj', None)
    if funcionario:
        dados.update({
            'cargo': funcionario.cargo,
            'supervisor': funcionario.supervisor,
            'coordenador': funcionario.coordenador,
            'canal': funcionario.canal,
            'celula': funcionario.celula,
            'status_atual': funcionario.status_atual,
        })
    return dados


@funcionarios_bp.route('/funcionarios/ferias', methods=['GET'])
@funcionarios_bp.route('/ferias-funcionario', methods=['GET'])
def listar_funcionarios_ferias():
    """
    Lista todos os colaboradores que estão de férias.
    ---
    tags:
      - Funcionarios
    responses:
      200:
        description: Lista de colaboradores em férias com detalhes do período
      500:
        description: Erro interno
    """
    try:
        page     = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)
        mes      = request.args.get('mes')   # Filtro opcional por nome do mês
        ano      = request.args.get('ano', type=int)

        query = FuncionariosFerias.query.options(
            joinedload(FuncionariosFerias.funcionario_obj)
        )

        # Supervisor operacional visualiza exclusivamente a própria equipe.
        # A abrangência é imposta pelo usuário autenticado, nunca por parâmetro
        # recebido do navegador.
        perfil = str(getattr(g, 'perfil', '') or '').strip().casefold()
        if perfil == 'supervisor':
            usuario = getattr(g, 'usuario', None)
            supervisor_logado = str(
                getattr(usuario, 'equipe_filtro', None)
                or getattr(usuario, 'nome', '')
                or ''
            ).strip()
            if not supervisor_logado:
                return jsonify({"erro": "Supervisor autenticado sem equipe vinculada."}), 403

            query = query.join(
                Funcionarios,
                Funcionarios.matricula == FuncionariosFerias.matricula,
            ).filter(
                func.lower(func.trim(Funcionarios.supervisor))
                == supervisor_logado.casefold()
            )
        if mes:
            query = query.filter(FuncionariosFerias.inicio_ferias >= f"{ano or ''}-01-01") if ano else query
        if ano:
            from sqlalchemy import extract
            query = query.filter(extract('year', FuncionariosFerias.inicio_ferias) == ano)

        all_data = request.args.get('all', 'false').lower() == 'true'
        if all_data:
            results = query.order_by(FuncionariosFerias.inicio_ferias.desc()).all()
            return jsonify([_ferias_com_dados_atuais(f) for f in results]), 200

        pagination = query.order_by(FuncionariosFerias.inicio_ferias.desc())\
            .paginate(page=page, per_page=per_page, error_out=False)

        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "data": [_ferias_com_dados_atuais(f) for f in pagination.items]
        }), 200
    except Exception as e:
        return jsonify({"erro": f"Erro ao listar férias: {str(e)}"}), 500

@funcionarios_bp.route('/ferias-funcionario/<string:matricula>', methods=['POST'])
def adicionar_ferias_funcionario(matricula):
    """
    Registra férias para um funcionário.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: matricula
        type: string
        required: true
      - in: body
        name: body
        schema:
          type: object
          required:
            - codigo_dp
            - contrato
            - nome_completo
            - num_chamado
            - data_admissao
            - aquisicao
            - limite
            - abono
            - decimo_terceiro
            - periodo
            - inicio_ferias
            - fim_ferias
            - total_dias
            - retorno
          properties:
            codigo_dp:
              type: string
            contrato:
              type: string
            nome_completo:
              type: string
            num_chamado:
              type: string
            data_admissao:
              type: string
              format: date
            aquisicao:
              type: string
            limite:
              type: string
              format: date
            abono:
              type: string
            dias_abono:
              type: integer
            decimo_terceiro:
              type: string
            periodo:
              type: string
            inicio_ferias:
              type: string
              format: date
            fim_ferias:
              type: string
              format: date
            total_dias:
              type: integer
            retorno:
              type: string
              format: date
            supervisor:
              type: string
            coordenador:
              type: string
            canal:
              type: string
            celula:
              type: string
            status_atual:
              type: string
    responses:
      200:
        description: Férias do funcionário registradas com sucesso
      400:
        description: Campos obrigatórios ausentes
      404:
        description: Funcionário não encontrado
      500:
        description: Erro interno
    """
    dados = request.json or {}
    
    # Required fields based on the new interface
    codigo_dp = dados.get('codigo_dp')
    contrato = dados.get('contrato')
    nome_completo = dados.get('nome_completo')
    num_chamado = dados.get('num_chamado')
    data_admissao = dados.get('data_admissao')
    aquisicao = dados.get('aquisicao')
    limite = dados.get('limite')
    abono = dados.get('abono')
    decimo_terceiro = dados.get('decimo_terceiro')
    periodo = dados.get('periodo')
    inicio_ferias = dados.get('inicio_ferias')
    fim_ferias = dados.get('fim_ferias')
    total_dias = dados.get('total_dias')
    retorno = dados.get('retorno')
    
    from datetime import datetime
    
    # Optional fields
    dias_abono = dados.get('dias_abono')
    supervisor = dados.get('supervisor')
    coordenador = dados.get('coordenador')
    canal = dados.get('canal')
    celula = dados.get('celula')
    status_atual = dados.get('status_atual', 'FERIAS') # Default to FERIAS if not provided

    if not inicio_ferias or not fim_ferias or total_dias is None:
         return jsonify({"erro": "inicio_ferias, fim_ferias e total_dias são obrigatórios."}), 400

    try:
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()
        
        if not funcionario:
            return jsonify({"erro": "Funcionário não encontrado."}), 404

        # Se data_admissao não vier no payload, pega da tabela funcionarios
        data_admissao_final = data_admissao or funcionario.data_admissao
        
        from datetime import date
        
        # Calcula aquisição se não for enviada
        aquisicao_final = aquisicao
        if not aquisicao_final and data_admissao_final:
            try:
                # Converte para data caso seja string do payload
                dt_adm = data_admissao_final if isinstance(data_admissao_final, date) else datetime.strptime(str(data_admissao_final)[:10], '%Y-%m-%d').date()
                inicio_date = datetime.strptime(inicio_ferias, '%Y-%m-%d').date()
                
                # Calcula quantos anos completos se passaram desde a admissão até o início das férias
                anos_completos = inicio_date.year - dt_adm.year
                if (inicio_date.month, inicio_date.day) < (dt_adm.month, dt_adm.day):
                    anos_completos -= 1
                
                # O período aquisitivo referente a essas férias seria o ano do ciclo
                # ex: admissão em 2020. Em 2024 ele tira as férias do ciclo 2023/2024.
                # Ano base de aquisição:
                ano_base = dt_adm.year + anos_completos - 1
                aquisicao_final = f"{dt_adm.day:02d}/{dt_adm.month:02d}/{ano_base} a {dt_adm.day:02d}/{dt_adm.month:02d}/{ano_base + 1}"
            except Exception as e:
                # Fallback genérico caso a data esteja mal formatada ou seja o primeiro ano
                aquisicao_final = f"{data_admissao_final.year}/{data_admissao_final.year + 1}" if hasattr(data_admissao_final, 'year') else ""

        # Cria o registro histórico de férias com os novos campos
        registro_ferias = FuncionariosFerias(
            matricula=funcionario.matricula,
            codigo_dp=codigo_dp,
            contrato=contrato,
            nome_completo=nome_completo or funcionario.nome_completo,
            num_chamado=num_chamado,
            data_admissao=data_admissao_final,
            aquisicao=aquisicao_final,
            limite=limite,
            abono=abono,
            dias_abono=dias_abono,
            decimo_terceiro=decimo_terceiro,
            periodo=periodo,
            inicio_ferias=inicio_ferias,
            fim_ferias=fim_ferias,
            total_dias=total_dias,
            retorno=retorno,
            supervisor=supervisor or funcionario.supervisor,
            coordenador=coordenador or funcionario.coordenador,
            canal=canal or funcionario.canal,
            celula=celula or funcionario.celula,
            status_atual=status_atual
        )
        
        db.session.add(registro_ferias)
        
        # Parse the dates
        inicio_date = datetime.strptime(inicio_ferias, '%Y-%m-%d').date()
        fim_date    = datetime.strptime(fim_ferias,   '%Y-%m-%d').date()
        hoje = datetime.now().date()
        
        detalhes_log = []
        valor_antigo_status = str(funcionario.status_atual)
        
        # Update inicio_afastamento and previsao_retorno
        valor_antigo_inicio_afastamento = str(funcionario.inicio_afastamento)
        valor_antigo_previsao_retorno = str(funcionario.previsao_retorno)
        
        funcionario.inicio_afastamento = inicio_ferias
        funcionario.previsao_retorno = retorno or fim_ferias
        
        detalhes_log.extend([
            FuncionariosLogDetalhes(campo_alterado='inicio_afastamento', valor_antigo=valor_antigo_inicio_afastamento, valor_novo=str(funcionario.inicio_afastamento)),
            FuncionariosLogDetalhes(campo_alterado='previsao_retorno', valor_antigo=valor_antigo_previsao_retorno, valor_novo=str(funcionario.previsao_retorno))
        ])

        # Conditionally update status_atual based on today's date
        if inicio_date <= hoje:
            funcionario.status_atual = 'FERIAS'
            detalhes_log.append(
                FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=valor_antigo_status, valor_novo='FERIAS')
            )
        
        # Gera log de alteração
        if detalhes_log:
            log = FuncionariosLog(
                metodo='FERIAS',
                matricula_funcionario=matricula,
            alterado_por=g.usuario.nome,
            id_usuario_alteracao=g.usuario_id,
                detalhes=detalhes_log
            )
            db.session.add(log)

        # Atualiza a tabela auxiliar FuncionariosFeriasAquisicao abatendo o saldo e status
        aquisicoes = FuncionariosFeriasAquisicao.query.filter(
            FuncionariosFeriasAquisicao.matricula == matricula,
            FuncionariosFeriasAquisicao.saldo_dias > 0
        ).order_by(FuncionariosFeriasAquisicao.periodo_inicio.asc()).all()

        dias_gozo_reais = 0
        if inicio_date and fim_date:
            dias_gozo_reais = (fim_date - inicio_date).days + 1
            
        tot_inf = total_dias or 0
        abn = dias_abono or 0
        dias_a_descontar = max(tot_inf, dias_gozo_reais + abn)

        # Primeiro, tentar abater da aquisição referente ao campo periodo, se existir
        for aq in aquisicoes:
            if periodo and aq.periodo_aquisitivo == periodo and dias_a_descontar > 0:
                desconto_aqui = min(aq.saldo_dias, dias_a_descontar)
                aq.saldo_dias -= desconto_aqui
                dias_a_descontar -= desconto_aqui
                
                if aq.saldo_dias == 0:
                    aq.status = 'Concluído'
                else:
                    if inicio_date > hoje:
                        aq.status = 'Agendado'
                    else:
                        aq.status = 'Em Férias'

        # Depois, se sobrar dias, percorre cronologicamente as demais aquisições abertas
        for aq in aquisicoes:
            if dias_a_descontar <= 0:
                break
                
            desconto_aqui = min(aq.saldo_dias, dias_a_descontar)
            aq.saldo_dias -= desconto_aqui
            dias_a_descontar -= desconto_aqui

            if aq.saldo_dias == 0:
                aq.status = 'Concluído'
            else:
                if inicio_date > hoje:
                    aq.status = 'Agendado'
                else:
                    aq.status = 'Em Férias'

        db.session.commit()
        
        return jsonify({
            "mensagem": "Férias registradas com sucesso.",
            "registro_ferias": registro_ferias.to_dict()
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro de banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

@funcionarios_bp.route('/ferias-funcionario/<int:id_ferias>', methods=['DELETE'])
def deletar_ferias_funcionario(id_ferias):
    """
    Remove um registro de férias.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: id_ferias
        type: integer
        required: true
        description: ID do registro de férias a ser deletado
    responses:
      200:
        description: Registro de férias removido com sucesso
      404:
        description: Registro não encontrado
      500:
        description: Erro interno
    """
    dados = request.get_json(silent=True) or {}
    
    try:
        ferias = FuncionariosFerias.query.get(id_ferias)
        if not ferias:
            return jsonify({"erro": "Registro de férias não encontrado."}), 404

        matricula = ferias.matricula
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()

        # Restaura os dias na tabela auxiliar (FuncionariosFeriasAquisicao)
        aquisicoes = FuncionariosFeriasAquisicao.query.filter(
            FuncionariosFeriasAquisicao.matricula == matricula,
            FuncionariosFeriasAquisicao.saldo_dias < 30
        ).order_by(FuncionariosFeriasAquisicao.periodo_inicio.desc()).all()

        dias_gozo_reais = 0
        if ferias.inicio_ferias and ferias.fim_ferias:
            dias_gozo_reais = (ferias.fim_ferias - ferias.inicio_ferias).days + 1
            
        tot_inf = ferias.total_dias or 0
        abn = ferias.dias_abono or 0
        dias_a_devolver = max(tot_inf, dias_gozo_reais + abn)

        for aq in aquisicoes:
            if dias_a_devolver <= 0:
                break
                
            espaco_disponivel = 30 - aq.saldo_dias
            devolucao_aqui = min(espaco_disponivel, dias_a_devolver)
            aq.saldo_dias += devolucao_aqui
            dias_a_devolver -= devolucao_aqui

            if aq.saldo_dias == 30:
                aq.status = 'Aberto'
            else:
                # Se devolveu mas ainda não chegou em 30, significa que tem outra férias fracionada comendo o saldo.
                # Como a rota individual só marca Agendado ou Em Férias baseada na data de *início* das férias que está sendo inserida, 
                # ao deletar uma fração não sabemos exatamente o status da fração que restou. Idealmente seria 'Aberto' ou 'Agendado' pra simplificar.
                aq.status = 'Aberto'

        db.session.delete(ferias)
        
        # Se o funcionário ainda estiver com status atual de ferias, revertemos para "Ativo"
        if funcionario and str(funcionario.status_atual).upper() == 'FERIAS':
            valor_antigo_status = str(funcionario.status_atual)
            funcionario.status_atual = 'Ativo'
            
            log = FuncionariosLog(
                metodo='CANCELAMENTO_FERIAS',
                matricula_funcionario=matricula,
            alterado_por=g.usuario.nome,
            id_usuario_alteracao=g.usuario_id,
                detalhes=[
                    FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=valor_antigo_status, valor_novo='Ativo')
                ]
            )
            db.session.add(log)

        db.session.commit()
        
        return jsonify({"mensagem": "Registro de férias removido com sucesso."}), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro de banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

@funcionarios_bp.route('/ferias-analise', methods=['GET'])
def analise_ferias_aquisicao():
    """
    Analisa e calcula os períodos aquisitivos de férias de todos os funcionários ativos,
    atualizando a tabela auxiliar 'funcionarios_ferias_aquisicao' com saldo de dias e status.
    ---
    tags:
      - Funcionarios
    responses:
      200:
        description: Análise concluída com sucesso
      500:
        description: Erro interno
    """
    try:
        # Pega todos os funcionários, ativos e desligados
        funcionarios_ativos = Funcionarios.query.all()
        hoje = datetime.now().date()
        
        resultados = []

        # Pré-carrega TODAS as aquisições e férias em 2 queries fixas (evita N+1 no loop)
        # Antes: 2 queries por funcionário = N×2 queries. Agora: 2 queries totais.
        todas_aquisicoes_list = FuncionariosFeriasAquisicao.query\
            .order_by(FuncionariosFeriasAquisicao.periodo_inicio.asc()).all()
        aquisicoes_por_mat = {}
        for aq in todas_aquisicoes_list:
            aquisicoes_por_mat.setdefault(aq.matricula, {})[aq.periodo_aquisitivo] = aq

        todas_ferias_list = FuncionariosFerias.query\
            .order_by(FuncionariosFerias.inicio_ferias.asc()).all()
        ferias_por_mat = {}
        for f in todas_ferias_list:
            ferias_por_mat.setdefault(f.matricula, []).append(f)

        for func in funcionarios_ativos:
            if not func.data_admissao:
                continue
                
            is_desligado = str(func.status_atual).upper() in ['DESLIGADO', 'DESLIGADA']
            dt_adm = func.data_admissao
            dt_fim_calc = func.data_desligamento if (is_desligado and func.data_desligamento) else hoje

            # Calcular quantos anos se passaram até a data limite (hoje ou data de demissão)
            anos_completos = dt_fim_calc.year - dt_adm.year
            if (dt_fim_calc.month, dt_fim_calc.day) < (dt_adm.month, dt_adm.day):
                anos_completos -= 1
            
            # Precisamos cobrir todos os períodos que já fecharam ou estão abertos até a demissão.
            periodos_necessarios = max(1, anos_completos + 1)
            
            # Usa dados pré-carregados em memória (sem query adicional)
            aquisicoes_existentes = aquisicoes_por_mat.get(func.matricula, {})
            
            for i in range(periodos_necessarios):
                # Usando relativedelta para lidar com anos bissextos corretamente
                p_inicio = dt_adm + relativedelta(years=i)
                p_fim = dt_adm + relativedelta(years=i+1) - relativedelta(days=1)
                
                # Período concessivo é os 12 meses seguintes ao fim do período aquisitivo
                c_fim = p_fim + relativedelta(years=1)
                
                str_periodo = f"{p_inicio.year}-{p_fim.year}"
                
                # Para cada período, precisamos ver quantas férias ele tirou daquele período.
                # Como não temos um vínculo direto entre a linha de férias e o período aquisitivo no payload atual antigo (só a string solta),
                # o ideal é processar o saldo depois ou assumir que o saldo deve ser recalculado.
                # Para simplificar aqui, garantimos a criação:
                
                if str_periodo not in aquisicoes_existentes:
                    nova_aquisicao = FuncionariosFeriasAquisicao(
                        matricula=func.matricula,
                        periodo_inicio=p_inicio,
                        periodo_fim=p_fim,
                        periodo_aquisitivo=str_periodo,
                        concessivo_fim=c_fim,
                        saldo_dias=30, # Inicia com 30 dias
                        status='Aberto'
                    )
                    db.session.add(nova_aquisicao)
                    aquisicoes_existentes[str_periodo] = nova_aquisicao
                    resultados.append(f"Período {str_periodo} criado para matricula {func.matricula}")

            # Agora atualizamos o saldo do funcionário com base nas férias que ele JÁ tirou
            # Usa dados pré-carregados em memória (sem query adicional)
            todas_ferias = ferias_por_mat.get(func.matricula, [])
            
            # Para refazer o saldo, resetamos virtualmente para calcular de baixo para cima
            saldos_virtuais = {aq.periodo_aquisitivo: 30 for aq in aquisicoes_existentes.values()}
            
            # Aplicamos as férias procurando primeiro o período exato 
            for f in todas_ferias:
                if not f.total_dias and not (f.inicio_ferias and f.fim_ferias):
                    continue
                    
                dias_gozo_reais = 0
                if f.inicio_ferias and f.fim_ferias:
                    dias_gozo_reais = (f.fim_ferias - f.inicio_ferias).days + 1
                    
                tot_inf = f.total_dias or 0
                abn = f.dias_abono or 0
                dias_a_descontar = max(tot_inf, dias_gozo_reais + abn)
                
                periodo_str = f.periodo
                
                # Tentar primeiro abater do período indicado na string (ex: "2023-2024")
                if periodo_str and periodo_str in saldos_virtuais:
                    desconto = min(saldos_virtuais[periodo_str], dias_a_descontar)
                    saldos_virtuais[periodo_str] -= desconto
                    dias_a_descontar -= desconto

                # Se sobrar dias a descontar (excedeu o mês ou não encontrou o período exato)
                if dias_a_descontar > 0:
                    # Percorre os períodos em ordem crescente (do mais antigo para o mais novo)
                    periodos_ordenados = sorted(aquisicoes_existentes.values(), key=lambda x: x.periodo_inicio)
                    
                    for aq in periodos_ordenados:
                        if dias_a_descontar <= 0:
                            break
                        
                        if saldos_virtuais[aq.periodo_aquisitivo] > 0:
                            # Se temos saldo neste período
                            desconto_aqui = min(saldos_virtuais[aq.periodo_aquisitivo], dias_a_descontar)
                            saldos_virtuais[aq.periodo_aquisitivo] -= desconto_aqui
                            dias_a_descontar -= desconto_aqui

            # Atualiza no banco os saldos finais, status e observacoes
            for aq in aquisicoes_existentes.values():
                novo_saldo = saldos_virtuais[aq.periodo_aquisitivo]
                aq.saldo_dias = novo_saldo
                
                # Se zerou as férias
                if novo_saldo == 0:
                    aq.status = 'Concluído'
                    aq.observacao = None
                else:
                    # Tem saldo restante. Verifica as regras de desligamento primeiro.
                    if is_desligado:
                        aq.status = 'Concluído - Desligamento'
                        aq.observacao = 'Funcionário desligado antes de tirar as férias para este período.'
                    else:
                        # Verifica se o período concessivo já venceu e a pessoa ainda tem saldo
                        if hoje > aq.concessivo_fim:
                            aq.status = 'Pendente'
                            aq.observacao = 'Funcionário não tirou todos os seus dias de férias dentro do período concessivo.'
                        else:
                            # Se ainda está dentro do período concessivo, mas já tirou uma parte e sobrou saldo
                            if novo_saldo < 30:
                                aq.status = 'Pendente'
                                aq.observacao = 'Funcionário possui saldo restante de férias.'
                            else:
                                # 30 dias intactos e dentro do prazo concessivo
                                aq.status = 'Aberto'
                                aq.observacao = None

            # Lógica de Sincronização de Status (Tabela Funcionarios)
            if todas_ferias and not is_desligado:
                # Encontrar se existe alguma férias ativa HOJE
                ferias_ativa = None
                for f in todas_ferias:
                    if f.inicio_ferias and f.fim_ferias:
                        if f.inicio_ferias <= hoje <= f.fim_ferias:
                            ferias_ativa = f
                            break
                            
                # Se encontrou férias ativas, garantir que o status seja FERIAS
                if ferias_ativa:
                    mudou = False
                    detalhes_log = []
                    
                    if str(func.status_atual).upper() != 'FERIAS':
                        detalhes_log.append(FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=str(func.status_atual), valor_novo='FERIAS'))
                        func.status_atual = 'FERIAS'
                        mudou = True
                        
                    if func.inicio_afastamento != ferias_ativa.inicio_ferias:
                        detalhes_log.append(FuncionariosLogDetalhes(campo_alterado='inicio_afastamento', valor_antigo=str(func.inicio_afastamento), valor_novo=str(ferias_ativa.inicio_ferias)))
                        func.inicio_afastamento = ferias_ativa.inicio_ferias
                        mudou = True
                        
                    prev_retorno = ferias_ativa.retorno or ferias_ativa.fim_ferias
                    if func.previsao_retorno != prev_retorno:
                        detalhes_log.append(FuncionariosLogDetalhes(campo_alterado='previsao_retorno', valor_antigo=str(func.previsao_retorno), valor_novo=str(prev_retorno)))
                        func.previsao_retorno = prev_retorno
                        mudou = True
                        
                    if mudou:
                        log = FuncionariosLog(
                            metodo='FERIAS_SYNC',
                            matricula_funcionario=func.matricula,
                            alterado_por='SISTEMA_ANALISE',
                            id_usuario_alteracao=0, # ID genérico para sistema
                            detalhes=detalhes_log
                        )
                        db.session.add(log)
                
                # Se não tem férias ativas hoje, mas o status continua preso como FERIAS, reverter para Ativo.
                else:
                    if str(func.status_atual).upper() == 'FERIAS':
                        valor_antigo = str(func.status_atual)
                        func.status_atual = 'Ativo'
                        
                        log = FuncionariosLog(
                            metodo='FERIAS_SYNC_REVERSAO',
                            matricula_funcionario=func.matricula,
                            alterado_por='SISTEMA_ANALISE',
                            id_usuario_alteracao=0,
                            detalhes=[
                                FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=valor_antigo, valor_novo='Ativo')
                            ]
                        )
                        db.session.add(log)

        db.session.commit()
        return jsonify({
            "mensagem": "Análise de férias processada com sucesso.",
            "detalhes": resultados
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro de banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500


@funcionarios_bp.route('/ferias-aquisicao', methods=['GET'])
def listar_ferias_aquisicao():
    """
    Lista todos os registros da tabela auxiliar de períodos aquisitivos de férias.
    ---
    tags:
      - Funcionarios
    responses:
      200:
        description: Lista de períodos aquisitivos
      500:
        description: Erro interno
    """
    try:
        page     = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)
        status   = request.args.get('status')  # Filtro: Aberto, Pendente, Concuído...
        matricula_filtro = request.args.get('matricula')

        query = db.session.query(
            FuncionariosFeriasAquisicao,
            Funcionarios.nome_completo
        ).join(
            Funcionarios, FuncionariosFeriasAquisicao.matricula == Funcionarios.matricula
        )

        if status:
            query = query.filter(FuncionariosFeriasAquisicao.status == status)
        if matricula_filtro:
            query = query.filter(FuncionariosFeriasAquisicao.matricula == matricula_filtro)

        query = query.order_by(
            FuncionariosFeriasAquisicao.matricula,
            FuncionariosFeriasAquisicao.periodo_inicio.asc()
        )

        total = query.count()
        offset = (page - 1) * per_page
        registros = query.limit(per_page).offset(offset).all()

        resultado = []
        for aq, nome in registros:
            item = aq.to_dict()
            item['nome_completo'] = nome
            resultado.append(item)

        import math
        return jsonify({
            "total": total,
            "pages": math.ceil(total / per_page) if per_page else 1,
            "current_page": page,
            "per_page": per_page,
            "data": resultado
        }), 200
    except Exception as e:
        return jsonify({"erro": f"Erro ao listar aquisições: {str(e)}"}), 500


@funcionarios_bp.route('/funcionarios/logs', methods=['GET'])
def listar_logs_gerais():
    """
    Retorna logs gerais de alterações em funcionários (últimos 1000).
    ---
    tags:
      - Funcionarios
    responses:
      200:
        description: Lista de logs
      500:
        description: Erro interno
    """
    try:
        page     = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 100, type=int)

        pagination = FuncionariosLog.query\
            .order_by(FuncionariosLog.data_alteracao.desc())\
            .paginate(page=page, per_page=per_page, error_out=False)

        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "data": [log.to_dict() for log in pagination.items]
        }), 200
    except Exception as e:
        return jsonify({"erro": f"Erro ao buscar logs: {str(e)}"}), 500

@funcionarios_bp.route('/funcionarios/logs/<string:matricula>', methods=['GET'])
def listar_logs_funcionario(matricula):
    """
    Retorna logs específicos de um funcionário.
    ---
    tags:
      - Funcionarios
    parameters:
      - in: path
        name: matricula
        required: true
        type: string
    responses:
      200:
        description: Lista de logs do funcionário
      500:
        description: Erro interno
    """
    try:
        logs = FuncionariosLog.query.filter_by(matricula_funcionario=matricula).order_by(FuncionariosLog.data_alteracao.desc()).all()
        return jsonify([log.to_dict() for log in logs]), 200
    except Exception as e:
        return jsonify({"erro": f"Erro ao buscar logs do funcionário: {str(e)}"}), 500

# =============================================================================
# ROTAS: AFASTAMENTOS
# =============================================================================

@funcionarios_bp.route('/afastamentos-funcionario/<string:matricula>', methods=['POST'])
def registrar_afastamento(matricula):
    """
    Registra um afastamento para um funcionário, atualizando seu status e datas.
    ---
    tags:
      - Afastamentos
    parameters:
      - in: path
        name: matricula
        required: true
        type: string
      - in: body
        name: body
        required: true
        schema:
          type: object
          required:
            - data_inicio_afastamento
            - motivo
          properties:
            motivo:
              type: string
            data_inicio_afastamento:
              type: string
              format: date
            data_previsao_retorno:
              type: string
              format: date
            observacao:
              type: string
            nome_usuario_editor:
              type: string
            id_usuario_editor:
              type: integer
    responses:
      200:
        description: Afastamento registrado com sucesso
      404:
        description: Funcionário não encontrado
      500:
        description: Erro interno
    """
    dados = request.get_json(silent=True) or {}

    try:
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()
        if not funcionario:
            return jsonify({"erro": "Funcionário não encontrado."}), 404

        motivo = dados.get('motivo')
        data_inicio = dados.get('data_inicio_afastamento')
        data_previsao = dados.get('data_previsao_retorno')
        observacao = dados.get('observacao')

        if not motivo or not data_inicio:
            return jsonify({"erro": "Os campos 'motivo' e 'data_inicio_afastamento' são obrigatórios."}), 400

        # Cria o registro de afastamento
        novo_afastamento = FuncionariosAfastados(
            matricula=matricula,
            nome_completo=funcionario.nome_completo,
            supervisor=funcionario.supervisor,
            coordenador=funcionario.coordenador,
            celula=funcionario.celula,
            canal=funcionario.canal,
            motivo=motivo,
            data_inicio_afastamento=data_inicio,
            data_previsao_retorno=data_previsao,
            observacao=observacao,
            ativo=True
        )
        db.session.add(novo_afastamento)

        # Atualiza o status e datas no registro do funcionário
        valor_antigo_status = str(funcionario.status_atual)
        valor_antigo_inicio = str(funcionario.inicio_afastamento)
        valor_antigo_previsao = str(funcionario.previsao_retorno)

        funcionario.status_atual = 'Afastado'
        funcionario.inicio_afastamento = data_inicio
        funcionario.previsao_retorno = data_previsao

        # Gera log
        log = FuncionariosLog(
            metodo='AFASTAMENTO',
            matricula_funcionario=matricula,
            alterado_por=g.usuario.nome,
            id_usuario_alteracao=g.usuario_id,
            detalhes=[
                FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=valor_antigo_status, valor_novo='Afastado'),
                FuncionariosLogDetalhes(campo_alterado='inicio_afastamento', valor_antigo=valor_antigo_inicio, valor_novo=str(data_inicio)),
                FuncionariosLogDetalhes(campo_alterado='previsao_retorno', valor_antigo=valor_antigo_previsao, valor_novo=str(data_previsao)),
            ]
        )
        db.session.add(log)
        db.session.commit()

        return jsonify({
            "mensagem": "Afastamento registrado com sucesso.",
            "afastamento": novo_afastamento.to_dict()
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro de banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500


@funcionarios_bp.route('/afastamentos-funcionario/<int:id_afastamento>/finalizar', methods=['PUT'])
def finalizar_afastamento(id_afastamento):
    """
    Finaliza um afastamento, revertendo o status do funcionário para Ativo.
    ---
    tags:
      - Afastamentos
    parameters:
      - in: path
        name: id_afastamento
        required: true
        type: integer
      - in: body
        name: body
        schema:
          type: object
          properties:
            nome_usuario_editor:
              type: string
            id_usuario_editor:
              type: integer
            observacao_retorno:
              type: string
            data_retorno:
              type: string
              format: date
              description: Data efetiva de retorno do funcionário (YYYY-MM-DD)
    responses:
      200:
        description: Afastamento finalizado com sucesso
      404:
        description: Afastamento não encontrado
      500:
        description: Erro interno
    """
    dados = request.get_json(silent=True) or {}

    try:
        afastamento = FuncionariosAfastados.query.get(id_afastamento)
        if not afastamento:
            return jsonify({"erro": "Afastamento não encontrado."}), 404

        if not afastamento.ativo:
            return jsonify({"erro": "Este afastamento já foi finalizado."}), 400

        matricula = afastamento.matricula
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()

        # Marca afastamento como encerrado
        afastamento.ativo = False
        obs_retorno = dados.get('observacao_retorno')
        data_retorno = dados.get('data_retorno')  # Data efetiva de retorno
        if obs_retorno:
            afastamento.observacao = (afastamento.observacao or '') + f' | Retorno: {obs_retorno}'
        if data_retorno:
            afastamento.data_retorno = data_retorno

        # Reverte o status e limpa as datas de afastamento do funcionário
        valor_antigo_status = str(funcionario.status_atual) if funcionario else ''

        if funcionario:
            funcionario.status_atual = 'Ativo'
            funcionario.inicio_afastamento = None
            funcionario.previsao_retorno = None

            log = FuncionariosLog(
                metodo='RETORNO_AFASTAMENTO',
                matricula_funcionario=matricula,
            alterado_por=g.usuario.nome,
            id_usuario_alteracao=g.usuario_id,
                detalhes=[
                    FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=valor_antigo_status, valor_novo='Ativo'),
                    FuncionariosLogDetalhes(campo_alterado='inicio_afastamento', valor_antigo=str(afastamento.data_inicio_afastamento), valor_novo='None'),
                    FuncionariosLogDetalhes(campo_alterado='previsao_retorno', valor_antigo=str(afastamento.data_previsao_retorno), valor_novo='None'),
                    FuncionariosLogDetalhes(campo_alterado='data_retorno', valor_antigo='None', valor_novo=str(data_retorno)),
                ]
            )
            db.session.add(log)

        db.session.commit()

        return jsonify({
            "mensagem": "Afastamento finalizado com sucesso. Funcionário retornou como Ativo.",
            "afastamento": afastamento.to_dict()
        }), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro de banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500


@funcionarios_bp.route('/afastamentos-funcionario', methods=['GET'])
@funcionarios_bp.route('/afastamentos-funcionario/<string:matricula>', methods=['GET'])
def listar_afastamentos(matricula=None):
    """
    Lista afastamentos. Pode filtrar por matrícula e/ou status ativo.
    ---
    tags:
      - Afastamentos
    parameters:
      - in: path
        name: matricula
        required: false
        type: string
      - in: query
        name: ativos
        type: boolean
        description: "Se true, retorna apenas afastamentos em andamento. Padrão: todos."
    responses:
      200:
        description: Lista de afastamentos
      500:
        description: Erro interno
    """
    try:
        query = FuncionariosAfastados.query

        if matricula:
            query = query.filter_by(matricula=matricula)

        ativos_param = request.args.get('ativos')
        if ativos_param is not None:
            query = query.filter_by(ativo=(ativos_param.lower() == 'true'))

        afastamentos = query.order_by(FuncionariosAfastados.data_inicio_afastamento.desc()).all()
        return jsonify([a.to_dict() for a in afastamentos]), 200

    except Exception as e:
        return jsonify({"erro": f"Erro ao listar afastamentos: {str(e)}"}), 500


@funcionarios_bp.route('/afastamentos-funcionario/<int:id_afastamento>', methods=['DELETE'])
def deletar_afastamento(id_afastamento):
    """
    Remove (cancela) um registro de afastamento.
    Se o funcionário ainda estiver com status 'Afastado', reverte para 'Ativo'.
    ---
    tags:
      - Afastamentos
    parameters:
      - in: path
        name: id_afastamento
        required: true
        type: integer
      - in: body
        name: body
        schema:
          type: object
          properties:
            nome_usuario_editor:
              type: string
            id_usuario_editor:
              type: integer
    responses:
      200:
        description: Afastamento removido com sucesso
      404:
        description: Afastamento não encontrado
      500:
        description: Erro interno
    """
    dados = request.get_json(silent=True) or {}

    try:
        afastamento = FuncionariosAfastados.query.get(id_afastamento)
        if not afastamento:
            return jsonify({"erro": "Afastamento não encontrado."}), 404

        matricula = afastamento.matricula
        funcionario = Funcionarios.query.filter_by(matricula=matricula).first()

        # Se o afastamento ainda está ativo e o funcionário ainda está Afastado, reverte o status
        if afastamento.ativo and funcionario and str(funcionario.status_atual).upper() == 'AFASTADO':
            valor_antigo_status = str(funcionario.status_atual)
            funcionario.status_atual = 'Ativo'
            funcionario.inicio_afastamento = None
            funcionario.previsao_retorno = None

            log = FuncionariosLog(
                metodo='CANCELAMENTO_AFASTAMENTO',
                matricula_funcionario=matricula,
            alterado_por=g.usuario.nome,
            id_usuario_alteracao=g.usuario_id,
                detalhes=[
                    FuncionariosLogDetalhes(campo_alterado='status_atual', valor_antigo=valor_antigo_status, valor_novo='Ativo')
                ]
            )
            db.session.add(log)

        db.session.delete(afastamento)
        db.session.commit()

        return jsonify({"mensagem": "Afastamento removido com sucesso."}), 200

    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro de banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500
