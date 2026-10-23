import requests

API_BASE_URL = "https://atendimento-mds.centralit.com.br/api"

class AuthService:
    @staticmethod
    def login_and_get_user(name: str, password: str):
        """
        Realiza login na API externa e retorna os dados do usuário.
        """
        try:
            # 1. Fazer login e obter token
            login_url = f"{API_BASE_URL}/auth/local"
            payload = {"name": name, "password": password}
            headers = {"Content-Type": "application/json"}

            login_response = requests.post(login_url, json=payload, headers=headers)

            if login_response.status_code != 200:
                return None, f"Erro no login: {login_response.text}"

            login_data = login_response.json()
            jwt_token = login_data.get("token")

            if not jwt_token:
                return None, "Token JWT não retornado pela API externa."

            user_id = login_data.get("id")
            if not user_id:
                return None, "ID de usuário não encontrado no retorno do login."

            # 2. Buscar dados do usuário
            user_url = f"{API_BASE_URL}/users/{user_id}"
            user_headers = {
                "Authorization": f"Bearer {jwt_token}",
                "Content-Type": "application/json"
            }

            user_response = requests.get(user_url, headers=user_headers)

            if user_response.status_code != 200:
                return None, f"Erro ao buscar usuário: {user_response.text}"

            return user_response.json(), None

        except Exception as e:
            return None, str(e)
