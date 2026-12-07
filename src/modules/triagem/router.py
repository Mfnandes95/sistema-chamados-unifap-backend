from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from src.core.container import ContainerDep, agendar_notificacoes
from src.modules.autenticacao.dependencies import EquipeTecnica, GestorOuAdmin
from src.modules.autenticacao.schemas import Perfil
from src.modules.chamados.schemas import PROTOCOLO_REGEX, ChamadoResumoResponse
from src.modules.triagem.schemas import (
    AjustePrioridadeDTO,
    AtribuicaoDTO,
    ExecutorResumoDTO,
    FiltroFilaDTO,
    ReencaminhamentoDTO,
)

router = APIRouter(prefix="/api/v1/triagem", tags=["triagem"],
                   dependencies=[Depends(agendar_notificacoes)])

ProtocoloPath = Annotated[str, Path(pattern=PROTOCOLO_REGEX)]


@router.get("/fila", response_model=list[ChamadoResumoResponse])
def fila(ator: EquipeTecnica, c: ContainerDep,
         filtro: Annotated[FiltroFilaDTO, Query()]) -> list[ChamadoResumoResponse]:
    return [ChamadoResumoResponse.model_validate(x) for x in c.triagem.listar_fila(filtro, ator)]


@router.get("/executores", response_model=list[ExecutorResumoDTO])
def listar_executores(_: GestorOuAdmin, c: ContainerDep) -> list[ExecutorResumoDTO]:
    executores = c.autenticador.listar_por_perfil(Perfil.EXECUTOR)
    return [
        ExecutorResumoDTO(
            id=u.id,
            nome=u.nome,
            setor=u.setor,
            vinculo_ativo=u.vinculo_ativo,
        )
        for u in executores
        if u.vinculo_ativo
    ]


@router.post("/{protocolo}/atribuir", response_model=ChamadoResumoResponse)
def atribuir(protocolo: ProtocoloPath, dados: AtribuicaoDTO, ator: GestorOuAdmin,
             c: ContainerDep) -> ChamadoResumoResponse:
    return ChamadoResumoResponse.model_validate(c.triagem.atribuir(protocolo, dados, ator))


@router.post("/{protocolo}/reencaminhar", response_model=ChamadoResumoResponse)
def reencaminhar(protocolo: ProtocoloPath, dados: ReencaminhamentoDTO, ator: GestorOuAdmin,
                 c: ContainerDep) -> ChamadoResumoResponse:
    return ChamadoResumoResponse.model_validate(c.triagem.reencaminhar(protocolo, dados, ator))


@router.patch("/{protocolo}/prioridade", response_model=ChamadoResumoResponse)
def ajustar_prioridade(protocolo: ProtocoloPath, dados: AjustePrioridadeDTO, ator: GestorOuAdmin,
                       c: ContainerDep) -> ChamadoResumoResponse:
    return ChamadoResumoResponse.model_validate(c.triagem.ajustar_prioridade(protocolo, dados, ator))
