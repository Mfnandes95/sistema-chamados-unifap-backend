from pathlib import Path
from typing import Literal, cast

import pytest
from httpx import ASGITransport, AsyncClient

from src.core.config import Settings
from src.core.container import Container
from src.core.supabase_client import SupabaseClient
from src.main import criar_app
from src.modules.notificacoes.service import BackgroundNotificationService
from tests.conftest import CHAMADO_VALIDO

H = dict[str, dict[str, str]]
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100


async def _abrir(client: AsyncClient, tokens: H) -> str:
    r = await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["solicitante"])
    assert r.status_code == 201, r.text
    return str(r.json()["protocolo"])


async def test_login_invalido_e_me(client: AsyncClient, tokens: H) -> None:
    r = await client.post("/api/v1/auth/login", json={"matricula": "20230001", "senha": "errada123"})
    assert r.status_code == 401
    r = await client.get("/api/v1/auth/me", headers=tokens["gestor"])
    assert r.json()["perfil"] == "GESTOR"
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_fluxo_completo(client: AsyncClient, tokens: H, container: Container) -> None:
    protocolo = await _abrir(client, tokens)
    assert len(protocolo) == 11 and protocolo[4] == "-" and protocolo[:4].isdigit()

    r = await client.get(f"/api/v1/chamados/{protocolo}", headers=tokens["solicitante"])
    assert r.json()["status"] == "ABERTO" and r.json()["prioridade"] == "ALTA"

    # D1/D1a: apenas o gestor ajusta prioridade manualmente (inclusive para CRITICA)
    r_prio = await client.patch(
        f"/api/v1/triagem/{protocolo}/prioridade",
        json={"prioridade": "CRITICA", "motivo": "Laboratório com aula prática imediata."},
        headers=tokens["gestor"],
    )
    assert r_prio.status_code == 200 and r_prio.json()["prioridade"] == "CRITICA"

    r = await client.get("/api/v1/triagem/fila", headers=tokens["gestor"])
    assert [x["protocolo"] for x in r.json()] == [protocolo]

    r = await client.post(f"/api/v1/triagem/{protocolo}/atribuir",
                          json={"executor_id": "u-exe-1"}, headers=tokens["gestor"])
    assert r.status_code == 200 and r.json()["status"] == "ATRIBUIDO"

    r = await client.post(f"/api/v1/chamados/{protocolo}/comentarios",
                          json={"texto": "Verificar compressor", "interno": True},
                          headers=tokens["executor"])
    assert r.status_code == 201

    r = await client.get(f"/api/v1/chamados/{protocolo}", headers=tokens["solicitante"])
    assert r.json()["comentarios"] == []  # comentário interno oculto

    r = await client.post(f"/api/v1/chamados/{protocolo}/evidencias",
                          files={"arquivo": ("foto.png", PNG, "image/png")},
                          headers=tokens["solicitante"])
    assert r.status_code == 201, r.text

    assert (await client.post(f"/api/v1/chamados/{protocolo}/iniciar",
                              headers=tokens["executor"])).json()["status"] == "EM_ATENDIMENTO"
    r = await client.post(f"/api/v1/chamados/{protocolo}/resolver",
                          json={"solucao": "Troca do capacitor do compressor."},
                          headers=tokens["executor"])
    assert r.json()["status"] == "RESOLVIDO"

    r = await client.post(f"/api/v1/chamados/{protocolo}/reabrir",
                          json={"motivo": "Voltou a desligar sozinho."},
                          headers=tokens["solicitante"])
    assert r.json()["status"] == "REABERTO" and r.json()["reaberturas"] == 1

    await client.post(f"/api/v1/chamados/{protocolo}/iniciar", headers=tokens["executor"])
    await client.post(f"/api/v1/chamados/{protocolo}/resolver",
                      json={"solucao": "Troca da placa eletrônica."}, headers=tokens["executor"])
    r = await client.post(f"/api/v1/chamados/{protocolo}/avaliacao",
                          json={"nota": 5}, headers=tokens["solicitante"])
    assert r.json()["status"] == "FECHADO"

    r = await client.get(f"/api/v1/chamados/{protocolo}/historico", headers=tokens["solicitante"])
    acoes = [x["acao"] for x in r.json()]
    assert "COMENTARIO_INTERNO" not in acoes and acoes[0] == "ABERTURA"
    r = await client.get(f"/api/v1/chamados/{protocolo}/historico", headers=tokens["gestor"])
    assert "COMENTARIO_INTERNO" in [x["acao"] for x in r.json()]

    notif = cast(BackgroundNotificationService, container.notificacoes)
    assert notif.quantidade_pendentes() == 0  # despachadas via BackgroundTasks

    r = await client.get("/api/v1/relatorios/historico", headers=tokens["gestor"])
    rel = r.json()
    assert rel["total_chamados"] == 1 and rel["media_avaliacao"] == 5.0
    r = await client.get("/api/v1/relatorios/exportar?formato=pdf", headers=tokens["gestor"])
    assert r.content.startswith(b"%PDF")
    r = await client.get("/api/v1/relatorios/exportar?formato=csv", headers=tokens["gestor"])
    assert b"BL1-1-LAB1" in r.content


