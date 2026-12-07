"""D06 / RN01 (CRC 2): AvaliadorDePrioridade.

Regra oficial (RF10) — vive no trigger BEFORE INSERT do banco:
    impede atividade letiva -> ALTA; caso contrário -> MEDIA.
Depois da abertura, só o gestor ajusta a prioridade (inclusive para BAIXA ou para
CRITICA, que é extra e só existe por atribuição manual — decisões D1/D1a).

Esta classe é uma CÓPIA da regra do banco, usada no modo em memória (testes/demo
offline). No modo Supabase o valor gravado pelo trigger prevalece: o repositório
relê a prioridade devolvida pelo INSERT. Mudar a regra exige alterar o trigger e,
para manter os testes em memória coerentes, esta classe.
"""

from dataclasses import dataclass

from src.modules.chamados.domain.entities import Prioridade


@dataclass(frozen=True, slots=True)
class CriteriosPrioridade:
    impede_atividade_letiva: bool


class AvaliadorDePrioridade:
    def avaliar(self, criterios: CriteriosPrioridade) -> Prioridade:
        return Prioridade.ALTA if criterios.impede_atividade_letiva else Prioridade.MEDIA
