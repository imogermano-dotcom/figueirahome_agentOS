"""Cliente mínimo da API do eGO (api.egocrm.com). Só `inserir_lead`.

Procedimento e armadilhas: `docs/eGO-api/ego-api.md`. Login em 2 passos (o 1.º devolve as agências, o 2.º um
token preso à agência, válido 24 h); o Cloudflare recusa o User-Agent por omissão (403, erro 1010).
Escritas só pelo caminho de `leads_para_ego`: nunca `UpdateEntity` (ver o incidente de 14/10).
"""

import logging
import re
import threading
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
_VALIDADE_S = 23 * 3600  # o token vale 24 h
_lock = threading.Lock()
_sessao: dict = {}  # token, application_id, security_user_id, ate

# Arrays que o `LeadRequestDto` marca como obrigatórios (mesmo vazios).
_ARRAYS = (
    "labels", "timelineCheckIDList", "accessSecurityUserIDList", "customFieldsValues", "financingChecklistId",
    "cpcvChecklistIDList", "scripturesChecklistIDList", "accessSecurityGroupIDList", "accessApplicationIDList",
    "accessExternalUserIDList", "bookingImprovementList", "assignToSecurityGroupIDList",
    "assignToSecurityUserIDList", "prospectionTimelineCheckIDList", "negotiationTimelineCheckIDList",
    "creditTypeModalityIDList",
)


class EgoApiErro(Exception):
    pass


def _dados(resp: httpx.Response):
    if resp.status_code >= 400:
        raise EgoApiErro(f"eGO API {resp.request.url.path}: HTTP {resp.status_code}")
    j = resp.json() if resp.content else {}
    return j.get("data", j) if isinstance(j, dict) else j


def _login(c: httpx.Client) -> dict:
    if not (settings.egorealestate_crm_username and settings.egorealestate_crm_password):
        raise EgoApiErro("Credenciais do eGO por configurar")
    d = _dados(c.post(f"{settings.egoapi_base_url}/authentication/Authentication/Login",
                      json={"username": settings.egorealestate_crm_username,
                            "password": settings.egorealestate_crm_password}))
    escritorio = settings.egorealestate_crm_office.upper()
    apps = d.get("applicationsAvailable") or []
    app = next((a for a in apps if str(a.get("name", "")).upper() == escritorio), None)
    if not app:
        raise EgoApiErro("Escritório do eGO não encontrado")
    app_id = app.get("id") or app.get("applicationId")
    d2 = _dados(c.get(f"{settings.egoapi_base_url}/authentication/Authentication/LoginToApplication",
                      params={"applicationId": app_id}, headers={"Authorization": f"Bearer {d['token']}"}))
    return {"token": d2["token"], "application_id": app_id, "security_user_id": d2.get("securityUserId"),
            "ate": time.time() + _VALIDADE_S}


def _sessao_valida(c: httpx.Client) -> dict:
    with _lock:
        if not _sessao or _sessao["ate"] < time.time():
            _sessao.clear()
            _sessao.update(_login(c))
        return dict(_sessao)


def corpo_de_lead(**campos) -> dict:
    """Corpo de `InsertLead` com os arrays obrigatórios vazios. `campos` sobrepõe."""
    corpo = {k: [] for k in _ARRAYS} | {"leadCIStatusBitFlag": 0}
    return corpo | {k: v for k, v in campos.items() if v is not None}


# O `GetLead` e o corpo do `UpdateLead` chamam de forma diferente ao mesmo campo (medido a 22/10 contra a especificação).
_RENOMEAR_LEITURA_ESCRITA = {
    "obs": "observation", "leadTypeId": "typeId", "masterTypeId": "masterLeadTypeId", "leadSubOriginId": "subOriginId",
    "leadCategoryId": "categoryId", "leadSubCategoryId": "subCategoryId", "leadDeleteReasonId": "deleteReasonId",
    "leadPaymentMethodId": "paymentMethodId", "leadPurchaseReasonId": "purchaseReasonId",
    "leadCreditSimulationId": "creditSimulationId", "LeadCIStatusBitFlag": "leadCIStatusBitFlag",
    "LeadQualificationResult": "leadQualificationResult", "LeadQualificationStatus": "leadQualificationStatus",
    "leadProbabilitySucess": "leadProbabilitySuccess",  # a API escreve «Sucess» ao ler e «Success» ao escrever
    "assignToSecurityUserIds": "assignToSecurityUserIDList", "assignToSecurityGroupIds": "assignToSecurityGroupIDList",
    "accessApplicationListId": "accessApplicationIDList", "accessExternalUserListId": "accessExternalUserIDList",
    "cpcvChecklistIds": "cpcvChecklistIDList", "scripturesChecklistIds": "scripturesChecklistIDList",
    "negotiationTimelineCheckIds": "negotiationTimelineCheckIDList",
    "prospectionTimelineCheckIds": "prospectionTimelineCheckIDList", "creditTypeModalityIDs": "creditTypeModalityIDList",
    "timelineCheckListId": "timelineCheckIDList", "financingChecklistIds": "financingChecklistId",
}


