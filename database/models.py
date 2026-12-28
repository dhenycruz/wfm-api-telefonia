from typing import Any
from flask import Blueprint, request, jsonify
from flask_cors import CORS
from database.connection import db 
from sqlalchemy.sql import func
from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import relationship
from datetime import datetime, timedelta

def formatar_hora(obj):
    if obj is None:
        return None
    return obj.strftime('%H:%M')

# ---------------------------------------------------------
# BASE MODEL (Garante suporte a **kwargs para Pyright/Pylance e SQLAlchemy)
# ---------------------------------------------------------
class BaseModel(db.Model):
    __abstract__ = True
    __allow_unmapped__ = True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

# ---------------------------------------------------------
# 1. USUÁRIOS
# ---------------------------------------------------------
class Usuarios(BaseModel):
    __tablename__ = 'usuarios'
    
    id = db.Column(db.Integer, primary_key=True)
    nome = db.Column(db.String(100), nullable=False)
    login = db.Column(db.String(50), unique=True, nullable=False)
    # Hashes modernos (PBKDF2/scrypt) ultrapassam facilmente 50 caracteres.
    senha = db.Column(db.String(255), nullable=False)
    perfil = db.Column(db.String(100))
    equipe_filtro = db.Column(db.String(100))
    matricula = db.Column(db.String(50), unique=True)
    created = db.Column(db.DateTime(timezone=True), server_default=func.now())
    updated = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    primeiro_login = db.Column(db.Boolean, default=True)
    codigo_verificacao = db.Column(db.String(50))
    force_reset = db.Column(db.Boolean, default=False)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def to_dict(self):
        return {
            "id": self.id,
            "nome": self.nome,
            "login": self.login,
            "perfil": self.perfil,
            "equipe_filtro": self.equipe_filtro,
            "matricula": self.matricula,
            "created": self.created.isoformat() if self.created else None,
            "updated": self.updated.isoformat() if self.updated else None,
            "primeiro_login": self.primeiro_login,
            "force_reset": self.force_reset
        }

# ---------------------------------------------------------
# 2. FUNCIONÁRIOS (Corrigido: Sem colunas de pausa)
# ---------------------------------------------------------
class Funcionarios(BaseModel):
    __tablename__ = 'funcionarios'
    
    # IDENTIFICADORES
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    # A matricula é a origem, Unique.
    matricula = db.Column(db.String(20), nullable=False, unique=True)
    cpf = db.Column(db.String(14), unique=True)
    status_atual = db.Column(db.String(20), server_default='Ativo', index=True)

    # CORPORATIVO
    nome_completo = db.Column(db.String(100), nullable=False)
    cargo = db.Column(db.String(50))
    celula = db.Column(db.String(50))
    canal= db.Column(db.String(100))
    equipe = db.Column(db.String(50), index=True)
    turma_treinamento = db.Column(db.String(30))
    supervisor = db.Column(db.String(100), index=True)
    coordenador = db.Column(db.String(100))

    # JORNADA (Apenas contrato base, as pausas reais vêm do dimensionamento)
    horario_entrada = db.Column(db.Time)
    horario_saida = db.Column(db.Time)
    carga_horaria = db.Column(db.String(10))

    # PESSOAL
    rg = db.Column(db.String(20))
    orgao_emissor = db.Column(db.String(20))
    data_emissao_rg = db.Column(db.Date)
    data_nascimento = db.Column(db.Date)
    genero = db.Column(db.String(20))
    nome_mae = db.Column(db.String(100))
    pcd = db.Column(db.Boolean, default=False)

    # CONTATO
    telefone = db.Column(db.String(20))
    escolaridade = db.Column(db.String(50))
    curso_superior = db.Column(db.String(100))

    # CONTRATUAL
    data_admissao = db.Column(db.Date)
    pis = db.Column(db.String(20))
    data_desligamento = db.Column(db.Date)

    # DATAS CALCULADAS
    vencimento_exp_45 = db.Column(db.Date)
    vencimento_exp_90 = db.Column(db.Date)

    # AFASTAMENTOS
    inicio_afastamento = db.Column(db.Date)
    previsao_retorno = db.Column(db.Date)

    # SISTEMAS
    email_institucional = db.Column(db.String(100))
    email_robysson = db.Column(db.String(100))
    login_rede = db.Column(db.String(50))
    login_xcally = db.Column(db.String(50))
    login_sgd = db.Column(db.String(50))
    ramal = db.Column(db.String(20), index=True)

    # FILAS - filas do agente separadas por vírgula, ex: "atendimento_n1, suporte_n2"
    queue = db.Column(db.Text, nullable=True)

    # CONTROLE
    criado_em = db.Column(db.DateTime(timezone=True), server_default=func.now())
    atualizado_em = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    # RELACIONAMENTO
    # Permite acessar os horários através de funcionario.dimensionamentos
    dimensionamentos = db.relationship('DimensionamentoPausasDetalhes', backref='funcionario_obj', lazy=True)
    desligamentos = db.relationship('FuncionariosDesligados', backref='funcionario_obj', lazy=True)
    afastamentos = db.relationship('FuncionariosAfastados', backref='funcionario_obj', lazy=True)
    ferias = db.relationship('FuncionariosFerias', backref='funcionario_obj', lazy=True)
    aquisicoes_ferias = db.relationship('FuncionariosFeriasAquisicao', backref='funcionario_obj', lazy=True)

    def to_dict(self):
        return {
            "id": self.id,
            "matricula": self.matricula,
            "cpf": self.cpf,
            "status_atual": self.status_atual,
            "nome_completo": self.nome_completo,
            "cargo": self.cargo,
            "celula": self.celula,
            "canal": self.canal,
            "equipe": self.equipe,
            "turma_treinamento": self.turma_treinamento,
            "supervisor": self.supervisor,
            "coordenador": self.coordenador,
            "horario_entrada": self.horario_entrada.strftime('%H:%M:%S') if self.horario_entrada else None,
            "horario_saida": self.horario_saida.strftime('%H:%M:%S') if self.horario_saida else None,
            "carga_horaria": self.carga_horaria,
            
            # REMOVIDO: pausa_1, lanche, pausa_2 (pois não existem nesta tabela)
            
            "rg": self.rg,
            "orgao_emissor": self.orgao_emissor,
            "data_emissao_rg": self.data_emissao_rg.isoformat() if self.data_emissao_rg else None,
            "data_nascimento": self.data_nascimento.isoformat() if self.data_nascimento else None,
            "genero": self.genero,
            "nome_mae": self.nome_mae,
            "pcd": self.pcd,
            "telefone": self.telefone,
            "escolaridade": self.escolaridade,
            "curso_superior": self.curso_superior,
            "data_admissao": self.data_admissao.isoformat() if self.data_admissao else None,
            "pis": self.pis,
            "data_desligamento": self.data_desligamento.isoformat() if self.data_desligamento else None,
            "vencimento_exp_45": self.vencimento_exp_45.isoformat() if self.vencimento_exp_45 else None,
            "vencimento_exp_90": self.vencimento_exp_90.isoformat() if self.vencimento_exp_90 else None,
            "inicio_afastamento": self.inicio_afastamento.isoformat() if self.inicio_afastamento else None,
            "previsao_retorno": self.previsao_retorno.isoformat() if self.previsao_retorno else None,
            "email_institucional": self.email_institucional,
            "email_robysson": self.email_robysson,
            "login_rede": self.login_rede,
            "login_xcally": self.login_xcally,
            "login_sgd": self.login_sgd,
            "ramal": self.ramal,
            "queue": self.queue,
            "criado_em": self.criado_em.isoformat() if self.criado_em else None,
            "atualizado_em": self.atualizado_em.isoformat() if self.atualizado_em else None,
            
            # As pausas virão AQUI, dentro deste array
            "dimensionamento": [d.to_dict() for d in self.dimensionamentos],
            # Histórico de desligamentos
            "historico_desligamento": [d.to_dict() for d in self.desligamentos],
            "historico_ferias": [f.to_dict() for f in self.ferias],
            "aquisicoes_ferias": [a.to_dict() for a in self.aquisicoes_ferias]
        }

