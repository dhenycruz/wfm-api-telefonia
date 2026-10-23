CREATE TABLE IF NOT EXISTS ocorrencias_operacionais (
    id SERIAL PRIMARY KEY,
    ticket VARCHAR(50),
    responsavel_sistema VARCHAR(100),
    data_inicio DATE,
    hora_inicio TIME,
    data_fim DATE,
    hora_fim TIME,
    duracao VARCHAR(50),
    nomesolicitante VARCHAR(100),
    nomeresponsavel VARCHAR(100),
    status_ticket VARCHAR(50),
    tipo_ocorrencia VARCHAR(100),
    sistemas_inoperantes TEXT,
    canais_atendimento TEXT,
    tipos_atendimento TEXT,
    descricao TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