def corpo_de_atualizacao(atual: dict, **mudancas) -> dict:
    """Corpo do `UpdateLead` a partir do `GetLead`. ⚠️ O `UpdateLead` SUBSTITUI a lead: o que não for enviado fica vazio
    (22/10: um corpo só com o `id` e as observações apagou título, email e telefone). Por isso leva tudo o que o
    `GetLead` devolveu, com os nomes de escrita, e só depois as `mudancas`. Objetos aninhados (`leadOrigin`, …) são
    só de leitura e ficam de fora."""
    corpo = {k: [] for k in _ARRAYS} | {"leadCIStatusBitFlag": 0}
    for k, v in atual.items():
        if isinstance(v, dict) or (isinstance(v, list) and v and isinstance(v[0], dict)):
            continue
        corpo[_RENOMEAR_LEITURA_ESCRITA.get(k, k)] = v
    return corpo | mudancas


def atualizar_lead(lead_id: int, **mudancas) -> dict:
    """Altera campos de uma lead (`PUT /lead/Lead/UpdateLead`, corpo completo) e confirma lendo-a de volta. Devolve
    `{campo: (antes, depois)}` do que mudou; levanta se o eGO responder 0 ou se mudar algo além do pedido.
    Os campos de `mudancas` usam os nomes de ESCRITA (`observation`, `assignToSecurityUserId`, `realestateId`, …)."""
    with httpx.Client(timeout=30, headers={"User-Agent": _UA}) as c:
        s = _sessao_valida(c)
        h = {"Authorization": f"Bearer {s['token']}"}
        q = {"applicationId": s["application_id"], "securityUserId": s["security_user_id"]}

        def ler() -> dict:
            return _dados(c.get(f"{settings.egoapi_base_url}/lead/Lead/GetLead", params={"leadId": lead_id, **q}, headers=h))

        antes = ler()
        corpo = corpo_de_atualizacao(antes, id=lead_id, applicationId=s["application_id"], **mudancas)
        r = c.put(f"{settings.egoapi_base_url}/lead/Lead/UpdateLead", params=q, json=corpo, headers=h)
        resposta = _dados(r)
        if not resposta:  # `0`/`false`: nada foi alterado
            raise EgoApiErro(f"UpdateLead {lead_id} não alterou nada (resposta {resposta!r})")
        depois = ler()
    ignorar = {"alterDate", "updateDate", "assignToSecurityUserAlterDate", "assignToSecurityUserNames"}
    mudou = {k: (antes.get(k), depois.get(k)) for k in antes.keys() | depois.keys()
             if k not in ignorar and not isinstance(antes.get(k), (dict, list)) and antes.get(k) != depois.get(k)}
    pedidos = {_RENOMEAR_LEITURA_ESCRITA_INVERSO.get(k, k) for k in mudancas}
    inesperados = {k: v for k, v in mudou.items() if k not in pedidos}
    if inesperados:
        raise EgoApiErro(f"UpdateLead {lead_id} mudou campos que não pediste: {inesperados}")
    return mudou


_RENOMEAR_LEITURA_ESCRITA_INVERSO = {v: k for k, v in _RENOMEAR_LEITURA_ESCRITA.items()}


_consumo: dict[str, list[int]] = {}  # caminho -> [pedidos, bytes recebidos na rede (gzip), descomprimidos, enviados]
_consumo_desde = time.time()
_FLUSH_S = 0  # grava em cada pedido: a máquina pára entre corridas e o que está em memória perde-se (17/12: perdeu as leituras de 15 MB)


