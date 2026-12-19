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
    # Servidor HTTP / Socket.IO
    API_HOST = os.getenv('WFM_API_HOST', '0.0.0.0')
    API_PORT = int(os.getenv('WFM_API_PORT', '5002'))
    INTERNAL_API_URL = (os.getenv('WFM_API_INTERNAL_URL') or f"http://127.0.0.1:{API_PORT}").rstrip('/')

    # Provedor e Protocolo (PostgreSQL padrão nesta stack; mantém compatibilidade com MySQL/TiDB)
    protocol = os.getenv('WFM_DB_PROTOCOL', 'postgresql').lower()

    # Credenciais limpas (com fallback para legadas)
    user = os.getenv('WFM_DB_USER') or os.getenv('DB_USER', 'wfm')
    raw_password = os.getenv('WFM_DB_PASSWORD') or os.getenv('DB_PASSWORD', 'wfm_dev_password')
    password = quote_plus(raw_password)
    host = os.getenv('WFM_DB_HOST') or os.getenv('DB_HOST', 'postgres')

    default_port = '4000' if protocol in ('mysql', 'tidb', 'tidb-mysql') else '5432'
    port = os.getenv('WFM_DB_PORT') or os.getenv('DB_PORT', default_port)
    db_name = os.getenv('WFM_DB_NAME') or os.getenv('DB_NAME', 'wfm_telefonia')

    _tls_env = os.getenv('WFM_DB_TLS_VERIFY')
    if _tls_env is None:
        tls_verify = host not in ('localhost', '127.0.0.1', 'postgres')
    else:
        tls_verify = _tls_env.lower() in ('1', 'true', 'yes')

    direct_db_url = os.getenv('WFM_DATABASE_URL') or os.getenv('DATABASE_URL', '')

    if direct_db_url:
        SQLALCHEMY_DATABASE_URI = direct_db_url
        if direct_db_url.startswith('sqlite'):
            engine_opts = {}
        else:
            engine_opts = {
                "pool_size": 10,
                "max_overflow": 20,
                "pool_timeout": 30,
                "pool_recycle": 1800,
                "pool_pre_ping": True,
            }
    elif protocol in ('mysql', 'tidb', 'tidb-mysql'):
        engine_opts = {
            "pool_size": 10,
            "max_overflow": 20,
            "pool_timeout": 30,
            "pool_recycle": 1800,
            "pool_pre_ping": True,
        }
        SQLALCHEMY_DATABASE_URI = f"mysql+pymysql://{user}:{password}@{host}:{port}/{db_name}?charset=utf8mb4"
        if tls_verify:
            engine_opts["connect_args"] = {"ssl": {"ssl_mode": "REQUIRED"}}
    else:
        engine_opts = {
            "pool_size": 10,
            "max_overflow": 20,
            "pool_timeout": 30,
            "pool_recycle": 1800,
            "pool_pre_ping": True,
        }
        ssl_param = "?sslmode=require" if tls_verify else "?sslmode=disable"
        SQLALCHEMY_DATABASE_URI = f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{db_name}{ssl_param}"

    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = engine_opts

    # Redis para Socket.IO e estado em tempo real da telefonia
    REDIS_URL = os.getenv('WFM_REDIS_URL') or os.getenv('REDIS_URL', 'redis://redis:6379/0')
    if REDIS_URL in ('', 'none', 'false', '0'):
        REDIS_URL = None

    # Telefonia / Asterisk AMI + WebRTC
    TELEPHONY_PROVIDER = os.getenv('WFM_TELEPHONY_PROVIDER', 'asterisk').lower()
    AMI_HOST = os.getenv('ASTERISK_AMI_HOST', 'host.docker.internal')
    AMI_PORT = int(os.getenv('ASTERISK_AMI_PORT', '5038'))
    AMI_USER = os.getenv('ASTERISK_AMI_USER', 'wfm_ami')
    AMI_SECRET = os.getenv('ASTERISK_AMI_SECRET', 'troque_esta_senha_ami')
    ASTERISK_SERVER_NAME = os.getenv('ASTERISK_SERVER_NAME', 'PABX_PRINCIPAL')
    ASTERISK_WSS_URL = os.getenv('ASTERISK_WSS_URL', 'ws://localhost:8088/ws')
    ASTERISK_SIP_DOMAIN = os.getenv('ASTERISK_SIP_DOMAIN', 'localhost')
    ASTERISK_STUN_URL = os.getenv('ASTERISK_STUN_URL', 'stun:stun.l.google.com:19302')
    ASTERISK_TURN_URL = os.getenv('ASTERISK_TURN_URL', '')
    ASTERISK_TURN_USER = os.getenv('ASTERISK_TURN_USER', '')
    ASTERISK_TURN_CREDENTIAL = os.getenv('ASTERISK_TURN_CREDENTIAL', '')
    ASTERISK_RECORDINGS_DIR = os.getenv('ASTERISK_RECORDINGS_DIR', '/var/spool/asterisk/monitor')
    TELEPHONY_LIVE_TTL_SECONDS = int(os.getenv('TELEPHONY_LIVE_TTL_SECONDS', '30'))

    # Sessões do painel
    SESSION_INACTIVITY_MINUTES = int(os.getenv('SESSION_INACTIVITY_MINUTES', '30'))
    SESSION_TOKEN_BYTES = int(os.getenv('SESSION_TOKEN_BYTES', '48'))
    SESSION_CAPTURE_IP = os.getenv('SESSION_CAPTURE_IP', 'false').lower() in ('1', 'true', 'yes')

    # Autenticação
    AUTH_ENABLED = os.getenv('WFM_AUTH_ENABLED', 'true').lower() in ('1', 'true', 'yes')
