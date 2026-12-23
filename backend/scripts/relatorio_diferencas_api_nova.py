"""Relatório de diferenças (SÓ LEITURA): para os imóveis publicados, o que a API nova do eGO (GetRealestate) daria
contra o que a Web API gravou no Supabase. Serve de prova antes de desligar `sync-imoveis-manha`/`tarde`
(`docs/fases/imoveis-so-api-nova-plano.md`, Fase 2). Não escreve nada. Corre de `backend/`:

    python scripts/relatorio_diferencas_api_nova.py            # publicados
    python scripts/relatorio_diferencas_api_nova.py --refs FH1,FH2

Saída: por campo, iguais/diferentes e as refs que diferem (só refs, nunca dados de pessoas).
"""
import argparse
import collections
import sys

sys.path.insert(0, ".")
from app.db.supabase_client import get_supabase  # noqa: E402
from app.integrations import ego_api as e  # noqa: E402
from app.integrations.imoveis_sync import _FEATURE_BOOLS, _INT_SENTINEL, _preco_do_negocio, sem_emojis  # noqa: E402

APP = 6429
ap = argparse.ArgumentParser()
ap.add_argument("--refs", help="refs separadas por vírgula (por omissão: todos os publicados)")
refs_pedidas = ap.parse_args().refs

sb = get_supabase()
q = sb.table("imoveis").select("*")
bd = q.in_("imovel_ref", refs_pedidas.split(",")).execute().data if refs_pedidas else q.eq("publicado", True).execute().data
print("imóveis a comparar:", len(bd))

feat = e._pedido("GET", "/realestate/Feature/ListFeature", params={"applicationId": APP})
tag_de = {f["id"]: set((f.get("tag") or "").split(";")) for f in feat}
naturezas = e.naturezas_de_imovel()


# Na API nova a varanda/terraço trazem às vezes só as tags `BALCONY`/`TERRACE` (feature «Varandas» 275, «Terraço» 269,
# `PROPERTY_BOOL_*`) e não `PROPERTY_HAS_*`, que é o que a Web API dava: contar as duas (FH2482, FH2494, FH2546, 23/12).
_TAGS_API_NOVA = {"varanda": {"PROPERTY_HAS_BALCONY", "BALCONY"}, "terraco": {"PROPERTY_HAS_TERRACE", "TERRACE"}}


def inteiro(v):  # a API dá 0 onde a Web API dava vazio (casas_banho, num_pisos): 0 conta como vazio
    return v if isinstance(v, int) and v != _INT_SENTINEL and v > 0 else None


def num(v):
    return None if v in (None, "", 0, 0.0) else round(float(v), 2)


def texto(v):  # sem símbolos nem espaços a mais, como o sync novo grava
    return " ".join((sem_emojis(v) or "").split()) or None


def txt_bd(v):
    return " ".join(str(v or "").split()) or None


res = collections.defaultdict(lambda: [0, []])  # campo -> [iguais, refs que diferem]
pares = collections.defaultdict(collections.Counter)  # localização: (BD, API) -> n

_niveis: dict[int, dict] = {}
_nomes_loc: dict[int, str | None] = {}


def _nome_local(loc_id):
    if not loc_id:
        return None
    if loc_id not in _nomes_loc:
        _nomes_loc[loc_id] = e._com_espera(lambda: e.localizacao(loc_id))[0]
    return _nomes_loc[loc_id]


def _niveis_de(loc_id):  # `ListLocationById`: um id por pedido, com cache (poucas zonas distintas)
    if loc_id not in _niveis:
        d = e._pedido("GET", "/metadata/Location/ListLocationById", params={"locationIds": loc_id})
        _niveis[loc_id] = d[0] if d else {}
    return _niveis[loc_id]



def cmp(campo, ref, bdv, apiv):
    if bdv == apiv:
        res[campo][0] += 1
    else:
        res[campo][1].append(ref)


