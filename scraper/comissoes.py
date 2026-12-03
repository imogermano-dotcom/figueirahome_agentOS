"""Comissões por imóvel a partir do relatório gravado «jmarques_imoveis» do eGO CRM (pedido #41, `docs/fases/comissoes-imoveis-plano.md`).

A API do eGO ainda não dá as comissões (chaves vazias, 01/12). O relatório dá, por imóvel, as % de agência, angariadores e vendedores, em venda e
arrendamento. Este módulo é a parte pura (mapear, fundir, planear, gravar), testável sem browser: a descarga do relatório é de `descarregar` (fase seguinte).

Regra da origem (confirmada a 01/12 contra as 68 manuais de 14/10): a omissão do eGO vem com 6 casas decimais («5,000000 %»); o escrito à mão com 2
(«5,00 %») ou em euros («5000,00 €»). Só escreve em `imoveis`, só nas colunas de comissão, só em linhas que existem; nunca INSERT, nunca apaga, nunca grava
vazio por cima de um valor (a única exceção é a origem voltar a vazio quando o eGO volta à omissão).

Auto-teste: `python comissoes.py`.
"""
import re
from collections import Counter

COLUNAS_COMISSAO = ("comissao_agencia", "comissao_agencia_valor", "comissao_angariador", "comissao_vendedor")

# (agência, angariadores, vendedores) por tipo de negócio no relatório.
_CABECALHOS = {
    "venda": ("Comissão da agência (Venda)", "Comissões dos angariadores (Venda)", "Comissões dos vendedores (Venda)"),
    "arrendamento": ("Comissão da agência (Arrendamento)", "Comissões dos angariadores (Arrendamento)",
                     "Comissões dos vendedores (Arrendamento)"),
}
_VALOR = re.compile(r"^\s*(\d{1,3}(?:\.\d{3})+|\d+),(\d+)\s*(%|€)\s*$")


def parse_valor(valor) -> tuple[float, str, int] | None:
    """`(número, '%'|'€', casas decimais)`; `None` se vazio. Levanta `ValueError` num formato que não conhecemos (ex.: «Sim»)."""
    if valor is None or str(valor).strip() == "":
        return None
    m = _VALOR.match(str(valor))
    if not m:
        raise ValueError(f"formato desconhecido: {valor!r}")
    inteiro, casas, unidade = m.groups()
    return float(inteiro.replace(".", "") + "." + casas), unidade, len(casas)


def tipo_de_negocio(estado: str | None) -> str:
    """Um imóvel Arrendado vale pelo arrendamento; os outros pela venda (a `imoveis` só tem 1 coluna por pessoa)."""
    return "arrendamento" if (estado or "").strip() == "Arrendado" else "venda"


def mapear_linha(linha: dict) -> dict | None:
    """Uma linha do relatório → `{imovel_ref, estado, comissao_*, comissao_origem, erros}`. `None` sem referência."""
    ref = str(linha.get("Referência") or "").strip()
    if not ref:
        return None
    estado = linha.get("Disponibilidade")
    cab_ag, cab_an, cab_ve = _CABECALHOS[tipo_de_negocio(estado)]
    m = {"imovel_ref": ref, "estado": estado, "comissao_agencia": None, "comissao_agencia_valor": None,
         "comissao_angariador": None, "comissao_vendedor": None, "comissao_origem": None, "erros": []}
    manual = False
    for chave, cab in (("agencia", cab_ag), ("angariador", cab_an), ("vendedor", cab_ve)):
        try:
            v = parse_valor(linha.get(cab))
        except ValueError as e:
            m["erros"].append(f"{cab}: {e}")
            continue
        if v is None:
            continue
        numero, unidade, casas = v
        if unidade == "€":
            if chave != "agencia":  # a `imoveis` só tem o valor fixo da agência
                m["erros"].append(f"{cab}: valor fixo em € não suportado")
                continue
            m["comissao_agencia_valor"] = numero
            manual = True
            continue
        if casas not in (2, 6):
            m["erros"].append(f"{cab}: {casas} casas decimais não é nem omissão (6) nem manual (2)")
            continue
        m["comissao_" + chave] = numero
        manual = manual or casas == 2
    m["comissao_origem"] = "manual" if manual else None
    return m


def fundir(linhas: list[dict]) -> tuple[dict[str, dict], dict]:
    """O relatório repete o imóvel por nota (1 534 linhas para 751 referências a 01/12): uma entrada por referência. Se duas linhas da mesma
    referência discordarem, fica a primeira e conta-se."""
    por_ref, contagem = {}, Counter()
    for linha in linhas:
        m = mapear_linha(linha)
        if m is None:
            contagem["sem_referencia"] += 1
            continue
        atual = por_ref.get(m["imovel_ref"])
        if atual is None:
            por_ref[m["imovel_ref"]] = m
        elif any(atual[c] != m[c] for c in COLUNAS_COMISSAO + ("comissao_origem",)):
            contagem["inconsistentes"] += 1
    return por_ref, dict(contagem)


