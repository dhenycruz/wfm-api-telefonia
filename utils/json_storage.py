import json
import os

# Define a pasta raiz onde os dados são armazenados
DATA_FOLDER = "data"

def read_json_file(file_path: str):
    """
    Lê um arquivo JSON de forma segura.

    Args:
        file_path (str): O caminho para o arquivo JSON, relativo à pasta 'data'.

    Returns:
        dict | list | None: O conteúdo do JSON se o arquivo existir e for válido,
                            caso contrário, retorna None.
    """
    full_path = os.path.join(DATA_FOLDER, file_path)
    try:
        with open(full_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None