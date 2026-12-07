"""RF03: armazenamento de evidências com validação estrita (extensão + MIME + magic bytes + tamanho).

Suporta envio do dispositivo (celular/PC via multipart) e importação segura de links
públicos do Google Drive (com proteção anti-SSRF por allowlist de ID).
"""

import re
import unicodedata
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path, PurePath
from typing import Final

import aiofiles
import aiofiles.os
import httpx

from src.core.exceptions import (
    ArquivoInvalido,
    ArquivoMuitoGrande,
    RecursoNaoEncontrado,
    ValidacaoDominio,
)
from src.core.supabase_client import SupabaseClient
from src.modules.autenticacao.schemas import UsuarioAutenticado
from src.modules.chamados.domain.entities import Evidencia
from src.modules.chamados.domain.value_objects import agora_utc
from src.modules.chamados.interfaces import IRegistroEvidencias
from src.modules.evidencias.interfaces import ArquivoEvidencia, EvidenciaDTO, LeitorBytes

TAMANHO_BLOCO: Final = 64 * 1024

TIPOS_PERMITIDOS: Final[dict[str, str]] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
}

_EXT_POR_MIME: Final[dict[str, str]] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
}

# Anti-SSRF: aceita somente links oficiais do Google Drive e extrai apenas o file_id alfanumérico.
_PADROES_DRIVE: Final = (
    re.compile(r"^https://drive\.google\.com/file/d/([A-Za-z0-9_-]{10,64})(?:/.*|\?.*)?$"),
    re.compile(r"^https://drive\.google\.com/open\?id=([A-Za-z0-9_-]{10,64})(?:&[^#\s]*)?$"),
    re.compile(
        r"^https://drive\.google\.com/uc\?(?:[^#&\s]+=[^#&\s]*&)*"
        r"id=([A-Za-z0-9_-]{10,64})(?:&[^#\s]*)?$"
    ),
)

_HOSTS_REDIRECT_DRIVE: Final = frozenset({
    "drive.google.com",
    "drive.usercontent.google.com",
    "doc-00-00-docs.googleusercontent.com",
})


def extrair_id_google_drive(url: str) -> str:
    """Extrai o file_id de um link do Google Drive ou lança ValidacaoDominio."""
    limpa = url.strip()
    for padrao in _PADROES_DRIVE:
        m = padrao.fullmatch(limpa)
        if m:
            return m.group(1)
    raise ValidacaoDominio(
        "Link do Google Drive inválido. Use um link no formato "
        "https://drive.google.com/file/d/<ID>/view"
    )


def detectar_mime_por_assinatura(cabecalho: bytes) -> str | None:
    if cabecalho.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if cabecalho.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if cabecalho[:4] == b"RIFF" and cabecalho[8:12] == b"WEBP":
        return "image/webp"
    if (
        len(cabecalho) >= 12
        and cabecalho[4:8] == b"ftyp"
        and all(32 <= b <= 126 for b in cabecalho[8:12])
    ):
        return "video/mp4"
    return None


def assinatura_confere(content_type: str, cabecalho: bytes) -> bool:
    return detectar_mime_por_assinatura(cabecalho) == content_type


def sanitizar_nome_arquivo(nome_arquivo: str) -> str:
    """V17: remove caminhos, caracteres de controle e marcadores bidi (ex.: RLO U+202E)."""
    base = PurePath(nome_arquivo).name
    limpo = "".join(ch for ch in base if unicodedata.category(ch) not in ("Cc", "Cf"))
    return limpo.strip()[:255]


def validar_metadados(nome_arquivo: str, content_type: str) -> str:
    """Retorna a extensão normalizada ou lança ArquivoInvalido."""
    nome = sanitizar_nome_arquivo(nome_arquivo)
    extensao = PurePath(nome).suffix.lower()
    esperado = TIPOS_PERMITIDOS.get(extensao)
    if esperado is None:
        raise ArquivoInvalido(f"Extensão '{extensao or '?'}' não permitida.")
    ct = content_type.strip().lower()
    if ct == "image/jpg":
        ct = "image/jpeg"
    if ct and ct != "application/octet-stream" and ct != esperado:
        raise ArquivoInvalido(f"MIME '{content_type}' incompatível com '{extensao}'.")
    return extensao