def planear(mapeados: dict[str, dict], existentes: dict[str, dict]) -> dict:
    """O que gravar, sem tocar na BD. `existentes` por `imovel_ref` com as colunas de comissão e `comissao_origem`.
    Nunca INSERT (uma referência que não existe só se conta) e nunca vazio por cima de valor."""
    plano = {"atualizar": [], "sem_imovel": 0, "sem_comissao": 0, "diferem": 0, "manuais_novos": 0, "revertidos": 0,
             "com_erros": 0, "erros": []}
    for ref, m in mapeados.items():
        if m["erros"]:
            plano["com_erros"] += 1
            plano["erros"] += [f"{ref}: {e}" for e in m["erros"]][:3]
        atual = existentes.get(ref)
        if atual is None:
            plano["sem_imovel"] += 1
            continue
        valores = {c: m[c] for c in COLUNAS_COMISSAO if m[c] is not None and m[c] != atual.get(c)}
        if not any(m[c] is not None for c in COLUNAS_COMISSAO):
            plano["sem_comissao"] += 1
            continue
        if any(atual.get(c) is not None for c in valores):
            plano["diferem"] += 1
        if m["comissao_origem"] != atual.get("comissao_origem") and (valores or m["comissao_origem"] == "manual"):
            valores["comissao_origem"] = m["comissao_origem"]
            if m["comissao_origem"] == "manual":
                plano["manuais_novos"] += 1
            else:
                plano["revertidos"] += 1
        if valores:
            plano["atualizar"].append((ref, valores))
    return plano


COLUNAS_BD = "imovel_ref,disponibilidade," + ",".join(COLUNAS_COMISSAO) + ",comissao_origem"


def ler_existentes(supabase) -> dict[str, dict]:
    linhas, inicio = [], 0
    while True:
        lote = supabase.table("imoveis").select(COLUNAS_BD).range(inicio, inicio + 999).execute().data
        linhas += lote
        inicio += 1000
        if len(lote) < 1000:
            return {r["imovel_ref"]: r for r in linhas}


def gravar(supabase, plano: dict) -> dict:
    """UPDATE linha a linha só das colunas de comissão. Uma falha não pára as outras."""
    gravadas = erros = 0
    for ref, valores in plano["atualizar"]:
        try:
            supabase.table("imoveis").update(valores).eq("imovel_ref", ref).execute()
            gravadas += 1
        except Exception as e:  # noqa: BLE001
            erros += 1
            print(f"falha a gravar as comissões de {ref}: {e!r}")
    return {"gravadas": gravadas, "erros": erros}


def resumir(linhas: list[dict], supabase, gravar_na_bd: bool = False, existentes: dict[str, dict] | None = None) -> dict:
    """Mapeia, planeia e (só se `gravar_na_bd`) grava. Dry-run por omissão."""
    mapeados, contagem = fundir(linhas)
    existentes = existentes if existentes is not None else ler_existentes(supabase)
    plano = planear(mapeados, existentes)
    resumo = {"linhas": len(linhas), "referencias": len(mapeados), **contagem, "a_atualizar": len(plano["atualizar"]),
              **{k: plano[k] for k in ("sem_imovel", "sem_comissao", "diferem", "manuais_novos", "revertidos", "com_erros")},
              "erros_exemplos": plano["erros"][:5], "dry": not gravar_na_bd}
    if gravar_na_bd:
        resumo.update(gravar(supabase, plano))
    return resumo


def correr_ficheiros(caminhos: list, supabase, gravar_na_bd: bool = False) -> dict:
    """Relatórios já descarregados (`.xlsx`), para ensaios locais."""
    from oportunidades_completo import _parse_rows

    linhas: list[dict] = []
    for c in caminhos:
        linhas += _parse_rows(c)[1]
    return resumir(linhas, supabase, gravar_na_bd)


# ── Descarga do relatório (Playwright; o mesmo mecanismo das oportunidades e das tarefas) ───────────────────────────────

REPORT_NAME = "jmarques_imoveis"
PAGE_PATH = "/egocore/realestates"
# Estados com negócio que o CRM filtra na barra lateral. Não há filtro «Reservado» (01/12): entram quando passam a Vendido ou Arrendado.
ESTADOS = ("Disponível", "Arrendado", "Vendido")
CABECALHOS_OBRIGATORIOS = ("Referência", "Disponibilidade") + sum(_CABECALHOS.values(), ())
_MIN_FRACAO = 0.8  # travão: menos do que isto dos imóveis que a BD tem nestes estados = relatório estragado, não se grava


