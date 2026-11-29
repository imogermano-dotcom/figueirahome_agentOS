"""Resumo do cliente (pedido #9) com a regra dos 90 dias (#30): só leitura, a regra aplica-se antes do texto. Dados inventados."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import resumo_do_cliente as rc  # noqa: E402
from app.autores import mapa_de_autores  # noqa: E402

AGORA = datetime(2026, 11, 29, 12, 0)
MAPA = mapa_de_autores({1: "Ana Silva", 2: "Bruno Costa", 3: "Carla Dias", 9: "Utilizador Api"})
API = "Utilizador Api"


def _dia(n):
    return (AGORA - timedelta(days=n)).date().isoformat()


class _Q:
    def __init__(self, linhas):
        self.linhas, self.filtros = linhas, []

    def select(self, *_):
        return self

    def ilike(self, col, padrao):
        p = padrao.strip("%").lower()
        self.filtros.append(lambda r: p in str(r.get(col) or "").lower())
        return self

    def in_(self, col, valores):
        self.filtros.append(lambda r: r.get(col) in valores)
        return self

    def eq(self, col, valor):
        self.filtros.append(lambda r: r.get(col) == valor)
        return self

    def limit(self, _):
        return self

    def execute(self):
        return type("R", (), {"data": [r for r in self.linhas if all(f(r) for f in self.filtros)]})()


class _BD:
    """Só leitura: não tem insert, update, upsert nem delete (se o código os chamasse, rebentava)."""

    def __init__(self, **tabelas):
        self.t = tabelas

    def table(self, nome):
        return _Q(self.t.get(nome, []))


def _bd(notas=(), tarefas=(), ops=None, contactos=None):
    return _BD(
        contactos=contactos if contactos is not None else [{"id": "c1", "telefone": "912345678", "telemovel": None, "email": "p@exemplo.pt", "ego_link": "L1"}],
        oportunidades=ops if ops is not None else [{"oportunidade_ref": "VEN_1", "oportunidade_estado": "Ativa", "imovel_ref": "FH1", "responsavel": "Ana Silva",
                                                    "contacto_id": "c1", "apagada_no_ego": False, "cliente_telefone": "912345678", "cliente_email": "p@exemplo.pt"}],
        notas=list(notas), tarefas=list(tarefas))


def _nota(i, autor, dias, ref="VEN_1", cid="c1", texto="Falei com o cliente."):
    return {"id": i, "oportunidade_ref": ref, "contacto_id": cid, "nota_autor": autor, "nota_texto": texto, "nota_data_iso": _dia(dias), "nota_data_raw": None}


def _resumo(bd, **kw):
    kw.setdefault("contacto_id", "c1")
    return rc.resumo_do_cliente(sb=bd, mapa=MAPA, nome_da_api=API, agora=AGORA, consultor_b="Bruno Costa", **kw)


def test_outro_consultor_falou_ha_30_dias_so_o_aviso_e_nenhum_pormenor():
    r = _resumo(_bd([_nota(1, "Ana Silva", 30)]))
    assert r["partilhado"] is False and r["protegido_por"] == ["ana silva"] and "detalhes" not in r
    assert r["oportunidades"] == 1 and r["ativas"] == 1 and r["ligado_por"] == "contacto_id"


def test_ha_100_dias_o_historico_partilha_se_com_pormenores():
    r = _resumo(_bd([_nota(1, "Ana Silva", 100), _nota(2, "AS", 120)]))
    d = r["detalhes"]
    assert r["partilhado"] is True and d["notas"] == 2 and d["ultima_interacao"] == {"consultor": "Ana Silva", "quando": _dia(100)}
    assert d["oportunidades"] == [{"ref": "VEN_1", "estado": "Ativa", "imovel": "FH1", "consultor": "Ana Silva"}]


def test_iniciais_e_nome_completo_sao_a_mesma_pessoa_na_regra():
    r = _resumo(_bd([_nota(1, "AS", 10), _nota(2, "Ana Silva", 200)]))
    assert r["protegido_por"] == ["ana silva"]


def test_tarefa_em_atraso_ha_mais_de_7_dias_liberta_o_historico():
    t = {"id": 1, "oportunidade_ref": "VEN_1", "contacto_id": "c1", "tarefa_responsavel": "Ana Silva", "tarefa_due_iso": _dia(8), "tarefa_status": "pendente"}
    r = _resumo(_bd([_nota(1, "Ana Silva", 30)], [t]))
    assert r["partilhado"] is True and r["detalhes"]["tarefas_pendentes"] == 1


def test_tarefa_agendada_a_pedido_do_cliente_mantem_a_protecao_para_la_dos_90_dias():
    t = {"id": 1, "oportunidade_ref": "VEN_1", "contacto_id": "c1", "tarefa_responsavel": "Ana Silva", "tarefa_due_iso": _dia(-240), "tarefa_status": "pendente"}
    assert _resumo(_bd([_nota(1, "Ana Silva", 100)], [t]))["partilhado"] is False


def test_o_proprio_consultor_ve_o_que_ele_proprio_escreveu():
    assert _resumo(_bd([_nota(1, "Bruno Costa", 2)]))["partilhado"] is True


def test_conversas_do_agente_e_o_utilizador_da_api_nao_contam():
    bd = _bd([_nota(1, API, 1, texto="[Matilde 28/11 15:00] A pessoa respondeu."), _nota(2, "Ana Silva", 1, texto="[Matilde 28/11 15:00] x"),
              _nota(3, API, 1, texto="Nota do portal sem o nome do autor")])
    r = _resumo(bd)
    assert r["partilhado"] is True and r["detalhes"]["notas"] == 0 and r["detalhes"]["ultima_interacao"] is None


def test_notas_so_ligadas_pelo_contacto_id_tambem_entram():
    r = _resumo(_bd([_nota(1, "Ana Silva", 5, ref="OUTRA_REF", cid="c1")]))
    assert r["partilhado"] is False


def test_oportunidade_apagada_no_eGO_nao_conta():
    bd = _bd(ops=[{"oportunidade_ref": "VEN_1", "oportunidade_estado": "Ativa", "imovel_ref": "FH1", "responsavel": "Ana Silva", "contacto_id": "c1", "apagada_no_ego": True}])
    assert rc.resumo_do_cliente(sb=bd, mapa=MAPA, nome_da_api=API, agora=AGORA, contacto_id="c1", consultor_b="Bruno Costa")["oportunidades"] == 0


# ── o elo: só pormenores se for da mesma pessoa ─────────────────────────────────────────────────────────────────────

def test_telefone_e_email_da_mesma_pessoa_dao_pormenores():
    r = rc.resumo_do_cliente(sb=_bd([_nota(1, "Ana Silva", 100)]), mapa=MAPA, nome_da_api=API, agora=AGORA, telefone="+351 912 345 678",
                             email="P@exemplo.pt", consultor_b="Bruno Costa")
    assert r["ligado_por"] == "telefone+email" and r["partilhado"] is True and "detalhes" in r


def test_so_o_telefone_nunca_da_pormenores_pode_ser_familia_ou_agencia():
    r = rc.resumo_do_cliente(sb=_bd([_nota(1, "Ana Silva", 100)]), mapa=MAPA, nome_da_api=API, agora=AGORA, telefone="912345678", consultor_b="Bruno Costa")
    assert r["ligado_por"] == "telefone" and r["partilhado"] is False and "detalhes" not in r and "só por telefone" in r["motivo"]


def test_so_o_email_idem():
    r = rc.resumo_do_cliente(sb=_bd([_nota(1, "Ana Silva", 100)]), mapa=MAPA, nome_da_api=API, agora=AGORA, email="p@exemplo.pt", consultor_b="Bruno Costa")
    assert r["ligado_por"] == "email" and "detalhes" not in r


def test_pessoa_desconhecida_devolve_none():
    assert rc.resumo_do_cliente(sb=_bd(), mapa=MAPA, nome_da_api=API, agora=AGORA, telefone="999999999", email="x@exemplo.pt") is None


def test_a_ficha_da_propria_lead_nao_prova_que_a_pessoa_existe_no_eGO():
    """Uma lead Meta nova tem ficha em `contactos` (sem `ego_link`): sem oportunidades nem ficha do eGO, não há resumo."""
    propria = [{"id": "m1", "telefone": "912345678", "telemovel": None, "email": "p@exemplo.pt", "ego_link": None}]
    assert rc.resumo_do_cliente(sb=_bd(ops=[], contactos=propria), mapa=MAPA, nome_da_api=API, agora=AGORA, telefone="912345678", email="p@exemplo.pt") is None


def test_ficha_do_eGO_sem_oportunidades_existe_mas_a_da_propria_lead_e_ignorada():
    contactos = [{"id": "m1", "telefone": "912345678", "telemovel": None, "email": "p@exemplo.pt", "ego_link": "L9"},
                 {"id": "c1", "telefone": "912345678", "telemovel": None, "email": "p@exemplo.pt", "ego_link": "L1"}]
    kw = dict(mapa=MAPA, nome_da_api=API, agora=AGORA, telefone="912345678", email="p@exemplo.pt", consultor_b="Bruno Costa")
    r = rc.resumo_do_cliente(sb=_bd(ops=[], contactos=contactos), **kw)
    assert r["ligado_por"] == "telefone+email" and r["oportunidades"] == 0
    assert rc.resumo_do_cliente(sb=_bd(ops=[], contactos=contactos[:1]), ignorar_contacto="m1", **kw) is None


def test_telefone_curto_nao_procura_nada():
    assert rc.resumo_do_cliente(sb=_bd(), mapa=MAPA, nome_da_api=API, agora=AGORA, telefone="1234") is None


# ── o mapa vem do eGO e, se falhar, não há resumo ───────────────────────────────────────────────────────────────────

def test_sem_mapa_de_consultores_levanta_em_vez_de_contar_mal(monkeypatch):
    from app.integrations import ego_api

    def falha():
        raise RuntimeError("eGO em baixo")

    monkeypatch.setattr(ego_api, "utilizadores", falha)
    with pytest.raises(RuntimeError):
        rc.resumo_do_cliente(sb=_bd(), agora=AGORA, contacto_id="c1")


def test_mapa_do_eGO_usa_o_utilizador_da_sessao(monkeypatch):
    from app.integrations import ego_api
    monkeypatch.setattr(ego_api, "utilizadores", lambda: {1: "Ana Silva", 9: API})
    monkeypatch.setattr(ego_api, "utilizador_da_api", lambda: 9)
    mapa, nome = rc.mapa_do_eGO()
    assert nome == API and "ana silva" in mapa.nomes


@pytest.mark.parametrize("valor,esperado", [("2026-11-27", datetime(2026, 11, 27, 12)), ("2026-11-27T10:00:00+00:00", datetime(2026, 11, 27, 10)),
                                            ("", None), ("lixo", None)])
def test_datas(valor, esperado):
    assert rc._dia(valor) == esperado


# ── texto (F4): OBS curto e email, só com o que a regra deixou ver ───────────────────────────────────────────────────

def test_obs_protegido_so_o_aviso_sem_numeros_nem_nomes():
    r = _resumo(_bd([_nota(1, "Ana Silva", 30)]))
    t = rc.texto_para_obs(r)
    assert t == "Cliente já acompanhado por outro consultor: contactar o responsável antes de avançar."
    assert "Ana" not in t and "1" not in t


def test_obs_partilhado_diz_oportunidades_e_ultima_interacao():
    t = rc.texto_para_obs(_resumo(_bd([_nota(1, "Ana Silva", 100)])))
    assert t == f"Cliente já conhecido: 1 oportunidade (1 ativa), última interação {_dia(100)[8:]}/{_dia(100)[5:7]}/{_dia(100)[:4]} com Ana Silva."


def test_obs_partilhado_sem_interacao_de_consultor():
    assert rc.texto_para_obs(_resumo(_bd())) == "Cliente já conhecido: 1 oportunidade (1 ativa), sem interação de consultor registada."


def test_obs_plural():
    ops = [{"oportunidade_ref": f"VEN_{i}", "oportunidade_estado": "Ativa" if i < 2 else "Arquivada", "imovel_ref": "FH1", "responsavel": "Ana Silva",
            "contacto_id": "c1", "apagada_no_ego": False} for i in range(3)]
    assert rc.texto_para_obs(_resumo(_bd(ops=ops))).startswith("Cliente já conhecido: 3 oportunidades (2 ativas),")


def test_obs_sem_oportunidades():
    assert rc.texto_para_obs(_resumo(_bd(ops=[]))) == "Cliente já existe no eGO, sem oportunidades."


def test_obs_so_telefone_diz_possivel_e_manda_confirmar():
    r = rc.resumo_do_cliente(sb=_bd([_nota(1, "Ana Silva", 100)]), mapa=MAPA, nome_da_api=API, agora=AGORA, telefone="912345678", consultor_b="Bruno Costa")
    assert rc.texto_para_obs(r) == "Possível cliente já conhecido (só o telefone ou só o email coincide): confirmar no eGO."


def test_obs_sem_resumo_fica_vazio():
    assert rc.texto_para_obs(None) == "" and rc.linhas_para_email(None) == []


def test_obs_nunca_passa_do_limite():
    longo = {"partilhado": True, "oportunidades": 2, "ativas": 1, "protegido_por": [], "detalhes": {"ultima_interacao": {"consultor": "X" * 500, "quando": "2026-11-01"}}}
    t = rc.texto_para_obs(longo)
    assert len(t) <= rc.MAX_OBS and t.endswith("…")


def test_obs_nunca_leva_o_texto_das_notas():
    r = _resumo(_bd([_nota(1, "Ana Silva", 100, texto="SEGREDO: o cliente quer pedir um desconto")]))
    assert "SEGREDO" not in rc.texto_para_obs(r) and "SEGREDO" not in "\n".join(rc.linhas_para_email(r))


def test_email_protegido_so_o_aviso():
    assert rc.linhas_para_email(_resumo(_bd([_nota(1, "Ana Silva", 30)]))) == [rc._ACOMPANHADO]


def test_email_partilhado_lista_as_oportunidades_e_as_contagens():
    t = {"id": 1, "oportunidade_ref": "VEN_1", "contacto_id": "c1", "tarefa_responsavel": "Carla Dias", "tarefa_due_iso": _dia(-5), "tarefa_status": "pendente"}
    linhas = rc.linhas_para_email(_resumo(_bd([_nota(1, "Ana Silva", 100)], [t])))
    assert linhas[0] == "Resumo do cliente:" and linhas[1] == "- VEN_1 (Ativa), imóvel FH1, consultor Ana Silva"
    assert linhas[2].startswith("Notas de consultores: 1; tarefas pendentes: 1; última interação ") and linhas[2].endswith("com Ana Silva.")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
