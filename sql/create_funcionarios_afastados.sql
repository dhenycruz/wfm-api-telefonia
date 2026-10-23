-- Criação da tabela funcionarios_afastados
CREATE TABLE IF NOT EXISTS public.funcionarios_afastados (
    id SERIAL PRIMARY KEY,
    matricula VARCHAR(20) NOT NULL REFERENCES public.funcionarios(matricula),
    nome_completo VARCHAR(100),
    supervisor VARCHAR(100),
    coordenador VARCHAR(100),
    celula VARCHAR(50),
    canal VARCHAR(100),
    motivo VARCHAR(255),
    data_inicio_afastamento DATE NOT NULL,
    data_previsao_retorno DATE,
    observacao TEXT,
    ativo BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
