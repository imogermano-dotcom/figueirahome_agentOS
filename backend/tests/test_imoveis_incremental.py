"""Sync incremental dos imóveis (`docs/fases/imoveis-incremental-plano.md`, pedido #45): só os alterados desde a última corrida.

Sem rede: a API do eGO e o Supabase são duplos. Corre com `pytest backend/tests/`.
"""

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.integrations import ego_api, imoveis_sync as sync  # noqa: E402

UTC = timezone.utc


def _item(ref="FH1", estado=2, **kw):
    base = {"reference": ref, "id": 1, "realestateStatusId": estado, "fieldStatusId": 0, "lastUpdate": "2026-12-01T10:00:00",
            "portals": [], "name": {"PT-PT": "T2"}, "businesses": []}
    return base | kw


# ── o ponto de partida ──────────────────────────────────────────────────────

def test_desde_e_o_inicio_da_ultima_corrida_menos_15_minutos_em_hora_de_lisboa():
    agora = datetime(2026, 12, 1, 10, 10, tzinfo=UTC)
    assert sync._desde_incremental("2026-12-01T10:00:00+00:00", agora) == "2026-12-01T09:45:00"  # inverno: Lisboa = UTC
    verao = datetime(2026, 7, 1, 10, 10, tzinfo=UTC)
    assert sync._desde_incremental("2026-07-01T10:00:00+00:00", verao) == "2026-07-01T10:45:00"  # verão: UTC+1


def test_sem_corrida_anterior_ou_parada_ha_mais_de_24h_nao_ha_ponto_de_partida():
    agora = datetime(2026, 12, 1, 10, 10, tzinfo=UTC)
    assert sync._desde_incremental(None, agora) is None
    assert sync._desde_incremental("2026-11-30T09:00:00+00:00", agora) is None


# ── a API ──────────────────────────────────────────────────────────────────

def test_leitura_com_desde_manda_o_minDateAltered_e_sem_desde_nao(monkeypatch):
    corpos = []
    monkeypatch.setattr(ego_api, "_pedido", lambda m, c, **kw: corpos.append(kw["json"]) or {"realestates": [], "totalRows": 0})
    ego_api.todos_os_imoveis(desde="2026-12-01T09:45:00")
    ego_api.todos_os_imoveis()
    assert corpos[0]["minDateAltered"] == "2026-12-01T09:45:00" and "minDateAltered" not in corpos[1]


def test_registos_da_referencia_so_os_da_referencia_exata(monkeypatch):
    monkeypatch.setattr(ego_api, "_pedido", lambda *a, **k: {"realestatesByPageDto": [{"reference": "FH1", "id": 1}, {"reference": "FH10", "id": 2},
                                                                                       {"reference": "FH1", "id": 3}]})
    assert [x["id"] for x in ego_api.registos_das_referencias(["FH1"])] == [1, 3]


# ── o plano numa leitura parcial ─────────────────────────────────────────────

def test_leitura_parcial_sem_imoveis_no_site_ainda_atualiza_o_no_site():
    """Num incremental o único imóvel lido pode ser o que saiu do site: `site_fiavel` não se deduz da lista."""
    existentes = {"FH1": {"imovel_ref": "FH1", "fonte": "egorealestate", "disponibilidade": "Disponível", "disponivel_na_api": True,
                          "ego_atualizado_em": "2026-11-01T00:00:00+00:00"}}
    api = {"FH1": _item("FH1")}
    por_omissao = sync.planear_imoveis_todos(api, existentes)  # lista sem nenhum imóvel no site = resposta estragada: não mexe
    assert not any("disponivel_na_api" in v for _, v in por_omissao["atualizar"])
    plano = sync.planear_imoveis_todos(api, existentes, site_fiavel=True)
    assert plano["atualizar"][0][1]["disponivel_na_api"] is False


# ── o sync ────────────────────────────────────────────────────────────────

