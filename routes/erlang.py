from flask import Blueprint, jsonify
import os
import json
from flask import request, jsonify
from database.models import ErlangSimulacoes, ErlangDetalhes, DimensionamentoPausas
from database.connection import db
from datetime import datetime
 
erlang_bp = Blueprint('erlang_bp', __name__)
 
# Define o caminho do arquivo de histórico
CAMINHO_HISTORICO_ERLANG = "data/erlang/historico_erlang.json"
 
@erlang_bp.route('/erlang-historico', methods=['GET', 'POST', 'DELETE'])
def gerenciar_historico_erlang():
    """
    Gerencia o histórico Erlang em arquivo JSON.
    ---
    tags:
      - Erlang
    parameters:
      - in: query
        name: id
        type: string
        description: ID para deletar (apenas DELETE)
      - in: body
        name: body
        description: Dados do estudo para salvar (apenas POST)
        schema:
          type: object
    responses:
      200:
        description: Sucesso (GET listagem, POST salvo, DELETE removido)
      201:
        description: Criado (POST)
      400:
        description: Erro na requisição
    """
    arquivo = CAMINHO_HISTORICO_ERLANG
    # GARANTE QUE A PASTA EXISTE
    os.makedirs(os.path.dirname(arquivo), exist_ok=True)
 
    # --- 1. CONSULTAR (GET) ---
    if request.method == 'GET':
        if not os.path.exists(arquivo):
            return jsonify([]) # Retorna lista vazia se não tiver arquivo
        try:
            with open(arquivo, 'r', encoding='utf-8') as f:
                dados = json.load(f)
            return jsonify(dados)
        except Exception as e:
            return jsonify([]) # Retorna vazio se der erro de leitura
 
    # --- 2. SALVAR (POST) ---
    if request.method == 'POST':
        novo_estudo = request.json
        historico = []
        if os.path.exists(arquivo):
            with open(arquivo, 'r', encoding='utf-8') as f:
                try:
                    historico = json.load(f)
                except: pass
        # Adiciona no topo
        historico.insert(0, novo_estudo)
        with open(arquivo, 'w', encoding='utf-8') as f:
            json.dump(historico, f, indent=4, ensure_ascii=False)
        return jsonify({"msg": "Salvo com sucesso"}), 200
 
    # --- 3. APAGAR (DELETE) ---
    if request.method == 'DELETE':
        # Espera receber o ID ou o Índice para apagar
        id_para_apagar = request.args.get('id')
        if not os.path.exists(arquivo):
            return jsonify({"msg": "Nada para apagar"}), 200
 
        with open(arquivo, 'r', encoding='utf-8') as f:
            historico = json.load(f)
 
        # Filtra removendo o item com o ID correspondente
        # (Assumindo que o ID é numérico, convertemos para garantir)
        novo_historico = [h for h in historico if str(h.get('id')) != str(id_para_apagar)]
        with open(arquivo, 'w', encoding='utf-8') as f:
            json.dump(novo_historico, f, indent=4, ensure_ascii=False)
 
        return jsonify({"msg": "Apagado"}), 200


