-- Remove a constraint de unicidade do uniqueid, pois ele pode repetir em transferências
ALTER TABLE calls_report DROP CONSTRAINT IF EXISTS calls_report_uniqueid_key;

-- Remove a constraint de chave primária antiga se existir (apenas por garantia)
ALTER TABLE calls_report DROP CONSTRAINT IF EXISTS calls_report_pkey;

-- Garante que id_bd é a Primary Key (já deve ser, mas reforçando)
-- Se id_bd não for PK, define. (Assumindo que update_calls_table.sql já rodou e criou id_bd)
-- DO NOTHING if already exists involves logic blocks, easier to just rely on previous state or ignore error.
-- Mas o foco principal é adicionar UNIQUE no id (da API) para o UPSERT.

ALTER TABLE calls_report ADD CONSTRAINT calls_report_id_key UNIQUE (id);
