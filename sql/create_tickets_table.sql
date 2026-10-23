CREATE TABLE IF NOT EXISTS tickets_disquesocial_121 (
    id SERIAL PRIMARY KEY,
    data_abertura TIMESTAMP NOT NULL,
    canal_atendimento VARCHAR(50),
    ticket_pai VARCHAR(50),
    ticket_filho VARCHAR(50),
    tipo_atendimento VARCHAR(100),
    nome_do_mes VARCHAR(20),
    ano INTEGER
);
