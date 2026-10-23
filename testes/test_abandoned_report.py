
import requests
import json
from datetime import datetime, timedelta

BASE_URL = "http://localhost:5001/api"  # Corrected port and prefix based on app.py

def test_abandoned_report_default():
    """Testa a rota sem parâmetros (deve retornar dados de hoje)"""
    print("\n--- Testando rota sem parâmetros (Default: Hoje) ---")
    try:
        response = requests.get(f"{BASE_URL}/reports-abandoned-day")
        if response.status_code == 200:
            data = response.json()
            print("Sucesso! Dados recebidos.")
            print(f"Total de registros: {data.get('count', 0)}")
            print(f"Abandonos < 30s: {data.get('abandonos_menos_30s', 0)}")
        else:
            print(f"Erro: Status {response.status_code}")
            print(response.text)
    except Exception as e:
        print(f"Falha na requisição: {e}")

def test_abandoned_report_with_dates():
    """Testa a rota com intervalo de datas"""
    print("\n--- Testando rota com datas (Últimos 30 dias) ---")
    
    end_date = datetime.now()
    start_date = end_date - timedelta(days=30)
    
    params = {
        "data_inicio": start_date.strftime("%Y-%m-%d"),
        "data_fim": end_date.strftime("%Y-%m-%d")
    }
    
    print(f"Parâmetros: {params}")
    
    try:
        response = requests.get(f"{BASE_URL}/reports-abandoned-day", params=params)
        if response.status_code == 200:
            data = response.json()
            print("Sucesso! Dados recebidos.")
            print(f"Total de registros: {data.get('count', 0)}")
            print(f"Abandonos < 30s: {data.get('abandonos_menos_30s', 0)}")
            
            # Verificação básica se os dados parecem corretos (opcional)
            if data.get('rows'):
                first_row = data['rows'][0]
                print(f"Exemplo de registro: Data Join {first_row.get('queuecallerjoinAt')}")
        else:
            print(f"Erro: Status {response.status_code}")
            print(response.text)
    except Exception as e:
        print(f"Falha na requisição: {e}")

if __name__ == "__main__":
    # Certifique-se de que a API está rodando antes de executar este teste
    test_abandoned_report_default()
    test_abandoned_report_with_dates()
