"""Escrita real em produção (`oportunidades`/`notas`/`tarefas`/`contactos`)
a partir de um batch já mapeado/agrupado por `mapping_todas_colunas.group()`.

Regras da doc (`PIPELINE_SYNC_EGO_SUPABASE_DEV.md` §6/§7), replicadas aqui:
- Nunca sobrescrever um valor existente com null — remover chaves `None` do
  payload antes de cada upsert.
- Deduplicar cada lote pela chave de conflito antes de enviar (evita o erro
  do Postgres "cannot affect row a second time within a single statement").
- Enviar em lotes de 200.
- Preferências (`pref_*`) NUNCA vão no upsert de `oportunidades` — só via
  RPC `bulk_update_prefs`, que por sua vez só aplica se `pref_extraido_em
  IS NULL` (protege extração por IA já feita).
"""
import html
import logging
import os
import re
import unicodedata

from postgrest.exceptions import APIError

logger = logging.getLogger(__name__)

BATCH = 200

_CONFLICT_KEYS = {
    "oportunidades": ["oportunidade_ref"],
    "notas": ["oportunidade_ref", "nota_texto", "nota_data_raw"],
    "tarefas": ["oportunidade_ref", "tarefa_titulo", "tarefa_due_raw"],
    # `visita_ref_ego` ('VF_2886') é o id da visita no eGO, estável e único.
    # Sem tabela própria as visitas viviam em colunas de `oportunidades`, cuja
    # chave é só `oportunidade_ref` — 5 visitas do mesmo cliente colapsavam
    # numa. Ver migration 0023.
    "visitas": ["visita_ref_ego"],
    "contactos": ["ego_link"],
}


def _strip_none(record: dict) -> dict:
    return {k: v for k, v in record.items() if v is not None and k != "extra"}


def _dedupe(records: list[dict], chave: list[str]) -> list[dict]:
    by_key: dict[tuple, dict] = {}
    for r in records:
        k = tuple(r.get(c) for c in chave)
        if any(v is None for v in k):
            continue
        by_key[k] = r  # última ocorrência ganha, igual a imoveis_sync.py
    return list(by_key.values())


# "Este registo não dá, os outros dão" nas tabelas de lote: check (23514), not-null (23502), texto/tipo
# inválido (22P02, 22007, 22008, 22001, 22003). Medido a 17/10/2026: 3 oportunidades criadas pela API
# vieram com estado «Criada» (a tabela só aceita Ativa/Perdida/Ganha) e o lote inteiro de 32 foi para o lixo,
# em silêncio, até se apagarem à mão. Falha de rede ou de permissões continua a rebentar.
# 23503 (FK): uma nota/tarefa cuja oportunidade foi ignorada acima não pode levar a tabela toda atrás (27–28/10:
# 180 e 492 notas por gravar, em silêncio, depois de 14 e 37 oportunidades recusadas pelo check).
_ERROS_DE_LINHA = {"23503", "23514", "23502", "22P02", "22007", "22008", "22001", "22003"}


def _upsert_tabela(supabase, tabela: str, records: list[dict], ignoradas: dict | None = None) -> int:
    """Devolve quantos registos gravou. Um lote recusado por causa de uma linha regrava-se linha a linha:
    as más saltam (ficam em `ignoradas[motivo]` e no log), as boas entram."""
    chave = _CONFLICT_KEYS[tabela]
    limpos = _dedupe([_strip_none(r) for r in records], chave)
    if not limpos:
        return 0
    on_conflict = ",".join(chave)
    gravados = 0
    for i in range(0, len(limpos), BATCH):
        lote = limpos[i : i + BATCH]
        try:
            supabase.table(tabela).upsert(lote, on_conflict=on_conflict).execute()
            gravados += len(lote)
            continue
        except APIError as e:
            if e.code not in _ERROS_DE_LINHA:
                raise
        for r in lote:  # ponytail: linha a linha só quando o lote falha; em lote normal é 1 pedido por 200
            try:
                supabase.table(tabela).upsert([r], on_conflict=on_conflict).execute()
                gravados += 1
            except APIError as e:
                if e.code not in _ERROS_DE_LINHA:
                    raise
                motivo = f"{e.code}: {(e.message or '')[:90]}"
                if r.get("oportunidade_estado"):  # o texto do erro vem cortado e não diz que valor o check recusou
                    motivo += f" [estado={r['oportunidade_estado']}]"
                logger.warning("%s: registo %s ignorado — %s", tabela, r.get(chave[0]), motivo)
                if ignoradas is not None:
                    ignoradas.setdefault(motivo, []).append(str(r.get(chave[0])))
    return gravados


# Notas que o portal do Miguel copia para o eGO (`InsertNote`): voltam no relatório com este sufixo no texto, e a linha do
# portal (com `nota_ego_id`, sem o sufixo) já está em `notas`. A chave de upsert inclui o texto, por isso não conflitavam e
# entrava uma 2.ª linha (4 casos a 25–26/11, pedido #28). Compara-se (oportunidade, dia, 40 primeiros caracteres).
_SUFIXO_PORTAL = "registado no portal figueira home por"


def _chave_nota(ref: str, dia: str, texto: str | None) -> tuple[str, str, str]:
    # o relatório traz `<br>` onde a API tem `\n` (23 de 34 duplicadas a 27–28/11)
    t = re.sub(r"\s+", " ", re.sub(r"<br\s*/?>", " ", html.unescape(texto or ""), flags=re.I)).strip().lower()
    i = t.find(_SUFIXO_PORTAL)
    if i >= 0:  # sem o sufixo, senão uma nota curta leva-o para dentro dos 40 caracteres e nunca bate
        t = t[:i].rstrip(" —–-")
    # sem espaços: o relatório traz `&nbsp;` onde a API não tem nada (5 casos a 27–28/11, pedido #28)
    return ref, dia, re.sub(r"\s+", "", t)[:40]


