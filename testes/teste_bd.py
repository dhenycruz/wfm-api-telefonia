from app import app, db
from sqlalchemy import text

with app.app_context():
    try:
        # Executa um comando simples no banco
        db.session.execute(text('SELECT 1'))
        print("✅ Conexão bem-sucedida! O banco respondeu corretamente.")
    except Exception as e:
        print(f"❌ Erro de conexão: {e}")