CREATE TABLE IF NOT EXISTS public.funcionarios_ferias_aquisicao (
    id SERIAL PRIMARY KEY,
    matricula VARCHAR(20) NOT NULL REFERENCES public.funcionarios(matricula),
    periodo_inicio DATE NOT NULL,
    periodo_fim DATE NOT NULL,
    periodo_aquisitivo VARCHAR(50) NOT NULL,
    concessivo_fim DATE NOT NULL,
    saldo_dias INTEGER DEFAULT 30,
    status VARCHAR(50) DEFAULT 'Aberto',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    update_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