def _dia_da_nota(nota: dict) -> str:
    if nota.get("nota_data_iso"):
        return str(nota["nota_data_iso"])[:10]
    m = re.match(r"(\d\d)/(\d\d)/(\d{4})", nota.get("nota_data_raw") or "")
    return f"{m[3]}-{m[2]}-{m[1]}" if m else ""


def _sem_notas_do_portal(supabase, notas: list[dict], saltar: bool) -> tuple[list[dict], dict]:
    """Tira as notas do relatório que repetem uma linha já gravada pela API (`nota_ego_id`): as do portal (com o sufixo) e
    as normais (28/11: 8 duplicadas, a API grava de hora a hora e o relatório das 03:38 trazia a 2.ª cópia).
    `saltar` falso (DEDUP_NOTAS_PORTAL vazio) só conta (`saltaria`). Uma falha na procura deixa as notas como estão:
    nunca se perde uma nota por isto."""
    r = {"saltadas": 0, "saltaria": 0, "erros_procura": 0}
    do_portal = [n for n in notas if n.get("oportunidade_ref")]
    if not do_portal:
        return notas, {}
    refs = sorted({n["oportunidade_ref"] for n in do_portal})
    desde = min((d for d in (_dia_da_nota(n) for n in do_portal) if d), default="")  # menos linhas por pedido (teto de 1000)
    ja: set = set()
    for i in range(0, len(refs), _LOTE_LINKS):
        try:
            q = (supabase.table("notas").select("oportunidade_ref,nota_data_iso,nota_texto")
                 .in_("oportunidade_ref", refs[i:i + _LOTE_LINKS]).not_.is_("nota_ego_id", "null"))
            linhas = (q.gte("nota_data_iso", desde) if desde else q).limit(1000).execute().data or []
        except Exception as e:  # só o código: a mensagem pode trazer texto de notas
            logger.warning("notas do portal: procura falhou (%s)", getattr(e, "code", type(e).__name__))
            r["erros_procura"] += 1
            continue
        ja |= {_chave_nota(x["oportunidade_ref"], str(x.get("nota_data_iso") or "")[:10], x.get("nota_texto")) for x in linhas}
    repetidas = {id(n) for n in do_portal if _chave_nota(n["oportunidade_ref"], _dia_da_nota(n), n.get("nota_texto")) in ja}
    r["saltadas" if saltar else "saltaria"] = len(repetidas)
    return ([n for n in notas if id(n) not in repetidas] if saltar else notas), {k: v for k, v in r.items() if v}


# Erros do Postgres que significam "este registo não dá, os outros dão" — saltar
# e continuar, nunca abortar o lote:
#
# 23505  chave duplicada. `contactos` tem PK real `(nome, criado_em)` (confirmado
#        ao vivo, diferente do que a doc recomendava, `ego_link`), e duas pessoas
#        reais podem partilhar nome + data de criação — visto ao vivo, 2
#        "António" distintos. O upsert por `ego_link` não protege dessa colisão
#        na OUTRA constraint.
#
# 23503  chave estrangeira. `leads_angariacao` referencia `contactos` por
#        `fk_contacto`, e o upsert por `ego_link` faz UPDATE das colunas da PK
#        quando o nome ou a data mudam do lado do eGO. Se houver uma lead a
#        apontar para o valor antigo, o Postgres recusa:
#          Key (nome, criado_em)=(José de Matos, 2026-06-30) is still referenced
#        Antes só o 23505 era apanhado, e este rebentava a função a meio: um
#        registo assim matava todos os que vinham a seguir no lote, todos os
#        dias, desde que existe a FK. Medido a 2026-08-15: 211 registos dados
#        como não gravados numa corrida — número que, ainda por cima, era o
#        total de entrada e não o que realmente falhou.
_ERROS_POR_REGISTO = {
    "23505": "colisão de (nome, criado_em)",
    "23503": "referenciado por leads_angariacao (FK)",
}


_MAX_IDS_COMPLETADOS = 200  # por corrida; o resto só se conta

_LIGACAO_NOME = {"de", "da", "do", "dos", "das", "e", "a", "o"}


def _digitos9(texto: str | None) -> set[str]:
    """Números de um campo pelos 9 últimos dígitos, mesmo com vários («912 345 678, 00351 233 111 222»).
    Cópia de `backend/scripts/criar_contactos_em_falta.py` (esta app não importa o backend)."""
    achados = set()
    for parte in re.split(r"[,;/|]", texto or ""):
        d = re.sub(r"\D", "", parte)
        if len(d) >= 9:
            achados.add(d[-9:])
    return achados


def _mesmo_nome(a: str | None, b: str | None) -> bool:
    """Nomes iguais, ou um contido no outro; nunca com um dos lados vazio."""
    def tokens(n):
        s = unicodedata.normalize("NFKD", n or "").encode("ascii", "ignore").decode().lower()
        return {t for t in re.split(r"[^a-z0-9]+", s) if t and t not in _LIGACAO_NOME}
    A, B = tokens(a), tokens(b)
    return bool(A and B and (A <= B or B <= A))


