"""Adaptadores em memória do módulo de autenticação.

- InMemoryAuthAdapter: simula a base institucional (SIGAA/LDAP) com usuários seed e gestão de contas.
- InMemoryLimitadorTentativas: proteção contra força bruta (V02).
- InMemoryListaRevogacao: logout / revogação de tokens (V09).
"""

import secrets
import threading
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from src.core.exceptions import (
    ConflitoConcorrencia,
    MuitasTentativas,
    NaoAutenticado,
    RecursoNaoEncontrado,
    ValidacaoDominio,
)
from src.core.security import HASH_ISCA, gerar_hash_senha, validar_forca_senha, verificar_senha
from src.modules.autenticacao.schemas import (
    AtualizarUsuarioRequest,
    CriarUsuarioRequest,
    Perfil,
    UsuarioAutenticado,
)

SENHA_PADRAO_SEED = "Unifap@2026"
Relogio = Callable[[], datetime]


def _agora() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class _RegistroUsuario:
    usuario: UsuarioAutenticado
    hash_senha: str


@dataclass(frozen=True, slots=True)
class _TokenRecuperacao:
    usuario_id: str
    expira_em: datetime


def usuarios_seed() -> list[UsuarioAutenticado]:
    return [
        UsuarioAutenticado(id="u-sol-1", matricula="20230001", nome="Ana Discente",
                           email="ana@unifap.br", perfil=Perfil.SOLICITANTE, vinculo_ativo=True),
        UsuarioAutenticado(id="u-sol-2", matricula="20190002", nome="Bruno Egresso",
                           email="bruno@unifap.br", perfil=Perfil.SOLICITANTE, vinculo_ativo=False),
        UsuarioAutenticado(id="u-sol-3", matricula="20230003", nome="Carla Docente",
                           email="carla@unifap.br", perfil=Perfil.SOLICITANTE, vinculo_ativo=True),
        UsuarioAutenticado(id="u-exe-1", matricula="30000001", nome="Diego Eletricista",
                           email="diego@unifap.br", perfil=Perfil.EXECUTOR, vinculo_ativo=True,
                           setor="ELETRICA"),
        UsuarioAutenticado(id="u-exe-2", matricula="30000002", nome="Elisa TI",
                           email="elisa@unifap.br", perfil=Perfil.EXECUTOR, vinculo_ativo=True,
                           setor="TI"),
        UsuarioAutenticado(id="u-ges-1", matricula="40000001", nome="Fábio Gestor",
                           email="fabio@unifap.br", perfil=Perfil.GESTOR, vinculo_ativo=True,
                           setor="PREFEITURA"),
        UsuarioAutenticado(id="u-adm-1", matricula="50000001", nome="Administrador UNIFAP",
                           email="admin@unifap.br", perfil=Perfil.ADMIN, vinculo_ativo=True,
                           setor="NTI"),
    ]


