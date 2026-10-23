from flask import Blueprint, current_app, g, request, jsonify
from flask_cors import CORS
from database.connection import db
from database.models import WfmAbonos, Funcionarios
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import defer
from datetime import datetime
from services.auth_middleware import profile_has_permission, require_permission

abonos_bp = Blueprint("abonos_bp", __name__)
CORS(abonos_bp)


def _nome_real_editor(dados):
    """Resolve o autor sem substituir silenciosamente uma pessoa por 'Sistema'."""
    if current_app.config.get('AUTH_ENABLED', False):
        return str(getattr(g.usuario, 'nome', '') or '').strip()

    return str(dados.get('nome_usuario_editor') or '').strip()

def _aplicar_filtros_abonos(query):
    """Aplica os filtros de querystring comuns a listagem e ao resumo."""
    indicador = request.args.get('indicador')
    data_inicio = request.args.get('data_inicio')
    data_fim = request.args.get('data_fim')
    aprovado = request.args.get('aprovado')
    search = request.args.get('search', '')
    abrangencia = request.args.get('abrangencia')
    registrado_por = request.args.get('registrado_por')

    if indicador:
        query = query.filter(WfmAbonos.indicador == indicador)
    if abrangencia:
        query = query.filter(WfmAbonos.abrangencia == abrangencia)
    if data_inicio:
        query = query.filter(WfmAbonos.data_inicio >= data_inicio)
    if data_fim:
        query = query.filter(WfmAbonos.data_fim <= data_fim)
    if aprovado is not None:
        query = query.filter(WfmAbonos.aprovado == (aprovado.lower() == 'true'))
    if registrado_por:
        query = query.filter(func.lower(func.trim(WfmAbonos.registrado_por)) == registrado_por.lower().strip())

    if search:
        termo = f"%{search}%"
        query = query.filter(
            or_(
                WfmAbonos.matricula.ilike(termo),
                WfmAbonos.equipe.ilike(termo),
                WfmAbonos.motivo.ilike(termo)
            )
        )
    return query


def _calcular_resumo_abonos():
    """Calcula o resumo dos abonos conforme os filtros aplicados."""
    recusado_cond = and_(
        or_(WfmAbonos.aprovado.is_(False), WfmAbonos.aprovado.is_(None)),
        or_(
            and_(WfmAbonos.aprovado_por.isnot(None), WfmAbonos.aprovado_por != ''),
            WfmAbonos.motivo.like('[REPROVADO%')
        )
    )
    status_expr = case(
        (WfmAbonos.aprovado.is_(True), 'aprovados'),
        (recusado_cond, 'recusados'),
        else_='pendentes'
    ).label('status')

    query_resumo = _aplicar_filtros_abonos(db.session.query(status_expr, func.count(WfmAbonos.id)))
    linhas = query_resumo.group_by(status_expr).all()

    resumo = {"total": 0, "pendentes": 0, "aprovados": 0, "recusados": 0}
    for status, quantidade in linhas:
        resumo[status] = quantidade
        resumo["total"] += quantidade
    return resumo


def _obter_supervisores_ativos():
    """Retorna lista ordenada de supervisores ativos para filtros."""
    sups = [r[0] for r in db.session.query(func.distinct(Funcionarios.supervisor)).filter(
        Funcionarios.supervisor.isnot(None),
        Funcionarios.supervisor != '',
        Funcionarios.supervisor != ' - ',
        Funcionarios.status_atual != 'Desligado'
    ).order_by(Funcionarios.supervisor).all()]
    return sups


# octet_length usa o tamanho registrado no TOAST do PostgreSQL, sem precisar
# ler/descompactar a imagem base64 inteira so para saber se ela existe.
_TEM_ANEXO_EXPR = (func.coalesce(func.length(WfmAbonos.anexo_imagem), 0) > 0).label('tem_anexo')


