"""Adaptador Supabase para IAutenticadorInstitucional (Supabase Auth + `public.perfis`)."""

import secrets
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from src.core.exceptions import (
    ConflitoConcorrencia,
    NaoAutenticado,
    RecursoNaoEncontrado,
    ValidacaoDominio,
)
from src.core.security import HASH_ISCA, gerar_hash_senha, validar_forca_senha, verificar_senha
from src.core.supabase_client import SupabaseClient
from src.modules.autenticacao.schemas import (
    AtualizarUsuarioRequest,
    CriarUsuarioRequest,
    Perfil,
    UsuarioAutenticado,
)
from src.modules.autenticacao.service import SENHA_PADRAO_SEED

_PERFIL_PARA_PAPEIS_DB: dict[Perfil, list[str]] = {
    Perfil.ADMIN: ["admin", "gestor", "solicitante"],
    Perfil.GESTOR: ["gestor", "solicitante"],
    Perfil.EXECUTOR: ["executor", "solicitante"],
    Perfil.SOLICITANTE: ["solicitante"],
}


@dataclass(frozen=True, slots=True)
class _TokenRecuperacao:
    usuario_id: str
    expira_em: datetime


def _escolher_perfil(papeis: Sequence[str]) -> Perfil:
    baixos = {p.lower() for p in papeis}
    if "admin" in baixos:
        return Perfil.ADMIN
    if "gestor" in baixos or "reitoria" in baixos:
        return Perfil.GESTOR
    if "executor" in baixos:
        return Perfil.EXECUTOR
    return Perfil.SOLICITANTE


def _para_usuario(
    row: dict[str, Any],
    *,
    deve_redefinir_senha: bool = False,
    sessao_versao: int = 1,
    setores_por_id: dict[str, str] | None = None,
) -> UsuarioAutenticado:
    papeis = row.get("perfis") or ["solicitante"]
    ativo = bool(row.get("vinculo_ativo", False)) and bool(row.get("acesso_local_ativo", True))
    setor_bruto = str(row["setor_id"]) if row.get("setor_id") else None
    setor = (
        setores_por_id.get(setor_bruto, setor_bruto)
        if setor_bruto and setores_por_id
        else setor_bruto
    )
    return UsuarioAutenticado(
        id=str(row["id"]),
        matricula=str(row["matricula_siape"]),
        nome=str(row["nome"]),
        email=str(row["email"]),
        perfil=_escolher_perfil([str(p) for p in papeis]),
        vinculo_ativo=ativo,
        setor=setor,
        deve_redefinir_senha=deve_redefinir_senha,
        sessao_versao=sessao_versao,
    )