def _medir(r: httpx.Response) -> None:
    """Conta pedidos e bytes por caminho (plano do eGO: 300k pedidos, 300 MB enviados, 30 GB recebidos por mês) e grava
    o acumulado em `agente_sync_log` (`ego_api_consumo`) a cada pedido (`_FLUSH_S`). Nunca levanta."""
    global _consumo_desde
    try:
        with _lock:
            c = _consumo.setdefault(r.request.url.path, [0, 0, 0, 0])
            c[0] += 1
            c[1] += r.num_bytes_downloaded
            c[2] += len(r.content)
            c[3] += len(r.request.content or b"")
            if time.time() - _consumo_desde < _FLUSH_S:
                return
            resumo = {"desde": datetime.fromtimestamp(_consumo_desde).isoformat(timespec="seconds"),
                      "por_caminho": dict(_consumo), "pedidos": sum(v[0] for v in _consumo.values()),
                      "recebidos_rede": sum(v[1] for v in _consumo.values()),
                      "recebidos_descomprimidos": sum(v[2] for v in _consumo.values()),
                      "enviados": sum(v[3] for v in _consumo.values())}
            _consumo.clear()
            _consumo_desde = time.time()
        from app.db.supabase_client import get_supabase
        get_supabase().table("agente_sync_log").insert({"tipo": "ego_api_consumo", "origem": "app", "resumo": resumo}).execute()
    except Exception:
        logger.exception("contador de consumo do eGO falhou")


def _pedido(metodo: str, caminho: str, **kw):
    """Os parâmetros próprios do pedido vão em `params=` e juntam-se ao `applicationId`. **Nunca no caminho** (`?x=1`): o httpx 0.28 (o do
    Fly) substitui a query do URL pelo `params=`, e o `GetOpportunity` dava 400 em produção com o httpx 0.27 do PC a funcionar (26/10)."""
    with httpx.Client(timeout=60, headers={"User-Agent": _UA}) as c:
        s = _sessao_valida(c)
        params = {"applicationId": s["application_id"], **(kw.pop("params", None) or {})}
        r = c.request(metodo, f"{settings.egoapi_base_url}{caminho}", params=params,
                      headers={"Authorization": f"Bearer {s['token']}"}, **kw)
        _medir(r)
        return _dados(r)


def leads_abertas() -> list[dict]:
    """Leads de internet ativas (a caixa que os consultores veem). ~80, uma página."""
    return _pedido("POST", "/lead/Lead/ListLeadByPage", json={}).get("leads") or []


def imovel_id(referencia: str) -> int | None:
    """Id do imóvel na API (≠ `imoveis.ego_id`) pela referência exata; o eGO atribui a consultora a partir dele."""
    d = _pedido("POST", "/realestate/Realestate/ListRealestateByPage", json={"reference": referencia})
    return next((x["id"] for x in d.get("realestatesByPageDto") or [] if x.get("reference") == referencia), None)


def imovel(referencia: str) -> dict | None:
    """Imóvel pela referência exata: `id` (o `realestateId` da lead) e `securityUserId` (a consultora do imóvel)."""
    d = _pedido("POST", "/realestate/Realestate/ListRealestateByPage", json={"reference": referencia})
    return next((x for x in d.get("realestatesByPageDto") or [] if x.get("reference") == referencia), None)


def oportunidades_editadas_desde(horas: int) -> int:
    """Quantas oportunidades ativas foram editadas nas últimas `horas` (hora de Lisboa, como o `alterDate` do eGO).

    Serve para distinguir «0 resultados» de uma falha do scraper: o relatório «Editado em > últimas 48 horas» não
    mostra o botão Relatórios quando ninguém editou nada (19/10: fim de semana sem edições)."""
    d = _pedido("POST", "/lead/Opportunity/ListOpportunityByPage", json={"leadArchived": 0})
    lista = next((v for v in d.values() if isinstance(v, list)), []) if isinstance(d, dict) else d
    limite = (datetime.now(ZoneInfo("Europe/Lisbon")).replace(tzinfo=None) - timedelta(hours=horas)).isoformat()
    return sum(1 for o in lista if (o.get("alterDate") or "") >= limite)


# Estado da proposta no eGO → texto que o relatório grava em `oportunidades.estado_proposta`. Os códigos não vêm
# documentados: deduzidos a 22/10/2026 por correspondência com o Supabase (88 de 90 oportunidades ativas coincidiam).
_ESTADO_PROPOSTA = {1: "Em avaliação", 3: "Aceite", 4: "Rejeitado"}
_PRECEDENCIA = ("Aceite", "Em avaliação", "Rejeitado")  # com várias propostas manda a melhor (visto: {Aceite, Rejeitado} → Aceite)


