from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from src.modules.autenticacao.schemas import Perfil


class StatusChamado(StrEnum):
    """Estados do chamado.

    Os 7 estados oficiais do banco (enum Postgres) e seu nome na API:

    ============== ======================
    API            Banco (oficial)
    ============== ======================
    ABERTO         aguardando_triagem
    ATRIBUIDO      atribuido
    EM_ATENDIMENTO em_atendimento
    REENCAMINHADO  reencaminhado
    RESOLVIDO      resolvido
    FECHADO        concluido
    CANCELADO      cancelado
    ============== ======================

    REABERTO (banco: ``reaberto``) é um estado **extra** (decisão D1), fora dos 7 oficiais.
    """

    ABERTO = "ABERTO"
    ATRIBUIDO = "ATRIBUIDO"
    EM_ATENDIMENTO = "EM_ATENDIMENTO"
    REENCAMINHADO = "REENCAMINHADO"
    RESOLVIDO = "RESOLVIDO"
    FECHADO = "FECHADO"
    CANCELADO = "CANCELADO"
    REABERTO = "REABERTO"
    """Extra (D1): reabertura pelo solicitante após RESOLVIDO."""


ESTADOS_EXTRAS: frozenset[StatusChamado] = frozenset({StatusChamado.REABERTO})


class Prioridade(StrEnum):
    """Prioridades oficiais: BAIXA, MEDIA, ALTA. CRITICA é extra (D1/D1a): só manual, pelo gestor."""

    BAIXA = "BAIXA"
    MEDIA = "MEDIA"
    ALTA = "ALTA"
    CRITICA = "CRITICA"

    @property
    def peso(self) -> int:
        return list(Prioridade).index(self)


@dataclass(frozen=True, slots=True)
class Comentario:
    id: str
    autor_id: str
    autor_perfil: Perfil
    texto: str
    interno: bool
    criado_em: datetime


@dataclass(frozen=True, slots=True)
class Avaliacao:
    nota: int
    comentario: str | None
    criado_em: datetime

    def __post_init__(self) -> None:
        if not 1 <= self.nota <= 5:
            raise ValueError("Nota deve estar entre 1 e 5.")


@dataclass(frozen=True, slots=True)
class Evidencia:
    id: str
    nome_arquivo: str
    content_type: str
    tamanho_bytes: int
    caminho: str
    enviado_por: str
    enviado_em: datetime


@dataclass(frozen=True, slots=True)
class RegistroAuditoria:
    id: str
    protocolo: str
    ator_id: str
    acao: str
    status_anterior: StatusChamado | None
    status_novo: StatusChamado
    detalhe: str | None
    registrado_em: datetime
    visivel_solicitante: bool = True
    ator_perfil: Perfil | None = None
    """Papel do ator no momento do evento (`chamado_historico.papel_no_momento`).
    None = ação automática do sistema."""


@dataclass(frozen=True, slots=True)
class ExibicaoChamado:
    """Dados de exibição (somente leitura) resolvidos pela persistência na listagem.

    Não são gravados: vêm dos relacionamentos `ambientes` → `campi` / `andares` → `blocos`
    e da contagem de `chamado_evidencias`, evitando N requisições por chamado no painel.
    """

    local_nome: str | None = None
    campus: str | None = None
    bloco: str | None = None
    qtd_evidencias: int | None = None


@dataclass(slots=True)
class Chamado:
    """Espelha a tabela `chamados` (sem `titulo` e sem coluna de versão, que não existem no banco).

    A concorrência otimista usa `atualizado_em`: uma gravação só é aceita se o
    `atualizado_em` persistido for igual ao lido pelo chamador.
    """

    protocolo: str
    descricao: str
    solicitante_id: str
    local_id: str
    categoria_id: str
    equipamento: str | None
    prioridade: Prioridade
    criado_em: datetime
    atualizado_em: datetime
    impacta_aulas: bool = False
    """`chamados.impede_atividade_letiva` (define ALTA x MEDIA na abertura)."""
    status: StatusChamado = StatusChamado.ABERTO
    setor_id: str | None = None
    executor_id: str | None = None
    atribuido_por_id: str | None = None
    atribuido_em: datetime | None = None
    orientacao_interna: str | None = None
    data_limite: datetime | None = None
    solucao_aplicada: str | None = None
    motivo_cancelamento: str | None = None
    comentarios: list[Comentario] = field(default_factory=list)
    evidencias: list[Evidencia] = field(default_factory=list)
    avaliacao: Avaliacao | None = None
    resolvido_em: datetime | None = None
    fechado_em: datetime | None = None
    reaberturas: int = 0
    exibicao: ExibicaoChamado = field(default_factory=ExibicaoChamado, compare=False)
    """Somente leitura/listagem; não é persistido (ver `ExibicaoChamado`)."""