async def test_rbac(client: AsyncClient, tokens: H) -> None:
    protocolo = await _abrir(client, tokens)
    # RN02: vínculo inativo não abre chamado
    r = await client.post("/api/v1/chamados", json=CHAMADO_VALIDO, headers=tokens["inativo"])
    assert r.status_code == 403
    # RN04 / D2: executor não atribui nem reencaminha; solicitante não cancela após triagem
    r = await client.post(f"/api/v1/triagem/{protocolo}/atribuir",
                          json={"executor_id": "u-exe-1"}, headers=tokens["executor"])
    assert r.status_code == 403
    r = await client.post(f"/api/v1/triagem/{protocolo}/reencaminhar",
                          json={"motivo": "Não é da minha área"}, headers=tokens["executor"])
    assert r.status_code == 403
    r = await client.patch(f"/api/v1/triagem/{protocolo}/prioridade",
                           json={"prioridade": "BAIXA"}, headers=tokens["executor"])
    assert r.status_code == 403
    # outro solicitante não enxerga
    r = await client.get(f"/api/v1/chamados/{protocolo}", headers=tokens["solicitante2"])
    assert r.status_code == 404
    # solicitante não acessa relatórios nem fila
    assert (await client.get("/api/v1/relatorios/historico",
                             headers=tokens["solicitante"])).status_code == 403
    assert (await client.get("/api/v1/triagem/fila",
                             headers=tokens["solicitante"])).status_code == 403


async def test_reencaminhamento_pelo_gestor_muda_para_reencaminhado(
    client: AsyncClient, tokens: H
) -> None:
    protocolo = await _abrir(client, tokens)
    await client.post(f"/api/v1/triagem/{protocolo}/atribuir",
                      json={"executor_id": "u-exe-1"}, headers=tokens["gestor"])
    # Solicitante não pode cancelar após a triagem (atribuído)
    r_cancel = await client.post(
        f"/api/v1/chamados/{protocolo}/cancelar",
        json={"motivo": "Tentativa após triagem realizada."},
        headers=tokens["solicitante"],
    )
    assert r_cancel.status_code == 422
    # D2: executor não reencaminha
    r = await client.post(f"/api/v1/triagem/{protocolo}/reencaminhar",
                          json={"motivo": "Problema é de rede, não elétrico."},
                          headers=tokens["executor"])
    assert r.status_code == 403
    # D2: gestor reencaminha e o chamado vai para REENCAMINHADO
    r = await client.post(f"/api/v1/triagem/{protocolo}/reencaminhar",
                          json={"motivo": "Problema é de rede, não elétrico."},
                          headers=tokens["gestor"])
    assert r.status_code == 200
    assert r.json()["status"] == "REENCAMINHADO" and r.json()["executor_id"] is None


async def test_validacoes_payload(client: AsyncClient, tokens: H) -> None:
    ruim = {**CHAMADO_VALIDO, "local_id": "SALA-FANTASMA"}
    r = await client.post("/api/v1/chamados", json=ruim, headers=tokens["solicitante"])
    assert r.status_code == 422 and r.json()["erro"] == "VALIDACAO_DOMINIO"
    extra = {**CHAMADO_VALIDO, "prioridade": "CRITICA"}  # cliente não define prioridade
    r = await client.post("/api/v1/chamados", json=extra, headers=tokens["solicitante"])
    assert r.status_code == 422
    r = await client.get("/api/v1/chamados/protocolo-invalido", headers=tokens["gestor"])
    assert r.status_code == 422


async def test_transicao_invalida(client: AsyncClient, tokens: H) -> None:
    protocolo = await _abrir(client, tokens)
    r = await client.post(f"/api/v1/chamados/{protocolo}/avaliacao", json={"nota": 4},
                          headers=tokens["solicitante"])
    assert r.status_code == 409


