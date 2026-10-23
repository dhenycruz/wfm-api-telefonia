-- =========================================================
-- SCRIPT DE CRIAÇÃO: GESTÃO DE CAMPANHAS WFM
-- Banco de Dados: PostgreSQL
-- =========================================================

-- 1. Criação da Tabela Principal
CREATE TABLE IF NOT EXISTS wfm_campanhas (
    id SERIAL PRIMARY KEY,
    -- DADOS GERAIS
    nome VARCHAR(255) NOT NULL,
    data_inicio DATE NOT NULL,
    data_fim DATE NOT NULL,
    -- PÚBLICO ALVO
    -- Utilizamos TEXT[] (Array) para armazenar múltiplas Filas ou Células de forma eficiente
    vqs_participantes TEXT[] DEFAULT '{}',
    celulas_participantes TEXT[] DEFAULT '{}',
    -- MÉTRICAS E METAS (Indicadores avaliados)
    meta_aderencia NUMERIC(5,2),
    meta_abs NUMERIC(5,2),
    meta_qualidade NUMERIC(5,2),
    meta_pausas NUMERIC(5,2),
    -- REGRAS DE HABILITAÇÃO (Critérios de corte)
    min_aderencia_equipe NUMERIC(5,2) DEFAULT 80.00,
    max_abs_operador NUMERIC(5,2) DEFAULT 0.00,
    bloquear_sancao BOOLEAN DEFAULT TRUE,
    -- PREMIAÇÃO
    tipo_premio VARCHAR(50) NOT NULL, -- 'folga' ou 'saida'
    data_premio DATE NOT NULL,
    quantidade_operadores INTEGER DEFAULT 3,
    quantidade_supervisores INTEGER DEFAULT 3,
    -- AUDITORIA (Rastreabilidade)
    criado_por VARCHAR(100) NOT NULL, -- Matrícula ou Nome do usuário que cadastrou
    criado_em TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    atualizado_em TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    -- STATUS DO REGISTRO
    ativo BOOLEAN DEFAULT TRUE
);

-- 2. Índices de Performance para buscas rápidas
CREATE INDEX IF NOT EXISTS idx_wfm_campanhas_periodo ON wfm_campanhas (data_inicio, data_fim);
CREATE INDEX IF NOT EXISTS idx_wfm_campanhas_ativo ON wfm_campanhas (ativo);

-- 3. Automação do campo 'atualizado_em'
-- Esta função e trigger garantem que a data de atualização seja sempre precisa
CREATE OR REPLACE FUNCTION trigger_set_timestamp()
RETURNS TRIGGER AS $$
BEGIN
  NEW.atualizado_em = NOW();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_wfm_campanhas_updated_at ON wfm_campanhas;
CREATE TRIGGER trg_wfm_campanhas_updated_at
BEFORE UPDATE ON wfm_campanhas
FOR EACH ROW
EXECUTE FUNCTION trigger_set_timestamp();

-- 4. Comentários para Documentação (Dicionário de Dados)
COMMENT ON TABLE wfm_campanhas IS 'Armazena as configurações e regras de campanhas de performance do WFM.';
COMMENT ON COLUMN wfm_campanhas.vqs_participantes IS 'Array de strings com os nomes das VQS/Filas participantes.';
COMMENT ON COLUMN wfm_campanhas.tipo_premio IS 'Define se o prêmio é Folga (folga) ou Saída Antecipada (saida).';
COMMENT ON COLUMN wfm_campanhas.criado_por IS 'Identificação do administrador que realizou o cadastro da campanha.';