# ---------------------------------------------------------
# 3. DIMENSIONAMENTO PAUSAS (Pai e Filho)
# ---------------------------------------------------------
""" class DimensionamentoPausas(db.Model):
    __tablename__ = 'dimensionamento_pausas'

    id = db.Column(db.Integer, primary_key=True)
    id_erlang = db.Column(db.BigInteger, db.ForeignKey('erlang.id'))
    vq = db.Column(db.String(50))
    canal = db.Column(db.String(50))
    mes_referencia = db.Column(db.String(20))
    ano_referencia = db.Column(db.String(4))
    aplicado = db.Column(db.Boolean, default=False)
    data_geracao = db.Column(db.DateTime, server_default=func.now())

    detalhes = db.relationship('DimensionamentoPausasDetalhes', backref='cabecalho', cascade="all, delete-orphan", lazy='joined')

    def to_dict(self):
        return {
            "id": self.id,
            "id_erlang": self.id_erlang,
            "vq": self.vq,
            "canal": self.canal,
            "mes_referencia": self.mes_referencia,
            "ano_referencia": self.ano_referencia,
            "aplicado": self.aplicado,
            "data_geracao": self.data_geracao.isoformat() if self.data_geracao else None,
            "detalhes": [d.to_dict() for d in self.detalhes]
        }
 """

# No arquivo database/models.py

class DimensionamentoPausas(BaseModel):
    __tablename__ = 'dimensionamento_pausas'

    id = db.Column(db.Integer, primary_key=True)
    id_erlang = db.Column(db.BigInteger, db.ForeignKey('erlang.id'))
    vq = db.Column(db.String(50), index=True)
    # Atenção: verifique se no seu banco a coluna é 'atendimento' ou 'canal'.
    # Vou usar 'atendimento' baseado no seu SQL anterior.
    canal = db.Column(db.String(50))
    mes_referencia = db.Column(db.String(20), index=True)
    ano_referencia = db.Column(db.String(4), index=True)
    aplicado = db.Column(db.Boolean, default=False, index=True)
    data_geracao = db.Column(db.DateTime, server_default=func.now())

    # lazy='select': carrega detalhes apenas quando explicitamente acessados ou via selectinload()
    # Evita JOIN automático em toda query de cabeçalho (melhora performance de listagens)
    detalhes = db.relationship('DimensionamentoPausasDetalhes', backref='cabecalho', cascade="all, delete-orphan", lazy='select')

    def to_dict(self):
        detalhes_lista = []
        detalhes_recentes_por_matricula = {}
        
        for d in self.detalhes:
            if d.matricula:
                # Para colaboradores com matrícula, mantém apenas o registro mais recente (maior ID)
                if d.matricula not in detalhes_recentes_por_matricula or d.id > detalhes_recentes_por_matricula[d.matricula].id:
                    detalhes_recentes_por_matricula[d.matricula] = d
            else:
                # Se não tem matrícula (VAGA), inclui todos individualmente
                detalhes_lista.append(d.to_dict())
        
        # Adiciona os detalhes únicos por matrícula na lista final
        for d in detalhes_recentes_por_matricula.values():
            detalhes_lista.append(d.to_dict())
        
        return {
            "id": self.id,
            "id_erlang": self.id_erlang,
            "vq": self.vq,
            "mes_referencia": self.mes_referencia,
            "ano_referencia": self.ano_referencia,
            "aplicado": self.aplicado,
            "data_geracao": self.data_geracao.isoformat() if self.data_geracao else None,
            "canal": self.canal,
            
            # AQUI ESTÁ O ARRAY DE COLABORADORES (VAGAS + ÚLTIMOS POR MATRÍCULA)
            "dimensionamento_pausas_detalhes": detalhes_lista
        }

class DimensionamentoPausasDetalhes(BaseModel):
    __tablename__ = 'dimensionamento_pausas_detalhes'

    id = db.Column(db.Integer, primary_key=True)
    
    # Agora permite NULL (nullable=True)
    dimensionamento_id = db.Column(db.Integer, db.ForeignKey('dimensionamento_pausas.id'), nullable=True)
    
    # Permite NULL para horários vagos
    matricula = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=True, index=True)
    
    colaborador = db.Column(db.String(100))
    vq = db.Column(db.String(50))
    canal = db.Column(db.String(50))
    supervisor = db.Column(db.String(100))
    coordenador = db.Column(db.String(100))
    
    entrada_escala = db.Column(db.Time)
    saida_escala = db.Column(db.Time)
    pausa_1 = db.Column(db.Time)
    lanche = db.Column(db.Time)
    pausa_2 = db.Column(db.Time)
    
    # Coluna essencial para ordenação e relatórios
    data_geracao = db.Column(db.DateTime, server_default=func.now())

    # Nova colunas de identificação
    origem_registro = db.Column(db.String(50), default='SISTEMA', index=True) # SISTEMA, TROCA_DEFINITIVA, TROCA_TEMPORARIA
    id_parceiro_troca = db.Column(db.Integer, nullable=True) # ID do registro do parceiro na troca
    solicitacao_id = db.Column(db.Integer, db.ForeignKey('solicitacoes_troca_definitiva.id'), nullable=True)
    
    # lazy='select': carrega solicitação apenas quando explicitamente acessada
    # Evita JOIN automático em toda query de detalhes de dimensionamento
    solicitacao = db.relationship('SolicitacoesTrocaDefinitiva', backref='execucoes', lazy='select')
    
    # Nova coluna
    observacao = db.Column(db.String(255))

    def to_dict(self):
        return {
            "id": self.id,
            "dimensionamento_id": self.dimensionamento_id,
            "matricula": self.matricula,
            "colaborador": self.colaborador,
            "vq": self.vq,
            "canal": self.canal,
            "supervisor": self.supervisor,
            "coordenador": self.coordenador,
            "entrada_escala": formatar_hora(self.entrada_escala),
            "saida_escala": formatar_hora(self.saida_escala),
            "pausa_1": formatar_hora(self.pausa_1),
            "lanche": formatar_hora(self.lanche),
            "pausa_2": formatar_hora(self.pausa_2),
            "data_geracao": self.data_geracao.isoformat() if self.data_geracao else None,
            "observacao": self.observacao,
            "origem_registro": self.origem_registro,
            "id_parceiro_troca": self.id_parceiro_troca,
            "solicitacao_id": self.solicitacao_id,
            "responsavel_solicitacao": self.solicitacao.responsavel_solicitacao if self.solicitacao else None,
            "responsavel_coordenacao": self.solicitacao.responsavel_coordenacao if self.solicitacao else None,
            "responsavel_trafego": self.solicitacao.responsavel_trafego if self.solicitacao else None
        }

# ---------------------------------------------------------
# 3.1. TROCAS TEMPORÁRIAS (Com Reversão)
# ---------------------------------------------------------
class TrocaPausasTemporaria(BaseModel):
    __tablename__ = 'troca_pausas_temporaria'
    id = db.Column(db.Integer, primary_key=True)
    
    matricula_solicitante = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=False)
    matricula_cedente = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=False)
    
    data_troca = db.Column(db.Date, nullable=False, index=True)
    
    # Horários originais para reversão (armazenamos aqui o que estava no cadastro ANTES da troca)
    entrada_orig_solic = db.Column(db.Time)
    saida_orig_solic = db.Column(db.Time)
    entrada_orig_cedente = db.Column(db.Time)
    saida_orig_cedente = db.Column(db.Time)

    # Pausas originais para o relatório inteligente
    p1_orig_solic = db.Column(db.Time)
    lanche_orig_solic = db.Column(db.Time)
    p2_orig_solic = db.Column(db.Time)
    
    p1_orig_cedente = db.Column(db.Time)
    lanche_orig_cedente = db.Column(db.Time)
    p2_orig_cedente = db.Column(db.Time)
    
    responsavel_troca = db.Column(db.String(100))
    aplicado = db.Column(db.Boolean, default=False) # Se já foi aplicado na tabela funcionarios
    revertido = db.Column(db.Boolean, default=False)
    status = db.Column(db.String(20), default='Confirmada', index=True) # Confirmada, Cancelada
    
    criado_em = db.Column(db.DateTime, server_default=func.now())

    def to_dict(self):
        return {
            "id": self.id,
            "matricula_solicitante": self.matricula_solicitante,
            "matricula_cedente": self.matricula_cedente,
            "data_troca": self.data_troca.isoformat() if self.data_troca else None,
            "status": self.status,
            "entrada_orig_solic": formatar_hora(self.entrada_orig_solic),
            "saida_orig_solic": formatar_hora(self.saida_orig_solic),
            "entrada_orig_cedente": formatar_hora(self.entrada_orig_cedente),
            "saida_orig_cedente": formatar_hora(self.saida_orig_cedente),
            "p1_orig_solic": formatar_hora(self.p1_orig_solic),
            "lanche_orig_solic": formatar_hora(self.lanche_orig_solic),
            "p2_orig_solic": formatar_hora(self.p2_orig_solic),
            "p1_orig_cedente": formatar_hora(self.p1_orig_cedente),
            "lanche_orig_cedente": formatar_hora(self.lanche_orig_cedente),
            "p2_orig_cedente": formatar_hora(self.p2_orig_cedente),
            "responsavel_troca": self.responsavel_troca,
            "revertido": self.revertido,
            "criado_em": self.criado_em.isoformat() if self.criado_em else None
        }

