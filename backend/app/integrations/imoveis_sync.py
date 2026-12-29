"""Upsert de imóveis vindos do eGO Real Estate para a tabela `imoveis`
(projecto secundário Supabase). Full-sync paginado sempre (ver nota em
`egorealestate.py` sobre o endpoint /Latest estar avariado do lado do eGO).
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

import httpx

from app.config import settings
from app.db.supabase_client import get_supabase
from app.integrations import egorealestate, egorealestate_crm

logger = logging.getLogger(__name__)

PAGE_SIZE = 100
_INT_SENTINEL = -2147483648  # eGO usa INT32_MIN para "sem valor" em campos int (Rooms, Floor, ...)
_BUSINESS_VENDA = {"For sale", "Venda"}
_BUSINESS_ARRENDAMENTO = {"To rent", "Arrendamento", "Aluguer"}


def _int_or_none(v):
    return None if v is None or v == _INT_SENTINEL else v


# `FeatureTags` é uma lista plana {Tag, Value} — a presença da tag é que conta,
# o Value vem vazio na maioria (ex: PROPERTY_HAS_AC).
#
# Escolher a tag certa importa: `Features` vem agrupado, e o grupo distingue o
# que o imóvel TEM ([Divisões]/[Equipamentos]/[Infraestruturas]) do que há PERTO
# ([Zona Envolvente]). Mapear a tag errada faz o A1 afirmar ao comprador que um
# imóvel tem coisas que não tem. Duas armadilhas medidas ao vivo (2026-08-12):
#   - `SWIMMING_POOLS` (4/54) é "[Zona Envolvente] Piscinas" = há piscinas na
#     zona. A piscina do imóvel é `PROPERTY_HAS_POOL` (2/54).
#   - `PROPERTY_NEAR_GARDENS` (23/54) é "[Zona Envolvente] Espaços Verdes"; o
#     jardim do imóvel é `PROPERTY_HAS_GARDEN`, "[Infraestruturas] Jardim".
#     FH2581 traz as duas ao mesmo tempo — é o caso que prova a distinção.
# `arrecadacao` e `numero` não existem em lado nenhum da Web API.
_FEATURE_BOOLS = {
    "garagem": "PROPERTY_HAS_GARAGE",
    "jardim": "PROPERTY_HAS_GARDEN",
    "estacionamento": "PROPERTY_NUM_PARKING_SPACES",
    "elevador": "PROPERTY_HAS_ELEVATOR",
    "varanda": "PROPERTY_HAS_BALCONY",
    "terraco": "PROPERTY_HAS_TERRACE",
    "ar_condicionado": "PROPERTY_HAS_AC",
    "aquecimento_central": "PROPERTY_HAS_CENTRAL_HEATING",
    "piscina": "PROPERTY_HAS_POOL",
    "vista_mar": "SEA_VIEW",
    "vista_praia": "BEACH_VIEW",
}

# `ExclusiveRegime` é binário (0/1) mas a coluna é texto e tem 4 valores vindos
# do Excel. Nos 53 imóveis que a API devolve o vocabulário bate certo (44/9),
# por isso não há perda; Co-Exclusivo/Concorrência só existem em linhas que a
# API nunca toca.
_EXCLUSIVIDADE = {0: "Regime aberto", 1: "Exclusivo"}


def _feature_tags(p: dict) -> dict[str, str]:
    return {f["Tag"]: (f.get("Value") or "") for f in (p.get("FeatureTags") or []) if f.get("Tag")}


def _angariador(p: dict) -> str | None:
    """Um agente por imóvel, role sempre `Angariador` (ID 4) — confirmado nos 54."""
    for agente in p.get("PropertyAgents") or []:
        if any(r.get("ID") == 4 for r in agente.get("Roles") or []):
            return agente.get("AgentName") or None
    return None


def _data(value: str | None) -> str | None:
    """`CreatedDate`/`LastModified` vêm ISO com hora; as colunas são `date`."""
    return value[:10] if value else None


def _gps(p: dict) -> tuple[float, float] | tuple[None, None]:
    """`GPSLat`/`GPSLon` vêm sempre preenchidos, mas só valem alguma coisa com
    `HasGPSLocation` — sem ele o eGO devolve o centróide da zona. Medido ao vivo
    (2026-08-12): 42 dos 54 imóveis têm o flag a False e partilham 10
    coordenadas, 19 deles no mesmo ponto. Marcá-los no mapa seria inventar uma
    morada que não sabemos."""
    if not p.get("HasGPSLocation"):
        return None, None
    return p.get("GPSLat"), p.get("GPSLon")


def _utc_iso(value: str | None) -> str | None:
    """eGO devolve timestamps sem offset (mas são UTC, per doc oficial)."""
    if not value:
        return None
    return value if value.endswith("Z") or "+" in value[10:] else f"{value}+00:00"


def _map_property(p: dict) -> dict:
    tags = _feature_tags(p)
    venda_preco = None
    arrendamento_preco = None
    for biz in p.get("PropertyBusiness") or []:
        prices = biz.get("Prices") or []
        valor = prices[0].get("PriceValue") if prices else None
        nome = biz.get("BusinessName")
        if nome in _BUSINESS_VENDA:
            venda_preco = valor
        elif nome in _BUSINESS_ARRENDAMENTO:
            arrendamento_preco = valor

    record = {
        "ego_id": p.get("ID"),
        "imovel_ref": p.get("Reference"),
        "natureza": p.get("Type"),
        "estado": p.get("Condition"),
        "disponibilidade": p.get("Availability"),
        "quartos": _int_or_none(p.get("Rooms")),
        "casas_banho": _int_or_none(p.get("Bathrooms")),
        "num_pisos": _int_or_none(p.get("Floors")),
        "fracao": p.get("Fraction") or None,
        "area_util": p.get("NetArea"),
        "area_bruta": p.get("GrossArea"),
        "area_terreno": p.get("LandArea"),
        "concelho": p.get("Municipality"),
        "freguesia": p.get("Parish"),
        "zona": p.get("Zone"),
        "morada": p.get("Address"),
        "codigo_postal": p.get("ZipCode"),
        "titulo": p.get("Title"),
        "descricao": p.get("Description"),
        "venda_preco": venda_preco,
        "arrendamento_preco": arrendamento_preco,
        "foto_principal": p.get("Thumbnail"),
        "fotos": [img["Thumbnail"] for img in (p.get("Images") or []) if img.get("Thumbnail")],
        "plantas": [bp["Thumbnail"] for bp in (p.get("BluePrints") or []) if bp.get("Thumbnail")],
        "video_url": next((v["VideoUrl"] for v in (p.get("Videos") or []) if v.get("VideoUrl")), None),
        "panoramic_url": p.get("MainPanoramicUrl") or None,
        # Aqui e não no `_map_extras`: sem `HasGPSLocation` o `_gps` devolve None
        # e a chave **tem** de ser escrita, senão o centróide gravado antes da
        # guarda (2026-08-12) fica para sempre. Era o caso de 40 dos 54, 19 no
        # mesmo ponto. Só vêm da API, não do Excel — nada se perde ao escrever None.
        **dict(zip(("latitude", "longitude"), _gps(p))),
        # `ExternalVirtualTours` só existe no endpoint de **detalhe** (104 campos)
        # — a listagem tem 82 e não o traz. O chamador funde o detalhe em `p`
        # antes de mapear. Sempre presente na chave (mesmo a None) para que tirar
        # a visita virtual no eGO apague o link cá: é por isto que isto vive no
        # `_map_property` e não no `_map_extras`, que filtra os nulos.
        "visita_virtual_url": next(
            (t["Url"] for t in (p.get("ExternalVirtualTours") or []) if t.get("Url")), None),
        "destaque": any(t.get("Name") == "Destaque" for t in (p.get("Tags") or [])),
        "ego_atualizado_em": _utc_iso(p.get("LastModified")),
        "data_criacao": _data(p.get("CreatedDate")),
        "data_alteracao": _data(p.get("LastModified")),
        "exclusividade": _EXCLUSIVIDADE.get(p.get("ExclusiveRegime")),
        "fonte": "egorealestate",
        "disponivel_na_api": True,
        **{col: tag in tags for col, tag in _FEATURE_BOOLS.items()},
    }

    return record


def _map_extras(p: dict) -> dict:
    """Campos que a API só traz para alguns imóveis, mas que a BD já tem
    preenchidos pelo import Excel/CRM (`conservacao`: 6/54 na API contra 42
    linhas na BD).

    Vão FORA do upsert, aplicados linha a linha, e a razão é dura: o PostgREST
    constrói um único `INSERT ... ON CONFLICT` sobre a UNIÃO das chaves de todo
    o lote. Basta um registo trazer uma chave esparsa para a coluna entrar no
    statement, e todos os outros do lote são escritos a NULL — omitir a chave
    não protege nada. Aconteceu ao vivo em 2026-08-12: 40 imóveis publicados
    perderam a coordenada num único sync. Ver `test_upsert_com_chaves_uniformes`.

    O filtro final (`if v is not None`) é o que protege o valor vindo do Excel:
    a API não sabe destes campos para a maioria dos imóveis, e escrever `None`
    apagaria o que outra fonte preencheu.

    ⚠️ **Só entra aqui o que tem outra fonte.** `latitude`/`longitude` estiveram
    nesta lista e saíram a 2026-08-18: não vêm do Excel, vêm só da API, e o
    filtro dos nulos tornava a guarda do `_gps` incapaz de **apagar** — 40
    imóveis ficaram com o centróide da zona gravado de antes de a guarda existir,
    19 deles no mesmo ponto, e nenhum sync os limpava. Passaram para o
    `_map_property`, onde a chave existe sempre e o `None` é escrito.
    """
    tags = _feature_tags(p)
    n_suites = tags.get("PROPERTY_HAS_SUITE") or ""
    # `Floor` só vem em 17/54; a tag `PROPERTY_FLOOR` cobre 19 e nunca diverge
    # do `Floor` quando ambos existem — serve de fallback.
    piso = _int_or_none(p.get("Floor"))
    piso = str(piso) if piso is not None else (tags.get("PROPERTY_FLOOR") or None)
    extras = {
        "conservacao": tags.get("FEATURE_CONDITION") or None,
        "certificacao_energetica": p.get("EnergyCertification") or None,
        "angariador": _angariador(p),
        "suites": int(n_suites) if n_suites.isdigit() else None,
        "piso": piso,
    }
    return {k: v for k, v in extras.items() if v is not None}


def _dedup_por_ref(records: list[dict]) -> dict[str, dict]:
    """`imovel_ref` é a PK real da tabela (chave partilhada com o resto do
    sistema); o upsert por `ego_id` colidiria com linhas já existentes por
    referência (ex: entradas manuais que o eGO agora também reporta). O eGO
    ocasionalmente devolve a mesma Reference em 2 propriedades — dado sujo do
    lado deles — e o Postgres não aceita ON CONFLICT duplicado no mesmo batch.

    Desempate pela data de alteração, não pela ordem da lista: a ordem do eGO é
    arbitrária e a cópia velha costuma ser a que ficou por preencher. Medido em
    `FH2460 4D` (2026-08-12) — duas propriedades com a mesma Reference, e a que
    a ordem escolhia não tinha `Floor`, gravando piso 0 num 4.º andar.
    """
    by_ref: dict[str, dict] = {}
    for r in records:
        anterior = by_ref.get(r["imovel_ref"])
        if anterior is None:
            by_ref[r["imovel_ref"]] = r
            continue
        perdedor = min(anterior, r, key=lambda x: x.get("ego_atualizado_em") or "")
        vencedor = anterior if perdedor is r else r
        logger.warning(
            "imovel_ref duplicado no batch eGO: %s (ego_id %s ignorado, fica %s por ser mais recente)",
            r["imovel_ref"], perdedor["ego_id"], vencedor["ego_id"],
        )
        by_ref[r["imovel_ref"]] = vencedor
    return by_ref


# Só erros em que o pedido **não chegou a ser processado**: um socket que o outro
# lado já fechou falha na escrita. Um timeout de leitura fica sem saber se o
# servidor aplicou a escrita, por isso não entra aqui — repeti-lo duplicaria.
_ERROS_DE_LIGACAO = (httpx.RemoteProtocolError, httpx.ConnectError)


async def _run(fn):
    """Corre uma chamada síncrona do PostgREST fora do event loop, com **uma**
    repetição em erro de ligação.

    O cliente Supabase guarda a conexão no pool, e este sync tem trechos longos
    sem lhe tocar: a validação CRM raspa o backoffice inteiro durante ~2,5 min.
    Nesse intervalo o outro lado fecha a conexão, e a chamada seguinte reutiliza
    um socket morto — `RemoteProtocolError: Server disconnected`, visto em
    produção a 2026-08-17 no insert do log, com o sync todo já feito.
    """
    loop = asyncio.get_event_loop()
    try:
        return await loop.run_in_executor(None, fn)
    except _ERROS_DE_LIGACAO as e:
        logger.warning("Ligação ao Supabase caída (%s); a repetir uma vez.", type(e).__name__)
        return await loop.run_in_executor(None, fn)


async def _existing_refs(refs: list[str]) -> set[str]:
    def _fetch():
        return get_supabase().table("imoveis").select("imovel_ref").in_("imovel_ref", refs).execute()

    resp = await _run(_fetch)
    return {r["imovel_ref"] for r in resp.data}


async def _gps_existente(refs: list[str]) -> dict[str, tuple[float, float]]:
    def _fetch():
        return get_supabase().table("imoveis").select("imovel_ref,latitude,longitude").in_("imovel_ref", refs).execute()

    resp = await _run(_fetch)
    return {r["imovel_ref"]: (r["latitude"], r["longitude"]) for r in resp.data if r["latitude"] is not None and r["longitude"] is not None}


def preservar_gps(records: list[dict], gps_atual: dict[str, tuple[float, float]]) -> int:
    """A Web API só dá GPS com `HasGPSLocation` e escreve a chave sempre (`_map_property`); sem o flag o upsert punha NULL
    e **apagava o pino que o sync da API nova (06:47, só coordenadas fiáveis) tinha preenchido**: os 24 imóveis publicados
    sem pino real enchiam às 06:47 e esvaziavam às 13:23 (23/12). Sem GPS novo da Web API, mantém-se o que a BD já tem;
    centróides já não há (limpos a 21/11), por isso o que lá está é real ou fiável. Devolve quantos registos preservou.
    Contrapartida: um pino que o eGO retire deixa de limpar a BD (a API nova só preenche vazios)."""
    n = 0
    for r in records:
        atual = gps_atual.get(r["imovel_ref"])
        if r.get("latitude") is None and r.get("longitude") is None and atual:
            r["latitude"], r["longitude"] = atual
            n += 1
    return n


async def _existing_ego_ids(disponibilidades: set[str]) -> set[int]:
    """ego_ids que **nós** achávamos publicados — `publicado = true`, e nada mais.

    A pergunta que interessa é "o que é que nós tínhamos no ar e a API deixou de
    devolver". `publicado` responde-lhe exactamente: é GENERATED e já contém
    `disponibilidade = 'Disponível' and disponivel_na_api`.

    Filtrava-se antes pelas disponibilidades **que a pull calhou trazer**, para
    não sinalizar os Reservado/Arrendado que a API pública "nunca devolve por
    definição". Essa definição caiu a 2026-08-27: o eGO tem um interruptor por
    imóvel — "publicar no site apesar de indisponível" — e a agência activou-o no
    FH2520. Bastou **um** Reservado na listagem para o filtro se alargar às 53
    linhas Reservado que temos, e 52 delas não vinham na pull: seriam marcadas
    `disponivel_na_api=False` com **51 tarefas novas** para o corretor. Nenhum
    imóvel perdia publicação (já estavam todos a `publicado=false`), mas o painel
    enchia-se de ruído. Medido contra a API real antes de mudar; com `publicado`
    o mesmo cenário dá `missing = 0`.

    O parâmetro fica na assinatura por compatibilidade com o chamador e para o
    log do sync continuar a poder registar o que a API trouxe; a filtragem já
    não depende dele.
    """
    def _fetch():
        return (
            get_supabase()
            .table("imoveis")
            .select("ego_id")
            .eq("fonte", "egorealestate")
            .eq("publicado", True)
            .not_.is_("ego_id", "null")
            .execute()
        )

    resp = await _run(_fetch)
    return {r["ego_id"] for r in resp.data}


_TAREFA_TITULO_PREFIX = "eGO deixou de publicar"


async def _fechar_tarefas_despublicado(refs: list[str]) -> None:
    """Fecha as tarefas "eGO deixou de publicar" cujos imóveis já foram
    resolvidos pela validação CRM. Sem isto acumulam-se — havia 20 pendentes a
    2026-08-14, nenhuma fechada, porque a tarefa é criada automaticamente e só
    se fechava à mão."""
    if not refs:
        return

    def _fechar():
        return (
            get_supabase()
            .table("agente_tarefas")
            .update({"estado": "concluida"})
            .eq("estado", "pendente")
            .like("titulo", f"{_TAREFA_TITULO_PREFIX}%")
            .in_("imovel_ref", refs)
            .execute()
        )

    try:
        await _run(_fechar)
    except Exception:
        logger.exception("Falha a fechar tarefas de despublicação (%s refs)", len(refs))


async def _flag_unpublished(missing_ego_ids: set[int]) -> tuple[int, list[dict], list[str]]:
    """`/v1/Properties/Latest` reporta o ID como alterado, mas `/v1/Properties`
    já não o devolve — a API só devolve imóveis publicados. Não sabemos qual o
    estado real (Por validar / Retirado / Em Prospecção), por isso não
    adivinhamos `disponibilidade`: criamos uma tarefa para o corretor confirmar
    no CRM, uma vez por imóvel. Marcamos sempre `disponivel_na_api=False`
    (independente de já existir tarefa) — é o único facto certo desta pull, e
    a coluna `publicado` (generated) depende dele para não ficar `true`
    indevidamente enquanto `disponibilidade` ainda não foi corrigida pelo CRM."""
    if not missing_ego_ids:
        return 0, [], []

    def _fetch_rows():
        return (
            get_supabase()
            .table("imoveis")
            .select("imovel_ref")
            .in_("ego_id", list(missing_ego_ids))
            .execute()
        )

    resp = await _run(_fetch_rows)
    refs = [r["imovel_ref"] for r in resp.data if r["imovel_ref"]]
    if not refs:
        return 0, [], []

    def _marcar_nao_visto():
        return get_supabase().table("imoveis").update({"disponivel_na_api": False}).in_("imovel_ref", refs).execute()

    await _run(_marcar_nao_visto)

    def _fetch_tarefas_abertas():
        return (
            get_supabase()
            .table("agente_tarefas")
            .select("imovel_ref")
            .eq("estado", "pendente")
            .like("titulo", f"{_TAREFA_TITULO_PREFIX}%")
            .in_("imovel_ref", refs)
            .execute()
        )

    resp2 = await _run(_fetch_tarefas_abertas)
    ja_sinalizados = {r["imovel_ref"] for r in resp2.data}
    novos = [ref for ref in refs if ref not in ja_sinalizados]
    if not novos:
        # Sem tarefa nova, mas os refs interessam ao chamador na mesma: e sobre
        # eles que a validacao CRM tem de correr.
        return 0, [], refs

    tarefas = [
        {
            "titulo": f"{_TAREFA_TITULO_PREFIX} — {ref}",
            "descricao": "eGO reportou alteração neste imóvel mas já não o devolve na listagem pública. Confirmar o estado real no CRM (Por validar / Retirado / Em Prospecção) e actualizar manualmente.",
            "imovel_ref": ref,
        }
        for ref in novos
    ]

    def _insert():
        return get_supabase().table("agente_tarefas").insert(tarefas).execute()

    await _run(_insert)
    detalhes = [{"imovel_ref": ref, "tipo": "nao_publicado", "descricao": "deixou de estar publicado no eGO, tarefa criada"} for ref in novos]
    return len(novos), detalhes, refs


_TAREFA_DIVERGENCIA_PREFIX = "eGO disponibilidade divergente"


async def _flag_divergencia(refs: list[str], motivo: str, tipo: str) -> list[dict]:
    """Linha marcada 'Disponível' que não aparece na lista CRM-Disponível e
    que não conseguimos reler automaticamente (sem `ego_id` conhecido, ou sem
    permissão de acesso à ficha no CRM) — sinalizar em vez de adivinhar."""
    if not refs:
        return []

    def _fetch_tarefas_abertas():
        return (
            get_supabase()
            .table("agente_tarefas")
            .select("imovel_ref")
            .eq("estado", "pendente")
            .like("titulo", f"{_TAREFA_DIVERGENCIA_PREFIX}%")
            .in_("imovel_ref", refs)
            .execute()
        )

    resp = await _run(_fetch_tarefas_abertas)
    ja_sinalizados = {r["imovel_ref"] for r in resp.data}
    novos = [ref for ref in refs if ref not in ja_sinalizados]
    if not novos:
        return []

    tarefas = [
        {
            "titulo": f"{_TAREFA_DIVERGENCIA_PREFIX} — {ref}",
            "descricao": f"Marcado 'Disponível' no Supabase mas não aparece na lista de Disponíveis do CRM. {motivo} Confirmar manualmente no CRM.",
            "imovel_ref": ref,
        }
        for ref in novos
    ]

    def _insert():
        return get_supabase().table("agente_tarefas").insert(tarefas).execute()

    await _run(_insert)
    return [{"imovel_ref": ref, "tipo": tipo, "descricao": "tarefa criada"} for ref in novos]


async def validar_disponibilidade_crm(
    apenas_refs: set[str] | None = None,
) -> tuple[int, list[dict]]:
    """Cruza o backoffice autenticado do eGO (visibilidade total, incl.
    imóveis nunca publicados) com a tabela `imoveis`. Ao contrário da Web API
    pública, aqui o valor de `disponibilidade` é conhecido com certeza, por
    isso corrige-se directamente em vez de só sinalizar. Três sub-casos:
    1) CRM diz Disponível, sem linha local → cria linha nova (fetch_detail).
    2) CRM diz X, linha local diz outra coisa → corrige directamente.
    3) Linha local diz Disponível, CRM não a lista como Disponível → relê o
       estado real via fetch_detail (se soubermos o ego_id) e corrige.

    `apenas_refs` restringe **tudo** a esse conjunto e desliga o Caso 1. É o
    modo que o sync da Web API usa para os imóveis que a API deixou de devolver:
    sobre esses a API não tem opinião nenhuma, por isso o CRM pode corrigir sem
    contrariar nada — que era exactamente a razão de a validação completa ter
    saído do cron (sobrepunha estados que a API pública já confirmava, caso
    `FH2483_A`; ver `docs/decisoes.md`).

    Restringir tem de valer para as consultas locais também: o Caso 3 considera
    "stale" tudo o que diga Disponível e não esteja na lista CRM-Disponível, e
    com `crm_items` filtrado sem filtrar o lado local marcaria os 53 publicados
    como stale de uma vez.
    """
    if not settings.egorealestate_crm_username or not settings.egorealestate_crm_password:
        return 0, []

    detalhes: list[dict] = []

    async with egorealestate_crm.authenticated_client() as client:
        await egorealestate_crm._login(client)
        crm_items = await egorealestate_crm.fetch_all(client)
        if apenas_refs is not None:
            crm_items = [i for i in crm_items if i.get("imovel_ref") in apenas_refs]
        elif not crm_items:
            # Sem escopo, lista vazia é sinal de o backoffice ter falhado, não
            # de não haver imóveis — abortar antes de o Caso 3 marcar tudo.
            # Com escopo, vazio é normal: um imóvel vendido não aparece em
            # `fetch_all` (`_STATUS_CODES` não inclui Vendido) e é precisamente
            # o Caso 3, via `fetch_detail`, que descobre o estado real.
            return 0, []

        # Calculado ANTES do dedup abaixo: se uma referência duplicada tem uma
        # cópia Disponível e outra copia noutro estado, ainda conta como
        # Disponível para os Casos 1/3 — só a Caso 2 (update de 1 linha) é
        # que só pode aplicar um dos dois, daí o dedup ser só para essa parte.
        crm_disponiveis_refs = {i["imovel_ref"] for i in crm_items if i["imovel_ref"] and i["crm_disponibilidade"] == "Disponível"}

        # O eGO por vezes devolve a mesma Reference em 2 propriedades distintas
        # (mesmo problema já conhecido do upsert da Web API, ver sync_egorealestate_api)
        # — a nossa tabela só tem uma linha por imovel_ref, por isso mantemos só a
        # última ocorrência em vez de aplicar as duas (evitaria oscilar a cada run).
        by_ref: dict[str, dict] = {}
        for i in crm_items:
            if not i["imovel_ref"]:
                continue
            if i["imovel_ref"] in by_ref and by_ref[i["imovel_ref"]] != i:
                logger.warning("imovel_ref duplicado no CRM eGO: %s (ego_id %s ignorado)", i["imovel_ref"], by_ref[i["imovel_ref"]]["ego_id"])
            by_ref[i["imovel_ref"]] = i
        crm_items = list(by_ref.values())
        refs = list(by_ref)

        def _fetch_existentes():
            return (
                get_supabase()
                .table("imoveis")
                .select("imovel_ref,disponibilidade,ego_id,fonte")
                .in_("imovel_ref", refs)
                .execute()
            )

        resp = await _run(_fetch_existentes)
        existentes = {r["imovel_ref"]: r for r in resp.data}

        # Caso 2: linha já existe, corrigir directamente se divergir.
        updates = []
        for item in crm_items:
            atual = existentes.get(item["imovel_ref"])
            if not atual:
                continue
            muda_disponibilidade = atual["disponibilidade"] != item["crm_disponibilidade"]
            muda_ego_id = atual["ego_id"] is None and item["ego_id"] is not None
            muda_fonte = atual["fonte"] in ("manual", "csv") and item["ego_id"] is not None
            if not (muda_disponibilidade or muda_ego_id or muda_fonte):
                continue
            update = {"imovel_ref": item["imovel_ref"], "disponibilidade": item["crm_disponibilidade"]}
            alteracoes = {}
            if muda_disponibilidade:
                alteracoes["disponibilidade"] = {"de": atual["disponibilidade"], "para": item["crm_disponibilidade"]}
            if muda_ego_id:
                update["ego_id"] = item["ego_id"]
                alteracoes["ego_id"] = {"de": atual["ego_id"], "para": item["ego_id"]}
            if muda_fonte:
                update["fonte"] = "egorealestate"
                alteracoes["fonte"] = {"de": atual["fonte"], "para": "egorealestate"}
            updates.append(update)
            detalhes.append({"imovel_ref": item["imovel_ref"], "tipo": "corrigido_crm", "alteracoes": alteracoes})

        if updates:
            def _apply_updates():
                for u in updates:
                    get_supabase().table("imoveis").update(u).eq("imovel_ref", u["imovel_ref"]).execute()

            await _run(_apply_updates)

        # Caso 1: CRM diz Disponível, sem linha local — criar.
        # Desligado quando há escopo: essa chamada existe para corrigir o que já
        # existe, não para importar imóveis novos pela porta das traseiras.
        criados = []
        for item in crm_items if apenas_refs is None else []:
            if item["imovel_ref"] not in crm_disponiveis_refs or existentes.get(item["imovel_ref"]) or not item["ego_id"]:
                continue
            detail = await egorealestate_crm.fetch_detail(client, item["ego_id"])
            if not detail or not detail["imovel_ref"]:
                continue
            criados.append(detail)
            detalhes.append({"imovel_ref": detail["imovel_ref"], "tipo": "criado_crm"})

        if criados:
            def _insert_criados():
                return get_supabase().table("imoveis").insert(criados).execute()

            await _run(_insert_criados)

        # Caso 3: linha local diz Disponível mas não está na lista CRM-Disponível.
        def _fetch_disponiveis_locais():
            q = (
                get_supabase()
                .table("imoveis")
                .select("imovel_ref,ego_id")
                .eq("disponibilidade", "Disponível")
            )
            if apenas_refs is not None:
                q = q.in_("imovel_ref", list(apenas_refs))
            return q.execute()

        resp_disp = await _run(_fetch_disponiveis_locais)
        stale = [r for r in resp_disp.data if r["imovel_ref"] not in crm_disponiveis_refs]

        sem_ego_id = [r["imovel_ref"] for r in stale if not r["ego_id"]]
        detalhes.extend(await _flag_divergencia(
            sem_ego_id, "Nunca foi ligado a um ego_id para reler o estado real automaticamente.", "divergencia_sem_ego_id",
        ))

        sem_acesso: list[str] = []
        corrigidos_stale = 0
        for row in stale:
            if not row["ego_id"]:
                continue
            detail = await egorealestate_crm.fetch_detail(client, row["ego_id"])
            if not detail or not detail.get("disponibilidade"):
                # ego_id conhecido mas devolve "Você não pode consultar este
                # imóvel..." — confirmado ao vivo (caso FH2491F, e depois
                # reconfirmado em massa 2026-07-23 nas 6 refs Panoramic
                # Pool/FH2479C) que a causa mais comum é o ego_id estar
                # desactualizado (imóvel recriado no eGO com novo ID), não
                # permissão real. `find_by_ref` (endpoint de pesquisa livre,
                # campo `FreeText`, sem filtro de status) reencontra o ego_id
                # novo pela referência — se devolver correspondência exacta,
                # o valor é tão certo como o resto desta função (Casos 1/2),
                # por isso corrige-se directamente em vez de só sinalizar.
                encontrado = await egorealestate_crm.find_by_ref(client, row["imovel_ref"])
                if not encontrado:
                    sem_acesso.append(row["imovel_ref"])
                    continue
                novo_valor = encontrado["crm_disponibilidade"]

                def _apply_reencontrado(ref=row["imovel_ref"], valor=novo_valor, ego_id=encontrado["ego_id"]):
                    get_supabase().table("imoveis").update({"disponibilidade": valor, "ego_id": ego_id}).eq("imovel_ref", ref).execute()

                await _run(_apply_reencontrado)
                corrigidos_stale += 1
                detalhes.append({
                    "imovel_ref": row["imovel_ref"], "tipo": "corrigido_crm",
                    "alteracoes": {
                        "disponibilidade": {"de": "Disponível", "para": novo_valor},
                        "ego_id": {"de": row["ego_id"], "para": encontrado["ego_id"]},
                    },
                })
                continue
            if detail["disponibilidade"] == "Disponível":
                continue
            novo_valor = detail["disponibilidade"]

            def _apply_stale(ref=row["imovel_ref"], valor=novo_valor):
                get_supabase().table("imoveis").update({"disponibilidade": valor}).eq("imovel_ref", ref).execute()

            await _run(_apply_stale)
            corrigidos_stale += 1
            detalhes.append({
                "imovel_ref": row["imovel_ref"], "tipo": "corrigido_crm",
                "alteracoes": {"disponibilidade": {"de": "Disponível", "para": novo_valor}},
            })

        detalhes.extend(await _flag_divergencia(
            sem_acesso,
            "O ego_id guardado já não dá acesso à ficha no CRM — provavelmente desactualizado (imóvel recriado com novo ID no eGO), possivelmente também permissão restrita a outro agente. Confirmar a referência real no CRM e actualizar o ego_id manualmente se necessário.",
            "divergencia_sem_acesso",
        ))

    total = len(updates) + len(criados) + corrigidos_stale
    return total, detalhes


# ── Todos os estados, pela API nova (pedido #45, `docs/fases/imoveis-todos-os-estados-plano.md`) ──────────────────────

# `realestateStatusId` do eGO → `imoveis.disponibilidade` (confirmado pelos 5 159 imóveis de 25/10)
ESTADO_IMOVEL = {2: "Disponível", 3: "Vendido", 4: "Reservado", 5: "Arrendado", 7: "Em Prospecção", 8: "Retirado", 9: "Por validar"}
_NEGOCIO_VENDA, _NEGOCIO_ARRENDAMENTO = 1, 2  # `businesses[].businessTypeId`
_LOTE_INSERT = 200
_MAX_ESCRITAS = 500  # UPDATE linha a linha: o cron tem limite de tempo; o resto fica para a volta seguinte (primeiro o que muda estado ou angariador)


def _lisboa_para_utc(valor: str | None) -> str | None:
    """`lastUpdate` da API nova vem na hora de Lisboa, sem offset (ao contrário da Web API, que é UTC)."""
    if not valor:
        return None
    from zoneinfo import ZoneInfo

    return datetime.fromisoformat(valor).replace(tzinfo=ZoneInfo("Europe/Lisbon")).astimezone(timezone.utc).isoformat()


def _preco_do_negocio(item: dict, tipo: int) -> float | None:
    for b in item.get("businesses") or []:
        if b.get("businessTypeId") == tipo:
            for p in b.get("prices") or []:
                if p.get("value"):
                    return float(p["value"])
    return None


def _inteiro(v):
    """Rooms/Bathrooms: o eGO manda INT32_MIN (ou None) para «sem valor»."""
    return v if isinstance(v, int) and v != _INT_SENTINEL and v >= 0 else None


def nomes_por_broker(api: dict[str, dict], existentes: dict[str, dict]) -> dict[int, str]:
    """`{brokerId do eGO: nome do angariador}`, tirado dos imóveis que já têm angariador (a API nova só dá o id).
    Confirmado a 10/11: o `brokerId` bate com o nome em 4 213 de 4 218 imóveis (o `securityUserId` NÃO: é quem criou
    o registo). Vale o nome mais frequente por id, tal como o eGO o escreve (`profiles.ego_responsavel`).
    ponytail: um angariador que ainda não tem nenhum imóvel com nome fica por resolver; GetEmployee daria o nome."""
    contagem: dict[int, dict[str, int]] = {}
    for ref, linha in existentes.items():
        nome = (linha.get("angariador") or "").strip()
        bid = (api.get(ref) or {}).get("brokerId")
        if nome and bid:
            contagem.setdefault(bid, {}).setdefault(nome, 0)
            contagem[bid][nome] += 1
    return {bid: max(c, key=c.get) for bid, c in contagem.items()}


_EMOJIS = re.compile("[\U0001F000-\U0001FAFF←-⇿•⌚-⏿■-◿☀-➿⤀-⥿⬀-⯿️‍⃣]+")


def sem_emojis(texto: str | None) -> str | None:
    """Título e descrição sem emojis, como a Web API os dava e o site os mostra (decisão de 21/12: a API nova traz o
    texto cru do consultor; medido nos 46 publicados, iguais a menos dos símbolos e dos travessões). `m²`, `€`, `º` e acentos ficam."""
    if not texto:
        return None
    texto = texto.replace("–", "-").replace("—", "")  # a Web API também troca – por - e tira —
    limpo = re.sub(r"[ \t]{2,}", " ", _EMOJIS.sub("", texto))
    return re.sub(r" *\n *", "\n", limpo).strip() or None


def mapear_imovel_novo(item: dict, nomes: dict[int, str] | None = None) -> dict:
    """Linha nova para `imoveis`. **Sempre as mesmas chaves** (o upsert por lotes do PostgREST escreve NULL em tudo o
    que falta a algum registo) e `disponivel_na_api=False`: a coluna `publicado` é GENERATED e um Disponível com preço
    e `disponivel_na_api` verdadeiro apareceria no site sem estar publicado (o APA_5495 é Disponível a 100 000 €)."""
    def pt(campo):  # `name` e `description` vêm por língua: {"PT-PT": ...}
        v = item.get(campo)
        return sem_emojis(v.get("PT-PT") if isinstance(v, dict) else v)

    titulo = pt("name")
    return {
        "imovel_ref": item["reference"].strip(),
        "disponibilidade": ESTADO_IMOVEL[item["realestateStatusId"]],
        "fonte": "egorealestate",
        "disponivel_na_api": False,
        "ego_atualizado_em": _lisboa_para_utc(item.get("lastUpdate")),
        "data_criacao": _data(item.get("createDate")),
        "data_alteracao": _data(item.get("lastUpdate")),
        "titulo": titulo,
        "descricao": pt("description"),
        "quartos": _inteiro(item.get("rooms")),
        "casas_banho": _inteiro(item.get("bathrooms")),
        "area_util": item.get("nettArea") or None,
        "area_bruta": item.get("grossArea") or None,
        "area_terreno": item.get("landArea") or None,
        "venda_preco": _preco_do_negocio(item, _NEGOCIO_VENDA),
        "arrendamento_preco": _preco_do_negocio(item, _NEGOCIO_ARRENDAMENTO),
        "angariador": (nomes or {}).get(item.get("brokerId")),
    }


_SITE_WEBSITE_ID = 8662  # o nosso site (figueirahome.pt) nos `portals` da API nova


def no_site(item: dict) -> bool:
    """O imóvel está marcado para o nosso site no eGO: `portals` com o `websiteId` do site. Validado a 21/11: com
    Disponível + preço dá exatamente os 49 `publicado` e todos os 53 que a Web API devolve têm este website."""
    return any(isinstance(p, dict) and p.get("websiteId") == _SITE_WEBSITE_ID for p in item.get("portals") or [])


# Na API nova a varanda e o terraço trazem às vezes só as tags `BALCONY`/`TERRACE` (features «Varandas» 275 e «Terraço» 269, `PROPERTY_BOOL_*`)
# e não as `PROPERTY_HAS_*` que a Web API dava: com só estas, FH2482, FH2494 e FH2546 perdiam a varanda ou o terraço (medido a 23/12).
_TAGS_API_NOVA = {"varanda": {"PROPERTY_HAS_BALCONY", "BALCONY"}, "terraco": {"PROPERTY_HAS_TERRACE", "TERRACE"}}


def tags_por_feature(lista_features: list[dict]) -> dict[int, set[str]]:
    """`ListFeature` → {featureId: tags}; o campo `tag` separa várias com `;`."""
    return {f["id"]: set((f.get("tag") or "").split(";")) for f in lista_features}


def caracteristicas_da_api_nova(item: dict, tag_de: dict[int, set[str]]) -> dict[str, bool]:
    """Os 11 booleanos de `_FEATURE_BOOLS` a partir das `features` do imóvel na API nova (para o corte da Web API; ainda não
    ligado a nenhum sync). Todas as colunas saem sempre, a `False` quando a feature falta, como na Web API."""
    tags: set[str] = set()
    for f in item.get("features") or []:
        tags |= tag_de.get(f.get("featureId"), set())
    return {col: bool(tags & _TAGS_API_NOVA.get(col, {tag})) for col, tag in _FEATURE_BOOLS.items()}


_NIVEIS_LOCALIZACAO = (("concelho", "level3"), ("freguesia", "level4"), ("zona", "level5"))


def localizacao_da_api_nova(local: dict, nome_de) -> dict[str, str | None]:
    """Concelho, freguesia e zona de um imóvel na API nova. `local` = o registo de `ListLocationById` do `locationId` do
    imóvel (`level3`/`level4`/`level5` são ids de concelho, freguesia e zona; `level5` vem vazio sem zona) e `nome_de(id)`
    resolve o nome pelo mesmo endpoint (`ego_api.localizacao`). Medido a 23/12: igual à Web API nos 45 publicados.
    Ainda não ligado a nenhum sync (corte da Web API)."""
    return {campo: (nome_de(local[nivel]) if local.get(nivel) else None) for campo, nivel in _NIVEIS_LOCALIZACAO}


def planear_imoveis_todos(api: dict[str, dict], existentes: dict[str, dict], site_fiavel: bool | None = None) -> dict:
    """Decide o que fazer, sem tocar na BD (serve ao `dry`). `api` e `existentes` vão por `imovel_ref`.

    - novo → insere (`disponivel_na_api=False`);
    - existente que a Web API vê (`disponivel_na_api` e não `manual`) → se o estado ou o «no site» do eGO diferem,
      atualiza `disponibilidade`, `disponivel_na_api` (= `no_site`) e `ego_atualizado_em`; o resto (angariador) é da Web API;
    - o resto, `fonte='manual'` incluída (carga antiga, sem edição à mão; 25/11) → atualiza `disponibilidade`,
      `ego_atualizado_em` e `disponivel_na_api` se mudaram, e põe o `angariador` do eGO se o nome for outro.
      Nos `manual` a flag herdada (4 000 a `true`) não quer dizer «a Web API mantém»: só o eGO a corrige.
    `publicado` é GENERATED (Disponível + preço + `disponivel_na_api`): com o `disponivel_na_api` vindo do `portals`,
    um imóvel Disponível mas fora do site (FH2574) fica Disponível e não publicado. Se nenhum imóvel da API traz o
    site (resposta estragada), `disponivel_na_api` não se mexe."""
    nomes = nomes_por_broker(api, existentes)
    if site_fiavel is None:  # numa leitura parcial (incremental) pode não haver nenhum imóvel no site sem a resposta estar estragada
        site_fiavel = any(no_site(i) for i in api.values())
    plano = {"inserir": [], "atualizar": [], "divergencias_web_api": [], "desconhecidos": 0}
    for ref, item in api.items():
        estado = ESTADO_IMOVEL.get(item.get("realestateStatusId"))
        if estado is None:
            plano["desconhecidos"] += 1
            continue
        atual = existentes.get(ref)
        if atual is None:
            plano["inserir"].append(mapear_imovel_novo(item, nomes))
            continue
        diverge = atual.get("disponibilidade") != estado
        flag = bool(atual.get("disponivel_na_api"))
        web = flag and atual.get("fonte") != "manual"
        flag_muda = site_fiavel and no_site(item) != flag
        if web and diverge:
            plano["divergencias_web_api"].append({"imovel_ref": ref, "no_supabase": atual.get("disponibilidade"), "no_ego": estado})
        novo_em = _lisboa_para_utc(item.get("lastUpdate"))
        mais_recente = bool(novo_em and (not atual.get("ego_atualizado_em") or novo_em > str(atual["ego_atualizado_em"])))
        nome = None if web else nomes.get(item.get("brokerId"))
        if nome == (atual.get("angariador") or "").strip():
            nome = None
        if diverge or flag_muda or nome or (mais_recente and not web):
            valores = {"disponibilidade": estado}
            if novo_em:
                valores["ego_atualizado_em"] = novo_em
            if flag_muda:
                valores["disponivel_na_api"] = no_site(item)
            if nome:
                valores["angariador"] = nome
            plano["atualizar"].append((ref, valores))
    return plano


# ── Fase 1b: morada completa e GPS pela API nova (`docs/fases/imoveis-so-api-nova-plano.md`) ──────────────────────────

_GRUPO_MAX_MESMA_RUA = 9  # a partir de 10 imóveis na mesma coordenada é o centróide da zona (medido a 21/11)


def _rua(address: str | None) -> str:
    """Só a rua, para comparar: «Rua do Pinhal» e «Rua do Pinhal, Buarcos…» são o mesmo sítio."""
    import re
    import unicodedata

    s = unicodedata.normalize("NFKD", (address or "").split(",")[0].split("\n")[0])
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", re.sub(r"\d+|n[ºo°]\.?", " ", s)).strip()


def gps_fiavel(api: dict[str, dict]) -> dict[str, tuple[float, float]]:
    """`{ref: (lat, lon)}` das coordenadas que são pino e não centróide: **única**, ou partilhada por 2 a 9 imóveis da
    mesma rua (frações do mesmo prédio). 10 ou mais, ou 2 a 9 de ruas diferentes: não entram.
    ponytail: heurística medida contra 24 pinos reais (21/11), não prova; o pino afinado no eGO é a fonte."""
    grupos: dict[tuple[float, float], list[str]] = {}
    for ref, item in api.items():
        lat, lon = item.get("gpsLat"), item.get("gpsLon")
        if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and (lat or lon):
            grupos.setdefault((round(lat, 5), round(lon, 5)), []).append(ref)
    fiaveis = {}
    for ponto, refs in grupos.items():
        mesma_rua = len(refs) == 1 or (
            len(refs) <= _GRUPO_MAX_MESMA_RUA
            and len({_rua(api[r].get("address")) for r in refs}) == 1 and _rua(api[refs[0]].get("address")))
        if mesma_rua:
            for r in refs:
                fiaveis[r] = (api[r]["gpsLat"], api[r]["gpsLon"])
    return fiaveis


_CAMPOS_MORADA = (("morada", "address"), ("codigo_postal", "zipCode"), ("numero", "buildingNumber"),
                  ("piso", "floor"), ("fracao", "fraction"))  # (coluna de `imoveis`, chave da API nova): 1:1, 0 conflitos a 21/11


def _vazio(v) -> bool:
    return v is None or not str(v).strip()


def planear_morada_gps(api: dict[str, dict], existentes: dict[str, dict]) -> dict:
    """Fase 1b. **Só preenche campos vazios** (também em `fonte='manual'`; nunca troca o que lá está). `valores` =
    `{ref: {coluna: valor}}`; o resto são contagens para o dry-run. O GPS «a alterar» (pino afinado no eGO depois da
    nossa cópia) só é contado, não se escreve."""
    fiaveis = gps_fiavel(api)
    r = {"valores": {}, "no_ego_e_bd": 0, "preencher": {c: 0 for c, _ in _CAMPOS_MORADA} | {"gps": 0},
         "gps_igual": 0, "gps_a_alterar": [], "gps_recusado_centroide": 0}
    for ref, item in api.items():
        atual = existentes.get(ref)
        if atual is None:
            continue
        r["no_ego_e_bd"] += 1
        v = {}
        for coluna, chave in _CAMPOS_MORADA:
            novo = " ".join(str("" if item.get(chave) is None else item[chave]).split())  # 0 = rés-do-chão, não é vazio
            if novo and _vazio(atual.get(coluna)):
                v[coluna] = novo
        if item.get("gpsLat") and ref not in fiaveis:
            r["gps_recusado_centroide"] += 1
        elif ref in fiaveis:
            lat, lon = fiaveis[ref]
            if atual.get("latitude") is None and atual.get("longitude") is None:
                v["latitude"], v["longitude"] = lat, lon
            elif round(float(atual["latitude"] or 0), 5) == round(lat, 5) and round(float(atual["longitude"] or 0), 5) == round(lon, 5):
                r["gps_igual"] += 1
            else:
                r["gps_a_alterar"].append(ref)
        for c in v:
            if c != "longitude":
                r["preencher"]["gps" if c == "latitude" else c] += 1
        if v:
            r["valores"][ref] = v
    return r


async def sync_morada_gps(origem: str = "manual", dry: bool = True, api: dict[str, dict] | None = None,
                         registar: bool = True) -> dict:
    """Preenche morada, código postal, número, piso, fração e GPS vazios em `imoveis` a partir da API nova.
    `dry=True` por omissão: só conta. Cada coluna escreve-se com a condição «ainda vazia» (se alguém a preencheu
    entretanto, não se escreve por cima)."""
    from app.integrations import ego_api

    if api is None:  # o sync diário de todos os estados passa a lista que já leu
        api = ego_api.um_por_referencia(await _run(ego_api.todos_os_imoveis))
    cols = ",".join(["imovel_ref", "latitude", "longitude"] + [c for c, _ in _CAMPOS_MORADA])

    def _ler():
        linhas, inicio = [], 0
        while True:
            lote = get_supabase().table("imoveis").select(cols).range(inicio, inicio + 999).execute().data
            linhas += lote
            inicio += 1000
            if len(lote) < 1000:
                return linhas

    existentes = {x["imovel_ref"]: x for x in await _run(_ler)}
    plano = planear_morada_gps(api, existentes)
    valores = plano.pop("valores")
    resumo = {"dry": dry, "imoveis_a_atualizar": len(valores), **plano, "gps_a_alterar": len(plano["gps_a_alterar"]),
              "atualizados": 0, "erros": 0}
    if not dry:
        for ref, v in valores.items():
            try:
                for coluna, valor in v.items():
                    if coluna == "longitude":
                        continue
                    campos = {"latitude": v["latitude"], "longitude": v["longitude"]} if coluna == "latitude" else {coluna: valor}
                    q = get_supabase().table("imoveis").update(campos).eq("imovel_ref", ref)
                    q = q.is_("latitude", "null") if coluna == "latitude" else q.or_(f"{coluna}.is.null,{coluna}.eq.")
                    await _run(q.execute)
                resumo["atualizados"] += 1
            except Exception:
                logger.exception("Falha a preencher morada/GPS de %s", ref)
                resumo["erros"] += 1
        if registar:  # no sync diário o resumo vai dentro do log dele
            await _log_execucao("egorealestate_morada_gps", resumo, [], origem)
    return resumo


_FEATURE_ANO_CONSTRUCAO = 335  # característica «Ano de construção» do eGO: vem como data (`1997-11-07 12:00:00`)
_PERIODICIDADE_MENSAL = 1  # confirmado pela ficha do portal; o código 3 não está decifrado, não se grava (#52)
_CAMPOS_FICHA = ("imi_valor", "condominio_valor", "condominio_periodicidade", "ano_construcao")


def _numero_positivo(v) -> float | None:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def valores_da_ficha(item: dict) -> dict:
    """IMI, condomínio, periodicidade e ano do prédio de um registo da API nova. Só devolve o que tem valor válido."""
    v = {}
    if (imi := _numero_positivo(item.get("imi"))) is not None:
        v["imi_valor"] = imi
    if (cond := _numero_positivo(item.get("condominiumPrice"))) is not None:
        v["condominio_valor"] = cond
    if item.get("condominiumPeriodicity") == _PERIODICIDADE_MENSAL:
        v["condominio_periodicidade"] = _PERIODICIDADE_MENSAL
    for f in item.get("features") or []:
        if f.get("featureId") == _FEATURE_ANO_CONSTRUCAO:
            m = re.match(r"(\d{4})", str(f.get("value") or ""))
            if m and 1800 <= int(m.group(1)) <= datetime.now().year + 2:
                v["ano_construcao"] = int(m.group(1))
            break
    return v


def planear_ficha(api: dict[str, dict], existentes: dict[str, dict]) -> dict:
    """Pedido #52. **Só preenche campos vazios** (também em `fonte='manual'`; nunca troca o que lá está). `valores` =
    `{ref: {coluna: valor}}`; `diferem` conta os campos em que a BD tem outro valor (não se escrevem)."""
    r = {"valores": {}, "no_ego_e_bd": 0, "preencher": {c: 0 for c in _CAMPOS_FICHA}, "diferem": 0}
    for ref, item in api.items():
        atual = existentes.get(ref)
        if atual is None:
            continue
        r["no_ego_e_bd"] += 1
        v = {}
        for coluna, valor in valores_da_ficha(item).items():
            if atual.get(coluna) is None:
                v[coluna] = valor
                r["preencher"][coluna] += 1
            elif float(atual[coluna]) != float(valor):
                r["diferem"] += 1
        if v:
            r["valores"][ref] = v
    return r


async def sync_ficha(origem: str = "manual", dry: bool = True, api: dict[str, dict] | None = None,
                     registar: bool = True, refs: list[str] | None = None) -> dict:
    """Pedido #52: preenche IMI, condomínio, periodicidade (só mensal) e ano de construção vazios em `imoveis` a partir
    da API nova. `dry=True` por omissão. Cada coluna escreve-se com a condição «ainda vazia». `refs` restringe a leitura
    da BD (o incremental só tem uns poucos imóveis)."""
    from app.integrations import ego_api

    if api is None:
        api = ego_api.um_por_referencia(await _run(ego_api.todos_os_imoveis))
    cols = ",".join(["imovel_ref", *_CAMPOS_FICHA])

    def _ler():
        linhas = []
        if refs is not None:
            for i in range(0, len(refs), 200):
                linhas += get_supabase().table("imoveis").select(cols).in_("imovel_ref", refs[i:i + 200]).execute().data
            return linhas
        inicio = 0
        while True:
            lote = get_supabase().table("imoveis").select(cols).range(inicio, inicio + 999).execute().data
            linhas += lote
            inicio += 1000
            if len(lote) < 1000:
                return linhas

    existentes = {x["imovel_ref"]: x for x in await _run(_ler)}
    plano = planear_ficha(api, existentes)
    valores = plano.pop("valores")
    resumo = {"dry": dry, "imoveis_a_atualizar": len(valores), **plano, "atualizados": 0, "erros": 0}
    if not dry:
        for ref, v in valores.items():
            try:
                for coluna, valor in v.items():
                    await _run(get_supabase().table("imoveis").update({coluna: valor}).eq("imovel_ref", ref).is_(coluna, "null").execute)
                resumo["atualizados"] += 1
            except Exception:
                logger.exception("Falha a preencher a ficha de %s", ref)
                resumo["erros"] += 1
        if registar:
            await _log_execucao("egorealestate_ficha", resumo, [], origem)
    return resumo


# ── Corte da Web API: características e localização pela API nova (`docs/fases/imoveis-so-api-nova-plano.md`, Fase 2) ──

_COLS_FEATURES = tuple(_FEATURE_BOOLS)
_COLS_LOCALIZACAO = tuple(c for c, _ in _NIVEIS_LOCALIZACAO)


def planear_campos_api_nova(api: dict[str, dict], existentes: dict[str, dict], tag_de: dict[int, set[str]], localizacao_de) -> dict[str, dict]:
    """`{ref: {coluna: valor}}` só com o que difere. Vale para os imóveis do site (`disponivel_na_api`) que não são `fonte='manual'`,
    os que a Web API escrevia; os outros não têm quem os leia.

    Regra para linhas existentes (decidida a 29/12; medido 0 diferenças nos 45 publicados):
    - as 11 características são booleanas e a API nova ganha, também a `False` (uma varanda tirada no eGO tira-se aqui);
    - concelho, freguesia e zona só se escrevem com valor: **nunca um vazio por cima de um texto** (a zona vem vazia quando o
      eGO não a tem, e a BD pode tê-la; mesma lição do GPS, `preservar_gps`). Letras maiúsculas/minúsculas iguais não contam.
    Nunca toca em `latitude`/`longitude` (GPS: Fase 1b só preenche vazios)."""
    plano: dict[str, dict] = {}
    for ref, item in api.items():
        atual = existentes.get(ref)
        if atual is None or not atual.get("disponivel_na_api") or atual.get("fonte") == "manual":
            continue
        v = {c: b for c, b in caracteristicas_da_api_nova(item, tag_de).items() if bool(atual.get(c)) != b}
        for campo, nome in localizacao_de(item).items():
            if nome and (atual.get(campo) or "").strip().lower() != nome.strip().lower():
                v[campo] = nome
        if v:
            plano[ref] = v
    return plano


def _localizacao_de_com_cache(ego_api):
    """`item → {concelho, freguesia, zona}` com cache por `locationId` e por id de nível (poucas zonas distintas: 3 pedidos cada)."""
    niveis: dict[int, dict] = {}
    nomes: dict[int, str | None] = {}

    def nome_de(i):
        if i not in nomes:
            nomes[i] = ego_api._com_espera(lambda: ego_api.localizacao(i))[0]
        return nomes[i]

    def de(item):
        lid = item.get("locationId")
        if not lid:
            return dict.fromkeys(_COLS_LOCALIZACAO)
        if lid not in niveis:
            niveis[lid] = ego_api._com_espera(lambda: ego_api.niveis_da_localizacao(lid))
        return localizacao_da_api_nova(niveis[lid], nome_de)

    return de


async def sync_campos_api_nova(origem: str = "manual", dry: bool = True, api: dict[str, dict] | None = None,
                               registar: bool = True) -> dict:
    """Grava características e localização dos imóveis do site a partir da API nova (o que o `sync-imoveis-manha`/`tarde` da Web
    API ainda escreve). `dry=True` por omissão: só conta. `api` restringe a leitura (o incremental passa os poucos alterados)."""
    from app.integrations import ego_api

    if api is None:
        api = ego_api.um_por_referencia(await _run(ego_api.todos_os_imoveis))
    cols = ",".join(["imovel_ref", "fonte", "disponivel_na_api", *_COLS_FEATURES, *_COLS_LOCALIZACAO])

    def _ler():
        linhas, inicio = [], 0
        while True:
            lote = (get_supabase().table("imoveis").select(cols).eq("disponivel_na_api", True)
                    .range(inicio, inicio + 999).execute().data)
            linhas += lote
            inicio += 1000
            if len(lote) < 1000:
                return linhas

    existentes = {x["imovel_ref"]: x for x in await _run(_ler)}
    visiveis = {r: i for r, i in api.items() if r in existentes}
    if not visiveis:
        return {"dry": dry, "imoveis_a_atualizar": 0, "por_campo": {}, "atualizados": 0, "erros": 0}
    tag_de = tags_por_feature(await _run(ego_api.lista_de_features))
    plano = await _run(lambda: planear_campos_api_nova(visiveis, existentes, tag_de, _localizacao_de_com_cache(ego_api)))
    por_campo: dict[str, int] = {}
    for v in plano.values():
        for c in v:
            por_campo[c] = por_campo.get(c, 0) + 1
    resumo = {"dry": dry, "imoveis_a_atualizar": len(plano), "por_campo": por_campo, "atualizados": 0, "erros": 0}
    if not dry:
        for ref, v in plano.items():
            try:
                await _run(get_supabase().table("imoveis").update(v).eq("imovel_ref", ref).execute)
                resumo["atualizados"] += 1
            except Exception:
                logger.exception("Falha a gravar características/localização de %s", ref)
                resumo["erros"] += 1
        if registar:
            await _log_execucao("egorealestate_campos_api_nova", resumo, [], origem)
    return resumo


async def _campos_api_nova_no_sync(origem: str, dry: bool, api: dict[str, dict]) -> dict:
    """Ligação aos syncs de todos os estados e incremental: com `IMOVEIS_CAMPOS_API_NOVA` vazio só conta (dry-run no resumo);
    uma falha aqui não derruba o sync que já correu."""
    try:
        r = await sync_campos_api_nova(origem, dry or not settings.imoveis_campos_api_nova, api, registar=False)
        return {k: r[k] for k in ("dry", "imoveis_a_atualizar", "por_campo", "atualizados", "erros")}
    except Exception as e:
        logger.exception("Falha a sincronizar características e localização")
        return {"erro": repr(e)}


async def sync_imoveis_todos(origem: str = "manual", dry: bool = False) -> dict:
    """Traz para `imoveis` os imóveis de TODOS os estados (a Web API só dá os publicados). Nunca apaga linhas e não
    escreve em imóveis que a Web API vê nem em `fonte='manual'`. `dry=True` só conta."""
    from app.integrations import ego_api

    lista = await _run(ego_api.todos_os_imoveis)
    api = ego_api.um_por_referencia(lista)

    def _ler():
        linhas, inicio = [], 0
        while True:
            lote = (get_supabase().table("imoveis")
                    .select("imovel_ref,fonte,disponibilidade,disponivel_na_api,ego_atualizado_em,angariador")
                    .range(inicio, inicio + 999).execute().data)
            linhas += lote
            inicio += 1000
            if len(lote) < 1000:
                return linhas

    existentes = {r["imovel_ref"]: r for r in await _run(_ler)}
    plano = planear_imoveis_todos(api, existentes)

    resumo = {
        "dry": dry, "no_ego": len(api), "no_supabase": len(existentes),
        "a_inserir": len(plano["inserir"]), "a_atualizar": len(plano["atualizar"]),
        "no_site_a_mudar": sum(1 for _, v in plano["atualizar"] if "disponivel_na_api" in v),
        "angariador_a_preencher": sum(1 for r, v in plano["atualizar"] if "angariador" in v and not (existentes[r].get("angariador") or "").strip())
        + sum(1 for r in plano["inserir"] if r.get("angariador")),
        "angariador_a_trocar": sum(1 for r, v in plano["atualizar"] if "angariador" in v and (existentes[r].get("angariador") or "").strip()),
        "divergencias_web_api": plano["divergencias_web_api"],
        "desconhecidos": plano["desconhecidos"], "inseridos": 0, "atualizados": 0, "erros": 0,
    }
    por_prioridade = sorted(plano["atualizar"], key=lambda rv: "angariador" not in rv[1] and rv[1]["disponibilidade"] == existentes[rv[0]].get("disponibilidade"))
    resumo["adiados"] = max(0, len(por_prioridade) - _MAX_ESCRITAS)
    if not dry:
        for i in range(0, len(plano["inserir"]), _LOTE_INSERT):
            lote = plano["inserir"][i:i + _LOTE_INSERT]
            try:  # ignore_duplicates: se uma linha apareceu entretanto (Web API), não se escreve por cima
                await _run(lambda lote=lote: get_supabase().table("imoveis")
                           .upsert(lote, on_conflict="imovel_ref", ignore_duplicates=True).execute())
                resumo["inseridos"] += len(lote)
            except Exception:
                logger.exception("Falha a inserir um lote de imóveis do eGO")
                resumo["erros"] += len(lote)
        for ref, valores in por_prioridade[:_MAX_ESCRITAS]:
            atual = existentes[ref]
            try:  # só se a linha ainda estiver como a lemos (a Web API ou o CRM podem tê-la mudado)
                await _run(lambda ref=ref, valores=valores, atual=atual: get_supabase().table("imoveis").update(valores)
                           .eq("imovel_ref", ref).eq("disponivel_na_api", bool(atual.get("disponivel_na_api")))
                           .eq("disponibilidade", atual.get("disponibilidade")).execute())
                resumo["atualizados"] += 1
            except Exception:
                logger.exception("Falha a atualizar o imóvel %s", ref)
                resumo["erros"] += 1
    # Morada e GPS vazios (fase 1b), depois dos inserts para os imóveis novos já os apanharem. Uma falha aqui não
    # derruba o sync de estados (que já correu): fica registada no resumo.
    try:
        mg = await sync_morada_gps(origem, dry, api, registar=False)
        resumo["morada_gps"] = {k: mg[k] for k in ("imoveis_a_atualizar", "atualizados", "erros")}
    except Exception as e:
        logger.exception("Falha a preencher morada e GPS no sync diário")
        resumo["morada_gps"] = {"erro": repr(e)}
    try:  # idem para IMI, condomínio e ano do prédio (#52)
        fi = await sync_ficha(origem, dry, api, registar=False)
        resumo["ficha"] = {k: fi[k] for k in ("imoveis_a_atualizar", "atualizados", "erros")}
    except Exception as e:
        logger.exception("Falha a preencher a ficha dos imóveis no sync diário")
        resumo["ficha"] = {"erro": repr(e)}
    resumo["campos_api_nova"] = await _campos_api_nova_no_sync(origem, dry, api)
    if not dry:
        await _log_execucao("egorealestate_imoveis_todos", resumo, [], origem)
    return resumo


# ── Sync incremental (pedido #45, `docs/fases/imoveis-incremental-plano.md`) ───────────────────────────────────────────

TIPO_INCREMENTAL = "egorealestate_imoveis_incremental"
_MARGEM_INCREMENTAL = timedelta(minutes=15)
_IDADE_MAX_INCREMENTAL = timedelta(hours=24)  # sem corrida bem-sucedida há mais do que isto, o incremental não adivinha: lê tudo


def _desde_incremental(ultimo_inicio: str | None, agora: datetime) -> str | None:
    """`minDateAltered` (hora de Lisboa, como o `lastUpdate`): o início da última corrida bem-sucedida menos 15 min.
    `None` = não há ponto de partida fiável (primeira corrida ou parada há mais de 24 h) e lê-se tudo."""
    if not ultimo_inicio:
        return None
    from zoneinfo import ZoneInfo

    inicio = datetime.fromisoformat(ultimo_inicio)
    if agora - inicio > _IDADE_MAX_INCREMENTAL:
        return None
    return (inicio - _MARGEM_INCREMENTAL).astimezone(ZoneInfo("Europe/Lisbon")).strftime("%Y-%m-%dT%H:%M:%S")


async def sync_imoveis_incremental(origem: str = "manual", dry: bool = False) -> dict:
    """Só os imóveis alterados no eGO desde a última corrida bem-sucedida (`minDateAltered`, ~1 s). Mesmas regras de
    escrita do sync diário de todos os estados (`planear_imoveis_todos`): nunca apaga, nunca escreve `publicado`
    (GENERATED), não toca em imóveis da Web API além do estado e do «no site», `manual` incluído. Sem ponto de partida
    fiável faz a leitura completa (o sync diário). Não preenche morada e GPS: a heurística do GPS compara grupos de
    coordenadas e numa leitura parcial tomaria o centróide por pino; fica para o sync diário."""
    from app.integrations import ego_api

    agora = datetime.now(timezone.utc)

    def _ultimo():
        r = (get_supabase().table("agente_sync_log").select("executado_em,resumo").eq("tipo", TIPO_INCREMENTAL)
             .order("executado_em", desc=True).limit(1).execute().data)
        return ((r[0]["resumo"] or {}).get("inicio") or r[0]["executado_em"]) if r else None

    desde = _desde_incremental(await _run(_ultimo), agora)
    if not desde:  # sem ponto de partida: a leitura completa e o seu registo (o do diário); a seguinte já parte daqui
        resumo = await sync_imoveis_todos(origem, dry)
        if not dry:
            await _log_execucao(TIPO_INCREMENTAL, {"inicio": agora.isoformat(), "desde": None, "completa": True,
                                                   "erros": resumo.get("erros", 0)}, [], origem)
        return resumo
    lista = await _run(lambda: ego_api.todos_os_imoveis(desde=desde))
    refs = sorted({(i.get("reference") or "").strip() for i in lista if (i.get("reference") or "").strip()})
    if refs:  # leitura parcial: o registo ativo da referência pode não ter vindo
        lista = await _run(lambda: ego_api.registos_das_referencias(refs))
    api = ego_api.um_por_referencia(lista)

    def _ler():
        linhas = []
        for i in range(0, len(refs), 200):
            linhas += (get_supabase().table("imoveis")
                       .select("imovel_ref,fonte,disponibilidade,disponivel_na_api,ego_atualizado_em,angariador")
                       .in_("imovel_ref", refs[i:i + 200]).execute().data)
        return linhas

    existentes = {r["imovel_ref"]: r for r in await _run(_ler)}
    plano = planear_imoveis_todos(api, existentes, site_fiavel=all("portals" in i for i in api.values()))
    resumo = {"dry": dry, "inicio": agora.isoformat(), "desde": desde, "lidos": len(api), "a_inserir": len(plano["inserir"]),
              "a_atualizar": len(plano["atualizar"]), "desconhecidos": plano["desconhecidos"],
              "divergencias_web_api": plano["divergencias_web_api"], "inseridos": 0, "atualizados": 0, "erros": 0}
    if not dry:
        if plano["inserir"]:
            try:  # ignore_duplicates: se uma linha apareceu entretanto (Web API), não se escreve por cima
                await _run(lambda: get_supabase().table("imoveis")
                           .upsert(plano["inserir"], on_conflict="imovel_ref", ignore_duplicates=True).execute())
                resumo["inseridos"] = len(plano["inserir"])
            except Exception:
                logger.exception("Falha a inserir imóveis do eGO (incremental)")
                resumo["erros"] += len(plano["inserir"])
        for ref, valores in plano["atualizar"]:
            atual = existentes[ref]
            try:  # só se a linha ainda estiver como a lemos
                await _run(lambda ref=ref, valores=valores, atual=atual: get_supabase().table("imoveis").update(valores)
                           .eq("imovel_ref", ref).eq("disponivel_na_api", bool(atual.get("disponivel_na_api")))
                           .eq("disponibilidade", atual.get("disponibilidade")).execute())
                resumo["atualizados"] += 1
            except Exception:
                logger.exception("Falha a atualizar o imóvel %s (incremental)", ref)
                resumo["erros"] += 1
        try:  # IMI, condomínio e ano nos inseridos e alterados (#52); uma falha aqui não pára o ponto de partida
            if refs:
                fi = await sync_ficha(origem, dry, api, registar=False, refs=refs)
                resumo["ficha"] = {k: fi[k] for k in ("imoveis_a_atualizar", "atualizados", "erros")}
        except Exception as e:
            logger.exception("Falha a preencher a ficha dos imóveis (incremental)")
            resumo["ficha"] = {"erro": repr(e)}
        if refs:
            resumo["campos_api_nova"] = await _campos_api_nova_no_sync(origem, dry, api)
        resumo["duracao_s"] = round((datetime.now(timezone.utc) - agora).total_seconds(), 1)
        if resumo["erros"] == 0:  # o ponto de partida só avança numa corrida sem erros: a seguinte repete a janela
            await _log_execucao(TIPO_INCREMENTAL, resumo, [], origem)
        else:
            raise RuntimeError(f"incremental: {resumo['erros']} erro(s) a gravar")
    return resumo


async def _log_execucao(tipo: str, resumo: dict, detalhes: list[dict], origem: str = "manual") -> None:
    """O log é o registo, não o trabalho — se falhar, o sync não passa a ter
    falhado.

    A 2026-08-17 um `Server disconnected` aqui devolveu **502** ao cron com o
    upsert e a validação CRM já feitos: a Action ficou vermelha por um sync que
    correu bem. O preço de engolir é o painel poder ficar sem a linha de uma
    execução que aconteceu — mas isso lê-se nos logs do Fly, enquanto um 502
    manda investigar uma avaria que não existe.

    `origem` vem de `require_sync_access` (endpoint) — "cron" quando autenticado
    por `X-Sync-Secret`, "manual" quando por JWT do painel.
    """
    def _insert():
        return get_supabase().table("agente_sync_log").insert({
            "tipo": tipo, "resumo": resumo, "detalhes": detalhes, "origem": origem,
        }).execute()

    try:
        await _run(_insert)
    except Exception:
        logger.exception("Falha a gravar o log de %s — o sync em si correu.", tipo)


async def sync_egorealestate_crm(origem: str = "manual") -> dict:
    """Só a validação via CRM backoffice (`validar_disponibilidade_crm`) —
    fonte de verdade da `disponibilidade`, incl. imóveis nunca publicados.
    Acção separada da pull da Web API (ver `sync_egorealestate_api`) porque
    são scrapers/fontes distintas, disparados independentemente no painel."""
    if not settings.egorealestate_crm_username or not settings.egorealestate_crm_password:
        raise RuntimeError("EGOREALESTATE_CRM_USERNAME/PASSWORD não configuradas.")

    corrigidos, detalhes = await validar_disponibilidade_crm()
    resumo = {"criados": 0, "atualizados": 0, "erros": 0, "nao_publicados": 0, "corrigidos": corrigidos}
    await _log_execucao("egorealestate_crm", resumo, detalhes, origem)
    return resumo


async def sync_egorealestate_api(origem: str = "manual") -> dict:
    """`/v1/Properties/Latest` (sync incremental) está avariado do lado do
    eGO — testado ao vivo, ignora `Since` sempre. Por isso corre-se sempre
    full-sync paginado (portefólio publicado é pequeno, ~55 imóveis).
    Só a Web API pública (imóveis publicados) — a validação via CRM
    backoffice é uma acção separada, ver `sync_egorealestate_crm`."""
    if not settings.egorealestate_api_key:
        raise RuntimeError("EGOREALESTATE_API_KEY não configurada.")

    detalhes: list[dict] = []

    properties: list[dict] = []
    page = 1
    while True:
        batch, total = await egorealestate.get_properties_page(page, PAGE_SIZE)
        properties.extend(batch)
        if not batch or len(properties) >= total:
            break
        page += 1

    # Um ego_id que já conhecíamos (fonte='egorealestate') mas que não veio
    # nesta pull completa foi despublicado — a API só devolve publicados, e
    # sem full-sync não saberíamos se foi porque mudou de página ou porque
    # deixou mesmo de estar publicado. Sinalizar em vez de deixar o registo
    # antigo por actualizar.
    seen_ids = {p.get("ID") for p in properties if p.get("ID")}
    seen_disponibilidades = {p.get("Availability") for p in properties if p.get("Availability")}
    existing_ego_ids = await _existing_ego_ids(seen_disponibilidades)
    missing = existing_ego_ids - seen_ids
    nao_publicados, det_nao_publicados, refs_despublicados = await _flag_unpublished(missing)
    detalhes.extend(det_nao_publicados)

    # A validação CRM destes refs corre no FIM, depois do upsert — ver o bloco
    # no fecho desta função. Aqui só se sabe quais são.
    corrigidos = 0

    if not properties:
        resumo = {"criados": 0, "atualizados": 0, "erros": 0, "nao_publicados": nao_publicados, "corrigidos": corrigidos}
        await _log_execucao("egorealestate_api", resumo, detalhes, origem)
        return resumo

    now_iso = datetime.now(timezone.utc).isoformat()
    records = []
    extras_por_ego_id: dict[int, dict] = {}
    erros = 0
    for p in properties:
        try:
            # A listagem tem 82 campos, o detalhe 104 e é superset. Vamos lá
            # buscar o que só existe no detalhe — hoje `ExternalVirtualTours`.
            # 0,05 s por chamada (2,6 s para os 56 publicados), medido 2026-08-18:
            # não compensa gatilho por `LastModified` nem cache.
            #
            # Dentro deste `try` de propósito: se o detalhe falhar, o imóvel é
            # saltado e conta em `erros`, mantendo o que já lá está. Gravá-lo sem
            # o detalhe punha `visita_virtual_url` a NULL e apagava um link bom
            # por causa de uma falha passageira da API.
            if p.get("ID"):
                p = {**p, **await egorealestate.get_property_detail(p["ID"])}

            record = _map_property(p)
            if not record["imovel_ref"]:
                raise ValueError("propriedade eGO sem Reference")
            record["ego_atualizado_em"] = record["ego_atualizado_em"] or now_iso
            records.append(record)
            extras_por_ego_id[record["ego_id"]] = _map_extras(p)
        except Exception:
            logger.exception("Falha a mapear propriedade eGO %s", p.get("ID"))
            erros += 1

    by_ref = _dedup_por_ref(records)
    records = list(by_ref.values())

    extras_por_ref = {ref: extras_por_ego_id.get(r["ego_id"], {}) for ref, r in by_ref.items()}
    refs = list(by_ref)
    existentes = await _existing_refs(refs)
    preservar_gps(records, await _gps_existente(refs))

    def _upsert():
        return get_supabase().table("imoveis").upsert(records, on_conflict="imovel_ref").execute()

    await _run(_upsert)

    # Os esparsos vão depois e um a um: dentro do lote, uma chave presente em
    # qualquer registo torna-se coluna do statement e escreve NULL em todos os
    # outros. Ver `_map_extras`.
    # ponytail: um UPDATE por imóvel (~53/dia). Se o portefólio crescer uma
    # ordem de grandeza, agrupar por conjunto de chaves e mandar um upsert por
    # grupo — cada grupo tem chaves uniformes, que é a condição que falta aqui.
    def _aplicar_extras():
        sb = get_supabase()
        for ref, extras in extras_por_ref.items():
            if extras:
                sb.table("imoveis").update(extras).eq("imovel_ref", ref).execute()

    await _run(_aplicar_extras)

    # A Web API só devolve publicados: a partir do momento em que um imóvel sai
    # dela, deixa de haver fonte automática sobre o que lhe aconteceu — se for
    # vendido a seguir, nada o traz ao Supabase. Só o backoffice o sabe.
    #
    # Correr a validação CRM **restrita a estes refs** fecha isso sem repetir o
    # erro que a tirou do cron: ela sobrepunha estados que a API pública já
    # tinha confirmado (caso FH2483_A), e aqui a API não tem opinião nenhuma
    # sobre estes imóveis, por definição.
    #
    # ⚠️ **Depois do upsert, nunca antes.** É lenta — `fetch_all` raspa o
    # backoffice inteiro antes de o escopo filtrar o que quer que seja — e com
    # ela à frente estourou o `--max-time` do cron a 2026-08-16/17: o curl
    # desligava, o handler era cancelado, e o upsert dos imóveis nunca chegava a
    # correr. Dois dias sem sync e sem log. O `try/except` protege de
    # excepções; não protegia de o cliente desistir. A ordem é que protege.
    if refs_despublicados:
        try:
            corrigidos, det_crm = await validar_disponibilidade_crm(set(refs_despublicados))
            detalhes.extend(det_crm)
            resolvidos = [d["imovel_ref"] for d in det_crm if d.get("tipo") == "corrigido_crm"]
            await _fechar_tarefas_despublicado(resolvidos)
        except Exception:
            # O sync da Web API é a parte que funciona; uma falha de login ou de
            # scraping do backoffice não a pode derrubar. Fica o aviso e a
            # tarefa que `_flag_unpublished` já criou.
            logger.exception(
                "Validação CRM dos despublicados falhou (%s refs) — sync da API segue.",
                len(refs_despublicados),
            )

    criados = sum(1 for r in records if r["imovel_ref"] not in existentes)
    atualizados = len(records) - criados
    detalhes.extend(
        {"imovel_ref": r["imovel_ref"], "tipo": "criado" if r["imovel_ref"] not in existentes else "atualizado"}
        for r in records
    )
    # Testemunha de que os campos do endpoint de **detalhe** continuam a chegar.
    # Uma falha sistemática — o eGO renomear `ExternalVirtualTours`, a chave
    # perder acesso ao detalhe — escreveria NULL nos 7 de uma vez, com o sync
    # verde e `erros: 0`. Era invisível enquanto isto era dado interno; deixou de
    # o ser quando o site novo passou a mostrar as visitas virtuais. Uma queda de
    # 7 para 0 no painel é barata e chega: sem alertas nem limiares.
    com_visita_virtual = sum(1 for r in records if r.get("visita_virtual_url"))

    resumo = {"criados": criados, "atualizados": atualizados, "erros": erros,
              "nao_publicados": nao_publicados, "corrigidos": corrigidos,
              "com_visita_virtual": com_visita_virtual}
    await _log_execucao("egorealestate_api", resumo, detalhes, origem)
    return resumo