class _Q:
    def __init__(self, bd, tabela):
        self.bd, self.tabela, self.op, self.filtros = bd, tabela, "select", []

    def select(self, *_):
        return self

    def eq(self, c, v):
        self.filtros.append((c, v))
        return self

    def in_(self, c, v):
        self.filtros.append((c, tuple(v)))
        return self

    def order(self, *a, **k):
        return self

    def limit(self, *_):
        return self

    def update(self, valores):
        self.op, self.valores = "update", valores
        return self

    def upsert(self, linhas, **k):
        self.op, self.valores = "upsert", linhas
        return self

    def insert(self, linha):
        self.op, self.valores = "insert", linha
        return self

    def execute(self):
        if self.op == "select":
            if self.tabela == "agente_sync_log":
                return type("R", (), {"data": self.bd["log"]})()
            refs = next((f[1] for f in self.filtros if f[0] == "imovel_ref" and isinstance(f[1], tuple)), ())
            return type("R", (), {"data": [r for r in self.bd["imoveis"] if r["imovel_ref"] in refs]})()
        self.bd["escritas"].append((self.tabela, self.op, self.valores, list(self.filtros)))
        return type("R", (), {"data": []})()


class _Sb:
    def __init__(self, bd):
        self.bd = bd

    def table(self, t):
        return _Q(self.bd, t)


@pytest.fixture
def mundo(monkeypatch):
    bd = {"log": [{"executado_em": datetime.now(UTC).isoformat(), "resumo": {"inicio": datetime.now(UTC).isoformat()}}],
          "imoveis": [{"imovel_ref": "FH1", "fonte": "egorealestate", "disponibilidade": "Disponível", "disponivel_na_api": False,
                       "ego_atualizado_em": "2026-11-01T00:00:00+00:00", "angariador": "Ana"}],
          "escritas": []}
    lidos = {"desde": "ainda não lido"}
    monkeypatch.setattr(sync, "get_supabase", lambda: _Sb(bd))

    def _todos(por_pagina=500, desde=None):
        lidos["desde"] = desde
        return [_item("FH1", estado=4)]

    monkeypatch.setattr(ego_api, "todos_os_imoveis", _todos)
    monkeypatch.setattr(ego_api, "registos_das_referencias", lambda refs: [_item("FH1", estado=4)])
    return bd, lidos


def _corre(dry=False):
    return asyncio.run(sync.sync_imoveis_incremental("cron", dry))


def test_atualiza_so_o_alterado_e_regista_a_corrida(mundo):
    bd, lidos = mundo
    r = _corre()
    assert lidos["desde"] and r["lidos"] == 1 and r["atualizados"] == 1 and r["erros"] == 0
    (t1, op1, v1, f1), (t2, op2, v2, _) = bd["escritas"]
    assert (t1, op1, v1["disponibilidade"]) == ("imoveis", "update", "Reservado")
    assert ("disponibilidade", "Disponível") in f1, "só escreve se a linha ainda estiver como a lemos"
    assert (t2, op2) == ("agente_sync_log", "insert") and v2["tipo"] == sync.TIPO_INCREMENTAL and "inicio" in v2["resumo"]


def test_dry_nao_escreve_nada(mundo):
    bd, _ = mundo
    r = _corre(dry=True)
    assert r["a_atualizar"] == 1 and bd["escritas"] == []


def test_erro_a_gravar_nao_avanca_o_ponto_de_partida_e_levanta(mundo, monkeypatch):
    bd, _ = mundo

    class _Mau(_Q):
        def execute(self):
            if self.op == "update":
                raise RuntimeError("bd em baixo")
            return super().execute()

    monkeypatch.setattr(sync, "get_supabase", lambda: type("S", (), {"table": lambda s, t: _Mau(bd, t)})())
    with pytest.raises(RuntimeError):
        _corre()
    assert not any(t == "agente_sync_log" for t, *_ in bd["escritas"]), "sem registo, a próxima corrida repete a mesma janela"


def test_sem_corrida_anterior_faz_a_leitura_completa(mundo, monkeypatch):
    bd, _ = mundo
    bd["log"] = []

    async def _todos_falso(origem, dry):
        return {"erros": 0, "no_ego": 5000}

    monkeypatch.setattr(sync, "sync_imoveis_todos", _todos_falso)
    r = _corre()
    assert r["no_ego"] == 5000
    (t, op, v, _), = bd["escritas"]
    assert (t, v["tipo"], v["resumo"]["completa"]) == ("agente_sync_log", sync.TIPO_INCREMENTAL, True), "o ponto de partida fica gravado"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
