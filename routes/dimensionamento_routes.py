from flask import Blueprint, request, jsonify
from database.models import Funcionarios, DimensionamentoPausas, DimensionamentoPausasDetalhes, TrocaPausasTemporaria, HistoricoEstadosTimeline, SolicitacoesTrocaDefinitiva
from database.connection import db
from datetime import datetime, timedelta
from sqlalchemy.orm import selectinload
from sqlalchemy import text
from zoneinfo import ZoneInfo
import re

dimensionamento_bp = Blueprint('dimensionamento_bp', __name__)

import re # Importar regex para limpar strings se necessário

def _executar_troca_db(matricula_1, matricula_2, responsavel, dim_id=None, solicitacao_id=None):
    """
    Função interna para realizar a inversão de horários no banco de dados.
    Retorna (True, detalhes) ou (False, erro).
    """
    try:
        # 1. Busca dados cadastrais
        func_1 = Funcionarios.query.filter_by(matricula=matricula_1).first()
        func_2 = Funcionarios.query.filter_by(matricula=matricula_2).first()

        if not func_1 or not func_2:
            return False, "Um ou mais funcionários não encontrados."

        # 2. Busca os HORÁRIOS ATUAIS
        if not dim_id:
            return False, "O dimensionamento da troca definitiva nao foi informado."

        ultimo_dim_1 = DimensionamentoPausasDetalhes.query.filter_by(
            matricula=matricula_1,
            dimensionamento_id=dim_id
        ).order_by(DimensionamentoPausasDetalhes.id.desc()).first()

        ultimo_dim_2 = DimensionamentoPausasDetalhes.query.filter_by(
            matricula=matricula_2,
            dimensionamento_id=dim_id
        ).order_by(DimensionamentoPausasDetalhes.id.desc()).first()

        if not ultimo_dim_1 or not ultimo_dim_2:
             return False, "Dimensionamento/pausas não encontrados para um dos funcionários."

        # 3. CRIAÇÃO DOS NOVOS REGISTROS (SWAP)
        # Func 1 recebe horários do Func 2
        novo_reg_1 = DimensionamentoPausasDetalhes(
            dimensionamento_id=dim_id,
            matricula=func_1.matricula,
            colaborador=func_1.nome_completo,
            vq=func_1.celula,
            canal=func_1.canal,  
            supervisor=func_1.supervisor,
            coordenador=func_1.coordenador,
            entrada_escala=ultimo_dim_2.entrada_escala,
            saida_escala=ultimo_dim_2.saida_escala,
            pausa_1=ultimo_dim_2.pausa_1,
            lanche=ultimo_dim_2.lanche,
            pausa_2=ultimo_dim_2.pausa_2,
            origem_registro='TROCA_DEFINITIVA',
            solicitacao_id=solicitacao_id,
            observacao=f"Resp: {responsavel} | Trocado com: {func_2.nome_completo}"
        )
        db.session.add(novo_reg_1)
        db.session.flush()

        # Func 2 recebe horários do Func 1
        novo_reg_2 = DimensionamentoPausasDetalhes(
            dimensionamento_id=dim_id,
            matricula=func_2.matricula,
            colaborador=func_2.nome_completo,
            vq=func_2.celula,
            canal=func_2.canal,
            supervisor=func_2.supervisor,
            coordenador=func_2.coordenador,
            entrada_escala=ultimo_dim_1.entrada_escala,
            saida_escala=ultimo_dim_1.saida_escala,
            pausa_1=ultimo_dim_1.pausa_1,
            lanche=ultimo_dim_1.lanche,
            pausa_2=ultimo_dim_1.pausa_2,
            origem_registro='TROCA_DEFINITIVA',
            solicitacao_id=solicitacao_id,
            id_parceiro_troca=novo_reg_1.id,
            observacao=f"Resp: {responsavel} | Trocado com: {func_1.nome_completo}"
        )
        db.session.add(novo_reg_2)
        db.session.flush()
        novo_reg_1.id_parceiro_troca = novo_reg_2.id

        # 4. ATUALIZAÇÃO DA TABELA FUNCIONARIOS
        from datetime import datetime as dt_cls
        def calcular_carga(entrada, saida):
            if entrada and saida:
                e_dt = dt_cls.combine(dt_cls.today(), entrada)
                s_dt = dt_cls.combine(dt_cls.today(), saida)
                if s_dt < e_dt:
                    from datetime import timedelta
                    s_dt += timedelta(days=1)
                diff = s_dt - e_dt
                return f"{int(diff.total_seconds() // 3600):02d}:{int((diff.total_seconds() % 3600) // 60):02d}"
            return None

        func_1.horario_entrada = ultimo_dim_2.entrada_escala
        func_1.horario_saida = ultimo_dim_2.saida_escala
        func_1.carga_horaria = calcular_carga(func_1.horario_entrada, func_1.horario_saida)

        func_2.horario_entrada = ultimo_dim_1.entrada_escala
        func_2.horario_saida = ultimo_dim_1.saida_escala
        func_2.carga_horaria = calcular_carga(func_2.horario_entrada, func_2.horario_saida)

        # A troca definitiva passa a valer em D+1 na escala publicada do mes vigente.
        # A escala pode ter sido publicada por um estudo diferente daquele em que a
        # solicitacao foi aberta, por exemplo quando a aprovacao ocorre no mes seguinte.
        data_vigencia = datetime.now(ZoneInfo("America/Sao_Paulo")).date() + timedelta(days=1)
        primeiro_dia_mes_seguinte = (data_vigencia.replace(day=28) + timedelta(days=4)).replace(day=1)
        data_fim_vigencia = primeiro_dia_mes_seguinte - timedelta(days=1)

        # A solicitacao pode ter sido aberta em um dimensionamento de outro mes.
        # Mantem o dimensionamento aplicado do mes de vigencia sincronizado com a
        # escala publicada para que as telas de edicao exibam os mesmos horarios.
        meses_pt = {
            1: "Janeiro", 2: "Fevereiro", 3: "Março", 4: "Abril",
            5: "Maio", 6: "Junho", 7: "Julho", 8: "Agosto",
            9: "Setembro", 10: "Outubro", 11: "Novembro", 12: "Dezembro"
        }
        dimensionamentos_aplicados = DimensionamentoPausas.query.filter_by(
            mes_referencia=meses_pt[data_vigencia.month],
            ano_referencia=str(data_vigencia.year),
            aplicado=True
        ).all()
        ids_dimensionamentos_aplicados = [item.id for item in dimensionamentos_aplicados]
        detalhes_aplicados_atualizados = 0

        if ids_dimensionamentos_aplicados:
            detalhes_aplicados = DimensionamentoPausasDetalhes.query.filter(
                DimensionamentoPausasDetalhes.dimensionamento_id.in_(ids_dimensionamentos_aplicados),
                DimensionamentoPausasDetalhes.matricula.in_([matricula_1, matricula_2])
            ).all()

            for detalhe in detalhes_aplicados:
                if detalhe.matricula == matricula_1:
                    detalhe.entrada_escala = ultimo_dim_2.entrada_escala
                    detalhe.saida_escala = ultimo_dim_2.saida_escala
                    detalhe.pausa_1 = ultimo_dim_2.pausa_1
                    detalhe.lanche = ultimo_dim_2.lanche
                    detalhe.pausa_2 = ultimo_dim_2.pausa_2
                    parceiro = func_2.nome_completo
                else:
                    detalhe.entrada_escala = ultimo_dim_1.entrada_escala
                    detalhe.saida_escala = ultimo_dim_1.saida_escala
                    detalhe.pausa_1 = ultimo_dim_1.pausa_1
                    detalhe.lanche = ultimo_dim_1.lanche
                    detalhe.pausa_2 = ultimo_dim_1.pausa_2
                    parceiro = func_1.nome_completo

                detalhe.origem_registro = 'TROCA_DEFINITIVA'
                detalhe.solicitacao_id = solicitacao_id
                detalhe.observacao = f"Resp: {responsavel} | Trocado com: {parceiro}"
                detalhes_aplicados_atualizados += 1

        escala_atualizada = db.session.execute(text("""
            UPDATE wfm_escala_publicada
               SET entrada_escala = CASE
                       WHEN NULLIF(regexp_replace(regexp_replace(COALESCE(matricula::text, ''), '[^0-9]', '', 'g'), '^0+', ''), '') = :matricula_1
                           THEN :entrada_1
                       ELSE :entrada_2
                   END,
                   saida_escala = CASE
                       WHEN NULLIF(regexp_replace(regexp_replace(COALESCE(matricula::text, ''), '[^0-9]', '', 'g'), '^0+', ''), '') = :matricula_1
                           THEN :saida_1
                       ELSE :saida_2
                   END,
                   pausa_1 = CASE
                       WHEN NULLIF(regexp_replace(regexp_replace(COALESCE(matricula::text, ''), '[^0-9]', '', 'g'), '^0+', ''), '') = :matricula_1
                           THEN :pausa_1_1
                       ELSE :pausa_1_2
                   END,
                   lanche = CASE
                       WHEN NULLIF(regexp_replace(regexp_replace(COALESCE(matricula::text, ''), '[^0-9]', '', 'g'), '^0+', ''), '') = :matricula_1
                           THEN :lanche_1
                       ELSE :lanche_2
                   END,
                   pausa_2 = CASE
                       WHEN NULLIF(regexp_replace(regexp_replace(COALESCE(matricula::text, ''), '[^0-9]', '', 'g'), '^0+', ''), '') = :matricula_1
                           THEN :pausa_2_1
                       ELSE :pausa_2_2
                   END
             WHERE data_referencia::date BETWEEN :data_vigencia AND :data_fim_vigencia
               AND NULLIF(regexp_replace(regexp_replace(COALESCE(matricula::text, ''), '[^0-9]', '', 'g'), '^0+', ''), '')
                   IN (:matricula_1, :matricula_2)
        """), {
            "matricula_1": matricula_1.lstrip('0') or '0',
            "matricula_2": matricula_2.lstrip('0') or '0',
            "entrada_1": ultimo_dim_2.entrada_escala,
            "saida_1": ultimo_dim_2.saida_escala,
            "pausa_1_1": ultimo_dim_2.pausa_1,
            "lanche_1": ultimo_dim_2.lanche,
            "pausa_2_1": ultimo_dim_2.pausa_2,
            "entrada_2": ultimo_dim_1.entrada_escala,
            "saida_2": ultimo_dim_1.saida_escala,
            "pausa_1_2": ultimo_dim_1.pausa_1,
            "lanche_2": ultimo_dim_1.lanche,
            "pausa_2_2": ultimo_dim_1.pausa_2,
            "data_vigencia": data_vigencia,
            "data_fim_vigencia": data_fim_vigencia,
        })

        return True, {
            "msg": "Troca realizada com sucesso!",
            "data_vigencia": data_vigencia.isoformat(),
            "data_fim_vigencia": data_fim_vigencia.isoformat(),
            "escala_publicada_atualizados": escala_atualizada.rowcount,
            "dimensionamento_aplicado_atualizados": detalhes_aplicados_atualizados,
            "detalhes": [
                f"{func_1.nome_completo} assumiu o horário de {func_2.nome_completo}",
                f"{func_2.nome_completo} assumiu o horário de {func_1.nome_completo}"
            ]
        }
    except Exception as e:
        return False, str(e)

