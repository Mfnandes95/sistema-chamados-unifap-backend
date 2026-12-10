from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status

from src.core.container import ContainerDep, agendar_notificacoes
from src.modules.autenticacao.dependencies import (
    Executor,
    SolicitanteAtivo,
    UsuarioAtivo,
    UsuarioAtual,
)
from src.modules.catalogo_locais.schemas import LocalDTO
from src.modules.chamados.interfaces import FiltroChamados, Pagina
from src.modules.chamados.schemas import (
    PROTOCOLO_REGEX,
    AbrirChamadoRequest,
    AvaliacaoRequest,
    ChamadoListaResponse,
    ChamadoResponse,
    ComentarioRequest,
    ComentarioResponse,
    FiltroChamadosQuery,
    MotivoRequest,
    RegistroAuditoriaResponse,
    ResolverRequest,
)

router = APIRouter(prefix="/api/v1/chamados", tags=["chamados"],
                   dependencies=[Depends(agendar_notificacoes)])

ProtocoloPath = Annotated[str, Path(pattern=PROTOCOLO_REGEX)]


def _resposta_chamado(chamado_obj: object, ator: UsuarioAtual, c: ContainerDep) -> ChamadoResponse:
    from src.modules.autenticacao.schemas import Perfil
    from src.modules.chamados.domain.entities import Chamado

    assert isinstance(chamado_obj, Chamado)
    ocultar_internos = (not ator.vinculo_ativo) or ator.perfil is Perfil.SOLICITANTE
    sol_nome = (
        ator.nome
        if chamado_obj.solicitante_id == ator.id
        else (
            u.nome if (u := c.autenticador.obter_por_id(chamado_obj.solicitante_id)) else None
        )
    )
    ex_u = (
        c.autenticador.obter_por_id(chamado_obj.executor_id)
        if chamado_obj.executor_id and not ocultar_internos
        else None
    )
    return ChamadoResponse.de_entidade(
        chamado_obj,
        ator.perfil,
        solicitante_nome=sol_nome,
        executor_nome=ex_u.nome if ex_u else None,
        ocultar_internos=not ator.vinculo_ativo,
    )


@router.post("", response_model=ChamadoResponse, status_code=status.HTTP_201_CREATED)
def abrir(dados: AbrirChamadoRequest, ator: SolicitanteAtivo,
          c: ContainerDep) -> ChamadoResponse:
    chamado = c.gestor_chamados.abrir_chamado(dados, ator)
    return _resposta_chamado(chamado, ator, c)


@router.get("", response_model=list[ChamadoListaResponse])
def listar(ator: UsuarioAtual, c: ContainerDep,
           q: Annotated[FiltroChamadosQuery, Query()]) -> list[ChamadoListaResponse]:
    """Lista já pronta para a tabela/kanban do painel (sem N+1 de detalhe/histórico)."""
    filtro = FiltroChamados(status=q.status, prioridade=q.prioridade, local_id=q.local_id,
                            categoria_id=q.categoria_id)
    pagina = Pagina(limite=q.limite, deslocamento=q.deslocamento)
    chamados = c.gestor_chamados.listar_chamados(filtro, ator, pagina)
    locais: dict[str, LocalDTO] = {}
    if any(x.exibicao.bloco is None for x in chamados):
        # Adaptadores sem dados de exibição (ex.: InMemory) resolvem pelo catálogo uma única vez.
        locais = {loc.id.upper(): loc for loc in c.catalogo.listar_locais()}
    ocultar_internos = not ator.vinculo_ativo
    return [
        ChamadoListaResponse.de_entidade(
            x, ator.perfil, ocultar_internos=ocultar_internos,
            local=locais.get(x.local_id.upper()),
        )
        for x in chamados
    ]


@router.get("/{protocolo}", response_model=ChamadoResponse)
def detalhar(protocolo: ProtocoloPath, ator: UsuarioAtual, c: ContainerDep) -> ChamadoResponse:
    return _resposta_chamado(c.gestor_chamados.obter_chamado(protocolo, ator), ator, c)


@router.post("/{protocolo}/comentarios", response_model=ComentarioResponse,
             status_code=status.HTTP_201_CREATED)
def comentar(protocolo: ProtocoloPath, dados: ComentarioRequest, ator: UsuarioAtivo,
             c: ContainerDep) -> ComentarioResponse:
    com = c.gestor_chamados.comentar(protocolo, dados.texto, dados.interno, ator)
    return ComentarioResponse.model_validate(com)


@router.post("/{protocolo}/iniciar", response_model=ChamadoResponse)
def iniciar(protocolo: ProtocoloPath, ator: Executor, c: ContainerDep) -> ChamadoResponse:
    return _resposta_chamado(c.gestor_chamados.iniciar_atendimento(protocolo, ator), ator, c)


@router.post("/{protocolo}/resolver", response_model=ChamadoResponse)
def resolver(protocolo: ProtocoloPath, dados: ResolverRequest, ator: Executor,
             c: ContainerDep) -> ChamadoResponse:
    return _resposta_chamado(c.gestor_chamados.resolver(protocolo, dados.solucao, ator), ator, c)


@router.post("/{protocolo}/avaliacao", response_model=ChamadoResponse)
def avaliar(protocolo: ProtocoloPath, dados: AvaliacaoRequest, ator: SolicitanteAtivo,
            c: ContainerDep) -> ChamadoResponse:
    return _resposta_chamado(
        c.gestor_chamados.avaliar(protocolo, dados.nota, dados.comentario, ator), ator, c
    )


@router.post("/{protocolo}/reabrir", response_model=ChamadoResponse)
def reabrir(protocolo: ProtocoloPath, dados: MotivoRequest, ator: SolicitanteAtivo,
            c: ContainerDep) -> ChamadoResponse:
    return _resposta_chamado(c.gestor_chamados.reabrir(protocolo, dados.motivo, ator), ator, c)


@router.post("/{protocolo}/cancelar", response_model=ChamadoResponse)
def cancelar(protocolo: ProtocoloPath, dados: MotivoRequest, ator: UsuarioAtivo,
             c: ContainerDep) -> ChamadoResponse:
    return _resposta_chamado(c.gestor_chamados.cancelar(protocolo, dados.motivo, ator), ator, c)


@router.get("/{protocolo}/historico", response_model=list[RegistroAuditoriaResponse])
def historico(protocolo: ProtocoloPath, ator: UsuarioAtual,
              c: ContainerDep) -> list[RegistroAuditoriaResponse]:
    return RegistroAuditoriaResponse.lista(c.gestor_chamados.historico(protocolo, ator))
