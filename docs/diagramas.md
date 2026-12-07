# Diagramas de Arquitetura — SIGAC

**SIGAC – Sistema Integrado de Gestão de Atendimento e Chamados da UNIFAP**

Diagramas padronizados segundo a regra oficial do banco Supabase e decisões **D1–D3** (para inclusão no §2, §3.1, §3.2, §4 e §5 do artigo).

---

## Figura 1 — Componentes e Módulos do Monólito (§3.2)

```mermaid
flowchart LR
  subgraph HTTP["Camada HTTP (FastAPI)"]
    R_AUTH["autenticacao/router"]
    R_CAT["catalogo_locais/router"]
    R_CH["chamados/router"]
    R_TRI["triagem/router"]
    R_EV["evidencias/router"]
    R_REL["relatorios/router"]
  end

  subgraph CORE["Núcleo & Contratos (Protocols)"]
    CT["Container (DI)"]
    I_AUTH[["IAutenticadorInstitucional"]]
    I_CAT[["IValidadorCatalogo"]]
    I_GES[["IGestorChamados"]]
    I_REP[["IRepositorioChamado"]]
    I_NOT[["IPublicadorEventos"]]
  end

  subgraph MODS["Serviços de Aplicação & Domínio"]
    S_AUTH["Auth Service"]
    S_CAT["Catalogo Service"]
    S_GES["GestorDeChamado + MaquinaEstados"]
    S_TRI["ServicoTriagem"]
    S_EV["ServicoArmazenamentoEvidencias"]
    S_REL["ServicoRelatorios"]
    S_NOT["BackgroundNotificationService"]
  end

  subgraph ADAPTERS["Adaptadores"]
    MEM["InMemory Adapters (testes/dev)"]
    SUP["Supabase Adapters (REST + Storage)"]
  end

  R_AUTH --> CT --> I_AUTH
  R_CAT --> CT --> I_CAT
  R_CH --> CT --> I_GES
  R_TRI --> CT --> S_TRI
  R_EV --> CT --> S_EV
  R_REL --> CT --> S_REL

  S_TRI --> I_GES
  S_TRI --> I_AUTH
  S_EV --> I_GES
  S_REL --> I_GES
  S_GES --> I_REP
  S_GES --> I_CAT
  S_GES --> I_NOT

  I_AUTH -.-> MEM
  I_AUTH -.-> SUP
  I_CAT -.-> MEM
  I_CAT -.-> SUP
  I_REP -.-> MEM
  I_REP -.-> SUP
```

---

## Figura 2 — Arquitetura de Implantação (§5)

```mermaid
flowchart TB
  subgraph Client["Navegador do Usuário"]
    FE["Front-end Estático (HTML/CSS/JS)"]
    BR["Bridge de Sincronismo (src/core/frontend.py)"]
    FE <--> BR
  end

  subgraph Railway["Railway (Container Docker)"]
    API["API FastAPI + Uvicorn (SIGAC)"]
  end

  subgraph Supabase["Supabase"]
    PG[("PostgreSQL (chamados, perfis, triggers)")]
    ST[("Supabase Storage (evidências)")]
    AUTH["Supabase Auth"]
  end

  subgraph CI_CD["GitHub Actions"]
    CI["CI (pytest + mypy --strict)"]
    CD["CD (deploy contínuo Railway)"]
    CI --> CD
  end

  BR -- "HTTPS + Bearer JWT (/api/v1/*)" --> API
  API -- "Service Role Key (autorização no back-end)" --> PG
  API --> ST
  API --> AUTH
  CD -. "Push/Merge main" .-> Railway
```

---

## Figura 3 — Sequência: Abrir Chamado (§5)

```mermaid
sequenceDiagram
  actor S as Solicitante
  participant FE as Front-end + Bridge
  participant API as API FastAPI (/api/v1/chamados)
  participant GS as GestorDeChamado
  participant DB as Supabase (Postgres + Triggers)

  S->>FE: Preenche local, categoria, descrição (20..1000) e impacta_aulas
  FE->>API: POST /api/v1/chamados (Bearer JWT)
  API->>GS: abrir_chamado(dados, ator)
  GS->>GS: Valida vínculo ativo e perfil SOLICITANTE
  GS->>DB: INSERT chamados (sem enviar protocolo)
  Note over DB: Trigger BEFORE INSERT gera protocolo AAAA-NNNNNN<br/>e prioridade oficial (alta se impede_atividade_letiva, senão media)
  Note over DB: Trigger grava notificação na tabela notificacoes
  DB-->>GS: Retorna linha inserida (protocolo e prioridade oficiais)
  GS->>DB: INSERT chamado_historico (ABERTURA, papel_no_momento)
  GS-->>API: Chamado criado
  API-->>FE: HTTP 201 Created (protocolo AAAA-NNNNNN)
  FE-->>S: Exibe tela de confirmação com protocolo
```

