import os
from pathlib import Path
from urllib.parse import quote_plus
from dotenv import load_dotenv

# Carrega prioritariamente o .env.wfm da raiz do projeto ou diretório atual
root_dir = Path(__file__).resolve().parent.parent
env_wfm = root_dir / ".env.wfm"
env_local_wfm = Path(__file__).resolve().parent / ".env.wfm"
env_local = Path(__file__).resolve().parent / ".env"
env_root = root_dir / ".env"

if env_local_wfm.exists():
    load_dotenv(dotenv_path=env_local_wfm, override=False)
if env_wfm.exists():
    load_dotenv(dotenv_path=env_wfm, override=False)
if env_local.exists():
    load_dotenv(dotenv_path=env_local, override=False)
if env_root.exists():
    load_dotenv(dotenv_path=env_root, override=False)


class Config:
    # Provedor e Protocolo (suporte a TiDB Cloud MySQL e PostgreSQL)
    protocol = os.getenv('WFM_DB_PROTOCOL', 'mysql').lower()
    
    # Credenciais limpas (com fallback para legadas)
    user = os.getenv('WFM_DB_USER') or os.getenv('DB_USER', 'root')
    raw_password = os.getenv('WFM_DB_PASSWORD') or os.getenv('DB_PASSWORD', '')
    password = quote_plus(raw_password)
    host = os.getenv('WFM_DB_HOST') or os.getenv('DB_HOST', 'localhost')
    
    default_port = '4000' if protocol == 'mysql' else '5432'
    port = os.getenv('WFM_DB_PORT') or os.getenv('DB_PORT', default_port)
    db_name = os.getenv('WFM_DB_NAME') or os.getenv('DB_NAME', 'test')

    tls_verify = os.getenv('WFM_DB_TLS_VERIFY', 'true').lower() in ('1', 'true', 'yes')

    # Monta a URL de forma segura e adaptativa ao dialeto
    engine_opts = {
        "pool_size": 10,
        "max_overflow": 20,
        "pool_timeout": 30,
        "pool_recycle": 1800,
        "pool_pre_ping": True,
    }

    if protocol in ('mysql', 'tidb', 'tidb-mysql'):
        SQLALCHEMY_DATABASE_URI = f"mysql+pymysql://{user}:{password}@{host}:{port}/{db_name}?charset=utf8mb4"
        if tls_verify:
            engine_opts["connect_args"] = {"ssl": {"ssl_mode": "REQUIRED"}}
    else:
        ssl_param = "?sslmode=require" if tls_verify else ""
        SQLALCHEMY_DATABASE_URI = f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{db_name}{ssl_param}"

    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = engine_opts

    # Redis opcional para SocketIO (se não houver Redis local, não bloqueia o servidor)
    REDIS_URL = os.getenv('WFM_REDIS_URL') or os.getenv('REDIS_URL', '')
    if REDIS_URL in ('', 'none', 'false', '0'):
        REDIS_URL = None

    # Sessões do painel
    SESSION_INACTIVITY_MINUTES = int(os.getenv('SESSION_INACTIVITY_MINUTES', '30'))
    SESSION_TOKEN_BYTES = int(os.getenv('SESSION_TOKEN_BYTES', '48'))
    SESSION_CAPTURE_IP = os.getenv('SESSION_CAPTURE_IP', 'false').lower() in ('1', 'true', 'yes')
    
    # Autenticação
    AUTH_ENABLED = os.getenv('WFM_AUTH_ENABLED', 'true').lower() in ('1', 'true', 'yes')