def estados_de_proposta(desde: str = "2020-01-01T00:00:00") -> dict[str, str]:
    """`{referência da oportunidade: estado da proposta}` para as oportunidades ativas com proposta desde `desde`.

    O sync das oportunidades só lê as editadas nas últimas 48 h e aceitar/recusar uma proposta não conta como edição
    (VEN_22173, VEN_20521, VEN_20311): esta consulta apanha-as sem depender dessa data. Três pedidos, uma página cada;
    se vier menos do que o `totalRows` levanta, porque comparar com dados parciais corrigiria linhas à toa.
    ponytail: propostas anteriores a `desde` e oportunidades arquivadas ficam de fora; alargar se aparecer um caso."""
    por_ref: dict[str, set[str]] = {}
    for codigo, estado in _ESTADO_PROPOSTA.items():
        d = _pedido("POST", "/lead/Opportunity/ListOpportunityByPage",
                    json={"leadArchived": 0, "proposalMinDate": desde, "proposalStatusIDList": [codigo]})
        lista = next((v for v in d.values() if isinstance(v, list)), []) if isinstance(d, dict) else d
        if isinstance(d, dict) and d.get("totalRows", len(lista)) > len(lista):
            raise EgoApiErro(f"propostas com estado {codigo}: página incompleta ({len(lista)} de {d['totalRows']})")
        for o in lista:
            por_ref.setdefault(o["name"], set()).add(estado)
    return {ref: next(e for e in _PRECEDENCIA if e in estados) for ref, estados in por_ref.items()}


def todos_os_imoveis(por_pagina: int = 500, desde: str | None = None) -> list[dict]:
    """Todos os imóveis do eGO, de todos os estados (`ListRealestateByPage`, ~11 pedidos de 500 a 25/10: 5 163 linhas).
    A Web API pública só lista os publicados; esta lista tudo (pedido #45). Levanta se vierem menos linhas do que o
    `totalRows`: comparar com dados parciais atualizaria imóveis à toa. `desde` (`AAAA-MM-DDTHH:MM:SS`, hora de Lisboa
    como o `lastUpdate`) = só os alterados depois (`minDateAltered`, medido a 01/12: 1 pedido de ~1 s)."""
    todos: list[dict] = []
    pagina = 0
    total = None
    while True:
        corpo = {"pageIndex": pagina, "numberOfRecords": por_pagina}
        if desde:
            corpo["minDateAltered"] = desde
        d = _pedido("POST", "/realestate/Realestate/ListRealestateByPage", json=corpo)
        lote = next((v for v in d.values() if isinstance(v, list)), []) if isinstance(d, dict) else d
        todos += lote
        total = d.get("totalRows") if isinstance(d, dict) else total
        if len(lote) < por_pagina:
            break
        pagina += 1
    if total is not None and len(todos) < total:
        raise EgoApiErro(f"imóveis: página incompleta ({len(todos)} de {total})")
    return todos


def registos_das_referencias(refs: list[str]) -> list[dict]:
    """Todos os registos internos de cada referência (o mesmo imóvel pode ter vários: FH2483_A tem 3). Numa leitura
    incremental só vêm os alterados, e o ativo pode não vir: relê-se a referência inteira antes de escolher."""
    out: list[dict] = []
    for ref in refs:
        d = _pedido("POST", "/realestate/Realestate/ListRealestateByPage", json={"reference": ref})
        out += [x for x in d.get("realestatesByPageDto") or [] if (x.get("reference") or "").strip() == ref]
    return out


def um_por_referencia(imoveis: list[dict]) -> dict[str, dict]:
    """Uma linha por `reference`: o mesmo imóvel pode ter vários registos internos (FH2483_A: 3). Fica o ativo
    (`fieldStatusId` 0) de `lastUpdate` mais recente; empate pelo `id` maior. Sem referência não entra."""
    def chave(x):
        return (x.get("fieldStatusId") in (0, None), x.get("lastUpdate") or "", x.get("id") or 0)

    por_ref: dict[str, dict] = {}
    for i in imoveis:
        ref = (i.get("reference") or "").strip()
        if ref and (ref not in por_ref or chave(i) > chave(por_ref[ref])):
            por_ref[ref] = i
    return por_ref


def entidade(entity_id: int, tentativas: int = 6) -> dict:
    """Pessoa ou empresa do eGO (`GetEntity`). Dá HTTP 429 ao fim de umas dezenas de pedidos (`retry_after_seconds` 60):
    espera e repete."""
    for i in range(tentativas):
        try:
            return _pedido("GET", "/entity/Entity/GetEntity", params={"entityId": entity_id}) or {}
        except (EgoApiErro, httpx.TransportError) as e:  # 429 (espera 60 s) ou ligação fechada pelo eGO (espera 5 s)
            if i == tentativas - 1 or (isinstance(e, EgoApiErro) and "429" not in str(e)):
                raise
            time.sleep(60 if isinstance(e, EgoApiErro) else 5)
    return {}


