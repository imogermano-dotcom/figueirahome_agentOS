"""Regra dos 90 dias entre consultores (pedido #30, reunião de 16/09/2026, afinada a 04/10).

Se o consultor A falou com o cliente, o consultor B só sabe que o cliente já está a ser acompanhado, sem detalhes. O histórico
completo partilha-se quando A não protege. Função pura: recebe as interações e as tarefas já lidas e normalizadas
(`autores.autor_normalizado`) e devolve o que se pode mostrar. Não lê nem escreve em lado nenhum.

Regras, por consultor A diferente de B que tenha falado com o cliente (conta a última interação de cada um, não o responsável
formal; as conversas do agente nunca chegam aqui, `autores.e_interacao_de_consultor` tira-as):
- tarefa pendente de A vencida há MAIS de 7 dias, sem outra tarefa pendente de A dentro da margem → A liberta;
- última interação de A há 90 dias ou menos → A protege;
- mais de 90 dias, mas A tem tarefa pendente agendada (ou vencida há 7 dias ou menos) → A protege (o cliente pediu para ser
  contactado mais tarde; margem de 7 dias);
- mais de 90 dias, sem tarefa agendada → A liberta.
O histórico só se partilha se NENHUM A protege. A tarefa sem data não conta (não se sabe para quando é)."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

DIAS_DE_PROTECAO = 90
DIAS_DE_MARGEM = 7


@dataclass(frozen=True)
class Interacao:
    autor: str  # identidade de `autor_normalizado`
    quando: datetime


@dataclass(frozen=True)
class Tarefa:
    responsavel: str  # idem
    para: datetime | None  # `None`: sem data
    pendente: bool = True


@dataclass(frozen=True)
class Resultado:
    partilhado: bool
    protegido_por: tuple[str, ...] = field(default_factory=tuple)
    motivo: str = ""


def _protege(a: str, ultima: datetime, tarefas: list[Tarefa], agora: datetime) -> tuple[bool, str]:
    pendentes = [t.para for t in tarefas if t.pendente and t.responsavel == a and t.para is not None]
    na_margem = any(p >= agora - timedelta(days=DIAS_DE_MARGEM) for p in pendentes)  # futura, ou vencida há ≤ 7 dias
    if any(p < agora - timedelta(days=DIAS_DE_MARGEM) for p in pendentes) and not na_margem:
        return False, "tarefa em atraso há mais de 7 dias"
    if ultima >= agora - timedelta(days=DIAS_DE_PROTECAO):
        return True, "interação há 90 dias ou menos"
    if na_margem:
        return True, "tarefa agendada a pedido do cliente"
    return False, "mais de 90 dias sem interação"


def historico_partilhado(consultor_b: str | None, interacoes: list[Interacao], tarefas: list[Tarefa], agora: datetime) -> Resultado:
    """O consultor `consultor_b` pode ver o histórico completo do cliente? `agora` com ou sem fuso, igual ao das datas."""
    ultimas: dict[str, datetime] = {}
    for i in interacoes:
        if i.autor and i.autor != consultor_b and (i.autor not in ultimas or i.quando > ultimas[i.autor]):
            ultimas[i.autor] = i.quando
    if not ultimas:
        return Resultado(True, (), "nenhum outro consultor falou com o cliente")
    protegem = []
    for a, ultima in sorted(ultimas.items()):
        protege, _ = _protege(a, ultima, tarefas, agora)
        if protege:
            protegem.append(a)
    if protegem:
        return Resultado(False, tuple(protegem), "cliente já acompanhado por outro consultor")
    return Resultado(True, (), "nenhum outro consultor protege o cliente")
