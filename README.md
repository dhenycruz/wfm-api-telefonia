# Avlis WFM API (Backend)

API RESTful em Python / Flask com Socket.io para o Avlis Workforce Management (WFM).

## Requisitos
- Docker e Docker Compose
- Banco de dados TiDB Cloud ou MySQL / PostgreSQL

## Inicialização Rápida no Servidor

### 1. Clonar o repositório
```bash
git clone https://github.com/xAvlis-Tech/wfm-api.git
cd wfm-api
```

### 2. Configurar o ambiente
Copie o arquivo de exemplo e preencha as credenciais do banco:
```bash
cp .env.example .env.wfm
nano .env.wfm
```

Variáveis essenciais no `.env.wfm`:
```env
WFM_DB_PROTOCOL=mysql
WFM_DB_HOST=gateway01.us-east-1.prod.aws.tidbcloud.com
WFM_DB_PORT=4000
WFM_DB_USER=seu_usuario.root
WFM_DB_PASSWORD=sua_senha
WFM_DB_NAME=wfm_demo
WFM_DB_TLS_VERIFY=true
```

### 3. Subir o container Docker
```bash
docker compose up -d --build
```

### 4. Inicializar / Criar Tabelas e Usuário de Demonstração
Execute o script de inicialização dentro do container:
```bash
docker compose exec wfm-api python init_db.py
```
Isso criará automaticamente todas as tabelas e o usuário inicial:
- **Login:** `dev`
- **Senha:** `dev123`

### 5. Documentação Swagger
Acesse no navegador:
`https://api-avlis-awf.dheniarley.com.br/api/apidocs/`
