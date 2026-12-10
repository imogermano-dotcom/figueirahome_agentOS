"""A conversa como nota na lead do eGO (pedido #17, fase 3): eventos, texto, escrita, repetição e falhas. Sem rede."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import leads_para_ego as lpe  # noqa: E402
from app import notas_para_ego as np_  # noqa: E402
from app.config import settings  # noqa: E402
from app.integrations import ego_api  # noqa: E402

AGORA = datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc)


def H(horas):
    return (AGORA - timedelta(hours=horas)).isoformat()


def _linha(**kw):
    base = {"id": "c1", "meta_lead_id": "m1", "telefone": "912345678", "meta_created_at": H(5), "ego_lead_em": H(5), "ego_lead_id": 555}
    return base | kw


class _Q:
    def __init__(self, bd, tabela):
        self.bd, self.tabela, self._ins = bd, tabela, None

    @property
    def not_(self): return self
    def select(self, *a): return self
    def is_(self, *a): return self
    def contains(self, *a): return self
    def gte(self, *a): return self
    def eq(self, *a): return self
    def in_(self, *a): return self
    def order(self, *a, **k): return self
    def limit(self, *a): return self

    def insert(self, linha):
        self._ins = linha
        return self

    def execute(self):
        if self._ins is not None:
            if self.bd.falha_registo:
                raise RuntimeError("registo em baixo")
            self.bd.logs.append(self._ins)
            return type("R", (), {"data": [self._ins]})()
        dados = self.bd.contactos if self.tabela == "contactos" else self.bd.logs
        return type("R", (), {"data": dados})()


class _BD:
    def __init__(self, contactos, logs=()):
        self.contactos, self.logs, self.falha_registo = list(contactos), list(logs), False

    def table(self, nome): return _Q(self, nome)


def _preparar(monkeypatch, bd, *, ligado=True, escrever=None, conversa=None):
    monkeypatch.setattr(np_, "get_supabase", lambda: bd)
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "2026-11-01T00:00:00+00:00")
    monkeypatch.setattr(settings, "lead_notas_ego", "2026-11-01T00:00:00+00:00" if ligado else "")
    escritas = []

    def _escrever(lead_id, texto):
        escritas.append((lead_id, texto))
        return {"objeto": "obs", "nota_id": None}

    monkeypatch.setattr(ego_api, "escrever_na_lead", escrever or _escrever)
    atividade, mensagens = conversa if conversa is not None else (AGORA - timedelta(hours=1), [
        {"role": "assistant", "content": "Qual o orçamento?"}, {"role": "user", "content": "Cerca de 200 mil"}])
    monkeypatch.setattr(lpe, "_conversa_do", lambda *a, **k: (atividade, []))
    monkeypatch.setattr(lpe, "_mensagens_do", lambda *a, **k: mensagens)
    return escritas


# ── eventos ─────────────────────────────────────────────────────────────────────────────────────────────────────


def test_sem_nada_que_dizer_nao_ha_eventos():
    assert np_.eventos_da_linha(_linha(), None, AGORA) == []


def test_eventos_por_ordem():
    l = _linha(respondeu_em=H(4), interesse_real_em=H(3), nao_contactar_em=H(1))
    assert np_.eventos_da_linha(l, None, AGORA) == ["respondeu", "interesse_real", "recusa"]


def test_campo_de_entrada_anterior_nao_conta():
    """Reentrada: um campo anterior à entrada atual é da entrada anterior."""
    l = _linha(respondeu_em=H(50), interesse_real_em=H(50), follow_up_em=H(50))
    assert np_.eventos_da_linha(l, AGORA - timedelta(hours=60), AGORA) == []


def test_lembrete_sem_resposta_so_depois_de_2h_e_sem_atividade_depois_dele():
    l = _linha(respondeu_em=H(4), follow_up_em=H(3))
    parada = AGORA - timedelta(hours=3)  # a última atividade é o próprio lembrete
    assert "sem_resposta_lembrete" in np_.eventos_da_linha(l, parada, AGORA)
    assert "sem_resposta_lembrete" not in np_.eventos_da_linha(l, AGORA - timedelta(hours=1), AGORA), "a pessoa escreveu depois"
    assert "sem_resposta_lembrete" not in np_.eventos_da_linha(_linha(follow_up_em=H(1)), None, AGORA), "ainda não passaram 2 h"


def test_quem_recusou_nao_leva_a_nota_do_lembrete():
    l = _linha(follow_up_em=H(4), nao_contactar_em=H(3))
    assert np_.eventos_da_linha(l, AGORA - timedelta(hours=4), AGORA) == ["recusa"]


# ── texto ───────────────────────────────────────────────────────────────────────────────────────────────────────


def test_textos_levam_a_hora_de_lisboa_e_so_o_que_se_apurou():
    msgs = [{"role": "user", "content": "Gostaria de ver a casa"}, {"role": "assistant", "content": "Qual o orçamento?"},
            {"role": "user", "content": "200 mil"}]
    t = np_.texto_da_nota("respondeu", _linha(), msgs, AGORA)
    assert t.startswith("[Matilde 28/11 15:00] ") and "Pediu: Gostaria de ver a casa" in t and "200 mil" in t
    i = np_.texto_da_nota("interesse_real", _linha(interesse_real_motivo="pediu visita", interesse_real_resumo="quer  visita\nsábado"), [], AGORA)
    assert i.endswith("Interesse real (pediu visita). Resumo: quer visita sábado")
    recusa = np_.texto_da_nota("recusa", _linha(), [], AGORA)
    assert "descarta" in recusa and "nada foi apagado" in recusa
    assert "Ainda está interessado" in np_.texto_da_nota("sem_resposta_lembrete", _linha(), [], AGORA)
    assert len(np_.texto_da_nota("respondeu", _linha(), [{"role": "user", "content": "x" * 5000}], AGORA)) <= np_._MAX_NOTA + 60


# ── a volta ─────────────────────────────────────────────────────────────────────────────────────────────────────


def test_ligado_escreve_cada_evento_na_ordem_e_regista(monkeypatch):
    bd = _BD([_linha(respondeu_em=H(4), interesse_real_em=H(3), interesse_real_motivo="visita")])
    escritas = _preparar(monkeypatch, bd)
    r = np_.notas_para_ego(AGORA)
    assert (r["pendentes"], r["escritas"], r["erros"]) == (2, 2, 0)
    assert [e[0] for e in escritas] == [555, 555] and "respondeu" in escritas[0][1] and "Interesse real" in escritas[1][1]
    assert [(x["resumo"]["evento"], x["resumo"]["lead_id"], x["resumo"]["onde"]) for x in bd.logs] == [("respondeu", 555, "obs"), ("interesse_real", 555, "obs")]
    assert all(x["tipo"] == "ego_nota" and x["resumo"]["meta_lead_id"] == "m1" for x in bd.logs)


def test_o_que_ja_foi_escrito_nao_se_repete(monkeypatch):
    bd = _BD([_linha(respondeu_em=H(4))], logs=[{"tipo": "ego_nota", "resumo": {"meta_lead_id": "m1", "evento": "respondeu"}}])
    escritas = _preparar(monkeypatch, bd)
    assert np_.notas_para_ego(AGORA)["pendentes"] == 0 and escritas == []


def test_desligado_so_conta_sem_escrever_nem_registar(monkeypatch):
    bd = _BD([_linha(respondeu_em=H(4))])
    escritas = _preparar(monkeypatch, bd, ligado=False)
    r = np_.notas_para_ego(AGORA)
    assert (r["ligado"], r["pendentes"], r["escritas"]) == (False, 1, 0) and escritas == [] and bd.logs == []


def test_sem_data_de_ativacao_nao_faz_nada(monkeypatch):
    bd = _BD([_linha(respondeu_em=H(4))])
    escritas = _preparar(monkeypatch, bd)
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "")
    assert np_.notas_para_ego(AGORA)["pendentes"] == 0 and escritas == []


def test_falha_do_eGO_nao_regista_e_os_eventos_seguintes_esperam(monkeypatch):
    bd = _BD([_linha(respondeu_em=H(4), interesse_real_em=H(3))])

    def _rebenta(lead_id, texto):
        raise ego_api.EgoApiErro("HTTP 500")

    _preparar(monkeypatch, bd, escrever=_rebenta)
    r = np_.notas_para_ego(AGORA)
    assert (r["escritas"], r["erros"]) == (0, 1) and bd.logs == []


def test_falha_do_registo_nao_deixa_a_volta_cair(monkeypatch):
    bd = _BD([_linha(respondeu_em=H(4))])
    escritas = _preparar(monkeypatch, bd)
    bd.falha_registo = True
    r = np_.notas_para_ego(AGORA)
    assert (r["escritas"], r["erros"]) == (1, 0) and len(escritas) == 1


def test_limite_por_volta(monkeypatch):
    bd = _BD([_linha(id=f"c{i}", meta_lead_id=f"m{i}", ego_lead_id=100 + i, respondeu_em=H(4)) for i in range(np_.LIMITE_POR_VOLTA + 5)])
    escritas = _preparar(monkeypatch, bd)
    r = np_.notas_para_ego(AGORA)
    assert r["escritas"] == np_.LIMITE_POR_VOLTA == len(escritas) and r["pendentes"] == np_.LIMITE_POR_VOLTA + 5


def test_lead_de_outra_entrada_nao_leva_notas(monkeypatch):
    """`ego_lead_em` anterior à entrada atual: a lead no eGO é da entrada anterior."""
    bd = _BD([_linha(ego_lead_em=H(80), respondeu_em=H(4))])
    escritas = _preparar(monkeypatch, bd)
    assert np_.notas_para_ego(AGORA)["pendentes"] == 0 and escritas == []


def test_hora_da_nota_e_a_do_evento_nao_a_da_escrita():
    l = _linha(respondeu_em=H(4), interesse_real_em=H(3), nao_contactar_em=H(1), follow_up_em=H(6))
    assert np_.quando_do_evento("respondeu", l, AGORA) == AGORA - timedelta(hours=4)
    assert np_.quando_do_evento("sem_resposta_lembrete", l, AGORA) == AGORA - timedelta(hours=4), "lembrete + 2 h"
    t = np_.texto_da_nota("interesse_real", l, [], AGORA)
    assert t.startswith("[Matilde 28/11 12:00] "), "15:00 UTC - 3 h = 12:00 em Lisboa (inverno)"


def test_resposta_sem_conteudo_nao_gera_nota():
    """Só a mensagem pré-preenchida da Meta (incl. a variante «seu formulário»): não há o que dizer à consultora."""
    msgs = [{"role": "user", "content": "Olá! Preenchi seu formulário e gostaria de saber mais sobre sua empresa. Email: x@example.com"}]
    assert np_.texto_da_nota("respondeu", _linha(), msgs, AGORA) is None


def test_resumo_que_e_o_texto_do_botao_da_meta_fica_de_fora_da_nota():
    l = _linha(interesse_real_motivo="pedido de informação", interesse_real_resumo="Olá! Preenchi o teu formulário e gostaria de saber mais. Email: x@example.com Full name: Nome Teste")
    t = np_.texto_da_nota("interesse_real", l, [], AGORA)
    assert "Interesse real (pedido de informação)." in t and "Resumo" not in t and "example.com" not in t


def test_evento_sem_texto_nao_conta_como_pendente(monkeypatch):
    bd = _BD([_linha(respondeu_em=H(4))])
    escritas = _preparar(monkeypatch, bd, conversa=(AGORA - timedelta(hours=1), [{"role": "user", "content": "Olá! Preenchi seu formulário e gostaria"}]))
    r = np_.notas_para_ego(AGORA)
    assert r["pendentes"] == 0 and escritas == []


def test_so_as_entradas_desde_a_data_da_flag(monkeypatch):
    """A flag é uma data: o corte chega ao filtro do servidor e uma data inválida deixa tudo desligado."""
    pedidos = []

    class _QQ(_Q):
        def gte(self, col, val):
            pedidos.append((col, val))
            return self

    class _BDQ(_BD):
        def table(self, nome): return _QQ(self, nome)

    bd = _BDQ([_linha(respondeu_em=H(4))])
    _preparar(monkeypatch, bd)
    monkeypatch.setattr(settings, "lead_notas_ego", "2026-11-27T00:00:00+00:00")
    np_.notas_para_ego(AGORA)
    assert ("meta_created_at", "2026-11-27T00:00:00+00:00") in pedidos, "o corte vence a data de ativação (2026-11-01)"
    monkeypatch.setattr(settings, "lead_notas_ego", "1")
    assert np_.notas_para_ego(AGORA)["ligado"] is False


# ── a pessoa que já tinha oportunidade ativa deste imóvel: nota na oportunidade, nunca lead nova ───────────────────────────────


def _ops(monkeypatch, *, ref="VEN_1", api=({"id": 777, "name": "VEN_1"},), mesmo=True):
    monkeypatch.setattr(lpe, "_oportunidades_ativas", lambda tel, email=None: [{"oportunidade_ref": ref, "imovel_ref": "FH0001" if mesmo else "FH9999"}] if ref else [])
    monkeypatch.setattr(ego_api, "oportunidades_ativas", lambda: list(api))


def test_id_da_oportunidade_pela_ref_e_pelo_nome_da_api(monkeypatch):
    _ops(monkeypatch)
    assert np_.id_da_oportunidade(_linha(imovel_ref="FH0001")) == 777
    _ops(monkeypatch, api=({"id": 5, "name": "VEN_OUTRA"},))
    assert np_.id_da_oportunidade(_linha(imovel_ref="FH0001")) is None, "a ref não está na API"
    _ops(monkeypatch, ref=None)
    assert np_.id_da_oportunidade(_linha(imovel_ref="FH0001")) is None
    _ops(monkeypatch, mesmo=False)
    assert np_.id_da_oportunidade(_linha(imovel_ref="FH0001")) is None, "oportunidade de outro imóvel não conta"


def test_nota_de_reentrada_escreve_na_oportunidade_com_objeto_3(monkeypatch):
    _ops(monkeypatch)
    monkeypatch.setattr(settings, "lead_notas_ego", "2026-11-01T00:00:00+00:00")
    chamadas = []
    monkeypatch.setattr(ego_api, "inserir_nota", lambda i, t, objeto=None: chamadas.append((i, t, objeto)) or {"objeto": 3, "nota_id": 9})
    r = np_.nota_de_reentrada(_linha(imovel_ref="FH0001", ad_name="Anúncio X"), AGORA)
    assert r == {"objeto": 3, "nota_id": 9}
    (i, t, objeto), = chamadas
    assert (i, objeto) == (777, 3) and t.startswith("[Matilde 28/11 15:00] Voltou a pedir informação pelo anúncio Anúncio X") and "WhatsApp" in t
    np_.nota_de_reentrada(_linha(imovel_ref="FH0001"), AGORA, recusou=True)
    assert "recusou o WhatsApp" in chamadas[-1][1]


def test_nota_de_reentrada_desligada_ou_anterior_ao_corte_ou_sem_oportunidade_nao_escreve(monkeypatch):
    _ops(monkeypatch)
    monkeypatch.setattr(ego_api, "inserir_nota", lambda *a, **k: pytest.fail("não devia escrever"))
    monkeypatch.setattr(settings, "lead_notas_ego", "")
    assert np_.nota_de_reentrada(_linha(imovel_ref="FH0001"), AGORA) is None
    monkeypatch.setattr(settings, "lead_notas_ego", "2026-11-28T00:00:00+00:00")
    assert np_.nota_de_reentrada(_linha(imovel_ref="FH0001", meta_created_at=H(48)), AGORA) is None, "entrada anterior ao corte"
    _ops(monkeypatch, ref=None)
    monkeypatch.setattr(settings, "lead_notas_ego", "2026-11-01T00:00:00+00:00")
    assert np_.nota_de_reentrada(_linha(imovel_ref="FH0001"), AGORA) is None


def test_nota_de_reentrada_nunca_levanta(monkeypatch):
    _ops(monkeypatch)
    monkeypatch.setattr(settings, "lead_notas_ego", "2026-11-01T00:00:00+00:00")

    def _rebenta(*a, **k):
        raise ego_api.EgoApiErro("HTTP 500")

    monkeypatch.setattr(ego_api, "inserir_nota", _rebenta)
    assert np_.nota_de_reentrada(_linha(imovel_ref="FH0001"), AGORA) is None


def test_conversa_sem_lead_nossa_vai_como_nota_na_oportunidade(monkeypatch):
    """Sem `ego_lead_id` (a lead não se criou porque já havia oportunidade): as respostas seguintes vão para a oportunidade."""
    bd = _BD([_linha(ego_lead_id=None, imovel_ref="FH0001", respondeu_em=H(4))])
    escritas = _preparar(monkeypatch, bd)
    _ops(monkeypatch)
    notas_op = []
    monkeypatch.setattr(ego_api, "inserir_nota", lambda i, t, objeto=None: notas_op.append((i, objeto, t)) or {"objeto": 3, "nota_id": 42})
    r = np_.notas_para_ego(AGORA)
    assert (r["pendentes"], r["escritas"], r["erros"]) == (1, 1, 0) and escritas == []
    (i, objeto, t), = notas_op
    assert (i, objeto) == (777, 3) and "respondeu à Matilde" in t
    (x,) = bd.logs
    assert x["resumo"]["lead_id"] == 777 and x["resumo"]["onde"] == 3


def test_sem_lead_nossa_e_sem_oportunidade_nao_ha_onde_escrever(monkeypatch):
    bd = _BD([_linha(ego_lead_id=None, imovel_ref="FH0001", respondeu_em=H(4))])
    escritas = _preparar(monkeypatch, bd)
    _ops(monkeypatch, ref=None)
    r = np_.notas_para_ego(AGORA)
    assert r["pendentes"] == 0 and escritas == [] and bd.logs == []


def test_processar_leva_a_contagem_das_notas(monkeypatch):
    monkeypatch.setattr(settings, "lead_compra_ego_desde", "2026-11-01T00:00:00+00:00")
    monkeypatch.setattr(lpe, "preencher_responsavel_meta", lambda: {})
    monkeypatch.setattr(lpe, "tratar_respondeu_depois", lambda agora: {"avisadas": 0, "criadas": 0, "erros": 0})
    monkeypatch.setattr(lpe, "_candidatas", lambda agora: [])
    monkeypatch.setattr(np_, "notas_para_ego", lambda agora=None: {"ligado": True, "pendentes": 2, "escritas": 2, "erros": 0})
    assert lpe.processar(AGORA)["notas"]["escritas"] == 2
    monkeypatch.setattr(np_, "notas_para_ego", lambda agora=None: {"ligado": True, "pendentes": 0, "escritas": 0, "erros": 0})
    assert "notas" not in lpe.processar(AGORA)


# ── conversa assente e notas de atualização (10/12, C16) ─────────────────────────────────────────────────────────────────────


def M(papel, texto, horas):
    return {"role": papel, "content": texto, "timestamp": H(horas)}


_C16 = [M("assistant", "Olá! É este o imóvel que procura?", 4.0), M("user", "Onde fica esta casa?", 3.9),
        M("assistant", "Fica em Quiaios. Qual o orçamento?", 3.8), M("user", "Tenho de falar com o meu marido", 3.7)]
_DEPOIS = [M("assistant", "Quer que a consultora a contacte?", 2.0), M("user", "A nossa casa está à venda noutra imobiliária", 1.9),
           M("assistant", "E tem tido movimento?", 1.8), M("user", "Não tem tido movimento", 1.7)]


def test_resposta_so_se_escreve_com_a_conversa_assente():
    l = _linha(respondeu_em=H(4))
    assert "respondeu" not in np_.eventos_da_linha(l, AGORA - timedelta(minutes=10), AGORA), "ainda a conversar"
    assert "respondeu" in np_.eventos_da_linha(l, AGORA - timedelta(minutes=31), AGORA)


def test_resposta_regista_ate_onde_escreveu(monkeypatch):
    bd = _BD([_linha(respondeu_em=H(4))])
    escritas = _preparar(monkeypatch, bd, conversa=(AGORA - timedelta(hours=3.7), _C16))
    np_.notas_para_ego(AGORA)
    assert len(escritas) == 1 and bd.logs[0]["resumo"]["ate"] == H(3.7)


def test_o_que_disse_depois_vai_numa_atualizacao(monkeypatch):
    log = {"tipo": "ego_nota", "resumo": {"meta_lead_id": "m1", "evento": "respondeu", "ate": H(3.7)}}
    bd = _BD([_linha(respondeu_em=H(4))], logs=[log])
    escritas = _preparar(monkeypatch, bd, conversa=(AGORA - timedelta(hours=1.7), _C16 + _DEPOIS))
    r = np_.notas_para_ego(AGORA)
    assert (r["escritas"], r["erros"]) == (1, 0)
    (lead, texto), = escritas
    assert lead == 555 and texto.startswith("[Matilde 28/11 13:06] Atualização: a pessoa voltou a escrever.")
    assert "Pediu" not in texto and "Onde fica" not in texto, "o que já foi escrito não se repete"
    assert "Quer que a consultora a contacte? → A nossa casa está à venda" in texto and "Não tem tido movimento" in texto
    assert bd.logs[-1]["resumo"]["evento"] == "atualizacao" and bd.logs[-1]["resumo"]["ate"] == H(1.7)
    # a volta seguinte já não repete
    escritas.clear()
    np_.notas_para_ego(AGORA)
    assert escritas == []


def test_atualizacao_espera_que_a_conversa_assente(monkeypatch):
    log = {"tipo": "ego_nota", "resumo": {"meta_lead_id": "m1", "evento": "respondeu", "ate": H(3.7)}}
    bd = _BD([_linha(respondeu_em=H(4))], logs=[log])
    escritas = _preparar(monkeypatch, bd, conversa=(AGORA - timedelta(minutes=5), _C16 + _DEPOIS))
    np_.notas_para_ego(AGORA)
    assert escritas == []


def test_registo_antigo_sem_ate_nao_leva_atualizacoes(monkeypatch):
    """Conversas de antes de 10/12 já trabalhadas pelas consultoras: não se reescrevem."""
    bd = _BD([_linha(respondeu_em=H(4))], logs=[{"tipo": "ego_nota", "resumo": {"meta_lead_id": "m1", "evento": "respondeu"}}])
    escritas = _preparar(monkeypatch, bd, conversa=(AGORA - timedelta(hours=1.7), _C16 + _DEPOIS))
    np_.notas_para_ego(AGORA)
    assert escritas == []


def test_so_cortesias_depois_nao_geram_atualizacao():
    msgs = _C16 + [M("assistant", "Mais alguma coisa?", 2.0), M("user", "Obrigada", 1.9)]
    assert np_.texto_da_atualizacao(msgs, AGORA - timedelta(hours=3.7)) is None
    assert np_.texto_da_atualizacao(_C16, AGORA - timedelta(hours=3.7)) is None, "nada depois"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
