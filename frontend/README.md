# SIGAC — Interface Web (Frontend)

Interface web responsiva do **SIGAC – Sistema Integrado de Gestão de Atendimento e Chamados da UNIFAP** (telas T01–T14), construída com HTML, CSS e JavaScript puro.

## Como funciona

- **Produção:** Servida diretamente pelo backend FastAPI em https://sigac-unifap.up.railway.app, integrada à API `/api/v1/*` por meio de `/bridge.js` (`src/core/frontend.py`).
- **Desenvolvimento local:** Execute o servidor backend (`uvicorn src.main:app --reload`) e acesse `http://127.0.0.1:8000/`.

> Os usuários, chamados, catálogo de locais e evidências são carregados exclusivamente da API autenticada do backend. Nenhuma credencial ou dado sensível é armazenado no código do frontend.

## Rotas da Interface

`#/login` (T01) · `#/painel` (T02) · `#/abrir` (T03) · `#/confirmacao/:id` (T04) · `#/meus` (T05) ·
`#/chamado/:id` (T06) · `#/fila` (T07) · `#/fila/:id/atribuir` (T08) · `#/operacao/:id` (T09) ·
`#/relatorios` (T10) · `#/demandas` (T11) · `#/atendimento/:id` (T12) · `#/usuarios` (T13) · `#/catalogo` (T14)

## Estrutura de Arquivos

- `index.html` — ponto de entrada da SPA e carregamento de fontes/ícones
- `css/styles.css` — tokens visuais, componentes e layout responsivo
- `js/data.js` — vocabulário de estados, prioridades, perfis e store em memória do cliente
- `js/ui.js` — componentes de interface (badges de status, prioridade, trilha do chamado, diálogos e notificações)
- `js/screens.js`, `js/screens-ops.js`, `js/screens-admin.js` — telas de solicitante, operação/triagem e administração
- `js/app.js` — roteamento, cabeçalho e controle de navegação por perfil
