from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Path, UploadFile, status
from fastapi.responses import FileResponse, Response

from src.core.container import ContainerDep
from src.modules.autenticacao.dependencies import UsuarioAtivo, UsuarioAtual
from src.modules.chamados.schemas import PROTOCOLO_REGEX
from src.modules.evidencias.interfaces import EvidenciaDTO, ImportarDriveRequest

router = APIRouter(prefix="/api/v1/chamados", tags=["evidências"])

ProtocoloPath = Annotated[str, Path(pattern=PROTOCOLO_REGEX)]
EvidenciaIdPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{2,64}$")]
_MIMES_INLINE_SEGUROS = frozenset({"image/jpeg", "image/png", "image/webp", "video/mp4"})


def _cabecalho_disposicao(nome_arquivo: str, content_type: str) -> tuple[str, str]:
    """Garante MIME seguro para exibição inline e escapa Content-Disposition contra header injection."""
    inline_seguro = content_type in _MIMES_INLINE_SEGUROS
    mime_final = content_type if inline_seguro else "application/octet-stream"
    disposicao = "inline" if inline_seguro else "attachment"
    nome_ascii = (
        "".join(
            "_" if ch in {'"', "\\", ";"} else ch
            for ch in nome_arquivo
            if 32 <= ord(ch) <= 126
        ).strip()
        or "evidencia"
    )
    nome_limpo = "".join(ch for ch in nome_arquivo if ord(ch) >= 32 and ord(ch) != 127) or "evidencia"
    nome_utf8 = quote(nome_limpo, safe="")
    return mime_final, f'{disposicao}; filename="{nome_ascii}"; filename*=UTF-8\'\'{nome_utf8}'


@router.post("/{protocolo}/evidencias", response_model=EvidenciaDTO,
             status_code=status.HTTP_201_CREATED)
async def enviar_evidencia(
    protocolo: ProtocoloPath,
    arquivo: Annotated[UploadFile, File(description="Imagem (.jpg/.png/.webp) ou vídeo .mp4")],
    ator: UsuarioAtivo,
    c: ContainerDep,
) -> EvidenciaDTO:
    return await c.evidencias.anexar(
        protocolo, arquivo.filename or "", arquivo.content_type or "", arquivo.read, ator)


@router.post("/{protocolo}/evidencias/google-drive", response_model=EvidenciaDTO,
             status_code=status.HTTP_201_CREATED)
async def importar_google_drive(
    protocolo: ProtocoloPath,
    dados: ImportarDriveRequest,
    ator: UsuarioAtivo,
    c: ContainerDep,
) -> EvidenciaDTO:
    return await c.evidencias.anexar_google_drive(
        protocolo, dados.url, dados.nome_arquivo, ator
    )


@router.get("/{protocolo}/evidencias/{evidencia_id}", response_model=None)
def baixar_evidencia(
    protocolo: ProtocoloPath,
    evidencia_id: EvidenciaIdPath,
    ator: UsuarioAtual,
    c: ContainerDep,
) -> Response:
    arq = c.evidencias.obter_arquivo(protocolo, evidencia_id, ator)
    mime_final, content_disp = _cabecalho_disposicao(arq.nome_arquivo, arq.content_type)
    if arq.conteudo is not None:
        return Response(
            content=arq.conteudo,
            media_type=mime_final,
            headers={"Content-Disposition": content_disp},
        )
    assert arq.caminho is not None
    return FileResponse(
        path=arq.caminho,
        media_type=mime_final,
        headers={"Content-Disposition": content_disp},
    )
