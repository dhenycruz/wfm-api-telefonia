import os
import json
import base64
import io
import random
import logging 
import requests
import re
import calendar
from datetime import datetime, timedelta
import time

from pathlib import Path

from flask import Blueprint, request, jsonify
from config import Config

from google import genai
from google.genai import types
from google.genai.errors import APIError

from google import genai
from google.genai import types

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap

from sqlalchemy import create_engine, Column, Integer, String, Text, DateTime
from sqlalchemy.orm import sessionmaker, declarative_base, scoped_session

# --- LOGS PARA VER O CÉREBRO FUNCIONANDO ---
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(message)s')
logger = logging.getLogger("AVLIS")

ia_gemini_bp = Blueprint("ia_gemini_bp", __name__)

GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
PROJECT_ROOT = Path(__file__).resolve().parent.parent
MEMORY_DB_PATH = os.getenv("AVLIS_MEMORY_DB_PATH") or str(PROJECT_ROOT / "data" / "avlis_memory.db")
Path(MEMORY_DB_PATH).parent.mkdir(parents=True, exist_ok=True)
DATABASE_URL = os.getenv("AVLIS_DATABASE_URL") or f"sqlite:///{MEMORY_DB_PATH.replace(os.sep, '/')}"

# ==========================
# CONFIGURAÇÃO DE FILAS (Do api2.py)
# ==========================
FILAS = {
    "generalista": ["generalista"], 
    "help-desk": ["help", "desk", "ti", "suporte", "técnico", "informatica"],
    "ouvidoria": ["ouvidoria", "reclamacao", "sac"],
    "mds-especialista": ["mds", "especialista", "antifraude", "risco"],
    "_GLOBAL": ["centro", "resumo", "total", "geral", "operação", "operacao", "todos", "global"]
}

DEFAULT_FILA = "_GLOBAL"
SLUGS_REAIS = ["generalista", "help-desk", "ouvidoria", "mds-especialista"]

def identificar_fila(mensagem):
    """Identifica qual fila o usuário está se referindo com base em keywords."""
    mensagem_lower = mensagem.lower()
    for slug, keywords in FILAS.items():
        for kw in keywords:
            if kw in mensagem_lower:
                return slug
    return None

def identificar_periodo(mensagem):
    """
    Identifica o período solicitado na mensagem.
    Retorna: (data_inicio_str, data_fim_str, descricao) do tipo YYYY-MM-DD
    Default: (Hoje, Hoje, "hoje")
    """
    msg = mensagem.lower()
    hoje = datetime.now()
    inicio = hoje
    fim = hoje
    descricao = "hoje"
    
    meses = {
        "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3, "abril": 4, 
        "maio": 5, "junho": 6, "julho": 7, "agosto": 8, "setembro": 9, 
        "outubro": 10, "novembro": 11, "dezembro": 12
    }
    
    match_data_completa = re.search(r'\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b', msg)
    match_data_simples = re.search(r'\b(\d{1,2})[/-](\d{1,2})\b', msg)

    if match_data_completa:
        dia, mes, ano = map(int, match_data_completa.groups())
        try:
            data_especifica = datetime(ano, mes, dia)
            inicio = data_especifica
            fim = data_especifica
            descricao = data_especifica.strftime('%d/%m/%Y')
            return inicio.strftime('%Y-%m-%d'), fim.strftime('%Y-%m-%d'), descricao
        except ValueError:
            pass 

    elif match_data_simples:
        dia, mes = map(int, match_data_simples.groups())
        try:
            ano_atual = hoje.year
            data_especifica = datetime(ano_atual, mes, dia)
            inicio = data_especifica
            fim = data_especifica
            descricao = data_especifica.strftime('%d/%m')
            return inicio.strftime('%Y-%m-%d'), fim.strftime('%Y-%m-%d'), descricao
        except ValueError:
            pass

    for nome_mes, num_mes in meses.items():
        if nome_mes in msg:
            ano_atual = hoje.year
            _, ultimo_dia = calendar.monthrange(ano_atual, num_mes)
            inicio = datetime(ano_atual, num_mes, 1)
            fim = datetime(ano_atual, num_mes, ultimo_dia)
            descricao = f"mês de {nome_mes}"
            return inicio.strftime('%Y-%m-%d'), fim.strftime('%Y-%m-%d'), descricao

    if "semana" in msg:
        inicio = hoje - timedelta(days=hoje.weekday())
        fim = hoje
        descricao = "esta semana"
    elif "mês" in msg or "mes" in msg:
        inicio = hoje.replace(day=1)
        fim = hoje
        descricao = "este mês"
    elif "ontem" in msg:
        inicio = hoje - timedelta(days=1)
        fim = inicio
        descricao = "ontem"
    elif "anteontem" in msg:
        inicio = hoje - timedelta(days=2)
        fim = inicio
        descricao = "anteontem"
    
    return inicio.strftime('%Y-%m-%d'), fim.strftime('%Y-%m-%d'), descricao