@abonos_bp.route('/abonos', methods=['GET'])
def listar_abonos():
    """
    Lista todos os abonos com filtros opcionais, trazendo nome do colaborador via LEFT JOIN
    e totais de resumo/filtros no retorno paginado.
    """
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        all_data = request.args.get('all', 'false').lower() == 'true'

        incluir_anexo_param = request.args.get('incluir_anexo')
        if incluir_anexo_param is None:
            incluir_anexo = not all_data
        else:
            incluir_anexo = incluir_anexo_param.lower() == 'true'

        # Query principal com LEFT JOIN na tabela funcionarios para trazer o nome direto
        join_cond = func.trim(WfmAbonos.matricula) == func.trim(Funcionarios.matricula)

        if not incluir_anexo:
            query = db.session.query(
                WfmAbonos,
                Funcionarios.nome_completo.label('nome_colaborador'),
                _TEM_ANEXO_EXPR
            ).options(
                defer(WfmAbonos.anexo_imagem)
            ).outerjoin(Funcionarios, join_cond)

            def serializar(itens):
                res = []
                for abono, nome, tem in itens:
                    item_dict = abono.to_dict(incluir_anexo=False, tem_anexo=tem)
                    item_dict['nome_colaborador'] = nome or ''
                    res.append(item_dict)
                return res
        else:
            query = db.session.query(
                WfmAbonos,
                Funcionarios.nome_completo.label('nome_colaborador')
            ).outerjoin(Funcionarios, join_cond)

            def serializar(itens):
                res = []
                for abono, nome in itens:
                    item_dict = abono.to_dict(incluir_anexo=True)
                    item_dict['nome_colaborador'] = nome or ''
                    res.append(item_dict)
                return res

        query = _aplicar_filtros_abonos(query)
        query = query.order_by(WfmAbonos.data_cadastro.desc())

        if all_data:
            return jsonify(serializar(query.all())), 200

        pagination = query.paginate(page=page, per_page=per_page, error_out=False)

        # Totais para os cards e opções de filtros (calculados de forma ultra rápida)
        resumo = _calcular_resumo_abonos()
        supervisores = _obter_supervisores_ativos()

        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "resumo": resumo,
            "filtros": {
                "supervisores": supervisores
            },
            "data": serializar(pagination.items)
        }), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500


@abonos_bp.route('/abonos/resumo', methods=['GET'])
def resumo_abonos():
    """
    Retorna apenas os totais por status (calculados no banco), aceitando os mesmos filtros da listagem.
    ---
    tags:
      - Abonos
    responses:
      200:
        description: Totais de abonos por status
    """
    try:
        # Mesma regra do painel (getStatusJustificativa):
        # Aprovado -> aprovado = true
        # Recusado -> nao aprovado e (aprovado_por preenchido ou motivo iniciando com '[REPROVADO')
        # Pendente -> demais
        recusado_cond = and_(
            or_(WfmAbonos.aprovado.is_(False), WfmAbonos.aprovado.is_(None)),
            or_(
                and_(WfmAbonos.aprovado_por.isnot(None), WfmAbonos.aprovado_por != ''),
                WfmAbonos.motivo.like('[REPROVADO%')
            )
        )
        status_expr = case(
            (WfmAbonos.aprovado.is_(True), 'aprovados'),
            (recusado_cond, 'recusados'),
            else_='pendentes'
        ).label('status')

        query = _aplicar_filtros_abonos(db.session.query(status_expr, func.count(WfmAbonos.id)))
        linhas = query.group_by(status_expr).all()

        resumo = {"total": 0, "pendentes": 0, "aprovados": 0, "recusados": 0}
        for status, quantidade in linhas:
            resumo[status] = quantidade
            resumo["total"] += quantidade

        return jsonify(resumo), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500


@abonos_bp.route('/abonos/<int:id>', methods=['GET'])
def obter_abono(id):
    """
    Retorna um abono especifico, incluindo a imagem do anexo.
    ---
    tags:
      - Abonos
    responses:
      200:
        description: Abono encontrado
      404:
        description: Abono nao encontrado
    """
    try:
        abono = db.session.get(WfmAbonos, id)
        if not abono:
            return jsonify({"erro": "Abono não encontrado"}), 404
        return jsonify(abono.to_dict()), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

