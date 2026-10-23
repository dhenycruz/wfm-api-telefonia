CREATE TABLE funcionarios_desligados (
    id SERIAL PRIMARY KEY,
    matricula VARCHAR(20) NOT NULL,
    nome_completo VARCHAR(100),
    supervisor VARCHAR(100),
    coordenador VARCHAR(100),
    celula VARCHAR(50),
    canal VARCHAR(100),
    data_demissao DATE,
    observacao TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Optional: Add foreign key constraint if you want to ensure consistency, 
-- though historical data might sometimes outlive the source in some designs.
-- ALTER TABLE funcionarios_desligados 
-- ADD CONSTRAINT fk_funcionarios_desligados_matricula 
-- FOREIGN KEY (matricula) REFERENCES funcionarios(matricula);