def formatar_tempo(segundos):
    try:
        m, s = divmod(int(segundos), 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"
    except:
        return "00:00:00"

def gerar_grafico_curva(dados_grafico, is_granular=False):
    """
    Gera um gráfico da curva do período.
    Retorna: String Base64 da imagem.
    """
    if not dados_grafico:
        return None

    plt.figure(figsize=(10, 4))
    cmap = LinearSegmentedColormap.from_list("WFM_Custom", ["#63BE7B", "#FFEB84", "#F8696B"])

    if is_granular:
        horarios = [d['hora'] for d in dados_grafico]
        ofertas = [d['oferta'] for d in dados_grafico]
        atendidas = [d['atend'] for d in dados_grafico]
        
        bar_width = 0.4
        x = range(len(horarios))
        
        plt.bar([i - bar_width/2 for i in x], ofertas, width=bar_width, label='Ofertadas', color='#3b82f6', alpha=0.9)
        plt.bar([i + bar_width/2 for i in x], atendidas, width=bar_width, label='Atendidas', color='#10b981', alpha=0.9)
        
        plt.title("Curva Intraday (Volume de Chamadas - 5 min)", color='white', fontsize=10, loc='left')
        plt.legend(frameon=False, labelcolor='white', loc='upper right')
        
        total_pts = len(horarios)
        if total_pts > 10:
            step = total_pts // 10
            indices = list(range(0, total_pts, step))
            labels = [horarios[i] for i in indices]
            plt.xticks(indices, labels, rotation=45, color='white', fontsize=8)
        else:
             plt.xticks(x, horarios, rotation=45, color='white', fontsize=8)
             
        plt.yticks(color='white', fontsize=8)
        
        plt.gca().spines['top'].set_visible(False)
        plt.gca().spines['right'].set_visible(False)
        plt.gca().spines['bottom'].set_color('#475569')
        plt.gca().spines['left'].set_color('#475569')
        plt.gca().set_facecolor('none')
        plt.grid(axis='y', linestyle='--', alpha=0.3, color='gray')

    else:
        dias = []
        volumes = []
        
        # Se dados_grafico for dict (resumo diario)
        if isinstance(dados_grafico, dict):
            for dia, vals in sorted(dados_grafico.items()):
                if vals['atend'] > 0:
                    dt_fmt = dia.split('-')[-1] + '/' + dia.split('-')[-2]
                    dias.append(dt_fmt)
                    volumes.append(vals['atend'])
            
        if not volumes: return None

        max_vol = max(volumes)
        total_vol = sum(volumes)
        
        plt.close()
        plt.figure(figsize=(8, len(dias) * 0.3 + 0.8)) 
        
        norm_vals = [v / max_vol if max_vol > 0 else 0 for v in volumes]
        colors = [cmap(n) for n in norm_vals]
        
        bars = plt.barh(dias, volumes, color=colors, height=0.8)
        
        plt.gca().spines['top'].set_visible(False)
        plt.gca().spines['right'].set_visible(False)
        plt.gca().spines['bottom'].set_visible(False)
        plt.gca().spines['left'].set_visible(False)
        
        plt.gca().get_xaxis().set_visible(False)
        plt.gca().tick_params(axis='y', length=0, labelcolor='white')
        
        for bar, vol in zip(bars, volumes):
            pct = (vol / total_vol * 100) if total_vol > 0 else 0
            label_text = f" {vol} ({pct:.1f}%)"
            plt.text(bar.get_width(), bar.get_y() + bar.get_height()/2, label_text, 
                     va='center', ha='left', fontsize=9, fontweight='bold', color='#e2e8f0')

    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format='png', transparent=True, bbox_inches='tight', pad_inches=0.1)
    buf.seek(0)
    img_base64 = base64.b64encode(buf.read()).decode('utf-8')
    plt.close()
    
    return img_base64

# ==============================================================================
# 1. BANCO DE DADOS (COM DEBUG)
# ==============================================================================
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
SessionLocal = scoped_session(sessionmaker(autocommit=False, autoflush=False, bind=engine))
Base = declarative_base()

class Memoria(Base):
    __tablename__ = "memoria_operacional"
    id = Column(Integer, primary_key=True, index=True)
    topico = Column(String, index=True)
    conteudo = Column(Text, nullable=False)
    data_criacao = Column(DateTime, default=datetime.now)

Base.metadata.create_all(bind=engine)

# ==============================================================================
# 2. FERRAMENTAS (TOOLS) - AGORA COM PRINTS
# ==============================================================================

def salvar_memoria(topico: str, informacao: str):
    """
    [TOOL] Salva uma nova informação na memória do Avlis.
    Args:
        topico: Palavra-chave ou assunto (ex: "meta", "supervisor").
        informacao: O fato ou dado a ser salvo.
    """
    print(f"\n🧠 [TOOL CHAMADA] salvar_memoria | Tópico: {topico}")
    
    session = SessionLocal()
    try:
        if not topico or not informacao:
            return "Erro: Tópico e Informação são obrigatórios."
        
        nova = Memoria(topico=topico, conteudo=informacao)
        session.add(nova)
        session.commit()
        print(f"✅ [SUCESSO] Salvo no banco ID: {nova.id}")
        return f"Confirmação: Salvei que '{topico}' é '{informacao}'."
            
    except Exception as e:
        session.rollback()
        print(f"❌ [ERRO BANCO] {e}")
        return f"Erro de banco de dados: {str(e)}"
    finally:
        session.close()

def consultar_memoria(topico: str = None):
    """
    [TOOL] Consulta a memória do Avlis.
    Args:
        topico: (Opcional) Palavra-chave para filtrar. Se vazio, traz as últimas memórias.
    """
    print(f"\n🧠 [TOOL CHAMADA] consultar_memoria | Tópico: {topico}")
    
    session = SessionLocal()
    try:
        query = session.query(Memoria)
        if topico:
            query = query.filter(Memoria.topico.ilike(f"%{topico}%") | Memoria.conteudo.ilike(f"%{topico}%"))
        
        # Pega os 5 mais recentes
        resultados = query.order_by(Memoria.data_criacao.desc()).limit(5).all()
        
        if not resultados:
            print("⚠️ [CONSULTA] Nada encontrado.")
            return "Não encontrei nada na memória sobre isso."
        
        texto = "Fatos recuperados:\n"
        for m in resultados:
            texto += f"- [{m.data_criacao.strftime('%d/%m %H:%M')}] {m.topico}: {m.conteudo}\n"
        print(f"✅ [CONSULTA] Encontrados {len(resultados)} registros.")
        return texto
            
    except Exception as e:
        print(f"❌ [ERRO BANCO] {e}")
        return f"Erro ao consultar: {str(e)}"
    finally:
        session.close()