class InMemoryAuthAdapter:
    def __init__(self, usuarios: Sequence[UsuarioAutenticado] | None = None,
                 senha_padrao: str = SENHA_PADRAO_SEED, relogio: Relogio = _agora) -> None:
        hash_padrao = gerar_hash_senha(senha_padrao)
        self._relogio = relogio
        self._lock = threading.RLock()
        self._por_matricula: dict[str, _RegistroUsuario] = {}
        self._por_id: dict[str, _RegistroUsuario] = {}
        self._tokens_recuperacao: dict[str, _TokenRecuperacao] = {}
        for u in usuarios if usuarios is not None else usuarios_seed():
            reg = _RegistroUsuario(u, hash_padrao)
            self._por_matricula[u.matricula] = reg
            self._por_id[u.id] = reg

    def autenticar(self, matricula: str, senha: str) -> UsuarioAutenticado:
        with self._lock:
            registro = self._por_matricula.get(matricula)
        # V08: sempre executa Argon2 (hash isca) para não revelar matrículas pelo tempo.
        valido = verificar_senha(senha, registro.hash_senha if registro else HASH_ISCA)
        if registro is None or not valido:
            raise NaoAutenticado("Matrícula ou senha inválidas.")
        return registro.usuario

    def obter_por_id(self, usuario_id: str) -> UsuarioAutenticado | None:
        with self._lock:
            reg = self._por_id.get(usuario_id)
            return reg.usuario if reg is not None else None

    def listar_por_perfil(self, perfil: Perfil) -> Sequence[UsuarioAutenticado]:
        with self._lock:
            return tuple(r.usuario for r in self._por_id.values() if r.usuario.perfil is perfil)

    def listar_usuarios(self) -> Sequence[UsuarioAutenticado]:
        with self._lock:
            return tuple(r.usuario for r in self._por_id.values())

    def criar_usuario(self, dados: CriarUsuarioRequest) -> UsuarioAutenticado:
        email_norm = dados.email.lower()
        with self._lock:
            if dados.matricula in self._por_matricula:
                raise ConflitoConcorrencia("Matrícula já cadastrada.")
            if any(r.usuario.email.lower() == email_norm for r in self._por_id.values()):
                raise ConflitoConcorrencia("E-mail já cadastrado.")
            usuario = UsuarioAutenticado(
                id=str(uuid.uuid4()),
                matricula=dados.matricula,
                nome=dados.nome,
                email=email_norm,
                perfil=dados.perfil,
                vinculo_ativo=dados.vinculo_ativo,
                setor=dados.setor,
                deve_redefinir_senha=dados.deve_redefinir_senha,
            )
            reg = _RegistroUsuario(usuario, gerar_hash_senha(dados.senha))
            self._por_matricula[usuario.matricula] = reg
            self._por_id[usuario.id] = reg
            return usuario

    def atualizar_usuario(
        self, usuario_id: str, dados: AtualizarUsuarioRequest
    ) -> UsuarioAutenticado:
        with self._lock:
            reg = self._por_id.get(usuario_id)
            if reg is None:
                raise RecursoNaoEncontrado("Usuário não encontrado.")
            updates: dict[str, Any] = {}
            if dados.perfil is not None:
                updates["perfil"] = dados.perfil
            if "setor" in dados.model_fields_set:
                updates["setor"] = dados.setor or None
            if dados.vinculo_ativo is not None:
                updates["vinculo_ativo"] = dados.vinculo_ativo
            if dados.perfil is not None or dados.vinculo_ativo is False:
                updates["sessao_versao"] = reg.usuario.sessao_versao + 1
            atualizado = reg.usuario.model_copy(update=updates)
            novo = _RegistroUsuario(atualizado, reg.hash_senha)
            self._por_id[usuario_id] = novo
            self._por_matricula[atualizado.matricula] = novo
            return atualizado

    def redefinir_senha(
        self, usuario_id: str, nova_senha: str, *, deve_redefinir_senha: bool = False
    ) -> None:
        with self._lock:
            reg = self._por_id.get(usuario_id)
            if reg is None:
                raise RecursoNaoEncontrado("Usuário não encontrado.")
            usuario_atualizado = reg.usuario.model_copy(
                update={
                    "deve_redefinir_senha": deve_redefinir_senha,
                    "sessao_versao": reg.usuario.sessao_versao + 1,
                }
            )
            novo = _RegistroUsuario(usuario_atualizado, gerar_hash_senha(nova_senha))
            self._por_id[usuario_id] = novo
            self._por_matricula[usuario_atualizado.matricula] = novo

    def invalidar_sessoes(self, usuario_id: str) -> None:
        with self._lock:
            reg = self._por_id.get(usuario_id)
            if reg is None:
                return
            usuario_atualizado = reg.usuario.model_copy(
                update={"sessao_versao": reg.usuario.sessao_versao + 1}
            )
            novo = _RegistroUsuario(usuario_atualizado, reg.hash_senha)
            self._por_id[usuario_id] = novo
            self._por_matricula[usuario_atualizado.matricula] = novo

    def alterar_propria_senha(
        self, usuario_id: str, senha_atual: str, nova_senha: str
    ) -> None:
        if senha_atual == nova_senha:
            raise ValidacaoDominio("A nova senha deve ser diferente da senha atual.")
        with self._lock:
            reg = self._por_id.get(usuario_id)
        if reg is None or not verificar_senha(senha_atual, reg.hash_senha):
            raise NaoAutenticado("Senha atual incorreta.")
        validar_forca_senha(nova_senha, matricula=reg.usuario.matricula, nome=reg.usuario.nome)
        self.redefinir_senha(usuario_id, nova_senha, deve_redefinir_senha=False)

    _LIMITE_TOKENS_RECUPERACAO = 10_000

    def solicitar_recuperacao_senha(self, email: str) -> str | None:
        email_norm = email.lower()
        agora = self._relogio()
        with self._lock:
            for k in [k for k, v in self._tokens_recuperacao.items() if v.expira_em <= agora]:
                del self._tokens_recuperacao[k]
            alvo = next(
                (r.usuario for r in self._por_id.values() if r.usuario.email.lower() == email_norm),
                None,
            )
            if alvo is None or not alvo.vinculo_ativo:
                return None
            # Garante 1 token ativo por usuário e teto de memória sob flood
            for k in [k for k, v in self._tokens_recuperacao.items() if v.usuario_id == alvo.id]:
                del self._tokens_recuperacao[k]
            while len(self._tokens_recuperacao) >= self._LIMITE_TOKENS_RECUPERACAO:
                mais_antigo = next(iter(self._tokens_recuperacao))
                del self._tokens_recuperacao[mais_antigo]
            token = secrets.token_urlsafe(32)
            self._tokens_recuperacao[token] = _TokenRecuperacao(
                alvo.id, agora + timedelta(minutes=15)
            )
            return token

    def confirmar_recuperacao_senha(self, token: str, nova_senha: str) -> None:
        agora = self._relogio()
        with self._lock:
            registro = self._tokens_recuperacao.pop(token, None)
        if registro is None or registro.expira_em <= agora:
            raise ValidacaoDominio("Token de redefinição inválido ou expirado.")
        alvo = self.obter_por_id(registro.usuario_id)
        if alvo is not None:
            validar_forca_senha(nova_senha, matricula=alvo.matricula, nome=alvo.nome)
        self.redefinir_senha(registro.usuario_id, nova_senha)


