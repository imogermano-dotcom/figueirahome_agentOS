"""Regra dos 90 dias (pedido #30): os 7 casos do Miguel e os limites. Consultores inventados («a», «b», «c»)."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.regra_90_dias import Interacao, Tarefa, historico_partilhado  # noqa: E402

AGORA = datetime(2026, 11, 29, 12, 0)
dias = lambda n: timedelta(days=n)  # noqa: E731


def _r(interacoes, tarefas=(), b="b"):
    return historico_partilhado(b, list(interacoes), list(tarefas), AGORA)


# ── os 7 casos de «Como verificar» do #30 ────────────────────────────────────────────────────────────────────────────

def test_1_a_falou_ha_30_dias_b_so_ve_o_aviso():
    r = _r([Interacao("a", AGORA - dias(30))])
    assert r.partilhado is False and r.protegido_por == ("a",)


def test_2_a_falou_ha_100_dias_sem_tarefa_b_ve_tudo():
    assert _r([Interacao("a", AGORA - dias(100))]).partilhado is True


def test_3_a_falou_ha_30_dias_com_tarefa_vencida_ha_3_dias_so_aviso():
    assert _r([Interacao("a", AGORA - dias(30))], [Tarefa("a", AGORA - dias(3))]).partilhado is False


def test_4_a_falou_ha_30_dias_com_tarefa_vencida_ha_8_dias_b_ve_tudo():
    assert _r([Interacao("a", AGORA - dias(30))], [Tarefa("a", AGORA - dias(8))]).partilhado is True


def test_5_a_falou_ha_100_dias_com_tarefa_daqui_a_8_meses_so_aviso():
    r = _r([Interacao("a", AGORA - dias(100))], [Tarefa("a", AGORA + dias(240))])
    assert r.partilhado is False and r.protegido_por == ("a",)


def test_6_cliente_que_so_falou_com_o_agente_b_ve_tudo():
    assert _r([]).partilhado is True  # as conversas do agente nunca chegam aqui (autores.e_interacao_de_consultor)


def test_7_o_responsavel_formal_nao_entra():
    """A função nem o recebe: o resultado só depende de interações e tarefas."""
    assert historico_partilhado.__code__.co_varnames[:4] == ("consultor_b", "interacoes", "tarefas", "agora")


# ── limites e combinações ────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("idade,esperado", [(90, False), (91, True)])
def test_limite_dos_90_dias(idade, esperado):
    assert _r([Interacao("a", AGORA - dias(idade))]).partilhado is esperado


@pytest.mark.parametrize("atraso,esperado", [(7, False), (8, True)])
def test_limite_dos_7_dias_de_atraso(atraso, esperado):
    assert _r([Interacao("a", AGORA - dias(30))], [Tarefa("a", AGORA - dias(atraso))]).partilhado is esperado


def test_margem_de_7_dias_depois_da_data_agendada():
    """Passaram os 90 dias, a tarefa pedida pelo cliente venceu há 5 dias: ainda protege; há 8 dias: já não."""
    assert _r([Interacao("a", AGORA - dias(120))], [Tarefa("a", AGORA - dias(5))]).partilhado is False
    assert _r([Interacao("a", AGORA - dias(120))], [Tarefa("a", AGORA - dias(8))]).partilhado is True


def test_o_proprio_consultor_nunca_se_protege_a_si_mesmo():
    assert _r([Interacao("b", AGORA - dias(2))]).partilhado is True


def test_dois_consultores_basta_um_proteger():
    r = _r([Interacao("a", AGORA - dias(200)), Interacao("c", AGORA - dias(10))])
    assert r.partilhado is False and r.protegido_por == ("c",)


def test_dois_consultores_nenhum_protege():
    assert _r([Interacao("a", AGORA - dias(200)), Interacao("c", AGORA - dias(120))]).partilhado is True


def test_conta_a_ultima_interacao_de_cada_consultor():
    assert _r([Interacao("a", AGORA - dias(300)), Interacao("a", AGORA - dias(5))]).partilhado is False


def test_tarefa_concluida_nao_protege_nem_liberta():
    assert _r([Interacao("a", AGORA - dias(100))], [Tarefa("a", AGORA + dias(30), pendente=False)]).partilhado is True
    assert _r([Interacao("a", AGORA - dias(30))], [Tarefa("a", AGORA - dias(20), pendente=False)]).partilhado is False


def test_tarefa_de_outro_consultor_nao_conta_para_a():
    assert _r([Interacao("a", AGORA - dias(100))], [Tarefa("c", AGORA + dias(30))]).partilhado is True


def test_tarefa_sem_data_nao_conta():
    assert _r([Interacao("a", AGORA - dias(100))], [Tarefa("a", None)]).partilhado is True
    assert _r([Interacao("a", AGORA - dias(30))], [Tarefa("a", None)]).partilhado is False


def test_tarefa_sem_interacao_do_consultor_nao_basta():
    """A não falou com o cliente: uma tarefa dele não o torna «acompanhante»."""
    assert _r([], [Tarefa("a", AGORA + dias(30))]).partilhado is True


def test_atraso_com_outra_tarefa_agendada_continua_protegido():
    """Combinação que o Miguel não definiu: uma vencida há 20 dias e outra daqui a 1 mês. Protege (a confirmar com ele)."""
    r = _r([Interacao("a", AGORA - dias(30))], [Tarefa("a", AGORA - dias(20)), Tarefa("a", AGORA + dias(30))])
    assert r.partilhado is False


def test_sem_consultor_b_conhecido_protege_quem_falou_recentemente():
    assert _r([Interacao("a", AGORA - dias(10))], b=None).partilhado is False


def test_interacao_sem_autor_e_ignorada():
    assert _r([Interacao("", AGORA - dias(1))]).partilhado is True


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