def contactos_da_entidade(entity_id: int, tentativas: int = 6) -> list[dict]:
    """`personalContacts` de uma pessoa (`GetEntity`). `personalContactTypeId` 2 = telefone (pedido #4)."""
    return entidade(entity_id, tentativas).get("personalContacts") or []


def oportunidades_arquivadas(por_pagina: int = 500) -> list[dict]:
    """Oportunidades ARQUIVADAS (`leadArchived: 1`), paginadas: numa só página a resposta vem cortada. 18 974 a 01/11.
    Levanta se vierem menos linhas do que o `totalRows` (agir sobre dados parciais seria enganador)."""
    todas: list[dict] = []
    pagina = 0
    while True:
        d = _pedido("POST", "/lead/Opportunity/ListOpportunityByPage", json={"leadArchived": 1, "pageIndex": pagina, "numberOfRecords": por_pagina})
        todas += d["opportunities"]
        if len(d["opportunities"]) < por_pagina:
            break
        pagina += 1
    if len(todas) < d["totalRows"]:
        raise EgoApiErro(f"arquivadas: página incompleta ({len(todas)} de {d['totalRows']})")
    return todas


def oportunidades_ativas() -> list[dict]:
    """Oportunidades ATIVAS no eGO (`ListOpportunityByPage` com `leadArchived: 0`, uma página: 2 688 a 26/10), linhas inteiras da API.
    Levanta se vier menos do que o `totalRows`: comparar ou marcar com uma lista parcial seria um desastre."""
    d = _pedido("POST", "/lead/Opportunity/ListOpportunityByPage", json={"leadArchived": 0})
    lista = next((v for v in d.values() if isinstance(v, list)), []) if isinstance(d, dict) else d
    if isinstance(d, dict) and d.get("totalRows", len(lista)) > len(lista):
        raise EgoApiErro(f"oportunidades ativas: página incompleta ({len(lista)} de {d['totalRows']})")
    return lista


def etapas_ativas() -> dict[str, str]:
    """`referência → etapa` das ativas (`ListOpportunityByPageIsReport`, o mesmo corpo da lista; `timelineName` vem como `[PT-PT]4-Qualificação[/PT-PT]`).
    Medido a 26/11: igual à `etapa_atual` da BD em 2 389 de 2 389 oportunidades com valor nos dois lados. Levanta se a página vier incompleta."""
    d = _pedido("POST", "/lead/Opportunity/ListOpportunityByPageIsReport", json={"leadArchived": 0})
    lista = next((v for v in d.values() if isinstance(v, list)), []) if isinstance(d, dict) else d
    if isinstance(d, dict) and d.get("totalRows", len(lista)) > len(lista):
        raise EgoApiErro(f"etapas das ativas: página incompleta ({len(lista)} de {d['totalRows']})")
    limpa = lambda t: re.sub(r"\[/?PT-PT\]", "", str(t or "")).strip()
    return {o["name"]: limpa(o.get("timelineName")) for o in lista if o.get("name") and limpa(o.get("timelineName"))}


def refs_ativas() -> set[str]:
    """Referências das oportunidades ativas no eGO. As arquivadas e as apagadas não estão aqui, por isso faltar não prova nada:
    serve só para escolher candidatas."""
    return {o["name"] for o in oportunidades_ativas() if o.get("name")}


def _com_espera(pedido, tentativas: int = 5):
    """O eGO responde 429 ao fim de umas dezenas de pedidos (`retry_after_seconds` 60): espera e repete."""
    for i in range(tentativas):
        try:
            return pedido()
        except EgoApiErro as e:
            if "429" not in str(e) or i == tentativas - 1:
                raise
            time.sleep(65)


