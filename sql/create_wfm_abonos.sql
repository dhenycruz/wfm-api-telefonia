-- Script para PostgreSQL
CREATE TABLE wfm_abonos (
    id SERIAL PRIMARY KEY,
    data_cadastro TIMESTAMP DEFAULT CURRENT_TIMESTAMP, 
    registrado_por VARCHAR(255) NOT NULL,            
    
    indicador VARCHAR(100) NOT NULL,                 -- Ex: 'Aderência de Pausa'
    abrangencia VARCHAR(50) NOT NULL,                -- 'Global', 'Equipe' ou 'Individual'
    
    data_inicio DATE NOT NULL,                        -- Início do período afetado
    data_fim DATE NOT NULL,                           -- Fim do período afetado
    
    matricula VARCHAR(50) NULL,                      
    equipe VARCHAR(255) NULL,                         
    motivo TEXT NOT NULL,                             
    anexo_imagem TEXT NULL,                           -- Base64 da imagem (opcional)

    -- Controle de Aprovação
    aprovado BOOLEAN DEFAULT FALSE,                   -- Apenas TRUE aplica o abono
    aprovado_por VARCHAR(255) NULL,
    data_aprovacao TIMESTAMP NULL
);

CREATE INDEX idx_wfm_abonos_periodo ON wfm_abonos (data_inicio, data_fim);
CREATE INDEX idx_wfm_abonos_aprovacao ON wfm_abonos (aprovado);