def _gemeos_por_telefone(supabase, limpos: list[dict], completar: bool) -> dict:
    """Pedido #27 (25/11): antes de criar uma linha com `ego_link` novo, ver se a pessoa já existe sem identificação do eGO
    (pipeline, site) com o mesmo telefone noutro formato. Uma só candidata e nome compatível: completa-a (`ego_link`,
    `ego_person_id`) para o upsert a atualizar em vez de criar outra. Várias ou nome sem relação: cria como hoje e conta.
    Com `completar=False` só conta. Nunca levanta e nunca devolve nomes.
    Desde 11/12 (#27, etapa de 11/12) a da Meta, do site e do FSBO completa-se: 64 dos 81 repetidos desde 02/12 vinham daí;
    desde 14/12 também a que já tem `agente` (a lead da Meta com quem a assistente falou: 88 repetidos desde 25/11);
    o upsert não lhe toca no nome, `criado_em` nem contactos preenchidos (`_protegidos`).
    `ids_completados` (só uuids) é a reversão: `ego_link` e `ego_person_id` a NULL nessa linha.
    ponytail: `ilike %9 dígitos%` não apanha números guardados com espaços (0 nos duplicados medidos a 26/11)."""
    r = {"completados_por_telefone": 0, "completaria_por_telefone": 0, "duplicados_por_resolver": 0, "erros_procura": 0,
         "ids_completados": [], "ids_completados_omitidos": 0}
    com_tel = [x for x in limpos if x.get("ego_link") and (_digitos9(x.get("telefone")) | _digitos9(x.get("telemovel")))]
    if not com_tel:
        return r
    try:
        links = [x["ego_link"] for x in com_tel]
        existentes = set()
        for i in range(0, len(links), _LOTE_LINKS):
            existentes |= {c["ego_link"] for c in supabase.table("contactos").select("ego_link").in_("ego_link", links[i : i + _LOTE_LINKS]).execute().data}
    except Exception:
        logger.exception("Falha a ver que ego_link já existem (gémeos por telefone)")
        r["erros_procura"] += 1
        return r
    for x in (y for y in com_tel if y["ego_link"] not in existentes):
        try:
            candidatas: dict[str, dict] = {}
            for n in _digitos9(x.get("telefone")) | _digitos9(x.get("telemovel")):
                for coluna in ("telefone", "telemovel"):
                    linhas = (supabase.table("contactos").select("id,nome,telefone,telemovel,agente,meta_lead_id")
                              .is_("ego_link", "null").is_("ego_person_id", "null").ilike(coluna, f"%{n}%").limit(5).execute().data)
                    candidatas.update({c["id"]: c for c in linhas if n in (_digitos9(c.get("telefone")) | _digitos9(c.get("telemovel")))})
            if not candidatas:
                continue
            unica = next(iter(candidatas.values()))
            if len(candidatas) == 1 and _mesmo_nome(x.get("nome"), unica.get("nome")):
                if not completar:
                    r["completaria_por_telefone"] += 1
                    continue
                (cid,) = candidatas
                ok = (supabase.table("contactos").update({"ego_link": x["ego_link"], "ego_person_id": x.get("ego_person_id")})
                      .eq("id", cid).is_("ego_link", "null").is_("ego_person_id", "null").execute().data)
                if ok:
                    r["completados_por_telefone"] += 1
                    if len(r["ids_completados"]) < _MAX_IDS_COMPLETADOS:
                        r["ids_completados"].append(cid)
                    else:
                        r["ids_completados_omitidos"] += 1
            else:
                r["duplicados_por_resolver"] += 1
        except Exception as e:  # nunca pára o lote nem mostra o texto (traz nomes)
            logger.warning("Gémeos por telefone: falha na procura (%s)", getattr(e, "code", None) or type(e).__name__)
            r["erros_procura"] += 1
    return r


_CONTACTOS_DA_LINHA = ("telefone", "telemovel", "email")


def _protegidos(supabase, limpos: list[dict]) -> list[dict]:
    """Linha que já existe e não nasceu do scraper (`origem` meta, site, fsbo…; o trigger da `0042`/`0062` mantém-na): o upsert
    não lhe muda `nome` nem `criado_em` (a PK; o portal e `leads_angariacao` ligam por ela) e só preenche telefone/email vazios
    (#27, etapa de 11/12). Falha na leitura: grava como antes, que é o comportamento de 26/11."""
    links = [x["ego_link"] for x in limpos if x.get("ego_link")]
    try:
        de_fora = {}
        for i in range(0, len(links), _LOTE_LINKS):
            for c in (supabase.table("contactos").select("ego_link,origem," + ",".join(_CONTACTOS_DA_LINHA))
                      .in_("ego_link", links[i : i + _LOTE_LINKS]).execute().data):
                if c.get("origem") not in (None, "scraper"):
                    de_fora[c["ego_link"]] = c
    except Exception:
        logger.exception("Falha a ler as linhas a proteger (contactos)")
        return limpos
    saida = []
    for x in limpos:
        linha = de_fora.get(x.get("ego_link"))
        if linha:
            x = {k: v for k, v in x.items() if k not in ("nome", "criado_em") and not (k in _CONTACTOS_DA_LINHA and linha.get(k))}
            x["_atualizar"] = True  # sem a PK, o upsert falhava no NOT NULL: vai por UPDATE
        saida.append(x)
    return saida


def _upsert_contactos(supabase, records: list[dict]) -> dict:
    """Registo a registo: sucesso conta, registo impossível salta e fica no
    resumo. O que não pode acontecer é um registo mau levar o lote atrás."""
    chave = _CONFLICT_KEYS["contactos"]
    limpos = _dedupe([_strip_none(r) for r in records], chave)
    gemeos = _gemeos_por_telefone(supabase, limpos, bool(os.environ.get("COMPLETAR_POR_TELEFONE")))
    limpos = _protegidos(supabase, limpos)
    ok = 0
    ignorados: dict[str, list[str]] = {}
    on_conflict = ",".join(chave)
    for r in limpos:
        try:
            if r.pop("_atualizar", False):
                supabase.table("contactos").update(r).eq("ego_link", r["ego_link"]).execute()
            else:
                supabase.table("contactos").upsert([r], on_conflict=on_conflict).execute()
            ok += 1
        except APIError as e:
            motivo = _ERROS_POR_REGISTO.get(e.code)
            if not motivo:
                raise
            ignorados.setdefault(motivo, []).append(r.get("nome", "?"))

    for motivo, nomes in ignorados.items():
        logger.warning("contactos: %d ignorados — %s: %s", len(nomes), motivo, nomes)

    # Contagens reais. O resumo antigo dizia "N não gravados" com N = total de
    # entrada, mesmo tendo gravado a maior parte antes de rebentar.
    return {
        "gravados": ok,
        "ignorados": sum(len(n) for n in ignorados.values()),
        "por_motivo": {m: len(n) for m, n in ignorados.items()},
        **{k: v for k, v in gemeos.items() if v},  # só o que aconteceu: o resumo diário não enche de zeros
    }


