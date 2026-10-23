"""
Script de Super-Seed Comercial Determinístico para Demonstração do WFM Independente (Avlis Workforce).
Popula todas as tabelas do TiDB Cloud de forma 100% idempotente e com nomenclatura corporativa White-Label.
"""

import json
import random
from datetime import datetime, date, time, timedelta
from typing import Dict, Any, List
from werkzeug.security import generate_password_hash

import os
import sys
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from database.config import config
from database.connection import connection_manager


SEED_NUMBER = 20261022
REF_DATE = date(2026, 10, 22)


def run_deterministic_seed(manager=None) -> Dict[str, Any]:
    mgr = manager or connection_manager
    conn = mgr.get_raw_connection()
    cursor = conn.cursor()
    rng = random.Random(SEED_NUMBER)

    counts = {
        "usuarios": 0,
        "filas": 0,
        "filas_multimeios": 0,
        "filas_chat": 0,
        "operadores": 0,
        "ferias": 0,
        "aquisicoes_ferias": 0,
        "afastados": 0,
        "desligados": 0,
        "erlang": 0,
        "erlang_detalhes": 0,
        "dimensionamento_cabecalho": 0,
        "dimensionamento_detalhes": 0,
        "trocas_temporarias": 0,
        "trocas_definitivas": 0,
        "curvas_historicas": 0,
        "chamadas": 0,
        "historico_logins": 0,
        "estados_timeline": 0,
        "ocorrencias": 0,
        "tickets": 0,
        "abonos": 0,
        "campanhas": 0,
    }

    try:
        # =============================================================
        # 1. USUÁRIOS DO SISTEMA (Idempotente)
        # =============================================================
        admin_pwd_hash = generate_password_hash(config.admin_password, method="pbkdf2:sha256")
        usuarios_demo = [
            ("Administrador Demo WFM", "admin.demo", "admin", "TODAS", "ADM0001"),
            ("Coordenadora Camila Silva", "coord.camila", "coordenacao", "TODAS", "CRD0001"),
            ("Supervisor Roberto Alfa", "sup.roberto", "supervisor", "Supervisor Roberto Alfa", "SUP0001"),
            ("Supervisora Juliana Beta", "sup.juliana", "supervisor", "Supervisora Juliana Beta", "SUP0002"),
            ("Analista Carlos Tráfego", "trafego.carlos", "planejamento_trafego", "TODAS", "TRF0001"),
        ]

        for unome, ulogin, uperfil, uequipe, umat in usuarios_demo:
            cursor.execute("SELECT id FROM usuarios WHERE login = %s", (ulogin,))
            if cursor.fetchone():
                cursor.execute("""
                    UPDATE usuarios
                    SET nome = %s, senha = %s, perfil = %s, equipe_filtro = %s, primeiro_login = FALSE, updated = CURRENT_TIMESTAMP
                    WHERE login = %s
                """, (unome, admin_pwd_hash, uperfil, uequipe, ulogin))
            else:
                cursor.execute("SELECT id FROM usuarios WHERE matricula = %s", (umat,))
                if not cursor.fetchone():
                    cursor.execute("""
                        INSERT INTO usuarios (nome, login, senha, perfil, equipe_filtro, matricula, primeiro_login)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (unome, ulogin, admin_pwd_hash, uperfil, uequipe, umat, False))
            counts["usuarios"] += 1

        cursor.execute("SELECT id FROM usuarios WHERE login = 'admin.demo'")
        admin_user_row = cursor.fetchone()
        admin_user_id = admin_user_row[0] if admin_user_row else 1

        # =============================================================
        # 2. FILAS DE TELEFONIA, MULTIMEIOS E CHAT
        # =============================================================
        cursor.execute("DELETE FROM filas_telefonia")
        filas_telefonia_data = [
            # (id, servidor, name, description, strategy, type, timeout, paused, loggedindb, loggedin, available, waiting, talking, abandoned, answered, sumbillable, sumholdtime, total)
            (101, "MDS", "Atendimento N1", "Atendimento N1", "rrmemory", "voice", 60, 2, 18, 16, 5, 1, 9, 28, 642, 141240, 9630, 670),
            (102, "MDS", "Suporte Técnico N2", "Suporte Técnico N2", "leastrecent", "voice", 90, 1, 10, 9, 3, 0, 5, 9, 245, 78400, 3675, 254),
            (103, "MDS", "Retenção & Fidelização", "Retenção & Fidelização", "rrmemory", "voice", 60, 1, 8, 7, 2, 0, 4, 6, 178, 51620, 2314, 184),
            (104, "MDS", "Relacionamento VIP", "Relacionamento VIP", "leastrecent", "voice", 60, 1, 6, 5, 2, 0, 2, 3, 132, 36960, 1452, 135),
            (105, "MDS", "Cobrança & Ativo", "Cobrança & Ativo", "rrmemory", "voice", 60, 0, 5, 4, 2, 0, 2, 4, 115, 24150, 1150, 119),
            (201, "MESP", "Comercial & Expansão", "Comercial & Expansão", "rrmemory", "voice", 60, 1, 7, 6, 2, 0, 3, 5, 156, 37440, 1872, 161),
        ]
        for row in filas_telefonia_data:
            cursor.execute("""
                INSERT INTO filas_telefonia (
                    id, servidor, name, description, strategy, type, timeout,
                    paused, loggedindb, loggedin, available, waiting, talking,
                    busy, inuse, invalid, notinuse, onhold, ringing, ringinuse, unavailable, unknown,
                    abandoned, answered, sumbillable, sumholdtime, total, atualizado_em
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, 0, %s, 1, 0, 0, 1, 0,
                    %s, %s, %s, %s, %s, CURRENT_TIMESTAMP
                )
            """, (
                row[0], row[1], row[2], row[3], row[4], row[5], row[6],
                row[7], row[8], row[9], row[10], row[11], row[12],
                row[12], row[12], row[10],
                row[13], row[14], row[15], row[16], row[17]
            ))
            counts["filas"] += 1

        cursor.execute("DELETE FROM filas_multimeios")
        filas_multi_data = [
            (301, "MDS", "MDS_Fila_WhatsApp", "WhatsApp Atendimento N1", 120, "leastrecent", 2, 12, 10, 8, 1),
            (302, "MDS", "MDS_Fila_Telegram", "Telegram Atendimento N1", 120, "leastrecent", 1, 10, 8, 7, 0),
            (303, "MDS", "MDS_Fila_WhatsApp_Help_Desk", "WhatsApp Suporte N2", 120, "leastrecent", 1, 8, 7, 6, 0),
            (304, "MDS", "MDS_Fila_Telegram_Help_Desk", "Telegram Suporte N2", 120, "leastrecent", 1, 6, 5, 4, 0),
            (305, "MDS", "MDS_Fila_WhatApp_Ouvidoria", "WhatsApp Retenção", 120, "leastrecent", 1, 6, 5, 4, 0),
            (306, "MDS", "MDS_Fila_Telegram_Ouvidoria", "Telegram Retenção", 120, "leastrecent", 0, 5, 4, 4, 0),
            (307, "MDS", "MDS_Fila_Libras", "Backoffice & Triagem", 120, "leastrecent", 0, 4, 4, 4, 0),
        ]
        for row in filas_multi_data:
            cursor.execute("""
                INSERT INTO filas_multimeios (
                    id, servidor, name, description, timeout, strategy,
                    paused, loggedindb, loggedin, available, waiting, atualizado_em
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            """, row)
            counts["filas_multimeios"] += 1

        cursor.execute("DELETE FROM filas_chat")
        filas_chat_data = [
            (401, "MDS", "CHAT_ATENDIMENTO_N1", "WebChat Atendimento N1", 120, "leastrecent", 2, 12, 10, 8, 1),
            (402, "MDS", "CHAT_SUPORTE_N2", "WebChat Suporte Técnico N2", 120, "leastrecent", 1, 8, 6, 5, 0),
            (403, "MDS", "CHAT_RETENCAO", "WebChat Retenção & Fidelização", 120, "leastrecent", 1, 6, 5, 4, 0),
        ]
        for row in filas_chat_data:
            cursor.execute("""
                INSERT INTO filas_chat (
                    id, servidor, name, description, timeout, strategy,
                    paused, loggedindb, loggedin, available, waiting, atualizado_em
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            """, row)
            counts["filas_chat"] += 1

        # =============================================================
        # 3. COLABORADORES (42 registros: 30 Ativos, 3 Férias, 2 Afastados, 7 Desligados)
        # =============================================================
        equipes_info = [
            {
                "nome": "Equipe Alfa - Atendimento N1",
                "supervisor": "Supervisor Roberto Alfa",
                "coordenador": "Coordenadora Camila Silva",
                "celula": "Atendimento N1",
                "canal": "Receptivo",
                "queue": "Atendimento N1, MDS_Fila_WhatsApp, MDS_Fila_Telegram",
            },
            {
                "nome": "Equipe Beta - Suporte Técnico N2",
                "supervisor": "Supervisora Juliana Beta",
                "coordenador": "Coordenadora Camila Silva",
                "celula": "Suporte N2",
                "canal": "Multimeios",
                "queue": "Suporte Técnico N2, MDS_Fila_WhatsApp_Help_Desk, MDS_Fila_Telegram_Help_Desk",
            },
            {
                "nome": "Equipe Gamma - Retenção & VIP",
                "supervisor": "Supervisor Marcos Gamma",
                "coordenador": "Coordenador Fernando Costa",
                "celula": "Retenção",
                "canal": "Receptivo",
                "queue": "Retenção & Fidelização, Relacionamento VIP, MDS_Fila_WhatApp_Ouvidoria, MDS_Fila_Telegram_Ouvidoria",
            },
            {
                "nome": "Equipe Delta - Comercial & Digital",
                "supervisor": "Supervisora Juliana Beta",
                "coordenador": "Coordenador Fernando Costa",
                "celula": "Comercial & Expansão",
                "canal": "Multimeios",
                "queue": "Comercial & Expansão, Cobrança & Ativo, MDS_Fila_Libras",
            },
        ]

        nomes_ficticios = [
            # 1..30 (Originais)
            "Lucas Silva", "Mariana Santos", "Pedro Oliveira", "Beatriz Souza",
            "Gabriel Pereira", "Camila Lima", "Thiago Rodrigues", "Larissa Ferreira",
            "Felipe Alves", "Bruna Carvalho", "Rodrigo Costa", "Amanda Martins",
            "Guilherme Rocha", "Juliana Ribeiro", "Matheus Mendes", "Fernanda Barbosa",
            "Vinicius Castro", "Aline Cardoso", "Diego Gomes", "Renata Duarte",
            "Leonardo Teixeira", "Vanessa Dias", "Eduardo Ramos", "Carla Moreira",
            "Marcelo Freitas", "Daniela Monteiro", "Andre Nascimento", "Tatiane Moura",
            "Caio Farias", "Patricia Vieira",
            # 31..35 (Ativos adicionais para manter 30 ativos líquidos)
            "Rafael Azevedo", "Bianca Cavalcanti", "Henrique Peixoto", "Natália Correia", "Igor Batista",
            # 36..42 (7 Desligados históricos em 2026)
            "Otávio Cunha", "Priscila Moraes", "Fábio Siqueira", "Sabrina Neves",
            "Alexandre Pires", "Tainá Gonçalves", "Murilo Rezende"
        ]

        operadores_criados = []

        for idx, nome_base in enumerate(nomes_ficticios, start=1):
            mat = f"OP{idx:04d}"
            if idx <= 12:
                eq = equipes_info[0]
            elif idx <= 22:
                eq = equipes_info[1]
            elif idx <= 30:
                eq = equipes_info[2]
            else:
                eq = equipes_info[idx % 4]

            # Especialistas em índices específicos
            celula_op = eq["celula"]
            canal_op = eq["canal"]
            if idx in (10, 20, 30):
                celula_op = "Relacionamento VIP"
                canal_op = "Receptivo"
            elif idx in (13, 33):
                celula_op = "Backoffice & Triagem"
                canal_op = "Multimeios"
            elif idx in (19, 34):
                celula_op = "Omnichannel Digital"
                canal_op = "Multimeios"

            nome_completo = f"Operador Demo {idx:02d} - {nome_base}"
            cargo = "Operador de Atendimento I" if idx % 3 != 0 else "Operador de Atendimento II"
            if idx in (10, 20, 30):
                cargo = "Operador Especialista VIP"

            cpf_ficticio = f"000.000.{idx:03d}-{idx % 99:02d}"
            rg_ficticio = f"42.{idx:03d}.{idx * 3:03d}-{idx % 9}"
            pis_ficticio = f"204.{idx:05d}.82-{idx % 9}"
            email_ficticio = f"operador.{mat.lower()}@avlis-demo.com.br"
            login_rede = f"op.{nome_base.split()[0].lower()}{idx:02d}"
            telefone_ficticio = f"+55 11 99100-{idx:04d}"

            # Datas de admissão (incluindo recém-contratados nos últimos 15 dias para popular KPI)
            if idx in (31, 32, 33):
                dt_admissao = date(2026, 10, 8)
            elif idx in (34, 35):
                dt_admissao = date(2026, 9, 15)
            elif idx >= 36:
                dt_admissao = date(2024, (idx % 9) + 1, 10)
            else:
                dt_admissao = date(2024 + (idx % 2), ((idx * 2) % 12) + 1, min(28, (idx % 25) + 1))

            dt_nasc = date(1992 + (idx % 10), ((idx * 3) % 12) + 1, min(28, (idx % 27) + 1))
            exp_45 = dt_admissao + timedelta(days=45)
            exp_90 = dt_admissao + timedelta(days=90)

            # Turnos
            if idx % 3 == 1:
                h_entrada = time(8, 0)
                h_saida = time(14, 20)
                carga = "06:20"
                turno = "MANHA"
            elif idx % 3 == 2:
                h_entrada = time(14, 0)
                h_saida = time(20, 20)
                carga = "06:20"
                turno = "TARDE"
            else:
                h_entrada = time(9, 0)
                h_saida = time(17, 20)
                carga = "08:20"
                turno = "INTEGRAL"

            # Status cadastral
            status_atual = "Ativo"
            dt_deslig = None
            ini_afast = None
            prev_ret = None

            if idx in (26, 27, 28):
                status_atual = "FERIAS"
                ini_afast = date(2026, 10, 10)
                prev_ret = date(2026, 11, 9)
            elif idx in (29, 30):
                status_atual = "Afastado"
                ini_afast = date(2026, 10, 5)
                prev_ret = date(2026, 11, 20)
            elif idx >= 36:
                status_atual = "Desligado"
                mes_dem = 4 + (idx - 36)  # Abril (4) a Outubro (10) de 2026
                dt_deslig = date(2026, mes_dem, min(25, 10 + (idx - 36) * 2))

            cursor.execute("SELECT id FROM funcionarios WHERE matricula = %s", (mat,))
            row = cursor.fetchone()

            if row:
                cursor.execute("""
                    UPDATE funcionarios
                    SET status_atual = %s, nome_completo = %s, cargo = %s, celula = %s, canal = %s,
                        equipe = %s, supervisor = %s, coordenador = %s, horario_entrada = %s, horario_saida = %s,
                        carga_horaria = %s, rg = %s, orgao_emissor = 'SSP-SP', data_nascimento = %s,
                        genero = %s, escolaridade = 'Ensino Superior Completo', data_admissao = %s,
                        pis = %s, data_desligamento = %s, vencimento_exp_45 = %s, vencimento_exp_90 = %s,
                        inicio_afastamento = %s, previsao_retorno = %s, email_institucional = %s,
                        login_rede = %s, login_xcally = %s, queue = %s, telefone = %s, atualizado_em = CURRENT_TIMESTAMP
                    WHERE matricula = %s
                """, (
                    status_atual, nome_completo, cargo, celula_op, canal_op,
                    eq["nome"], eq["supervisor"], eq["coordenador"], h_entrada, h_saida,
                    carga, rg_ficticio, dt_nasc,
                    "Feminino" if idx % 2 == 0 else "Masculino", dt_admissao,
                    pis_ficticio, dt_deslig, exp_45, exp_90,
                    ini_afast, prev_ret, email_ficticio,
                    login_rede, login_rede, eq["queue"], telefone_ficticio, mat
                ))
            else:
                cursor.execute("""
                    INSERT INTO funcionarios (
                        matricula, cpf, status_atual, nome_completo, cargo, celula, canal,
                        equipe, supervisor, coordenador, horario_entrada, horario_saida,
                        carga_horaria, rg, orgao_emissor, data_nascimento, genero, escolaridade,
                        data_admissao, pis, data_desligamento, vencimento_exp_45, vencimento_exp_90,
                        inicio_afastamento, previsao_retorno, email_institucional, login_rede,
                        login_xcally, queue, telefone
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s, 'SSP-SP', %s, %s, 'Ensino Superior Completo',
                        %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s
                    )
                """, (
                    mat, cpf_ficticio, status_atual, nome_completo, cargo, celula_op, canal_op,
                    eq["nome"], eq["supervisor"], eq["coordenador"], h_entrada, h_saida,
                    carga, rg_ficticio, dt_nasc, "Feminino" if idx % 2 == 0 else "Masculino",
                    dt_admissao, pis_ficticio, dt_deslig, exp_45, exp_90,
                    ini_afast, prev_ret, email_ficticio, login_rede,
                    login_rede, eq["queue"], telefone_ficticio
                ))

            operadores_criados.append({
                "matricula": mat,
                "nome": nome_completo,
                "cargo": cargo,
                "status_atual": status_atual,
                "turno": turno,
                "equipe": eq["nome"],
                "celula": celula_op,
                "canal": canal_op,
                "supervisor": eq["supervisor"],
                "coordenador": eq["coordenador"],
                "queue": eq["queue"],
                "h_entrada": h_entrada,
                "h_saida": h_saida,
                "login": login_rede,
                "data_admissao": dt_admissao,
                "data_desligamento": dt_deslig,
            })
            counts["operadores"] += 1

        # =============================================================
        # 4. HISTÓRICO DE DESLIGADOS, FÉRIAS E AFASTADOS
        # =============================================================
        cursor.execute("DELETE FROM funcionarios_log_detalhes")
        cursor.execute("DELETE FROM funcionarios_log")
        cursor.execute("DELETE FROM funcionarios_desligados")
        motivos_desligamento = [
            "Pedido de Demissão - Nova Oportunidade Profissional",
            "Término de Contrato de Experiência (90 dias)",
            "Sem Justa Causa - Adequação de Quadro Operacional",
            "Pedido de Demissão - Mudança de Município",
            "Movimentação Interna - Promoção para Backoffice Corporativo",
            "Sem Justa Causa - Reestruturação de Turno",
            "Pedido de Demissão - Dedicação Exclusiva a Estudos",
        ]
        for d_idx, op in enumerate([o for o in operadores_criados if o["status_atual"] == "Desligado"]):
            motivo = motivos_desligamento[d_idx % len(motivos_desligamento)]
            dt_dem = op["data_desligamento"]
            dt_reg = datetime.combine(dt_dem, time(16, 30))
            cursor.execute("""
                INSERT INTO funcionarios_desligados (
                    matricula, nome_completo, supervisor, coordenador, celula, canal, data_demissao, observacao, created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                op["matricula"], op["nome"], op["supervisor"], op["coordenador"],
                op["celula"], op["canal"], dt_dem, motivo, dt_reg
            ))
            cursor.execute("""
                INSERT INTO funcionarios_log (
                    metodo, matricula_funcionario, alterado_por, id_usuario_alteracao, data_alteracao
                ) VALUES ('DESLIGAMENTO', %s, 'Coordenadora Camila Silva', %s, %s)
            """, (op["matricula"], admin_user_id, dt_reg))
            counts["desligados"] += 1

        # Férias e Aquisição de Férias
        cursor.execute("DELETE FROM funcionarios_ferias")
        cursor.execute("DELETE FROM funcionarios_ferias_aquisicao")

        ferias_scenarios = [
            # Em férias agora (Outubro 2026)
            ("OP0026", date(2026, 10, 10), date(2026, 11, 8), 30, date(2026, 11, 9), date(2026, 12, 15), "NÃO", 0, "SIM", "1º Período", "FERIAS"),
            ("OP0027", date(2026, 10, 12), date(2026, 10, 31), 20, date(2026, 11, 1), date(2026, 12, 20), "SIM", 10, "NÃO", "1º Período", "FERIAS"),
            ("OP0028", date(2026, 10, 15), date(2026, 11, 13), 30, date(2026, 11, 14), date(2027, 1, 10), "NÃO", 0, "SIM", "Único", "FERIAS"),
            # Agendadas (Novembro e Dezembro 2026 - com limite vencendo em < 90 dias)
            ("OP0003", date(2026, 11, 5), date(2026, 12, 4), 30, date(2026, 12, 5), date(2026, 11, 30), "NÃO", 0, "SIM", "Único", "Ativo"),
            ("OP0007", date(2026, 11, 16), date(2026, 12, 5), 20, date(2026, 12, 6), date(2026, 12, 18), "SIM", 10, "NÃO", "1º Período", "Ativo"),
            ("OP0012", date(2026, 12, 1), date(2026, 12, 30), 30, date(2026, 12, 31), date(2027, 1, 5), "NÃO", 0, "SIM", "Único", "Ativo"),
            ("OP0018", date(2026, 12, 10), date(2026, 12, 29), 20, date(2026, 12, 30), date(2027, 2, 15), "SIM", 10, "SIM", "1º Período", "Ativo"),
            # Já retirou em meses anteriores de 2026
            ("OP0001", date(2026, 3, 2), date(2026, 3, 31), 30, date(2026, 4, 1), date(2026, 8, 10), "NÃO", 0, "NÃO", "Único", "Ativo"),
            ("OP0005", date(2026, 5, 4), date(2026, 6, 2), 30, date(2026, 6, 3), date(2026, 9, 15), "NÃO", 0, "SIM", "Único", "Ativo"),
            ("OP0010", date(2026, 7, 6), date(2026, 7, 25), 20, date(2026, 7, 26), date(2026, 10, 1), "SIM", 10, "NÃO", "1º Período", "Ativo"),
            ("OP0014", date(2026, 8, 3), date(2026, 9, 1), 30, date(2026, 9, 2), date(2026, 11, 1), "NÃO", 0, "SIM", "Único", "Ativo"),
            ("OP0021", date(2026, 9, 1), date(2026, 9, 30), 30, date(2026, 10, 1), date(2026, 11, 20), "NÃO", 0, "NÃO", "Único", "Ativo"),
        ]

        op_by_mat = {o["matricula"]: o for o in operadores_criados}
        for f_idx, (f_mat, f_ini, f_fim, f_dias, f_ret, f_lim, f_abono, f_dabono, f_13, f_per, f_st) in enumerate(ferias_scenarios, start=1):
            op = op_by_mat[f_mat]
            aq_str = f"{op['data_admissao'].strftime('%d/%m')}/2025 a {op['data_admissao'].strftime('%d/%m')}/2026"
            cursor.execute("""
                INSERT INTO funcionarios_ferias (
                    matricula, codigo_dp, contrato, nome_completo, num_chamado, data_admissao,
                    aquisicao, limite, abono, dias_abono, decimo_terceiro, periodo,
                    inicio_ferias, fim_ferias, total_dias, retorno,
                    supervisor, coordenador, canal, celula, status_atual
                ) VALUES (
                    %s, %s, 'CORP-WFM-01', %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s
                )
            """, (
                f_mat, f"DP-{1000 + f_idx}", op["nome"], f"CH-2026-{400 + f_idx}", op["data_admissao"],
                aq_str, f_lim, f_abono, f_dabono, f_13, f_per,
                f_ini, f_fim, f_dias, f_ret,
                op["supervisor"], op["coordenador"], op["canal"], op["celula"], f_st
            ))
            counts["ferias"] += 1

            cursor.execute("""
                INSERT INTO funcionarios_ferias_aquisicao (
                    matricula, periodo_inicio, periodo_fim, periodo_aquisitivo,
                    concessivo_fim, saldo_dias, status, observacao
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                f_mat, date(2025, op["data_admissao"].month, op["data_admissao"].day),
                date(2026, op["data_admissao"].month, op["data_admissao"].day),
                aq_str, f_lim, 0 if f_dias == 30 else 10,
                "Gozado" if f_fim < REF_DATE else ("Em Andamento" if f_ini <= REF_DATE else "Programado"),
                f"Programação anual de férias ({f_per})"
            ))
            counts["aquisicoes_ferias"] += 1

        # Afastados
        cursor.execute("DELETE FROM funcionarios_afastados")
        afastados_scenarios = [
            ("OP0029", "Licença Médica Ortopédica (INSS)", date(2026, 10, 5), date(2026, 11, 20), None, "Atestado homologado pela medicina ocupacional.", True),
            ("OP0030", "Licença Maternidade", date(2026, 9, 15), date(2027, 1, 15), None, "Afastamento legal de 120 dias.", True),
            ("OP0008", "Licença Médica Odontológica", date(2026, 9, 10), date(2026, 9, 18), date(2026, 9, 18), "Retorno ao trabalho concluído sem restrições.", False),
        ]
        for a_mat, a_mot, a_ini, a_prev, a_ret, a_obs, a_ativo in afastados_scenarios:
            op = op_by_mat[a_mat]
            cursor.execute("""
                INSERT INTO funcionarios_afastados (
                    matricula, nome_completo, supervisor, coordenador, celula, canal,
                    motivo, data_inicio_afastamento, data_previsao_retorno, data_retorno, observacao, ativo
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                a_mat, op["nome"], op["supervisor"], op["coordenador"], op["celula"], op["canal"],
                a_mot, a_ini, a_prev, a_ret, a_obs, a_ativo
            ))
            counts["afastados"] += 1

        # =============================================================
        # 5. ESTUDOS ERLANG C (6 simulações em Outubro/2026 + Detalhes Horários)
        # =============================================================
        # Precisamos limpar referências de FK antes de recriar erlang
        cursor.execute("UPDATE dimensionamento_pausas SET id_erlang = NULL")
        cursor.execute("DELETE FROM erlang_detalhes")
        cursor.execute("DELETE FROM erlang")

        erlang_studies = [
            # (id, vq, canal, tma, target_sla, target_time, shrinkage, hc_bruto, hc_liq, media_sla, media_tme, base_vol)
            (1001, "Generalista", "Receptivo", 220, 90.0, 20, 15.0, 22, 19, 93.4, 14.2, 65),
            (1002, "Help Desk", "Receptivo", 310, 85.0, 30, 15.0, 12, 10, 91.8, 16.5, 25),
            (1003, "Ouvidoria", "Receptivo", 290, 90.0, 20, 15.0, 9, 8, 94.1, 12.8, 18),
            (1004, "Especialista", "Receptivo", 280, 90.0, 20, 12.0, 7, 6, 95.2, 11.4, 14),
            (1005, "MESP", "Receptivo", 240, 85.0, 25, 15.0, 8, 7, 92.6, 15.0, 16),
            (1006, "PA Digital", "Multimeios", 260, 85.0, 30, 15.0, 10, 8, 93.0, 18.2, 32),
        ]

        hourly_weights = [0.65, 0.90, 1.25, 1.30, 0.95, 0.85, 1.20, 1.28, 1.10, 0.90, 0.65, 0.45]
        hours_list = [time(h, 0) for h in range(8, 20)]

        for eid, evq, ecanal, etma, esla, ettime, eshrink, ehcb, ehcl, emsla, emtme, ebase in erlang_studies:
            vol_total = sum(int(round(ebase * w)) for w in hourly_weights)
            cursor.execute("""
                INSERT INTO erlang (
                    id, data_criacao, vq, canal, param_ano_ref, param_mes_ref,
                    param_simultaneidade, param_end_time, param_start_time, param_intervalo,
                    param_shift_hours, param_shrinkage, param_target_sla, param_target_time,
                    param_tma, param_vq, total_headcount_bruto, total_headcount_liq,
                    total_media_sla, total_media_tme, total_volume_total
                ) VALUES (
                    %s, %s, %s, %s, '2026', 'Outubro',
                    %s, '19:00', '08:00', 60,
                    6, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s
                )
            """, (
                eid, datetime(2026, 10, 1, 9, 30, 0), evq, ecanal,
                3 if ecanal == "Multimeios" else 1,
                eshrink, esla, ettime,
                etma, evq, ehcb, ehcl,
                emsla, emtme, vol_total
            ))
            counts["erlang"] += 1

            for h_idx, h_time in enumerate(hours_list):
                w = hourly_weights[h_idx]
                h_vol = int(round(ebase * w))
                erlangs_val = round((h_vol * etma) / 3600.0, 2)
                staff_liq = max(2, int(round(erlangs_val * 1.25)))
                staff_bruto = max(staff_liq + 1, int(round(staff_liq / (1.0 - eshrink / 100.0))))
                ocup = min(92.5, round((erlangs_val / max(1, staff_liq)) * 100.0, 1))
                sla_prev = round(max(84.5, min(98.4, esla + (4.5 - w * 2.2))), 1)
                asa_prev = round(max(6.0, ettime * (1.15 - (sla_prev - 80.0) / 40.0)), 1)

                cursor.execute("""
                    INSERT INTO erlang_detalhes (
                        erlang_id, hora, asa_previsto, erlangs, ocupacao,
                        sla_previsto, staff_bruto, staff_liquido, volume
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    eid, h_time, str(asa_prev), str(erlangs_val), str(ocup),
                    str(sla_prev), staff_bruto, staff_liq, h_vol
                ))
                counts["erlang_detalhes"] += 1

        # =============================================================
        # 6. DIMENSIONAMENTO DE PAUSAS (NR-17) E TROCAS DE ESCALA
        # =============================================================
        cursor.execute("DELETE FROM troca_pausas_temporaria")
        cursor.execute("UPDATE dimensionamento_pausas_detalhes SET solicitacao_id = NULL, id_parceiro_troca = NULL")
        cursor.execute("DELETE FROM solicitacoes_troca_definitiva")
        cursor.execute("DELETE FROM dimensionamento_pausas_detalhes")
        cursor.execute("DELETE FROM dimensionamento_pausas")

        # Criamos cabeçalho para Outubro/2026
        cursor.execute("""
            INSERT INTO dimensionamento_pausas (id, id_erlang, mes_referencia, ano_referencia, vq, canal, aplicado, data_geracao)
            VALUES (1, 1001, 'Outubro', '2026', 'Atendimento N1', 'Receptivo', TRUE, %s)
        """, (datetime(2026, 10, 1, 10, 0, 0),))
        dim_id = 1
        counts["dimensionamento_cabecalho"] += 1

        for op in operadores_criados:
            if op["status_atual"] == "Desligado":
                continue
            mat = op["matricula"]
            turno = op["turno"]

            if turno == "MANHA":
                p1, lanche, p2 = time(9, 50), time(11, 30), time(13, 10)
            elif turno == "TARDE":
                p1, lanche, p2 = time(15, 50), time(17, 30), time(19, 10)
            else:
                p1, lanche, p2 = time(10, 40), time(12, 40), time(15, 20)

            cursor.execute("""
                INSERT INTO dimensionamento_pausas_detalhes (
                    dimensionamento_id, matricula, colaborador, vq, canal, supervisor, coordenador,
                    entrada_escala, saida_escala, pausa_1, lanche, pausa_2, origem_registro, observacao
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'SISTEMA', 'Escala Oficial Outubro/2026')
            """, (
                dim_id, mat, op["nome"], op["celula"], op["canal"], op["supervisor"], op["coordenador"],
                op["h_entrada"], op["h_saida"], p1, lanche, p2
            ))
            counts["dimensionamento_detalhes"] += 1

        # Trocas Temporárias
        trocas_temp_data = [
            ("OP0001", "OP0004", REF_DATE, time(8, 0), time(14, 20), time(8, 0), time(14, 20), time(9, 50), time(11, 30), time(13, 10), time(9, 50), time(11, 30), time(13, 10), "Supervisor Roberto Alfa", True, False, "Confirmada"),
            ("OP0002", "OP0005", REF_DATE, time(14, 0), time(20, 20), time(14, 0), time(20, 20), time(15, 50), time(17, 30), time(19, 10), time(15, 50), time(17, 30), time(19, 10), "Supervisor Roberto Alfa", True, False, "Confirmada"),
            ("OP0014", "OP0015", REF_DATE - timedelta(days=1), time(14, 0), time(20, 20), time(9, 0), time(17, 20), time(15, 50), time(17, 30), time(19, 10), time(10, 40), time(12, 40), time(15, 20), "Supervisora Juliana Beta", True, True, "Confirmada"),
            ("OP0021", "OP0022", REF_DATE + timedelta(days=1), time(9, 0), time(17, 20), time(8, 0), time(14, 20), time(10, 40), time(12, 40), time(15, 20), time(9, 50), time(11, 30), time(13, 10), "Supervisor Marcos Gamma", False, False, "Confirmada"),
        ]
        for tt in trocas_temp_data:
            cursor.execute("""
                INSERT INTO troca_pausas_temporaria (
                    matricula_solicitante, matricula_cedente, data_troca,
                    entrada_orig_solic, saida_orig_solic, entrada_orig_cedente, saida_orig_cedente,
                    p1_orig_solic, lanche_orig_solic, p2_orig_solic,
                    p1_orig_cedente, lanche_orig_cedente, p2_orig_cedente,
                    responsavel_troca, aplicado, revertido, status
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, tt)
            counts["trocas_temporarias"] += 1

        # Solicitações de Troca Definitiva
        trocas_def_data = [
            ("OP0004", "OP0008", dim_id, "PENDENTE_COORDENACAO", "Supervisor Roberto Alfa", None, None, None, "Ajuste de turno por início de graduação presencial.", datetime(2026, 10, 21, 14, 20), None, None),
            ("OP0014", "OP0016", dim_id, "PENDENTE_TRAFEGO", "Supervisora Juliana Beta", "Coordenadora Camila Silva", None, None, "Troca bilateral validada pela supervisão e coordenação.", datetime(2026, 10, 20, 11, 0), datetime(2026, 10, 21, 9, 30), None),
            ("OP0001", "OP0007", dim_id, "APROVADO", "Supervisor Roberto Alfa", "Coordenadora Camila Silva", "Analista Carlos Tráfego", None, "Adequação definitiva de escala aprovada sem impacto em SLA.", datetime(2026, 10, 15, 10, 0), datetime(2026, 10, 16, 14, 0), datetime(2026, 10, 17, 16, 0)),
            ("OP0021", "OP0023", dim_id, "REPROVADO", "Supervisor Marcos Gamma", "Coordenador Fernando Costa", None, "Desbalanceamento de cobertura na faixa das 18h às 20h.", "Solicitação de inversão de escala.", datetime(2026, 10, 12, 15, 0), datetime(2026, 10, 13, 11, 15), None),
        ]
        for td in trocas_def_data:
            cursor.execute("""
                INSERT INTO solicitacoes_troca_definitiva (
                    matricula_solicitante, matricula_cedente, dimensionamento_id, status,
                    responsavel_solicitacao, responsavel_coordenacao, responsavel_trafego,
                    motivo_reprovacao, observacao, data_solicitacao,
                    data_decisao_coordenacao, data_decisao_trafego
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, td)
            counts["trocas_definitivas"] += 1

        # =============================================================
        # 7. CURVAS HISTÓRICAS E INTRADAY (01/10/2026 a 22/10/2026)
        # =============================================================
        curva_tables = [
            ("realtime_curva_generalista", 101, "Atendimento N1", "Atendimento N1", 28, 16, 215, 14),
            ("realtime_curva_help_desk", 102, "Suporte Técnico N2", "Suporte Técnico N2", 11, 9, 305, 18),
            ("realtime_curva_ouvidoria", 103, "Retenção & Fidelização", "Retenção & Fidelização", 8, 7, 285, 13),
            ("realtime_curva_mds_especialista", 104, "Relacionamento VIP", "Relacionamento VIP", 6, 5, 275, 11),
            ("realtime_curva_ativo_mds", 105, "Cobrança & Ativo", "Cobrança & Ativo", 5, 4, 195, 10),
            ("realtime_curva_esporte", 201, "Comercial & Expansão", "Comercial & Expansão", 7, 6, 235, 15),
            ("realtime_curva_comunidades_terapeuticas", 307, "Backoffice & Triagem", "Backoffice & Triagem", 4, 4, 250, 12),
            ("realtime_curva_teste", 301, "Omnichannel Digital", "Omnichannel Digital", 14, 10, 240, 16),
        ]

        # Intervalos de 30 minutos das 07:00 às 19:00 (25 pontos por dia)
        slot_times = []
        for h in range(7, 19):
            slot_times.append((time(h, 0, 0), h))
            slot_times.append((time(h, 30, 0), h))
        slot_times.append((time(19, 0, 0), 19))

        hour_curve_factor = {
            7: 0.45, 8: 0.75, 9: 1.05, 10: 1.35, 11: 1.40, 12: 1.00,
            13: 0.90, 14: 1.25, 15: 1.38, 16: 1.20, 17: 0.95, 18: 0.70, 19: 0.40
        }

        days_to_seed = [date(2026, 10, d) for d in range(1, 23)]

        for tbl_name, q_id, q_name, q_desc, base_slot_vol, base_logged, base_tma, base_tme in curva_tables:
            cursor.execute(f"DELETE FROM `{tbl_name}`")
            batch_rows = []

            for d_obj in days_to_seed:
                # Fator dia da semana (finais de semana com 35% do volume, seg/ter um pouco mais alto)
                wd = d_obj.weekday()
                if wd == 5:
                    day_factor = 0.40
                elif wd == 6:
                    day_factor = 0.25
                elif wd in (0, 1):
                    day_factor = 1.08
                else:
                    day_factor = 1.00

                # Pequena variação determinística entre D e D-1 para que o Comparativo mostre curvas distintas e realistas
                if d_obj == date(2026, 10, 22):
                    day_factor *= 1.06
                elif d_obj == date(2026, 10, 21):
                    day_factor *= 0.97

                cum_total = 0
                cum_answered = 0
                cum_abandoned = 0
                cum_billable = 0
                cum_hold = 0

                for t_obj, h_num in slot_times:
                    h_factor = hour_curve_factor.get(h_num, 1.0)
                    jitter = rng.uniform(0.88, 1.14)
                    slot_ofer = max(1, int(round(base_slot_vol * day_factor * h_factor * jitter)))

                    # Taxa de atendimento entre 91% e 97% (com leve pressão nos horários de pico 11h e 15h)
                    sla_target_ratio = rng.uniform(0.905, 0.965) if h_num not in (11, 15) else rng.uniform(0.885, 0.945)
                    slot_atend = min(slot_ofer, max(1, int(round(slot_ofer * sla_target_ratio))))
                    slot_aband = max(0, slot_ofer - slot_atend)

                    slot_tma = int(round(base_tma * rng.uniform(0.92, 1.09)))
                    slot_tme = int(round(base_tme * rng.uniform(0.85, 1.25)))

                    cum_total += slot_ofer
                    cum_answered += slot_atend
                    cum_abandoned += slot_aband
                    cum_billable += slot_atend * slot_tma
                    cum_hold += slot_atend * slot_tme

                    logged = max(2, int(round(base_logged * (0.6 if wd >= 5 else 1.0) * (0.75 if h_num in (7, 18, 19) else 1.0))))
                    paused = max(0, min(logged - 1, int(round(logged * (0.18 if h_num in (11, 12, 13, 17) else 0.10)))))
                    active_ag = max(1, logged - paused)
                    talking = min(active_ag, max(1, int(round(active_ag * min(0.92, 0.55 * h_factor)))))
                    available = max(0, active_ag - talking)
                    waiting = 1 if (h_num in (10, 11, 14, 15) and talking >= active_ag - 1) else 0

                    dt_full = datetime.combine(d_obj, t_obj)
                    batch_rows.append((
                        dt_full, d_obj, t_obj, "rrmemory", q_id, q_name, "voice", 60, q_desc,
                        paused, logged + 2, logged, available, waiting, talking,
                        talking, talking, 0, available, 0, 0, 0, 1, 0,
                        cum_abandoned, cum_answered, cum_billable, cum_hold, cum_total
                    ))

            cursor.executemany(f"""
                INSERT INTO `{tbl_name}` (
                    data_hora_completa, data_coleta, hora_coleta, strategy, id_fila, name, type, timeout, description,
                    paused, loggedindb, loggedin, available, waiting, talking,
                    busy, inuse, invalid, notinuse, onhold, ringing, ringinuse, unavailable, unknown,
                    abandoned, answered, sumbillable, sumholdtime, total
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s
                )
            """, batch_rows)
            counts["curvas_historicas"] += len(batch_rows)

        # =============================================================
        # 8. CHAMADAS DETALHADAS (calls_report: 240 chamadas entre 20/10 e 22/10)
        # =============================================================
        cursor.execute("DELETE FROM calls_report")
        operadores_ativos = [o for o in operadores_criados if o["status_atual"] == "Ativo"]
        call_days = [date(2026, 10, 20), date(2026, 10, 21), date(2026, 10, 22)]
        call_rows = []
        call_seq = 1

        for c_day in call_days:
            for _ in range(80):
                unique_id = f"CALL-{c_day.strftime('%Y%m%d')}-{call_seq:04d}"
                hora = rng.choices(
                    population=[8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19],
                    weights=[5, 8, 15, 14, 8, 7, 13, 14, 10, 8, 5, 3],
                    k=1
                )[0]
                minuto = rng.randint(0, 59)
                segundo = rng.randint(0, 59)
                call_start = datetime(c_day.year, c_day.month, c_day.day, hora, minuto, segundo)

                fila_escolhida = rng.choices(
                    population=["Atendimento N1", "Suporte Técnico N2", "Retenção & Fidelização", "Relacionamento VIP", "Comercial & Expansão"],
                    weights=[45, 22, 13, 10, 10],
                    k=1
                )[0]
                op_atend = rng.choice(operadores_ativos)
                desfecho = rng.choices(["ATENDIDA", "ABANDONADA", "TRANSFERIDA"], weights=[88, 8, 4], k=1)[0]
                hold_time = rng.randint(6, 32) if desfecho != "ABANDONADA" else rng.randint(25, 75)
                call_leave = call_start + timedelta(seconds=hold_time)
                is_abandon = (desfecho == "ABANDONADA")
                is_complete = (desfecho == "ATENDIDA")
                is_exit = (desfecho == "TRANSFERIDA")
                caller_num = f"1198{rng.randint(1000000, 9999999)}"
                caller_name = f"Cliente Corporativo {call_seq:03d}"

                call_rows.append((
                    call_seq, "inbound", unique_id, caller_num, caller_name, fila_escolhida,
                    call_start, call_leave, 1, 1,
                    is_abandon, is_complete, is_exit,
                    hold_time, is_complete,
                    op_atend["login"] if is_complete else None,
                    "ANSWERED" if is_complete else ("ABANDONED" if is_abandon else "TRANSFER"),
                    call_start
                ))
                call_seq += 1

        cursor.executemany("""
            INSERT INTO calls_report (
                id, type, uniqueid, calleridnum, calleridname, queue,
                queuecallerjoinat, queuecallerleaveat, position, count,
                queuecallerabandon, queuecallercomplete, queuecallerexit,
                holdtime, assigned, lastassignedto, disposition, createdat
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, call_rows)
        counts["chamadas"] = len(call_rows)

        # =============================================================
        # 9. HISTÓRICO DE LOGINS E TIMELINE DE ESTADOS (19/10 a 22/10)
        # =============================================================
        cursor.execute("DELETE FROM historico_estados_timeline")
        cursor.execute("DELETE FROM historico_login")

        login_days = [
            date(2026, 10, 15), date(2026, 10, 16),
            date(2026, 10, 19), date(2026, 10, 20), date(2026, 10, 21), date(2026, 10, 22)
        ]
        login_batch = []
        timeline_batch = []

        for l_day in login_days:
            for idx, op in enumerate(operadores_ativos, start=1):
                # Pequeno desvio realista de login (-2 min a +4 min, com 1 atraso controlado no idx 22)
                offset_in = 14 if (idx == 22 and l_day == REF_DATE) else ((idx % 5) - 2)
                offset_out = (idx % 4) + 1
                dt_in = datetime.combine(l_day, op["h_entrada"]) + timedelta(minutes=offset_in)
                dt_out = (
                    datetime.combine(l_day, op["h_saida"]) + timedelta(minutes=offset_out)
                )

                login_batch.append((
                    idx, "AVLIS_VOICE", op["nome"], f"{op['login']}@avlis-demo.com.br",
                    op["matricula"], op["supervisor"], op["coordenador"], dt_in, dt_out
                ))

                if op["turno"] == "MANHA":
                    p1_t, lanche_t, p2_t = time(9, 50), time(11, 30), time(13, 10)
                elif op["turno"] == "TARDE":
                    p1_t, lanche_t, p2_t = time(15, 50), time(17, 30), time(19, 10)
                else:
                    p1_t, lanche_t, p2_t = time(10, 40), time(12, 40), time(15, 20)

                p_offset = (idx % 5) + 1  # +1 a +5 min (dentro da janela aderente de 0 a 10 min)
                p2_offset = 14 if (idx == 17) else ((idx % 4) + 1)

                t_p1 = datetime.combine(l_day, p1_t) + timedelta(minutes=p_offset)
                t_lanche = datetime.combine(l_day, lanche_t) + timedelta(minutes=p_offset)
                t_p2 = datetime.combine(l_day, p2_t) + timedelta(minutes=p2_offset)

                timeline_batch.extend([
                    (idx, op["nome"], op["matricula"], "AVLIS_VOICE", "idle", None, None, dt_in, t_p1, 6600),
                    (idx, op["nome"], op["matricula"], "AVLIS_VOICE", "pause", "1 NR17", "Pausa 10 min regulamentar (NR-17)", t_p1, t_p1 + timedelta(minutes=10), 600),
                    (idx, op["nome"], op["matricula"], "AVLIS_VOICE", "talking", None, None, t_p1 + timedelta(minutes=10), t_lanche, 5400),
                    (idx, op["nome"], op["matricula"], "AVLIS_VOICE", "pause", "Lanche", "Intervalo de refeição (NR-17)", t_lanche, t_lanche + timedelta(minutes=20), 1200),
                    (idx, op["nome"], op["matricula"], "AVLIS_VOICE", "pause", "3 NR17", "Pausa 10 min regulamentar (NR-17)", t_p2, t_p2 + timedelta(minutes=10), 600),
                ])
                if idx % 4 == 0:
                    t_fb = dt_in + timedelta(hours=4, minutes=15)
                    timeline_batch.append(
                        (idx, op["nome"], op["matricula"], "AVLIS_VOICE", "pause", "Feedback", "Alinhamento de indicadores com supervisão", t_fb, t_fb + timedelta(minutes=15), 900)
                    )

        cursor.executemany("""
            INSERT INTO historico_login (
                id_agente, servidor, fullname, email, matricula, supervisor, coordenador, login_at, logout_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, login_batch)
        counts["historico_logins"] = len(login_batch)

        cursor.executemany("""
            INSERT INTO historico_estados_timeline (
                id_agente, fullname, matricula, servidor, status_geral, tipo_pausa, motivo_pausa,
                inicio_estado, fim_estado, duracao_segundos
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, timeline_batch)
        counts["estados_timeline"] = len(timeline_batch)

        # =============================================================
        # 10. OCORRÊNCIAS OPERACIONAIS, TICKETS E ABONOS WFM
        # =============================================================
        cursor.execute("DELETE FROM ocorrencias_operacionais")
        ocorrencias_data = [
            (1, "INC-2026-1001", "Telecom & Voz", date(2026, 10, 5), time(9, 40), date(2026, 10, 5), time(10, 15), "00:35:00", "Supervisor Roberto Alfa", "NOC Engenharia", "Fechado", "Oscilação de Tronco SIP", "Plataforma PABX / SIP", "Voz Receptivo", "Atendimento N1", "Oscilação momentânea na operadora de telefonia; tráfego redirecionado automaticamente para rota de contingência."),
            (2, "INC-2026-1002", "Infraestrutura & TI", date(2026, 10, 9), time(14, 10), date(2026, 10, 9), time(14, 50), "00:40:00", "Supervisora Juliana Beta", "Sustentação CRM", "Fechado", "Lentidão Sistêmica", "CRM Corporativo", "Receptivo / Multimeios", "Suporte Técnico N2", "Elevação no tempo de resposta da API de consulta cadastral; realizado scale-up dos pods de aplicação."),
            (3, "INC-2026-1003", "Operação Central", date(2026, 10, 14), time(11, 0), date(2026, 10, 14), time(11, 25), "00:25:00", "Supervisor Marcos Gamma", "Equipe Omnichannel", "Fechado", "Intermitência no Conector WhatsApp", "Gateway Omnichannel", "Multimeios / WhatsApp", "Omnichannel Digital", "Fila de webhooks processada com atraso de 4 minutos após atualização programada do provedor Meta."),
            (4, "INC-2026-1004", "Infraestrutura & TI", date(2026, 10, 19), time(8, 15), date(2026, 10, 19), time(8, 45), "00:30:00", "Coordenadora Camila Silva", "NetOps Corporativo", "Fechado", "Latência em VPN Operacional", "Rede & Conectividade", "Voz & Chat", "Retenção & Fidelização", "Ajuste de balanceamento de carga entre links dedicados concluído sem desconexão de chamadas ativas."),
            (5, "INC-2026-1005", "Infraestrutura & TI", date(2026, 10, 21), time(15, 20), date(2026, 10, 21), time(15, 45), "00:25:00", "Analista Carlos Tráfego", "DBA / Cloud Ops", "Fechado", "Manutenção Emergencial de Cache", "Portal do Cliente", "Todos os Canais", "Atendimento N1, Suporte Técnico N2", "Expurgo de chaves órfãs e otimização de memória concluídos com normalização imediata do TMA."),
            (6, "INC-2026-1006", "Telecom & Voz", date(2026, 10, 22), time(10, 30), date(2026, 10, 22), time(10, 50), "00:20:00", "Supervisor Roberto Alfa", "NOC Engenharia", "Em Monitoramento", "Pico Atípico de Chamadas", "URA Inteligente", "Voz Receptivo", "Atendimento N1", "Aumento repentino de 28% na demanda receptiva; ativado transbordo automático entre células."),
        ]
        cursor.executemany("""
            INSERT INTO ocorrencias_operacionais (
                id, ticket, responsavel_sistema, data_inicio, hora_inicio, data_fim, hora_fim,
                duracao, nomesolicitante, nomeresponsavel, status_ticket, tipo_ocorrencia,
                sistemas_inoperantes, canais_atendimento, tipos_atendimento, descricao
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, ocorrencias_data)
        counts["ocorrencias"] = len(ocorrencias_data)

        # Tickets Omnichannel
        cursor.execute("DELETE FROM tickets_disquesocial_121")
        canais_ticket = ["Voz Receptivo", "WhatsApp", "Telegram", "WebChat", "E-mail Corporativo"]
        tipos_ticket = [
            "Atendimento N1 - Informações Gerais",
            "Suporte Técnico N2 - Diagnóstico",
            "Retenção & Fidelização - Negociação",
            "Relacionamento VIP - Solicitação Prioritária",
            "Comercial & Expansão - Proposta",
            "Backoffice & Triagem - Análise Documental",
        ]
        tickets_batch = []
        for t_idx in range(1, 61):
            d_num = ((t_idx - 1) % 22) + 1
            dt_ab = datetime(2026, 10, d_num, 8 + (t_idx % 11), (t_idx * 7) % 60, 0)
            c_atend = canais_ticket[t_idx % len(canais_ticket)]
            tp_atend = tipos_ticket[t_idx % len(tipos_ticket)]
            tickets_batch.append((
                dt_ab, c_atend, f"PROTO-2026-{10000 + t_idx}", f"SUB-2026-{20000 + t_idx}",
                tp_atend, "Outubro", 2026
            ))
        cursor.executemany("""
            INSERT INTO tickets_disquesocial_121 (
                data_abertura, canal_atendimento, ticket_pai, ticket_filho, tipo_atendimento, nome_do_mes, ano
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, tickets_batch)
        counts["tickets"] = len(tickets_batch)

        # Abonos WFM
        cursor.execute("DELETE FROM wfm_abonos")
        abonos_data = [
            ("Supervisor Roberto Alfa", "Aderência de Login", "Individual", date(2026, 10, 20), date(2026, 10, 20), "OP0001", "Atendimento N1", "Atraso de 8 minutos no login devido a atualização obrigatória de credenciais de rede.", None, True, "Coordenadora Camila Silva", datetime(2026, 10, 20, 11, 30)),
            ("Supervisora Juliana Beta", "Aderência de Pausa", "Individual", date(2026, 10, 21), date(2026, 10, 21), "OP0011", "Suporte N2", "Retorno de pausa 1 postergado em 6 minutos devido a atendimento crítico em andamento.", "Descanso NR-17", True, "Coordenadora Camila Silva", datetime(2026, 10, 21, 16, 15)),
            ("Supervisor Marcos Gamma", "TML", "Individual", date(2026, 10, 21), date(2026, 10, 21), "OP0022", "Retenção", "Queda momentânea de estação de trabalho durante o turno vespertino (Chamado TI #8841).", None, True, "Coordenador Fernando Costa", datetime(2026, 10, 21, 17, 45)),
            ("Supervisor Roberto Alfa", "Aderência de Login", "Equipe", date(2026, 10, 19), date(2026, 10, 19), None, "Atendimento N1", "Briefing operacional matinal de alinhamento da nova campanha de qualidade (15 min).", None, True, "Coordenadora Camila Silva", datetime(2026, 10, 19, 10, 0)),
            ("Supervisora Juliana Beta", "Aderência de Pausa", "Individual", date(2026, 10, 22), date(2026, 10, 22), "OP0015", "Suporte N2", "Acompanhamento de chamado N3 junto à engenharia de produto.", "Lanche", False, None, None),
            ("Supervisor Roberto Alfa", "Absenteísmo", "Individual", date(2026, 10, 22), date(2026, 10, 22), "OP0006", "Atendimento N1", "Declaração de comparecimento médico no período matutino.", None, False, None, None),
            ("Supervisor Marcos Gamma", "Aderência de Pausa", "Individual", date(2026, 10, 18), date(2026, 10, 18), "OP0025", "Retenção", "[REPROVADO: Sem chamado técnico anexado] Estouro de pausa descanso sem registro prévio.", "Descanso NR-17", False, "Coordenador Fernando Costa", datetime(2026, 10, 19, 9, 20)),
        ]
        cursor.executemany("""
            INSERT INTO wfm_abonos (
                registrado_por, indicador, abrangencia, data_inicio, data_fim,
                matricula, equipe, motivo, tipo_pausa, aprovado, aprovado_por, data_aprovacao
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, abonos_data)
        counts["abonos"] = len(abonos_data)

        # Campanhas WFM no banco
        cursor.execute("DELETE FROM wfm_campanhas")
        campanhas_db = [
            (
                1, "Campanha Extraordinária de Reconhecimento Operacional - Outubro/2026",
                date(2026, 10, 15), date(2026, 10, 29),
                json.dumps(["Atendimento N1", "Suporte Técnico N2", "Retenção & Fidelização", "Relacionamento VIP", "Comercial & Expansão"]),
                json.dumps(["Atendimento N1", "Suporte N2", "Retenção", "Relacionamento VIP", "Comercial & Expansão"]),
                95.0, 0.0, 92.0, 95.0, 80.0, 0.0, True,
                "folga", date(2026, 10, 30), 31, 4, "Administrador Demo WFM", True
            ),
            (
                2, "Desafio Excelência em SLA & FCR - Q4/2026",
                date(2026, 10, 1), date(2026, 10, 31),
                json.dumps(["Atendimento N1", "Suporte Técnico N2", "Retenção & Fidelização"]),
                json.dumps(["Atendimento N1", "Suporte N2", "Retenção"]),
                93.0, 0.0, 95.0, 94.0, 85.0, 0.0, True,
                "saida", date(2026, 11, 6), 15, 2, "Coordenadora Camila Silva", True
            ),
        ]
        cursor.executemany("""
            INSERT INTO wfm_campanhas (
                id, nome, data_inicio, data_fim, vqs_participantes, celulas_participantes,
                meta_aderencia, meta_abs, meta_qualidade, meta_pausas,
                min_aderencia_equipe, max_abs_operador, bloquear_sancao,
                tipo_premio, data_premio, quantidade_operadores, quantidade_supervisores,
                criado_por, ativo
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, campanhas_db)
        counts["campanhas"] = len(campanhas_db)

        conn.commit()
        return {
            "success": True,
            "counts": counts,
            "error": None
        }

    except Exception as e:
        conn.rollback()
        return {
            "success": False,
            "counts": counts,
            "error": str(e)
        }
    finally:
        cursor.close()
        conn.close()


if __name__ == "__main__":
    res = run_deterministic_seed()
    print(json.dumps(res, indent=2, ensure_ascii=False))
