"""
Criação e Inicialização Idempotente do Esquema do WFM Independente no TiDB Cloud.
Suporta dialetos PostgreSQL e MySQL.
"""

from typing import List, Dict, Any
from database.connection import connection_manager


def get_schema_statements(protocol: str) -> List[str]:
    is_pg = protocol.lower().startswith("postgres")

    pk_auto = "SERIAL PRIMARY KEY" if is_pg else "INT AUTO_INCREMENT PRIMARY KEY"
    ts_type = "TIMESTAMP" if is_pg else "DATETIME"
    ts_default_now = "TIMESTAMP DEFAULT CURRENT_TIMESTAMP" if is_pg else "DATETIME DEFAULT CURRENT_TIMESTAMP"
    bool_type = "BOOLEAN"
    bool_true = "TRUE"
    bool_false = "FALSE"

    statements = [
        # 1. Usuários do Sistema
        f"""
        CREATE TABLE IF NOT EXISTS usuarios (
            id {pk_auto},
            nome VARCHAR(100) NOT NULL,
            login VARCHAR(50) UNIQUE NOT NULL,
            senha VARCHAR(255) NOT NULL,
            perfil VARCHAR(100),
            equipe_filtro VARCHAR(100),
            matricula VARCHAR(50) UNIQUE,
            created {ts_default_now},
            updated {ts_default_now},
            primeiro_login {bool_type} DEFAULT {bool_true},
            codigo_verificacao VARCHAR(50),
            force_reset {bool_type} DEFAULT {bool_false}
        );
        """,

        # 2. Filas de Telefonia
        f"""
        CREATE TABLE IF NOT EXISTS filas_telefonia (
            id INT NOT NULL,
            servidor VARCHAR(50) NOT NULL DEFAULT 'MDS',
            name VARCHAR(255),
            description VARCHAR(255),
            strategy VARCHAR(50),
            type VARCHAR(50),
            timeout INT DEFAULT 60,
            paused INT DEFAULT 0,
            loggedindb INT DEFAULT 0,
            loggedin INT DEFAULT 0,
            available INT DEFAULT 0,
            waiting INT DEFAULT 0,
            talking INT DEFAULT 0,
            busy INT DEFAULT 0,
            inuse INT DEFAULT 0,
            invalid INT DEFAULT 0,
            notinuse INT DEFAULT 0,
            onhold INT DEFAULT 0,
            ringing INT DEFAULT 0,
            ringinuse INT DEFAULT 0,
            unavailable INT DEFAULT 0,
            unknown INT DEFAULT 0,
            abandoned INT DEFAULT 0,
            answered INT DEFAULT 0,
            sumbillable BIGINT DEFAULT 0,
            sumholdtime BIGINT DEFAULT 0,
            total INT DEFAULT 0,
            atualizado_em {ts_default_now},
            PRIMARY KEY (id, servidor)
        );
        """,

        # 3. Funcionários / Operadores
        f"""
        CREATE TABLE IF NOT EXISTS funcionarios (
            id {pk_auto},
            matricula VARCHAR(20) UNIQUE NOT NULL,
            cpf VARCHAR(14) UNIQUE,
            status_atual VARCHAR(20) DEFAULT 'Ativo',
            nome_completo VARCHAR(100) NOT NULL,
            cargo VARCHAR(50),
            celula VARCHAR(50),
            canal VARCHAR(100),
            equipe VARCHAR(50),
            turma_treinamento VARCHAR(30),
            supervisor VARCHAR(100),
            coordenador VARCHAR(100),
            horario_entrada TIME,
            horario_saida TIME,
            carga_horaria VARCHAR(10),
            rg VARCHAR(20),
            orgao_emissor VARCHAR(20),
            data_emissao_rg DATE,
            data_nascimento DATE,
            genero VARCHAR(20),
            nome_mae VARCHAR(100),
            pcd {bool_type} DEFAULT {bool_false},
            telefone VARCHAR(20),
            escolaridade VARCHAR(50),
            curso_superior VARCHAR(100),
            data_admissao DATE,
            pis VARCHAR(20),
            data_desligamento DATE,
            vencimento_exp_45 DATE,
            vencimento_exp_90 DATE,
            inicio_afastamento DATE,
            previsao_retorno DATE,
            email_institucional VARCHAR(100),
            email_robysson VARCHAR(100),
            login_rede VARCHAR(50),
            login_xcally VARCHAR(50),
            login_sgd VARCHAR(50),
            queue TEXT,
            criado_em {ts_default_now},
            atualizado_em {ts_default_now}
        );
        """,

        # 4. Dimensionamento de Pausas (Cabeçalho)
        f"""
        CREATE TABLE IF NOT EXISTS dimensionamento_pausas (
            id {pk_auto},
            mes_referencia VARCHAR(20),
            ano_referencia VARCHAR(4),
            vq VARCHAR(50),
            canal VARCHAR(50),
            aplicado {bool_type} DEFAULT {bool_false},
            data_geracao {ts_default_now}
        );
        """,

        # 5. Detalhes de Pausas (Por Colaborador / Matrícula)
        f"""
        CREATE TABLE IF NOT EXISTS dimensionamento_pausas_detalhes (
            id {pk_auto},
            dimensionamento_id INT,
            matricula VARCHAR(20),
            colaborador VARCHAR(100),
            vq VARCHAR(50),
            canal VARCHAR(50),
            supervisor VARCHAR(100),
            coordenador VARCHAR(100),
            entrada_escala TIME,
            saida_escala TIME,
            pausa_1 TIME,
            lanche TIME,
            pausa_2 TIME,
            data_geracao {ts_default_now},
            origem_registro VARCHAR(50) DEFAULT 'SISTEMA',
            observacao VARCHAR(255)
        );
        """,

        # 6. Relatório de Chamadas Sintéticas
        f"""
        CREATE TABLE IF NOT EXISTS calls_report (
            id_bd {pk_auto},
            id BIGINT,
            type VARCHAR(50),
            uniqueid VARCHAR(100) UNIQUE,
            calleridnum VARCHAR(50),
            calleridname VARCHAR(100),
            queue VARCHAR(100),
            queuecallerjoinat {ts_type},
            queuecallerleaveat {ts_type},
            position INT,
            count INT,
            queuecallerabandon {bool_type},
            queuecallerabandonat {ts_type},
            queuecallercomplete {bool_type},
            queuecallercompleteat {ts_type},
            queuecallerexit {bool_type},
            queuecallerexitat {ts_type},
            queuecallerexitreason VARCHAR(100),
            originalposition INT,
            channel VARCHAR(150),
            holdtime INT,
            mohtime INT,
            assigned {bool_type},
            lastassignedto VARCHAR(100),
            disposition VARCHAR(50),
            createdat {ts_default_now},
            updatedat {ts_default_now}
        );
        """,

        # 7. Histórico de Login de Agentes
        f"""
        CREATE TABLE IF NOT EXISTS historico_login (
            id {pk_auto},
            id_agente INT NOT NULL,
            servidor VARCHAR(50),
            fullname VARCHAR(255),
            email VARCHAR(200),
            matricula VARCHAR(50),
            supervisor VARCHAR(200),
            coordenador VARCHAR(200),
            login_at {ts_type} NOT NULL,
            logout_at {ts_type},
            criado_em {ts_default_now}
        );
        """,

        # 8. Linha do Tempo de Estados dos Agentes
        f"""
        CREATE TABLE IF NOT EXISTS historico_estados_timeline (
            id {pk_auto},
            id_agente INT NOT NULL,
            fullname VARCHAR(255),
            matricula VARCHAR(50),
            servidor VARCHAR(50),
            status_geral VARCHAR(50) NOT NULL,
            tipo_pausa VARCHAR(100),
            motivo_pausa VARCHAR(255),
            inicio_estado {ts_type} NOT NULL,
            fim_estado {ts_type},
            duracao_segundos INT,
            criado_em {ts_default_now}
        );
        """,

        # 9. Permissões de Perfil
        f"""
        CREATE TABLE IF NOT EXISTS permissoes_perfil (
            id {pk_auto},
            perfil VARCHAR(100) NOT NULL,
            permissao VARCHAR(100) NOT NULL,
            subpermissao VARCHAR(100) DEFAULT '',
            permitido {bool_type} DEFAULT {bool_true}
        );
        """,

        # 10. Sessões Autenticadas de Usuário
        f"""
        CREATE TABLE IF NOT EXISTS sessoes_usuario (
            id VARCHAR(36) PRIMARY KEY,
            legacy_log_id INT UNIQUE,
            usuario_id INT NOT NULL,
            token_hash VARCHAR(64) UNIQUE,
            criada_em {ts_default_now},
            ultima_atividade_em {ts_default_now},
            encerrada_em {ts_type},
            status VARCHAR(20) DEFAULT 'active',
            motivo_encerramento VARCHAR(100),
            ip_criacao VARCHAR(45),
            user_agent VARCHAR(255),
            login VARCHAR(50) NOT NULL,
            matricula VARCHAR(50),
            nome VARCHAR(100) NOT NULL,
            perfil VARCHAR(100),
            created_at {ts_default_now},
            updated_at {ts_default_now}
        );
        """,

        # 11. Férias dos Funcionários
        f"""
        CREATE TABLE IF NOT EXISTS funcionarios_ferias (
            id {pk_auto},
            matricula VARCHAR(20) NOT NULL,
            codigo_dp VARCHAR(50),
            contrato VARCHAR(50),
            nome_completo VARCHAR(100),
            num_chamado VARCHAR(50),
            data_admissao DATE,
            aquisicao VARCHAR(50),
            limite DATE,
            abono VARCHAR(5),
            dias_abono INT,
            decimo_terceiro VARCHAR(5),
            periodo VARCHAR(50),
            inicio_ferias DATE,
            fim_ferias DATE,
            total_dias INT,
            retorno DATE,
            supervisor VARCHAR(100),
            coordenador VARCHAR(100),
            canal VARCHAR(100),
            celula VARCHAR(50),
            status_atual VARCHAR(50),
            data_registro {ts_default_now},
            update_at {ts_default_now}
        );
        """,

        # 12. Afastamentos
        f"""
        CREATE TABLE IF NOT EXISTS funcionarios_afastados (
            id {pk_auto},
            matricula VARCHAR(20) NOT NULL,
            nome_completo VARCHAR(100),
            supervisor VARCHAR(100),
            coordenador VARCHAR(100),
            celula VARCHAR(50),
            canal VARCHAR(100),
            motivo VARCHAR(255),
            data_inicio_afastamento DATE,
            data_previsao_retorno DATE,
            data_retorno DATE,
            observacao TEXT,
            ativo {bool_type} DEFAULT {bool_true},
            created_at {ts_default_now},
            updated_at {ts_default_now}
        );
        """,

        # 13. Desligamentos
        f"""
        CREATE TABLE IF NOT EXISTS funcionarios_desligados (
            id {pk_auto},
            matricula VARCHAR(20) NOT NULL,
            nome_completo VARCHAR(100),
            supervisor VARCHAR(100),
            coordenador VARCHAR(100),
            celula VARCHAR(50),
            canal VARCHAR(100),
            data_demissao DATE,
            observacao TEXT,
            created_at {ts_default_now}
        );
        """,

        # 14. Aquisições de Férias
        f"""
        CREATE TABLE IF NOT EXISTS funcionarios_ferias_aquisicao (
            id {pk_auto},
            matricula VARCHAR(20) NOT NULL,
            periodo_inicio DATE,
            periodo_fim DATE,
            periodo_aquisitivo VARCHAR(50),
            concessivo_fim DATE,
            saldo_dias INT DEFAULT 30,
            status VARCHAR(50) DEFAULT 'Aberto',
            observacao VARCHAR(255),
            created_at {ts_default_now},
            update_at {ts_default_now}
        );
        """,

        # 15. Solicitações de Troca Definitiva
        f"""
        CREATE TABLE IF NOT EXISTS solicitacoes_troca_definitiva (
            id {pk_auto},
            matricula_solicitante VARCHAR(20) NOT NULL,
            matricula_cedente VARCHAR(20) NOT NULL,
            dimensionamento_id INT,
            status VARCHAR(30) DEFAULT 'PENDENTE_COORDENACAO',
            responsavel_solicitacao VARCHAR(100),
            responsavel_coordenacao VARCHAR(100),
            responsavel_trafego VARCHAR(100),
            motivo_reprovacao TEXT,
            observacao TEXT,
            data_solicitacao {ts_default_now},
            data_decisao_coordenacao {ts_type},
            data_decisao_trafego {ts_type}
        );
        """
    ]

    return statements


def init_schema(manager=None) -> Dict[str, Any]:
    """Aplica o esquema inicial no banco TiDB configurado de forma idempotente."""
    mgr = manager or connection_manager
    protocol = mgr.config.protocol
    statements = get_schema_statements(protocol)

    conn = mgr.get_raw_connection()
    cursor = conn.cursor()
    applied = 0

    try:
        for stmt in statements:
            cleaned = stmt.strip()
            if cleaned:
                cursor.execute(cleaned)
                applied += 1
        conn.commit()
        return {
            "success": True,
            "statements_applied": applied,
            "protocol": protocol,
            "error": None
        }
    except Exception as e:
        conn.rollback()
        return {
            "success": False,
            "statements_applied": applied,
            "protocol": protocol,
            "error": str(e)
        }
    finally:
        cursor.close()
        conn.close()