for l in bd:
    ref = l["imovel_ref"]
    # o registo que o sync escolhe quando a ref tem vários (`um_por_referencia`: ativo, `lastUpdate` mais recente); 429: espera e repete
    i = e.um_por_referencia(e._com_espera(lambda: e.registos_das_referencias([ref]))).get(ref)
    if not i:
        res["(sem registo na API nova)"][1].append(ref)
        continue
    x = e._com_espera(lambda: e._pedido("GET", "/realestate/Realestate/GetRealestate", params={"realestateId": i["id"], "applicationId": APP}))
    pt = lambda d: (d.get("PT-PT") if isinstance(d, dict) else d) or None  # noqa: E731
    tags = set()
    for f in x.get("features") or []:
        tags |= tag_de.get(f.get("featureId"), set())
    cmp("titulo", ref, txt_bd(l["titulo"]), texto(pt(x.get("name"))))
    cmp("descricao", ref, txt_bd(l["descricao"]), texto(pt(x.get("description"))))
    cmp("quartos", ref, l["quartos"], inteiro(x.get("rooms")) if x.get("rooms") else None)
    cmp("casas_banho", ref, l["casas_banho"] or None, inteiro(x.get("bathrooms")))
    cmp("num_pisos", ref, l["num_pisos"] or None, inteiro(x.get("floors")))
    cmp("area_util", ref, num(l["area_util"]), num(x.get("nettArea")))
    cmp("area_bruta", ref, num(l["area_bruta"]), num(x.get("grossArea")))
    cmp("area_terreno", ref, num(l["area_terreno"]), num(x.get("landArea")))
    cmp("fracao", ref, l["fracao"] or None, x.get("fraction") or None)
    cmp("venda_preco", ref, num(l["venda_preco"]), num(_preco_do_negocio(x, 1)))
    cmp("arrendamento_preco", ref, num(l["arrendamento_preco"]), num(_preco_do_negocio(x, 2)))
    cmp("natureza", ref, l["natureza"], naturezas.get(x.get("natureTypeId")))
    cmp("data_criacao", ref, str(l["data_criacao"] or "")[:10] or None, (x.get("createDate") or "")[:10] or None)
    cmp("angariador definido", ref, bool(l["angariador"]), x.get("brokerId") is not None)
    # localização: o `locationId` dá, em `level3`/`level4`/`level5`, os ids do concelho, da freguesia e da zona
    lv = e._com_espera(lambda: _niveis_de(x["locationId"])) if x.get("locationId") else {}
    for campo, nivel in (("concelho", "level3"), ("freguesia", "level4"), ("zona", "level5")):
        bdv, apiv = txt_bd(l[campo]), _nome_local(lv.get(nivel))
        cmp(f"localizacao:{campo}", ref, (bdv or "").lower() or None, (apiv or "").lower() or None)
        if (bdv or "").lower() != (apiv or "").lower():
            pares[campo][(bdv, apiv)] += 1
    for col, tag in _FEATURE_BOOLS.items():
        cmp(f"feat:{col}", ref, bool(l[col]), bool(tags & _TAGS_API_NOVA.get(col, {tag})))

print("\n== CAMPO A CAMPO (mais diferenças primeiro) ==")
for c, (ok, ko) in sorted(res.items(), key=lambda kv: -len(kv[1][1])):
    print(f"{c:26} iguais {ok:3} | diferem {len(ko):3}", ("-> " + ", ".join(sorted(ko)[:12]) + (" ..." if len(ko) > 12 else "")) if ko else "")
for campo, c in pares.items():
    print(f"\nlocalização/{campo}: (BD, API) -> imóveis")
    for par, n in c.most_common(10):
        print("   ", n, par)
total = sum(len(v[1]) for v in res.values())
print(f"\ntotal de diferenças: {total} em {len({r for v in res.values() for r in v[1]})} imóveis")