# ---------------------------------------------------------
# 3.2. SOLICITAÇÕES DE TROCA DEFINITIVA (Fluxo de Aprovação)
# ---------------------------------------------------------
class SolicitacoesTrocaDefinitiva(BaseModel):
    __tablename__ = 'solicitacoes_troca_definitiva'
    id = db.Column(db.Integer, primary_key=True)
    
    matricula_solicitante = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=False)
    matricula_cedente = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=False)
    dimensionamento_id = db.Column(db.Integer, db.ForeignKey('dimensionamento_pausas.id'), nullable=True)
    
    status = db.Column(db.String(30), default='PENDENTE_COORDENACAO') # PENDENTE_COORDENACAO, PENDENTE_TRAFEGO, APROVADO, REPROVADO
    
    responsavel_solicitacao = db.Column(db.String(100)) # Quem solicitou (Supervisão)
    responsavel_coordenacao = db.Column(db.String(100)) # Quem aprovou/reprovou na coordenação
    responsavel_trafego = db.Column(db.String(100))    # Quem aprovou/reprovou no tráfego
    
    motivo_reprovacao = db.Column(db.Text)
    observacao = db.Column(db.Text)
    
    data_solicitacao = db.Column(db.DateTime, server_default=func.now())
    data_decisao_coordenacao = db.Column(db.DateTime)
    data_decisao_trafego = db.Column(db.DateTime)

    def to_dict(self):
        return {
            "id": self.id,
            "matricula_solicitante": self.matricula_solicitante,
            "matricula_cedente": self.matricula_cedente,
            "dimensionamento_id": self.dimensionamento_id,
            "status": self.status,
            "responsavel_solicitacao": self.responsavel_solicitacao,
            "responsavel_coordenacao": self.responsavel_coordenacao,
            "responsavel_trafego": self.responsavel_trafego,
            "motivo_reprovacao": self.motivo_reprovacao,
            "observacao": self.observacao,
            "data_solicitacao": self.data_solicitacao.isoformat() if self.data_solicitacao else None,
            "data_decisao_coordenacao": self.data_decisao_coordenacao.isoformat() if self.data_decisao_coordenacao else None,
            "data_decisao_trafego": self.data_decisao_trafego.isoformat() if self.data_decisao_trafego else None
        }

# ---------------------------------------------------------
# 4. LOGS
# ---------------------------------------------------------
class FuncionariosLog(BaseModel):
    __tablename__ = 'funcionarios_log'
    id = db.Column(db.Integer, primary_key=True)
    metodo = db.Column(db.String(20), nullable=False)
    matricula_funcionario = db.Column(db.String(20), nullable=False)
    alterado_por = db.Column(db.String(100)) 
    id_usuario_alteracao = db.Column(db.Integer) 
    data_alteracao = db.Column(db.DateTime, server_default=func.now())
    detalhes = db.relationship('FuncionariosLogDetalhes', backref='log_pai', cascade="all, delete-orphan", lazy=True)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def to_dict(self):
        return {
            "id": self.id, "metodo": self.metodo, "matricula_funcionario": self.matricula_funcionario,
            "alterado_por": self.alterado_por, "id_usuario_alteracao": self.id_usuario_alteracao,
            "data_alteracao": self.data_alteracao.isoformat() if self.data_alteracao else None,
            "mudancas": [detalhe.to_dict() for detalhe in self.detalhes]
        }

class FuncionariosLogDetalhes(BaseModel):
    __tablename__ = 'funcionarios_log_detalhes'
    id = db.Column(db.Integer, primary_key=True)
    id_funcionarios_log = db.Column('id_log', db.Integer, db.ForeignKey('funcionarios_log.id'), nullable=False)
    campo_alterado = db.Column(db.String(50), nullable=False)
    valor_antigo = db.Column(db.Text)
    valor_novo = db.Column(db.Text)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def to_dict(self):
        return {"id": self.id, "campo_alterado": self.campo_alterado, "valor_antigo": self.valor_antigo, "valor_novo": self.valor_novo}

# ---------------------------------------------------------
# 5. REALTIME & HELPERS
# ---------------------------------------------------------
def formatar_hora(valor):
    if valor is None: return None
    if hasattr(valor, 'strftime'): return valor.strftime("%H:%M") 
    return str(valor)

class RealtimeCurvaBase(BaseModel):
    __abstract__ = True
    id_registro = db.Column(db.Integer, primary_key=True, autoincrement=True)
    Data_Hora_Completa = db.Column('data_hora_completa', db.DateTime)
    Data_Coleta = db.Column('data_coleta', db.Date)
    Hora_Coleta = db.Column('hora_coleta', db.Time)
    strategy = db.Column(db.String(50))
    id_fila = db.Column(db.Integer)
    name = db.Column(db.String(100), index=True)
    type = db.Column(db.String(50))
    timeout = db.Column(db.Integer)
    description = db.Column(db.String(255))
    paused = db.Column(db.Integer)
    loggedInDb = db.Column('loggedindb', db.Integer)
    loggedIn = db.Column('loggedin', db.Integer)
    available = db.Column(db.Integer)
    waiting = db.Column(db.Integer)
    talking = db.Column(db.Integer)
    busy = db.Column(db.Integer)
    inUse = db.Column('inuse', db.Integer)
    invalid = db.Column(db.Integer)
    notInUse = db.Column('notinuse', db.Integer)
    onHold = db.Column('onhold', db.Integer)
    ringing = db.Column(db.Integer)
    ringInUse = db.Column('ringinuse', db.Integer)
    unavailable = db.Column(db.Integer)
    unknown = db.Column(db.Integer)
    abandoned = db.Column(db.Integer)
    answered = db.Column(db.Integer)
    sumBillable = db.Column('sumbillable', db.BigInteger)
    sumHoldTime = db.Column('sumholdtime', db.BigInteger)
    total = db.Column(db.Integer)
    created_at = db.Column(db.DateTime, server_default=func.now())

    def to_dict(self):
        data = {}
        for column_attr in inspect(self.__class__).mapper.column_attrs:
            key = column_attr.key 
            value = getattr(self, key)
            if hasattr(value, 'isoformat'):
                if key == 'Hora_Coleta': data[key] = value.strftime('%H:%M:%S')
                else: data[key] = value.isoformat()
            elif hasattr(value, '__float__'): data[key] = float(value)
            else: data[key] = value
        return data

class RealtimeCurvaAtivo(RealtimeCurvaBase): __tablename__ = 'realtime_curva_ativo_mds'
class RealtimeCurvaComunidadesTerapeuticas(RealtimeCurvaBase): __tablename__ = 'realtime_curva_comunidades_terapeuticas'
class RealtimeCurvaEsporte(RealtimeCurvaBase): __tablename__ = 'realtime_curva_esporte'
class RealtimeCurvaGeneralista(RealtimeCurvaBase): __tablename__ = 'realtime_curva_generalista'
class RealtimeCurvaHelpDesk(RealtimeCurvaBase): __tablename__ = 'realtime_curva_help_desk'
class RealtimeCurvaEspecialistaMDS(RealtimeCurvaBase): __tablename__ = 'realtime_curva_mds_especialista'
class RealtimeCurvaOuvidoria(RealtimeCurvaBase): __tablename__ = 'realtime_curva_ouvidoria'
class RealtimeCurvaTeste(RealtimeCurvaBase): __tablename__ = 'realtime_curva_teste'