def _bulk_update_prefs(supabase, prefs: list[dict]) -> int:
    """RPC `bulk_update_prefs(updates jsonb)` — só actualiza se
    `pref_extraido_em IS NULL` do lado do Postgres (doc §3.7). Assinatura
    exacta não confirmada neste repo (função já existe no Supabase, criada
    fora deste projecto) — se o payload não bater certo, a chamada falha
    com erro claro do Postgrest em vez de escrever em silêncio."""
    limpos = [_strip_none(p) for p in prefs if p.get("oportunidade_ref")]
    if not limpos:
        return 0
    supabase.rpc("bulk_update_prefs", {"updates": limpos}).execute()
    return len(limpos)


_LOTE_LINKS = 50  # ego_link tem ~60 caracteres: 50 por pedido cabem na URL do PostgREST


def _ligar_contactos(supabase, pares: dict[str, str]) -> dict:
    """`oportunidade_ref -> ego_link` (de `group()`) para `oportunidades.contacto_id`.

    Lê o `id` de `contactos` pelo `ego_link` e entrega tudo à RPC
    `set_contacto_oportunidades` (migration 0046), que escreve `contacto_id`/
    `contacto_match='ego_link'` e propaga para `notas`/`tarefas`/`visitas`.
    **Não** vai no upsert em lote: uma chave presente só em alguns registos
    escreveria NULL nos outros e apagaria os `contacto_id` do backfill.

    Sem linha em `contactos` (ex.: colisão 23505 no upsert) a oportunidade fica
    como estava — nunca se inventa o elo.
    """
    links = sorted(set(pares.values()))
    ids: dict[str, str] = {}
    for i in range(0, len(links), _LOTE_LINKS):
        lote = supabase.table("contactos").select("id,ego_link").in_("ego_link", links[i : i + _LOTE_LINKS]).execute().data
        ids.update({r["ego_link"]: r["id"] for r in lote})

    payload = [
        {"oportunidade_ref": ref, "contacto_id": ids[link], "contacto_match": "ego_link"}
        for ref, link in pares.items()
        if link in ids
    ]
    if payload:
        supabase.rpc("set_contacto_oportunidades", {"pares": payload}).execute()
    return {"ligadas": len(payload), "sem_contacto": len(pares) - len(payload)}


# Telefone e email da oportunidade NÃO vão no upsert em lote: uma chave presente só em alguns registos escreve NULL nos
# outros (`default_to_null` do PostgREST), e o relatório dá texto vazio quando não há. 30/10: 6 010 de 26 123
# oportunidades sem nenhum dos dois, com 1 071 telefones e 4 627 emails guardados como texto vazio (pedido #4, etapa 2).
_FORA_DO_LOTE = ("cliente_telefone", "cliente_email")


def _completar_dados_do_contacto(supabase, refs: list[str], vindos: dict[str, dict]) -> dict:
    """Preenche `cliente_telefone`/`cliente_email` SÓ onde estão vazios (NULL ou ''), nunca por cima de um valor:
    primeiro o que a linha do relatório trouxe, senão o do contacto ligado (`contacto_id`)."""
    linhas = []
    for i in range(0, len(refs), _LOTE_LINKS):
        linhas += supabase.table("oportunidades").select("oportunidade_ref,contacto_id,cliente_telefone,cliente_email")             .in_("oportunidade_ref", refs[i : i + _LOTE_LINKS]).execute().data
    faltam = [l for l in linhas if not l.get("cliente_telefone") or not l.get("cliente_email")]
    ids = sorted({l["contacto_id"] for l in faltam if l.get("contacto_id")})
    contactos: dict = {}
    for i in range(0, len(ids), _LOTE_LINKS):
        for c in supabase.table("contactos").select("id,telefone,telemovel,email").in_("id", ids[i : i + _LOTE_LINKS]).execute().data:
            contactos[c["id"]] = c
    completadas = 0
    for l in faltam:
        c, v = contactos.get(l.get("contacto_id")) or {}, vindos.get(l["oportunidade_ref"], {})
        novo = {}
        if not l.get("cliente_telefone") and (tel := v.get("cliente_telefone") or c.get("telemovel") or c.get("telefone")):
            novo["cliente_telefone"] = tel
        if not l.get("cliente_email") and (email := v.get("cliente_email") or c.get("email")):
            novo["cliente_email"] = email
        if novo:
            supabase.table("oportunidades").update(novo).eq("oportunidade_ref", l["oportunidade_ref"]).execute()
            completadas += 1
    return {"completadas": completadas}


