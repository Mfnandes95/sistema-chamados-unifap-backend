from datetime import UTC, datetime

import pytest

from src.core.exceptions import TransicaoInvalida, ValidacaoDominio
from src.modules.catalogo_locais.schemas import TipoLocal
from src.modules.catalogo_locais.service import InMemoryCatalogoAdapter
from src.modules.chamados.domain.avaliador_prioridade import (
    AvaliadorDePrioridade,
    CriteriosPrioridade,
)
from src.modules.chamados.domain.entities import Prioridade, StatusChamado
from src.modules.chamados.domain.state_machine import MaquinaEstadosChamado
from src.modules.chamados.domain.value_objects import GeradorProtocoloUnifap, Protocolo
from src.modules.evidencias.storage_service import assinatura_confere, validar_metadados
from src.core.exceptions import ArquivoInvalido


def test_protocolo_formato_e_sequencia_anual() -> None:
    datas = iter([datetime(2026, 11, 1, tzinfo=UTC)] * 2 + [datetime(2027, 1, 1, tzinfo=UTC)])
    g = GeradorProtocoloUnifap(lambda: next(datas))
    assert g.gerar().valor == "2026-000001"
    assert g.gerar().valor == "2026-000002"
    assert g.gerar().valor == "2027-000001"


@pytest.mark.parametrize("valor", ["UNIFAP-202611-000001", "2026-1", "26-000001", "2026-0000001"])
def test_protocolo_invalido(valor: str) -> None:
    with pytest.raises(ValueError):
        Protocolo(valor)


@pytest.mark.parametrize(("atual", "novo", "ok"), [
    (StatusChamado.ABERTO, StatusChamado.ATRIBUIDO, True),
    (StatusChamado.ABERTO, StatusChamado.RESOLVIDO, False),
    (StatusChamado.ATRIBUIDO, StatusChamado.REENCAMINHADO, True),
    (StatusChamado.ATRIBUIDO, StatusChamado.ABERTO, False),
    (StatusChamado.REENCAMINHADO, StatusChamado.ATRIBUIDO, True),
    (StatusChamado.EM_ATENDIMENTO, StatusChamado.RESOLVIDO, True),
    (StatusChamado.RESOLVIDO, StatusChamado.REABERTO, True),
    (StatusChamado.FECHADO, StatusChamado.REABERTO, False),
    (StatusChamado.CANCELADO, StatusChamado.ABERTO, False),
])
def test_maquina_estados(atual: StatusChamado, novo: StatusChamado, ok: bool) -> None:
    assert MaquinaEstadosChamado.pode_transitar(atual, novo) is ok
    if not ok:
        with pytest.raises(TransicaoInvalida):
            MaquinaEstadosChamado.validar(atual, novo)


@pytest.mark.parametrize(("impede_letiva", "esperado"), [
    (False, Prioridade.MEDIA),
    (True, Prioridade.ALTA),
])
def test_avaliador_prioridade(impede_letiva: bool, esperado: Prioridade) -> None:
    assert AvaliadorDePrioridade().avaliar(
        CriteriosPrioridade(impede_atividade_letiva=impede_letiva)) is esperado


def test_catalogo_rd01() -> None:
    cat = InMemoryCatalogoAdapter()
    assert cat.validar_local("BL1-T-S101").tipo is TipoLocal.SALA
    with pytest.raises(ValidacaoDominio):
        cat.validar_local("INEXISTENTE")
    with pytest.raises(ValidacaoDominio):
        cat.validar_categoria("ELETRICA", "PROJETOR")


def test_validacao_mime() -> None:
    assert validar_metadados("foto.PNG", "image/png") == ".png"
    with pytest.raises(ArquivoInvalido):
        validar_metadados("script.exe", "application/octet-stream")
    with pytest.raises(ArquivoInvalido):
        validar_metadados("foto.png", "image/jpeg")
    assert assinatura_confere("video/mp4", b"\x00\x00\x00\x18ftypmp42")
    assert not assinatura_confere("image/png", b"GIF89a")