@dimensionamento_bp.route('/realizar-troca-horario', methods=['POST'])
def realizar_troca_horario():
    """
    Realiza a troca de horário entre dois funcionários.
    ---
    tags:
      - Dimensionamento
    parameters:
      - in: body
        name: body
        schema:
          type: object
          required:
            - matricula_solicitante
            - matricula_cedente
            - responsavel_troca
          properties:
            matricula_solicitante:
              type: string
            matricula_cedente:
              type: string
            responsavel_troca:
              type: string
    responses:
      201:
        description: Troca realizada com sucesso
      400:
        description: Erro na requisição ou violação de regras (VQ/Canal diferentes)
      404:
        description: Funcionário não encontrado
      500:
        description: Erro interno
    """
    # 1. Validação Básica de JSON
    if not request.is_json:
        return jsonify({"erro": "O corpo da requisição deve ser JSON."}), 400
    
    dados = request.get_json(silent=True)
    if dados is None:
        return jsonify({"erro": "JSON inválido."}), 400

    # 2. TRATATIVA DE DADOS OBRIGATÓRIOS
    campos_obrigatorios = ['matricula_solicitante', 'matricula_cedente', 'responsavel_troca']
    campos_faltantes = [campo for campo in campos_obrigatorios if campo not in dados or not dados.get(campo)]
    
    if campos_faltantes:
        return jsonify({
            "erro": "Dados obrigatórios não foram preenchidos.",
            "campos_faltantes": campos_faltantes
        }), 400

    # --- 3. SANITIZAÇÃO (APENAS NÚMEROS NA MATRÍCULA) ---
    # Garante que só salvaremos/buscaremos números, removendo traços ou letras
    def limpar_apenas_numeros(valor):
        return "".join(filter(str.isdigit, str(valor)))

    matricula_1 = limpar_apenas_numeros(dados.get('matricula_solicitante'))
    matricula_2 = limpar_apenas_numeros(dados.get('matricula_cedente'))
    responsavel = dados.get('responsavel_troca')
    dim_id = dados.get('dimensionamento_id') # Novo: ID do lote de dimensionamento

    try:
        # 4. Busca dados cadastrais
        func_1 = Funcionarios.query.filter_by(matricula=matricula_1).first()
        func_2 = Funcionarios.query.filter_by(matricula=matricula_2).first()

        if not func_1:
            return jsonify({"erro": f"Funcionário solicitante (Matrícula: {matricula_1}) não encontrado."}), 404
        if not func_2:
            return jsonify({"erro": f"Funcionário cedente (Matrícula: {matricula_2}) não encontrado."}), 404

        # 5. Validação Rigorosa (Mesma VQ e Canal)
        vq_1 = str(func_1.celula).strip().upper() if func_1.celula else ""
        vq_2 = str(func_2.celula).strip().upper() if func_2.celula else ""
        atend_1 = str(func_1.canal).strip().upper() if func_1.canal else ""
        atend_2 = str(func_2.canal).strip().upper() if func_2.canal else ""

        if vq_1 != vq_2:
            return jsonify({"erro": f"Troca não permitida: VQs diferentes ({func_1.celula} vs {func_2.celula})"}), 400
        if atend_1 != atend_2:
            return jsonify({"erro": f"Troca não permitida: Canais diferentes ({func_1.canal} vs {func_2.canal})"}), 400

        # 6. Execução via Helper (Troca administrativa direta, sem solicitacao_id)
        sucesso, resultado = _executar_troca_db(matricula_1, matricula_2, responsavel, dim_id, solicitacao_id=None)
        
        if sucesso:
            db.session.commit()
            return jsonify(resultado), 201
        else:
            db.session.rollback()
            return jsonify({"erro": resultado}), 500

    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500


