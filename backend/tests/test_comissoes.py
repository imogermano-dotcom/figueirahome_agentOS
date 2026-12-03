"""Comissões por imóvel pelo relatório do eGO CRM (`docs/fases/comissoes-imoveis-plano.md`, pedido #41). Parte pura do scraper: sem rede nem browser."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scraper"))

import comissoes as c  # noqa: E402


def _linha(ref="FH1", estado="Vendido", ag="5,000000 %", an="20,000000 %", ve="20,000000 %", tipo="Venda"):
    return {"Referência": ref, "Disponibilidade": estado, f"Comissão da agência ({tipo})": ag,
            f"Comissões dos angariadores ({tipo})": an, f"Comissões dos vendedores ({tipo})": ve}


@pytest.mark.parametrize("texto,esperado", [
    ("5,000000 %", (5.0, "%", 6)), ("3,00 %", (3.0, "%", 2)), ("5000,00 €", (5000.0, "€", 2)), ("8.130,00 €", (8130.0, "€", 2)),
    (None, None), ("", None), ("  ", None),
])
def test_parse_valor(texto, esperado):
    assert c.parse_valor(texto) == esperado


@pytest.mark.parametrize("texto", ["Sim", "Não", "5 %", "abc", "5,00"])
def test_formato_desconhecido_levanta(texto):
    with pytest.raises(ValueError):
        c.parse_valor(texto)


def test_omissao_do_ego_6_casas_nao_e_manual():
    m = c.mapear_linha(_linha())
    assert (m["comissao_agencia"], m["comissao_angariador"], m["comissao_vendedor"], m["comissao_origem"]) == (5.0, 20.0, 20.0, None)


def test_2_casas_ou_euros_e_manual():
    assert c.mapear_linha(_linha(ag="3,00 %"))["comissao_origem"] == "manual"
    m = c.mapear_linha(_linha(ag="5000,00 €"))
    assert m["comissao_agencia"] is None and m["comissao_agencia_valor"] == 5000.0 and m["comissao_origem"] == "manual"


def test_arrendado_vale_pelo_arrendamento_e_os_outros_pela_venda():
    linha = _linha(estado="Arrendado", tipo="Arrendamento", ag="100,000000 %") | {"Comissão da agência (Venda)": "5,000000 %"}
    assert c.mapear_linha(linha)["comissao_agencia"] == 100.0
    vendido = _linha(estado="Vendido") | {"Comissão da agência (Arrendamento)": "100,000000 %"}
    assert c.mapear_linha(vendido)["comissao_agencia"] == 5.0


def test_casas_estranhas_e_euros_fora_da_agencia_vao_para_erros():
    m = c.mapear_linha(_linha(ag="5,0 %", an="500,00 €"))
    assert m["comissao_agencia"] is None and m["comissao_angariador"] is None and len(m["erros"]) == 2
    assert c.mapear_linha(_linha(ve="Sim"))["erros"]


def test_sem_referencia_nao_entra():
    assert c.mapear_linha({"Referência": "  "}) is None


def test_fundir_junta_as_linhas_repetidas_e_conta_as_inconsistentes():
    por_ref, n = c.fundir([_linha("A"), _linha("A"), _linha("B"), _linha("B", ag="3,00 %"), {"Referência": ""}])
    assert set(por_ref) == {"A", "B"} and n == {"inconsistentes": 1, "sem_referencia": 1}
    assert por_ref["B"]["comissao_agencia"] == 5.0, "fica a primeira"


def _bd(**linhas):
    return {r: {"imovel_ref": r, "comissao_agencia": None, "comissao_agencia_valor": None, "comissao_angariador": None,
                "comissao_vendedor": None, "comissao_origem": None} | v for r, v in linhas.items()}


def test_planear_preenche_vazios_sem_origem_na_omissao():
    p = c.planear(c.fundir([_linha("A")])[0], _bd(A={}))
    assert p["atualizar"] == [("A", {"comissao_agencia": 5.0, "comissao_angariador": 20.0, "comissao_vendedor": 20.0})]


def test_planear_nao_escreve_o_que_ja_esta_igual():
    bd = _bd(A={"comissao_agencia": 5.0, "comissao_angariador": 20.0, "comissao_vendedor": 20.0})
    assert c.planear(c.fundir([_linha("A")])[0], bd)["atualizar"] == []


def test_planear_manual_novo_grava_valor_e_origem():
    p = c.planear(c.fundir([_linha("A", ag="3,00 %")])[0], _bd(A={"comissao_agencia": 5.0}))
    assert p["atualizar"] == [("A", {"comissao_agencia": 3.0, "comissao_angariador": 20.0, "comissao_vendedor": 20.0, "comissao_origem": "manual"})]
    assert p["diferem"] == 1 and p["manuais_novos"] == 1


def test_planear_manual_igual_ao_gravado_nao_mexe():
    bd = _bd(A={"comissao_agencia": 3.0, "comissao_angariador": 20.0, "comissao_vendedor": 20.0, "comissao_origem": "manual"})
    assert c.planear(c.fundir([_linha("A", ag="3,00 %")])[0], bd)["atualizar"] == []


def test_planear_eGO_volta_a_omissao_repoe_o_valor_e_a_origem_vazia():
    bd = _bd(A={"comissao_agencia": 3.0, "comissao_angariador": 20.0, "comissao_vendedor": 20.0, "comissao_origem": "manual"})
    p = c.planear(c.fundir([_linha("A")])[0], bd)
    assert p["atualizar"] == [("A", {"comissao_agencia": 5.0, "comissao_origem": None})] and p["revertidos"] == 1


def test_planear_nunca_grava_vazio_por_cima_de_valor_nem_insere():
    vazia = _linha("A", ag=None, an=None, ve=None)
    p = c.planear(c.fundir([vazia, _linha("Z")])[0], _bd(A={"comissao_agencia": 3.0, "comissao_origem": "manual"}))
    assert p["atualizar"] == [] and p["sem_comissao"] == 1 and p["sem_imovel"] == 1


def test_gravar_so_faz_update_das_colunas_do_plano_e_uma_falha_nao_pára_as_outras():
    chamadas = []

    class Q:
        def __init__(self, t):
            self.t = t

        def update(self, v):
            self.v = v
            return self

        def eq(self, col, ref):
            self.ref = ref
            return self

        def execute(self):
            if self.ref == "MAU":
                raise RuntimeError("bd")
            chamadas.append((self.t, self.ref, self.v))

    class Sb:
        def table(self, t):
            return Q(t)

    r = c.gravar(Sb(), {"atualizar": [("A", {"comissao_agencia": 5.0}), ("MAU", {"comissao_agencia": 1.0}), ("B", {"comissao_vendedor": 20.0})]})
    assert r == {"gravadas": 2, "erros": 1} and [x[1] for x in chamadas] == ["A", "B"]
    assert all(t == "imoveis" for t, *_ in chamadas)


# ── travões da descarga ─────────────────────────────────────────────────────────

def test_cabecalhos_em_falta_falham_em_vez_de_gravar():
    with pytest.raises(RuntimeError, match="Arrendamento"):
        c.verificar_cabecalhos([_linha()])  # só os 3 de venda
    completa = _linha() | {"Comissão da agência (Arrendamento)": None, "Comissões dos angariadores (Arrendamento)": None,
                           "Comissões dos vendedores (Arrendamento)": None}
    c.verificar_cabecalhos([completa])
    sem = dict(completa)
    del sem["Comissões dos vendedores (Venda)"]
    with pytest.raises(RuntimeError, match="vendedores"):
        c.verificar_cabecalhos([sem])
    with pytest.raises(RuntimeError, match="vazio"):
        c.verificar_cabecalhos([])


def test_relatorio_com_poucos_imoveis_nao_se_grava():
    bd = {f"X{i}": {"disponibilidade": "Vendido"} for i in range(100)} | {"P": {"disponibilidade": "Em Prospecção"}}
    c.verificar_volume(90, bd)
    with pytest.raises(RuntimeError, match="não se grava"):
        c.verificar_volume(50, bd)



# ── descarga: repete uma vez se o eGO demorar (03/12: o 3.º `goto` passou os 30 s) ──────────────

class TimeoutError(Exception):  # o do Playwright tem este nome
    pass


def _descarga_com(monkeypatch, tmp_path, falhas):
    import types

    chamadas = []

    async def _baixar(**kw):
        chamadas.append(1)
        if len(chamadas) in falhas:
            raise falhas[len(chamadas)]
        return tmp_path / "x.xlsx"

    fake = types.SimpleNamespace(_trigger_and_download=_baixar, _parse_rows=lambda f: (None, [{"Referência": "FH1"}]))
    monkeypatch.setitem(sys.modules, "oportunidades_completo", fake)
    return chamadas


def test_descarga_repete_uma_vez_se_o_goto_der_timeout(monkeypatch, tmp_path):
    import asyncio

    chamadas = _descarga_com(monkeypatch, tmp_path, {2: TimeoutError("goto")})
    assert len(asyncio.run(c.descarregar_linhas())) == len(c.ESTADOS)
    assert len(chamadas) == len(c.ESTADOS) + 1


def test_descarga_nao_repete_outros_erros_nem_duas_vezes(monkeypatch, tmp_path):
    import asyncio

    chamadas = _descarga_com(monkeypatch, tmp_path, {1: ValueError("x")})
    with pytest.raises(ValueError):
        asyncio.run(c.descarregar_linhas())
    assert len(chamadas) == 1
    chamadas = _descarga_com(monkeypatch, tmp_path, {1: TimeoutError("a"), 2: TimeoutError("b")})
    with pytest.raises(TimeoutError):
        asyncio.run(c.descarregar_linhas())
    assert len(chamadas) == 2