def _validar_url_redirect_drive(url: httpx.URL) -> None:
    """Anti-SSRF por salto: valida esquema HTTPS e host permitido antes de seguir cada redirect."""
    host = (url.host or "").lower()
    if url.scheme != "https" or not (
        host in _HOSTS_REDIRECT_DRIVE or host.endswith(".googleusercontent.com")
    ):
        raise ValidacaoDominio("Redirecionamento fora do domínio do Google Drive.")


def _caminho_storage_seguro(caminho: str) -> bool:
    if not caminho or caminho.startswith("/") or any(c in caminho for c in ("?", "#", "\x00", "\\")):
        return False
    return ".." not in PurePath(caminho).parts


class _LeitorAssinaturaStreaming:
    """Acumula os primeiros 16 bytes antes de validar magic bytes, seguro contra chunks curtos."""

    def __init__(self, esperado: str | None = None) -> None:
        self.esperado = esperado
        self.mime_detectado: str | None = None
        self._buf = bytearray()
        self._validado = False

    def alimentar(self, bloco: bytes) -> None:
        if self._validado:
            return
        faltam = 16 - len(self._buf)
        if faltam > 0:
            self._buf.extend(bloco[:faltam])
        if len(self._buf) >= 16:
            self.finalizar()

    def finalizar(self) -> str:
        if not self._validado:
            cab = bytes(self._buf)
            if self.esperado is not None:
                if not assinatura_confere(self.esperado, cab):
                    raise ArquivoInvalido("Conteúdo não corresponde ao tipo declarado.")
                self.mime_detectado = self.esperado
            else:
                detectado = detectar_mime_por_assinatura(cab)
                if detectado is None:
                    raise ArquivoInvalido(
                        "O arquivo do Google Drive não é uma imagem "
                        "(JPG/PNG/WEBP) ou vídeo MP4 acessível publicamente."
                    )
                self.mime_detectado = detectado
            self._validado = True
        assert self.mime_detectado is not None
        return self.mime_detectado


