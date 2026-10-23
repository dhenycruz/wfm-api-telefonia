from utils.json_storage import read_json_file
from utils.csv_reader import read_csv_file_to_dict_list

class Service:
    @staticmethod
    def obter_dados_por_arquivo(file_path: str) -> tuple[dict | list, str | None]:
        """Obtém dados de um arquivo JSON específico.

        Args:
            file_path (str): O caminho do arquivo JSON, relativo à pasta 'data'.

        Returns:
            tuple[dict | list, str | None]: Um par (dados, mensagem_de_erro_ou_None).
        """
        dados = read_json_file(file_path)
        if dados is not None:
            return dados, None
        return {}, f"Dados do arquivo '{file_path}' não encontrados ou inválidos."

    @staticmethod
    def obter_dados_csv_historico(file_path_relative_to_data: str) -> tuple[list, str | None]:
        """
        Obtém o histórico de dados de um arquivo CSV, convertendo-o em lista de dicionários (JSON).
        
        Args:
            file_path_relative_to_data (str): O caminho do arquivo CSV, relativo à pasta 'data'.

        Returns:
            tuple[list, str | None]: Um par (lista_de_dados, mensagem_de_erro_ou_None).
        """
        # Chama a função utilitária para leitura de CSV
        dados, erro = read_csv_file_to_dict_list(file_path_relative_to_data)
        
        if erro:
            return [], erro
        
        if dados:
            return dados, None
            
        return [], f"Dados do histórico CSV em '{file_path_relative_to_data}' estão vazios."