@erlang_bp.route('/erlang-historico-teste', methods=['GET', 'POST', 'DELETE'])
def gerenciar_historico_erlang_teste():
    """
    Gerencia o histórico Erlang no Banco de Dados.
    ---
    tags:
      - Erlang
    parameters:
      - in: query
        name: id
        type: string
        description: ID da simulação para deletar (apenas DELETE)
      - in: body
        name: body
        description: Dados da simulação (apenas POST)
        schema:
          type: object
          properties:
            id:
              type: integer
            data_criacao:
              type: string
            vq:
              type: string
            canal:
              type: string
            parametros:
              type: object
              properties:
                ano_ref:
                  type: string
                mes_ref:
                  type: string
                simultaneidade:
                  type: integer
                endTime:
                  type: string
                startTime:
                  type: string
                intervalo:
                  type: integer
                shiftHours:
                  type: integer
                shrinkage:
                  type: number
                targetSLA:
                  type: number
                targetTime:
                  type: integer
                tma:
                  type: integer
                vq:
                  type: string
            totais:
              type: object
              properties:
                headcount_bruto:
                  type: integer
                headcount_liq:
                  type: integer
                media_sla:
                  type: number
                media_tme:
                  type: number
                volume_total:
                  type: integer
            detalhes:
              type: array
              items:
                type: object
                properties:
                  hora:
                    type: string
                  asa_previsto:
                    type: string
                  erlangs:
                    type: string
                  ocupacao:
                    type: string
                  sla_previsto:
                    type: string
                  staff_bruto:
                    type: integer
                  staff_liquido:
                    type: integer
                  volume:
                    type: integer
    responses:
      200:
        description: Sucesso
      201:
        description: Criado com sucesso
      400:
        description: ID ausente (DELETE)
      404:
        description: Não encontrado (DELETE)
      500:
        description: Erro interno
    """
    
    # --- 1. CONSULTAR (GET) ---
    if request.method == 'GET':
        try:
            page     = request.args.get('page', 1, type=int)
            per_page = request.args.get('per_page', 20, type=int)
            vq_filtro    = request.args.get('vq')
            canal_filtro = request.args.get('canal')

            query = ErlangSimulacoes.query
            if vq_filtro:
                query = query.filter(ErlangSimulacoes.vq == vq_filtro)
            if canal_filtro:
                query = query.filter(ErlangSimulacoes.canal == canal_filtro)

            query = query.order_by(ErlangSimulacoes.data_criacao.desc())

            all_data = request.args.get('all', 'false').lower() == 'true'
            if all_data:
                results = query.all()
                return jsonify([s.to_dict() for s in results]), 200

            pagination = query.paginate(page=page, per_page=per_page, error_out=False)

            # to_dict() agora carrega detalhes via lazy='select' só quando acessado
            return jsonify({
                "total": pagination.total,
                "pages": pagination.pages,
                "current_page": page,
                "per_page": per_page,
                "data": [s.to_dict() for s in pagination.items]
            }), 200
        except Exception as e:
            return jsonify({"erro": f"Erro ao buscar dados: {str(e)}"}), 500

    # --- 2. SALVAR (POST) ---
    if request.method == 'POST':
        dados = request.json
        
        try:
            # Extrai os sub-objetos para facilitar o mapeamento
            params = dados.get('parametros', {})
            totais = dados.get('totais', {})
            
            # Tenta converter a data de string para objeto datetime
            data_str = dados.get('data_criacao')
            data_obj = datetime.now() # Valor padrão caso falhe
            
            if data_str:
                try:
                    # Tenta formato brasileiro: "22/01/2026, 11:42:58"
                    data_obj = datetime.strptime(data_str, "%d/%m/%Y, %H:%M:%S")
                except ValueError:
                    try:
                        # Tenta formato ISO: "2026-01-08T18:20:03.159Z"
                        # Remove o Z se existir e corta milissegundos se necessário para simplificar
                        iso_str = data_str.replace('Z', '')
                        data_obj = datetime.fromisoformat(iso_str)
                    except ValueError:
                        pass # Mantém o datetime.now() se tudo falhar

            # Cria o objeto Pai (Simulação)
            nova_simulacao = ErlangSimulacoes(
                id=dados.get('id'),
                data_criacao=data_obj,
                vq=dados.get('vq'),
                canal=dados.get('canal'),
                # Mapeamento dos Parâmetros
                param_ano_ref=params.get('ano_ref'),
                param_mes_ref=params.get('mes_ref'),
                param_simultaneidade=params.get('simultaneidade'),
                param_end_time=params.get('endTime'),
                param_start_time=params.get('startTime'),
                param_intervalo=params.get('intervalo'),
                param_shift_hours=params.get('shiftHours'),
                param_shrinkage=params.get('shrinkage'),
                param_target_sla=params.get('targetSLA'),
                param_target_time=params.get('targetTime'),
                param_tma=params.get('tma'),
                param_vq=params.get('vq'),
                
                # Mapeamento dos Totais
                total_headcount_bruto=totais.get('headcount_bruto'),
                total_headcount_liq=totais.get('headcount_liq'),
                total_media_sla=totais.get('media_sla'),
                total_media_tme=totais.get('media_tme'),
                total_volume=totais.get('volume_total')
            )

            # Processa a lista de Detalhes
            detalhes_lista = dados.get('detalhes', [])
            for item in detalhes_lista:
                novo_detalhe = ErlangDetalhes(
                    hora=item.get('hora'),
                    asa_previsto=item.get('asa_previsto'),
                    erlangs=item.get('erlangs'),
                    ocupacao=item.get('ocupacao'),
                    sla_previsto=item.get('sla_previsto'),
                    staff_bruto=item.get('staff_bruto'),
                    staff_liquido=item.get('staff_liquido'),
                    volume=item.get('volume')
                )
                # Adiciona o detalhe à lista de detalhes da simulação pai
                nova_simulacao.detalhes.append(novo_detalhe)

            # Salva no banco (Commit salva pai e filhos devido ao relacionamento)
            db.session.add(nova_simulacao)
            db.session.commit()
            
            return jsonify({"msg": "Salvo com sucesso"}), 201

        except Exception as e:
            db.session.rollback() # Desfaz alterações em caso de erro
            print(f"Erro no POST: {e}") # Log para debug no terminal
            return jsonify({"erro": f"Erro ao salvar no banco: {str(e)}"}), 500

    # --- 3. APAGAR (DELETE) ---
    if request.method == 'DELETE':
        id_para_apagar = request.args.get('id')
        
        if not id_para_apagar:
            return jsonify({"msg": "ID não informado"}), 400

        try:
            # Busca o registro pelo ID
            simulacao = ErlangSimulacoes.query.get(id_para_apagar)
            
            if simulacao:
                # 1. Apagar DimensionamentoPausas vinculados (o que apaga os detalhes por cascata)
                dimensionamentos = DimensionamentoPausas.query.filter_by(id_erlang=id_para_apagar).all()
                for dim in dimensionamentos:
                    db.session.delete(dim)

                # 2. Apagar a Simulação Erlang (o que apaga os detalhes erlang por cascata)
                db.session.delete(simulacao)
                
                db.session.commit()
                return jsonify({"msg": "Apagado com sucesso (Cascata Completa)"}), 200
            else:
                return jsonify({"msg": "Registro não encontrado"}), 404
                
        except Exception as e:
            db.session.rollback()
            return jsonify({"erro": f"Erro ao apagar: {str(e)}"}), 500


@erlang_bp.route('/forecast_data', methods=['GET'])
def get_forecast_data():
    return jsonify({
        "status": "ok",
        "data": [],
        "message": "Forecast demonstrativo integrado"
    }), 200