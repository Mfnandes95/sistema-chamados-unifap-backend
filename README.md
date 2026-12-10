# SIGAC – Sistema Integrado de Gestão de Atendimento e Chamados da UNIFAP

[![CI](https://github.com/Mfnandes95/sistema-chamados-unifap-backend/actions/workflows/ci.yml/badge.svg)](https://github.com/Mfnandes95/sistema-chamados-unifap-backend/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-ASGI-009688)
![Mypy Strict](https://img.shields.io/badge/mypy-strict-informational)

Sistema web e API em **Monólito Modular** desenvolvido com **FastAPI (ASGI)**, **Python 3.12+**, **Pydantic v2** e tipagem estrita (`mypy --strict`) para abertura, triagem, execução, acompanhamento e relatórios de chamados de infraestrutura universitária da **UNIFAP**.

---

## 🌐 Links do Site (Produção)

| Recurso | Endereço |
|---|---|
| **Aplicação Web (SIGAC)** | https://sigac-unifap.up.railway.app |
| **Healthcheck (Readiness)** | https://sigac-unifap.up.railway.app/health |
| **Informações da API** | https://sigac-unifap.up.railway.app/api/v1/info |

> **Aviso aos visitantes:** O ambiente publicado em produção exige autenticação institucional válida. Por segurança, endpoints interativos de documentação (`/docs`, `/redoc` e `/openapi.json`) e credenciais de demonstração permanecem desabilitados em produção. Para avaliar ou testar o projeto, execute-o localmente conforme as instruções abaixo.

---

## 🏗️ Arquitetura e Módulos

O backend segue o padrão de **Monólito Modular** com injeção de dependências (`src/core/container.py`), comunicando-se exclusivamente via `typing.Protocol` e DTOs imutáveis:

- **`autenticacao`**: Autenticação institucional, emissão/rotação de JWT, revogação persistente de sessão (`sessao_versao`), controle de acesso por papel (RBAC) e gestão de contas.
- **`catalogo_locais`**: Gestão hierárquica de campi, blocos, andares, ambientes e categorias de serviço.
- **`chamados`**: Núcleo de domínio (máquina de estados, avaliador de prioridade, protocolo institucional `AAAA-NNNNNN`, histórico auditável e concorrência otimista).
- **`triagem`**: Fila de triagem, atribuição/reatribuição de executores, reencaminhamento e ajustes operacionais.
- **`evidencias`**: Upload validado de anexos (Supabase Storage ou disco local) e importação segura de links do Google Drive com proteção anti-SSRF.
- **`relatorios`**: Indicadores operacionais e exportação em CSV/PDF.
- **`notificacoes`**: Publicação assíncrona de eventos e notificações em background.
- **`frontend/`**: Interface web responsiva (HTML/CSS/JS) servida diretamente pela aplicação e sincronizada com `/api/v1/*` via `/bridge.js`.

### Documentação Adicional
- [Diagramas de Arquitetura (Mermaid)](docs/diagramas.md)
- [Política de Segurança](SECURITY.md)
- [Documentação do Frontend](frontend/README.md)
- [Artigo Científico (PDF)](docs/Artigo_Cientifico_Sistema_de_Chamados_UNIFAP_ABNT.pdf)

---

## 🛠️ Stack Tecnológica

- **API & Servidor ASGI:** FastAPI + Uvicorn
- **Validação & Configuração:** Pydantic v2 + `pydantic-settings`
- **Persistência (Produção):** Supabase (PostgreSQL + Auth + Storage)
- **Persistência (Dev/Testes):** Adaptadores em memória (`InMemory`) sem dependências externas
- **Segurança & RBAC:** PyJWT + `pwdlib[argon2]` (`SOLICITANTE`, `EXECUTOR`, `GESTOR`, `REITORIA`, `ADMIN`)
- **Uploads & Assíncrono:** `python-multipart`, `aiofiles`, `httpx`, `BackgroundTasks`
- **Deploy & Automação:** Docker, Railway e GitHub Actions (CI/CD)
- **Qualidade & Testes:** `pytest`, `pytest-asyncio`, `pytest-benchmark`, `locust`, `mypy --strict`

---

## 🔒 Segurança

O projeto implementa múltiplas camadas de proteção testadas automaticamente na suíte `tests/test_seguranca_integridade.py`:

- Hash de senhas com **Argon2id** e política de força mínima de senha;
- Autenticação **Bearer JWT** com validação estrita de algoritmo, `audience`, expiração e revogação por versão de sessão;
- Controle de acesso **RBAC** com proteções contra **BOLA/IDOR** e **BFLA**;
- **Rate limiting** por conta e por IP contra força bruta no login;
- Proteção **anti-SSRF** (validação de domínio e redirecionamentos por salto) e validação de MIME/tamanho em evidências;
- Cabeçalhos HTTP de segurança (**CSP**, **HSTS** em produção, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`);
- Validação obrigatória de hardening em produção (`UNIFAP_AMBIENTE=producao` rejeita segredo padrão, CORS `*`, senha demo ativa e URL sem HTTPS).

Para reportar vulnerabilidades de forma responsável, consulte [SECURITY.md](SECURITY.md).

---

## 🚀 Como Executar Localmente

### 1. Configurar ambiente
```bash
git clone https://github.com/Mfnandes95/sistema-chamados-unifap-backend.git
cd sistema-chamados-unifap-backend

python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

### 2. Configurar variáveis de ambiente
Crie um arquivo `.env` local a partir do modelo (nunca versione o `.env`):
```bash
cp .env.example .env
```

- **Modo local (sem Supabase):** basta manter as variáveis `UNIFAP_SUPABASE_*` comentadas; a aplicação inicia com adaptadores em memória para desenvolvimento e testes.
- **Modo produção:** configure `UNIFAP_AMBIENTE=producao`, um `UNIFAP_JWT_SECRET` forte (32+ caracteres aleatórios), `UNIFAP_PERMITIR_SENHA_DEMO=false`, `UNIFAP_CORS_ORIGINS` restrito ao domínio oficial e as credenciais do Supabase via variáveis de ambiente do provedor.

### 3. Iniciar servidor de desenvolvimento
```bash
.venv/bin/uvicorn src.main:app --reload
```

Endpoints locais disponíveis em modo de desenvolvimento:
- Aplicação Web: `http://127.0.0.1:8000/`
- Swagger UI: `http://127.0.0.1:8000/docs`
- Healthcheck: `http://127.0.0.1:8000/health`

### 4. Executar com Docker (opcional)
```bash
docker build -t sigac-unifap .
docker run --rm -p 8000:8000 --env-file .env sigac-unifap
```

---

## ✅ Testes e Verificação de Tipagem

```bash
# Verificação de tipagem estrita
.venv/bin/mypy src tests

# Suíte de testes (API, domínio, notificações e segurança)
.venv/bin/pytest -q --ignore=tests/test_benchmark.py

# Benchmark de performance
.venv/bin/pytest -q tests/test_benchmark.py
```