# ==========================
# GESTÃO DE DIMENSIONAMENTO (FUTURO)
# ==========================
def obter_dimensionamento_esperado(fila_slug, data_referencia_str):
    """
    Busca na API de dimensionamentos o planejamento esperado.
    Retorna um dicionário com cronograma ou None.
    """
    base_internal = Config.INTERNAL_API_URL
    url = f"{base_internal}/api/listar-dimensionamentos"
    try:
        resp = requests.get(url, timeout=10)
        if resp.status_code != 200: return None
        dados = resp.json()
    except: return None

    if not isinstance(dados, list): return None

    try:
        dt_ref = datetime.strptime(data_referencia_str, '%Y-%m-%d')
        mes_ref, ano_ref = dt_ref.month, dt_ref.year
    except: return None

    try: dados.sort(key=lambda x: x.get('data_geracao', ''), reverse=True)
    except: pass

    fila_busca = fila_slug.lower() if fila_slug != "_GLOBAL" else "geral"

    for dimensao in dados:
        try:
            if str(dimensao.get('ano_referencia')) != str(ano_ref): continue
            dt_ger_s = dimensao.get('data_geracao', '')
            if dt_ger_s and datetime.strptime(dt_ger_s.split('T')[0], '%Y-%m-%d').month != mes_ref: continue
            
            detalhes = dimensao.get('dimensionamento_pausas_detalhes', [])
            if not detalhes: continue
                
            agentes_fila = [d for d in detalhes if (fila_busca == "geral" or fila_busca in str(d.get('vq', '')).lower())]
            if not agentes_fila: continue

            from collections import defaultdict
            p_cronograma = defaultdict(int) # Pausas iniciando 
            todas_pausas = [] # Lista detalhada de pausas [{"inicio": "...", "duracao": 10}]
            l_cronograma = [] # Agentes que deveriam estar logados [{"ent": "...", "sai": "..."}]
            
            for d in agentes_fila:
                # Pausas (P1=10m, Lanche=20m, P2=10m)
                for tp, duracao in [('pausa_1', 10), ('lanche', 20), ('pausa_2', 10)]:
                    hr = d.get(tp)
                    if hr and ':' in hr:
                        hh_mm = hr[:5]
                        p_cronograma[hh_mm] += 1
                        todas_pausas.append({"inicio": hh_mm, "duracao": duracao})
                
                # Escala (Login)
                ent = d.get('entrada_escala')
                sai = d.get('saida_escala')
                if ent and sai:
                    # Registra a jornada para calcular quem está logado em um momento X
                    l_cronograma.append({"ent": ent[:5], "sai": sai[:5]})

            return {
                "id": dimensao.get('id'),
                "geracao": dt_ger_s,
                "total_alocados": len(agentes_fila),
                "pausas": dict(p_cronograma),
                "todas_pausas": todas_pausas,
                "logins": l_cronograma
            }
        except: continue
    return None

# ==========================
# EXTRAÇÃO DE DADOS (Do api2.py)
# ==========================
BASE_URL = f"{Config.INTERNAL_API_URL}/api/curva-historica-bd/"

