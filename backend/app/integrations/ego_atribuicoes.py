"""Histórico de responsáveis das oportunidades ativas (pedido #26, `docs/fases/atribuicoes-plano.md`).

A API dá o responsável atual (`assignToSecurityUserId`) e a data dessa atribuição (`assignToSecurityUserAlterDate`). Cada linha de
`atribuicoes` é um período (`desde` → `ate`); a sem `ate` é o responsável de agora. Quando muda, fecha-se a antiga com a data real da
mudança e abre-se a nova (primeiro fecha, depois abre: o índice único não aceita duas abertas). Só olha para o que a API traz, nunca
fecha por «saiu da lista» (uma leitura incompleta não estraga nada). Nunca escreve no eGO.
"""

import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.db.supabase_client import get_supabase
from app.integrations import ego_api

logger = logging.getLogger(__name__)

_LISBOA = ZoneInfo("Europe/Lisbon")
_LOTE = 200


def _desde(o: dict) -> str | None:
    """`assignToSecurityUserAlterDate` (hora de Lisboa, sem fuso: `2026-08-18T16:34:51`) em ISO UTC (as comparações são de texto: tudo no mesmo fuso)."""
    try:
        return datetime.fromisoformat(str(o.get("assignToSecurityUserAlterDate"))).replace(tzinfo=_LISBOA).astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def planear(ativas: list[dict], abertas: dict[str, dict], utilizadores: dict[int, str]) -> dict:
    """`abertas` = `{oportunidade_ref: {id, consultor_id, desde}}` das linhas sem `ate`. `fonte` = `carga` na primeira carga (tabela sem abertas)."""
    fonte = "api" if abertas else "carga"
    p = {"abrir": [], "fechar": [], "iguais": 0, "sem_consultor": 0}
    for o in ativas:
        ref, cid, desde = o.get("name"), o.get("assignToSecurityUserId"), _desde(o)
        if not ref or not isinstance(cid, int) or desde is None:
            p["sem_consultor"] += 1
            continue
        atual = abertas.get(ref)
        if atual and atual["consultor_id"] == cid:
            p["iguais"] += 1
            continue
        nova = {"oportunidade_ref": ref, "consultor_id": cid, "consultor_nome": utilizadores.get(cid), "desde": desde, "fonte": fonte}
        if atual:  # `ate` nunca antes do `desde` da linha que fecha (o CHECK da tabela)
            p["fechar"].append({"id": atual["id"], "ate": max(desde, atual["desde"]), "nova": nova})
        else:
            p["abrir"].append(nova)
    return p


def _abertas(sb) -> dict[str, dict]:
    r, inicio = {}, 0
    while True:
        lote = sb.table("atribuicoes").select("id,oportunidade_ref,consultor_id,desde").is_("ate", "null").range(inicio, inicio + 999).execute().data
        for x in lote:
            x["desde"] = datetime.fromisoformat(x["desde"]).astimezone(timezone.utc).isoformat()
            r[x["oportunidade_ref"]] = x
        inicio += 1000
        if len(lote) < 1000:
            return r


def sincronizar(ativas: list[dict], gravar: bool) -> dict:
    """`gravar` falso só conta. Devolve `{abrir, fechar, iguais, sem_consultor}` e, a gravar, `abertas`, `fechadas`, `erros`."""
    sb = get_supabase()
    try:
        utilizadores = ego_api.utilizadores()
    except Exception as e:
        logger.warning("atribuicoes: utilizadores do eGO indisponíveis (%s)", type(e).__name__)
        utilizadores = {}
    p = planear(ativas, _abertas(sb), utilizadores)
    r = {"abrir": len(p["abrir"]), "fechar": len(p["fechar"]), "iguais": p["iguais"], "sem_consultor": p["sem_consultor"]}
    if not gravar:
        return r
    r.update({"abertas": 0, "fechadas": 0, "erros": 0})
    for f in p["fechar"]:  # fecha e abre por oportunidade: se o fecho falhar não se abre (o índice único rejeitava)
        try:
            sb.table("atribuicoes").update({"ate": f["ate"]}).eq("id", f["id"]).is_("ate", "null").execute()
            r["fechadas"] += 1
            sb.table("atribuicoes").insert(f["nova"]).execute()
            r["abertas"] += 1
        except Exception as e:  # só o código: a mensagem pode ter pessoas
            r["erros"] += 1
            logger.warning("atribuicoes: %s por atualizar (%s)", f["nova"]["oportunidade_ref"], getattr(e, "code", type(e).__name__))
    for i in range(0, len(p["abrir"]), _LOTE):
        lote = p["abrir"][i:i + _LOTE]
        try:
            sb.table("atribuicoes").insert(lote).execute()
            r["abertas"] += len(lote)
        except Exception as e:
            r["erros"] += len(lote)
            logger.warning("atribuicoes: lote de %d por abrir (%s)", len(lote), getattr(e, "code", type(e).__name__))
    return r
