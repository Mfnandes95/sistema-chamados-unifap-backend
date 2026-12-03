"""Suíte dedicada de testes de integridade, segurança (V01-V19) e defeitos funcionais (F01-F04)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from src.core.config import SEGREDO_DESENVOLVIMENTO, Settings
from src.core.container import Container
from src.core.exceptions import AcessoNegado, ConflitoConcorrencia
from src.main import criar_app, montar_container
from src.modules.autenticacao.schemas import Perfil, UsuarioAutenticado
from src.modules.autenticacao.service import SENHA_PADRAO_SEED, InMemoryAuthAdapter
from src.modules.catalogo_locais.service import InMemoryCatalogoAdapter
from src.modules.chamados.domain.avaliador_prioridade import AvaliadorDePrioridade
from src.modules.chamados.domain.entities import Evidencia, StatusChamado
from src.modules.chamados.domain.value_objects import GeradorProtocoloUnifap, Protocolo
from src.modules.chamados.gestor_service import GestorDeChamado
from src.modules.chamados.interfaces import FiltroChamados
from src.modules.chamados.repository import InMemoryRepositorioChamado
from src.modules.chamados.schemas import AbrirChamadoRequest
from src.modules.evidencias.storage_service import (
    ServicoArmazenamentoEvidencias,
    extrair_id_google_drive,
    sanitizar_nome_arquivo,
)
from src.modules.notificacoes.service import (
    BackgroundNotificationService,
    DiretorioDestinatariosInstitucional,
)
from src.modules.relatorios.exporters import exportar_csv, exportar_pdf
from src.modules.relatorios.interfaces import AgregadoDTO, RelatorioHistoricoDTO
from tests.conftest import CHAMADO_VALIDO

H = dict[str, dict[str, str]]
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


# ---------------------------------------------------------------------- V01 / V15 / V16 / V20 / V21 / V23
def test_v01_v16_v20_v23_producao_hardening_settings() -> None:
    with pytest.raises(ValidationError):
        Settings(ambiente="producao", jwt_secret=SEGREDO_DESENVOLVIMENTO, permitir_senha_demo=False)
    with pytest.raises(ValidationError):
        Settings(ambiente="producao", jwt_secret="a" * 40, cors_origins=["*"], permitir_senha_demo=False)
    # V20: proíbe senha demo em produção
    with pytest.raises(ValidationError):
        Settings(ambiente="producao", jwt_secret="a" * 40, cors_origins=["https://unifap.br"],
                 permitir_senha_demo=True)
    # V23: exige HTTPS no Supabase em produção
    with pytest.raises(ValidationError):
        Settings(ambiente="producao", jwt_secret="a" * 40, cors_origins=["https://unifap.br"],
                 permitir_senha_demo=False, supabase_url="http://inseguro.local",
                 supabase_secret_key="sb_secret_test")
    ok = Settings(ambiente="producao", jwt_secret="a" * 40, cors_origins=["https://unifap.br"],
                  permitir_senha_demo=False, supabase_url=None, supabase_secret_key=None)
    assert ok.producao is True


async def test_v15_v21_cabecalhos_seguranca_docs_e_bridge_desabilitados_em_producao(tmp_path: Path) -> None:
    s = Settings(ambiente="producao", jwt_secret="x" * 40,
                 cors_origins=["https://unifap.br"], upload_dir=tmp_path / "u",
                 permitir_senha_demo=False, supabase_url=None, supabase_secret_key=None)
    app_prod = criar_app(s)
    async with AsyncClient(transport=ASGITransport(app=app_prod), base_url="http://test") as c:
        r = await c.get("/health")
        assert r.status_code == 200
        assert r.json() == {"status": "ok"}  # V24: não expõe detalhes internos em produção
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"
        assert r.headers["cache-control"] == "no-store"
        assert "strict-transport-security" in r.headers
        assert (await c.get("/docs")).status_code == 404
        assert (await c.get("/openapi.json")).status_code == 404
        r_info = await c.get("/api/v1/info")
        assert r_info.status_code == 200 and "docs" not in r_info.json()
        # V21: em produção, /bridge.js é servido sem credenciais/senhas de demonstração embutidas
        r_front = await c.get("/")
        assert r_front.status_code == 200 and "/bridge.js" in r_front.text
        r_bridge = await c.get("/bridge.js")
        assert r_bridge.status_code == 200
        assert "SENHA_SEED" not in r_bridge.text
        assert "Unifap@2026" not in r_bridge.text
        assert "MATRICULAS_" not in r_bridge.text
        assert (await c.get("/js/app.js")).status_code == 200


# ---------------------------------------------------------------------- V02 / V14
async def test_v02_rate_limit_login_e_v14_nao_ecoa_senha(tmp_path: Path) -> None:
    s = Settings(upload_dir=tmp_path / "u", login_max_tentativas_conta=3,
                 login_max_tentativas_ip=10, supabase_url=None, supabase_secret_key=None)
    app_rl = criar_app(s)
    async with AsyncClient(transport=ASGITransport(app=app_rl), base_url="http://test") as c:
        # V14: senha curta dispara 422 mas NÃO é refletida na resposta
        r_val = await c.post("/api/v1/auth/login",
                             json={"matricula": "20230001", "senha": "segredo"})
        assert r_val.status_code == 422
        assert "segredo" not in r_val.text
        assert r_val.json()["erro"] == "VALIDACAO_PAYLOAD"

        # V02: 3 falhas bloqueiam a 4ª tentativa com 429 + Retry-After
        for _ in range(3):
            r = await c.post("/api/v1/auth/login",
                             json={"matricula": "20230001", "senha": "Errada@2026"})
            assert r.status_code == 401
        r_bloq = await c.post("/api/v1/auth/login",
                              json={"matricula": "20230001", "senha": SENHA_PADRAO_SEED})
        assert r_bloq.status_code == 429
        assert "retry-after" in r_bloq.headers


# ---------------------------------------------------------------------- V09
async def test_v09_logout_revoga_token_e_rejeita_alg_invalido(client: AsyncClient,
                                                              tokens: H,
                                                              settings: Settings) -> None:
    hdr = tokens["solicitante"]
    assert (await client.get("/api/v1/auth/me", headers=hdr)).status_code == 200
    assert (await client.post("/api/v1/auth/logout", headers=hdr)).status_code == 204
    assert (await client.get("/api/v1/auth/me", headers=hdr)).status_code == 401

    # Token sem audience correta é rejeitado
    forjado = jwt.encode(
        {"sub": "u-ges-1", "perfil": "GESTOR", "iss": "unifap-chamados", "aud": "outro",
         "jti": "123", "iat": datetime.now(UTC), "exp": datetime.now(UTC) + timedelta(minutes=5)},
        settings.jwt_secret, algorithm="HS256",
    )
    r = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forjado}"})
    assert r.status_code == 401


# ---------------------------------------------------------------------- V03 / F04
async def test_v03_vinculo_inativo_bloqueado_em_todas_escritas(client: AsyncClient,
                                                               tokens: H) -> None:
    r = await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["solicitante"])
    protocolo = r.json()["protocolo"]
    inativo = tokens["inativo"]
    assert (await client.post(f"/api/v1/chamados/{protocolo}/comentarios",
                              json={"texto": "oi"}, headers=inativo)).status_code == 403
    assert (await client.post(f"/api/v1/chamados/{protocolo}/evidencias",
                              files={"arquivo": ("a.png", PNG, "image/png")},
                              headers=inativo)).status_code == 403
    assert (await client.post(f"/api/v1/chamados/{protocolo}/cancelar",
                              json={"motivo": "Motivo qualquer valido"},
                              headers=inativo)).status_code == 403


def test_f04_abertura_bloqueia_nao_solicitante_no_dominio() -> None:
    auth = InMemoryAuthAdapter()
    gestor = GestorDeChamado(
        InMemoryRepositorioChamado(), InMemoryCatalogoAdapter(), AvaliadorDePrioridade(),
        GeradorProtocoloUnifap(),
        BackgroundNotificationService([], DiretorioDestinatariosInstitucional(auth)),
    )
    usuario_gestor = auth.obter_por_id("u-ges-1")
    assert usuario_gestor is not None
    with pytest.raises(AcessoNegado):
        gestor.abrir_chamado(AbrirChamadoRequest.model_validate(CHAMADO_VALIDO), usuario_gestor)


# ---------------------------------------------------------------------- V04
async def test_v04_teto_corpo_json_e_multipart(tmp_path: Path) -> None:
    s = Settings(upload_dir=tmp_path / "u", max_corpo_bytes=2048, max_upload_bytes=1024,
                 supabase_url=None, supabase_secret_key=None)
    app_lim = criar_app(s)
    async with AsyncClient(transport=ASGITransport(app=app_lim), base_url="http://test") as c:
        r_big = await c.post("/api/v1/auth/login", content=b"{" + b" " * 4096 + b"}",
                             headers={"Content-Type": "application/json"})
        assert r_big.status_code == 413


# ---------------------------------------------------------------------- V05 / V06
def test_v05_v06_concorrencia_otimista_e_duplicidade_protocolo() -> None:
    repo = InMemoryRepositorioChamado()
    auth = InMemoryAuthAdapter()
    sol = auth.obter_por_id("u-sol-1")
    assert sol is not None

    class _GeradorFixo:
        def gerar(self) -> Protocolo:
            return Protocolo("UNIFAP-202611-000001")

    gestor = GestorDeChamado(
        repo, InMemoryCatalogoAdapter(), AvaliadorDePrioridade(), _GeradorFixo(),
        BackgroundNotificationService([], DiretorioDestinatariosInstitucional(auth)),
    )
    chamado = gestor.abrir_chamado(AbrirChamadoRequest.model_validate(CHAMADO_VALIDO), sol)
    # V06: protocolo repetido não sobrescreve
    with pytest.raises(ConflitoConcorrencia):
        gestor.abrir_chamado(AbrirChamadoRequest.model_validate(CHAMADO_VALIDO), sol)

    # V05: dois leitores carregam versão 1; segundo update falha com ConflitoConcorrencia
    c1 = repo.obter(chamado.protocolo)
    c2 = repo.obter(chamado.protocolo)
    assert c1 is not None and c2 is not None
    c1.versao = 2
    repo.salvar(c1, versao_esperada=1)
    c2.versao = 2
    with pytest.raises(ConflitoConcorrencia):
        repo.salvar(c2, versao_esperada=1)


# ---------------------------------------------------------------------- V07 / V11
async def test_v07_anti_enumeracao_e_v11_observacao_interna_oculta(client: AsyncClient,
                                                                   tokens: H) -> None:
    r = await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["solicitante"])
    protocolo = r.json()["protocolo"]

    # V07: outro solicitante recebe 404 (não 403) em ações de escrita
    for rota, payload in (
        ("comentarios", {"texto": "tentativa"}),
        ("cancelar", {"motivo": "Motivo longo suficiente"}),
        ("avaliacao", {"nota": 1}),
    ):
        resp = await client.post(f"/api/v1/chamados/{protocolo}/{rota}",
                                 json=payload, headers=tokens["solicitante2"])
        assert resp.status_code == 404, (rota, resp.status_code)

    # V11: observação do gestor na atribuição não aparece no histórico do solicitante
    await client.post(f"/api/v1/triagem/{protocolo}/atribuir",
                      json={"executor_id": "u-exe-1", "observacao": "NOTA_SECRETA_GESTOR"},
                      headers=tokens["gestor"])
    hist_sol = (await client.get(f"/api/v1/chamados/{protocolo}/historico",
                                 headers=tokens["solicitante"])).text
    hist_ges = (await client.get(f"/api/v1/chamados/{protocolo}/historico",
                                 headers=tokens["gestor"])).text
    assert "NOTA_SECRETA_GESTOR" not in hist_sol
    assert "NOTA_SECRETA_GESTOR" in hist_ges


# ---------------------------------------------------------------------- V10 / V12 / V19
async def test_v10_relatorio_com_data_naive_nao_gera_500(client: AsyncClient, tokens: H) -> None:
    await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["solicitante"])
    r = await client.get(
        "/api/v1/relatorios/historico?data_inicio=2020-01-01T00:00:00&data_fim=2030-01-01T00:00:00",
        headers=tokens["gestor"],
    )
    assert r.status_code == 200
    assert r.json()["total_chamados"] == 1


def test_v12_csv_formula_injection_e_v19_pdf_escape() -> None:
    rel = RelatorioHistoricoDTO(
        gerado_em=datetime(2026, 11, 19, tzinfo=UTC),
        total_chamados=1,
        por_status={"ABERTO": 1},
        por_prioridade={"ALTA": 1},
        por_local=[AgregadoDTO(chave="=cmd|' /C calc'!A0", total=1, resolvidos=0,
                               reaberturas=0, tmr_horas=None)],
        por_equipamento=[AgregadoDTO(chave="TI/PROJETOR\n) Tj ET (INJ", total=1, resolvidos=0,
                                     reaberturas=0, tmr_horas=None)],
        tmr_geral_horas=None,
        media_avaliacao=None,
    )
    csv_txt = exportar_csv(rel).decode("utf-8")
    assert ";'=cmd|" in csv_txt  # fórmula neutralizada com apóstrofo

    pdf_bytes = exportar_pdf(rel)
    assert pdf_bytes.startswith(b"%PDF-1.4\n")
    assert b"\n) Tj ET" not in pdf_bytes


# ---------------------------------------------------------------------- V13 / F03
async def test_v13_paginacao_limite_evidencias_e_f03_fila_oculta_encerrados(tmp_path: Path) -> None:
    s = Settings(upload_dir=tmp_path / "u", max_evidencias_por_chamado=2,
                 supabase_url=None, supabase_secret_key=None)
    c_inst: Container
    c_inst, _ = montar_container(s)
    app_p = criar_app(s, c_inst)
    async with AsyncClient(transport=ASGITransport(app=app_p), base_url="http://test") as c:
        r_sol = await c.post("/api/v1/auth/login",
                             json={"matricula": "20230001", "senha": SENHA_PADRAO_SEED})
        r_ges = await c.post("/api/v1/auth/login",
                             json={"matricula": "40000001", "senha": SENHA_PADRAO_SEED})
        h_sol = {"Authorization": f"Bearer {r_sol.json()['access_token']}"}
        h_ges = {"Authorization": f"Bearer {r_ges.json()['access_token']}"}

        protocolos = []
        for _ in range(3):
            r = await c.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=h_sol)
            protocolos.append(r.json()["protocolo"])

        # Paginação
        pag = await c.get("/api/v1/chamados?limite=2&deslocamento=1", headers=h_sol)
        assert len(pag.json()) == 2

        # Limite de evidências por chamado (máx 2)
        p0 = protocolos[0]
        for i in range(2):
            r = await c.post(f"/api/v1/chamados/{p0}/evidencias",
                             files={"arquivo": (f"f{i}.png", PNG, "image/png")}, headers=h_sol)
            assert r.status_code == 201
        r_excesso = await c.post(f"/api/v1/chamados/{p0}/evidencias",
                                 files={"arquivo": ("f3.png", PNG, "image/png")}, headers=h_sol)
        assert r_excesso.status_code == 422

        # F03: chamado cancelado sai da fila padrão, mas aparece com ?status=CANCELADO
        await c.post(f"/api/v1/chamados/{p0}/cancelar",
                     json={"motivo": "Aberto em duplicidade."}, headers=h_sol)
        fila_padrao = [x["protocolo"] for x in (await c.get("/api/v1/triagem/fila",
                                                            headers=h_ges)).json()]
        assert p0 not in fila_padrao and len(fila_padrao) == 2
        fila_canc = [x["protocolo"] for x in (await c.get("/api/v1/triagem/fila?status=CANCELADO",
                                                          headers=h_ges)).json()]
        assert fila_canc == [p0]


# ---------------------------------------------------------------------- V17
async def test_v17_sanitizacao_nome_e_limpeza_em_falha_de_registro(tmp_path: Path) -> None:
    assert sanitizar_nome_arquivo("../../a\u202egnp.png\x00") == "agnp.png"

    class _RegistroFalho:
        def verificar_pode_anexar(self, protocolo: str, ator: UsuarioAutenticado) -> None:
            return None

        def registrar_evidencia(self, protocolo: str, evidencia: object,
                                ator: UsuarioAutenticado) -> None:
            raise ConflitoConcorrencia("simulado")

        def obter_evidencia(self, protocolo: str, evidencia_id: str,
                            ator: UsuarioAutenticado) -> Evidencia:
            raise ConflitoConcorrencia("simulado")

    svc = ServicoArmazenamentoEvidencias(_RegistroFalho(), tmp_path, 1024)
    ator = UsuarioAutenticado(id="u1", matricula="20230001", nome="A", email="a@unifap.br",
                              perfil=Perfil.SOLICITANTE, vinculo_ativo=True)
    chunks = iter([PNG, b""])

    async def leitor(_n: int) -> bytes:
        return next(chunks)

    with pytest.raises(ConflitoConcorrencia):
        await svc.anexar("UNIFAP-202611-000001", "foto.png", "image/png", leitor, ator)
    # Nenhum arquivo órfão deixado em disco
    assert list((tmp_path / "UNIFAP-202611-000001").glob("*")) == []


# ---------------------------------------------------------------------- F02
def test_f02_fechamento_automatico_apos_prazo() -> None:
    relogio_atual = [datetime(2026, 11, 1, 10, 0, tzinfo=UTC)]
    auth = InMemoryAuthAdapter()
    sol = auth.obter_por_id("u-sol-1")
    exe = auth.obter_por_id("u-exe-1")
    ges = auth.obter_por_id("u-ges-1")
    assert sol and exe and ges

    gestor = GestorDeChamado(
        InMemoryRepositorioChamado(), InMemoryCatalogoAdapter(), AvaliadorDePrioridade(),
        GeradorProtocoloUnifap(lambda: relogio_atual[0]),
        BackgroundNotificationService([], DiretorioDestinatariosInstitucional(auth)),
        relogio=lambda: relogio_atual[0],
        prazo_reabertura=timedelta(days=7),
    )
    ch = gestor.abrir_chamado(AbrirChamadoRequest.model_validate(CHAMADO_VALIDO), sol)
    gestor.atribuir(ch.protocolo, exe.id, ges, None)
    gestor.iniciar_atendimento(ch.protocolo, exe)
    gestor.resolver(ch.protocolo, "Problema resolvido completamente.", exe)

    # Antes do prazo: nada fecha
    relogio_atual[0] += timedelta(days=5)
    assert gestor.fechar_resolvidos_expirados() == 0

    # Após 7 dias: fecha automaticamente
    relogio_atual[0] += timedelta(days=3)
    assert gestor.fechar_resolvidos_expirados() == 1
    atualizado = gestor.obter_chamado(ch.protocolo, ges)
    assert atualizado.status is StatusChamado.FECHADO


# ---------------------------------------------------------------------- Integridade Arquitetural
def test_isolamento_modular_parnas_sem_imports_concretos_entre_modulos() -> None:
    """Nenhum módulo em src/modules/<A> pode importar implementações concretas de src/modules/<B>."""
    import ast

    raiz = Path(__file__).resolve().parents[1] / "src" / "modules"
    proibidos = {"repository", "service", "gestor_service", "storage_service", "adapters"}
    violacoes: list[str] = []

    for arquivo in raiz.rglob("*.py"):
        modulo_atual = arquivo.relative_to(raiz).parts[0]
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        for no in ast.walk(arvore):
            alvos: list[str] = []
            if isinstance(no, ast.ImportFrom) and no.module:
                alvos.append(no.module)
            elif isinstance(no, ast.Import):
                alvos.extend(alias.name for alias in no.names)
            for alvo in alvos:
                partes = alvo.split(".")
                if len(partes) >= 4 and partes[:2] == ["src", "modules"]:
                    modulo_alvo, submodulo = partes[2], partes[3]
                    if modulo_alvo != modulo_atual and submodulo in proibidos:
                        violacoes.append(f"{arquivo.relative_to(raiz)} -> {alvo}")

    assert violacoes == [], f"Violações de isolamento modular: {violacoes}"


# ---------------------------------------------------------------------- ADMIN & Redefinição de Senha
async def test_admin_cria_usuario_redefine_senha_e_acompanha_chamados(
    client: AsyncClient, tokens: H, container: Container
) -> None:
    # Não-admin não pode criar nem listar usuários
    novo_payload = {
        "matricula": "20249999",
        "nome": "Joao Novo Discente",
        "email": "joao.novo@unifap.br",
        "senha": "SenhaInicial@1",
        "perfil": "SOLICITANTE",
        "vinculo": "discente",
    }
    assert (await client.post("/api/v1/usuarios", json=novo_payload,
                              headers=tokens["gestor"])).status_code == 403
    assert (await client.get("/api/v1/usuarios", headers=tokens["solicitante"])).status_code == 403

    # Admin cria usuário e lista usuários
    r_cria = await client.post("/api/v1/usuarios", json=novo_payload, headers=tokens["admin"])
    assert r_cria.status_code == 201, r_cria.text
    novo_id = r_cria.json()["id"]
    r_lista = await client.get("/api/v1/usuarios", headers=tokens["admin"])
    assert r_lista.status_code == 200 and any(u["id"] == novo_id for u in r_lista.json())

    # Novo usuário faz login com a senha inicial e abre um chamado
    r_log1 = await client.post("/api/v1/auth/login",
                               json={"matricula": "20249999", "senha": "SenhaInicial@1"})
    assert r_log1.status_code == 200
    h_novo = {"Authorization": f"Bearer {r_log1.json()['access_token']}"}
    r_ch = await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=h_novo)
    assert r_ch.status_code == 201
    protocolo = r_ch.json()["protocolo"]

    # Admin consegue verificar o andamento do chamado, histórico e relatórios
    assert (await client.get(f"/api/v1/chamados/{protocolo}",
                             headers=tokens["admin"])).status_code == 200
    assert (await client.get(f"/api/v1/chamados/{protocolo}/historico",
                             headers=tokens["admin"])).status_code == 200
    assert (await client.get("/api/v1/relatorios/historico",
                             headers=tokens["admin"])).status_code == 200

    # Admin redefine a senha manualmente (exigindo troca no próximo acesso)
    r_red = await client.post(
        f"/api/v1/usuarios/{novo_id}/redefinir-senha",
        json={"nova_senha": "SenhaAdmin@2026", "deve_redefinir_senha": True},
        headers=tokens["admin"],
    )
    assert r_red.status_code == 204
    assert (await client.post("/api/v1/auth/login",
                              json={"matricula": "20249999", "senha": "SenhaInicial@1"})).status_code == 401
    r_log2 = await client.post("/api/v1/auth/login",
                               json={"matricula": "20249999", "senha": "SenhaAdmin@2026"})
    assert r_log2.status_code == 200 and r_log2.json()["deve_redefinir_senha"] is True
    h_novo2 = {"Authorization": f"Bearer {r_log2.json()['access_token']}"}
    # Enquanto não trocar a senha, leitura e escrita de dados são bloqueadas com 403,
    # mas /auth/me continua acessível para o fluxo de troca obrigatória no frontend.
    assert (await client.get("/api/v1/auth/me", headers=h_novo2)).status_code == 200
    assert (await client.get("/api/v1/chamados", headers=h_novo2)).status_code == 403
    assert (await client.post("/api/v1/chamados", json=CHAMADO_VALIDO,
                              headers=h_novo2)).status_code == 403
    # Não aceita repetir a mesma senha
    assert (await client.post(
        "/api/v1/auth/alterar-senha",
        json={"senha_atual": "SenhaAdmin@2026", "nova_senha": "SenhaAdmin@2026"},
        headers=h_novo2,
    )).status_code == 422

    # Rejeita senhas fracas (curta, sem maiúscula, sem minúscula, sem especial, com matrícula ou com próprio nome)
    for senha_fraca in (
        "Curta@1a",               # < 10 chars
        "todasminusculas@1",      # sem maiúscula
        "TODASMAIUSCULAS@1",      # sem minúscula
        "SemEspecial1234",        # sem especial
        "Abc@20249999x",          # contém matrícula
        "Abc@JoaoSilva1",         # contém próprio nome ("joao")
    ):
        r_fraca = await client.post(
            "/api/v1/auth/alterar-senha",
            json={"senha_atual": "SenhaAdmin@2026", "nova_senha": senha_fraca},
            headers=h_novo2,
        )
        assert r_fraca.status_code == 422, (senha_fraca, r_fraca.status_code)

    # Próprio usuário altera sua senha autenticado → limpa a flag, invalida sessões antigas e rotaciona o token
    r_alt = await client.post(
        "/api/v1/auth/alterar-senha",
        json={"senha_atual": "SenhaAdmin@2026", "nova_senha": "ChaveForte#2026"},
        headers=h_novo2,
    )
    assert r_alt.status_code == 204
    novo_token = r_alt.headers.get("x-new-access-token")
    assert novo_token
    # Token antigo emitido antes da troca de senha é imediatamente invalidado (401)
    assert (await client.post("/api/v1/chamados", json=CHAMADO_VALIDO,
                              headers=h_novo2)).status_code == 401
    # Token rotacionado continua funcionando normalmente
    h_novo2_rot = {"Authorization": f"Bearer {novo_token}"}
    assert (await client.post("/api/v1/chamados", json=CHAMADO_VALIDO,
                              headers=h_novo2_rot)).status_code == 201
    r_log3 = await client.post("/api/v1/auth/login",
                               json={"matricula": "20249999", "senha": "ChaveForte#2026"})
    assert r_log3.status_code == 200 and r_log3.json()["deve_redefinir_senha"] is False
    assert r_log3.json()["usando_senha_padrao"] is False
    # Logout invalida sessao_versao de forma persistente (mesmo que o cache em RAM seja limpo)
    h_log3 = {"Authorization": f"Bearer {r_log3.json()['access_token']}"}
    assert (await client.post("/api/v1/auth/logout", headers=h_log3)).status_code == 204
    container.revogacao._revogados.clear()  # type: ignore[attr-defined]
    assert (await client.get("/api/v1/auth/me", headers=h_log3)).status_code == 401

    # Login com senha padrão sinaliza usando_senha_padrao=True para abrir o pop-up no frontend
    r_padrao = await client.post("/api/v1/auth/login",
                                 json={"matricula": "20230001", "senha": SENHA_PADRAO_SEED})
    assert r_padrao.status_code == 200 and r_padrao.json()["usando_senha_padrao"] is True

    # Autoatendimento "esqueci a senha" (token de uso único)
    r_esq = await client.post("/api/v1/auth/esqueci-senha", json={"email": "joao.novo@unifap.br"})
    assert r_esq.status_code == 200
    tok_rec = container.autenticador.solicitar_recuperacao_senha("joao.novo@unifap.br")
    assert tok_rec is not None
    assert (await client.post("/api/v1/auth/redefinir-senha",
                              json={"token": tok_rec, "nova_senha": "SenhaRecuperada@2026"})).status_code == 204
    # Reuso do mesmo token falha (uso único)
    assert (await client.post("/api/v1/auth/redefinir-senha",
                              json={"token": tok_rec, "nova_senha": "OutraSenha@2026"})).status_code == 422
    assert (await client.post("/api/v1/auth/login",
                              json={"matricula": "20249999", "senha": "SenhaRecuperada@2026"})).status_code == 200


async def test_evidencia_download_rbac_e_anti_ssrf_google_drive(
    client: AsyncClient, tokens: H
) -> None:
    r_ch = await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["solicitante"])
    protocolo = r_ch.json()["protocolo"]

    r_up = await client.post(
        f"/api/v1/chamados/{protocolo}/evidencias",
        files={"arquivo": ("comprovacao.png", PNG, "image/png")},
        headers=tokens["solicitante"],
    )
    assert r_up.status_code == 201
    ev_id = r_up.json()["id"]

    # Dono e Admin conseguem baixar/visualizar a evidência; outro solicitante recebe 404
    r_dl = await client.get(f"/api/v1/chamados/{protocolo}/evidencias/{ev_id}",
                            headers=tokens["solicitante"])
    assert r_dl.status_code == 200 and r_dl.content == PNG
    assert (await client.get(f"/api/v1/chamados/{protocolo}/evidencias/{ev_id}",
                             headers=tokens["admin"])).status_code == 200
    assert (await client.get(f"/api/v1/chamados/{protocolo}/evidencias/{ev_id}",
                             headers=tokens["solicitante2"])).status_code == 404

    # Validação anti-SSRF no Google Drive
    assert extrair_id_google_drive("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view?usp=sharing") == "1AbCdEfGhIjKlMnOpQr"
    assert extrair_id_google_drive("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQr") == "1AbCdEfGhIjKlMnOpQr"
    for url_ruim in (
        "http://169.254.169.254/latest/meta-data/",
        "https://evil.com/file/d/1AbCdEfGhIjKlMnOpQr/view",
        "https://drive.google.com/file/d/../../etc/passwd",
    ):
        r_ssrf = await client.post(
            f"/api/v1/chamados/{protocolo}/evidencias/google-drive",
            json={"url": url_ruim},
            headers=tokens["solicitante"],
        )
        assert r_ssrf.status_code == 422, (url_ruim, r_ssrf.status_code)


async def test_bola_idor_e_bfla_escalacao_privilegio(client: AsyncClient, tokens: H) -> None:
    """BOLA/IDOR e BFLA: impede acesso cruzado a objetos e escalação entre perfis."""
    r_ch = await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["solicitante"])
    assert r_ch.status_code == 201
    proto = r_ch.json()["protocolo"]

    # IDOR: solicitante2 não pode ler, comentar, anexar, cancelar ou avaliar chamado de solicitante
    assert (await client.get(f"/api/v1/chamados/{proto}", headers=tokens["solicitante2"])).status_code == 404
    assert (await client.get(f"/api/v1/chamados/{proto}/historico", headers=tokens["solicitante2"])).status_code == 404
    assert (await client.post(
        f"/api/v1/chamados/{proto}/cancelar",
        json={"motivo": "Tentativa indevida de cancelamento."},
        headers=tokens["solicitante2"],
    )).status_code in (403, 404)
    assert (await client.post(
        f"/api/v1/chamados/{proto}/evidencias",
        files={"arquivo": ("foto.png", PNG, "image/png")},
        headers=tokens["solicitante2"],
    )).status_code in (403, 404)

    # Gestor atribui ao executor 1; executor 2 não pode iniciar/resolver/reencaminhar chamado alheio
    assert (await client.post(
        f"/api/v1/triagem/{proto}/atribuir",
        json={"executor_id": "u-exe-1"},
        headers=tokens["gestor"],
    )).status_code == 200
    assert (await client.post(f"/api/v1/chamados/{proto}/iniciar", headers=tokens["executor2"])).status_code in (403, 404)
    assert (await client.post(
        f"/api/v1/triagem/{proto}/reencaminhar",
        json={"motivo": "Tentativa de outro executor reencaminhar."},
        headers=tokens["executor2"],
    )).status_code in (403, 404)

    # BFLA: perfis não-admin bloqueados em /usuarios e /redefinir-senha
    for papel in ("solicitante", "executor", "gestor"):
        assert (await client.get("/api/v1/usuarios", headers=tokens[papel])).status_code == 403
        assert (await client.post(
            "/api/v1/usuarios/u-sol-1/redefinir-senha",
            json={"nova_senha": "Tentativa@2026"},
            headers=tokens[papel],
        )).status_code == 403

    # BFLA: solicitante e executor bloqueados em relatórios e atribuição
    for papel in ("solicitante", "executor"):
        assert (await client.get("/api/v1/relatorios/historico", headers=tokens[papel])).status_code == 403
        assert (await client.get("/api/v1/relatorios/exportar", headers=tokens[papel])).status_code == 403
        assert (await client.post(
            f"/api/v1/triagem/{proto}/atribuir",
            json={"executor_id": "u-exe-1"},
            headers=tokens[papel],
        )).status_code == 403


def test_anti_ssrf_redirect_por_salto_google_drive() -> None:
    """Anti-SSRF por salto: só permite HTTPS nos hosts oficiais do Google Drive."""
    import httpx
    from src.core.exceptions import ValidacaoDominio
    from src.modules.evidencias.storage_service import _validar_url_redirect_drive

    _validar_url_redirect_drive(httpx.URL("https://drive.google.com/uc?export=download&id=123"))
    _validar_url_redirect_drive(httpx.URL("https://drive.usercontent.google.com/download?id=123"))
    _validar_url_redirect_drive(httpx.URL("https://doc-0c-4g-docs.googleusercontent.com/docs/securesc"))

    for ruim in (
        "http://drive.google.com/uc?id=123",
        "https://169.254.169.254/latest/meta-data/",
        "https://evil.com/arquivo.png",
        "https://googleusercontent.com.evil.com/x",
        "http://127.0.0.1:8080/health",
    ):
        with pytest.raises(ValidacaoDominio):
            _validar_url_redirect_drive(httpx.URL(ruim))


async def test_upload_poliglota_spoofing_e_content_disposition(
    client: AsyncClient, tokens: H
) -> None:
    """Rejeita arquivo vazio/poliglota e escapa Content-Disposition no download."""
    proto = (await client.post("/api/v1/chamados", json=CHAMADO_VALIDO,
                               headers=tokens["solicitante"])).json()["protocolo"]

    # Spoofing: extensão .jpg + MIME image/jpeg, mas conteúdo HTML/XSS
    r_xss = await client.post(
        f"/api/v1/chamados/{proto}/evidencias",
        files={"arquivo": ("falso.jpg", b"<html><script>alert(1)</script></html>", "image/jpeg")},
        headers=tokens["solicitante"],
    )
    assert r_xss.status_code == 415

    # Arquivo vazio (0 bytes)
    r_vazio = await client.post(
        f"/api/v1/chamados/{proto}/evidencias",
        files={"arquivo": ("vazio.png", b"", "image/png")},
        headers=tokens["solicitante"],
    )
    assert r_vazio.status_code == 415

    # Nome com aspas e ponto-e-vírgula não quebra Content-Disposition
    r_ok = await client.post(
        f"/api/v1/chamados/{proto}/evidencias",
        files={"arquivo": ('foto";evil=1.png', PNG, "image/png")},
        headers=tokens["solicitante"],
    )
    assert r_ok.status_code == 201
    ev_id = r_ok.json()["id"]
    r_dl = await client.get(f"/api/v1/chamados/{proto}/evidencias/{ev_id}",
                            headers=tokens["solicitante"])
    assert r_dl.status_code == 200
    assert "evil=1" not in r_dl.headers.get("content-disposition", "").split(";")[0]


async def test_postgrest_filter_injection_e_cors_malicioso(
    client: AsyncClient, tokens: H
) -> None:
    """Rejeita payloads de injeção PostgREST/path traversal e bloqueia CORS malicioso."""
    for mat_ruim in (
        "20230001,id.neq.null",
        "20230001)or(id.neq.null",
        "'; DROP TABLE perfis;--",
    ):
        r = await client.post("/api/v1/auth/login",
                              json={"matricula": mat_ruim, "senha": SENHA_PADRAO_SEED})
        assert r.status_code in (401, 422), (mat_ruim, r.status_code)

    assert (await client.get("/api/v1/chamados/2026-000001,id.neq.null",
                             headers=tokens["admin"])).status_code == 422

    # CORS: origem externa não autorizada não recebe Access-Control-Allow-Origin
    r_cors = await client.get(
        "/api/v1/info", headers={"Origin": "https://site-malicioso.example"}
    )
    assert r_cors.status_code == 200
    assert "access-control-allow-origin" not in r_cors.headers


async def test_triagem_executores_e_edicao_usuario_admin(
    client: AsyncClient, tokens: H
) -> None:
    """Gestor lista executores ativos; Admin atualiza setor/perfil/acesso com revogação."""
    assert (await client.get("/api/v1/triagem/executores",
                             headers=tokens["solicitante"])).status_code == 403
    r_ex = await client.get("/api/v1/triagem/executores", headers=tokens["gestor"])
    assert r_ex.status_code == 200 and len(r_ex.json()) >= 2

    # Admin cria novo executor com setor e depois altera/desativa via PATCH
    r_cria = await client.post(
        "/api/v1/usuarios",
        json={
            "matricula": "20248888",
            "nome": "Tecnico Teste Sync",
            "email": "tecnico.sync@unifap.br",
            "senha": "SenhaInicial@1",
            "perfil": "EXECUTOR",
            "setor": "Elétrica",
            "vinculo": "tecnico_administrativo",
        },
        headers=tokens["admin"],
    )
    assert r_cria.status_code == 201
    uid = r_cria.json()["id"]

    # Login do executor gera token válido
    r_log = await client.post("/api/v1/auth/login",
                              json={"matricula": "20248888", "senha": "SenhaInicial@1"})
    assert r_log.status_code == 200
    h_exe = {"Authorization": f"Bearer {r_log.json()['access_token']}"}

    # Não-admin não pode alterar usuário
    assert (await client.patch(f"/api/v1/usuarios/{uid}",
                               json={"setor": "Refrigeração"},
                               headers=tokens["gestor"])).status_code == 403

    # Admin não pode desativar a si mesmo
    me_admin = (await client.get("/api/v1/auth/me", headers=tokens["admin"])).json()["id"]
    assert (await client.patch(f"/api/v1/usuarios/{me_admin}",
                               json={"vinculo_ativo": False},
                               headers=tokens["admin"])).status_code == 422

    # Admin atualiza setor e desativa usuário -> token anterior do executor é revogado (401)
    r_upd = await client.patch(
        f"/api/v1/usuarios/{uid}",
        json={"setor": "Refrigeração", "vinculo_ativo": False},
        headers=tokens["admin"],
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["setor"] == "Refrigeração" and r_upd.json()["vinculo_ativo"] is False
    assert (await client.get("/api/v1/auth/me", headers=h_exe)).status_code == 401