def tarefas_pendentes(por_pagina: int = 500) -> list[dict]:
    """Tarefas por fazer (`ListTaskByPage`, estados 1 Pendente e 4 Em Curso; a 17/11 só há 4: 2 113). A resposta é `searchList`/
    `searchCount`. Levanta se vierem menos linhas do que o `searchCount`: fechar tarefas com um snapshot parcial seria um erro."""
    todas: list[dict] = []
    pagina = 0
    while True:
        d = _com_espera(lambda: _pedido("POST", "/task/Task/ListTaskByPage",
                                        json={"pageIndex": pagina, "numberOfRecords": por_pagina, "eventStatusIds": [1, 4]}))
        todas += d["searchList"]
        if len(d["searchList"]) < por_pagina:
            break
        pagina += 1
    if len(todas) < d.get("searchCount", 0):
        raise EgoApiErro(f"tarefas: página incompleta ({len(todas)} de {d['searchCount']})")
    return todas


def tipos_de_nota() -> dict[int, str]:
    """`historicTypeId` → nome (`ListNoteType`, 90 a 26/11). Os 14 nomes que se tinham deduzido cruzando com o relatório saíram iguais, letra a letra."""
    d = _pedido("GET", "/note/Note/ListNoteType")
    lista = next((v for v in d.values() if isinstance(v, list)), []) if isinstance(d, dict) else d
    return {x["id"]: (x["name"].get("PT-PT") if isinstance(x["name"], dict) else x["name"]) for x in lista if x.get("id") and x.get("name")}


def preferencias(lead_id: int) -> dict | None:
    """Preferências de pesquisa da oportunidade (`ListOpportunityPreference`, um pedido por oportunidade; `leadIDList` dá 400).
    `None` se não tem. Chegam em códigos: `LocationSearch`, `NatureSearch`, `RealestateStatusSearch` (listas separadas por vírgula), `BusinessSearch`."""
    d = _pedido("GET", "/lead/Opportunity/ListOpportunityPreference", params={"leadID": lead_id})
    return d[0] if d else None


def _nomes_pt(caminho: str) -> dict[int, str]:
    d = _pedido("GET", caminho)
    lista = next((v for v in d.values() if isinstance(v, list)), []) if isinstance(d, dict) else d
    return {x["id"]: x["name"].get("PT-PT") for x in lista if x.get("id") and isinstance(x.get("name"), dict) and x["name"].get("PT-PT")}


def naturezas_de_imovel() -> dict[int, str]:
    """`NatureSearch` → nome (`ListNatureType`, 189 a 26/11): «Apartamento», «Moradia»…"""
    return _nomes_pt("/realestate/Nature/ListNatureType")


def estados_de_imovel() -> dict[int, str]:
    """`RealestateStatusSearch` → nome (`ListRealestateStatus`): 2 Disponível, 4 Reservado, 7 Em Prospecção, 9 Por validar…"""
    return _nomes_pt("/realestate/RealestateStatus/ListRealestateStatus")


def localizacao(loc_id: int) -> tuple[str | None, int | None]:
    """`LocationSearch` → (nome, nível): 0 país, 3 concelho, 4 freguesia. Um id por pedido (a lista dá 400)."""
    d = _pedido("GET", "/metadata/Location/ListLocationById", params={"locationIds": loc_id})
    x = d[0] if d else {}
    return x.get("name"), x.get("level")


def niveis_da_localizacao(loc_id: int) -> dict:
    """`ListLocationById` de um imóvel: `level3`/`level4`/`level5` = ids do concelho, da freguesia e da zona (`level5` vazio sem zona)."""
    d = _pedido("GET", "/metadata/Location/ListLocationById", params={"locationIds": loc_id})
    return d[0] if d else {}


_APPLICATION_ID = 6429  # `applicationId` do eGO Real Estate nos pedidos de metadados


def lista_de_features() -> list[dict]:
    """`ListFeature`: cada `id` com as `tag`s (separadas por `;`) que o sync traduz em booleanos (`imoveis_sync.tags_por_feature`)."""
    return _pedido("GET", "/realestate/Feature/ListFeature", params={"applicationId": _APPLICATION_ID})


def tipos_de_tarefa() -> dict[int, str]:
    """`eventTypeId` → nome em PT-PT (`ListTaskType`, 33 a 17/11). É o `tarefa_titulo` que o relatório sempre deu."""
    d = _pedido("GET", "/task/TaskMetadata/ListTaskType")
    return {x["id"]: (x["name"].get("PT-PT") if isinstance(x["name"], dict) else x["name"]) for x in d}


def utilizadores() -> dict[int, str]:
    """`id` → nome dos utilizadores (`ListEmployees`, 15 a 17/11). Quem já saiu do eGO não vem aqui: 4 ids de 85 tarefas."""
    d = _pedido("GET", "/organization/SecurityUser/ListEmployees")
    lista = d if isinstance(d, list) else next((v for v in d.values() if isinstance(v, list)), [])
    return {f["id"]: " ".join(f"{f.get('entityFirstName') or ''} {f.get('entityLastName') or ''}".split()) for f in lista}