class ServicoArmazenamentoEvidencias:
    def __init__(
        self,
        registro: IRegistroEvidencias,
        diretorio: Path,
        limite_bytes: int,
        relogio: Callable[[], datetime] = agora_utc,
        supabase_client: SupabaseClient | None = None,
        bucket_storage: str = "evidencias",
    ) -> None:
        self._registro = registro
        self._diretorio = diretorio
        self._limite = limite_bytes
        self._relogio = relogio
        self._supabase = supabase_client
        self._bucket = bucket_storage

    async def anexar(self, protocolo: str, nome_arquivo: str, content_type: str,
                     leitor: LeitorBytes, ator: UsuarioAutenticado) -> EvidenciaDTO:
        extensao = validar_metadados(nome_arquivo, content_type)
        mime_canonico = TIPOS_PERMITIDOS[extensao]
        self._registro.verificar_pode_anexar(protocolo, ator)

        evidencia_id = str(uuid.uuid4())
        agora = self._relogio()
        nome_seguro = sanitizar_nome_arquivo(nome_arquivo) or f"{evidencia_id}{extensao}"

        if self._supabase is not None:
            buf = bytearray()
            validador = _LeitorAssinaturaStreaming(esperado=mime_canonico)
            while bloco := await leitor(TAMANHO_BLOCO):
                if len(buf) + len(bloco) > self._limite:
                    raise ArquivoMuitoGrande(f"Arquivo excede {self._limite} bytes.")
                validador.alimentar(bloco)
                buf.extend(bloco)
            if not buf:
                raise ArquivoInvalido("Arquivo vazio.")
            validador.finalizar()
            objeto_path = f"{protocolo}/{evidencia_id}{extensao}"
            self._supabase.upload_storage(self._bucket, objeto_path, bytes(buf), mime_canonico)
            try:
                self._registro.registrar_evidencia(protocolo, Evidencia(
                    evidencia_id, nome_seguro, mime_canonico, len(buf), objeto_path,
                    ator.id, agora), ator)
            except BaseException:
                self._supabase.remover_storage(self._bucket, objeto_path)
                raise
            return EvidenciaDTO(id=evidencia_id, protocolo=protocolo, nome_arquivo=nome_seguro,
                                content_type=mime_canonico, tamanho_bytes=len(buf),
                                enviado_em=agora)

        pasta = self._diretorio / protocolo
        await aiofiles.os.makedirs(pasta, exist_ok=True)
        destino = pasta / f"{evidencia_id}{extensao}"
        total = 0
        try:
            async with aiofiles.open(destino, "wb") as arquivo:
                validador = _LeitorAssinaturaStreaming(esperado=mime_canonico)
                while bloco := await leitor(TAMANHO_BLOCO):
                    total += len(bloco)
                    if total > self._limite:
                        raise ArquivoMuitoGrande(f"Arquivo excede {self._limite} bytes.")
                    validador.alimentar(bloco)
                    await arquivo.write(bloco)
            if total == 0:
                raise ArquivoInvalido("Arquivo vazio.")
            validador.finalizar()
            # V17: se o registro falhar (ex.: conflito de concorrência ou limite), remove o arquivo.
            self._registro.registrar_evidencia(protocolo, Evidencia(
                evidencia_id, nome_seguro, mime_canonico, total, str(destino),
                ator.id, agora), ator)
        except BaseException:
            if await aiofiles.os.path.exists(destino):
                await aiofiles.os.remove(destino)
            raise

        return EvidenciaDTO(id=evidencia_id, protocolo=protocolo, nome_arquivo=nome_seguro,
                            content_type=mime_canonico, tamanho_bytes=total,
                            enviado_em=agora)

    async def anexar_google_drive(
        self, protocolo: str, url: str, nome_arquivo: str | None, ator: UsuarioAutenticado
    ) -> EvidenciaDTO:
        file_id = extrair_id_google_drive(url)
        self._registro.verificar_pode_anexar(protocolo, ator)

        url_atual = httpx.URL(f"https://drive.google.com/uc?export=download&id={file_id}")
        evidencia_id = str(uuid.uuid4())
        destino: Path | None = None
        temp_destino: Path | None = None
        dados_mem = bytearray()
        total = 0
        mime_detectado: str | None = None

        try:
            async with httpx.AsyncClient(follow_redirects=False, timeout=20.0) as client:
                # Valida cada salto de redirecionamento antes de segui-lo (anti-SSRF estrito).
                for _ in range(5):
                    _validar_url_redirect_drive(url_atual)
                    async with client.stream("GET", url_atual) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            loc = resp.headers.get("location")
                            if not loc:
                                raise ArquivoInvalido("Redirecionamento inválido do Google Drive.")
                            url_atual = url_atual.join(loc)
                            continue
                        if resp.status_code != 200:
                            raise ArquivoInvalido(
                                "Não foi possível baixar do Google Drive. Verifique se o link está "
                                "compartilhado como 'Qualquer pessoa com o link'."
                            )
                        cl = resp.headers.get("content-length")
                        if cl and cl.isdigit() and int(cl) > self._limite:
                            raise ArquivoMuitoGrande(f"Arquivo excede {self._limite} bytes.")
                        validador = _LeitorAssinaturaStreaming()
                        if self._supabase is not None:
                            async for bloco in resp.aiter_bytes(TAMANHO_BLOCO):
                                if not bloco:
                                    continue
                                total += len(bloco)
                                if total > self._limite:
                                    raise ArquivoMuitoGrande(
                                        f"Arquivo excede {self._limite} bytes."
                                    )
                                validador.alimentar(bloco)
                                dados_mem.extend(bloco)
                        else:
                            pasta = self._diretorio / protocolo
                            await aiofiles.os.makedirs(pasta, exist_ok=True)
                            temp_destino = pasta / f"{evidencia_id}.tmp"
                            async with aiofiles.open(temp_destino, "wb") as arquivo:
                                async for bloco in resp.aiter_bytes(TAMANHO_BLOCO):
                                    if not bloco:
                                        continue
                                    total += len(bloco)
                                    if total > self._limite:
                                        raise ArquivoMuitoGrande(
                                            f"Arquivo excede {self._limite} bytes."
                                        )
                                    validador.alimentar(bloco)
                                    await arquivo.write(bloco)
                        if total > 0:
                            mime_detectado = validador.finalizar()
                        break
                else:
                    raise ValidacaoDominio("Excesso de redirecionamentos no link do Google Drive.")

            if total == 0 or mime_detectado is None:
                raise ArquivoInvalido("Arquivo vazio no Google Drive.")

            extensao = _EXT_POR_MIME[mime_detectado]
            base_nome = sanitizar_nome_arquivo(nome_arquivo or "") or f"google-drive-{file_id[:8]}"
            if not base_nome.lower().endswith(extensao):
                base_nome = f"{PurePath(base_nome).stem}{extensao}"

            agora = self._relogio()
            if self._supabase is not None:
                objeto_path = f"{protocolo}/{evidencia_id}{extensao}"
                self._supabase.upload_storage(
                    self._bucket, objeto_path, bytes(dados_mem), mime_detectado
                )
                try:
                    self._registro.registrar_evidencia(protocolo, Evidencia(
                        evidencia_id, base_nome, mime_detectado, total, objeto_path, ator.id, agora
                    ), ator)
                except BaseException:
                    self._supabase.remover_storage(self._bucket, objeto_path)
                    raise
            else:
                assert temp_destino is not None
                destino = (self._diretorio / protocolo) / f"{evidencia_id}{extensao}"
                await aiofiles.os.rename(temp_destino, destino)
                temp_destino = None
                self._registro.registrar_evidencia(protocolo, Evidencia(
                    evidencia_id, base_nome, mime_detectado, total, str(destino), ator.id, agora
                ), ator)
            return EvidenciaDTO(
                id=evidencia_id, protocolo=protocolo, nome_arquivo=base_nome,
                content_type=mime_detectado, tamanho_bytes=total, enviado_em=agora
            )
        except httpx.HTTPError as exc:
            if temp_destino and await aiofiles.os.path.exists(temp_destino):
                await aiofiles.os.remove(temp_destino)
            if destino and await aiofiles.os.path.exists(destino):
                await aiofiles.os.remove(destino)
            raise ArquivoInvalido("Falha ao baixar o arquivo do Google Drive.") from exc
        except BaseException:
            if temp_destino and await aiofiles.os.path.exists(temp_destino):
                await aiofiles.os.remove(temp_destino)
            if destino and await aiofiles.os.path.exists(destino):
                await aiofiles.os.remove(destino)
            raise

    def obter_arquivo(
        self, protocolo: str, evidencia_id: str, ator: UsuarioAutenticado
    ) -> ArquivoEvidencia:
        ev = self._registro.obter_evidencia(protocolo, evidencia_id, ator)
        if self._supabase is not None and _caminho_storage_seguro(ev.caminho):
            dados = self._supabase.download_storage(self._bucket, ev.caminho)
            if dados is not None:
                return ArquivoEvidencia(
                    conteudo=dados, nome_arquivo=ev.nome_arquivo, content_type=ev.content_type
                )
        caminho = Path(ev.caminho).resolve()
        raiz = self._diretorio.resolve()
        # Defesa contra path traversal: garante que o arquivo está dentro do diretório de uploads.
        if not caminho.is_relative_to(raiz) or not caminho.is_file():
            raise RecursoNaoEncontrado("Arquivo da evidência não encontrado.")
        return ArquivoEvidencia(
            caminho=caminho, nome_arquivo=ev.nome_arquivo, content_type=ev.content_type
        )
