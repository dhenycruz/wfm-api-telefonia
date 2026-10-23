from flask import Blueprint, jsonify, request
from database.models import OcorrenciasOperacionais
from sqlalchemy import desc

ocorrencias_bp = Blueprint('ocorrencias_bp', __name__)

@ocorrencias_bp.route('/ocorrencias-operacionais', methods=['GET'])
def get_ocorrencias_operacionais():
    """
    Retorna todas as ocorrências operacionais.
    ---
    tags:
      - Ocorrências Operacionais
    responses:
      200:
        description: Lista de ocorrências operacionais
      500:
        description: Erro interno
    """
    try:
        page = request.args.get('page', 1, type=int)
        per_page = request.args.get('per_page', 20, type=int)
        all_data = request.args.get('all', 'false').lower() == 'true'

        query = OcorrenciasOperacionais.query.order_by(desc(OcorrenciasOperacionais.created_at))

        if all_data:
            ocorrencias = query.all()
            return jsonify([o.to_dict() for o in ocorrencias]), 200

        pagination = query.paginate(page=page, per_page=per_page, error_out=False)

        return jsonify({
            "total": pagination.total,
            "pages": pagination.pages,
            "current_page": page,
            "per_page": per_page,
            "data": [o.to_dict() for o in pagination.items]
        }), 200
    except Exception as e:
        return jsonify({"error": str(e)}), 500
