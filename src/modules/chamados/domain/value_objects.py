import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

PADRAO_PROTOCOLO = re.compile(r"^\d{4}-\d{6}$")
"""Formato oficial do banco: AAAA-NNNNNN (ano + sequência de 6 dígitos)."""


@dataclass(frozen=True, slots=True)
class Protocolo:
    valor: str

    def __post_init__(self) -> None:
        if not PADRAO_PROTOCOLO.fullmatch(self.valor):
            raise ValueError(f"Protocolo inválido: {self.valor!r}")

    def __str__(self) -> str:
        return self.valor


def agora_utc() -> datetime:
    return datetime.now(UTC)


class GeradorProtocoloUnifap:
    """Gera protocolos AAAA-NNNNNN com sequência reiniciada a cada ano (thread-safe).

    Cópia em memória da regra do banco: no modo Supabase o protocolo oficial é o
    gerado pelo trigger BEFORE INSERT e devolvido pelo INSERT.
    """

    def __init__(self, relogio: Callable[[], datetime] = agora_utc) -> None:
        self._relogio = relogio
        self._sequencias: dict[str, int] = {}
        self._lock = threading.Lock()

    def gerar(self) -> Protocolo:
        ano = self._relogio().strftime("%Y")
        with self._lock:
            seq = self._sequencias.get(ano, 0) + 1
            if seq > 999_999:
                raise OverflowError("Sequência anual de protocolos esgotada.")
            self._sequencias[ano] = seq
        return Protocolo(f"{ano}-{seq:06d}")
