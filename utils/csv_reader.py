# utils/csv_reader.py

import os
import csv

# Define o diretório base onde os arquivos de dados estão localizados.
# Assumimos que a pasta 'data' está no mesmo nível do seu projeto principal.
BASE_DATA_PATH = os.path.join(os.getcwd(), 'data')

def read_csv_file_to_dict_list(file_path_relative_to_data: str) -> tuple[list | None, str | None]:
    """
    Lê um arquivo CSV e converte cada linha em um dicionário.

    Args:
        file_path_relative_to_data (str): O caminho do arquivo CSV, relativo à pasta 'data'.

    Returns:
        tuple[list | None, str | None]: Um par (lista_de_dicionarios, mensagem_de_erro_ou_None).
    """
    # Monta o caminho completo do arquivo
    full_path = os.path.join(BASE_DATA_PATH, file_path_relative_to_data)
    
    # Adiciona o caminho específico de onde o script de coleta salva os dados
    # Ex: 'data/fila/mds/realtime_curvas/generalista_realtime_curva.csv'
    
    if not os.path.exists(full_path):
        return None, f"Arquivo CSV não encontrado em: {full_path}"

    dados = []
    
    # O delimitador é ';' conforme definimos no script de coleta.
    DELIMITER = ';'

    try:
        with open(full_path, 'r', newline='', encoding='utf-8') as csvfile:
            # Usa csv.DictReader para ler o CSV diretamente como dicionários
            reader = csv.DictReader(csvfile, delimiter=DELIMITER)
            
            # Adiciona cada linha (dicionário) à lista de dados
            for row in reader:
                dados.append(row)
                
        return dados, None

    except Exception as e:
        return None, f"Erro ao processar o arquivo CSV '{file_path_relative_to_data}': {str(e)}"

# Nota: Certifique-se de que o caminho BASE_DATA_PATH está correto para sua estrutura de projeto.