# ---------------------------------------------------------
# 6. ERLANG SIMULAÇÕES
# ---------------------------------------------------------
class ErlangSimulacoes(BaseModel):
    __tablename__ = 'erlang'
    id = db.Column(db.BigInteger, primary_key=True)
    data_criacao = db.Column(db.DateTime, nullable=False)
    vq = db.Column(db.String(50))
    canal = db.Column(db.String(50))
    param_ano_ref = db.Column(db.String(4))
    param_mes_ref = db.Column(db.String(20))
    param_simultaneidade = db.Column(db.Integer)
    param_end_time = db.Column(db.String(10)) 
    param_start_time = db.Column(db.String(10))
    param_intervalo = db.Column(db.Integer)
    param_shift_hours = db.Column(db.Integer)
    param_shrinkage = db.Column(db.Numeric(10, 2))
    param_target_sla = db.Column(db.Numeric(10, 2))
    param_target_time = db.Column(db.Integer)
    param_tma = db.Column(db.Integer)
    param_vq = db.Column(db.String(50))
    total_headcount_bruto = db.Column(db.Integer)
    total_headcount_liq = db.Column(db.Integer)
    total_media_sla = db.Column(db.Numeric(10, 2))
    total_media_tme = db.Column(db.Numeric(10, 2))
    total_volume = db.Column('total_volume_total', db.Integer)
    # lazy='select': carrega detalhes apenas quando acessados explicitamente
    # Evita JOIN automático em listagens de simulações
    detalhes = db.relationship('ErlangDetalhes', back_populates='simulacao', cascade="all, delete-orphan", lazy='select')

    def to_dict(self):
        return {
            "id": self.id, "data_criacao": self.data_criacao.strftime("%d/%m/%Y, %H:%M:%S") if self.data_criacao else None,
            "vq": self.vq,
            "canal": self.canal,
            "parametros": {
                "endTime": formatar_hora(self.param_end_time), "startTime": formatar_hora(self.param_start_time),
                "mes_ref": self.param_mes_ref, "ano_ref": self.param_ano_ref, "simultaneidade": self.param_simultaneidade,
                "intervalo": self.param_intervalo, "shiftHours": self.param_shift_hours,
                "shrinkage": float(self.param_shrinkage) if self.param_shrinkage is not None else 0,
                "targetSLA": float(self.param_target_sla) if self.param_target_sla is not None else 0,
                "targetTime": self.param_target_time, "tma": self.param_tma, "vq": self.param_vq
            },
            "totais": {
                "headcount_bruto": self.total_headcount_bruto, "headcount_liq": self.total_headcount_liq,
                "media_sla": str(self.total_media_sla) if self.total_media_sla is not None else "0.0",
                "media_tme": str(self.total_media_tme) if self.total_media_tme is not None else "0.0",
                "volume_total": self.total_volume
            },
            "detalhes": [d.to_dict() for d in self.detalhes]
        }

class ErlangDetalhes(BaseModel):
    __tablename__ = 'erlang_detalhes'
    id = db.Column(db.Integer, primary_key=True)
    simulacao_id = db.Column('erlang_id', db.BigInteger, db.ForeignKey('erlang.id'), nullable=False)
    simulacao = db.relationship('ErlangSimulacoes', back_populates='detalhes')
    hora = db.Column(db.Time)
    asa_previsto = db.Column(db.String(20)) 
    erlangs = db.Column(db.String(20))
    ocupacao = db.Column(db.String(20))
    sla_previsto = db.Column(db.String(20))
    staff_bruto = db.Column(db.Integer)
    staff_liquido = db.Column(db.Integer)
    volume = db.Column(db.Integer)
    def to_dict(self):
        return {
            "hora": formatar_hora(self.hora), "asa_previsto": str(self.asa_previsto) if self.asa_previsto else "0.0",
            "erlangs": str(self.erlangs) if self.erlangs else "0.0", "ocupacao": str(self.ocupacao) if self.ocupacao else "0.0",
            "sla_previsto": str(self.sla_previsto) if self.sla_previsto else "0.0", "staff_bruto": self.staff_bruto,
            "staff_liquido": self.staff_liquido, "volume": self.volume
        }


# ---------------------------------------------------------
# 7. HISTÓRICO DE LOGIN (WFM)
# ---------------------------------------------------------
class HistoricoLogin(BaseModel):
    __tablename__ = 'historico_login'

    id = db.Column(db.Integer, primary_key=True)
    id_agente = db.Column(db.Integer, nullable=False, index=True)
    servidor = db.Column(db.String(50))
    
    # Dados do Operador
    fullname = db.Column(db.String(255))
    email = db.Column(db.String(200))
    matricula = db.Column(db.String(50))
    supervisor = db.Column(db.String(200))
    coordenador = db.Column(db.String(200))

    # Tempos
    login_at = db.Column(db.DateTime, nullable=False)
    logout_at = db.Column(db.DateTime, index=True) # índice: filtramos frequentemente por NULL (sessão ativa)
    last_login_api = db.Column(db.DateTime)
    criado_em = db.Column(db.DateTime, server_default=func.now())

    def to_dict(self):
        # Calcula o tempo logado se tiver logout, senão calcula até "agora"
        tempo_sessao = None
        if self.login_at and self.logout_at:
            delta = self.logout_at - self.login_at
            tempo_sessao = str(delta).split('.')[0] # Formato H:M:S
        elif self.login_at and not self.logout_at:
            tempo_sessao = "Online"

        return {
            "id": self.id,
            "id_agente": self.id_agente,
            "servidor": self.servidor,
            "fullname": self.fullname,
            "matricula": self.matricula,
            "supervisor": self.supervisor,
            "coordenador": self.coordenador,
            "login_at": self.login_at.isoformat() if self.login_at else None,
            "logout_at": self.logout_at.isoformat() if self.logout_at else None,
            "tempo_sessao": tempo_sessao,
            "status": "Online" if self.logout_at is None else "Offline"
        }

# No final do arquivo models.py

class HistoricoEstadosTimeline(BaseModel):
    __tablename__ = 'historico_estados_timeline'

    id = db.Column(db.Integer, primary_key=True)
    id_agente = db.Column(db.Integer, nullable=False, index=True)
    fullname = db.Column(db.String(255))
    matricula = db.Column(db.String(50), index=True)
    servidor = db.Column(db.String(50))
    
    status_geral = db.Column(db.String(50), nullable=False) # idle, pause, talking...
    tipo_pausa = db.Column(db.String(100))
    motivo_pausa = db.Column(db.String(255))
    
    inicio_estado = db.Column(db.DateTime, nullable=False, index=True) # índice crítico: filtrado em todas as queries de timeline
    fim_estado = db.Column(db.DateTime)
    duracao_segundos = db.Column(db.Integer)
    
    criado_em = db.Column(db.DateTime, server_default=func.now())

    def to_dict(self):
        # Lógica para calcular duração em tempo real se o estado estiver aberto
        duracao = self.duracao_segundos
        status_fim = "Finalizado"
        
        if self.fim_estado is None:
            # Se está aberto, calcula: Agora - Inicio
            delta = datetime.now() - self.inicio_estado
            duracao = int(delta.total_seconds())
            status_fim = "Em Andamento"

        return {
            "id": self.id,
            "id_agente": self.id_agente,
            "matricula": self.matricula,
            "fullname": self.fullname,
            "status": self.status_geral,
            "detalhe": self.tipo_pausa,
            "motivo": self.motivo_pausa,
            "inicio": self.inicio_estado.strftime('%Y-%m-%d %H:%M:%S'),
            "fim": self.fim_estado.strftime('%Y-%m-%d %H:%M:%S') if self.fim_estado else None,
            "duracao_segundos": duracao,
            "duracao_formatada": str(timedelta(seconds=duracao)), # Ex: 0:05:30
            "estado_atual": status_fim
        }

# ---------------------------------------------------------
# 8. HISTÓRICO DE DESLIGAMENTO
# ---------------------------------------------------------
class FuncionariosDesligados(BaseModel):
    __tablename__ = 'funcionarios_desligados'

    funcionario_obj: Any

    id = db.Column(db.Integer, primary_key=True)
    matricula = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=False)
    nome_completo = db.Column(db.String(100))
    supervisor = db.Column(db.String(100))
    coordenador = db.Column(db.String(100))
    celula = db.Column(db.String(50))
    canal = db.Column(db.String(100))
    data_demissao = db.Column(db.Date)
    observacao = db.Column(db.Text)
    created_at = db.Column(db.DateTime(timezone=True), server_default=func.now())

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def to_dict(self):
        return {
            "id": self.id,
            "matricula": self.matricula,
            "nome_completo": self.nome_completo,
            "supervisor": self.supervisor,
            "coordenador": self.coordenador,
            "celula": self.celula,
            "canal": self.canal,
            "data_demissao": self.data_demissao.isoformat() if self.data_demissao else None,
            "observacao": self.observacao,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }

# ---------------------------------------------------------
# 8.0.1. FUNCIONÁRIOS AFASTADOS
# ---------------------------------------------------------
class FuncionariosAfastados(BaseModel):
    __tablename__ = 'funcionarios_afastados'

    funcionario_obj: Any

    id = db.Column(db.Integer, primary_key=True)
    matricula = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=False)
    nome_completo = db.Column(db.String(100))
    supervisor = db.Column(db.String(100))
    coordenador = db.Column(db.String(100))
    celula = db.Column(db.String(50))
    canal = db.Column(db.String(100))
    motivo = db.Column(db.String(255))
    data_inicio_afastamento = db.Column(db.Date, nullable=False)
    data_previsao_retorno = db.Column(db.Date)
    data_retorno = db.Column(db.Date)  # Data efetiva de retorno (preenchida ao finalizar)
    observacao = db.Column(db.Text)
    ativo = db.Column(db.Boolean, default=True)  # True = em afastamento, False = retornou
    created_at = db.Column(db.DateTime(timezone=True), server_default=func.now())
    updated_at = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def to_dict(self):
        return {
            "id": self.id,
            "matricula": self.matricula,
            "nome_completo": self.nome_completo,
            "supervisor": self.supervisor,
            "coordenador": self.coordenador,
            "celula": self.celula,
            "canal": self.canal,
            "motivo": self.motivo,
            "data_inicio_afastamento": self.data_inicio_afastamento.isoformat() if self.data_inicio_afastamento else None,
            "data_previsao_retorno": self.data_previsao_retorno.isoformat() if self.data_previsao_retorno else None,
            "data_retorno": self.data_retorno.isoformat() if self.data_retorno else None,
            "observacao": self.observacao,
            "ativo": self.ativo,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None
        }

# ---------------------------------------------------------
# 8.1. FUNCIONÁRIOS FÉRIAS
# ---------------------------------------------------------
class FuncionariosFerias(BaseModel):
    __tablename__ = 'funcionarios_ferias'

    funcionario_obj: Any

    id = db.Column(db.Integer, primary_key=True)
    matricula = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=False, index=True)
    codigo_dp = db.Column(db.String(50))
    contrato = db.Column(db.String(50))
    nome_completo = db.Column(db.String(100))
    num_chamado = db.Column(db.String(50))
    data_admissao = db.Column(db.Date)
    aquisicao = db.Column(db.String(50))
    limite = db.Column(db.Date)
    abono = db.Column(db.String(5))
    dias_abono = db.Column(db.Integer, nullable=True)
    decimo_terceiro = db.Column(db.String(5))
    periodo = db.Column(db.String(50))
    inicio_ferias = db.Column(db.Date)
    fim_ferias = db.Column(db.Date)
    total_dias = db.Column(db.Integer)
    retorno = db.Column(db.Date)

    # Campos legados para Filtros/Dashboards
    supervisor = db.Column(db.String(100))
    coordenador = db.Column(db.String(100))
    canal = db.Column(db.String(100))
    celula = db.Column(db.String(50))
    status_atual = db.Column(db.String(50))

    data_registro = db.Column(db.DateTime(timezone=True), server_default=func.now())
    update_at = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def to_dict(self):
        return {
            "id": self.id,
            "matricula": self.matricula,
            "codigo_dp": self.codigo_dp,
            "contrato": self.contrato,
            "nome_completo": self.nome_completo,
            "num_chamado": self.num_chamado,
            "data_admissao": self.data_admissao.isoformat() if self.data_admissao else None,
            "aquisicao": self.aquisicao,
            "limite": self.limite.isoformat() if self.limite else None,
            "abono": self.abono,
            "dias_abono": self.dias_abono,
            "decimo_terceiro": self.decimo_terceiro,
            "periodo": self.periodo,
            "inicio_ferias": self.inicio_ferias.isoformat() if self.inicio_ferias else None,
            "fim_ferias": self.fim_ferias.isoformat() if self.fim_ferias else None,
            "total_dias": self.total_dias,
            "retorno": self.retorno.isoformat() if self.retorno else None,
            
            "supervisor": self.supervisor,
            "coordenador": self.coordenador,
            "canal": self.canal,
            "celula": self.celula,
            "status_atual": self.status_atual,
            "data_registro": self.data_registro.isoformat() if self.data_registro else None,
            "update_at": self.update_at.isoformat() if self.update_at else None
        }

# ---------------------------------------------------------
# 8.2. FUNCIONÁRIOS FÉRIAS AQUISIÇÃO (Tabela Auxiliar)
# ---------------------------------------------------------
class FuncionariosFeriasAquisicao(BaseModel):
    __tablename__ = 'funcionarios_ferias_aquisicao'

    funcionario_obj: Any

    id = db.Column(db.Integer, primary_key=True)
    matricula = db.Column(db.String(20), db.ForeignKey('funcionarios.matricula'), nullable=False, index=True)
    periodo_inicio = db.Column(db.Date, nullable=False)
    periodo_fim = db.Column(db.Date, nullable=False)
    periodo_aquisitivo = db.Column(db.String(50), nullable=False)
    concessivo_fim = db.Column(db.Date, nullable=False)
    saldo_dias = db.Column(db.Integer, default=30)
    status = db.Column(db.String(50), default='Aberto')
    observacao = db.Column(db.String(255), nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), server_default=func.now())
    update_at = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def to_dict(self):
        return {
            "id": self.id,
            "matricula": self.matricula,
            "periodo_inicio": self.periodo_inicio.isoformat() if self.periodo_inicio else None,
            "periodo_fim": self.periodo_fim.isoformat() if self.periodo_fim else None,
            "periodo_aquisitivo": self.periodo_aquisitivo,
            "concessivo_fim": self.concessivo_fim.isoformat() if self.concessivo_fim else None,
            "saldo_dias": self.saldo_dias,
            "status": self.status,
            "observacao": self.observacao,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "update_at": self.update_at.isoformat() if self.update_at else None
        }

# ---------------------------------------------------------
# 9. FILAS (Telefonia e Multimeios)
# ---------------------------------------------------------
class FilasTelefonia(BaseModel):
    __tablename__ = 'filas_telefonia'

    id = db.Column(db.Integer, primary_key=True)
    servidor = db.Column(db.String(50), primary_key=True)
    name = db.Column(db.String(255))
    description = db.Column(db.String(255))
    strategy = db.Column(db.String(50))
    type = db.Column(db.String(50))
    timeout = db.Column(db.Integer)
    paused = db.Column(db.Integer)
    loggedindb = db.Column(db.Integer)
    loggedin = db.Column(db.Integer)
    available = db.Column(db.Integer)
    waiting = db.Column(db.Integer)
    talking = db.Column(db.Integer)
    busy = db.Column(db.Integer)
    inuse = db.Column(db.Integer)
    invalid = db.Column(db.Integer)
    notinuse = db.Column(db.Integer)
    onhold = db.Column(db.Integer)
    ringing = db.Column(db.Integer)
    ringinuse = db.Column(db.Integer)
    unavailable = db.Column(db.Integer)
    unknown = db.Column(db.Integer)
    abandoned = db.Column(db.Integer)
    answered = db.Column(db.Integer)
    sumbillable = db.Column(db.BigInteger)
    sumholdtime = db.Column(db.BigInteger)
    total = db.Column(db.Integer)
    atualizado_em = db.Column(db.DateTime, server_default=func.now())

    def to_dict(self):
        white_label_map = {
            "GENERALISTA": "Atendimento N1",
            "HELP_DESK": "Suporte Técnico N2",
            "OUVIDORIA": "Retenção & Fidelização",
            "MDS_ESPECIALISTA": "Relacionamento VIP",
            "ATIVO_MDS": "Cobrança & Ativo",
            "MESP": "Comercial & Expansão",
            "LIBRAS": "Backoffice & Triagem",
            "PA DIGITAL": "Omnichannel Digital",
            "PA_DIGITAL": "Omnichannel Digital",
        }
        raw_name = (self.name or "").strip()
        clean_name = white_label_map.get(raw_name.upper(), self.name)
        return {
            "id": self.id,
            "servidor": self.servidor,
            "name": clean_name,
            "description": self.description or clean_name,
            "strategy": self.strategy,
            "type": self.type,
            "timeout": self.timeout,
            "paused": self.paused,
            "loggedInDb": self.loggedindb,
            "loggedIn": self.loggedin,
            "available": self.available,
            "waiting": self.waiting,
            "talking": self.talking,
            "busy": self.busy,
            "inUse": self.inuse,
            "invalid": self.invalid,
            "notInUse": self.notinuse,
            "onHold": self.onhold,
            "ringing": self.ringing,
            "ringInUse": self.ringinuse,
            "unavailable": self.unavailable,
            "unknown": self.unknown,
            "abandoned": self.abandoned,
            "answered": self.answered,
            "sumBillable": self.sumbillable,
            "sumHoldTime": self.sumholdtime,
            "total": self.total,
            "atualizado_em": self.atualizado_em.isoformat() if self.atualizado_em else None
        }

