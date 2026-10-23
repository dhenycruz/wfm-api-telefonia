"""
Script de Inicialização e Verificação do Banco de Dados para o WFM API.
Cria todas as tabelas necessárias de forma idempotente e garante um usuário admin padrão.
"""

import sys
import os

from werkzeug.security import generate_password_hash
from config import Config
from database.connection import db
from database.models import Usuarios
from app import app

def init_database():
    print("=" * 60)
    print("  INICIALIZANDO BANCO DE DADOS WFM API")
    print("=" * 60)
    
    print(f"[*] Protocolo: {Config.protocol}")
    print(f"[*] Host:      {Config.host}")
    print(f"[*] Porta:     {Config.port}")
    print(f"[*] Usuário:   {Config.user}")
    print(f"[*] Banco:     {Config.db_name}")
    print(f"[*] TLS/SSL:   {Config.tls_verify}")
    print("-" * 60)

    if Config.host in ('localhost', '127.0.0.1') and os.path.exists('/.dockerenv'):
        print("[!] ATENÇÃO: Você está executando dentro do Docker e o host está como 'localhost'.")
        print("    Dentro do Docker, 'localhost' aponta para o próprio container.")
        print("    - Para TiDB Cloud: defina WFM_DB_HOST com o endereço do gateway TiDB.")
        print("    - Para MySQL no host Ubuntu: defina WFM_DB_HOST=host.docker.internal ou 172.17.0.1")
        print("-" * 60)

    with app.app_context():
        try:
            print("[*] Conectando e criando tabelas no banco de dados...")
            db.create_all()
            print("[✓] Tabelas criadas / verificadas com sucesso.")
        except Exception as e:
            print(f"[!] Erro ao criar tabelas: {e}")
            return False

        try:
            dev_user = Usuarios.query.filter_by(login='dev').first()
            if not dev_user:
                print("[*] Criando usuário de demonstração padrão (login: dev)...")
                new_user = Usuarios(
                    nome="Desenvolvedor Admin",
                    login="dev",
                    senha=generate_password_hash("dev123"),
                    perfil="Administrador",
                    matricula="DEV001",
                    ativo=1
                )
                db.session.add(new_user)
                db.session.commit()
                print("[✓] Usuário 'dev' criado com sucesso! (senha: dev123)")
            else:
                print(f"[✓] Usuário 'dev' já existe no banco (id: {dev_user.id}).")
        except Exception as e:
            db.session.rollback()
            print(f"[!] Erro ao verificar/criar usuário padrão: {e}")
            return False

    print("=" * 60)
    print("  BANCO DE DADOS PRONTO PARA OPERAÇÃO!")
    print("=" * 60)
    return True

if __name__ == "__main__":
    success = init_database()
    sys.exit(0 if success else 1)
