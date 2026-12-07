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
            return Protocolo("2026-000001")

    gestor = GestorDeChamado(
        repo, InMemoryCatalogoAdapter(), AvaliadorDePrioridade(), _GeradorFixo(),
        BackgroundNotificationService([], DiretorioDestinatariosInstitucional(auth)),
    )
    chamado = gestor.abrir_chamado(AbrirChamadoRequest.model_validate(CHAMADO_VALIDO), sol)
    # V06: protocolo repetido não sobrescreve
    with pytest.raises(ConflitoConcorrencia):
        gestor.abrir_chamado(AbrirChamadoRequest.model_validate(CHAMADO_VALIDO), sol)

    # V05: dois leitores carregam o mesmo atualizado_em; segundo update falha com ConflitoConcorrencia
    c1 = repo.obter(chamado.protocolo)
    c2 = repo.obter(chamado.protocolo)
    assert c1 is not None and c2 is not None
    esperado = c1.atualizado_em
    c1.atualizado_em = esperado + timedelta(seconds=1)
    repo.salvar(c1, esperado)
    c2.atualizado_em = esperado + timedelta(seconds=2)
    with pytest.raises(ConflitoConcorrencia):
        repo.salvar(c2, esperado)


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
        await svc.anexar("2026-000001", "foto.png", "image/png", leitor, ator)
    # Nenhum arquivo órfão deixado em disco
    assert list((tmp_path / "2026-000001").glob("*")) == []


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


# ---------------------------------------------------------------------- Hardening Extra & Requisições Extremas
async def test_privilegiado_inativo_nao_le_chamados_ou_anexos_alheios(
    client: AsyncClient, tokens: H, container: Container
) -> None:
    """Gestor/Admin com vínculo inativo não acessa fila nem chamados/evidências de terceiros."""
    # Solicitante abre chamado com evidência e gestor adiciona comentário interno
    r_ch = await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["solicitante"])
    assert r_ch.status_code == 201
    proto_terceiro = r_ch.json()["protocolo"]
    ev_id = (
        await client.post(
            f"/api/v1/chamados/{proto_terceiro}/evidencias",
            files={"arquivo": ("foto.png", PNG, "image/png")},
            headers=tokens["solicitante"],
        )
    ).json()["id"]
    await client.post(
        f"/api/v1/chamados/{proto_terceiro}/comentarios",
        json={"texto": "DETALHE_SIGILOSO_GESTOR", "interno": True},
        headers=tokens["gestor"],
    )

    # Admin cria novo gestor, que faz login, e depois é desativado pelo admin
    r_ges = await client.post(
        "/api/v1/usuarios",
        json={
            "matricula": "40009999",
            "nome": "Gestor Temporario",
            "email": "gestor.temp@unifap.br",
            "senha": "SenhaInicial@1",
            "perfil": "GESTOR",
            "vinculo": "tecnico_administrativo",
        },
        headers=tokens["admin"],
    )
    assert r_ges.status_code == 201
    gid = r_ges.json()["id"]
    await client.patch(
        f"/api/v1/usuarios/{gid}", json={"vinculo_ativo": False}, headers=tokens["admin"]
    )
    r_log = await client.post(
        "/api/v1/auth/login", json={"matricula": "40009999", "senha": "SenhaInicial@1"}
    )
    assert r_log.status_code == 200
    h_ges_inativo = {"Authorization": f"Bearer {r_log.json()['access_token']}"}

    # Gestor inativo não vê chamados de terceiros na listagem nem no detalhe/histórico/evidência
    lista = await client.get("/api/v1/chamados", headers=h_ges_inativo)
    assert lista.status_code == 200 and lista.json() == []
    assert (
        await client.get(f"/api/v1/chamados/{proto_terceiro}", headers=h_ges_inativo)
    ).status_code == 404
    assert (
        await client.get(f"/api/v1/chamados/{proto_terceiro}/historico", headers=h_ges_inativo)
    ).status_code == 404
    assert (
        await client.get(
            f"/api/v1/chamados/{proto_terceiro}/evidencias/{ev_id}", headers=h_ges_inativo
        )
    ).status_code == 404

    # Simula conta já existente (solicitante tornou-se gestor inativo) consultando chamado próprio:
    # comentários internos e executor_nome permanecem ocultos enquanto inativo.
    sol_id = (await client.get("/api/v1/auth/me", headers=tokens["solicitante"])).json()["id"]
    assert (
        await client.post(
            f"/api/v1/triagem/{proto_terceiro}/atribuir",
            json={"executor_id": "u-exe-1"},
            headers=tokens["gestor"],
        )
    ).status_code == 200
    await client.patch(
        f"/api/v1/usuarios/{sol_id}",
        json={"perfil": "GESTOR", "vinculo_ativo": False},
        headers=tokens["admin"],
    )
    r_relog = await client.post(
        "/api/v1/auth/login", json={"matricula": "20230001", "senha": SENHA_PADRAO_SEED}
    )
    h_proprio_inativo = {"Authorization": f"Bearer {r_relog.json()['access_token']}"}
    r_det = await client.get(f"/api/v1/chamados/{proto_terceiro}", headers=h_proprio_inativo)
    assert r_det.status_code == 200
    assert r_det.json()["executor_nome"] is None
    assert "DETALHE_SIGILOSO_GESTOR" not in r_det.text
    r_hist = await client.get(
        f"/api/v1/chamados/{proto_terceiro}/historico", headers=h_proprio_inativo
    )
    assert r_hist.status_code == 200 and "COMENTARIO_INTERNO" not in r_hist.text


