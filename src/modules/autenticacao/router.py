import ipaddress
from typing import Annotated

from fastapi import APIRouter, Path, Request, Response, status

from src.core.container import ContainerDep
from src.core.exceptions import NaoAutenticado, ValidacaoDominio, log_seguranca
from src.core.security import criar_token
from src.modules.autenticacao.dependencies import (
    Admin,
    SessaoAtual,
    UsuarioAtivoParaTroca,
    UsuarioParaTroca,
)
from src.modules.autenticacao.schemas import (
    AlterarPropriaSenhaRequest,
    AtualizarUsuarioRequest,
    ConfirmarRedefinicaoSenhaRequest,
    CriarUsuarioRequest,
    EsqueciSenhaRequest,
    LoginRequest,
    MensagemResponse,
    RedefinirSenhaAdminRequest,
    TokenResponse,
    UsuarioAutenticado,
)
from src.modules.autenticacao.service import SENHA_PADRAO_SEED

router = APIRouter(tags=["autenticação e usuários"])

UsuarioIdPath = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{2,64}$")]
_REDES_INFRA_PROXY = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)


def _ip_externo(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return not any(ip in rede for rede in _REDES_INFRA_PROXY if ip.version == rede.version)


def _ip_cliente(request: Request, confiar_proxy: bool) -> str:
    """V24: escolhe IP válido mais à direita em X-Forwarded-For para impedir spoofing do 1º salto."""
    if confiar_proxy:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            ultimo_valido: str | None = None
            for parte in reversed(xff.split(",")[-16:]):
                candidato = parte.strip()
                if not candidato or len(candidato) > 64:
                    continue
                try:
                    ip_obj = ipaddress.ip_address(candidato)
                except ValueError:
                    continue
                if ultimo_valido is None:
                    ultimo_valido = str(ip_obj)
                if _ip_externo(ip_obj):
                    return str(ip_obj)
            if ultimo_valido is not None:
                return ultimo_valido
    if request.client and request.client.host:
        try:
            return str(ipaddress.ip_address(request.client.host))
        except ValueError:
            pass
    return "desconhecido"


@router.post("/api/v1/auth/login", response_model=TokenResponse)
def login(dados: LoginRequest, request: Request, container: ContainerDep) -> TokenResponse:
    s = container.settings
    ip = _ip_cliente(request, s.confiar_proxy_headers)
    chave_conta, chave_ip = f"conta:{dados.matricula}", f"ip:{ip}"
    limitador = container.limitador_login
    limitador.verificar(chave_conta, s.login_max_tentativas_conta)
    limitador.verificar(chave_ip, s.login_max_tentativas_ip)
    try:
        usuario = container.autenticador.autenticar(dados.matricula, dados.senha)
    except NaoAutenticado:
        limitador.registrar_falha(chave_conta)
        limitador.registrar_falha(chave_ip)
        log_seguranca.warning("LOGIN_FALHOU matricula=%s ip=%s", dados.matricula, ip)
        raise
    limitador.limpar(chave_conta)
    return TokenResponse(
        access_token=criar_token(
            usuario.id, usuario.perfil.value, s, sessao_versao=usuario.sessao_versao
        ),
        expira_em_segundos=s.jwt_expire_minutes * 60,
        perfil=usuario.perfil,
        deve_redefinir_senha=usuario.deve_redefinir_senha,
        usando_senha_padrao=(dados.senha == SENHA_PADRAO_SEED),
    )


@router.post("/api/v1/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(sessao: SessaoAtual, container: ContainerDep) -> Response:
    container.revogacao.revogar(sessao.jti, sessao.expira_em)
    container.autenticador.invalidar_sessoes(sessao.usuario.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/api/v1/auth/me", response_model=UsuarioAutenticado)
def me(usuario: UsuarioParaTroca) -> UsuarioAutenticado:
    return usuario


@router.post("/api/v1/auth/alterar-senha", status_code=status.HTTP_204_NO_CONTENT)
def alterar_propria_senha(
    dados: AlterarPropriaSenhaRequest, usuario: UsuarioAtivoParaTroca, container: ContainerDep
) -> Response:
    """Autoatendimento: redefine a própria senha, invalida sessões antigas e rotaciona o token."""
    s = container.settings
    chave_conta = f"alt:{usuario.id}"
    container.limitador_login.verificar(chave_conta, s.login_max_tentativas_conta)
    try:
        container.autenticador.alterar_propria_senha(
            usuario.id, dados.senha_atual, dados.nova_senha
        )
    except NaoAutenticado:
        container.limitador_login.registrar_falha(chave_conta)
        raise
    container.limitador_login.limpar(chave_conta)
    atualizado = container.autenticador.obter_por_id(usuario.id)
    nova_versao = atualizado.sessao_versao if atualizado is not None else usuario.sessao_versao + 1
    novo_token = criar_token(
        usuario.id, usuario.perfil.value, container.settings, sessao_versao=nova_versao
    )
    log_seguranca.info("SENHA_ALTERADA_PROPRIA usuario=%s", usuario.id)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={"X-New-Access-Token": novo_token},
    )


@router.post("/api/v1/auth/esqueci-senha", response_model=MensagemResponse)
def esqueci_senha(
    dados: EsqueciSenhaRequest, request: Request, container: ContainerDep
) -> MensagemResponse:
    """Autoatendimento: solicita recuperação de senha sem revelar se o e-mail existe."""
    s = container.settings
    ip = _ip_cliente(request, s.confiar_proxy_headers)
    chave_ip = f"rec_ip:{ip}"
    container.limitador_login.verificar(chave_ip, s.login_max_tentativas_ip)
    container.limitador_login.registrar_falha(chave_ip)
    container.autenticador.solicitar_recuperacao_senha(dados.email)
    return MensagemResponse(
        mensagem="Se o e-mail estiver cadastrado e ativo, enviaremos instruções de redefinição."
    )


@router.post("/api/v1/auth/redefinir-senha", status_code=status.HTTP_204_NO_CONTENT)
def confirmar_redefinicao_senha(
    dados: ConfirmarRedefinicaoSenhaRequest, request: Request, container: ContainerDep
) -> Response:
    """Autoatendimento: confirma redefinição com token temporário de uso único."""
    s = container.settings
    ip = _ip_cliente(request, s.confiar_proxy_headers)
    chave_ip = f"rec_conf_ip:{ip}"
    container.limitador_login.verificar(chave_ip, s.login_max_tentativas_ip)
    container.limitador_login.registrar_falha(chave_ip)
    container.autenticador.confirmar_recuperacao_senha(dados.token, dados.nova_senha)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ------------------------------------------------------------------ Gestão de Usuários (ADMIN)
@router.post(
    "/api/v1/usuarios",
    response_model=UsuarioAutenticado,
    status_code=status.HTTP_201_CREATED,
)
def criar_usuario(
    dados: CriarUsuarioRequest, admin: Admin, container: ContainerDep
) -> UsuarioAutenticado:
    criado = container.autenticador.criar_usuario(dados)
    log_seguranca.info("USUARIO_CRIADO admin=%s novo=%s perfil=%s",
                       admin.id, criado.id, criado.perfil.value)
    return criado


@router.get("/api/v1/usuarios", response_model=list[UsuarioAutenticado])
def listar_usuarios(_: Admin, container: ContainerDep) -> list[UsuarioAutenticado]:
    return list(container.autenticador.listar_usuarios())


@router.patch("/api/v1/usuarios/{usuario_id}", response_model=UsuarioAutenticado)
def atualizar_usuario(
    usuario_id: UsuarioIdPath,
    dados: AtualizarUsuarioRequest,
    admin: Admin,
    container: ContainerDep,
) -> UsuarioAutenticado:
    if usuario_id == admin.id:
        if dados.perfil is not None and dados.perfil is not admin.perfil:
            raise ValidacaoDominio("Você não pode alterar o próprio perfil de administrador.")
        if dados.vinculo_ativo is False:
            raise ValidacaoDominio("Você não pode desativar o próprio acesso.")
    atualizado = container.autenticador.atualizar_usuario(usuario_id, dados)
    log_seguranca.info(
        "USUARIO_ATUALIZADO admin=%s alvo=%s perfil=%s ativo=%s",
        admin.id, usuario_id, atualizado.perfil.value, atualizado.vinculo_ativo,
    )
    return atualizado


@router.post(
    "/api/v1/usuarios/{usuario_id}/redefinir-senha",
    status_code=status.HTTP_204_NO_CONTENT,
)
def redefinir_senha_admin(
    usuario_id: UsuarioIdPath,
    dados: RedefinirSenhaAdminRequest,
    admin: Admin,
    container: ContainerDep,
) -> Response:
    """Redefinição manual de senha executada por um administrador."""
    container.autenticador.redefinir_senha(
        usuario_id, dados.nova_senha, deve_redefinir_senha=dados.deve_redefinir_senha
    )
    log_seguranca.info(
        "SENHA_REDEFINIDA_ADMIN admin=%s alvo=%s exigir_troca=%s",
        admin.id, usuario_id, dados.deve_redefinir_senha,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
