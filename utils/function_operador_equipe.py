import pandas as pd
import json
import glob
import os

# --- Configurações dos arquivos ---

CSV_FILE_PATH = 'Coord.csv'

# 1. DEFINIÇÃO DOS CAMINHOS JSON (Incluindo o Offline)
JSON_FILE_MDS_PATH = 'data/agents/mds/agents_geral_mds.json'
JSON_FILE_MDS_OFFLINE_PATH = 'data/agents/mds/agents_geral_offline_mds.json'
JSON_FILE_MESP_PATH = 'data/agents/mesp/agents_geral_mesp.json'
JSON_FILE_MESP_OFFLINE_PATH = "data/agents/mesp/agents_geral_offline_mesp.json"

JSON_PATHS_TO_LOAD = [JSON_FILE_MDS_PATH, JSON_FILE_MESP_PATH, JSON_FILE_MDS_OFFLINE_PATH]

JSON_ROWS_KEY = 'rows'
USUARIO_KEY_NO_JSON = 'fullname' # Chave no JSON que deve bater com o 'COLABORADOR'

# Colunas CSV
COLABORADOR_COL = 'COLABORADOR'
SUPERVISOR_COL = 'SUPERVISOR'
CORD_COL = 'Coord'
MATRICULA_COL = 'MATRICULA'
CELULA_COL = 'CELULA'
FUNCAO_COL = 'FUNCAO'
HORARIO_COL = 'HORARIO'

def carregar_e_mesclar_dados():
    print("Iniciando processamento filtrado pela base CSV...")

    # --- 1. Mapeamento CSV (Base de Filtro) ---
    colaborador_map = {}
    required_cols = [COLABORADOR_COL, SUPERVISOR_COL, CORD_COL, MATRICULA_COL, CELULA_COL, FUNCAO_COL, HORARIO_COL]
    
    try:
        df_coord = pd.read_csv(CSV_FILE_PATH, sep=';', encoding='utf-8-sig')
        df_coord.columns = df_coord.columns.str.strip()

        for col in required_cols:
            if col not in df_coord.columns:
                print(f"❌ ERRO: Coluna '{col}' não encontrada no CSV.")
                return None

        for _, row in df_coord.iterrows():
            nome = str(row[COLABORADOR_COL]).strip()
            colaborador_map[nome] = {
                'fullname': nome,
                'matricula': str(row[MATRICULA_COL]).strip(),
                'supervisor': str(row[SUPERVISOR_COL]).lstrip(),
                'coordenacao': str(row[CORD_COL]).strip(),
                'celula': str(row[CELULA_COL]).strip(),
                'funcao': str(row[FUNCAO_COL]).strip(),
                'horario': str(row[HORARIO_COL]).strip(),
                'status': 'Desconectado - JSON', # Status padrão para quem não for achado nos JSONs
                'state': 'offline'
            }
    except Exception as e:
        print(f"❌ ERRO ao carregar o CSV: {e}")
        return None

    # --- 2. Carregar Dados de Monitoramento (MDS/MESP/OFFLINE) ---
    monitoramento_data = {}
    json_files = []
    for p in JSON_PATHS_TO_LOAD:
        json_files.extend(glob.glob(p))

    for json_path in json_files:
        try:
            with open(json_path, mode='r', encoding='utf-8') as f:
                data = json.load(f)
                for row in data.get(JSON_ROWS_KEY, []):
                    nome_json = row.get(USUARIO_KEY_NO_JSON, "").strip()
                    if nome_json:
                        # Armazena o objeto completo usando o nome como chave
                        monitoramento_data[nome_json] = row
        except Exception as e:
            print(f"⚠️ Aviso: Erro ao ler {json_path}: {e}")

    # --- 3. Mesclagem Restritiva ao CSV ---
    # Aqui garantimos que só retornamos quem está no CSV
    colaboradores_finais = []
    
    for nome_csv, info_csv in colaborador_map.items():
        if nome_csv in monitoramento_data:
            # Se achou no monitoramento, mescla os dados técnicos com os do CSV
            dados_completos = monitoramento_data[nome_csv].copy()
            dados_completos.update(info_csv) # Sobrescreve com infos oficiais do CSV
            colaboradores_finais.append(dados_completos)
        else:
            # Se não achou no monitoramento, adiciona apenas com dados do CSV (e status offline padrão)
            colaboradores_finais.append(info_csv)

    resultado_final = {
        'count': len(colaboradores_finais),
        'rows': colaboradores_finais
    }

    print(f"✅ Processamento concluído. Retornados {len(colaboradores_finais)} operadores baseados no CSV.")
    return resultado_final

if __name__ == '__main__':
    resultado = carregar_e_mesclar_dados() 
    if resultado:
        with open('resultado_mesclado.json', 'w', encoding='utf-8') as outfile:
            json.dump(resultado, outfile, ensure_ascii=False, indent=4)
        print("✅ Resultado salvo em 'resultado_mesclado.json'")
