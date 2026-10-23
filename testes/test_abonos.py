import requests
import json

BASE_URL = "http://localhost:5001/api"

def test_criar_abono_global_nao_dev():
    print("Testando: Criar abono Global com perfil não-dev...")
    payload = {
        "indicador": "Teste",
        "abrangencia": "Global",
        "data_inicio": "2024-04-02",
        "data_fim": "2024-04-03",
        "motivo": "Teste",
        "perfil_usuario_editor": "Supervisor",
        "nome_usuario_editor": "Joao Silva"
    }
    r = requests.post(f"{BASE_URL}/abonos", json=payload)
    print(f"Status: {r.status_code}, Resposta: {r.json()}")

def test_criar_abono_global_dev():
    print("\nTestando: Criar abono Global com perfil dev...")
    payload = {
        "indicador": "Aderência",
        "abrangencia": "Global",
        "data_inicio": "2024-04-02",
        "data_fim": "2024-04-03",
        "motivo": "Teste Global",
        "perfil_usuario_editor": "dev",
        "nome_usuario_editor": "Dev User"
    }
    r = requests.post(f"{BASE_URL}/abonos", json=payload)
    print(f"Status: {r.status_code}, Resposta: {r.json()}")
    return r.json().get('id')

def test_aprovar_abono(abono_id):
    print(f"\nTestando: Aprovar abono {abono_id} com perfil dev...")
    payload = {
        "perfil_usuario_editor": "dev",
        "nome_usuario_editor": "Dev User"
    }
    r = requests.patch(f"{BASE_URL}/abonos/{abono_id}/aprovar", json=payload)
    print(f"Status: {r.status_code}, Resposta: {r.json()}")

def test_listar_abonos():
    print("\nTestando: Listar abonos...")
    r = requests.get(f"{BASE_URL}/abonos")
    print(f"Status: {r.status_code}, Contagem: {len(r.json())}")

if __name__ == "__main__":
    try:
        test_criar_abono_global_nao_dev()
        abono_id = test_criar_abono_global_dev()
        if abono_id:
            test_aprovar_abono(abono_id)
        test_listar_abonos()
    except Exception as e:
        print(f"Erro ao conectar com o servidor: {e}")
