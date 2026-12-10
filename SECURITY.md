# Política de Segurança — SIGAC UNIFAP

A segurança dos dados institucionais e da operação do **SIGAC – Sistema Integrado de Gestão de Atendimento e Chamados da UNIFAP** é uma prioridade neste projeto.

## Versões Suportadas

Apenas a branch principal (`main`) e a implantação oficial em produção recebem correções de segurança.

| Versão / Branch | Suporte de Segurança |
|---|---|
| `main` (produção) | ✅ Suportada |
| Outras branches | ❌ Não suportadas |

## Como Reportar uma Vulnerabilidade

**Por favor, não abra issues públicas nem pull requests expondo detalhes de vulnerabilidades de segurança.**

Caso identifique uma possível falha de segurança:

1. Utilize o recurso **Private Vulnerability Reporting** (aba **Security → Advisories → Report a vulnerability**) neste repositório no GitHub.
2. Inclua uma descrição clara do problema, passos para reprodução em ambiente local e impacto estimado.
3. Aguarde a confirmação e correção coordenada antes de qualquer divulgação pública.

## Uso Responsável do Ambiente Publicado

O endereço oficial em produção (`https://sigac-unifap.up.railway.app`) é um ambiente ativo do sistema.

- **Não** execute varreduras automatizadas, testes de carga, força bruta ou tentativas de exploração contra o ambiente publicado.
- Para auditorias, estudos ou validação de controles, clone o repositório e execute a aplicação localmente em modo de desenvolvimento (`InMemory`).

## Controles de Segurança Implementados

- **Autenticação e Sessão:** Hash de senhas com Argon2id, tokens JWT (`HS256`/`HS384`/`HS512`) com validação de `audience`, expiração configurável e revogação persistente via `sessao_versao`.
- **Autorização (RBAC):** Separação de permissões por perfil (`SOLICITANTE`, `EXECUTOR`, `GESTOR`, `REITORIA`, `ADMIN`) com verificações contra BOLA/IDOR e BFLA.
- **Proteção contra Abuso:** Rate limiting por conta e por IP no login, limites de tamanho de payload JSON e multipart.
- **Evidências e Anti-SSRF:** Validação rigorosa de tipo/tamanho de arquivos e bloqueio de redirecionamentos fora de domínios permitidos do Google Drive.
- **Cabeçalhos HTTP:** `Content-Security-Policy`, `Strict-Transport-Security` (produção), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` e `Permissions-Policy`.
- **Hardening de Produção:** Validação automática na inicialização impedindo segredo JWT padrão, CORS permissivo (`*`), modo demo ativo ou conexão sem HTTPS com o Supabase.

## Boas Práticas para Contribuidores

- Nunca versione arquivos `.env`, chaves de API, segredos JWT, certificados ou dados reais de usuários.
- Utilize sempre `.env.example` com placeholders genéricos ao documentar novas variáveis de ambiente.
- Execute `pytest` (incluindo `tests/test_seguranca_integridade.py`) e `mypy src tests` antes de enviar alterações.