def utilizador_da_api() -> int | None:
    """`id` do utilizador com que a API escreve (o da sessão). Só tem valor depois do 1.º pedido (ex.: `utilizadores()`)."""
    return _sessao.get("security_user_id")


def refs_de_leads(ids: set[int], max_individuais: int = 60) -> dict[int, str]:
    """`id` da lead → referência da oportunidade (`VEN_…`). As ativas vêm num pedido; as arquivadas (~19 000 linhas de 157 campos)
    leem-se página a página e só se guarda `id` e `name`, para a RAM do agentos. O que a listagem não traz (leads arquivadas com
    `isOpportunity: 2`, 32 a 17/11) resolve-se por `GetOpportunity`, no máximo `max_individuais`. Levanta se algum id ficar por resolver:
    uma tarefa sem referência fora do snapshot seria fechada por engano."""
    refs = {o["id"]: o["name"] for o in oportunidades_ativas() if o.get("name") and o["id"] in ids}
    pagina = 0
    while ids - refs.keys():
        d = _com_espera(lambda: _pedido("POST", "/lead/Opportunity/ListOpportunityByPage",
                                        json={"leadArchived": 1, "pageIndex": pagina, "numberOfRecords": 500}))
        refs |= {o["id"]: o["name"] for o in d["opportunities"] if o.get("name") and o["id"] in ids and o["id"] not in refs}
        if len(d["opportunities"]) < 500:
            break
        pagina += 1
    falta = sorted(ids - refs.keys())
    if len(falta) > max_individuais:
        raise EgoApiErro(f"{len(falta)} leads sem referência na listagem (máximo {max_individuais} por GetOpportunity)")
    for i in falta:
        nome = (_com_espera(lambda: _pedido("GET", "/lead/Opportunity/GetOpportunity", params={"opportunityId": i})) or {}).get("name")
        if not nome:
            raise EgoApiErro(f"lead {i} sem referência")
        refs[i] = nome
    return refs


def refs_eliminadas(por_pagina: int = 500) -> set[str]:
    """Referências das oportunidades ELIMINADAS no eGO (`ListOpportunityByPage` com `fieldStatusId: "1"`, 19 a 15/12; o `5` não devolve nada
    no nosso eGO). Cobre qualquer idade, ao contrário das candidatas de `reconciliar_apagadas`. Levanta se a lista vier incompleta."""
    refs, pagina, lidas = set(), 0, 0
    while True:
        d = _com_espera(lambda: _pedido("POST", "/lead/Opportunity/ListOpportunityByPage",
                                        json={"fieldStatusId": "1", "pageIndex": pagina, "numberOfRecords": por_pagina}))
        lote = d.get("opportunities", []) if isinstance(d, dict) else []
        lidas += len(lote)
        refs |= {o["name"] for o in lote if o.get("name")}
        if len(lote) < por_pagina:
            break
        pagina += 1
    if isinstance(d, dict) and d.get("totalRows", lidas) > lidas:
        raise EgoApiErro(f"oportunidades eliminadas: página incompleta ({lidas} de {d['totalRows']})")
    return refs


def oportunidade_apagada(opportunity_id: int | str) -> bool:
    """Apagada no eGO: `fieldStatusId = 1` (a apagada é lógica e continua legível) ou 404. Arquivada NÃO é apagada.
    Qualquer outro erro levanta (não se marca sem saber)."""
    try:
        d = _pedido("GET", "/lead/Opportunity/GetOpportunity", params={"opportunityId": opportunity_id})
    except EgoApiErro as e:
        if "HTTP 404" in str(e):
            return True
        raise
    return isinstance(d, dict) and d.get("fieldStatusId") == 1


def inserir_lead(corpo: dict) -> int | None:
    """Cria a lead no eGO. Devolve o id, ou None se a resposta não o trouxer (a lead foi criada: HTTP 2xx)."""
    with httpx.Client(timeout=30, headers={"User-Agent": _UA}) as c:
        s = _sessao_valida(c)
        corpo = corpo | {"applicationId": s["application_id"], "securityUserId": s["security_user_id"]}
        r = c.post(f"{settings.egoapi_base_url}/lead/Lead/InsertLead",
                   params={"applicationId": s["application_id"], "securityUserId": s["security_user_id"]},
                   json=corpo, headers={"Authorization": f"Bearer {s['token']}"})
        if r.status_code == 401:  # token caducado antes do previsto: uma nova volta
            with _lock:
                _sessao.clear()
        d = _dados(r)
    novo = d.get("id") if isinstance(d, dict) else d
    return int(novo) if isinstance(novo, (int, str)) and str(novo).isdigit() else None


