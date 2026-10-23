from flask import Blueprint, jsonify
from services.service import Service

# Cria um Blueprint para as rotas relacionadas a filas
agent_mesp_bp = Blueprint('agents_mesp_bp', __name__)

# Telefonia MESP
@agent_mesp_bp.route('/agents-telefonia-mesp', methods=['GET'])
def obter_agents_telefonia_mesp():
    """
    Retorna os agentes de Telefonia MESP.
    ---
    tags:
      - Agentes MESP
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mesp/telefonia/agents_telefonia_mesp.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agent_mesp_bp.route('/agents-telefonia-ouvidoria-mesp', methods=['GET'])
def obter_agents_telefonia_ouvidoria_mesp():
    """
    Retorna os agentes de Telefonia Ouvidoria MESP.
    ---
    tags:
      - Agentes MESP
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mesp/telefonia/agents_telefonia_ouvidoria_mesp.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agent_mesp_bp.route('/agents-telefonia-especialista-mesp', methods=['GET'])
def obter_agents_telefonia_especialista_mesp():
    """
    Retorna os agentes de Telefonia Especialista MESP.
    ---
    tags:
      - Agentes MESP
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mesp/telefonia/agents_telefonia_especialista_mesp.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

# Openchannel MESP

@agent_mesp_bp.route('/agents-openchannel-telegram-mesp', methods=['GET'])
def obter_agents_openchannel_telegram_mesp():
    """
    Retorna os agentes de OpenChannel Telegram MESP.
    ---
    tags:
      - Agentes MESP
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mesp/openchannel/agents_telegram_mesp.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agent_mesp_bp.route('/agents-openchannel-whatsapp-mesp', methods=['GET'])
def obter_agents_openchannel_whatsaap_mesp():
    """
    Retorna os agentes de OpenChannel WhatsApp MESP.
    ---
    tags:
      - Agentes MESP
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mesp/openchannel/agents_whatsapp_mesp.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)