@abonos_bp.route('/abonos', methods=['POST'])
def criar_abono():
    """
    Cadastra um novo abono com validações de perfil e abrangência.
    """
    dados = request.json
    perfil = g.perfil
    nome_editor = _nome_real_editor(dados)
    abrangencia = dados.get('abrangencia')

    if not nome_editor or nome_editor.casefold() == 'sistema':
        return jsonify({
            "erro": "Não foi possível identificar o usuário que solicitou o abono."
        }), 400

    # Validações do Guia
    if abrangencia == 'Global' and not profile_has_permission('abonos', 'criar_global'):
        return jsonify({"erro": "Apenas usuários com perfil 'dev' podem cadastrar abonos globais."}), 403
    
    perfil_val = (perfil or dados.get('perfil_usuario_editor') or '').casefold()
    if perfil_val in ('supervisor', 'supervisor_treinamento'):
        # Força equipe com o nome do supervisor logado
        dados['equipe'] = nome_editor
        data_ini_str = str(dados.get('data_inicio') or '')[:10]
        if data_ini_str:
            hoje_str = datetime.now().strftime('%Y-%m-%d')
            if data_ini_str > hoje_str:
                return jsonify({"erro": "A data da ocorrência não pode ser futura."}), 400

    try:
        novo_abono = WfmAbonos(
            registrado_por=nome_editor,
            indicador=dados.get('indicador'),
            abrangencia=abrangencia,
            data_inicio=dados.get('data_inicio'),
            data_fim=dados.get('data_fim'),
            matricula=dados.get('matricula'),
            equipe=dados.get('equipe'),
            motivo=dados.get('motivo'),
            anexo_imagem=dados.get('anexo_imagem'),
            tipo_pausa=dados.get('tipo_pausa'),
            aprovado=False 
        )
        db.session.add(novo_abono)
        db.session.commit()
        return jsonify({"mensagem": "Abono cadastrado com sucesso!", "id": novo_abono.id}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": str(e)}), 500

@abonos_bp.route('/abonos/<int:id>', methods=['PUT'])
def atualizar_abono(id):
    """
    Atualiza um abono existente.
    """
    dados = request.json
    try:
        abono = WfmAbonos.query.get(id)
        if not abono:
            return jsonify({"erro": "Abono não encontrado"}), 404
        
        # Não permite alterar aprovação por aqui diretamente
        if 'aprovado' in dados:
            del dados['aprovado']

        # Campos permitidos para atualização
        campos_permitidos = [
            'indicador', 'abrangencia', 'data_inicio', 'data_fim', 
            'matricula', 'equipe', 'motivo', 'anexo_imagem', 'tipo_pausa'
        ]

        for key in campos_permitidos:
            if key in dados:
                setattr(abono, key, dados[key])
        
        db.session.commit()
        return jsonify({"mensagem": "Abono atualizado com sucesso"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": str(e)}), 500

@abonos_bp.route('/abonos/<int:id>', methods=['DELETE'])
def deletar_abono(id):
    """
    Remove um abono.
    """
    try:
        abono = WfmAbonos.query.get(id)
        if not abono:
            return jsonify({"erro": "Abono não encontrado"}), 404
        
        db.session.delete(abono)
        db.session.commit()
        return jsonify({"mensagem": "Abono removido com sucesso"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": str(e)}), 500

@abonos_bp.route('/abonos/<int:id>/aprovar', methods=['PATCH'])
@require_permission('abonos', 'aprovar')
def aprovar_abono(id):
    """
    Aprova um abono (apenas perfil 'dev').
    """
    nome_aprovador = g.usuario.nome
    
    try:
        abono = WfmAbonos.query.get(id)
        if not abono:
            return jsonify({"erro": "Abono não encontrado"}), 404
        
        abono.aprovado = True
        abono.aprovado_por = nome_aprovador
        abono.data_aprovacao = datetime.now()
        
        db.session.commit()

        # Sincroniza retroativamente o consolidado se o dia já foi finalizado
        _sincronizar_abono_consolidado(abono)

        # Dispara Notificação em Tempo Real via Socket.io
        try:
            from app import socketio
            socketio.emit('new_notification', {
                "title": "Abono Aprovado! ✅",
                "message": f"O abono da matrícula {abono.matricula} foi aprovado por {nome_aprovador}.",
                "type": "success",
                "persistent": False
            })
        except Exception as socket_err:
            print(f"[SOCKET ERROR] Falha ao emitir notificação: {socket_err}")

        return jsonify({"mensagem": "Abono aprovado com sucesso!"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": str(e)}), 500


def _sincronizar_abono_consolidado(abono):
    """
    Sincroniza automaticamente o abono aprovado com as tabelas de consolidado histórico
    caso a data seja anterior à data atual e a data já tenha sido consolidada.
    """
    try:
        from datetime import date, timedelta
        import re

        data_ini_raw = abono.data_inicio
        if not data_ini_raw:
            return

        if isinstance(data_ini_raw, str):
            dt_inicio = datetime.strptime(data_ini_raw[:10], '%Y-%m-%d').date()
        elif hasattr(data_ini_raw, 'date'):
            dt_inicio = data_ini_raw.date()
        else:
            dt_inicio = data_ini_raw

        data_fim_raw = abono.data_fim or data_ini_raw
        if isinstance(data_fim_raw, str):
            dt_fim = datetime.strptime(data_fim_raw[:10], '%Y-%m-%d').date()
        elif hasattr(data_fim_raw, 'date'):
            dt_fim = data_fim_raw.date()
        else:
            dt_fim = data_fim_raw

        hoje = date.today()
        if dt_inicio >= hoje:
            return

        indicador = str(abono.indicador or '').lower()
        is_abs = 'absenteismo' in indicador or 'falta' in indicador
        is_pausa = 'pausa' in indicador
        is_login = 'login' in indicador

        mat_raw = str(abono.matricula or '').strip()
        mat_trimmed = re.sub(r'^0+', '', mat_raw)
        equipe = str(abono.equipe or '').strip()
        abrangencia = str(abono.abrangencia or 'Individual').strip()
        motivo_texto = str(abono.motivo or '').strip() or 'Abonado pelo WFM'

        curr = dt_inicio
        while curr <= dt_fim and curr < hoje:
            data_str = curr.strftime('%Y-%m-%d')

            # 1. Absenteísmo
            if is_abs:
                check = db.session.execute(
                    db.text("SELECT COUNT(*) FROM wfm_absenteismo_historico WHERE data_referencia = :d"),
                    {"d": data_str}
                ).scalar()
                if check and check > 0:
                    if abrangencia == 'Equipe' and equipe:
                        db.session.execute(db.text("""
                            UPDATE wfm_absenteismo_historico
                            SET status = 'ABONADO',
                                perc_abs = 0.00,
                                justificativa = :motivo,
                                finalizado_em = CURRENT_TIMESTAMP
                            WHERE data_referencia = :d
                              AND (supervisor ILIKE :eq OR equipe ILIKE :eq OR coordenador ILIKE :eq)
                              AND status != 'PRESENTE'
                        """), {"motivo": motivo_texto, "d": data_str, "eq": f"%{equipe}%"})
                    elif abrangencia == 'Global':
                        db.session.execute(db.text("""
                            UPDATE wfm_absenteismo_historico
                            SET status = 'ABONADO',
                                perc_abs = 0.00,
                                justificativa = :motivo,
                                finalizado_em = CURRENT_TIMESTAMP
                            WHERE data_referencia = :d
                              AND status != 'PRESENTE'
                        """), {"motivo": motivo_texto, "d": data_str})
                    elif mat_raw:
                        db.session.execute(db.text("""
                            UPDATE wfm_absenteismo_historico
                            SET status = 'ABONADO',
                                perc_abs = 0.00,
                                justificativa = :motivo,
                                finalizado_em = CURRENT_TIMESTAMP
                            WHERE data_referencia = :d
                              AND (matricula = :m OR NULLIF(regexp_replace(regexp_replace(COALESCE(matricula, ''), '[^0-9]', '', 'g'), '^0+', ''), '') = :mt)
                        """), {"motivo": motivo_texto, "d": data_str, "m": mat_raw, "mt": mat_trimmed})

            # 2. Aderência de Pausas
            if is_pausa:
                check = db.session.execute(
                    db.text("SELECT COUNT(*) FROM wfm_aderencia_historico WHERE data_referencia = :d"),
                    {"d": data_str}
                ).scalar()
                if check and check > 0:
                    tipo_pausa_str = str(abono.tipo_pausa or '').upper()
                    is_total = (abono.tipo_justificativa == 'Total') or not tipo_pausa_str
                    just_p1 = is_total or 'P1' in tipo_pausa_str or 'NR1' in tipo_pausa_str
                    just_lanche = is_total or 'LANCHE' in tipo_pausa_str
                    just_p2 = is_total or 'P2' in tipo_pausa_str or 'NR2' in tipo_pausa_str

                    where_sql = ""
                    params = {"p1": just_p1, "lanche": just_lanche, "p2": just_p2, "d": data_str}
                    recalc_params = {"d": data_str}

                    if abrangencia == 'Equipe' and equipe:
                        where_sql = "AND (supervisor ILIKE :eq OR equipe ILIKE :eq)"
                        params["eq"] = f"%{equipe}%"
                        recalc_params["eq"] = f"%{equipe}%"
                    elif abrangencia == 'Global':
                        where_sql = ""
                    elif mat_raw:
                        where_sql = "AND (matricula = :m OR NULLIF(regexp_replace(regexp_replace(COALESCE(matricula, ''), '[^0-9]', '', 'g'), '^0+', ''), '') = :mt)"
                        params["m"] = mat_raw
                        params["mt"] = mat_trimmed
                        recalc_params["m"] = mat_raw
                        recalc_params["mt"] = mat_trimmed

                    if mat_raw or abrangencia in ('Equipe', 'Global'):
                        db.session.execute(db.text(f"""
                            UPDATE wfm_aderencia_historico
                            SET p1_status = CASE WHEN :p1 THEN 'Justificado' ELSE p1_status END,
                                lanche_status = CASE WHEN :lanche THEN 'Justificado' ELSE lanche_status END,
                                p2_status = CASE WHEN :p2 THEN 'Justificado' ELSE p2_status END,
                                status = CASE WHEN status = 'FALTA' THEN 'FALTA_ABONADO' ELSE status END,
                                finalizado_em = CURRENT_TIMESTAMP
                            WHERE data_referencia = :d
                            {where_sql}
                        """), params)

                        recalc_where = f"WHERE data_referencia = :d {where_sql}"
                        db.session.execute(db.text(f"""
                            UPDATE wfm_aderencia_historico
                            SET perc_aderencia = ROUND(
                                (
                                    (CASE WHEN p1_status IN ('Aderente', 'Justificado') THEN 1 ELSE 0 END) +
                                    (CASE WHEN lanche_status IN ('Aderente', 'Justificado') THEN 1 ELSE 0 END) +
                                    (CASE WHEN p2_status IN ('Aderente', 'Justificado') THEN 1 ELSE 0 END)
                                )::numeric * 100.0 / NULLIF(
                                    (CASE WHEN p1_prog IS NOT NULL AND p1_prog != '' THEN 1 ELSE 0 END) +
                                    (CASE WHEN lanche_prog IS NOT NULL AND lanche_prog != '' THEN 1 ELSE 0 END) +
                                    (CASE WHEN p2_prog IS NOT NULL AND p2_prog != '' THEN 1 ELSE 0 END),
                                    0
                                ),
                                2
                            )
                            {recalc_where}
                            AND (
                                (CASE WHEN p1_prog IS NOT NULL AND p1_prog != '' THEN 1 ELSE 0 END) +
                                (CASE WHEN lanche_prog IS NOT NULL AND lanche_prog != '' THEN 1 ELSE 0 END) +
                                (CASE WHEN p2_prog IS NOT NULL AND p2_prog != '' THEN 1 ELSE 0 END)
                            ) > 0
                        """), recalc_params)

                        db.session.execute(db.text(f"""
                            UPDATE wfm_aderencia_historico
                            SET perc_aderencia = 100.00
                            {recalc_where}
                            AND (
                                (CASE WHEN p1_prog IS NOT NULL AND p1_prog != '' THEN 1 ELSE 0 END) +
                                (CASE WHEN lanche_prog IS NOT NULL AND lanche_prog != '' THEN 1 ELSE 0 END) +
                                (CASE WHEN p2_prog IS NOT NULL AND p2_prog != '' THEN 1 ELSE 0 END)
                            ) = 0
                        """), recalc_params)

            # 3. Aderência de Login
            if is_login:
                check = db.session.execute(
                    db.text("SELECT COUNT(*) FROM wfm_aderencia_login_historico WHERE data_referencia = :d"),
                    {"d": data_str}
                ).scalar()
                if check and check > 0:
                    if abrangencia == 'Equipe' and equipe:
                        db.session.execute(db.text("""
                            UPDATE wfm_aderencia_login_historico
                            SET status_login = 'JUSTIFICADO',
                                finalizado_em = CURRENT_TIMESTAMP
                            WHERE data_referencia = :d
                              AND (supervisor ILIKE :eq OR coordenador ILIKE :eq)
                              AND status_login IN ('FALTA', 'ATRASO', 'SAIDA_ANTECIPADA')
                        """), {"d": data_str, "eq": f"%{equipe}%"})
                    elif abrangencia == 'Global':
                        db.session.execute(db.text("""
                            UPDATE wfm_aderencia_login_historico
                            SET status_login = 'JUSTIFICADO',
                                finalizado_em = CURRENT_TIMESTAMP
                            WHERE data_referencia = :d
                              AND status_login IN ('FALTA', 'ATRASO', 'SAIDA_ANTECIPADA')
                        """), {"d": data_str})
                    elif mat_raw:
                        db.session.execute(db.text("""
                            UPDATE wfm_aderencia_login_historico
                            SET status_login = 'JUSTIFICADO',
                                finalizado_em = CURRENT_TIMESTAMP
                            WHERE data_referencia = :d
                              AND (matricula = :m OR NULLIF(regexp_replace(regexp_replace(COALESCE(matricula, ''), '[^0-9]', '', 'g'), '^0+', ''), '') = :mt)
                              AND status_login IN ('FALTA', 'ATRASO', 'SAIDA_ANTECIPADA')
                        """), {"d": data_str, "m": mat_raw, "mt": mat_trimmed})

            curr += timedelta(days=1)

        db.session.commit()
    except Exception as sync_err:
        print(f"[SYNC ERROR] Falha ao sincronizar consolidado: {sync_err}")
