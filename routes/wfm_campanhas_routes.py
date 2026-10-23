from flask import Blueprint, request, jsonify
from database.connection import db
from database.models import WfmCampanhas
from sqlalchemy.exc import SQLAlchemyError
from datetime import datetime

wfm_campanhas_bp = Blueprint("wfm_campanhas_bp", __name__)

def filtrar_dados_model(model_class, dados):
    colunas_validas = {c.name for c in model_class.__table__.columns}
    return {k: v for k, v in dados.items() if k in colunas_validas}

@wfm_campanhas_bp.route('/wfm-campanhas', methods=['GET'])
def listar_campanhas():
    """
    Lista todas as campanhas ativas.
    ---
    tags:
      - WFM Campanhas
    responses:
      200:
        description: Lista de campanhas
      500:
        description: Erro interno
    """
    try:
        # Por padrão, lista apenas as ativas
        ativo_filtro = request.args.get('ativo', 'true').lower() == 'true'
        campanhas = WfmCampanhas.query.filter_by(ativo=ativo_filtro).order_by(WfmCampanhas.criado_em.desc()).all()
        return jsonify([c.to_dict() for c in campanhas]), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

@wfm_campanhas_bp.route('/wfm-campanhas/<int:id>', methods=['GET'])
def buscar_campanha(id):
    """
    Busca uma campanha específica pelo ID.
    ---
    tags:
      - WFM Campanhas
    parameters:
      - in: path
        name: id
        type: integer
        required: true
    responses:
      200:
        description: Dados da campanha
      404:
        description: Campanha não encontrada
      500:
        description: Erro interno
    """
    try:
        campanha = WfmCampanhas.query.get(id)
        if not campanha:
            return jsonify({"erro": "Campanha não encontrada"}), 404
        return jsonify(campanha.to_dict()), 200
    except Exception as e:
        return jsonify({"erro": str(e)}), 500

@wfm_campanhas_bp.route('/wfm-campanhas', methods=['POST'])
def criar_campanha():
    """
    Cria uma nova campanha.
    ---
    tags:
      - WFM Campanhas
    parameters:
      - in: body
        name: body
        schema:
          type: object
          required:
            - nome
            - data_inicio
            - data_fim
            - tipo_premio
            - data_premio
            - criado_por
    responses:
      201:
        description: Criada com sucesso
      400:
        description: Erro na requisição
      500:
        description: Erro interno
    """
    dados = request.json
    try:
        dados_limpos = filtrar_dados_model(WfmCampanhas, dados)
        nova_campanha = WfmCampanhas(**dados_limpos)
        
        db.session.add(nova_campanha)
        db.session.commit()
        
        return jsonify({"mensagem": "Campanha criada com sucesso!", "id": nova_campanha.id}), 201
    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro no banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

@wfm_campanhas_bp.route('/wfm-campanhas/<int:id>', methods=['PUT'])
def atualizar_campanha(id):
    """
    Atualiza uma campanha existente.
    ---
    tags:
      - WFM Campanhas
    parameters:
      - in: path
        name: id
        type: integer
        required: true
    responses:
      200:
        description: Atualizada com sucesso
      404:
        description: Não encontrada
      500:
        description: Erro interno
    """
    dados = request.json
    try:
        campanha = WfmCampanhas.query.get(id)
        if not campanha:
            return jsonify({"erro": "Campanha não encontrada"}), 404
            
        dados_limpos = filtrar_dados_model(WfmCampanhas, dados)
        
        # Campos que não devem ser alterados via PUT (auditoria original)
        ignorar = ['id', 'criado_em', 'criado_por']
        
        for campo, valor in dados_limpos.items():
            if campo not in ignorar:
                setattr(campanha, campo, valor)
                
        db.session.commit()
        return jsonify({"mensagem": "Campanha atualizada com sucesso!"}), 200
    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro no banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500

@wfm_campanhas_bp.route('/wfm-campanhas/<int:id>', methods=['DELETE'])
def deletar_campanha(id):
    """
    Deleta (desativa) uma campanha.
    ---
    tags:
      - WFM Campanhas
    parameters:
      - in: path
        name: id
        type: integer
        required: true
    responses:
      200:
        description: Desativada com sucesso
      404:
        description: Não encontrada
      500:
        description: Erro interno
    """
    try:
        campanha = WfmCampanhas.query.get(id)
        if not campanha:
            return jsonify({"erro": "Campanha não encontrada"}), 404
            
        # Soft delete
        campanha.ativo = False
        db.session.commit()
        
        return jsonify({"mensagem": "Campanha desativada com sucesso!"}), 200
    except SQLAlchemyError as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro no banco de dados: {str(e)}"}), 500
    except Exception as e:
        db.session.rollback()
        return jsonify({"erro": f"Erro interno: {str(e)}"}), 500