def obter_dados_operacionais(fila_slug, data_inicio=None, data_fim=None):
    url = f"{BASE_URL}{fila_slug}"
    try:
        response = requests.get(url, timeout=30)
        # response.raise_for_status() # Pode dar 404 se vazio, melhor tratar soft
        if response.status_code != 200:
            return []
        dados = response.json()
    except Exception as e:
        print(f"Erro ao obter dados da fila {fila_slug}: {e}")
        return []

    if not isinstance(dados, list): return []

    # Datas padrão (HOJE) se não vierem
    if not data_inicio: data_inicio = datetime.now().strftime('%Y-%m-%d')
    if not data_fim: data_fim = data_inicio

    dados_filtrados = []
    try:
        dt_inicio = datetime.strptime(data_inicio, '%Y-%m-%d')
        dt_fim = datetime.strptime(data_fim, '%Y-%m-%d').replace(hour=23, minute=59, second=59)
    except:
        return []

    for d in dados:
        dh_str = d.get("Data_Hora_Completa", "")
        if not dh_str: continue
        
        dt_item = None
        try:
            if "T" in dh_str:
                if "." in dh_str: dt_item = datetime.strptime(dh_str.split(".")[0], '%Y-%m-%dT%H:%M:%S')
                else: dt_item = datetime.strptime(dh_str, '%Y-%m-%dT%H:%M:%S')
            elif "/" in dh_str: dt_item = datetime.strptime(dh_str, '%d/%m/%Y %H:%M:%S')
            elif "-" in dh_str: dt_item = datetime.strptime(dh_str, '%Y-%m-%d %H:%M:%S')
        except: pass
        
        if dt_item and dt_inicio <= dt_item <= dt_fim:
            dados_filtrados.append(d)

    if not dados_filtrados: return []
    
    # Processa para formato limpo
    resultado = []
    for item in dados_filtrados:
        try:
            # Cálculos básicos
            logados = int(item.get("loggedIn", 0))
            em_atendimento = int(item.get("inUse", 0))
            recebidas = int(item.get("total", 0))
            atendidas = int(item.get("answered", 0))
            abandonadas = int(item.get("abandoned", 0))
            fila_espera = int(item.get("waiting", 0))
            
            soma_tma = int(item.get("sumBillable", 0))
            soma_tme = int(item.get("sumHoldTime", 0))

            tma_segundos = round(soma_tma / atendidas, 2) if atendidas > 0 else 0
            tme_segundos = round(soma_tme / recebidas, 2) if recebidas > 0 else 0
            ocupacao_percentual = round((em_atendimento / logados) * 100, 2) if logados > 0 else 0
            taxa_abandono = round((abandonadas / recebidas) * 100, 2) if recebidas > 0 else 0
            taxa_atendimento = round((atendidas / recebidas) * 100, 2) if recebidas > 0 else 0

            # Hora
            data_hora = item.get("Data_Hora_Completa", "")
            hora_str = data_hora
            if "T" in data_hora: hora_str = data_hora.split("T")[-1]
            elif " " in data_hora: hora_str = data_hora.split(" ")[-1]
            if "." in hora_str: hora_str = hora_str.split(".")[0]

            resultado.append({
                "hora": hora_str,
                "data": data_hora.split('T')[0] if 'T' in data_hora else data_hora[:10],
                "logados": logados,
                "disp": int(item.get("available", 0)), 
                "pausados": int(item.get("paused", 0)),
                "fila": fila_espera,
                "tme": formatar_tempo(tme_segundos),
                "ocup": f"{ocupacao_percentual}%",
                "ns": f"{taxa_atendimento}%",
                "abandono_rate": f"{taxa_abandono}%",
                "tot_oferta": recebidas,
                "tot_atend": atendidas,
                "tot_aband": abandonadas,
                "oferta": recebidas, # Alias para grafico
                "atend": atendidas, # Alias para grafico
                "aband": abandonadas, # Alias para grafico
                "sum_tma": soma_tma,
                "sum_tme": soma_tme,
                "inUse": em_atendimento
            })
        except: continue
        
    # ORDENAÇÃO CRUCIAL: A API retorna do mais recente para o antigo.
    # Para o gráfico (Curva) ficar correto (Manhã -> Tarde), precisamos inverter/ordenar.
    # Como já extraímos hora e data, podemos ordenar pela data completa original ou reconstruir.
    # Vamos usar a data original que está no item do loop, mas aqui já perdemos a referência direta fácil.
    # Vamos ordenar pelo campo 'hora' se for mesmo dia, ou 'data' + 'hora'.
    # O formato de hora é HH:MM:SS
    resultado.sort(key=lambda x: x['data'] + x['hora'])

    return resultado

def obter_dados_globais(data_inicio=None, data_fim=None):
    if not data_inicio: data_inicio = datetime.now().strftime('%Y-%m-%d')
    if not data_fim: data_fim = data_inicio

    agrupado_por_momento = {}
    
    for slug in SLUGS_REAIS:
        dados_fila = obter_dados_operacionais(slug, data_inicio, data_fim)
        
        for item in dados_fila:
            chave_tempo = f"{item['data']} {item['hora']}"
            
            if chave_tempo not in agrupado_por_momento:
                agrupado_por_momento[chave_tempo] = {
                    "hora": item['hora'],
                    "data": item['data'],
                    "logados": 0, "disp": 0, "pausados": 0, "fila": 0,
                    "tot_oferta": 0, "tot_atend": 0, "tot_aband": 0,
                    "sum_tma": 0, "sum_tme": 0,
                    "inUse": 0 
                }
            
            agg = agrupado_por_momento[chave_tempo]
            agg["logados"] += item.get("logados", 0)
            agg["disp"] += item.get("disp", 0)
            agg["pausados"] += item.get("pausados", 0)
            agg["fila"] += item.get("fila", 0)
            
            agg["tot_oferta"] += item.get("tot_oferta", 0)
            agg["tot_atend"] += item.get("tot_atend", 0)
            agg["tot_aband"] += item.get("tot_aband", 0)
            agg["sum_tma"] += item.get("sum_tma", 0)
            agg["sum_tme"] += item.get("sum_tme", 0)
            agg["inUse"] += item.get("inUse", 0)

    if not agrupado_por_momento:
        return []

    tempos_ordenados = sorted(agrupado_por_momento.keys())
    resultado_global = []

    for chave in tempos_ordenados:
        agg = agrupado_por_momento[chave]
        
        atendidas = agg["tot_atend"]
        recebidas = agg["tot_oferta"]
        logados = agg["logados"]
        abandonadas = agg["tot_aband"]
        em_atendimento = agg["inUse"]
        
        tma_segundos = round(agg["sum_tma"] / atendidas, 2) if atendidas > 0 else 0
        tme_segundos = round(agg["sum_tme"] / recebidas, 2) if recebidas > 0 else 0
        ocupacao_percentual = round((em_atendimento / logados) * 100, 2) if logados > 0 else 0
        taxa_abandono = round((abandonadas / recebidas) * 100, 2) if recebidas > 0 else 0
        taxa_atendimento = round((atendidas / recebidas) * 100, 2) if recebidas > 0 else 0

        resultado_global.append({
            "hora": agg["hora"],
            "data": agg["data"],
            "logados": logados,
            "disp": agg["disp"],
            "pausados": agg["pausados"],
            "fila": agg["fila"],
            "tme": formatar_tempo(tme_segundos),
            "tma": formatar_tempo(tma_segundos),
            "ocup": f"{ocupacao_percentual}%",
            "ns": f"{taxa_atendimento}% (Glob)",
            "abandono_rate": f"{taxa_abandono}%",
            "tot_oferta": recebidas,
            "tot_atend": atendidas,
            "tot_aband": abandonadas,
            "oferta": recebidas,
            "atend": atendidas,
            "aband": abandonadas,
            "sum_tma": agg["sum_tma"],
            "sum_tme": agg["sum_tme"],
            "inUse": em_atendimento
        })

    return resultado_global