class FilasMultimeios(BaseModel):
    __tablename__ = 'filas_multimeios'

    id = db.Column(db.Integer, primary_key=True)
    servidor = db.Column(db.String(50), primary_key=True)
    name = db.Column(db.String(255))
    description = db.Column(db.String(255))
    timeout = db.Column(db.Integer)
    strategy = db.Column(db.String(50))
    paused = db.Column(db.Integer)
    loggedindb = db.Column(db.Integer)
    loggedin = db.Column(db.Integer)
    available = db.Column(db.Integer)
    waiting = db.Column(db.Integer)
    atualizado_em = db.Column(db.DateTime, server_default=func.now())

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "timeout": self.timeout,
            "strategy": self.strategy,
            "paused": self.paused,
            "loggedInDb": self.loggedindb,
            "loggedIn": self.loggedin,
            "available": self.available,
            "waiting": self.waiting
        }

class FilasChat(BaseModel):
    __tablename__ = 'filas_chat'

    id = db.Column(db.Integer, primary_key=True)
    servidor = db.Column(db.String(50), primary_key=True)
    name = db.Column(db.String(255))
    description = db.Column(db.String(255))
    timeout = db.Column(db.Integer)
    strategy = db.Column(db.String(50))
    paused = db.Column(db.Integer)
    loggedindb = db.Column(db.Integer)
    loggedin = db.Column(db.Integer)
    available = db.Column(db.Integer)
    waiting = db.Column(db.Integer)
    atualizado_em = db.Column(db.DateTime, server_default=func.now())

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "timeout": self.timeout,
            "strategy": self.strategy,
            "paused": self.paused,
            "loggedInDb": self.loggedindb,
            "loggedIn": self.loggedin,
            "available": self.available,
            "waiting": self.waiting,
            "atualizado_em": self.atualizado_em.isoformat() if self.atualizado_em else None
        }

# ---------------------------------------------------------
# 10. RELATÓRIOS DE CHAMADAS (Calls Report)
# ---------------------------------------------------------
class CallsReport(BaseModel):
    __tablename__ = 'calls_report'
    
    id_bd = db.Column(db.Integer, primary_key=True)
    id = db.Column(db.BigInteger)
    type = db.Column(db.String(50))
    uniqueid = db.Column(db.String(100), unique=True)
    calleridnum = db.Column(db.String(50))
    calleridname = db.Column(db.String(100))
    queue = db.Column(db.String(100))
    queuecallerjoinat = db.Column(db.DateTime)
    queuecallerleaveat = db.Column(db.DateTime)
    position = db.Column(db.Integer)
    count = db.Column(db.Integer)
    queuecallerabandon = db.Column(db.Boolean)
    queuecallerabandonat = db.Column(db.DateTime)
    queuecallercomplete = db.Column(db.Boolean)
    queuecallercompleteat = db.Column(db.DateTime)
    queuecallerexit = db.Column(db.Boolean)
    queuecallerexitat = db.Column(db.DateTime)
    queuecallerexitreason = db.Column(db.String(100))
    hangup_by = db.Column(db.String(30))
    originalposition = db.Column(db.Integer)
    channel = db.Column(db.String(150))
    connectedlinenum = db.Column(db.String(50))
    connectedlinename = db.Column(db.String(100))
    accountcode = db.Column(db.String(50))
    context = db.Column(db.String(100))
    exten = db.Column(db.String(50))
    priority = db.Column(db.String(50))
    holdtime = db.Column(db.Integer)
    mohtime = db.Column(db.Integer)
    assigned = db.Column(db.Boolean)
    lastassignedto = db.Column(db.String(100))
    transfer = db.Column(db.Boolean)
    transfertype = db.Column(db.String(50))
    transferexten = db.Column(db.String(100))
    transferuniqueid = db.Column(db.String(100))
    disposition = db.Column(db.String(50))
    seconddisposition = db.Column(db.String(50))
    thirddisposition = db.Column(db.String(50))
    queuecallerenterreason = db.Column(db.Integer)
    note = db.Column(db.Text)
    linkedid = db.Column(db.String(100))
    createdat = db.Column(db.DateTime)
    updatedat = db.Column(db.DateTime)
    
    def to_dict(self):
        return {
            "id_bd": self.id_bd,
            "id": self.id,
            "type": self.type,
            "uniqueid": self.uniqueid,
            "calleridnum": self.calleridnum,
            "calleridname": self.calleridname,
            "queue": self.queue,
            "queuecallerjoinAt": self.queuecallerjoinat.isoformat() if self.queuecallerjoinat else None,
            "queuecallerleaveAt": self.queuecallerleaveat.isoformat() if self.queuecallerleaveat else None,
            "position": self.position,
            "count": self.count,
            "queuecallerabandon": self.queuecallerabandon,
            "queuecallerabandonAt": self.queuecallerabandonat.isoformat() if self.queuecallerabandonat else None,
            "queuecallercomplete": self.queuecallercomplete,
            "queuecallercompleteAt": self.queuecallercompleteat.isoformat() if self.queuecallercompleteat else None,
            "queuecallerexit": self.queuecallerexit,
            "queuecallerexitAt": self.queuecallerexitat.isoformat() if self.queuecallerexitat else None,
            "queuecallerexitreason": self.queuecallerexitreason,
            "hangup_by": self.hangup_by,
            "originalposition": self.originalposition,
            "channel": self.channel,
            "connectedlinenum": self.connectedlinenum,
            "connectedlinename": self.connectedlinename,
            "accountcode": self.accountcode,
            "context": self.context,
            "exten": self.exten,
            "priority": self.priority,
            "holdtime": self.holdtime,
            "mohtime": self.mohtime,
            "assigned": self.assigned,
            "lastAssignedTo": self.lastassignedto,
            "transfer": self.transfer,
            "transfertype": self.transfertype,
            "transferexten": self.transferexten,
            "transferuniqueid": self.transferuniqueid,
            "disposition": self.disposition,
            "secondDisposition": self.seconddisposition,
            "thirdDisposition": self.thirddisposition,
            "queuecallerenterreason": self.queuecallerenterreason,
            "note": self.note,
            "linkedid": self.linkedid,
            "createdAt": self.createdat.isoformat() if self.createdat else None,
            "updatedAt": self.updatedat.isoformat() if self.updatedat else None
        }


# ---------------------------------------------------------
# 14. LOG DE ACESSO WFM
# ---------------------------------------------------------
class LogAcessoWfm(BaseModel):
    __tablename__ = 'log_acesso_wfm'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    id_usuario = db.Column(db.Integer, db.ForeignKey('usuarios.id'), nullable=False)
    matricula = db.Column(db.String(50), index=True)
    nome = db.Column(db.String(100), nullable=False)
    login = db.Column(db.String(50), nullable=False)
    perfil = db.Column(db.String(100))
    data_login = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now())
    data_logout = db.Column(db.DateTime(timezone=True), nullable=True, index=True) # índice: filtramos por NULL para sessões ativas

    def to_dict(self):
        duracao = None
        if self.data_login and self.data_logout:
            delta = self.data_logout - self.data_login
            total = int(delta.total_seconds())
            h, rem = divmod(total, 3600)
            m, s = divmod(rem, 60)
            duracao = f"{h:02d}:{m:02d}:{s:02d}"

        return {
            "id": self.id,
            "id_usuario": self.id_usuario,
            "matricula": self.matricula,
            "nome": self.nome,
            "login": self.login,
            "perfil": self.perfil,
            "data_login": self.data_login.isoformat() if self.data_login else None,
            "data_logout": self.data_logout.isoformat() if self.data_logout else None,
            "duracao_sessao": duracao,
            "status": "Online" if self.data_logout is None else "Offline"
        }


class PermissaoPerfil(BaseModel):
    __tablename__ = 'permissoes_perfil'
    __table_args__ = (
        db.UniqueConstraint('perfil', 'permissao', 'subpermissao', name='uq_permissao_perfil'),
    )

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    perfil = db.Column(db.String(100), nullable=False, index=True)
    permissao = db.Column(db.String(100), nullable=False, index=True)
    subpermissao = db.Column(db.String(100), nullable=False, default='', server_default='')
    permitido = db.Column(db.Boolean, nullable=False, default=True)