async def test_extremo_spoofing_xff_flood_chaves_e_brute_force_alterar_senha(
    tmp_path: Path,
) -> None:
    """Impede bypass de rate-limit via X-Forwarded-For falso e limita /auth/alterar-senha."""
    from src.modules.autenticacao.service import InMemoryLimitadorTentativas

    s = Settings(
        upload_dir=tmp_path / "u",
        confiar_proxy_headers=True,
        login_max_tentativas_conta=2,
        login_max_tentativas_ip=3,
        supabase_url=None,
        supabase_secret_key=None,
    )
    app_p = criar_app(s)
    async with AsyncClient(transport=ASGITransport(app=app_p), base_url="http://test") as c:
        # Atacante altera o 1º IP em X-Forwarded-For e injeta newline, atrás do IP real 203.0.113.50
        # seguido de hop CGNAT interno (100.64.0.4). O IP real deve prevalecer.
        for i in range(3):
            r = await c.post(
                "/api/v1/auth/login",
                json={"matricula": f"9999000{i}", "senha": "Errada@2026"},
                headers={"X-Forwarded-For": f"198.51.100.{i + 1}, bad\nval, 203.0.113.50, 100.64.0.4"},
            )
            assert r.status_code == 401
        r_429 = await c.post(
            "/api/v1/auth/login",
            json={"matricula": "20230001", "senha": SENHA_PADRAO_SEED},
            headers={"X-Forwarded-For": "198.51.100.250, 203.0.113.50, 100.64.0.9"},
        )
        assert r_429.status_code == 429

        # Brute force contra senha_atual em /auth/alterar-senha dispara 429
        tok = (
            await c.post(
                "/api/v1/auth/login",
                json={"matricula": "20230001", "senha": SENHA_PADRAO_SEED},
                headers={"X-Forwarded-For": "203.0.113.99"},
            )
        ).json()["access_token"]
        h = {"Authorization": f"Bearer {tok}"}
        for _ in range(2):
            assert (
                await c.post(
                    "/api/v1/auth/alterar-senha",
                    json={"senha_atual": "SenhaErrada1", "nova_senha": "ChaveForte#2026"},
                    headers=h,
                )
            ).status_code == 401
        assert (
            await c.post(
                "/api/v1/auth/alterar-senha",
                json={"senha_atual": SENHA_PADRAO_SEED, "nova_senha": "ChaveForte#2026"},
                headers=h,
            )
        ).status_code == 429

    # Limite O(1) sob flood de 2000 chaves distintas (sem crescimento descontrolado de memória)
    lim = InMemoryLimitadorTentativas(janela=timedelta(minutes=15))
    lim._LIMITE_CHAVES = 128
    for i in range(2000):
        lim.registrar_falha(f"conta:flood-{i}")
    assert len(lim._falhas) <= 128

    # Recuperação de senha: novo token invalida token anterior do mesmo usuário
    auth_rec = InMemoryAuthAdapter()
    t1 = auth_rec.solicitar_recuperacao_senha("ana@unifap.br")
    t2 = auth_rec.solicitar_recuperacao_senha("ana@unifap.br")
    assert t1 and t2 and t1 != t2
    from src.core.exceptions import ValidacaoDominio
    with pytest.raises(ValidacaoDominio):
        auth_rec.confirmar_recuperacao_senha(t1, "SenhaNova#2026")
    auth_rec.confirmar_recuperacao_senha(t2, "SenhaNova#2026")