async def test_evidencia_rejeitada(client: AsyncClient, tokens: H) -> None:
    protocolo = await _abrir(client, tokens)
    url = f"/api/v1/chamados/{protocolo}/evidencias"
    r = await client.post(url, files={"arquivo": ("x.png", b"GIF89a....", "image/png")},
                          headers=tokens["solicitante"])
    assert r.status_code == 415
    r = await client.post(url, files={"arquivo": ("x.exe", b"MZ", "application/x-msdownload")},
                          headers=tokens["solicitante"])
    assert r.status_code == 415
    grande = b"\x89PNG\r\n\x1a\n" + b"\x00" * (1024 * 65)
    r = await client.post(url, files={"arquivo": ("x.png", grande, "image/png")},
                          headers=tokens["solicitante"])
    assert r.status_code == 413


async def test_live_e_health_supabase_degradado(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r_live = await client.get("/live")
    assert r_live.status_code == 200 and r_live.json() == {"status": "ok"}

    estado_banco = {"ok": True}
    monkeypatch.setattr(SupabaseClient, "healthcheck", lambda _self: estado_banco["ok"])

    casos: list[tuple[Literal["desenvolvimento", "producao"], dict[str, object], dict[str, object]]] = [
        ("desenvolvimento", {"status": "ok", "persistencia": "supabase", "banco_conectado": True},
         {"status": "degradado", "persistencia": "supabase", "banco_conectado": False}),
        ("producao", {"status": "ok"}, {"status": "degradado"}),
    ]
    for ambiente, esperado_ok, esperado_degradado in casos:
        s = Settings(
            ambiente=ambiente,
            jwt_secret="x" * 40,
            cors_origins=["https://unifap.br"],
            permitir_senha_demo=False,
            upload_dir=tmp_path / f"u-{ambiente}",
            supabase_url="https://exemplo.supabase.co",
            supabase_secret_key="sb_secret_test",
        )
        app_sup = criar_app(s)
        try:
            async with AsyncClient(transport=ASGITransport(app=app_sup), base_url="http://test") as c:
                estado_banco["ok"] = True
                r_ok = await c.get("/health")
                assert r_ok.status_code == 200 and r_ok.json() == esperado_ok

                estado_banco["ok"] = False
                r_err = await c.get("/health")
                assert r_err.status_code == 503 and r_err.json() == esperado_degradado
        finally:
            if app_sup.state.supabase_client is not None:
                app_sup.state.supabase_client.close()


async def test_frontend_e_bridge_servidos(client: AsyncClient) -> None:
    r_index = await client.get("/")
    assert r_index.status_code == 200
    assert "<title>SIGAC — UNIFAP</title>" in r_index.text
    assert "/bridge.js" in r_index.text

    r_bridge = await client.get("/bridge.js")
    assert r_bridge.status_code == 200
    assert "REENCAMINHADO" in r_bridge.text
    assert "titulo:" not in r_bridge.text
    assert "carregarDetalheChamado" in r_bridge.text
    assert "montarChamadoResumo" in r_bridge.text
    assert "Promise.all([" in r_bridge.text
    # A listagem inicial não deve fazer loop em lotes buscando /chamados/{id} e /historico
    corpo_sync = r_bridge.text.split("async function carregarChamadosDoBackend()", 1)[1].split(
        "async function autenticarSessao", 1
    )[0]
    assert "/historico" not in corpo_sync

    r_info = await client.get("/api/v1/info")
    assert r_info.status_code == 200
    assert "SIGAC" in r_info.json()["servico"]


async def test_listagem_chamados_devolve_campos_do_painel(
    client: AsyncClient, tokens: dict[str, dict[str, str]]
) -> None:
    criado = await client.post("/api/v1/chamados", json={
        **CHAMADO_VALIDO,
        "descricao": "Tomadas da bancada principal sem energia elétrica desde cedo",
        "impacta_aulas": True,
    }, headers=tokens["solicitante"])
    assert criado.status_code == 201
    proto = criado.json()["protocolo"]

    r = await client.get("/api/v1/chamados?limite=100", headers=tokens["gestor"])
    assert r.status_code == 200
    itens = r.json()
    item = next(x for x in itens if x["protocolo"] == proto)
    assert item["titulo"]
    assert item["descricao"].startswith("Tomadas da bancada")
    assert item["status"] == "ABERTO"
    assert item["prioridade"] == "ALTA"
    assert item["bloco"]
    assert item["local_nome"]
    assert item["criado_em"]
    assert item["qtd_evidencias"] == 0
    assert item["solicitante_id"]