class InMemoryLimitadorTentativas:
    """Janela deslizante thread-safe com teto O(1). Substituível por Redis mantendo o Protocol."""

    _LIMITE_CHAVES = 100_000
    _MAX_EVENTOS_CHAVE = 1024

    def __init__(self, janela: timedelta, relogio: Relogio = _agora) -> None:
        self._janela = janela
        self._relogio = relogio
        self._falhas: OrderedDict[str, deque[datetime]] = OrderedDict()
        self._lock = threading.Lock()

    def _expurgar(self, chave: str, agora: datetime) -> deque[datetime] | None:
        falhas = self._falhas.get(chave)
        if falhas is None:
            return None
        while falhas and agora - falhas[0] >= self._janela:
            falhas.popleft()
        if not falhas:
            del self._falhas[chave]
            return None
        return falhas

    def verificar(self, chave: str, maximo: int) -> None:
        agora = self._relogio()
        with self._lock:
            falhas = self._expurgar(chave, agora)
            if falhas is not None:
                self._falhas.move_to_end(chave)
                if len(falhas) >= maximo:
                    restante = falhas[0] + self._janela - agora
                    raise MuitasTentativas(
                        "Muitas tentativas de login. Tente novamente mais tarde.",
                        int(restante.total_seconds()) + 1,
                    )

    def registrar_falha(self, chave: str) -> None:
        agora = self._relogio()
        with self._lock:
            falhas = self._expurgar(chave, agora)
            if falhas is None:
                # Limpa primeiro entradas expiradas na cabeça e depois aplica despejo O(1).
                for _ in range(min(16, len(self._falhas))):
                    k_antiga = next(iter(self._falhas))
                    if self._expurgar(k_antiga, agora) is not None:
                        break
                while len(self._falhas) >= self._LIMITE_CHAVES:
                    self._falhas.popitem(last=False)
                falhas = deque(maxlen=self._MAX_EVENTOS_CHAVE)
                self._falhas[chave] = falhas
            else:
                self._falhas.move_to_end(chave)
            falhas.append(agora)

    def limpar(self, chave: str) -> None:
        with self._lock:
            self._falhas.pop(chave, None)


class InMemoryListaRevogacao:
    def __init__(self, relogio: Relogio = _agora) -> None:
        self._relogio = relogio
        self._revogados: dict[str, datetime] = {}
        self._lock = threading.Lock()

    def revogar(self, jti: str, expira_em: datetime) -> None:
        agora = self._relogio()
        with self._lock:
            for k in [k for k, exp in self._revogados.items() if exp <= agora]:
                del self._revogados[k]
            self._revogados[jti] = expira_em

    def esta_revogado(self, jti: str) -> bool:
        with self._lock:
            return jti in self._revogados
