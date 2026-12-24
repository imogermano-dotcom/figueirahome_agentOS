"""Só leitura: publicados cuja descrição cita áreas (m²) que não batem com area_util/area_bruta.

    cd backend && python scripts/relatorio_areas_descricao.py [--todos]

A Matilde recebe os campos e a descrição; se divergem (FH2572: 160 contra 130 m²), responde
com um ou outro. Imprime só referência e números, nunca texto da descrição.
"""
import re
import sys

sys.path.insert(0, ".")
from app.db.supabase_client import get_supabase  # noqa: E402

_NUM = r"(\d{2,4}(?:[.,]\d+)?)"
_UTIL = re.compile(_NUM + r"\s*(?:m2|m²|metros quadrados)\s*(?:de\s+)?(?:área\s+)?(?:útil|util|habitáveis|habitaveis)", re.I)
_UTIL2 = re.compile(r"área\s+útil\s*(?:de|:)?\s*" + _NUM, re.I)
_BRUTA = re.compile(_NUM + r"\s*(?:m2|m²)\s*(?:de\s+)?(?:área\s+)?bruta", re.I)
_BRUTA2 = re.compile(r"área\s+bruta\s*(?:de|:)?\s*" + _NUM, re.I)


def _nums(rx_list, texto: str) -> set[float]:
    return {float(m.replace(",", ".")) for rx in rx_list for m in rx.findall(texto)}


def main(todos: bool) -> None:
    q = get_supabase().table("imoveis").select("imovel_ref,descricao,area_util,area_bruta,publicado")
    rows = q.execute().data if todos else q.eq("publicado", True).execute().data
    com = dif = 0
    for r in sorted(rows, key=lambda x: x["imovel_ref"]):
        d = r.get("descricao") or ""
        u, b = _nums([_UTIL, _UTIL2], d), _nums([_BRUTA, _BRUTA2], d)
        if not (u or b):
            continue
        com += 1
        mau = []
        if u and r.get("area_util") is not None and float(r["area_util"]) not in u:
            mau.append(f"util campo={r['area_util']} desc={sorted(u)}")
        if b and r.get("area_bruta") is not None and float(r["area_bruta"]) not in b:
            mau.append(f"bruta campo={r['area_bruta']} desc={sorted(b)}")
        if mau:
            dif += 1
            print(r["imovel_ref"], "; ".join(mau))
    print(f"imóveis={len(rows)} com áreas na descrição={com} a divergir={dif}")


if __name__ == "__main__":
    main("--todos" in sys.argv)
