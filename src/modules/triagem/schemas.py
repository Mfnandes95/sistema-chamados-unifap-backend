from pydantic import BaseModel, ConfigDict, Field

from src.core.schemas import EntradaBase
from src.modules.chamados.domain.entities import Prioridade, StatusChamado


class FiltroFilaDTO(EntradaBase):
    status: StatusChamado | None = None
    prioridade: Prioridade | None = None
    local_id: str | None = Field(default=None, max_length=64)
    categoria_id: str | None = Field(default=None, max_length=64)
    executor_id: str | None = Field(default=None, max_length=64)
    limite: int = Field(default=50, ge=1, le=100)
    deslocamento: int = Field(default=0, ge=0, le=100_000)


class AtribuicaoDTO(EntradaBase):
    executor_id: str = Field(pattern=r"^[A-Za-z0-9_-]{2,64}$")
    observacao: str | None = Field(default=None, max_length=500)


class ReencaminhamentoDTO(EntradaBase):
    motivo: str = Field(min_length=10, max_length=1000)


class AjustePrioridadeDTO(EntradaBase):
    """RF10 + D1a: apenas o gestor ajusta prioridade após abertura (CRITICA só manual)."""

    prioridade: Prioridade
    motivo: str | None = Field(default=None, max_length=500)


class ExecutorResumoDTO(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    nome: str
    setor: str | None = None
    vinculo_ativo: bool = True
