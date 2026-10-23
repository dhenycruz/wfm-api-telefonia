-- Adiciona a coluna id_bd como SERIAL (auto-incremento)
ALTER TABLE calls_report ADD COLUMN IF NOT EXISTS id_bd SERIAL;

-- Remove a chave primária atual (que era uniqueid)
ALTER TABLE calls_report DROP CONSTRAINT IF EXISTS calls_report_pkey;

-- Define id_bd como a nova chave primária
ALTER TABLE calls_report ADD PRIMARY KEY (id_bd);

-- Garante que uniqueid continue sendo único (para o ON CONFLICT funcionar)
ALTER TABLE calls_report ADD CONSTRAINT calls_report_uniqueid_key UNIQUE (uniqueid);