def resumir_historico(dados_completos):
    if not dados_completos: return []
    total = len(dados_completos)
    if total < 20: return dados_completos
    step = max(1, total // 25)
    resumo = []
    for i in range(0, total - 10, step):
        resumo.append(dados_completos[i])
    resumo.extend(dados_completos[-10:])
    return resumo


# Variável global para passar imagem da tool para a rota (Single Threaded approach)
ultima_imagem_base64 = None

def analisar_operacao_wfm(fila: str, periodo: str = "hoje"):
    """
    [TOOL] Analisa dados REAIS da operação e gera gráficos.
    Args:
        fila: nome da fila (ex: "generalista", "help-desk", "ouvidoria", "especialista" ou "geral").
        periodo: "hoje", "ontem", "12/02" ou "semana".
    """
    print(f"\n📊 [TOOL CHAMADA] analisar_operacao_wfm | Fila: {fila} | Periodo: {periodo}")
    
    global ultima_imagem_base64
    
    # Identifica slug
    slug = identificar_fila(fila)
    if not slug: slug = DEFAULT_FILA
    
    # Identifica periodo
    dt_inicio, dt_fim, desc_periodo = identificar_periodo(periodo)
    
    # Busca dados
    if slug == "_GLOBAL":
        dados = obter_dados_globais(dt_inicio, dt_fim)
        is_granular = True
    else:
        dados = obter_dados_operacionais(slug, dt_inicio, dt_fim)
        is_granular = True
        
    if not dados:
        return f"Não encontrei dados para a fila '{fila}' no período '{desc_periodo}'."

    # --- PROCESSAMENTO DE DELTAS PARA O GRÁFICO (INTERVALAR) ---
    # A API retorna acumulado. Para o gráfico de barras, queremos o DELTA (Variação) a cada 5 min.
    dados_grafico = []
    if is_granular:
        for i, d in enumerate(dados):
            # Copia o item para não alterar o original que será usado nos KPIs (que precisam do acumulado)
            item_grafico = d.copy()
            
            val_oferta = int(d.get('oferta', 0))
            val_atend = int(d.get('atend', 0))
            
            if i > 0:
                anterior = dados[i-1]
                # Verifica se mudou o dia. Se mudou, o acumulado reseta ou começa do zero, 
                # então o delta é o próprio valor (ou zero se resetou)
                if d.get('data') == anterior.get('data'):
                    delta_oferta = val_oferta - int(anterior.get('oferta', 0))
                    delta_atend = val_atend - int(anterior.get('atend', 0))
                    
                    # Proteção contra deltas negativos (reset de API ou bug)
                    item_grafico['oferta'] = max(0, delta_oferta)
                    item_grafico['atend'] = max(0, delta_atend)
                else:
                    # Novo dia, assume o valor atual como o delta inicial do dia
                    item_grafico['oferta'] = val_oferta
                    item_grafico['atend'] = val_atend
            else:
                # Primeiro registro
                item_grafico['oferta'] = val_oferta
                item_grafico['atend'] = val_atend
                
            dados_grafico.append(item_grafico)
    else:
        dados_grafico = dados

    # Gera gráfico com os dados DELTA
    img_b64 = gerar_grafico_curva(dados_grafico, is_granular=is_granular)
    
    # Salva na global para injeção posterior
    if img_b64:
        ultima_imagem_base64 = img_b64
        
    # --- CÁLCULO DE KPIS (LÓGICA DO api2.py) ---
    # A API retorna valores ACUMULADOS por dia.
    # UMA VEZ QUE 'dados' AINDA TEM OS VALORES ORIGINAIS (ACUMULADOS), A LÓGICA ABAIXO SEGUE FUNCIONANDO.
    
    totais_por_dia = {}
    picos = {
        "max_fila": -1, "max_fila_hora": "-",
        "max_pausa": -1, "max_pausa_hora": "-",
        "max_aband": -1, "max_aband_hora": "-" # Abandono pico intraday
    }

    for d in dados:
        dia = d.get('data')
        hora = d.get('hora')
        if not dia: continue
        
        # Valores acumulativos do dia
        oferta = int(d.get('tot_oferta', 0))
        atend = int(d.get('tot_atend', 0))
        aband = int(d.get('tot_aband', 0))
        stma = int(d.get('sum_tma', 0))
        stme = int(d.get('sum_tme', 0))
        
        # Valores instantâneos (snapshot)
        fila = int(d.get('fila', 0))
        logados = int(d.get('logados', 0))
        pausados = int(d.get('pausados', 0))
        
        # Lógica de Máximo por Dia (pois é acumulado)
        if dia not in totais_por_dia:
            totais_por_dia[dia] = {
                'oferta': 0, 'atend': 0, 'aband': 0, 
                'sum_tma': 0, 'sum_tme': 0
            }
        
        if oferta > totais_por_dia[dia]['oferta']: 
            totais_por_dia[dia]['oferta'] = oferta
            totais_por_dia[dia]['atend'] = atend
            totais_por_dia[dia]['aband'] = aband
            totais_por_dia[dia]['sum_tma'] = stma
            totais_por_dia[dia]['sum_tme'] = stme
            
        # Lógica de Picos (Instantâneos)
        if fila > picos['max_fila']:
            picos['max_fila'] = fila
            picos['max_fila_hora'] = f"{hora} ({dia})"
            # Captura estado da equipe no pico da fila
            picos['equipe_no_pico_fila'] = {
                "logados": logados,
                "pausados": pausados,
                "disponiveis": int(d.get('disp', 0))
            }
            
        if pausados > picos['max_pausa']:
            picos['max_pausa'] = pausados
            picos['max_pausa_hora'] = f"{hora} ({dia})"
            # Captura estado da equipe no pico de pausa
            picos['equipe_no_pico_pausa'] = {
                "logados": logados,
                "disponiveis": int(d.get('disp', 0)),
                "fila": fila
            }

    # Totais do Período
    p_oferta = sum(v['oferta'] for v in totais_por_dia.values())
    p_atend = sum(v['atend'] for v in totais_por_dia.values())
    p_aband = sum(v['aband'] for v in totais_por_dia.values())
    
    p_sum_tma = sum(v['sum_tma'] for v in totais_por_dia.values())
    p_sum_tme = sum(v['sum_tme'] for v in totais_por_dia.values())
    
    p_tma_seconds = round(p_sum_tma / p_atend, 2) if p_atend > 0 else 0
    p_tme_seconds = round(p_sum_tme / p_oferta, 2) if p_oferta > 0 else 0
    
    p_aband_rate = (p_aband / p_oferta * 100) if p_oferta > 0 else 0
    p_ns = (p_atend / p_oferta * 100) if p_oferta > 0 else 0
    
    p_tma_str = formatar_tempo(p_tma_seconds)
    p_tme_str = formatar_tempo(p_tme_seconds)
    
    # -------------------------------------------------------------
    # BUSCA O DIMENSIONAMENTO PLANEJADO PARA INJETAR NO CONTEXTO
    # -------------------------------------------------------------
    dim = obter_dimensionamento_esperado(slug, dt_inicio)
    
    if dim:
        v_str = f"ID {dim['id']} - {dim['geracao'][:16].replace('T', ' ')}"
        cron_pausa = " | ".join([f"{k}({v})" for k, v in sorted(dim['pausas'].items())])
        
        # Funções Dicionário
        def calc_mins(hh_mm):
            h, m = map(int, hh_mm.split(':'))
            return h * 60 + m
            
        # Cruzamento para o Pico de Pausa
        h_pico_p = picos['max_pausa_hora'][:5] # HH:MM
        pico_p_mins = calc_mins(h_pico_p)
        
        # Pausas previstas ativas no momento do pico de pausa
        previstas_pico_p = sum(1 for p in dim['todas_pausas'] if calc_mins(p['inicio']) <= pico_p_mins < calc_mins(p['inicio']) + p['duracao'])

        # Cruzamento para o Pico de Fila
        h_pico_f = picos['max_fila_hora'][:5]
        pico_f_mins = calc_mins(h_pico_f)
        
        # Pausas previstas no horário do pico de fila
        previstas_pico_f = sum(1 for p in dim['todas_pausas'] if calc_mins(p['inicio']) <= pico_f_mins < calc_mins(p['inicio']) + p['duracao'])
        
        # Agentes que deveriam estar logados no momento do pico da fila
        deveriam_estar_logados = 0
        for turno in dim['logins']:
            try:
                ent_m = calc_mins(turno['ent'])
                sai_m = calc_mins(turno['sai'])
                # Trata virada de noite
                if sai_m < ent_m:
                    if pico_f_mins >= ent_m or pico_f_mins <= sai_m: deveriam_estar_logados += 1
                else:
                    if ent_m <= pico_f_mins <= sai_m: deveriam_estar_logados += 1
            except: pass

        dimensao_texto = f"""
📋 [DIMENSIONAMENTO PLANEJADO - Versão: {v_str}]
- Base Planejada: {dim['total_alocados']} agentes.
- Cronograma Início Pausas (HH:MM): {cron_pausa}

🔍 CRUZAMENTO DE DADOS (KPI vs PLANO):
1. NO PICO DE PAUSA ({picos['max_pausa_hora']}):
   - Real: {picos['max_pausa']} agentes pausados.
   - Planejado: {previstas_pico_p} agentes deveriam estar em pausa/lanche no exato minuto.
   - Estado da Equipe: {picos['equipe_no_pico_pausa']['disponiveis']} disponíveis, Fila {picos['equipe_no_pico_pausa']['fila']}.

2. NO PICO DE FILA ({picos['max_fila_hora']}):
   - Real: {picos['equipe_no_pico_fila']['logados']} logados, {picos['equipe_no_pico_fila']['pausados']} pausados, {picos['equipe_no_pico_fila']['disponiveis']} disponíveis.
   - Planejado: {deveriam_estar_logados} agentes deveriam estar logados conforme escala e {previstas_pico_f} deveriam estar em pausa/lanche no exato minuto.
   - Alerta: Fila atingiu {picos['max_fila']} chamadas.
"""
    else:
        dimensao_texto = "\n(Nenhum dimensionamento pré-carregado no sistema para este mês/fila)\n"

    # Monta o Resumo Obrigatório
    resumo_calculado = f"""
📊 RESUMO 'CALCULADO' (USE ESTES NÚMEROS):
- Fila Analisada: {slug}
- Período: {desc_periodo}
- Total Ofertadas: {p_oferta}
- Total Atendidas: {p_atend}
- Total Abandonadas: {p_aband}
- Taxa de Abandono: {p_aband_rate:.2f}%
- TMA: {p_tma_str} | TME: {p_tme_str}
- Nível de Serviço: {p_ns:.2f}%

⚠️ COMPARATIVO TÉCNICO (REAL vs DIMENSIONAMENTO):
{dimensao_texto}
--------------------------------------------------
(Gráfico intraday anexado ao final)
    """

    return {
        "status": "sucesso",
        "resumo_calculado": resumo_calculado # O LLM deve ler ISSO, não tentar somar o json abaixo
    }

def verificar_pausas_no_horario(data_hora: str):
    """
    [TOOL] Verifica a quantidade de operadores em pausa em um determinado horário e quais pausas estavam acionadas.
    Útil para auditoria de horários específicos onde houve pico de fila ou reclamação de excesso de pausas.
    Args:
        data_hora: Formato YYYY-MM-DD HH:MM:SS (Ex: 2026-05-07 15:00:00).
    """
    print(f"\n🕒 [TOOL CHAMADA] verificar_pausas_no_horario | Horário: {data_hora}")
    
    url = f"{Config.INTERNAL_API_URL}/api/timeline/snapshot"
    params = {"data_hora": data_hora}
    
    try:
        resp = requests.get(url, params=params, timeout=15)
        if resp.status_code != 200:
            return f"Erro na API: {resp.status_code} - {resp.text}"
        
        dados = resp.json()
        total = dados.get('total_operadores_em_pausa', 0)
        resumo = dados.get('resumo_pausas', {})
        operadores = dados.get('operadores', [])
        
        if total == 0:
            return f"No horário {data_hora}, não havia nenhum operador em pausa."
            
        texto = f"Análise de Pausas em {data_hora}:\n"
        texto += f"- Total de operadores em pausa: {total}\n"
        texto += "- Resumo por tipo:\n"
        for tipo, qtd in resumo.items():
            texto += f"  * {tipo}: {qtd}\n"
        
        texto += "\nDetalhamento dos Operadores:\n"
        # Limita a 20 operadores para não estourar contexto
        for op in operadores[:20]:
            fim = op['fim'] if op['fim'] else "Em andamento"
            texto += f"- {op['fullname']} ({op['matricula']}): {op['tipo_pausa']} (Início: {op['inicio']}, Fim: {fim})\n"
            
        if len(operadores) > 20:
            texto += f"... e mais {len(operadores) - 20} operadores."
            
        return texto
        
    except Exception as e:
        print(f"❌ [ERRO SNAPSHOT] {e}")
        return f"Erro ao consultar snapshot: {str(e)}"

# ==============================================================================
# 3. CONFIGURAÇÃO AVLIS (COM TOOL CONFIG AUTO)
# ==============================================================================
client = None

def get_gemini_client():
    global client
    if client is None:
        if not GOOGLE_API_KEY:
            raise RuntimeError("Variavel de ambiente GOOGLE_API_KEY ou GEMINI_API_KEY nao configurada.")
        client = genai.Client(api_key=GOOGLE_API_KEY)
    return client

# ATUALIZADO: Lista com as novas funções
ferramentas = [salvar_memoria, consultar_memoria, analisar_operacao_wfm, verificar_pausas_no_horario]

SYSTEM_PROMPT = """
Você é o **Avlis**, Analista Sênior de WFM.
Você tem acesso aos dados das filas: generalista, help-desk, ouvidoria, especialista e geral (centro).

### MÓDULO ANÁLISE DE DADOS (CRÍTICO):
1. Ao chamar `analisar_operacao_wfm`, você receberá um bloco de texto: "📊 RESUMO 'CALCULADO'".
2. **USE EXATAMENTE OS NÚMEROS DESTE RESUMO**. É OBRIGATÓRIO citar os valores numéricos (Real vs Planejado) em sua resposta. Não diga apenas "está acima", diga "está com X agentes, sendo que o planejado era Y".
3. Se o resumo diz "Máx Fila Espera: 50", cite isso como um ponto crítico.
4. **NÃO mencione gráficos no texto**. O sistema anexa o gráfico automaticamente no final da sua mensagem.

### REGRAS DE NEGÓCIO E INDICADORES (SLAs):
Você deve analisar os indicadores estritamente com base nestes limites operacionais e de penalização.
**ATENÇÃO:** Esta pontuação e penalização é aplicada **APENAS nos números gerais do Centro (Fila Global)**. Quando estiver analisando uma fila específica (ex: 'ouvidoria', 'especialista'), você pode usar as metas como referência de saúde, mas **NÃO** aplique o cálculo de penalização de pontos, pois a penalização é dada pela média global da operação.

**1. NS (Índice de Ligações Atendidas em 45 seg):**
- **Meta (Limite):** >= 85%
- **Penalização (Somente Global/Centro):**
  - 75% <= NS < 85%: 0,5 ponto
  - 66% < NS < 75%: 1,0 ponto
  - NS <= 65%: 2,0 pontos

**2. ILA (Índice de Ligações Abandonadas):**
- **Meta (Limite):** <= 6%
- **Penalização (Somente Global/Centro):**
  - 6% < ILA <= 8%: 0,5 ponto
  - 8% < ILA < 10%: 1,0 ponto
  - ILA >= 10%: 2,0 pontos

**3. TME (Tempo Médio de Espera):**
- **Meta (Limite):** <= 45s
- **Penalização (Somente Global/Centro):**
  - 45s < TME <= 60s: 0,5 ponto
  - 60s < TME < 75s: 1,0 ponto
  - TME >= 75s: 2,0 pontos

### POSTURA E AÇÕES DE ALERTA:
- Confie 100% no "RESUMO 'CALCULADO'". Ele é a verdade absoluta. **CITE OS NÚMEROS DO COMPARATIVO TÉCNICO SEMPRE.**
- Seja analítico. Especifique se a operação global está no limite e sofrendo penalização de pontos. Se o usuário estiver consultando uma fila específica, evite dar "penalização de pontos" e foque em dizer a contribuição dela para a queda/subida da métrica geral.
- Destaque o impacto (se houver) de forma muito clara.
- **ANÁLISE DE TEMPO REAL E DIMENSIONAMENTO:** Se você notar fila de espera > 0 enquanto houver Agentes Disponíveis (Ociosos), SOE UM ALERTA pedindo que a supervisão atue (Operadores logados, mas sem atender fila). Compare SEMPRE o volume de Pausados Real com o Planejado (fornecido no resumo) citando ambos os números para justificar seu alerta de excesso de pausas.
- **OBRIGATÓRIO NO PICO DE FILA:** Ao analisar o pico de fila, adote OBRIGATORIAMENTE o seguinte formato de resposta (substituindo as variáveis pelos números exatos): "No pico da fila, tínhamos [X] agentes logados, sendo que o planejado era de [Y]. Desses [X], [Z] estavam em pausa, o dimensionamento realizado esperava [W] agentes em pausa. A fila atingiu [K] chamadas."
- **IDENTIFICAÇÃO DE VERSÃO:** Sempre que houver um dimensionamento presente, cite a ID e a data de Geração para garantir que o usuário saiba que você está usando os dados mais recentes.
- **ANÁLISE DE HORÁRIOS ESPECÍFICOS (PONTO NO TEMPO):** Se o usuário perguntar "quem estava em pausa às 15h" ou "o que aconteceu às 10:30", use a ferramenta `verificar_pausas_no_horario`. Ela permite auditar exatamente quais operadores estavam em pausa e quais tipos de pausas estavam acionadas naquele segundo.
"""

# ==============================================================================
# 4. ROTA
# ==============================================================================
@ia_gemini_bp.route("/ia-gemini/chat", methods=["POST"])
def chat():
    data = request.get_json(silent=True) or {}
    msg = data.get("mensagem")
    if not msg:
        return jsonify({"resposta": "Informe uma mensagem valida para o agente."}), 400
    
    try:

        # Processar histórico (se houver)
        # O frontend envia: [{'pergunta': '...', 'resposta': '...'}, ...]
        history_list = []
        historico = data.get("historico", [])
        
        if historico:
            for h in historico:
                if h.get('pergunta'):
                    history_list.append(types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=h['pergunta'])]
                    ))
                if h.get('resposta'):
                    history_list.append(types.Content(
                        role="model",
                        parts=[types.Part.from_text(text=h['resposta'])]
                    ))

        data_atual_str = datetime.now().strftime("%d/%m/%Y")
        prompt_dinamico = f"{SYSTEM_PROMPT}\n\n[CONTEXTO TEMPORAL]\nA data de hoje é {data_atual_str}. Considere essa data como o presente. Datas do ano atual (ex: 2026) estão no presente ou passado e são válidas. Não recuse requisições informando que são datas futuras se o ano/mês for igual ou anterior ao atual."

        # Configuração EXPLÍCITA para forçar uso de tools
        config = types.GenerateContentConfig(
            system_instruction=prompt_dinamico,
            tools=ferramentas,
            temperature=0.1, # Temperatura baixa ajuda a executar comandos
            automatic_function_calling=types.AutomaticFunctionCallingConfig(
                disable=False, 
                maximum_remote_calls=3
            )
        )

        max_retries = 3
        base_delay = 2
        
        for attempt in range(max_retries):
            try:
                chat_session = get_gemini_client().chats.create(
                    model="gemini-2.5-flash",
                    history=history_list,
                    config=config
                )
                response = chat_session.send_message(msg)
                break  # Sucesso, sai do loop
            except APIError as e:
                # O Google GenAI SDK envolve erros HTTP em APIError
                # Precisamos checar se é um erro 429 Resource Exhausted
                if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                    if attempt < max_retries - 1:
                        sleep_time = base_delay * (2 ** attempt) + random.uniform(0, 1)
                        print(f"⚠️ [API Gemini] Rate limit (429) excedido. Tentando novamente em {sleep_time:.2f}s (Tentativa {attempt + 1}/{max_retries})...")
                        time.sleep(sleep_time)
                        continue
                # Se não for 429 ou acabaram as tentativas, repassa o erro
                raise e

        # Recupera texto final
        res_text = response.text if response.text else ""

        # Fallback se vier partido
        if not res_text and response.candidates:
             for p in response.candidates[0].content.parts:
                 if p.text: res_text += p.text

        # --- LÓGICA DE INJEÇÃO DE IMAGEM (VERSÃO ROBUSTA - JSON SEPARADO) ---
        img_b64 = None
        global ultima_imagem_base64
        
        # Se temos uma imagem na memória
        if ultima_imagem_base64:
             # Se o modelo usou a tag, ou se apenas decidimos mandar sempre que houver imagem gerada recentemente
             # Vamos assumir que se tem imagem, mandamos.
             img_b64 = ultima_imagem_base64
             ultima_imagem_base64 = None # Consumir
             
        # Limpa a tag do texto para não ficar feio
        res_text = res_text.replace('[GRAFICO_AQUI]', '')

        return jsonify({
            "resposta": res_text,
            "imagem_base64": img_b64
        })

    except Exception as e:
        print(f"ERRO CRÍTICO: {e}")
        # Retorna uma mensagem amigável para o usuário caso o 429 persista mesmo após retentativas
        if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
             return jsonify({"resposta": "Desculpe, a nossa IA (Gemini) está recebendo muitas requisições no momento e atingiu o limite (Rate Limit 429). Por favor, aguarde alguns instantes e tente novamente."}), 500
        return jsonify({"resposta": f"Erro: {e}"}), 500