@dimensionamento_bp.route('/solicitar-troca-definitiva', methods=['POST'])
def solicitar_troca_definitiva():
    """
    Cria uma solicitação de troca definitiva (Supervisão).
    """
    if not request.is_json:
        return jsonify({"erro": "JSON necessário"}), 400
    
    dados = request.get_json()
    matricula_1 = str(dados.get('matricula_solicitante', '')).strip()
    matricula_2 = str(dados.get('matricula_cedente', '')).strip()
    responsavel = dados.get('responsavel_solicitacao')
    obs = dados.get('observacao', '')
    dim_id = dados.get('dimensionamento_id')

    if not matricula_1 or not matricula_2 or not responsavel:
        return jsonify({"erro": "Matrículas e responsável são obrigatórios"}), 400

    try:
        # Validação básica de existência
        f1 = Funcionarios.query.filter_by(matricula=matricula_1).first()
        f2 = Funcionarios.query.filter_by(matricula=matricula_2).first()
        if not f1 or not f2:
            return jsonify({"erro": "Funcionário(s) não encontrado(s)"}), 404

        if f1.celula != f2.celula or f1.canal != f2.canal:
            return jsonify({"erro": "Troca não permitida: Células ou canais diferentes"}), 400

        nova_solicitacao = SolicitacoesTrocaDefinitiva(
            matricula_solicitante=matricula_1,
            matricula_cedente=matricula_2,
            dimensionamento_id=dim_id,
            responsavel_solicitacao=responsavel,
            observacao=obs,
            status='PENDENTE_COORDENACAO'
        )
        db.session.add(nova_solicitacao)
        db.session.commit()

        return jsonify({"msg": "Solicitação criada com sucesso e enviada para Coordenação!", "id": nova_solicitacao.id}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": str(e)}), 500


@dimensionamento_bp.route('/listar-solicitacoes-troca', methods=['GET'])
def listar_solicitacoes_troca():
    """
    Lista solicitações de troca definitiva.
    """
    try:
        status = request.args.get('status')
        query = SolicitacoesTrocaDefinitiva.query
        if status:
            query = query.filter_by(status=status)
        
        solicitacoes = query.order_by(SolicitacoesTrocaDefinitiva.data_solicitacao.desc()).all()
        
        # Pré-carrega todos os funcionários envolvidos em UMA única query (evita N+1)
        todas_mats = set()
        for s in solicitacoes:
            todas_mats.add(s.matricula_solicitante)
            todas_mats.add(s.matricula_cedente)
        
        mapa_funcs = {}
        if todas_mats:
            mapa_funcs = {
                f.matricula: f.nome_completo
                for f in db.session.query(Funcionarios.matricula, Funcionarios.nome_completo)
                    .filter(Funcionarios.matricula.in_(todas_mats))
                    .all()
            }
        
        resultado = []
        for s in solicitacoes:
            d = s.to_dict()
            d['nome_solicitante'] = mapa_funcs.get(s.matricula_solicitante, "N/D")
            d['nome_cedente']     = mapa_funcs.get(s.matricula_cedente, "N/D")
            resultado.append(d)

        return jsonify(resultado), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500


@dimensionamento_bp.route('/decidir-solicitacao-coordenacao', methods=['POST'])
def decidir_solicitacao_coordenacao():
    """
    Coordenação aprova ou reprova a solicitação.
    """
    dados = request.get_json()
    id_solicitacao = dados.get('id')
    decisao = dados.get('decisao') # 'APROVAR' ou 'REPROVAR'
    responsavel = dados.get('responsavel')
    motivo = dados.get('motivo_reprovacao', '')

    if not id_solicitacao or not decisao or not responsavel:
        return jsonify({"erro": "Dados incompletos"}), 400

    try:
        sol = SolicitacoesTrocaDefinitiva.query.get(id_solicitacao)
        if not sol:
            return jsonify({"erro": "Solicitação não encontrada"}), 404
        
        if sol.status != 'PENDENTE_COORDENACAO':
            return jsonify({"erro": "Solicitação já processada ou em outro estágio"}), 400

        sol.responsavel_coordenacao = responsavel
        sol.data_decisao_coordenacao = datetime.now()

        if decisao == 'APROVAR':
            sol.status = 'PENDENTE_TRAFEGO'
            msg = "Solicitação aprovada e enviada para o Tráfego!"
        else:
            sol.status = 'REPROVADO'
            sol.motivo_reprovacao = motivo
            msg = "Solicitação reprovada pela Coordenação."

        db.session.commit()
        return jsonify({"msg": msg}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": str(e)}), 500


@dimensionamento_bp.route('/finalizar-solicitacao-trafego', methods=['POST'])
def finalizar_solicitacao_trafego():
    """
    Tráfego aprova final e o sistema executa a troca.
    """
    dados = request.get_json()
    id_solicitacao = dados.get('id')
    decisao = dados.get('decisao') # 'APROVAR' ou 'REPROVAR'
    responsavel = dados.get('responsavel')
    motivo = dados.get('motivo_reprovacao', '')

    if not id_solicitacao or not decisao or not responsavel:
        return jsonify({"erro": "Dados incompletos"}), 400

    try:
        sol = SolicitacoesTrocaDefinitiva.query.get(id_solicitacao)
        if not sol:
            return jsonify({"erro": "Solicitação não encontrada"}), 404
        
        if sol.status != 'PENDENTE_TRAFEGO':
            return jsonify({"erro": "Solicitação aguardando coordenação ou já finalizada"}), 400

        sol.responsavel_trafego = responsavel
        sol.data_decisao_trafego = datetime.now()

        if decisao == 'APROVAR':
            # EXECUTA A TROCA REAL
            sucesso, resultado = _executar_troca_db(
                sol.matricula_solicitante, 
                sol.matricula_cedente, 
                f"{sol.responsavel_solicitacao} | Apprv: {responsavel}",
                sol.dimensionamento_id,
                solicitacao_id=sol.id
            )
            if sucesso:
                sol.status = 'APROVADO'
                db.session.commit()
                return jsonify({
                    "msg": "Troca finalizada e aplicada com sucesso!",
                    "detalhes": resultado['detalhes'],
                    "data_vigencia": resultado['data_vigencia'],
                    "data_fim_vigencia": resultado['data_fim_vigencia'],
                    "escala_publicada_atualizados": resultado['escala_publicada_atualizados'],
                    "dimensionamento_aplicado_atualizados": resultado['dimensionamento_aplicado_atualizados']
                }), 200
            else:
                db.session.rollback()
                return jsonify({"erro": f"Erro ao executar troca no banco: {resultado}"}), 500
        else:
            sol.status = 'REPROVADO'
            sol.motivo_reprovacao = motivo
            db.session.commit()
            return jsonify({"msg": "Solicitação reprovada pelo Tráfego"}), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": str(e)}), 500


@dimensionamento_bp.route('/realizar-troca-temporaria', methods=['POST'])
def realizar_troca_temporaria():
    """
    Realiza uma troca de horário temporária (apenas para uma data específica).
    Atualiza a tabela Funcionarios e salva o estado original para reversão automática.
    """
    if not request.is_json:
        return jsonify({"erro": "O corpo da requisição deve ser JSON."}), 400
    
    dados = request.get_json(silent=True)
    if not dados:
        return jsonify({"erro": "JSON inválido."}), 400

    campos_obrigatorios = ['matricula_solicitante', 'matricula_cedente', 'data_troca', 'responsavel_troca']
    for campo in campos_obrigatorios:
        if not dados.get(campo):
            return jsonify({"erro": f"Campo obrigatório '{campo}' não preenchido."}), 400

    def limpar_apenas_numeros(valor):
        return "".join(filter(str.isdigit, str(valor)))

    matricula_1 = limpar_apenas_numeros(dados.get('matricula_solicitante'))
    matricula_2 = limpar_apenas_numeros(dados.get('matricula_cedente'))
    data_troca_str = dados.get('data_troca')
    responsavel = dados.get('responsavel_troca')

    try:
        data_troca = datetime.strptime(data_troca_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({"erro": "Formato de data inválido. Use AAAA-MM-DD."}), 400

    try:
        func_1 = Funcionarios.query.filter_by(matricula=matricula_1).first()
        func_2 = Funcionarios.query.filter_by(matricula=matricula_2).first()

        if not func_1 or not func_2:
            return jsonify({"erro": "Um ou mais funcionários não encontrados."}), 404

        # Validação de mesma célula/canal
        if (func_1.celula != func_2.celula) or (func_1.canal != func_2.canal):
            return jsonify({"erro": "Troca temporária bloqueada: Células ou Canais diferentes."}), 400

        # BUSCA AS PAUSAS ATIVAS (Dimensionamento do Mês)
        meses_pt = {
            1: "Janeiro", 2: "Fevereiro", 3: "Março", 4: "Abril", 5: "Maio", 6: "Junho",
            7: "Julho", 8: "Agosto", 9: "Setembro", 10: "Outubro", 11: "Novembro", 12: "Dezembro"
        }
        mes_ref = meses_pt[data_troca.month]
        ano_ref = str(data_troca.year)

        def buscar_dados_escala_agente(mat):
            detalhe = DimensionamentoPausasDetalhes.query.join(DimensionamentoPausas).filter(
                DimensionamentoPausasDetalhes.matricula == mat,
                DimensionamentoPausas.mes_referencia == mes_ref,
                DimensionamentoPausas.ano_referencia == ano_ref,
                DimensionamentoPausas.aplicado == True
            ).first()
            if detalhe:
                return (
                    detalhe.entrada_escala, 
                    detalhe.saida_escala, 
                    detalhe.pausa_1, 
                    detalhe.lanche, 
                    detalhe.pausa_2
                )
            return None, None, None, None, None

        ent_sol, sai_sol, p1_sol, lan_sol, p2_sol = buscar_dados_escala_agente(matricula_1)
        ent_ced, sai_ced, p1_ced, lan_ced, p2_ced = buscar_dados_escala_agente(matricula_2)

        # Prioriza o Dimensionamento (WFM), mas mantém o RH como fallback caso não exista estudo aplicado
        horario_ent_sol = ent_sol or func_1.horario_entrada
        horario_sai_sol = sai_sol or func_1.horario_saida
        horario_ent_ced = ent_ced or func_2.horario_entrada
        horario_sai_ced = sai_ced or func_2.horario_saida

        hoje = datetime.now().date()
        aplicar_agora = (data_troca == hoje)

        status_inicial = 'Ativa' if aplicar_agora else 'Agendado'

        # Salva o registro da troca temporária com os horários e PAUSAS do Dimensionamento (ou RH fallback)
        nova_troca_temp = TrocaPausasTemporaria(
            matricula_solicitante=matricula_1,
            matricula_cedente=matricula_2,
            data_troca=data_troca,
            entrada_orig_solic=horario_ent_sol,
            saida_orig_solic=horario_sai_sol,
            p1_orig_solic=p1_sol,
            lanche_orig_solic=lan_sol,
            p2_orig_solic=p2_sol,
            entrada_orig_cedente=horario_ent_ced,
            saida_orig_cedente=horario_sai_ced,
            p1_orig_cedente=p1_ced,
            lanche_orig_cedente=lan_ced,
            p2_orig_cedente=p2_ced,
            responsavel_troca=responsavel,
            aplicado=aplicar_agora,
            status=status_inicial
        )
        db.session.add(nova_troca_temp)

        if aplicar_agora:
            # Inverte os horários na tabela Funcionarios APENAS se for para hoje
            # Agora utilizando os horários do dimensionamento (se disponíveis) para garantir sincronia
            from datetime import datetime as dt_cls
            def calcular_carga_horaria(entrada, saida):
                if entrada and saida:
                    entrada_dt = dt_cls.combine(dt_cls.today(), entrada)
                    saida_dt = dt_cls.combine(dt_cls.today(), saida)
                    if saida_dt < entrada_dt:
                        from datetime import timedelta
                        saida_dt += timedelta(days=1)
                    diferenca = saida_dt - entrada_dt
                    return f"{int(diferenca.total_seconds() // 3600):02d}:{int((diferenca.total_seconds() % 3600) // 60):02d}"
                return None

            # Func 1 assume os horários que eram do Func 2 no dimensionamento (ou RH fallback)
            func_1.horario_entrada = horario_ent_ced
            func_1.horario_saida = horario_sai_ced
            func_1.carga_horaria = calcular_carga_horaria(func_1.horario_entrada, func_1.horario_saida)

            # Func 2 assume os horários que eram do Func 1 no dimensionamento (ou RH fallback)
            func_2.horario_entrada = horario_ent_sol
            func_2.horario_saida = horario_sai_sol
            func_2.carga_horaria = calcular_carga_horaria(func_2.horario_entrada, func_2.horario_saida)

        db.session.commit()

        msg = f"Troca temporária agendada como '{status_inicial}' com sucesso!"
        return jsonify({
            "msg": msg,
            "detalhes": {
                "aplicado_imediatamente": aplicar_agora,
                "status": status_inicial,
                "data_troca": data_troca_str
            }
        }), 201

    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro ao realizar troca temporária: {str(e)}"}), 500


@dimensionamento_bp.route('/listar-dimensionamentos', methods=['GET'])
def listar_dimensionamentos():
    """
    Lista todos os dimensionamentos (cabeçalhos).
    ---
    tags:
      - Dimensionamento
    responses:
      200:
        description: Lista de dimensionamentos
      500:
        description: Erro interno
    """
    try:
        page     = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        vq_filtro  = request.args.get('vq')
        canal_filtro = request.args.get('canal')
        mes_filtro = request.args.get('mes_referencia')
        ano_filtro = request.args.get('ano_referencia')

        query = DimensionamentoPausas.query
        if vq_filtro:
            query = query.filter(DimensionamentoPausas.vq == vq_filtro)
        if canal_filtro:
            query = query.filter(DimensionamentoPausas.canal == canal_filtro)
        if mes_filtro:
            query = query.filter(DimensionamentoPausas.mes_referencia == mes_filtro)
        if ano_filtro:
            query = query.filter(DimensionamentoPausas.ano_referencia == ano_filtro)

        all_data = request.args.get('all', 'false').lower() == 'true'
        if all_data:
            results = query\
                .options(selectinload(DimensionamentoPausas.detalhes))\
                .order_by(DimensionamentoPausas.id.desc())\
                .all()
            return jsonify([item.to_dict() for item in results]), 200

        pagination = query\
            .options(selectinload(DimensionamentoPausas.detalhes))\
            .order_by(DimensionamentoPausas.id.desc())\
            .paginate(page=page, per_page=per_page, error_out=False)

        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "data": [item.to_dict() for item in pagination.items]
        }), 200

    except Exception as e:
        return jsonify({"erro": f"Erro ao buscar dimensionamentos: {str(e)}"}), 500

@dimensionamento_bp.route('/listar-trocas-avulsas', methods=['GET'])
def listar_trocas():
    """
    Lista trocas manuais (avulsas).
    ---
    tags:
      - Dimensionamento
    responses:
      200:
        description: Lista de trocas avulsas
      500:
        description: Erro interno
    """
    try:
        page     = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 50, type=int)
        data_inicio = request.args.get('data_inicio')
        data_fim    = request.args.get('data_fim')

        query = DimensionamentoPausasDetalhes.query.filter(
            DimensionamentoPausasDetalhes.origem_registro == 'TROCA_DEFINITIVA'
        )

        if data_inicio:
            from datetime import datetime as _dt
            dt_ini = _dt.strptime(data_inicio, '%Y-%m-%d')
            query = query.filter(DimensionamentoPausasDetalhes.data_geracao >= dt_ini)
        if data_fim:
            from datetime import datetime as _dt2, timedelta
            dt_fim = _dt2.strptime(data_fim, '%Y-%m-%d') + timedelta(days=1)
            query = query.filter(DimensionamentoPausasDetalhes.data_geracao < dt_fim)

        all_data = request.args.get('all', 'false').lower() == 'true'
        if all_data:
            results = query\
                .order_by(DimensionamentoPausasDetalhes.data_geracao.desc())\
                .all()
            return jsonify([item.to_dict() for item in results]), 200

        pagination = query\
            .order_by(DimensionamentoPausasDetalhes.data_geracao.desc())\
            .paginate(page=page, per_page=per_page, error_out=False)

        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "data": [t.to_dict() for t in pagination.items]
        }), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

