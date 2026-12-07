"""DTOs do módulo de chamados com ocultação de comentários internos."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from src.core.schemas import EntradaBase
from src.modules.autenticacao.schemas import Perfil
from src.modules.chamados.domain.entities import (
    Chamado,
    Prioridade,
    RegistroAuditoria,
    StatusChamado,
)

PROTOCOLO_REGEX = r"^\d{4}-\d{6}$"
"""Formato oficial AAAA-NNNNNN gerado pelo banco."""
Codigo = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9_\-]{2,40}$")]


class AbrirChamadoRequest(EntradaBase):
    """Sem `titulo` (não existe no banco) e sem critérios de escore: a prioridade
    inicial depende só de `impacta_aulas` (= `impede_atividade_letiva`)."""

    descricao: str = Field(min_length=20, max_length=1000)
    local_id: Codigo
    categoria_id: Codigo
    equipamento: Codigo | None = None
    impacta_aulas: bool = False


class ComentarioRequest(EntradaBase):
    texto: str = Field(min_length=1, max_length=2000)
    interno: bool = False


class ResolverRequest(EntradaBase):
    solucao: str = Field(min_length=10, max_length=2000)


class AvaliacaoRequest(EntradaBase):
    nota: int = Field(ge=1, le=5)
    comentario: str | None = Field(default=None, max_length=500)


class MotivoRequest(EntradaBase):
    motivo: str = Field(min_length=10, max_length=1000)


class FiltroChamadosQuery(EntradaBase):
    status: StatusChamado | None = None
    prioridade: Prioridade | None = None
    local_id: str | None = Field(default=None, max_length=64)
    categoria_id: str | None = Field(default=None, max_length=64)
    limite: int = Field(default=50, ge=1, le=100)
    deslocamento: int = Field(default=0, ge=0, le=100_000)


class ComentarioResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    autor_id: str
    autor_perfil: Perfil
    texto: str
    interno: bool
    criado_em: datetime


class EvidenciaResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    nome_arquivo: str
    content_type: str
    tamanho_bytes: int
    enviado_por: str
    enviado_em: datetime


class AvaliacaoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    nota: int
    comentario: str | None
    criado_em: datetime


class ChamadoResumoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    protocolo: str
    status: StatusChamado
    prioridade: Prioridade
    local_id: str
    categoria_id: str
    executor_id: str | None
    criado_em: datetime
    atualizado_em: datetime


class ChamadoResponse(ChamadoResumoResponse):
    descricao: str
    solicitante_id: str
    solicitante_nome: str | None = None
    executor_nome: str | None = None
    equipamento: str | None
    impacta_aulas: bool
    reaberturas: int
    resolvido_em: datetime | None
    fechado_em: datetime | None
    solucao_aplicada: str | None = None
    motivo_cancelamento: str | None = None
    setor_id: str | None = None
    atribuido_por_id: str | None = None
    atribuido_em: datetime | None = None
    orientacao_interna: str | None = None
    data_limite: datetime | None = None
    comentarios: list[ComentarioResponse]
    evidencias: list[EvidenciaResponse]
    avaliacao: AvaliacaoResponse | None

    @classmethod
    def de_entidade(
        cls,
        chamado: Chamado,
        perfil: Perfil,
        *,
        solicitante_nome: str | None = None,
        executor_nome: str | None = None,
        ocultar_internos: bool = False,
    ) -> "ChamadoResponse":
        """Solicitantes e vínculos inativos nunca recebem comentários internos da equipe."""
        ocultar = ocultar_internos or perfil is Perfil.SOLICITANTE
        comentarios = [
            ComentarioResponse.model_validate(c) for c in chamado.comentarios
            if not (c.interno and ocultar)
        ]
        return cls(
            protocolo=chamado.protocolo, status=chamado.status,
            prioridade=chamado.prioridade, local_id=chamado.local_id,
            categoria_id=chamado.categoria_id, executor_id=chamado.executor_id,
            criado_em=chamado.criado_em, atualizado_em=chamado.atualizado_em,
            descricao=chamado.descricao, solicitante_id=chamado.solicitante_id,
            solicitante_nome=solicitante_nome,
            executor_nome=None if ocultar else executor_nome,
            equipamento=chamado.equipamento, impacta_aulas=chamado.impacta_aulas,
            reaberturas=chamado.reaberturas,
            resolvido_em=chamado.resolvido_em, fechado_em=chamado.fechado_em,
            solucao_aplicada=chamado.solucao_aplicada,
            motivo_cancelamento=chamado.motivo_cancelamento,
            setor_id=chamado.setor_id,
            atribuido_por_id=None if ocultar else chamado.atribuido_por_id,
            atribuido_em=None if ocultar else chamado.atribuido_em,
            orientacao_interna=None if ocultar else chamado.orientacao_interna,
            data_limite=chamado.data_limite,
            comentarios=comentarios,
            evidencias=[EvidenciaResponse.model_validate(e) for e in chamado.evidencias],
            avaliacao=(AvaliacaoResponse.model_validate(chamado.avaliacao)
                       if chamado.avaliacao else None),
        )


class RegistroAuditoriaResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    ator_id: str
    acao: str
    status_anterior: StatusChamado | None
    status_novo: StatusChamado
    detalhe: str | None
    registrado_em: datetime

    @classmethod
    def lista(cls, registros: tuple[RegistroAuditoria, ...]) -> list["RegistroAuditoriaResponse"]:
        return [cls.model_validate(r) for r in registros]