async def test_extremo_fail_closed_supabase_e_redefinicao_preserva_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Falha no Auth Admin falha fechada (502) em vez de vazar sessao_versao=1."""
    import httpx
    from src.core.supabase_client import ErroPersistenciaSupabase, SupabaseClient
    from src.modules.autenticacao.supabase_adapter import SupabaseAuthAdapter

    sc = SupabaseClient("https://exemplo.supabase.co", "sb_secret_test")
    try:
        def _erro_rede(*_a: object, **_kw: object) -> object:
            raise httpx.ConnectError("timeout simulado")

        monkeypatch.setattr(httpx, "get", _erro_rede)
        with pytest.raises(ErroPersistenciaSupabase):
            sc.obter_app_metadata_auth("user-1")

        monkeypatch.setattr(httpx, "put", _erro_rede)
        with pytest.raises(ErroPersistenciaSupabase):
            sc.atualizar_app_metadata_auth("user-1", {"sessao_versao": 2})

        # Redefinir senha forte não reseta senha_alterada=False
        gravado: dict[str, object] = {}
        monkeypatch.setattr(
            sc,
            "select",
            lambda _t, _p=None: [
                {
                    "id": "u-1",
                    "matricula_siape": "20230001",
                    "nome": "Ana",
                    "email": "ana@unifap.br",
                    "perfis": ["solicitante"],
                    "vinculo_ativo": True,
                    "acesso_local_ativo": True,
                }
            ],
        )
        monkeypatch.setattr(sc, "obter_app_metadata_auth", lambda _uid: {"sessao_versao": 3})

        def _cap_update(
            _uid: str,
            _nova: str,
            *,
            deve_redefinir_senha: bool = False,
            senha_alterada: bool = False,
            sessao_versao: int | None = None,
        ) -> None:
            gravado.update(
                {
                    "deve": deve_redefinir_senha,
                    "alterada": senha_alterada,
                    "sv": sessao_versao,
                }
            )

        monkeypatch.setattr(sc, "atualizar_senha_auth", _cap_update)
        adapt = SupabaseAuthAdapter(sc, permitir_senha_demo=True)
        adapt.redefinir_senha("u-1", "NovaForte#2026", deve_redefinir_senha=False)
        assert gravado == {"deve": False, "alterada": True, "sv": 4}
    finally:
        sc.close()


async def test_requisicoes_extremas_payloads_paths_uploads_e_csp(
    client: AsyncClient, tokens: H, container: Container
) -> None:
    """Fuzzing HTTP defensivo: NUL bytes, JWT gigante, traversal, chunks de 1B, polyglot e CSP."""
    # 1) JWT gigante (>4KB), alg=none e formato inválido -> 401
    for tok_ruim in (
        "a" * 8192,
        "sem_pontos_alg_none",
        ".".join(["eyJhbGciOiJub25lIn0", "eyJzdWIiOiJ1LWFkbS0xIn0", ""]),
    ):
        r = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_ruim}"})
        assert r.status_code == 401

    # 2) NUL bytes em corpo e query string -> 422 (sem erro 500/502)
    assert (
        await client.post(
            "/api/v1/chamados",
            json={**CHAMADO_VALIDO, "descricao": "Descricao\x00Invalida com tamanho suficiente"},
            headers=tokens["solicitante"],
        )
    ).status_code == 422
    assert (
        await client.get(
            "/api/v1/chamados?local_id=BL1%00EQ", headers=tokens["solicitante"]
        )
    ).status_code == 422

    # 3) Traversal/injeção em path params e offsets/filtros extremos -> 422
    for bad_uid in ("..%2F..", "u1,id.neq.null", "u1;drop", "a" * 80):
        assert (
            await client.patch(
                f"/api/v1/usuarios/{bad_uid}",
                json={"setor": "TI"},
                headers=tokens["admin"],
            )
        ).status_code in (404, 422)
    assert (
        await client.get("/api/v1/chamados?deslocamento=999999999", headers=tokens["solicitante"])
    ).status_code == 422
    assert (
        await client.get(f"/api/v1/chamados?local_id={'X' * 120}", headers=tokens["solicitante"])
    ).status_code == 422
    assert (
        await client.get(f"/api/v1/catalogo/locais?bloco={'B' * 120}", headers=tokens["solicitante"])
    ).status_code == 422

    # 4) CSP endurecida nas rotas frontend e API
    r_front = await client.get("/")
    csp_front = r_front.headers["content-security-policy"]
    assert "object-src 'none'" in csp_front
    assert "base-uri 'self'" in csp_front
    assert "form-action 'self'" in csp_front
    r_api = await client.get("/api/v1/info")
    csp_api = r_api.headers["content-security-policy"]
    assert "base-uri 'none'" in csp_api and "form-action 'none'" in csp_api

    # 5) Uploads extremos: múltiplos arquivos, campo extra, MP4 falso (ftyp binário) e MIME inseguro no download
    proto = (
        await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["solicitante"])
    ).json()["protocolo"]
    r_multi = await client.post(
        f"/api/v1/chamados/{proto}/evidencias",
        files=[("arquivo", ("a.png", PNG, "image/png")), ("extra", ("b.png", PNG, "image/png"))],
        headers=tokens["solicitante"],
    )
    assert r_multi.status_code in (400, 422)

    r_fake_mp4 = await client.post(
        f"/api/v1/chamados/{proto}/evidencias",
        files={"arquivo": ("falso.mp4", b"\x00\x00\x00\x18ftyp\xff\x00\x01\x02data", "video/mp4")},
        headers=tokens["solicitante"],
    )
    assert r_fake_mp4.status_code == 415

    # Streaming fragmentado (1 byte por chunk) valida WebP corretamente sem falso positivo
    webp = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 32
    pos = {"i": 0}

    async def leitor_1b(_n: int) -> bytes:
        idx = pos["i"]
        if idx >= len(webp):
            return b""
        pos["i"] += 1
        return webp[idx : idx + 1]

    sol = container.autenticador.obter_por_id("u-sol-1")
    assert sol is not None
    ev_webp = await container.evidencias.anexar(proto, "micro.webp", "image/webp", leitor_1b, sol)
    assert ev_webp.tamanho_bytes == len(webp)

    # MIME inesperado em evidência gravada é rebaixado para attachment/octet-stream (anti-XSS)
    ch_ent = container.gestor_chamados.obter_chamado(proto, sol)
    assert ch_ent.evidencias
    svg_id = "ev-svg-inseguro"
    arq_fake = container.settings.upload_dir / proto / f"{svg_id}.svg"
    arq_fake.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
    ch_ent.evidencias.append(
        Evidencia(
            id=svg_id,
            nome_arquivo='evil"\r\n.svg',
            content_type="image/svg+xml",
            tamanho_bytes=37,
            caminho=str(arq_fake),
            enviado_por=sol.id,
            enviado_em=datetime.now(UTC),
        )
    )
    esperado_ev = ch_ent.atualizado_em
    ch_ent.atualizado_em = esperado_ev + timedelta(seconds=1)
    container.gestor_chamados._repo.salvar(ch_ent, esperado_ev)  # type: ignore[attr-defined]
    r_dl_svg = await client.get(
        f"/api/v1/chamados/{proto}/evidencias/{svg_id}", headers=tokens["solicitante"]
    )
    assert r_dl_svg.status_code == 200
    assert r_dl_svg.headers["content-type"].startswith("application/octet-stream")
    assert r_dl_svg.headers["content-disposition"].startswith("attachment;")
    assert "\r" not in r_dl_svg.headers["content-disposition"]
    assert (
        await client.get(
            f"/api/v1/chamados/{proto}/evidencias/bad..id", headers=tokens["solicitante"]
        )
    ).status_code == 422


async def test_rajada_concorrente_abertura_reabertura_e_teto_evidencias(
    tmp_path: Path,
) -> None:
    """Simula rajadas concorrentes (asyncio.gather) validando lock e concorrência otimista."""
    import asyncio

    s = Settings(
        upload_dir=tmp_path / "u",
        max_evidencias_por_chamado=2,
        supabase_url=None,
        supabase_secret_key=None,
    )
    app_c = criar_app(s)
    async with AsyncClient(transport=ASGITransport(app=app_c), base_url="http://test") as c:
        h_sol = {
            "Authorization": f"Bearer {(await c.post('/api/v1/auth/login', json={'matricula': '20230001', 'senha': SENHA_PADRAO_SEED})).json()['access_token']}"
        }
        h_ges = {
            "Authorization": f"Bearer {(await c.post('/api/v1/auth/login', json={'matricula': '40000001', 'senha': SENHA_PADRAO_SEED})).json()['access_token']}"
        }
        h_exe = {
            "Authorization": f"Bearer {(await c.post('/api/v1/auth/login', json={'matricula': '30000001', 'senha': SENHA_PADRAO_SEED})).json()['access_token']}"
        }

        # 25 aberturas simultâneas: todos protocolos únicos, zero colisão
        aberturas = await asyncio.gather(
            *[c.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=h_sol) for _ in range(25)]
        )
        assert all(r.status_code == 201 for r in aberturas)
        protocolos = [r.json()["protocolo"] for r in aberturas]
        assert len(set(protocolos)) == 25

        # Prepara 1 chamado em RESOLVIDO e dispara 12 reaberturas concorrentes -> só 1 passa (409 nas demais)
        alvo = protocolos[0]
        await c.post(
            f"/api/v1/triagem/{alvo}/atribuir", json={"executor_id": "u-exe-1"}, headers=h_ges
        )
        await c.post(f"/api/v1/chamados/{alvo}/iniciar", headers=h_exe)
        await c.post(
            f"/api/v1/chamados/{alvo}/resolver",
            json={"solucao": "Troca do disjuntor realizada com testes."},
            headers=h_exe,
        )
        reaberturas = await asyncio.gather(
            *[
                c.post(
                    f"/api/v1/chamados/{alvo}/reabrir",
                    json={"motivo": f"Reabertura concorrente tentativa {i}."},
                    headers=h_sol,
                )
                for i in range(12)
            ]
        )
        ok_reab = [r for r in reaberturas if r.status_code == 200]
        conflitos = [r for r in reaberturas if r.status_code in (409, 422)]
        assert len(ok_reab) == 1
        assert len(ok_reab) + len(conflitos) == 12

        # 10 uploads concorrentes com teto=2: no máximo 2 passam, nenhuma falha 500 nem excede o teto
        p_upload = protocolos[1]
        uploads = await asyncio.gather(
            *[
                c.post(
                    f"/api/v1/chamados/{p_upload}/evidencias",
                    files={"arquivo": (f"ev{i}.png", PNG, "image/png")},
                    headers=h_sol,
                )
                for i in range(10)
            ]
        )
        sucessos_up = [r for r in uploads if r.status_code == 201]
        assert 1 <= len(sucessos_up) <= 2
        assert all(r.status_code in (201, 409, 422) for r in uploads)
        det = await c.get(f"/api/v1/chamados/{p_upload}", headers=h_sol)
        assert len(det.json()["evidencias"]) == len(sucessos_up) <= 2


def test_supabase_repositorio_insert_usa_protocolo_do_banco_sem_colisao() -> None:
    """INSERT no Supabase delega o protocolo ao trigger global, evitando colisão após restart."""
    from src.modules.chamados.domain.entities import Chamado, Prioridade
    from src.modules.chamados.supabase_repository import SupabaseRepositorioChamado

    chamadas: list[tuple[str, str, dict[str, object]]] = []

    class _FakeClient:
        def select(self, tabela: str, _params: dict[str, str]) -> list[dict[str, object]]:
            if tabela == "ambientes":
                return [{"id": "amb-1", "codigo": "BL1-1-LAB1"}]
            if tabela == "categorias":
                return [{"id": "cat-1", "nome": "Climatizacao"}]
            raise AssertionError(f"INSERT não deve consultar {tabela} pelo protocolo em memória")

        def insert(self, tabela: str, payload: dict[str, object]) -> dict[str, object]:
            chamadas.append(("insert", tabela, dict(payload)))
            assert "protocolo" not in payload
            return {
                "id": "ch-uuid-99",
                "protocolo": "2026-000042",
                "prioridade": "alta",
                "atualizado_em": "2026-12-07T15:50:00+00:00",
            }

    repo = SupabaseRepositorioChamado(_FakeClient())  # type: ignore[arg-type]
    agora = datetime(2026, 12, 7, 15, 50, tzinfo=UTC)
    chamado = Chamado(
        protocolo="2026-000001",
        descricao="Ar-condicionado sem funcionar no laboratório.",
        solicitante_id="u-sol-1",
        local_id="BL1-1-LAB1",
        categoria_id="CLIMATIZACAO",
        equipamento=None,
        prioridade=Prioridade.ALTA,
        criado_em=agora,
        atualizado_em=agora,
        impacta_aulas=True,
    )
    repo.salvar(chamado, atualizado_em_esperado=None)
    assert chamado.protocolo == "2026-000042"
    assert len(chamadas) == 1