class SupabaseAuthAdapter:
    """Cumpre IAutenticadorInstitucional via Supabase Auth + `public.perfis`."""

    def __init__(
        self,
        client: SupabaseClient,
        *,
        permitir_senha_demo: bool = True,
        publishable_key: str | None = None,
        senha_padrao: str = SENHA_PADRAO_SEED,
    ) -> None:
        self._client = client
        self._permitir_senha_demo = permitir_senha_demo
        self._publishable_key = publishable_key
        self._senha_padrao = senha_padrao
        self._hash_padrao = gerar_hash_senha(senha_padrao)
        self._lock = threading.RLock()
        self._tokens_recuperacao: dict[str, _TokenRecuperacao] = {}

    def _mapas_setores(self) -> tuple[dict[str, str], dict[str, str]]:
        """Retorna (id -> nome, nome_lower -> id) a partir de `public.setores`."""
        try:
            linhas = self._client.select("setores", {"select": "id,nome"})
        except Exception:
            return {}, {}
        id_para_nome = {str(s["id"]): str(s["nome"]) for s in linhas if s.get("id") and s.get("nome")}
        nome_para_id = {nome.strip().casefold(): sid for sid, nome in id_para_nome.items()}
        return id_para_nome, nome_para_id

    def _validar_credenciais(
        self, row: dict[str, Any], senha: str, *, ja_alterou_senha: bool = False
    ) -> bool:
        # Primeiro valida contra a senha real no Supabase Auth (se publishable_key disponível).
        if self._publishable_key and self._client.verificar_senha_auth(
            str(row["email"]), senha, self._publishable_key
        ):
            return True
        # Após o usuário definir sua própria senha, não aceita mais a senha padrão demo.
        if self._permitir_senha_demo and not ja_alterou_senha:
            return verificar_senha(senha, self._hash_padrao)
        return False

    def autenticar(self, matricula: str, senha: str) -> UsuarioAutenticado:
        linhas = self._client.select(
            "perfis",
            {"select": "*", "matricula_siape": f"eq.{matricula}", "limit": "1"},
        )
        encontrado = linhas[0] if linhas else None
        if encontrado is None:
            verificar_senha(senha, HASH_ISCA)  # V08
            raise NaoAutenticado("Matrícula ou senha inválidas.")
        meta = self._client.obter_app_metadata_auth(str(encontrado["id"]))
        ja_alterou = bool(meta.get("senha_alterada", False))
        if not self._validar_credenciais(encontrado, senha, ja_alterou_senha=ja_alterou):
            raise NaoAutenticado("Matrícula ou senha inválidas.")
        deve_trocar = bool(meta.get("deve_redefinir_senha", False))
        versao = int(meta.get("sessao_versao", 1))
        setores_id, _ = self._mapas_setores()
        return _para_usuario(
            encontrado,
            deve_redefinir_senha=deve_trocar,
            sessao_versao=versao,
            setores_por_id=setores_id,
        )

    def obter_por_id(self, usuario_id: str) -> UsuarioAutenticado | None:
        linhas = self._client.select(
            "perfis", {"select": "*", "id": f"eq.{usuario_id}", "limit": "1"}
        )
        if not linhas:
            return None
        meta = self._client.obter_app_metadata_auth(usuario_id)
        setores_id, _ = self._mapas_setores()
        return _para_usuario(
            linhas[0],
            deve_redefinir_senha=bool(meta.get("deve_redefinir_senha", False)),
            sessao_versao=int(meta.get("sessao_versao", 1)),
            setores_por_id=setores_id,
        )

    def listar_por_perfil(self, perfil: Perfil) -> Sequence[UsuarioAutenticado]:
        linhas = self._client.select("perfis", {"select": "*"})
        setores_id, _ = self._mapas_setores()
        return tuple(
            u for row in linhas
            if (u := _para_usuario(row, setores_por_id=setores_id)).perfil is perfil
        )

    def listar_usuarios(self) -> Sequence[UsuarioAutenticado]:
        linhas = self._client.select("perfis", {"select": "*", "order": "nome.asc"})
        setores_id, _ = self._mapas_setores()
        return tuple(_para_usuario(row, setores_por_id=setores_id) for row in linhas)

    def criar_usuario(self, dados: CriarUsuarioRequest) -> UsuarioAutenticado:
        existentes = self._client.select(
            "perfis",
            {"select": "id", "matricula_siape": f"eq.{dados.matricula}", "limit": "1"},
        )
        if existentes:
            raise ConflitoConcorrencia("Matrícula já cadastrada.")

        setores_id, setores_nome = self._mapas_setores()
        setor_uuid: str | None = None
        if dados.setor:
            chave = dados.setor.strip()
            if chave in setores_id:
                setor_uuid = chave
            else:
                setor_uuid = setores_nome.get(chave.casefold())

        usuario_id = self._client.criar_usuario_auth(
            dados.email.lower(), dados.senha, deve_redefinir_senha=dados.deve_redefinir_senha
        )
        try:
            inserido = self._client.insert("perfis", {
                "id": usuario_id,
                "nome": dados.nome,
                "email": dados.email.lower(),
                "matricula_siape": dados.matricula,
                "vinculo": dados.vinculo,
                "vinculo_ativo": dados.vinculo_ativo,
                "acesso_local_ativo": True,
                "perfis": _PERFIL_PARA_PAPEIS_DB[dados.perfil],
                "setor_id": setor_uuid,
            })
        except BaseException:
            self._client.deletar_usuario_auth(usuario_id)
            raise
        return _para_usuario(
            inserido,
            deve_redefinir_senha=dados.deve_redefinir_senha,
            setores_por_id=setores_id,
        )

    def _resolver_setor_uuid(
        self, setor: str | None, setores_id: dict[str, str], setores_nome: dict[str, str]
    ) -> str | None:
        if not setor or not setor.strip():
            return None
        chave = setor.strip()
        if chave in setores_id:
            return chave
        uuid_encontrado = setores_nome.get(chave.casefold())
        if uuid_encontrado is None:
            raise ValidacaoDominio(f"Setor '{setor}' não encontrado no catálogo.")
        return uuid_encontrado

    def atualizar_usuario(
        self, usuario_id: str, dados: AtualizarUsuarioRequest
    ) -> UsuarioAutenticado:
        atuais = self._client.select(
            "perfis", {"select": "*", "id": f"eq.{usuario_id}", "limit": "1"}
        )
        if not atuais:
            raise RecursoNaoEncontrado("Usuário não encontrado.")
        setores_id, setores_nome = self._mapas_setores()
        patch: dict[str, Any] = {}
        if dados.perfil is not None:
            patch["perfis"] = _PERFIL_PARA_PAPEIS_DB[dados.perfil]
        if "setor" in dados.model_fields_set:
            patch["setor_id"] = self._resolver_setor_uuid(dados.setor, setores_id, setores_nome)
        if dados.vinculo_ativo is not None:
            patch["vinculo_ativo"] = dados.vinculo_ativo
            patch["acesso_local_ativo"] = dados.vinculo_ativo
        linha_atual = atuais[0]
        if patch:
            atualizados = self._client.update("perfis", {"id": f"eq.{usuario_id}"}, patch)
            if atualizados:
                linha_atual = atualizados[0]
        if dados.perfil is not None or dados.vinculo_ativo is False:
            self.invalidar_sessoes(usuario_id)
        meta = self._client.obter_app_metadata_auth(usuario_id)
        return _para_usuario(
            linha_atual,
            deve_redefinir_senha=bool(meta.get("deve_redefinir_senha", False)),
            sessao_versao=int(meta.get("sessao_versao", 1)),
            setores_por_id=setores_id,
        )

    def redefinir_senha(
        self, usuario_id: str, nova_senha: str, *, deve_redefinir_senha: bool = False
    ) -> None:
        alvo = self.obter_por_id(usuario_id)
        if alvo is None:
            raise RecursoNaoEncontrado("Usuário não encontrado.")
        self._client.atualizar_senha_auth(
            usuario_id,
            nova_senha,
            deve_redefinir_senha=deve_redefinir_senha,
            senha_alterada=(nova_senha != self._senha_padrao),
            sessao_versao=alvo.sessao_versao + 1,
        )

    def alterar_propria_senha(
        self, usuario_id: str, senha_atual: str, nova_senha: str
    ) -> None:
        if senha_atual == nova_senha:
            raise ValidacaoDominio("A nova senha deve ser diferente da senha atual.")
        linhas = self._client.select(
            "perfis", {"select": "*", "id": f"eq.{usuario_id}", "limit": "1"}
        )
        if not linhas:
            raise NaoAutenticado("Senha atual incorreta.")
        meta = self._client.obter_app_metadata_auth(usuario_id)
        ja_alterou = bool(meta.get("senha_alterada", False))
        versao_atual = int(meta.get("sessao_versao", 1))
        if not self._validar_credenciais(linhas[0], senha_atual, ja_alterou_senha=ja_alterou):
            raise NaoAutenticado("Senha atual incorreta.")
        validar_forca_senha(
            nova_senha,
            matricula=str(linhas[0]["matricula_siape"]),
            nome=str(linhas[0]["nome"]),
        )
        self._client.atualizar_senha_auth(
            usuario_id,
            nova_senha,
            deve_redefinir_senha=False,
            senha_alterada=True,
            sessao_versao=versao_atual + 1,
        )

    def invalidar_sessoes(self, usuario_id: str) -> None:
        meta = self._client.obter_app_metadata_auth(usuario_id)
        versao_atual = int(meta.get("sessao_versao", 1))
        self._client.atualizar_app_metadata_auth(
            usuario_id, {"sessao_versao": versao_atual + 1}
        )

    _LIMITE_TOKENS_RECUPERACAO = 10_000

    def solicitar_recuperacao_senha(self, email: str) -> str | None:
        email_norm = email.lower()
        linhas = self._client.select(
            "perfis", {"select": "*", "email": f"eq.{email_norm}", "limit": "1"}
        )
        if not linhas:
            return None
        usuario = _para_usuario(linhas[0])
        if not usuario.vinculo_ativo:
            return None
        if self._publishable_key:
            self._client.solicitar_recuperacao_auth(email_norm, self._publishable_key)
        agora = datetime.now(UTC)
        token = secrets.token_urlsafe(32)
        with self._lock:
            for k in [k for k, v in self._tokens_recuperacao.items() if v.expira_em <= agora]:
                del self._tokens_recuperacao[k]
            for k in [k for k, v in self._tokens_recuperacao.items() if v.usuario_id == usuario.id]:
                del self._tokens_recuperacao[k]
            while len(self._tokens_recuperacao) >= self._LIMITE_TOKENS_RECUPERACAO:
                mais_antigo = next(iter(self._tokens_recuperacao))
                del self._tokens_recuperacao[mais_antigo]
            self._tokens_recuperacao[token] = _TokenRecuperacao(
                usuario.id, agora + timedelta(minutes=15)
            )
        return token

    def confirmar_recuperacao_senha(self, token: str, nova_senha: str) -> None:
        agora = datetime.now(UTC)
        with self._lock:
            reg = self._tokens_recuperacao.pop(token, None)
        if reg is None or reg.expira_em <= agora:
            raise ValidacaoDominio("Token de redefinição inválido ou expirado.")
        alvo = self.obter_por_id(reg.usuario_id)
        if alvo is not None:
            validar_forca_senha(nova_senha, matricula=alvo.matricula, nome=alvo.nome)
        self.redefinir_senha(reg.usuario_id, nova_senha)
