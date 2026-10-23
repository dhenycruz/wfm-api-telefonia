-- Criação da tabela para filas de telefonia
CREATE TABLE IF NOT EXISTS filas_telefonia (
    id INTEGER PRIMARY KEY,
    name VARCHAR(255),
    description VARCHAR(255),
    strategy VARCHAR(50),
    type VARCHAR(50),
    timeout INTEGER,
    paused INTEGER,
    loggedindb INTEGER,
    loggedin INTEGER,
    available INTEGER,
    waiting INTEGER,
    talking INTEGER,
    busy INTEGER,
    inuse INTEGER,
    invalid INTEGER,
    notinuse INTEGER,
    onhold INTEGER,
    ringing INTEGER,
    ringinuse INTEGER,
    unavailable INTEGER,
    unknown INTEGER,
    abandoned INTEGER,
    answered INTEGER,
    sumbillable BIGINT,
    sumholdtime BIGINT,
    total INTEGER,
    atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Criação da tabela para filas de multimeios (chat, openchannel)
-- Atualizado para conter apenas os campos retornados pela API
CREATE TABLE IF NOT EXISTS filas_multimeios (
    id INTEGER PRIMARY KEY,
    name VARCHAR(255),
    description VARCHAR(255),
    timeout INTEGER,
    strategy VARCHAR(50),
    paused INTEGER,
    loggedindb INTEGER,
    loggedin INTEGER,
    available INTEGER,
    waiting INTEGER,
    atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