_OBJETO_LEAD, _OBJETO_OPORTUNIDADE = 14, 3
_TIPO_NOTA_WHATSAPP = 84  # `historicTypeId` é obrigatório (> 0: o eGO responde 400 sem ele, teste de 28/11); 84 = «WhatsApp» em `ListNoteType`


def objeto_da_lead(lead_id: int) -> int:
    """Onde a nota vai: a lead promovida a oportunidade mantém o MESMO id (testado pelo Miguel a 02/11) e `GetLead` traz `upgradeUserID`
    preenchido; as notas da lead (14) não passam para a oportunidade, por isso depois da promoção escreve-se com 3."""
    lead = _pedido("GET", "/lead/Lead/GetLead", params={"leadId": lead_id})
    return _OBJETO_OPORTUNIDADE if isinstance(lead, dict) and lead.get("upgradeUserID") else _OBJETO_LEAD


def inserir_nota(lead_id: int, texto: str, objeto: int | None = None) -> dict:
    """Nota na lead (`objectName` 14) ou, se já foi promovida, na oportunidade (3, mesmo id) — `InsertNote`. `objeto` fixa o destino
    (3 para uma oportunidade que não nasceu de uma lead nossa: o id é o da API, `GetLead` não se aplica). Devolve `{objeto, nota_id}`;
    levanta se o eGO não devolver o id da nota. Nunca cria uma 2.ª lead nem altera nada além da nota."""
    if not (texto or "").strip():
        raise EgoApiErro("Nota vazia")
    objeto = objeto or objeto_da_lead(lead_id)
    with httpx.Client(timeout=30, headers={"User-Agent": _UA}) as c:
        s = _sessao_valida(c)
        corpo = {"objectId": lead_id, "objectName": objeto, "description": texto.strip(),
                 "securityUserId": s["security_user_id"], "applicationId": s["application_id"],
                 "historicTypeId": _TIPO_NOTA_WHATSAPP}
        r = c.post(f"{settings.egoapi_base_url}/note/Note/InsertNote", params={"applicationId": s["application_id"]},
                   json=corpo, headers={"Authorization": f"Bearer {s['token']}"})
        if r.status_code == 401:
            with _lock:
                _sessao.clear()
        d = _dados(r)
    nota_id = d.get("id") if isinstance(d, dict) else d
    if not (isinstance(nota_id, (int, str)) and str(nota_id).isdigit() and int(nota_id) > 0):
        raise EgoApiErro(f"InsertNote {lead_id} não devolveu o id da nota (resposta {d!r})")
    return {"objeto": objeto, "nota_id": int(nota_id)}


_MAX_OBS = 3000  # o limite do campo `obs` é desconhecido: acima disto a novidade vai como nota (sempre cabe), nunca se arrisca o `UpdateLead`


def escrever_na_lead(lead_id: int, texto: str) -> dict:
    """Acrescenta `texto` às observações da lead (o que a consultora vê no cartão da lead; 28/11: as notas de uma lead por promover não
    aparecem no ecrã). Duas exceções, que vão como nota: a lead **já promovida** (o `UpdateLead` numa promovida não está testado; a nota
    na oportunidade, `objectName` 3, é o caminho que o Miguel viu funcionar) e as observações que ficariam acima de `_MAX_OBS`.
    Devolve `{objeto: 'obs' | 14 | 3, nota_id: int | None}`. O `UpdateLead` substitui a lead: usa-se `atualizar_lead` (corpo completo,
    confirma lendo e recusa se mudar mais do que as observações)."""
    if not (texto or "").strip():
        raise EgoApiErro("Texto vazio")
    lead = _pedido("GET", "/lead/Lead/GetLead", params={"leadId": lead_id})
    if not isinstance(lead, dict) or lead.get("upgradeUserID"):
        return inserir_nota(lead_id, texto)
    atual = (lead.get("obs") or "").rstrip()
    novo = f"{atual}\n{texto.strip()}" if atual else texto.strip()
    if len(novo) > _MAX_OBS:
        return inserir_nota(lead_id, texto)
    atualizar_lead(lead_id, observation=novo)
    return {"objeto": "obs", "nota_id": None}
