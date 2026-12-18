from gevent import monkey
monkey.patch_all()

from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_socketio import SocketIO
from flasgger import Swagger
from prometheus_flask_exporter import PrometheusMetrics
import os
import sys

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

from config import Config
from database.connection import db
import database.models
from services.auth_middleware import init_auth_middleware
from services.telephony_service import check_system_health

from routes.fila_routes import fila_bp
from routes.agents_routes import agents_bp
from routes.agents_mesp_routes import agent_mesp_bp
from routes.auth_routes import auth_bp
from routes.filas_curvas import fila_curva_bp
from routes.erlang import erlang_bp
from routes.reports_abandoned_routes import reports_abandoned_bp
from routes.funcionarios_routes import funcionarios_bp
from routes.dimensionamento_routes import dimensionamento_bp
from routes.session_login_historico_routes import session_login_historico_bp
from routes.timeline_estados_routes import timeline_bp
from routes.calls_routes import calls_bp
from routes.tickets_routes import tickets_bp
from routes.ocorrencias_operacionais_route import ocorrencias_bp
from routes.wfm_campanhas_routes import wfm_campanhas_bp
from routes.abonos_routes import abonos_bp
from routes.ia_gemini_routes import ia_gemini_bp
from routes.telefonia_routes import telefonia_bp


app = Flask(__name__)
app.config.from_object(Config)

# Inicializa SocketIO (usa Redis se disponível, senão opera em memória local)
redis_url = app.config.get('REDIS_URL')
socketio_kwargs = {"cors_allowed_origins": "*"}

if redis_url:
    try:
        import redis
        r = redis.from_url(redis_url, socket_connect_timeout=1)
        r.ping()
        socketio_kwargs["message_queue"] = redis_url
        print(f"[*] Redis conectado para SocketIO: {redis_url}")
    except Exception as e:
        print(f"[!] Redis em '{redis_url}' indisponível ({e}). SocketIO operando em memória local.")
else:
    print("[*] SocketIO inicializado em modo memória local.")

socketio = SocketIO(app, **socketio_kwargs)

# --- Eventos de Socket para Monitoramento no Console ---
@socketio.on('connect')
def handle_connect():
    print(f"[SOCKET] Cliente conectado: {request.sid}")

@socketio.on('disconnect')
def handle_disconnect():
    print(f"[SOCKET] Cliente desconectado: {request.sid}")

CORS(app, resources={r"/api/*": {"origins": "*"}})

swagger_config = {
    "headers": [],
    "specs": [
        {
            "endpoint": 'apispec_1',
            "route": '/api/apispec_1.json',
            "rule_filter": lambda rule: True,  # all in
            "model_filter": lambda tag: True,  # all in
        }
    ],
    "static_url_path": "/api/flasgger_static",
    "swagger_ui": True,
    "specs_route": "/api/apidocs/"
}

template = {
    "swagger": "2.0",
    "info": {
        "title": "API Avlis Workforce",
        "description": "Documentação da API para o Avlis Workforce.",
        "contact": {
            "responsibleOrganization": "Sua Empresa",
            "responsibleDeveloper": "Desenvolvedor",
            "email": "dev@exemplo.com",
            "url": "www.exemplo.com",
        },
        "termsOfService": "www.exemplo.com/termos",
        "version": "1.0.0"
    },
    "basePath": "/api",  # Base path for blueprint routes
    "schemes": [
        "http",
        "https"
    ],
    "operationId": "getmyData"
}

swagger = Swagger(app, config=swagger_config, template=template)

metrics = PrometheusMetrics(app, path='/metrics', app_name='api_interna')

db.init_app(app)
init_auth_middleware(app)

""" with app.app_context():
    db.create_all() """

app.register_blueprint(fila_bp, url_prefix='/api')
app.register_blueprint(agents_bp, url_prefix='/api')
app.register_blueprint(agent_mesp_bp, url_prefix='/api')
app.register_blueprint(auth_bp, url_prefix='/api')
app.register_blueprint(fila_curva_bp, url_prefix='/api')
app.register_blueprint(erlang_bp, url_prefix='/api')
app.register_blueprint(reports_abandoned_bp, url_prefix='/api'),
app.register_blueprint(funcionarios_bp, url_prefix='/api')
app.register_blueprint(dimensionamento_bp, url_prefix='/api')
app.register_blueprint(session_login_historico_bp, url_prefix='/api')
app.register_blueprint(timeline_bp, url_prefix='/api')
app.register_blueprint(calls_bp, url_prefix='/api')
app.register_blueprint(tickets_bp, url_prefix='/api')
app.register_blueprint(ocorrencias_bp, url_prefix='/api')
app.register_blueprint(wfm_campanhas_bp, url_prefix='/api')
app.register_blueprint(abonos_bp, url_prefix='/api')
app.register_blueprint(ia_gemini_bp, url_prefix='/api')
app.register_blueprint(telefonia_bp, url_prefix='/api')


@app.route("/")
def index():
    return "API está no ar! Use a URL /api/ para acessar os endpoints."


@app.route("/health")
def health():
    status = check_system_health()
    code = 200 if status["database"]["ok"] else 503
    return jsonify(status), code


if __name__ == '__main__':
    os.makedirs('data', exist_ok=True)
    
    print("\n" + "="*50)
    print("  🚀 WFM API - REAL-TIME ENGINE (Socket.io)")
    print("="*50)
    print("  🟢 Status: RODANDO")
    print(f"  📡 Porta: {Config.API_PORT}")
    print(f"  ☎️  Telefonia: {Config.TELEPHONY_PROVIDER}")
    print(f"  🧠 Redis: {Config.REDIS_URL or 'memória local'}")
    print("="*50 + "\n")
    
    socketio.run(app, debug=False, host=Config.API_HOST, port=Config.API_PORT)
