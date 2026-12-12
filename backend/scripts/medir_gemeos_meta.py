"""Pedido #27: linhas `origem=scraper` com `ego_link` cujo telefone também está numa linha da Meta, por dia de alteração no eGO.

Só leitura, só contagens (nunca nomes nem telefones). `criado_em` é a data de alteração no eGO, não a de criação da linha, por isso
é uma aproximação: olhar para os dias inteiros depois da etapa de 11/12 (1.ª corrida: 12/12 03:37).

    cd backend && python scripts/medir_gemeos_meta.py
"""
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.supabase_client import get_supabase  # noqa: E402

sb = get_supabase()


def n9(v):
    d = re.sub(r"\D", "", str(v or ""))
    return d[-9:] if len(d) >= 9 else None


def pagina(q):
    out, i = [], 0
    while True:
        lote = q.range(i, i + 999).execute().data
        out += lote
        if len(lote) < 1000:
            return out
        i += 1000


meta = pagina(sb.table("contactos").select("id,telefone,telemovel,nome,criado_em").not_.is_("meta_lead_id", "null"))
por_tel = {}
for m in meta:
    for c in ("telefone", "telemovel"):
        t = n9(m.get(c))
        if t:
            por_tel.setdefault(t, []).append(m["id"])
print("linhas Meta:", len(meta), "telefones:", len(por_tel))

sc = pagina(
    sb.table("contactos").select("id,telefone,telemovel,origem,criado_em,ego_link,meta_lead_id,agente")
    .eq("origem", "scraper").gte("criado_em", "2026-11-25").not_.is_("ego_link", "null")
)
dias = Counter()
com_gemeo = Counter()
for s in sc:
    d = str(s["criado_em"])[:10]
    dias[d] += 1
    for c in ("telefone", "telemovel"):
        t = n9(s.get(c))
        if t and any(i != s["id"] for i in por_tel.get(t, [])):
            com_gemeo[d] += 1
            break
print("origem=scraper com ego_link desde 25/11 (por dia de alteração no eGO): total", len(sc))
for d in sorted(dias):
    print(d, "scraper:", dias[d], "com gémeo Meta (mesmo número):", com_gemeo[d])

# residuais de 11/12: o gémeo Meta tem o mesmo primeiro nome? (só contagens)
import unicodedata
def pn(n):
    n = unicodedata.normalize("NFD", str(n or "")).encode("ascii", "ignore").decode().lower().split()
    return n[0] if n else ""
meta_por_id = {m["id"]: m for m in meta}
res = Counter()
for s in sc:
    if str(s["criado_em"])[:10] != "2026-12-11":
        continue
    full = sb.table("contactos").select("id,nome").eq("id", s["id"]).execute().data[0]
    for c in ("telefone", "telemovel"):
        t = n9(s.get(c))
        gem = [i for i in por_tel.get(t, []) if i != s["id"]] if t else []
        if gem:
            mesmo = any(pn(meta_por_id[i]["nome"]) == pn(full["nome"]) for i in gem)
            res[("varios" if len(gem) > 1 else "um", "mesmo 1.º nome" if mesmo else "nome diferente")] += 1
            break
print("residuais de 11/12:", dict(res))

# corrigido: o gémeo Meta já tinha ego_link/ego_person_id? (então não é candidata a completar)
res2 = Counter()
for s in sc:
    if str(s["criado_em"])[:10] != "2026-12-11":
        continue
    for c in ("telefone", "telemovel"):
        t = n9(s.get(c))
        gem = sorted({i for i in por_tel.get(t, []) if i != s["id"]}) if t else []
        if gem:
            tw = sb.table("contactos").select("ego_link,ego_person_id,origem").eq("id", gem[0]).execute().data[0]
            res2[(len(gem), "gémeo já com ego_link" if tw["ego_link"] or tw["ego_person_id"] else "gémeo SEM ego_link (candidato)")] += 1
            break
print("residuais de 11/12 (corrigido):", dict(res2))
