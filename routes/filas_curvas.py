# filas_curvas.py (Arquivo de Rotas Atualizado)

from flask import Blueprint, jsonify
from services.service import Service
from services.telephony_service import get_intraday_curve
import os
from database.models import (
    RealtimeCurvaGeneralista,
    RealtimeCurvaAtivo,
    RealtimeCurvaComunidadesTerapeuticas,
    RealtimeCurvaEsporte,
    RealtimeCurvaHelpDesk,
    RealtimeCurvaEspecialistaMDS,
    RealtimeCurvaOuvidoria,
    RealtimeCurvaTeste,
)
from sqlalchemy import desc

fila_curva_bp = Blueprint('fila_curvas_bp', __name__)

FILAS_MAP = {
    'generalista': RealtimeCurvaGeneralista,
    'atendimento-n1': RealtimeCurvaGeneralista,
    'todas': RealtimeCurvaGeneralista,
    'todas-as-filas': RealtimeCurvaGeneralista,
    'ativo-mds': RealtimeCurvaAtivo,
    'ativo_mds': RealtimeCurvaAtivo,
    'comunidades_terapeuticas': RealtimeCurvaComunidadesTerapeuticas,
    'comunidades-terapeuticas': RealtimeCurvaComunidadesTerapeuticas,
    'libras': RealtimeCurvaComunidadesTerapeuticas,
    'esporte': RealtimeCurvaEsporte,
    'mesp': RealtimeCurvaEsporte,
    'help-desk': RealtimeCurvaHelpDesk,
    'help_desk': RealtimeCurvaHelpDesk,
    'mds-especialista': RealtimeCurvaEspecialistaMDS,
    'mds_especialista': RealtimeCurvaEspecialistaMDS,
    'especialista': RealtimeCurvaEspecialistaMDS,
    'ouvidoria': RealtimeCurvaOuvidoria,
    'teste': RealtimeCurvaTeste,
    'pa-digital': RealtimeCurvaTeste,
    'pa_digital': RealtimeCurvaTeste,
}

@fila_curva_bp.route('/curva-historica/<string:nome_da_fila>', methods=['GET'])
def obter_curva_historica(nome_da_fila):
    safe_name = nome_da_fila.lower().replace('-', '_')
    file_path = f"fila/mds/realtime_curvas/{safe_name}_realtime_curva.csv"
    dados, erro = Service.obter_dados_csv_historico(file_path)
    if erro:
        return jsonify({"erro": erro, "detalhes": f"Não foi possível encontrar ou ler o histórico da fila '{nome_da_fila}'."}), 404
    return jsonify(dados)

@fila_curva_bp.route('/curva-historica-openchannel/<string:nome_da_fila>', methods=['GET'])
def obter_curva_historica_openchannel(nome_da_fila):
    safe_name = nome_da_fila.lower().replace('-', '_')
    file_path = f"fila/mds/openchannel_curvas/{safe_name}_realtime_curva.csv"
    dados, erro = Service.obter_dados_csv_historico(file_path)
    if erro:
        return jsonify({
            "erro": erro,
            "detalhes": f"Histórico OpenChannel não encontrado para a fila '{nome_da_fila}'."
        }), 404
    return jsonify(dados)

@fila_curva_bp.route('/telefonia/curvas/<string:nome_da_fila>', methods=['GET'])
@fila_curva_bp.route('/curva-historica-bd/<string:nome_da_fila>', methods=['GET'])
def obter_curva_historica_teste(nome_da_fila):
    try:
        dados_unificados = get_intraday_curve(nome_da_fila)
        if dados_unificados:
            return jsonify(dados_unificados), 200

        chave_fila = nome_da_fila.lower().strip()
        model_class = FILAS_MAP.get(chave_fila)
        if model_class:
            dados_db = model_class.query.order_by(
                desc(model_class.Data_Hora_Completa)
            ).all()
            return jsonify([dado.to_dict() for dado in dados_db]), 200

        return jsonify([]), 200
    except Exception as e:
        return jsonify({"erro": "Erro ao buscar dados", "detalhes": str(e)}), 500
