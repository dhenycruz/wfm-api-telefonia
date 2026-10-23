from flask import Blueprint, jsonify, request
from database.models import TicketsDisqueSocial121
from database.connection import db

tickets_bp = Blueprint('tickets', __name__)

@tickets_bp.route('/tickets-disquesocial-121', methods=['GET'])
def listar_tickets():
    """
    Exibe os dados da tabela tickets_disquesocial_121.
    """
    try:
        # Busca todos os tickets
        tickets = TicketsDisqueSocial121.query.order_by(TicketsDisqueSocial121.data_abertura.desc()).all()
        
        # Converte para lista de dicionários
        resultado = [t.to_dict() for t in tickets]
        
        return jsonify(resultado), 200

    except Exception as e:
        return jsonify({"erro": f"Erro ao listar tickets: {str(e)}"}), 500