# ---------------------------------------------------------
# 14.1. SESSOES AUTENTICADAS DO PAINEL WFM
# ---------------------------------------------------------
class SessaoUsuario(BaseModel):
    __tablename__ = 'sessoes_usuario'

    id = db.Column(db.String(36), primary_key=True)
    legacy_log_id = db.Column(db.Integer, nullable=True, unique=True)
    usuario_id = db.Column(
        db.Integer,
        db.ForeignKey('usuarios.id', ondelete='RESTRICT'),
        nullable=False,
        index=True,
    )
    token_hash = db.Column(db.String(64), nullable=True, unique=True)
    criada_em = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now())
    ultima_atividade_em = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    encerrada_em = db.Column(db.DateTime(timezone=True), nullable=True)
    status = db.Column(db.String(20), nullable=False, default='active', server_default='active', index=True)
    motivo_encerramento = db.Column(db.String(100), nullable=True)
    ip_criacao = db.Column(db.String(45), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)

    # Snapshots preservam o valor auditado mesmo se o cadastro mudar depois.
    login = db.Column(db.String(50), nullable=False)
    matricula = db.Column(db.String(50), nullable=True)
    nome = db.Column(db.String(100), nullable=False)
    perfil = db.Column(db.String(100), nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    usuario = db.relationship('Usuarios', lazy='joined')

    @staticmethod
    def _duracao_hhmmss(inicio, fim):
        if not inicio or not fim:
            return None
        total = max(0, int((fim - inicio).total_seconds()))
        horas, resto = divmod(total, 3600)
        minutos, segundos = divmod(resto, 60)
        return f"{horas:02d}:{minutos:02d}:{segundos:02d}"

    def to_dict(self):
        fim_confiavel = self.ultima_atividade_em if self.status == 'expired' else self.encerrada_em
        dispositivo = self.user_agent[:120] if self.user_agent else None
        return {
            'id': self.id,
            'session_id': self.id,
            'id_usuario': self.usuario_id,
            'usuario_id': self.usuario_id,
            'login': self.login,
            'matricula': self.matricula,
            'nome': self.nome,
            'perfil': self.perfil,
            'data_login': self.criada_em.isoformat() if self.criada_em else None,
            'data_logout': self.encerrada_em.isoformat() if self.encerrada_em else None,
            'ultima_atividade': self.ultima_atividade_em.isoformat() if self.ultima_atividade_em else None,
            'status': self.status,
            'motivo_encerramento': self.motivo_encerramento,
            'duracao_sessao': self._duracao_hhmmss(self.criada_em, fim_confiavel),
            'dispositivo': dispositivo,
        }

# ---------------------------------------------------------
# 11. TICKETS DISQUE SOCIAL 121
# ---------------------------------------------------------
class TicketsDisqueSocial121(BaseModel):
    __tablename__ = 'tickets_disquesocial_121'
    
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    data_abertura = db.Column(db.DateTime, nullable=False)
    canal_atendimento = db.Column(db.String(50))
    ticket_pai = db.Column(db.String(50))
    ticket_filho = db.Column(db.String(50))
    tipo_atendimento = db.Column(db.String(100))
    nome_do_mes = db.Column(db.String(20))
    ano = db.Column(db.Integer)

    def to_dict(self):
        return {
            "id": self.id,
            "data_abertura": self.data_abertura.isoformat() if self.data_abertura else None,
            "canal_atendimento": self.canal_atendimento,
            "ticket_pai": self.ticket_pai,
            "ticket_filho": self.ticket_filho,
            "tipo_atendimento": self.tipo_atendimento,
            "nome_do_mes": self.nome_do_mes,
            "ano": self.ano
        }

# ---------------------------------------------------------
# 10. OCORRÊNCIAS OPERACIONAIS
# ---------------------------------------------------------
class OcorrenciasOperacionais(BaseModel):
    __tablename__ = 'ocorrencias_operacionais'
    
    id = db.Column(db.Integer, primary_key=True)
    ticket = db.Column(db.String(50))
    responsavel_sistema = db.Column(db.String(100))
    data_inicio = db.Column(db.Date)
    hora_inicio = db.Column(db.Time)
    data_fim = db.Column(db.Date)
    hora_fim = db.Column(db.Time)
    duracao = db.Column(db.String(50))
    nomesolicitante = db.Column(db.String(100))
    nomeresponsavel = db.Column(db.String(100))
    status_ticket = db.Column(db.String(50))
    tipo_ocorrencia = db.Column(db.String(100))
    sistemas_inoperantes = db.Column(db.Text)
    canais_atendimento = db.Column(db.Text)
    tipos_atendimento = db.Column(db.Text)
    descricao = db.Column(db.Text)
    created_at = db.Column(db.DateTime, server_default=func.now())

    def to_dict(self):
        return {
            "id": self.id,
            "ticket": self.ticket,
            "responsavel_sistema": self.responsavel_sistema,
            "data_inicio": self.data_inicio.isoformat() if self.data_inicio else None,
            "hora_inicio": self.hora_inicio.strftime('%H:%M:%S') if self.hora_inicio else None,
            "data_fim": self.data_fim.isoformat() if self.data_fim else None,
            "hora_fim": self.hora_fim.strftime('%H:%M:%S') if self.hora_fim else None,
            "duracao": self.duracao,
            "nomesolicitante": self.nomesolicitante,
            "nomeresponsavel": self.nomeresponsavel,
            "status_ticket": self.status_ticket,
            "tipo_ocorrencia": self.tipo_ocorrencia,
            "sistemas_inoperantes": self.sistemas_inoperantes,
            "canais_atendimento": self.canais_atendimento,
            "tipos_atendimento": self.tipos_atendimento,
            "descricao": self.descricao,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }

# ---------------------------------------------------------
# 11. GESTÃO DE CAMPANHAS WFM
# ---------------------------------------------------------
class WfmCampanhas(BaseModel):
    __tablename__ = 'wfm_campanhas'
    
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    
    # DADOS GERAIS
    nome = db.Column(db.String(255), nullable=False)
    data_inicio = db.Column(db.Date, nullable=False)
    data_fim = db.Column(db.Date, nullable=False)
    
    # PÚBLICO ALVO
    vqs_participantes = db.Column(db.JSON)
    celulas_participantes = db.Column(db.JSON)
    
    # MÉTRICAS E METAS
    meta_aderencia = db.Column(db.Numeric(5, 2))
    meta_abs = db.Column(db.Numeric(5, 2))
    meta_qualidade = db.Column(db.Numeric(5, 2))
    meta_pausas = db.Column(db.Numeric(5, 2))
    
    # REGRAS DE HABILITAÇÃO
    min_aderencia_equipe = db.Column(db.Numeric(5, 2), server_default='80.00')
    max_abs_operador = db.Column(db.Numeric(5, 2), server_default='0.00')
    bloquear_sancao = db.Column(db.Boolean, default=True)
    
    # PREMIAÇÃO
    tipo_premio = db.Column(db.String(50), nullable=False) # 'folga' ou 'saida'
    data_premio = db.Column(db.Date, nullable=False)
    quantidade_operadores = db.Column(db.Integer, server_default='3')
    quantidade_supervisores = db.Column(db.Integer, server_default='3')
    
    # AUDITORIA
    criado_por = db.Column(db.String(100), nullable=False)
    criado_em = db.Column(db.DateTime(timezone=True), server_default=func.now())
    atualizado_em = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    # STATUS
    ativo = db.Column(db.Boolean, default=True)

    def to_dict(self):
        return {
            "id": self.id,
            "nome": self.nome,
            "data_inicio": self.data_inicio.isoformat() if self.data_inicio else None,
            "data_fim": self.data_fim.isoformat() if self.data_fim else None,
            "vqs_participantes": self.vqs_participantes,
            "celulas_participantes": self.celulas_participantes,
            "meta_aderencia": float(self.meta_aderencia) if self.meta_aderencia else None,
            "meta_abs": float(self.meta_abs) if self.meta_abs else None,
            "meta_qualidade": float(self.meta_qualidade) if self.meta_qualidade else None,
            "meta_pausas": float(self.meta_pausas) if self.meta_pausas else None,
            "min_aderencia_equipe": float(self.min_aderencia_equipe) if self.min_aderencia_equipe else None,
            "max_abs_operador": float(self.max_abs_operador) if self.max_abs_operador else None,
            "bloquear_sancao": self.bloquear_sancao,
            "tipo_premio": self.tipo_premio,
            "data_premio": self.data_premio.isoformat() if self.data_premio else None,
            "quantidade_operadores": self.quantidade_operadores,
            "quantidade_supervisores": self.quantidade_supervisores,
            "criado_por": self.criado_por,
            "criado_em": self.criado_em.isoformat() if self.criado_em else None,
            "atualizado_em": self.atualizado_em.isoformat() if self.atualizado_em else None,
            "ativo": self.ativo
        }

class WfmAbonos(BaseModel):
    __tablename__ = 'wfm_abonos'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    data_cadastro = db.Column(db.DateTime, server_default=func.now())
    registrado_por = db.Column(db.String(255), nullable=False)
    
    indicador = db.Column(db.String(100), nullable=False)
    abrangencia = db.Column(db.String(50), nullable=False)
    
    data_inicio = db.Column(db.Date, nullable=False)
    data_fim = db.Column(db.Date, nullable=False)
    
    matricula = db.Column(db.String(50), nullable=True)
    equipe = db.Column(db.String(255), nullable=True)
    motivo = db.Column(db.Text, nullable=False)
    anexo_imagem = db.Column(db.Text, nullable=True)
    tipo_pausa = db.Column(db.String(100), nullable=True)

    aprovado = db.Column(db.Boolean, default=False)
    aprovado_por = db.Column(db.String(255), nullable=True)
    data_aprovacao = db.Column(db.DateTime, nullable=True)

    def to_dict(self, incluir_anexo=True, tem_anexo=None):
        """
        incluir_anexo=False evita serializar (e acessar) a imagem base64.
        Nesse caso, informe `tem_anexo` ja calculado no SQL para nao disparar
        o carregamento da coluna adiada (deferred) registro a registro.
        """
        dados = {
            "id": self.id,
            "data_cadastro": self.data_cadastro.isoformat() if self.data_cadastro else None,
            "registrado_por": self.registrado_por,
            "indicador": self.indicador,
            "abrangencia": self.abrangencia,
            "data_inicio": self.data_inicio.isoformat() if self.data_inicio else None,
            "data_fim": self.data_fim.isoformat() if self.data_fim else None,
            "matricula": self.matricula,
            "equipe": self.equipe,
            "motivo": self.motivo,
            "tipo_pausa": self.tipo_pausa,
            "aprovado": self.aprovado,
            "aprovado_por": self.aprovado_por,
            "data_aprovacao": self.data_aprovacao.isoformat() if self.data_aprovacao else None
        }
        if incluir_anexo:
            dados["anexo_imagem"] = self.anexo_imagem
            dados["tem_anexo"] = bool(self.anexo_imagem)
        else:
            dados["tem_anexo"] = bool(tem_anexo)
        return dados


# ---------------------------------------------------------
# 15. TELEFONIA GENÉRICA (WebRTC / Asterisk PJSIP / Intraday)
# ---------------------------------------------------------
class TelefoniaFilasConfig(BaseModel):
    __tablename__ = 'telefonia_filas_config'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    codigo = db.Column(db.String(80), unique=True, nullable=False, index=True)
    nome_exibicao = db.Column(db.String(120), nullable=False)
    descricao = db.Column(db.String(255))
    asterisk_queue = db.Column(db.String(80), unique=True, nullable=False, index=True)
    ramal_acesso = db.Column(db.String(20), nullable=True)
    strategy = db.Column(db.String(50), default='rrmemory')
    timeout = db.Column(db.Integer, default=20)
    service_level_seconds = db.Column(db.Integer, default=20)
    max_wait_seconds = db.Column(db.Integer, default=300)
    canal = db.Column(db.String(30), default='voz')
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    criado_em = db.Column(db.DateTime(timezone=True), server_default=func.now())
    atualizado_em = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def to_dict(self):
        return {
            "id": self.id,
            "codigo": self.codigo,
            "nome_exibicao": self.nome_exibicao,
            "descricao": self.descricao or self.nome_exibicao,
            "asterisk_queue": self.asterisk_queue,
            "ramal_acesso": self.ramal_acesso,
            "strategy": self.strategy,
            "timeout": self.timeout,
            "service_level_seconds": self.service_level_seconds,
            "max_wait_seconds": 300 if self.max_wait_seconds is None else int(self.max_wait_seconds),
            "canal": self.canal,
            "ativo": self.ativo,
            "criado_em": self.criado_em.isoformat() if self.criado_em else None,
            "atualizado_em": self.atualizado_em.isoformat() if self.atualizado_em else None,
        }


class TelefoniaRamais(BaseModel):
    __tablename__ = 'telefonia_ramais'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    ramal = db.Column(db.String(20), unique=True, nullable=False, index=True)
    sip_username = db.Column(db.String(50), unique=True, nullable=False)
    sip_secret = db.Column(db.String(120), nullable=False)
    display_name = db.Column(db.String(120))
    webrtc_enabled = db.Column(db.Boolean, default=True, nullable=False)
    allow_internal_calls = db.Column(db.Boolean, default=False, nullable=False)
    matricula = db.Column(db.String(20), index=True)
    usuario_id = db.Column(db.Integer, index=True)
    queues = db.Column(db.Text, default='atendimento_n1')
    status_registro = db.Column(db.String(30), default='offline')
    ultimo_ip = db.Column(db.String(64))
    ultimo_registro_em = db.Column(db.DateTime(timezone=True))
    ativo = db.Column(db.Boolean, default=True, nullable=False)
    criado_em = db.Column(db.DateTime(timezone=True), server_default=func.now())
    atualizado_em = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def to_dict(self, include_secret=False):
        data = {
            "id": self.id,
            "ramal": self.ramal,
            "sip_username": self.sip_username,
            "display_name": self.display_name,
            "webrtc_enabled": self.webrtc_enabled,
            "allow_internal_calls": bool(self.allow_internal_calls),
            "matricula": self.matricula,
            "usuario_id": self.usuario_id,
            "queues": [q.strip() for q in (self.queues or '').split(',') if q.strip()],
            "status_registro": self.status_registro,
            "ultimo_ip": self.ultimo_ip,
            "ultimo_registro_em": self.ultimo_registro_em.isoformat() if self.ultimo_registro_em else None,
            "ativo": self.ativo,
            "criado_em": self.criado_em.isoformat() if self.criado_em else None,
            "atualizado_em": self.atualizado_em.isoformat() if self.atualizado_em else None,
        }
        if include_secret:
            data["sip_secret"] = self.sip_secret
        return data


class TelefoniaPausasConfig(BaseModel):
    __tablename__ = 'telefonia_pausas_config'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    codigo = db.Column(db.String(60), unique=True, nullable=False, index=True)
    nome = db.Column(db.String(100), nullable=False)
    descricao = db.Column(db.String(255))
    tempo_maximo_seg = db.Column(db.Integer, nullable=True)
    produtiva = db.Column(db.Boolean, default=False, nullable=False)
    ativa = db.Column(db.Boolean, default=True, nullable=False)
    ordem = db.Column(db.Integer, default=0, nullable=False)
    criado_em = db.Column(db.DateTime(timezone=True), server_default=func.now())
    atualizado_em = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def to_dict(self):
        return {
            "id": self.id,
            "codigo": self.codigo,
            "nome": self.nome,
            "descricao": self.descricao or self.nome,
            "tempo_maximo_seg": self.tempo_maximo_seg,
            "produtiva": bool(self.produtiva),
            "ativa": bool(self.ativa),
            "ordem": int(self.ordem or 0),
            "criado_em": self.criado_em.isoformat() if self.criado_em else None,
            "atualizado_em": self.atualizado_em.isoformat() if self.atualizado_em else None,
        }


class TelefoniaConfig(BaseModel):
    __tablename__ = 'telefonia_config'

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    chave = db.Column(db.String(50), unique=True, nullable=False, default='default')
    transfer_mode = db.Column(db.String(30), nullable=False, default='ambos')
    transfer_targets = db.Column(db.String(30), nullable=False, default='ambos')
    transfer_queue_announce_enabled = db.Column(db.Boolean, nullable=False, default=True)
    criado_em = db.Column(db.DateTime(timezone=True), server_default=func.now())
    atualizado_em = db.Column(db.DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    def to_dict(self):
        return {
            "id": self.id,
            "chave": self.chave,
            "transfer_mode": (self.transfer_mode or 'ambos').strip().lower(),
            "transfer_targets": (self.transfer_targets or 'ambos').strip().lower(),
            "transfer_queue_announce_enabled": bool(self.transfer_queue_announce_enabled),
            "updated_at": self.atualizado_em.isoformat() if self.atualizado_em else None,
        }


class TelefoniaCurvasIntraday(RealtimeCurvaBase):
    __tablename__ = 'telefonia_curvas_intraday'
    __table_args__ = (
        db.UniqueConstraint('queue_codigo', 'data_coleta', 'hora_coleta', name='uq_telefonia_curva_slot'),
    )

    queue_codigo = db.Column(db.String(80), nullable=False, index=True)
    servidor = db.Column(db.String(50), default='PABX_PRINCIPAL')