def run(supabase, batch: dict) -> dict:
    resumo = {}
    # `contactos` PRIMEIRO: o elo `contacto_id` precisa de o contacto já existir.
    try:
        resumo["contactos"] = _upsert_contactos(supabase, batch["contactos"])
    except Exception:
        logger.exception("Falha no upsert de contactos")
        resumo["contactos"] = f"erro (ver logs) — {len(batch['contactos'])} registos não gravados"

    refs = [r["oportunidade_ref"] for r in batch["oportunidades"] if r.get("oportunidade_ref")]
    vindos = {r["oportunidade_ref"]: {k: r[k] for k in _FORA_DO_LOTE if r.get(k)} for r in batch["oportunidades"] if r.get("oportunidade_ref")}
    oportunidades = [{k: v for k, v in r.items() if k not in _FORA_DO_LOTE} for r in batch["oportunidades"]]
    notas = batch["notas"]
    try:  # DEDUP_NOTAS_PORTAL vazio = só conta o que saltaria
        notas, portal = _sem_notas_do_portal(supabase, notas, bool(os.environ.get("DEDUP_NOTAS_PORTAL")))
        if portal:
            resumo["notas_portal"] = portal
    except Exception:
        logger.exception("Falha a comparar as notas com as do portal")
        notas = batch["notas"]
    dados = {"oportunidades": oportunidades, "notas": notas}
    for tabela in ("oportunidades", "notas", "tarefas", "visitas"):
        try:
            ignoradas: dict = {}
            resumo[tabela] = _upsert_tabela(supabase, tabela, dados.get(tabela, batch[tabela]), ignoradas)
            if ignoradas:  # à vista no resumo do sync (agente_sync_log), não só nos logs do Fly
                resumo[f"{tabela}_ignoradas"] = {m: len(r) for m, r in ignoradas.items()}
        except Exception:
            logger.exception(f"Falha no upsert de {tabela}")
            resumo[tabela] = f"erro (ver logs) — {len(batch[tabela])} registos não gravados"

    # Best-effort: sem a migration 0046 aplicada a RPC não existe, e isso nunca
    # pode derrubar o sync diário (as oportunidades já foram gravadas acima).
    try:
        resumo["contacto_id"] = _ligar_contactos(supabase, batch.get("contacto_por_oportunidade") or {})
    except Exception:
        logger.exception("Falha a ligar oportunidades a contactos (migration 0046 aplicada?)")
        resumo["contacto_id"] = "erro (ver logs)"

    try:
        resumo["contacto_dados"] = _completar_dados_do_contacto(supabase, refs, vindos)
    except Exception:
        logger.exception("Falha a completar telefone/email das oportunidades")
        resumo["contacto_dados"] = "erro (ver logs)"

    try:
        resumo["prefs"] = _bulk_update_prefs(supabase, batch["prefs"])
    except Exception:
        logger.exception("Falha no RPC bulk_update_prefs")
        resumo["prefs"] = f"erro (ver logs) — {len(batch['prefs'])} registos não gravados"

    return resumo