def verificar_cabecalhos(linhas: list[dict]) -> None:
    """Se o eGO mudar ou apagar uma coluna do relatório, falha em vez de gravar."""
    if not linhas:
        raise RuntimeError("relatório de imóveis vazio")
    falta = [h for h in CABECALHOS_OBRIGATORIOS if h not in linhas[0]]
    if falta:
        raise RuntimeError(f"o relatório de imóveis já não tem as colunas {falta}")


def verificar_volume(n_referencias: int, existentes: dict[str, dict]) -> None:
    esperados = sum(1 for r in existentes.values() if r.get("disponibilidade") in ESTADOS)
    if esperados and n_referencias < _MIN_FRACAO * esperados:
        raise RuntimeError(f"o relatório trouxe {n_referencias} imóveis e a BD tem {esperados} nestes estados: não se grava")


def _filtro_estado(estado: str):
    async def preparar(page) -> None:
        try:  # a barra lateral chega num XHR posterior ao `networkidle`
            await page.wait_for_function("document.querySelectorAll('span.sideTag').length >= 5", timeout=15000)
        except Exception:
            raise RuntimeError("a barra lateral dos imóveis não carregou em 15 s")
        ok = await page.evaluate(
            """(f) => { const s = Array.from(document.querySelectorAll('span.sideTag')).find(e => e.textContent.trim() === f);
                if (!s) return false;
                (s.querySelector('a') || s).dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}));
                return true; }""", estado)
        if not ok:
            raise RuntimeError(f'filtro "{estado}" não encontrado na barra lateral dos imóveis')
        await page.wait_for_timeout(2500)

    return preparar


async def descarregar_linhas(headless: bool = True) -> list[dict]:
    """Uma descarga por estado (cada uma abaixo do limite do email, ~1 000 linhas) e as linhas todas juntas."""
    from oportunidades_completo import _parse_rows, _trigger_and_download

    linhas: list[dict] = []
    for estado in ESTADOS:
        for tentativa in (1, 2):
            try:
                ficheiro = await _trigger_and_download(headless=headless, report_name=REPORT_NAME, page_path=PAGE_PATH,
                                                       preparar=_filtro_estado(estado))
                break
            except Exception as e:  # o `goto` do eGO demora ~30 s e a 3.ª descarga de 03/12 passou o limite: repete-se uma vez
                if tentativa == 2 or "Timeout" not in type(e).__name__:
                    raise
                print(f"{estado}: timeout, a repetir ({e})")
        # o eGO dá o mesmo nome a todos os ficheiros: lê-se antes da descarga seguinte
        parcial = _parse_rows(ficheiro)[1]
        print(f"{estado}: {len(parcial)} linhas")
        linhas += parcial
    return linhas


async def run(headless: bool = True, gravar_na_bd: bool = False) -> dict:
    import config
    from supabase import create_client

    linhas = await descarregar_linhas(headless)
    verificar_cabecalhos(linhas)
    supabase = create_client(config.supabase_url, config.supabase_secret_key)
    existentes = ler_existentes(supabase)
    verificar_volume(len({str(x.get("Referência") or "").strip() for x in linhas} - {""}), existentes)
    return resumir(linhas, supabase, gravar_na_bd, existentes)


def demo() -> None:
    assert parse_valor("5,000000 %") == (5.0, "%", 6) and parse_valor("3,00 %") == (3.0, "%", 2)
    assert parse_valor("8.130,00 €") == (8130.0, "€", 2) and parse_valor(None) is None and parse_valor("  ") is None
    try:
        parse_valor("Sim")
        raise AssertionError("«Sim» devia levantar")
    except ValueError:
        pass
    omissao = {"Referência": "FH1", "Disponibilidade": "Vendido", "Comissão da agência (Venda)": "5,000000 %",
               "Comissões dos angariadores (Venda)": "20,000000 %", "Comissões dos vendedores (Venda)": "20,000000 %"}
    m = mapear_linha(omissao)
    assert (m["comissao_agencia"], m["comissao_angariador"], m["comissao_vendedor"], m["comissao_origem"]) == (5.0, 20.0, 20.0, None)
    assert mapear_linha(omissao | {"Comissão da agência (Venda)": "3,00 %"})["comissao_origem"] == "manual"
    print("comissoes.py: auto-teste ok")


if __name__ == "__main__":
    demo()
