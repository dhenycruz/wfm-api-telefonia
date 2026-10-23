from app import app
from database.connection import db
from database.models import FuncionariosFerias

def debug_ferias():
    with app.app_context():
        ferias = FuncionariosFerias.query.filter_by(matricula='7584').all()
        for f in ferias:
            print(f"ID: {f.id} | Inicio: {f.inicio_ferias} | Fim: {f.fim_ferias} | Total Dias: {f.total_dias} | Dias Abono: {f.dias_abono} | Periodo: {f.periodo}")

if __name__ == '__main__':
    debug_ferias()