def demo() -> None:
    """Auto-verificação do upsert de contactos.  `python upsert.py` de `scraper/`

    O caso real de 2026-08-15: um registo com FK a apontar-lhe abortava o lote
    inteiro e o resumo dava por não gravados registos que tinham sido gravados.
    """
    class _Tabela:
        def __init__(self, falhas):
            self.falhas = falhas

        def upsert(self, registos, on_conflict=None):
            self.registo = registos[0]
            return self

        def execute(self):
            codigo = self.falhas.get(self.registo["nome"])
            if codigo:
                raise APIError({"message": "erro simulado", "code": codigo})
            return None

    def _supabase(falhas):
        return type("S", (), {"table": lambda s, n: _Tabela(falhas)})()

    registos = [{"ego_link": f"L{i}", "nome": n} for i, n in enumerate(
        ["Ana", "José de Matos", "Bruno", "António", "Carla"])]

    # José dá FK (23503) e António dá chave duplicada (23505). Os outros três
    # têm de ser gravados — antes, o José matava o Bruno, o António e a Carla.
    r = _upsert_contactos(_supabase({"José de Matos": "23503", "António": "23505"}), registos)
    assert r["gravados"] == 3, r
    assert r["ignorados"] == 2, r
    assert r["por_motivo"] == {
        "referenciado por leads_angariacao (FK)": 1,
        "colisão de (nome, criado_em)": 1,
    }, r

    # Um erro que não seja "este registo não dá" continua a rebentar: não vale
    # a pena engolir uma falha de rede ou de permissões registo a registo.
    try:
        _upsert_contactos(_supabase({"Ana": "42501"}), registos)
    except APIError:
        pass
    else:
        raise AssertionError("erro desconhecido devia ter rebentado")

    # Gémeos por telefone (pedido #27, 25/11): a pessoa já existe sem `ego_link` com o número noutro formato.
    class _Gem:
        def __init__(self, linhas):
            self.linhas, self.atualizacoes, self.filtros, self.valores = linhas, [], [], None

        def table(self, _):
            self.filtros, self.valores = [], None
            return self

        def select(self, *_):
            return self

        def in_(self, col, v):
            self.filtros.append(lambda l: l.get(col) in v)
            return self

        def is_(self, col, _v):
            self.filtros.append(lambda l: l.get(col) is None)
            return self

        def ilike(self, col, padrao):
            self.filtros.append(lambda l: padrao.strip("%") in (l.get(col) or ""))
            return self

        def eq(self, col, v):
            self.filtros.append(lambda l: l.get(col) == v)
            return self

        def limit(self, _):
            return self

        def update(self, valores):
            self.valores = valores
            return self

        def execute(self):
            achadas = [l for l in self.linhas if all(f(l) for f in self.filtros)]
            if self.valores is not None:
                self.atualizacoes += [(l["id"], self.valores) for l in achadas]
            return type("R", (), {"data": achadas})()

    base = [
        {"id": "a", "nome": "Ana Maria Silva", "telefone": "912345678", "telemovel": None, "ego_link": None, "ego_person_id": None},
        {"id": "b", "nome": "Bruno Costa", "telefone": "00351933333333", "telemovel": None, "ego_link": None, "ego_person_id": None},
        {"id": "c", "nome": "Carla Dias", "telefone": "934444444", "telemovel": None, "ego_link": None, "ego_person_id": None},
        {"id": "d", "nome": "Carla Dias Filha", "telefone": "+351934444444", "telemovel": None, "ego_link": None, "ego_person_id": None},
        {"id": "e", "nome": "Eva Reis", "telefone": "935555555", "telemovel": None, "ego_link": "JA", "ego_person_id": 5},
    ]
    reg = lambda nome, link, tel, pid: {"nome": nome, "ego_link": link, "telefone": tel, "telemovel": tel, "ego_person_id": pid}
    novos = [reg("Ana Silva", "L1", "00351912345678", 1),    # mesmo número noutro formato, nome contido: completa
             reg("Bruno Outro", "L2", "933333333", 2),        # mesmo número, nome sem relação: não adivinha
             reg("Carla Dias", "L3", "934444444", 3),         # duas candidatas: não adivinha
             reg("Eva Reis", "L4", "935555555", 4),           # a linha já tem ego_link: não é gémea sem identificação
             reg("Nova Pessoa", "L5", "936666666", 5),        # sem gémea
             reg("Sem Telefone", "L6", None, 6)]
    bd = _Gem(base)
    r = _gemeos_por_telefone(bd, novos, completar=True)
    assert r == {"completados_por_telefone": 1, "completaria_por_telefone": 0, "duplicados_por_resolver": 2, "erros_procura": 0,
                 "ids_completados": ["a"], "ids_completados_omitidos": 0}, r
    assert bd.atualizacoes == [("a", {"ego_link": "L1", "ego_person_id": 1})], bd.atualizacoes
    # candidata de um assistente: completa-se desde 14/12 (#27); a da Meta desde 11/12
    bd = _Gem([{"id": "m", "nome": "Ana Maria Silva", "telefone": "912345678", "telemovel": None, "ego_link": None, "ego_person_id": None, "agente": "a1_vendedor"}])
    r = _gemeos_por_telefone(bd, novos[:1], completar=True)
    assert r["completados_por_telefone"] == 1 and bd.atualizacoes == [("m", {"ego_link": "L1", "ego_person_id": 1})] and r["ids_completados"] == ["m"], r
    bd = _Gem([{"id": "m", "nome": "Ana", "telefone": "912345678", "telemovel": None, "ego_link": None, "ego_person_id": None, "meta_lead_id": "123"}])
    r = _gemeos_por_telefone(bd, novos[:1], completar=True)
    assert r["completados_por_telefone"] == 1 and bd.atualizacoes == [("m", {"ego_link": "L1", "ego_person_id": 1})], r
    # linha que não nasceu do scraper: sem nome nem criado_em, só contactos vazios, e marcada para UPDATE (sem a PK o upsert falhava)
    bd = _Gem([{"ego_link": "L1", "origem": "meta", "telefone": "912345678", "telemovel": None, "email": None},
               {"ego_link": "L5", "origem": "scraper", "telefone": "1", "telemovel": None, "email": None}])
    vindos = [{"nome": "Ana Silva", "criado_em": "2026-12-11", "ego_link": "L1", "ego_person_id": 1, "telefone": "00351912345678",
               "telemovel": "00351912345678", "email": "a@example.com"},
              {"nome": "Nova", "criado_em": "2026-12-11", "ego_link": "L5", "telefone": "936666666"},
              {"nome": "Sem Link", "criado_em": "2026-12-11"}]
    p = _protegidos(bd, vindos)
    assert p[0] == {"ego_link": "L1", "ego_person_id": 1, "telemovel": "00351912345678", "email": "a@example.com", "_atualizar": True}, p[0]
    assert p[1] == vindos[1] and p[2] == vindos[2], p
    class _Cai(_Gem):
        def in_(self, *_a):
            raise RuntimeError("ligação perdida")
    assert _protegidos(_Cai([]), vindos) == vindos
    # os ids guardados têm limite por corrida; o resto só se conta
    global _MAX_IDS_COMPLETADOS
    maximo, _MAX_IDS_COMPLETADOS = _MAX_IDS_COMPLETADOS, 1
    try:
        dois = [{"id": f"p{i}", "nome": f"Pessoa {i}", "telefone": f"93000000{i}", "telemovel": None, "ego_link": None, "ego_person_id": None} for i in (1, 2)]
        r = _gemeos_por_telefone(_Gem(dois), [reg(f"Pessoa {i}", f"N{i}", f"93000000{i}", i) for i in (1, 2)], completar=True)
    finally:
        _MAX_IDS_COMPLETADOS = maximo
    assert r["completados_por_telefone"] == 2 and r["ids_completados"] == ["p1"] and r["ids_completados_omitidos"] == 1, r
    bd = _Gem(base)
    r = _gemeos_por_telefone(bd, novos, completar=False)
    assert r["completaria_por_telefone"] == 1 and r["completados_por_telefone"] == 0 and bd.atualizacoes == [], (r, bd.atualizacoes)
    # `ego_link` que já existe na tabela: é uma atualização normal, nunca procura gémeos
    bd = _Gem(base + [{"id": "z", "nome": "Ana Silva", "telefone": "1", "telemovel": None, "ego_link": "L1", "ego_person_id": 1}])
    assert _gemeos_por_telefone(bd, novos[:1], completar=True)["completados_por_telefone"] == 0
    # falha na procura: conta e deixa o lote seguir (o upsert cria como hoje)
    class _Rebenta(_Gem):
        def ilike(self, *_a):
            raise RuntimeError("ligação perdida")
    r = _gemeos_por_telefone(_Rebenta(base), novos[:1], completar=True)
    assert r["erros_procura"] == 1 and r["completados_por_telefone"] == 0, r
    assert _digitos9("912 345 678, 00351 233 111 222") == {"912345678", "233111222"} and _digitos9("12345") == set()
    assert _mesmo_nome("Ana Silva", "ANA  Maria da Silva") and not _mesmo_nome("Bruno Outro", "Bruno Costa") and not _mesmo_nome("", "Ana")

    # _ligar_contactos: lê o id pelo ego_link, e só liga o que tem contacto.
    chamadas = []

    class _Q:
        def __init__(self, nome):
            self.nome = nome

        def select(self, *_):
            return self

        def in_(self, _col, valores):
            self.valores = valores
            return self

        def execute(self):
            return type("R", (), {"data": [{"id": f"id-{v}", "ego_link": v} for v in self.valores if v != "SEM"]})()

    class _S:
        def table(self, nome):
            return _Q(nome)

        def rpc(self, nome, args):
            chamadas.append((nome, args))
            return type("R", (), {"execute": lambda s: None})()

    r = _ligar_contactos(_S(), {"VEN_1": "L1", "VEN_2": "SEM", "VEN_3": "L1"})
    assert r == {"ligadas": 2, "sem_contacto": 1}, r
    nome, args = chamadas[0]
    assert nome == "set_contacto_oportunidades"
    assert {p["oportunidade_ref"] for p in args["pares"]} == {"VEN_1", "VEN_3"}
    assert all(p["contacto_id"] == "id-L1" and p["contacto_match"] == "ego_link" for p in args["pares"])
    assert _ligar_contactos(_S(), {}) == {"ligadas": 0, "sem_contacto": 0} and len(chamadas) == 1, "sem pares não chama a RPC"

    # _completar_dados_do_contacto: só preenche o que está vazio (NULL ou ''), nunca por cima; a linha do relatório
    # ganha ao contacto; sem nada para dar, não escreve.
    linhas = [
        {"oportunidade_ref": "A", "contacto_id": "c1", "cliente_telefone": None, "cliente_email": "a@x.pt"},
        {"oportunidade_ref": "B", "contacto_id": "c1", "cliente_telefone": "", "cliente_email": ""},
        {"oportunidade_ref": "C", "contacto_id": "c2", "cliente_telefone": "911", "cliente_email": "c@x.pt"},
        {"oportunidade_ref": "D", "contacto_id": None, "cliente_telefone": None, "cliente_email": None},
        {"oportunidade_ref": "E", "contacto_id": "c3", "cliente_telefone": None, "cliente_email": None},
    ]
    dados = {"c1": {"id": "c1", "telefone": "912", "telemovel": "913", "email": "c1@x.pt"},
             "c2": {"id": "c2", "telefone": "914", "telemovel": None, "email": "c2@x.pt"},
             "c3": {"id": "c3", "telefone": None, "telemovel": None, "email": None}}
    escritas = []

    class _Q2:
        def __init__(self, nome):
            self.nome, self.alvo = nome, None

        def select(self, *_):
            return self

        def in_(self, _col, valores):
            self.valores = valores
            return self

        def update(self, novo):
            self.novo = novo
            return self

        def eq(self, _col, valor):
            self.alvo = valor
            return self

        def execute(self):
            if self.alvo is not None:
                escritas.append((self.alvo, self.novo))
                return None
            fonte = linhas if self.nome == "oportunidades" else list(dados.values())
            chave = "oportunidade_ref" if self.nome == "oportunidades" else "id"
            return type("R", (), {"data": [x for x in fonte if x[chave] in self.valores]})()

    class _S3:
        def table(self, nome):
            return _Q2(nome)

    r = _completar_dados_do_contacto(_S3(), ["A", "B", "C", "D", "E"], {"D": {"cliente_telefone": "915"}})
    assert r == {"completadas": 3}, r
    assert dict(escritas) == {
        "A": {"cliente_telefone": "913"},                          # só o telefone: o email que tinha fica
        "B": {"cliente_telefone": "913", "cliente_email": "c1@x.pt"},  # '' conta como vazio
        "D": {"cliente_telefone": "915"},                          # sem contacto: vale o que o relatório trouxe
    }, escritas

    # run(): contactos grava ANTES das outras tabelas, e a RPC falhar não derruba o resto.
    ordem = []

    class _T:
        def __init__(self, n):
            self.n = n

        def upsert(self, regs, on_conflict=None):
            ordem.append(self.n)
            return self

        def select(self, *_):
            return self

        def in_(self, _col, valores):
            self.valores = valores
            return self

        def execute(self):
            dados = [{"id": f"id-{v}", "ego_link": v} for v in getattr(self, "valores", [])]
            return type("R", (), {"data": dados})()

    class _S2:
        def table(self, n):
            return _T(n)

        def rpc(self, n, a):
            raise APIError({"message": "function does not exist", "code": "PGRST202"})

    lote = {"oportunidades": [{"oportunidade_ref": "A"}], "notas": [], "tarefas": [], "visitas": [],
            "contactos": [{"ego_link": "L1", "nome": "Ana"}], "prefs": [],
            "contacto_por_oportunidade": {"A": "L1"}}
    res = run(_S2(), lote)
    assert ordem.index("contactos") < ordem.index("oportunidades"), ordem
    assert res["contacto_id"] == "erro (ver logs)" and "oportunidades" in res, res

    # Lote com uma linha má (check 23514): as outras entram, a má fica no resumo. Erro de rede rebenta.
    class _Op:
        def __init__(self, ma, codigo="23514"):
            self.ma, self.codigo, self.lote = ma, codigo, []

        def table(self, _n):
            return self

        def upsert(self, regs, on_conflict=None):
            self.regs = regs
            return self

        def execute(self):
            if any(r["oportunidade_ref"] == self.ma for r in self.regs):
                raise APIError({"message": "violates check constraint", "code": self.codigo})
            self.lote.append(len(self.regs))

    regs = [{"oportunidade_ref": x} for x in ("A", "B", "C", "D")]
    ign: dict = {}
    op = _Op("C")
    assert _upsert_tabela(op, "oportunidades", regs, ign) == 3, "as 3 boas gravam"
    assert list(ign.values()) == [["C"]] and op.lote == [1, 1, 1], (ign, op.lote)
    res = run(type("S", (), {"table": lambda s, n: _Op("C"), "rpc": lambda s, n, a: type("R", (), {"execute": lambda s: None})()})(),
              {"oportunidades": regs, "notas": [], "tarefas": [], "visitas": [], "contactos": [], "prefs": []})
    assert res["oportunidades"] == 3 and sum(res["oportunidades_ignoradas"].values()) == 1, res
    try:
        _upsert_tabela(_Op("C", codigo="42501"), "oportunidades", regs)
    except APIError:
        pass
    else:
        raise AssertionError("erro de permissões devia ter rebentado")

    # FK (23503) salta a linha e o estado recusado fica no motivo
    regs_e = [{"oportunidade_ref": x, "oportunidade_estado": "Criada" if x == "C" else "Ativa"} for x in ("A", "C")]
    ign = {}
    assert _upsert_tabela(_Op("C", codigo="23503"), "oportunidades", regs_e, ign) == 1
    assert list(ign) == ["23503: violates check constraint [estado=Criada]"], ign

    # Notas do portal (pedido #28, 26/11): a cópia que volta do eGO com o sufixo repete a linha do portal.
    class _N:
        def __init__(self, linhas, falha=False):
            self.linhas, self.falha, self.pedidos = linhas, falha, 0

        def table(self, _):
            return self

        def select(self, *_):
            return self

        def in_(self, col, v):
            self.refs = v
            return self

        @property
        def not_(self):
            return self

        def is_(self, *_):
            return self

        def gte(self, _col, dia):
            self.desde = dia
            return self

        def limit(self, _):
            return self

        def execute(self):
            self.pedidos += 1
            if self.falha:
                raise APIError({"message": "texto de uma nota", "code": "57014"})
            return type("R", (), {"data": [l for l in self.linhas if l["oportunidade_ref"] in self.refs]})()

    suf = " — registado no portal Figueira Home por Fulana a 25/11/2026 11:25"
    portal = [{"oportunidade_ref": "A", "nota_data_iso": "2026-11-25", "nota_texto": "Ligar amanhã ao  proprietário"}]
    notas = [
        {"oportunidade_ref": "A", "nota_data_iso": "2026-11-25", "nota_texto": "Ligar amanhã ao proprietário" + suf},   # repete o portal
        {"oportunidade_ref": "A", "nota_data_raw": "25/11/2026", "nota_texto": "Ligar amanhã ao proprietário" + suf},   # idem, só com a data crua
        {"oportunidade_ref": "A", "nota_data_iso": "2026-11-25", "nota_texto": "Outra nota do portal" + suf},          # não existe no portal: grava
        {"oportunidade_ref": "A", "nota_data_iso": "2026-11-24", "nota_texto": "Ligar amanhã ao proprietário" + suf},   # outro dia: grava
        {"oportunidade_ref": "B", "nota_data_iso": "2026-11-25", "nota_texto": "Ligar amanhã ao proprietário" + suf},   # outra oportunidade: grava
        {"oportunidade_ref": "A", "nota_data_iso": "2026-11-25", "nota_texto": "Ligar amanhã ao proprietário"},         # sem sufixo: repete na mesma
    ]
    bd = _N(portal)
    fora, r = _sem_notas_do_portal(bd, notas, saltar=True)
    assert r == {"saltadas": 3} and len(fora) == 3 and notas[0] not in fora and notas[1] not in fora and notas[5] not in fora, (r, len(fora))
    assert bd.desde == "2026-11-24", "só procura desde o dia mais antigo do lote"
    fora, r = _sem_notas_do_portal(_N(portal), notas, saltar=False)
    assert r == {"saltaria": 3} and fora == notas, "interruptor desligado: só conta"
    fora, r = _sem_notas_do_portal(_N(portal, falha=True), notas, saltar=True)
    assert r == {"erros_procura": 1} and fora == notas, "a procura falhou: grava tudo como hoje"

    # Notas normais (28/11): o relatório traz `&nbsp;` onde a API não tem nada; não se perde a que não existe na API
    api = [{"oportunidade_ref": "C", "nota_data_iso": "2026-11-27", "nota_texto": "Cliente pediu nova visita ao imóvel"}]
    rel = [
        {"oportunidade_ref": "C", "nota_data_iso": "2026-11-27", "nota_texto": "Cliente pediu&nbsp;nova visita ao imóvel&nbsp;"},  # repete a da API
        {"oportunidade_ref": "C", "nota_data_iso": "2026-11-27", "nota_texto": "Proprietário aceita baixar o preço"},            # só no relatório: grava
    ]
    fora, r = _sem_notas_do_portal(_N(api), rel, saltar=True)
    assert r == {"saltadas": 1} and fora == [rel[1]], (r, fora)
    # quebra de linha: `\n` na API, `<br><br>` no relatório (mesmo dentro dos 40 primeiros caracteres)
    api = [{"oportunidade_ref": "D", "nota_data_iso": "2026-11-27", "nota_texto": "Visita feita\n\nCliente gostou muito do imóvel"}]
    rel = [{"oportunidade_ref": "D", "nota_data_iso": "2026-11-27", "nota_texto": "Visita feita<br><br>Cliente gostou muito do imóvel"}]
    fora, r = _sem_notas_do_portal(_N(api), rel, saltar=True)
    assert r == {"saltadas": 1} and fora == [], (r, fora)

    print("upsert OK")


if __name__ == "__main__":
    demo()
