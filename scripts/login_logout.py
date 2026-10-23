import requests
import psycopg2
import time
from datetime import datetime
import os
from dotenv import load_dotenv
from zoneinfo import ZoneInfo

load_dotenv()

# --- CONFIGURAÇÕES ---
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "database": os.getenv("DB_NAME", "bd_wfm"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "bdtrafego@"),
    "port": os.getenv("DB_PORT", "5432")
}

# URL da sua API Local que já cruza os dados
db_host = os.getenv("DB_HOST", "10.0.1.180")
LOCAL_API_URL = f"http://{db_host}:5001/api/colaboradores_detalhes_teste"
FUSO_SAO_PAULO = ZoneInfo("America/Sao_Paulo")

# Cache em memória
estado_anterior = {}


def normalizar_data_login(valor):
    """Normaliza datas da API e do PostgreSQL no fuso de São Paulo."""
    if valor is None or valor == '':
        return None

    if isinstance(valor, str):
        valor = datetime.fromisoformat(valor.strip().replace('Z', '+00:00'))

    if valor.tzinfo is None:
        valor = valor.replace(tzinfo=FUSO_SAO_PAULO)

    return valor.astimezone(FUSO_SAO_PAULO).replace(microsecond=0)


def data_login_para_banco(valor):
    """Mantém o padrão atual das colunas timestamp without time zone."""
    normalizada = normalizar_data_login(valor)
    return normalizada.replace(tzinfo=None) if normalizada else None


def chave_agente(servidor, agente_id):
    """Distingue IDs iguais existentes em servidores diferentes."""
    return ((servidor or 'MDS').strip().upper(), agente_id)


def carregar_estado_inicial():
    """Recupera quem já estava logado antes do script iniciar."""
    global estado_anterior
    print("🔄 Carregando estado inicial do banco de dados...")
    
    conn = None
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        
        # Pega quem está com logout NULL
        cur.execute("""
            SELECT DISTINCT ON (
                UPPER(TRIM(COALESCE(servidor, 'MDS'))),
                id_agente
            )
                id_agente,
                UPPER(TRIM(COALESCE(servidor, 'MDS'))),
                last_login_api
            FROM historico_login
            WHERE logout_at IS NULL
            ORDER BY
                UPPER(TRIM(COALESCE(servidor, 'MDS'))),
                id_agente,
                last_login_api DESC NULLS LAST
        """)
        rows = cur.fetchall()
        
        for row in rows:
            id_agente, servidor, last_login = row
            estado_anterior[chave_agente(servidor, id_agente)] = {
                'online': True,
                'last_login': normalizar_data_login(last_login)
            }
            
        print(f"✅ Estado recuperado: {len(estado_anterior)} operadores já online.")
    except Exception as e:
        print(f"⚠️ Erro no load inicial: {e}")
    finally:
        if conn: conn.close()

def registrar_evento(agente):
    global estado_anterior
    
    agente_id = agente.get('id')
    status_atual = agente.get('online')
    login_api = normalizar_data_login(agente.get('lastLoginAt'))
    login_api_banco = data_login_para_banco(login_api)
    
    # Mapeamento de campos
    fullname = agente.get('nome_completo') or agente.get('fullname')
    if not fullname: fullname = f"Agente {agente_id}"

    email = agente.get('email') or agente.get('mail')
    matricula = agente.get('matricula') or agente.get('internal') 
    supervisor = agente.get('supervisor') or agente.get('nome_supervisor')
    coordenador = agente.get('coordenador') or agente.get('nome_coordenador')
    servidor = agente.get('servidor') or 'MDS'
    chave = chave_agente(servidor, agente_id)
    
    passado = estado_anterior.get(chave)
    
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    
    try:
        # Lógica de detecção
        login_mudou = passado and passado['last_login'] != login_api
        # Se não tem histórico (script reiniciou) e está online, considera potencial entrada
        entrou_agora = (not passado and status_atual) or (passado and not passado['online'] and status_atual)

        if entrou_agora or login_mudou:
            
            # --- PROTEÇÃO CONTRA DUPLICIDADE (A Mágica acontece aqui) ---
            # Antes de inserir, verifica se JÁ EXISTE esse login no banco
            cur.execute("""
                SELECT id FROM historico_login 
                WHERE id_agente = %s
                  AND UPPER(TRIM(COALESCE(servidor, 'MDS'))) = %s
                  AND last_login_api = %s
                LIMIT 1
            """, (agente_id, chave[0], login_api_banco))
            
            sessao_existente = cur.fetchone()

            if sessao_existente:
                # CENÁRIO: O script reiniciou, mas a sessão já estava gravada.
                # AÇÃO: Apenas garantimos que o logout esteja NULL (reabrindo a sessão se foi fechada por engano)
                sessao_id = sessao_existente[0]
                cur.execute("UPDATE historico_login SET logout_at = NULL WHERE id = %s", (sessao_id,))
                print(f"♻️ [RESUME] Sessão recuperada: {fullname} (Login: {login_api_banco})")
            
            else:
                # CENÁRIO: É realmente um login novo que não está no banco.
                
                # 1. Fecha qualquer outra sessão aberta deste agente (limpeza)
                cur.execute("""
                    UPDATE historico_login SET logout_at = NOW() 
                    WHERE id_agente = %s
                      AND UPPER(TRIM(COALESCE(servidor, 'MDS'))) = %s
                      AND logout_at IS NULL
                """, (agente_id, chave[0]))
                
                # 2. Insere o novo registro
                cur.execute("""
                    INSERT INTO historico_login (
                        id_agente, servidor, fullname, email, 
                        matricula, supervisor, coordenador, 
                        login_at, last_login_api
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    agente_id, servidor, fullname, email,
                    matricula, supervisor, coordenador,
                    login_api_banco, login_api_banco
                ))
                print(f"🟢 [LOGIN] {fullname}")

        # Lógica de LOGOUT (Permanece igual)
        elif passado and passado['online'] and not status_atual:
            cur.execute("""
                UPDATE historico_login SET logout_at = NOW() 
                WHERE id_agente = %s
                  AND UPPER(TRIM(COALESCE(servidor, 'MDS'))) = %s
                  AND logout_at IS NULL
            """, (agente_id, chave[0]))
            print(f"🔴 [LOGOUT] {fullname}")

        conn.commit()
        
        # Atualiza memória
        estado_anterior[chave] = {
            'online': status_atual,
            'last_login': login_api
        }

    except Exception as e:
        print(f"❌ Erro ao processar {fullname}: {e}")
        conn.rollback()
    finally:
        cur.close()
        conn.close()

def monitorar():
    carregar_estado_inicial()
    print("🚀 Monitoramento Iniciado...")
    
    while True:
        try:
            response = requests.get(LOCAL_API_URL, timeout=5)
            response.raise_for_status()
            # Adaptação para caso sua API retorne dict ou list
            dados = response.json()
            lista_agentes = dados.get('rows', []) if isinstance(dados, dict) else dados
            
            if not lista_agentes:
                print("⚠️ API retornou lista vazia.")

            for agente in lista_agentes:
                # Filtro de Ativos
                if agente.get('status') == 'Ativo':
                    registrar_evento(agente)
                    
        except Exception as e:
            print(f"📡 Erro de conexão: {e}")
            
        time.sleep(3)

if __name__ == "__main__":
    monitorar()
