"""IMI, condomínio, periodicidade e ano do prédio pela API nova (`docs/fases/imoveis-imi-condominio-ano-plano.md`, pedido #52)."""

import asyncio
from datetime import datetime

from app.integrations import imoveis_sync as sync


def _item(**kw):
    return {"imi": 250.0, "condominiumPrice": 25.0, "condominiumPeriodicity": 1,
            "features": [{"featureId": 335, "value": "1997-11-07 12:00:00"}, {"featureId": 334, "value": "2021-10-01 12:00:00"}]} | kw


def _bd(**v):
    return {"imovel_ref": "A", "imi_valor": None, "condominio_valor": None, "condominio_periodicidade": None, "ano_construcao": None} | v


def test_valores_da_ficha_le_os_4_campos():
    assert sync.valores_da_ficha(_item()) == {"imi_valor": 250.0, "condominio_valor": 25.0, "condominio_periodicidade": 1, "ano_construcao": 1997}


def test_zero_vazio_e_periodicidade_desconhecida_nao_contam():
    v = sync.valores_da_ficha({"imi": 0, "condominiumPrice": None, "condominiumPeriodicity": 3, "features": []})
    assert v == {}


def test_ano_so_da_feature_335_e_dentro_do_intervalo():
    assert "ano_construcao" not in sync.valores_da_ficha(_item(features=[{"featureId": 334, "value": "2021-10-01 12:00:00"}]))
    assert "ano_construcao" not in sync.valores_da_ficha(_item(features=[{"featureId": 335, "value": "1500-01-01 00:00:00"}]))
    assert "ano_construcao" not in sync.valores_da_ficha(_item(features=[{"featureId": 335, "value": str(datetime.now().year + 9)}]))
    assert "ano_construcao" not in sync.valores_da_ficha(_item(features=[{"featureId": 335, "value": "abc"}]))


def test_planear_preenche_so_vazios_e_conta_os_que_diferem():
    p = sync.planear_ficha({"A": _item()}, {"A": _bd(imi_valor=300, condominio_valor=25)})
    assert p["valores"] == {"A": {"condominio_periodicidade": 1, "ano_construcao": 1997}}
    assert p["diferem"] == 1 and p["preencher"]["imi_valor"] == 0 and p["preencher"]["ano_construcao"] == 1


def test_planear_ignora_o_que_nao_esta_na_bd_e_nao_escreve_o_que_ja_esta_igual():
    assert sync.planear_ficha({"Z": _item()}, {"A": _bd()})["valores"] == {}
    igual = _bd(imi_valor=250, condominio_valor=25, condominio_periodicidade=1, ano_construcao=1997)
    p = sync.planear_ficha({"A": _item()}, {"A": igual})
    assert p["valores"] == {} and p["diferem"] == 0


class _Q:
    def __init__(self, bd, t):
        self.bd, self.t, self.op, self.f = bd, t, None, []

    def select(self, *_):
        self.op = "sel"
        return self

    def update(self, v):
        self.op, self.v = "upd", v
        return self

    def range(self, a, b):
        return self

    def in_(self, *_):
        return self

    def eq(self, c, v):
        self.f.append(("eq", c, v))
        return self

    def is_(self, c, v):
        self.f.append(("is", c, v))
        return self

    def execute(self):
        if self.op == "upd":
            self.bd.escritas.append((self.v, self.f))
            return type("R", (), {"data": []})
        return type("R", (), {"data": self.bd.linhas})


class _Bd:
    def __init__(self, linhas):
        self.linhas, self.escritas = linhas, []

    def table(self, t):
        return _Q(self, t)


def test_sync_ficha_dry_nao_escreve_e_escrever_poe_a_condicao_ainda_vazia(monkeypatch):
    bd = _Bd([_bd()])
    monkeypatch.setattr(sync, "get_supabase", lambda: bd)
    r = asyncio.run(sync.sync_ficha(dry=True, api={"A": _item()}, registar=False))
    assert r["imoveis_a_atualizar"] == 1 and bd.escritas == []
    r = asyncio.run(sync.sync_ficha(dry=False, api={"A": _item()}, registar=False))
    assert r["atualizados"] == 1 and r["erros"] == 0 and len(bd.escritas) == 4
    assert all(("is", list(v)[0], "null") in f for v, f in bd.escritas)
