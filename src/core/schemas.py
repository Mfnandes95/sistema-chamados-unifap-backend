"""Modelos base compartilhados de entrada HTTP com endurecimento contra NUL bytes."""

from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator


def contem_byte_nulo(valor: Any) -> bool:
    """Detecta bytes NUL em strings ou coleções aninhadas antes do processamento."""
    if isinstance(valor, str):
        return "\x00" in valor
    if isinstance(valor, dict):
        return any(
            (isinstance(k, str) and "\x00" in k) or contem_byte_nulo(v)
            for k, v in valor.items()
        )
    if isinstance(valor, list | tuple):
        return any(contem_byte_nulo(item) for item in valor)
    return False


class EntradaBase(BaseModel):
    """Base estrita para DTOs de entrada (extra='forbid', strip e rejeição de NUL)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="before")
    @classmethod
    def _rejeitar_byte_nulo(cls, data: Any) -> Any:
        if contem_byte_nulo(data):
            raise ValueError("Caractere nulo não permitido na entrada.")
        return data
