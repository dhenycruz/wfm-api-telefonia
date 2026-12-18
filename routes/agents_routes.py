from flask import Blueprint, jsonify
from config import Config
from services.service import Service
from services.telephony_service import get_live_agents_payload
from utils.function_operador_equipe import carregar_e_mesclar_dados
from utils.function_operadores_equipe_teste import carregar_e_mesclar_dados_teste
from utils.cache import simple_cache

# Cria um Blueprint para as rotas relacionadas a filas
agents_bp = Blueprint('agents_bp', __name__)

# Openchannel MDS
@agents_bp.route('/agents-openchannel-libras-mds', methods=['GET'])
def obter_agents_openchannel_libras_mds():
    """
    Retorna os agentes de OpenChannel Libras MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/openchannel/agents_libras_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-openchannel-telegram-mds', methods=['GET'])
def obter_agents_openchannel_telegram_nds_mds():
    """
    Retorna os agentes de OpenChannel Telegram MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/openchannel/agents_telegram_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents_openchannel_telegram_ouvidoria_mds', methods=['GET'])
def obter_agents_openchannel_telegram_ouvidoria_mds():
    """
    Retorna os agentes de OpenChannel Telegram Ouvidoria MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/openchannel/agents_telegram_ouvidoria_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-openchannel-whatsapp-ouvidoria-mds', methods=['GET'])
def obter_agents_openchannel_whatsapp_ouvidoria_mds():
    """
    Retorna os agentes de OpenChannel WhatsApp Ouvidoria MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/openchannel/agents_whatsapp_ouvidoria_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-openchannel-whatsapp-mds', methods=['GET'])
def obter_agents_openchannel_whatsapp_mds():
    """
    Retorna os agentes de OpenChannel WhatsApp MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/openchannel/agents_whatsapp_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-openchannel-whatsapp-mds-helpdesk', methods=['GET'])
def obter_agents_openchannel_whatsapp_mds_helpdesk():
    """
    Retorna os agentes de OpenChannel WhatsApp Helpdesk MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/openchannel/agents_whatsapp_mds_helpdesk.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-openchannel-telegram-mds-helpdesk', methods=['GET'])
def obter_agents_openchannel_telegram_mds_helpdesk():
    """
    Retorna os agentes de OpenChannel Telegram Helpdesk MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/openchannel/agents_telegram_mds_helpdesk.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

#CHAT MDS
@agents_bp.route('/agents-chat-gestor-mds', methods=['GET'])
def obter_agents_chat_gestor_mds():
    """
    Retorna os agentes de Chat Gestor MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/chat/agents_gestor_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-chat-helpdesk-mds', methods=['GET'])
def obter_agents_chat_helpdesk_mds():
    """
    Retorna os agentes de Chat Helpdesk MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/chat/agents_helpdesk_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-chat-ouvidoria-mds', methods=['GET'])
def obter_agents_chat_ouvidoria_mds_mds():
    """
    Retorna os agentes de Chat Ouvidoria MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/chat/agents_ouviidoria_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

#telefonia MDS

@agents_bp.route('/agents-telefonia-generalista-mds', methods=['GET'])
def obter_agents_telefonia_generalista_mds():
    """
    Retorna os agentes de Telefonia Generalista MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/telefonia/agents_telefonia_generalista_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-telefonia-helpdesk-mds', methods=['GET'])
def obter_agents_telefonia_helpdesk_mds():
    """
    Retorna os agentes de Telefonia Helpdesk MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/telefonia/agents_telefonia_helpdesk_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/agents-telefonia-especialista-mds', methods=['GET'])
def obter_agents_telefonia_especialista_mds():
    """
    Retorna os agentes de Telefonia Especialista MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/telefonia/agents_telefonia_especialista_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)

@agents_bp.route('/colaboradores_detalhes', methods=['GET'])
def get_usuarios_por_supervisor():
    """
    Retorna os dados de usuários agrupados por supervisor (Produção).
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados agrupados com sucesso
      500:
        description: Falha ao processar arquivos
    """
    dados_agrupados = carregar_e_mesclar_dados()
    
    if dados_agrupados is None:
        return jsonify({"erro": "Falha ao processar os arquivos de dados. Verifique os logs do servidor."}), 500
    
    return jsonify(dados_agrupados)

@agents_bp.route('/colaboradores_detalhes_teste', methods=['GET'])
def get_usuarios_por_supervisor_teste():
    """
    Retorna os dados de usuários agrupados por supervisor (Teste).
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados agrupados com sucesso
      500:
        description: Falha ao processar arquivos
    """
    if Config.TELEPHONY_PROVIDER == 'asterisk':
        return jsonify(get_live_agents_payload()), 200

    cached = simple_cache.get('colaboradores_detalhes_teste')
    if cached is not None:
        return jsonify(cached)

    dados_agrupados = carregar_e_mesclar_dados_teste()
    
    if dados_agrupados is None:
        return jsonify({"erro": "Falha ao processar os arquivos de dados. Verifique os logs do servidor."}), 500
    
    simple_cache.set('colaboradores_detalhes_teste', dados_agrupados, 2)
    return jsonify(dados_agrupados)

@agents_bp.route('/agents-geral-mds', methods=['GET'])
def obter_agents_geral_mds():
    """
    Retorna os dados gerais de agentes MDS.
    ---
    tags:
      - Agentes
    responses:
      200:
        description: Dados dos agentes
      404:
        description: Dados não encontrados
    """
    dados, erro = Service.obter_dados_por_arquivo("agents/mds/agents_geral_mds.json")
    if erro:
        return jsonify({"erro": erro}), 404
    return jsonify(dados)