# Adicione ao final do seu arquivo de rotas (dimensionamento_bp)

@dimensionamento_bp.route('/excluir-troca/<int:id_registro>', methods=['DELETE'])
def excluir_troca_manual(id_registro):
    """
    Exclui uma troca manual e reverte os horários dos funcionários.
    """
    try:
        # 1. Busca o registro pelo ID
        registro = DimensionamentoPausasDetalhes.query.get(id_registro)

        if not registro:
            return jsonify({"erro": "Registro não encontrado."}), 404

        if registro.origem_registro != 'TROCA_DEFINITIVA':
            return jsonify({"erro": "Não é permitido excluir registros oficiais ou do sistema. Apenas trocas manuais."}), 403

        # LÓGICA DE REVERSÃO CASADA
        registros_para_excluir = [registro]
        parceiro_encontrado = None

        if registro.id_parceiro_troca:
            # Busca o parceiro pelo ID direto (mais seguro)
            parceiro_encontrado = DimensionamentoPausasDetalhes.query.get(registro.id_parceiro_troca)
            if parceiro_encontrado:
                registros_para_excluir.append(parceiro_encontrado)
        else:
            # Fallback para observação caso o registro seja antigo
            obs = registro.observacao or ""
            match_parceiro = re.search(r'Trocado with: (.+)', obs)
            if match_parceiro:
                nome_parceiro = match_parceiro.group(1).strip()
                parceiro_encontrado = DimensionamentoPausasDetalhes.query.filter(
                    DimensionamentoPausasDetalhes.colaborador == nome_parceiro,
                    DimensionamentoPausasDetalhes.origem_registro == 'TROCA_DEFINITIVA',
                    DimensionamentoPausasDetalhes.observacao.contains(f"Trocado com: {registro.colaborador}")
                ).first()
                if parceiro_encontrado:
                    registros_para_excluir.append(parceiro_encontrado)

        # 2. RESTAURAÇÃO DOS HORÁRIOS NA TABELA FUNCIONARIOS
        from datetime import datetime as dt_cls
        def calcular_carga_horaria(entrada, saida):
            if entrada and saida:
                entrada_dt = dt_cls.combine(dt_cls.today(), entrada)
                saida_dt = dt_cls.combine(dt_cls.today(), saida)
                if saida_dt < entrada_dt:
                    from datetime import timedelta
                    saida_dt += timedelta(days=1)
                diferenca = saida_dt - entrada_dt
                total_horas = int(diferenca.total_seconds() // 3600)
                total_minutos = int((diferenca.total_seconds() % 3600) // 60)
                return f"{total_horas:02d}:{total_minutos:02d}"
            return None

        # Para cada registro (o alvo e seu par), vamos descobrir qual era o horário original.
        # Lembra: O 'ID Origem' no registro A aponta para o horário que era do B.
        # Portanto, para reverter A, precisamos do 'ID Origem' que está no registro do B.
        
        for reg in registros_para_excluir:
            # Encontra quem é o "eu" e quem é o "outro" nesta iteração
            outro_reg = next((r for r in registros_para_excluir if r.id != reg.id), None)
            
            # Se encontrou o par, o horário original deste funcionário está no 'ID Origem' do par
            alvo_id_origem = None
            if outro_reg:
                m = re.search(r'ID Origem: (\d+)', outro_reg.observacao or "")
                if m: alvo_id_origem = int(m.group(1))
            else:
                # Se não tem par (troca individual ou erro de vínculo), tenta usar o próprio ID Origem 
                # (embora isso tecnicamente inverta se for uma troca casada solitária)
                m = re.search(r'ID Origem: (\d+)', reg.observacao or "")
                if m: alvo_id_origem = int(m.group(1))

            if alvo_id_origem:
                origem_dim = DimensionamentoPausasDetalhes.query.get(alvo_id_origem)
                if origem_dim:
                    func = Funcionarios.query.filter_by(matricula=reg.matricula).first()
                    if func:
                        func.horario_entrada = origem_dim.entrada_escala
                        func.horario_saida = origem_dim.saida_escala
                        func.carga_horaria = calcular_carga_horaria(func.horario_entrada, func.horario_saida)

        # 3. Realiza a exclusão dos registros
        for reg in registros_para_excluir:
            db.session.delete(reg)
            
        db.session.commit()

        msg = "Troca excluída com sucesso!"
        if len(registros_para_excluir) > 1:
            msg = f"Troca casada excluída e horários de {registros_para_excluir[0].colaborador} e {registros_para_excluir[1].colaborador} revertidos!"

        return jsonify({"msg": msg}), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro ao excluir: {str(e)}"}), 500

@dimensionamento_bp.route('/salvar-dimensionamento', methods=['POST'])
def salvar_dimensionamento():
    """
    Salva um novo dimensionamento completo.
    ---
    tags:
      - Dimensionamento
    parameters:
      - in: body
        name: body
        schema:
          type: object
          required:
            - vq
            - canal
            - mes_referencia
            - ano_referencia
            - detalhes
          properties:
            vq:
              type: string
            canal:
              type: string
            mes_referencia:
              type: string
            ano_referencia:
              type: string
            aplicado:
              type: boolean
              default: false
            id_erlang:
              type: integer
              description: ID da simulação Erlang (Opcional)
            detalhes:
              type: array
              items:
                type: object
                required:
                  - matricula
                properties:
                  matricula:
                    type: string
                  colaborador:
                    type: string
                  vq:
                    type: string
                  canal:
                    type: string
                  supervisor:
                    type: string
                  coordenador:
                    type: string
                  entrada_escala:
                    type: string
                    description: HH:MM
                  saida_escala:
                    type: string
                    description: HH:MM
                  pausa_1:
                    type: string
                    description: HH:MM
                  lanche:
                    type: string
                    description: HH:MM
                  pausa_2:
                    type: string
                    description: HH:MM
                  observacao:
                    type: string
    responses:
      201:
        description: Salvo com sucesso
      400:
        description: Dados inválidos ou faltantes
      500:
        description: Erro interno
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({"erro": "JSON inválido."}), 400

        # Campos obrigatórios do cabeçalho (DimensionamentoPausas)
        # id_erlang pode ser opcional dependendo do fluxo, mas vamos pegar se vier
        campos_obrigatorios = ['vq', 'canal', 'mes_referencia', 'ano_referencia', 'detalhes']
        campos_faltantes = [campo for campo in campos_obrigatorios if campo not in data]
        
        if campos_faltantes:
            return jsonify({"erro": f"Campos faltantes: {', '.join(campos_faltantes)}"}), 400

        # Criar o cabeçalho
        novo_dim = DimensionamentoPausas(
            id_erlang=data.get('id_erlang'), # Pode ser None
            vq=data.get('vq'),
            canal=data.get('canal'),
            mes_referencia=data.get('mes_referencia'),
            ano_referencia=data.get('ano_referencia'),
            aplicado=data.get('aplicado', False) # Default False
        )
        
        db.session.add(novo_dim)
        db.session.flush() # Para gerar o ID do novo_dim antes de usar nos detalhes

        # Processar detalhes
        detalhes = data.get('detalhes', [])
        if not isinstance(detalhes, list):
             return jsonify({"erro": "'detalhes' deve ser uma lista."}), 400

        def parse_time(time_str):
            if not time_str: return None
            try:
                # Tenta formato completo ou parcial
                return datetime.strptime(str(time_str)[:8], "%H:%M:%S").time()
            except ValueError:
                try: 
                     return datetime.strptime(str(time_str), "%H:%M").time()
                except:
                     return None

        count_detalhes = 0
        for item in detalhes:
            matricula_raw = item.get('matricula')
            
            # Limpar matrícula (apenas números) se existir
            matricula = "".join(filter(str.isdigit, str(matricula_raw))) if matricula_raw else None

            novo_detalhe = DimensionamentoPausasDetalhes(
                dimensionamento_id=novo_dim.id,
                matricula=matricula,
                colaborador=item.get('colaborador'),
                vq=item.get('vq'),
                canal=item.get('canal'),
                supervisor=item.get('supervisor'),
                coordenador=item.get('coordenador'),
                entrada_escala=parse_time(item.get('entrada_escala')),
                saida_escala=parse_time(item.get('saida_escala')),
                pausa_1=parse_time(item.get('pausa_1')),
                lanche=parse_time(item.get('lanche')),
                pausa_2=parse_time(item.get('pausa_2')),
                observacao=item.get('observacao'),
                origem_registro='SISTEMA', # Garante que a origem seja sistema
                id_parceiro_troca=None    # Garante que parceiro seja nulo
            )
            db.session.add(novo_detalhe)
            count_detalhes += 1

        db.session.commit()

        return jsonify({
            "msg": "Dimensionamento salvo com sucesso!",
            "id_dimensionamento": novo_dim.id,
            "qtd_detalhes": count_detalhes
        }), 201

    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro ao salvar dimensionamento: {str(e)}"}), 500


@dimensionamento_bp.route('/aplicar-dimensionamento', methods=['POST'])
def aplicar_dimensionamento():
    """
    Aplica um dimensionamento de pausas, atualizando os horários dos funcionários.
    ---
    tags:
      - Dimensionamento
    parameters:
      - in: body
        name: body
        schema:
          type: object
          required:
            - id
            - vq
            - canal
          properties:
            id:
              type: integer
              description: ID do dimensionamento a ser aplicado
            id_erlang:
              type: integer
              description: ID da simulação Erlang (opcional)
            vq:
              type: string
              description: Virtual Queue (célula)
            canal:
              type: string
              description: Canal de atendimento
            mes_referencia:
              type: string
              description: Mês de referência do dimensionamento
            aplicado:
              type: boolean
              description: Sempre será definido como true internamente
    responses:
      200:
        description: Dimensionamento aplicado com sucesso
      400:
        description: Dados inválidos ou faltantes
      404:
        description: Dimensionamento não encontrado
      500:
        description: Erro interno
    """
    try:
        data = request.get_json()
        if not data:
            return jsonify({"erro": "JSON inválido ou corpo da requisição vazio."}), 400

        # Validar campos obrigatórios
        campos_obrigatorios = ['id', 'vq', 'canal']
        campos_faltantes = [c for c in campos_obrigatorios if not data.get(c)]
        if campos_faltantes:
            return jsonify({
                "erro": "Campos obrigatórios não informados.",
                "campos_faltantes": campos_faltantes
            }), 400

        dim_id = data.get('id')
        vq = str(data.get('vq')).strip()
        canal = str(data.get('canal')).strip()

        # 1. Buscar o dimensionamento que será aplicado
        dimensionamento = DimensionamentoPausas.query.get(dim_id)
        if not dimensionamento:
            return jsonify({"erro": f"Dimensionamento com id {dim_id} não encontrado."}), 404

        # 2. Desativar qualquer outro dimensionamento ativo para a mesma vq + canal
        dimensionamentos_ativos = DimensionamentoPausas.query.filter(
            DimensionamentoPausas.vq == vq,
            DimensionamentoPausas.canal == canal,
            DimensionamentoPausas.aplicado == True,
            DimensionamentoPausas.id != dim_id
        ).all()

        for dim_ativo in dimensionamentos_ativos:
            dim_ativo.aplicado = False

        # 3. Ativar o dimensionamento selecionado
        dimensionamento.aplicado = True

        # 4. Pré-carrega todos os funcionários do dimensionamento em UMA query (evita N+1)
        # Em vez de 1 query por colaborador dentro do loop
        matriculas_dim = [
            detalhe.matricula
            for detalhe in dimensionamento.detalhes
            if detalhe.matricula
        ]
        mapa_funcs = {}
        if matriculas_dim:
            mapa_funcs = {
                f.matricula: f
                for f in Funcionarios.query
                    .filter(Funcionarios.matricula.in_(matriculas_dim))
                    .all()
            }

        funcionarios_atualizados = 0
        funcionarios_nao_encontrados = []

        for detalhe in dimensionamento.detalhes:
            matricula = detalhe.matricula
            if not matricula:
                continue

            funcionario = mapa_funcs.get(matricula)
            if not funcionario:
                funcionarios_nao_encontrados.append(matricula)
                continue

            # Atualizar horários com os valores do dimensionamento
            funcionario.horario_entrada = detalhe.entrada_escala
            funcionario.horario_saida = detalhe.saida_escala

            # Calcular carga horária com base na diferença entre saída e entrada
            if detalhe.entrada_escala and detalhe.saida_escala:
                from datetime import datetime as dt_cls
                entrada_dt = dt_cls.combine(dt_cls.today(), detalhe.entrada_escala)
                saida_dt = dt_cls.combine(dt_cls.today(), detalhe.saida_escala)
                diferenca = saida_dt - entrada_dt
                total_horas = int(diferenca.total_seconds() // 3600)
                total_minutos = int((diferenca.total_seconds() % 3600) // 60)
                funcionario.carga_horaria = f"{total_horas:02d}:{total_minutos:02d}"
            else:
                funcionario.carga_horaria = None

            funcionarios_atualizados += 1

        db.session.commit()

        return jsonify({
            "msg": "Dimensionamento aplicado com sucesso!",
            "id_dimensionamento": dim_id,
            "dimensionamentos_desativados": len(dimensionamentos_ativos),
            "funcionarios_atualizados": funcionarios_atualizados,
            "funcionarios_nao_encontrados": funcionarios_nao_encontrados
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro ao aplicar dimensionamento: {str(e)}"}), 500


@dimensionamento_bp.route('/relatorio-aderencia-smart', methods=['GET'])
def relatorio_aderencia_smart():
    """
    Relatório Inteligente de Aderência (NR17).
    Considera: aplicado do mês, trocas temporárias do dia e eventos reais da timeline.
    """
    try:
        data_ref_str = request.args.get('data')
        if not data_ref_str:
            return jsonify({"erro": "Parâmetro 'data' (AAAA-MM-DD) é obrigatório."}), 400
        
        try:
            data_ref = datetime.strptime(data_ref_str, '%Y-%m-%d').date()
        except ValueError:
            return jsonify({"erro": "Formato de data inválido."}), 400

        vq_filtro = request.args.get('vq', 'Todas')
        sup_filtro = request.args.get('supervisor', 'Todos')

        # 1. Busca Dimensionamentos Aplicados para o mês/ano da data_ref
        meses_pt = {
            1: "Janeiro", 2: "Fevereiro", 3: "Março", 4: "Abril", 5: "Maio", 6: "Junho",
            7: "Julho", 8: "Agosto", 9: "Setembro", 10: "Outubro", 11: "Novembro", 12: "Dezembro"
        }
        mes_ref = meses_pt[data_ref.month]
        ano_ref = str(data_ref.year)

        query_detalhes = DimensionamentoPausasDetalhes.query.join(DimensionamentoPausas).filter(
            DimensionamentoPausas.mes_referencia == mes_ref,
            DimensionamentoPausas.ano_referencia == ano_ref,
            DimensionamentoPausas.aplicado == True
        )

        if vq_filtro != 'Todas':
            query_detalhes = query_detalhes.filter(DimensionamentoPausasDetalhes.vq == vq_filtro)
        
        detalhes_base = query_detalhes.all()

        # 2. Busca Trocas Temporárias para a data (Agendadas ou Ativas)
        trocas_temp = TrocaPausasTemporaria.query.filter(
            TrocaPausasTemporaria.data_troca == data_ref,
            TrocaPausasTemporaria.status.in_(['Agendado', 'Ativa'])
        ).all()
        
        # Mapa para busca rápida (matricula -> objeto da troca)
        mapa_trocas_obj = {}
        for t in trocas_temp:
            mapa_trocas_obj[t.matricula_solicitante] = t
            mapa_trocas_obj[t.matricula_cedente] = t

        # 3. Busca Timeline para a data
        dt_ini = datetime.combine(data_ref, datetime.min.time())
        dt_fim = dt_ini + timedelta(days=1)
        
        eventos_timeline = HistoricoEstadosTimeline.query.filter(
            HistoricoEstadosTimeline.inicio_estado >= dt_ini,
            HistoricoEstadosTimeline.inicio_estado < dt_fim
        ).all()

        # Agrupa timeline por matrícula
        timeline_por_agent = {}
        for ev in eventos_timeline:
            if ev.matricula not in timeline_por_agent:
                timeline_por_agent[ev.matricula] = []
            timeline_por_agent[ev.matricula].append(ev)

        # 4. Helpers de Processamento
        def format_t(t): return t.strftime('%H:%M') if t else "--:--"
        
        def encontrar_hora_pausa(registros, keywords):
            if not registros: return "--:--"
            # Ordena por inicio_estado para pegar a primeira ocorrência
            registros_sorted = sorted(registros, key=lambda x: x.inicio_estado)
            for r in registros_sorted:
                detalhe = (r.status_detalhado or "").upper()
                if any(k.upper() in detalhe for k in keywords):
                    return r.inicio_estado.strftime('%H:%M')
            return "--:--"

        def verificar_aderencia(prog_t, real_t, data_r):
            if not prog_t or prog_t == "--:--" or prog_t == "00:00":
                return {"ok": True, "texto": "-", "css": "ignorar", "ignorar": True}
            
            if not real_t or real_t == "--:--":
                h_p, m_p = map(int, prog_t.split(':'))
                dt_prog = datetime.combine(data_r, datetime.min.time()).replace(hour=h_p, minute=m_p)
                agora = datetime.now()
                if dt_prog > agora: return {"ok": True, "texto": "Aguardando", "css": "aguardando", "ignorar": True}
                if agora > (dt_prog + timedelta(minutes=30)): return {"ok": False, "texto": "Ausente", "css": "erro", "ignorar": False}
                return {"ok": False, "texto": "Pendente", "css": "pendente", "ignorar": False}

            h_p, m_p = map(int, prog_t.split(':'))
            h_r, m_r = map(int, real_t.split(':'))
            min_prog = h_p * 60 + m_p
            min_real = h_r * 60 + m_r
            diff = min_real - min_prog
            
            if -5 <= diff <= 10:
                return {"ok": True, "texto": "Aderente", "css": "sucesso", "ignorar": False}
            return {"ok": False, "texto": "Fora", "css": "erro", "ignorar": False}

        # 5. Processamento Final
        resultado = []
        mapa_detalhes = {d.matricula: d for d in detalhes_base}

        for d in detalhes_base:
            if d.colaborador == "VAGA A CONTRATAR": continue
            if sup_filtro != 'Todos' and d.supervisor != sup_filtro: continue

            p1_prog = format_t(d.pausa_1)
            lanche_prog = format_t(d.lanche)
            p2_prog = format_t(d.pausa_2)

            troca_obj = mapa_trocas_obj.get(d.matricula)
            teve_troca = False
            
            if troca_obj:
                teve_troca = True
                # Se o atual for o solicitante, ele assume as pausas ORIGINAIS do cedente
                if d.matricula == troca_obj.matricula_solicitante:
                    p1_prog = format_t(troca_obj.p1_orig_cedente)
                    lanche_prog = format_t(troca_obj.lanche_orig_cedente)
                    p2_prog = format_t(troca_obj.p2_orig_cedente)
                else:
                    # Se o atual for o cedente, ele assume as pausas ORIGINAIS do solicitante
                    p1_prog = format_t(troca_obj.p1_orig_solic)
                    lanche_prog = format_t(troca_obj.lanche_orig_solic)
                    p2_prog = format_t(troca_obj.p2_orig_solic)

            timeline_agente = timeline_por_agent.get(d.matricula, [])
            p1_real = encontrar_hora_pausa(timeline_agente, ["1 NR17", "PAUSA 1"])
            lanche_real = encontrar_hora_pausa(timeline_agente, ["2 NR17", "LANCHE", "PAUSA 2"])
            p2_real = encontrar_hora_pausa(timeline_agente, ["3 NR17", "PAUSA 3"])

            st1 = verificar_aderencia(p1_prog, p1_real, data_ref)
            st2 = verificar_aderencia(lanche_prog, lanche_real, data_ref)
            st3 = verificar_aderencia(p2_prog, p2_real, data_ref)

            # CALCULO STATUS E TURNO
            turno = "Manha"
            if d.entrada_escala and d.entrada_escala.hour >= 12:
                turno = "Tarde"
            
            # Identifica Status (simplificado)
            primeiro_login = "--:--"
            timeline_agente_sorted = sorted(timeline_agente, key=lambda x: x.inicio_estado)
            for ev in timeline_agente_sorted:
                if ev.status_geral in ["LOGADO", "BUSY", "TALKING"]:
                    primeiro_login = ev.inicio_estado.strftime('%H:%M')
                    break
            
            status_op = "PRESENTE"
            if primeiro_login == "--:--":
                h_e = d.entrada_escala.hour if d.entrada_escala else 0
                m_e = d.entrada_escala.minute if d.entrada_escala else 0
                dt_escala = datetime.combine(data_ref, datetime.min.time()).replace(hour=h_e, minute=m_e)
                agora = datetime.now()
                if data_ref == agora.today().date():
                    if agora < (dt_escala + timedelta(minutes=30)):
                        status_op = "AGUARDANDO"
                    else:
                        status_op = "FALTA"
                elif data_ref > agora.today().date():
                    status_op = "AGUARDANDO"
                else:
                    status_op = "FALTA"

            # CALCULO PERC
            pontos, divisor = 0, 0
            for st in [st1, st2, st3]:
                if not st["ignorar"]:
                    divisor += 1
                    if st["ok"]: pontos += 1
            
            perc = round((pontos / divisor) * 100) if divisor > 0 else 100
            
            resultado.append({
                "matricula": d.matricula,
                "colaborador": d.colaborador,
                "supervisor": d.supervisor,
                "coordenador": d.coordenador,
                "vq": d.vq,
                "data": data_ref_str,
                "turnoCalculado": turno,
                "statusOp": {
                    "codigo": status_op,
                    "deveCalcular": status_op != "AGUARDANDO",
                    "primeiroLogin": primeiro_login
                },
                "teve_troca_temporaria": teve_troca,
                "pausas": {
                    "p1_prog": p1_prog, "p1_real": p1_real, "st1": st1,
                    "lanche_prog": lanche_prog, "lanche_real": lanche_real, "st2": st2,
                    "p2_prog": p2_prog, "p2_real": p2_real, "st3": st3,
                    "perc": perc
                }
            })

        return jsonify(resultado), 200

    except Exception as e:
        return jsonify({"erro": str(e)}), 500


@dimensionamento_bp.route('/listar-trocas-temporarias', methods=['GET'])
def listar_trocas_temporarias():
    """
    Lista todas as trocas temporárias realizadas.
    Permite filtrar por data e status de reversão.
    """
    try:
        data_inicio = request.args.get('data_inicio')
        data_fim = request.args.get('data_fim')
        revertido = request.args.get('revertido')

        query = TrocaPausasTemporaria.query

        if data_inicio:
            query = query.filter(TrocaPausasTemporaria.data_troca >= data_inicio)
        if data_fim:
            query = query.filter(TrocaPausasTemporaria.data_troca <= data_fim)
        if revertido is not None:
            is_revertido = revertido.lower() == 'true'
            query = query.filter(TrocaPausasTemporaria.revertido == is_revertido)

        # Ordenar pelas mais recentes
        trocas = query.order_by(TrocaPausasTemporaria.criado_em.desc()).all()

        # Pré-carrega todos os funcionários envolvidos em UMA única query (evita N+1)
        todas_mats = set()
        for t in trocas:
            todas_mats.add(t.matricula_solicitante)
            todas_mats.add(t.matricula_cedente)

        mapa_funcs = {}
        if todas_mats:
            mapa_funcs = {
                f.matricula: f.nome_completo
                for f in db.session.query(Funcionarios.matricula, Funcionarios.nome_completo)
                    .filter(Funcionarios.matricula.in_(todas_mats))
                    .all()
            }

        resultado = []
        for t in trocas:
            dados = t.to_dict()
            dados['nome_solicitante'] = mapa_funcs.get(t.matricula_solicitante, "N/D")
            dados['nome_cedente']     = mapa_funcs.get(t.matricula_cedente, "N/D")
            resultado.append(dados)

        return jsonify(resultado), 200

    except Exception as e:
        return jsonify({"erro": f"Erro ao listar trocas temporárias: {str(e)}"}), 500


@dimensionamento_bp.route('/cancelar-troca-temporaria/<int:id_troca>', methods=['POST'])
def cancelar_troca_temporaria(id_troca):
    """
    Cancela uma troca temporária e reverte imediatamente os horários dos funcionários.
    """
    try:
        troca = TrocaPausasTemporaria.query.get(id_troca)
        if not troca:
            return jsonify({"erro": "Troca não encontrada."}), 404

        if troca.status == 'Cancelada':
            return jsonify({"erro": "Esta troca já foi cancelada."}), 400
        
        if troca.revertido:
            # Se já foi revertida pelo script de background, não faz sentido cancelar
            return jsonify({"erro": "Esta troca já foi revertida automaticamente pelo sistema."}), 400

        # Identifica os funcionários
        func_1 = Funcionarios.query.filter_by(matricula=troca.matricula_solicitante).first()
        func_2 = Funcionarios.query.filter_by(matricula=troca.matricula_cedente).first()

        if not func_1 or not func_2:
             return jsonify({"erro": "Um ou mais funcionários envolvidos não foram encontrados no cadastro."}), 404

        msg = "Troca cancelada com sucesso!"

        if troca.aplicado:
            # REVERSÃO IMEDIATA APENAS SE JÁ FOI APLICADO
            from datetime import datetime as dt_cls
            def calcular_carga_horaria(entrada, saida):
                if entrada and saida:
                    entrada_dt = dt_cls.combine(dt_cls.today(), entrada)
                    saida_dt = dt_cls.combine(dt_cls.today(), saida)
                    if saida_dt < entrada_dt:
                        from datetime import timedelta
                        saida_dt += timedelta(days=1)
                    diferenca = saida_dt - entrada_dt
                    total_horas = int(diferenca.total_seconds() // 3600)
                    total_minutos = int((diferenca.total_seconds() % 3600) // 60)
                    return f"{total_horas:02d}:{total_minutos:02d}"
                return None

            func_1.horario_entrada = troca.entrada_orig_solic
            func_1.horario_saida = troca.saida_orig_solic
            func_1.carga_horaria = calcular_carga_horaria(func_1.horario_entrada, func_1.horario_saida)

            func_2.horario_entrada = troca.entrada_orig_cedente
            func_2.horario_saida = troca.saida_orig_cedente
            func_2.carga_horaria = calcular_carga_horaria(func_2.horario_entrada, func_2.horario_saida)
            
            msg = "Troca cancelada e horários revertidos com sucesso!"
        else:
            msg = "Agendamento de troca cancelado com sucesso!"

        # Atualiza Status
        troca.status = 'Cancelada'
        troca.revertido = True # Impede que o background aplique ou reverta

        db.session.commit()

        return jsonify({"msg": msg}), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro ao cancelar troca: {str(e)}"}), 500