---

## Figura 4 — Modelo Entidade-Relacionamento Simplificado (§5)

```mermaid
erDiagram
  PERFIS ||--o{ CHAMADOS : "solicita / executa / atribui"
  CATEGORIAS ||--o{ CHAMADOS : "classifica"
  AMBIENTES ||--o{ CHAMADOS : "localiza"
  CHAMADOS ||--o{ CHAMADO_HISTORICO : "registra"
  CHAMADOS ||--o{ CHAMADO_EVIDENCIAS : "possui"
  CHAMADOS ||--o{ CHAMADO_COMENTARIOS_INTERNOS : "recebe"
  PERFIS ||--o{ NOTIFICACOES : "destinatário"

  CHAMADOS {
    uuid id PK
    text protocolo UK "AAAA-NNNNNN (trigger)"
    uuid solicitante_id FK
    uuid categoria_id FK
    uuid ambiente_id FK
    uuid setor_id FK
    uuid executor_id FK
    uuid atribuido_por_id FK
    text descricao "20..1000 chars"
    boolean impede_atividade_letiva
    enum prioridade "baixa, media, alta (+ critica extra)"
    enum status "7 oficiais (+ reaberto extra)"
    text orientacao_interna
    timestamptz data_limite
    text solucao_aplicada
    text motivo_cancelamento
    int nota_avaliacao "1..5"
    text comentario_avaliacao
    timestamptz atribuido_em
    timestamptz concluido_em
    timestamptz criado_em
    timestamptz atualizado_em "concorrência otimista"
  }

  CHAMADO_HISTORICO {
    uuid id PK
    uuid chamado_id FK
    uuid autor_id FK
    enum papel_no_momento
    enum tipo_evento
    text titulo_evento
    text detalhe
    enum status_anterior
    enum status_novo
    timestamptz criado_em
  }
```

---

## Figura 5 — Máquina de Estados do Chamado (§4)

```mermaid
stateDiagram-v2
  [*] --> aguardando_triagem : "Solicitante abre (RF02)"
  aguardando_triagem --> atribuido : "Gestor/Reitoria atribui"
  aguardando_triagem --> cancelado : "Solicitante cancela (só aqui, com motivo)"

  atribuido --> atribuido : "Gestor/Reitoria reatribui"
  atribuido --> em_atendimento : "Executor inicia"
  atribuido --> reencaminhado : "Gestor/Reitoria reencaminha (D2)"
  atribuido --> cancelado : "Gestor/Reitoria cancela"

  reencaminhado --> atribuido : "Gestor/Reitoria atribui"
  reencaminhado --> cancelado : "Gestor/Reitoria cancela"

  em_atendimento --> resolvido : "Executor resolve"
  em_atendimento --> reencaminhado : "Gestor/Reitoria reencaminha (D2)"

  resolvido --> concluido : "Solicitante avalia (RF11) ou fechamento automático (extra)"
  resolvido --> reaberto : "Extra (D1): Solicitante reabre no prazo"
  reaberto --> em_atendimento : "Executor retoma"
  reaberto --> atribuido : "Gestor/Reitoria reatribui"
  reaberto --> reencaminhado : "Gestor/Reitoria reencaminha"

  concluido --> [*]
  cancelado --> [*]
```

---

## Figura 6 — Casos de Uso por Ator (§2 / §3.1)

```mermaid
flowchart LR
  SOL["Solicitante"]
  EXE["Executor"]
  GES["Gestor / Reitoria (D3)"]
  ADM["Admin (extra)"]

  UC1(["Abrir chamado (RF02)"])
  UC2(["Acompanhar / Comentar (RF04, RF05)"])
  UC3(["Cancelar antes da triagem"])
  UC4(["Avaliar atendimento (RF11)"])
  UC5(["Reabrir chamado (extra D1)"])

  UC6(["Iniciar e resolver atendimento"])
  UC7(["Listar fila e atribuir executor"])
  UC8(["Reencaminhar chamado (D2)"])
  UC9(["Ajustar prioridade / CRITICA (RF10, D1a)"])
  UC10(["Relatórios e exportação CSV/PDF (RF15)"])
  UC11(["Gerir usuários e catálogo (extra)"])

  SOL --> UC1
  SOL --> UC2
  SOL --> UC3
  SOL --> UC4
  SOL --> UC5

  EXE --> UC2
  EXE --> UC6

  GES --> UC2
  GES --> UC7
  GES --> UC8
  GES --> UC9
  GES --> UC10

  ADM -. "herda gestão + extra" .-> UC11
```
