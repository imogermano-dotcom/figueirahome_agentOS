"""Resumo do cliente para a consultora de uma lead nova (pedido #9), com a regra dos 90 dias (#30). Só leitura.

Reúne o que o Supabase sabe de uma pessoa (oportunidades, notas, tarefas) e decide, com `regra_90_dias`, quanto se pode mostrar a
`consultor_b`. **A regra aplica-se aqui, não no texto**: se o histórico não se partilha, o resultado nem traz os pormenores.
Quem chama (F4/F5) só tem de escrever o que vier em `detalhes`. Nunca escreve na base nem no eGO.

Confiança do elo: `contacto_id` ou telefone **e** email (a mesma pessoa); só telefone ou só email pode ser família, agência ou
um número partilhado, por isso nesses casos não há pormenores. Falha se o mapa de consultores não vier do eGO (um resumo sem
autores normalizados contaria mal a regra): quem chama trata a exceção e não escreve resumo."""

import re
from datetime import date, datetime, time, timezone

from app.autores import MapaDeAutores, autor_normalizado, e_interacao_de_consultor, mapa_de_autores, nome_para_texto
from app.regra_90_dias import Interacao, Tarefa, historico_partilhado

_COLS_OP = "oportunidade_ref,oportunidade_estado,imovel_ref,responsavel,contacto_id,apagada_no_ego"
_ELOS_FIRMES = ("contacto_id", "telefone+email")


def _nove(telefone: str | None) -> str | None:
    d = re.sub(r"\D", "", telefone or "")
    return d[-9:] if len(d) >= 9 else None


def _dia(valor) -> datetime | None:
    """`'2026-11-27'` ou `'2026-11-27T10:00:00+00:00'` → datetime sem fuso (UTC). Só a data: a meio do dia."""
    if isinstance(valor, datetime):
        return valor.astimezone(timezone.utc).replace(tzinfo=None) if valor.tzinfo else valor
    if isinstance(valor, date):
        return datetime.combine(valor, time(12))
    if not valor:
        return None
    try:
        d = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except ValueError:
        return None
    if len(str(valor)) <= 10:
        return datetime.combine(d.date(), time(12))
    return d.astimezone(timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def _data_da_nota(n: dict) -> datetime | None:
    if n.get("nota_data_iso"):
        return _dia(n["nota_data_iso"])
    m = re.match(r"(\d\d)/(\d\d)/(\d{4})", n.get("nota_data_raw") or "")
    return _dia(f"{m[3]}-{m[2]}-{m[1]}") if m else None


def mapa_do_eGO() -> tuple[MapaDeAutores, str | None]:
    """Mapa de consultores e nome do utilizador da API, da `ListEmployees`. Levanta se a API falhar."""
    from app.integrations import ego_api
    emp = ego_api.utilizadores()
    return mapa_de_autores(emp), emp.get(ego_api.utilizador_da_api())


def _contactos(sb, telefone: str | None, email: str | None, ignorar: str | None = None) -> tuple[set, set]:
    """Fichas do eGO (com `ego_link`) com este telefone ou email. Uma ficha sem `ego_link` é da Meta, de um assistente ou do
    site, não prova que a pessoa exista no eGO; `ignorar` tira a ficha da própria lead."""
    nove, por_tel, por_email = _nove(telefone), set(), set()
    ficha = lambda r: r.get("ego_link") and r["id"] != ignorar  # noqa: E731
    if nove:
        for col in ("telefone", "telemovel"):
            por_tel |= {r["id"] for r in sb.table("contactos").select("id,ego_link").ilike(col, f"%{nove}%").limit(20).execute().data or [] if ficha(r)}
    if email:
        por_email |= {r["id"] for r in sb.table("contactos").select("id,ego_link").ilike("email", email.strip()).limit(20).execute().data or [] if ficha(r)}
    return por_tel, por_email


def _oportunidades(sb, ids: set, telefone: str | None, email: str | None) -> tuple[dict, set, set]:
    ops: dict[str, dict] = {}
    por_tel, por_email = set(), set()

    def juntar(rows, destino=None):
        for r in rows or []:
            if r.get("apagada_no_ego"):
                continue
            ops[r["oportunidade_ref"]] = r
            if destino is not None:
                destino.add(r["oportunidade_ref"])

    if ids:
        juntar(sb.table("oportunidades").select(_COLS_OP).in_("contacto_id", sorted(ids)).limit(200).execute().data)
    if _nove(telefone):
        juntar(sb.table("oportunidades").select(_COLS_OP).ilike("cliente_telefone", f"%{_nove(telefone)}%").limit(50).execute().data, por_tel)
    if email:
        juntar(sb.table("oportunidades").select(_COLS_OP).ilike("cliente_email", email.strip()).limit(50).execute().data, por_email)
    return ops, por_tel, por_email


def _por_ref_ou_contacto(sb, tabela: str, cols: str, refs: list[str], ids: set) -> list[dict]:
    vistos: dict = {}
    if refs:
        for r in sb.table(tabela).select("id," + cols).in_("oportunidade_ref", refs).limit(1000).execute().data or []:
            vistos[r["id"]] = r
    if ids:
        for r in sb.table(tabela).select("id," + cols).in_("contacto_id", sorted(ids)).limit(1000).execute().data or []:
            vistos[r["id"]] = r
    return list(vistos.values())


def resumo_do_cliente(*, contacto_id: str | None = None, telefone: str | None = None, email: str | None = None,
                      consultor_b: str | None = None, agora: datetime | None = None, mapa: MapaDeAutores | None = None,
                      nome_da_api: str | None = None, sb=None, ignorar_contacto: str | None = None) -> dict | None:
    """`None` se a pessoa não existe no eGO (nem oportunidades nem ficha com `ego_link`; `ignorar_contacto` = a ficha da
    própria lead). Senão: `ligado_por`, contagens, `partilhado`/`protegido_por`/`motivo` e, só se o histórico se partilha
    **e** o elo é firme, `detalhes` (oportunidades, última interação, notas e tarefas pendentes)."""
    if sb is None:
        from app.db.supabase_client import get_supabase
        sb = get_supabase()
    if mapa is None:
        mapa, nome_da_api = mapa_do_eGO()
    agora = agora or datetime.now(timezone.utc).replace(tzinfo=None)

    ids = {contacto_id} if contacto_id else set()
    c_tel, c_email = (set(), set()) if contacto_id else _contactos(sb, telefone, email, ignorar_contacto)
    ops, o_tel, o_email = _oportunidades(sb, ids | c_tel | c_email, telefone, email)
    if contacto_id:
        elo = "contacto_id"
    else:
        tel_hit, email_hit = bool(c_tel or o_tel), bool(c_email or o_email)
        if not (tel_hit or email_hit):
            return None
        elo = "telefone+email" if tel_hit and email_hit else "telefone" if tel_hit else "email"
    todos = ids | c_tel | c_email
    if not ops and not todos:
        return None

    refs = sorted(ops)
    notas = _por_ref_ou_contacto(sb, "notas", "nota_autor,nota_texto,nota_data_iso,nota_data_raw", refs, todos)
    tarefas = _por_ref_ou_contacto(sb, "tarefas", "tarefa_responsavel,tarefa_due_iso,tarefa_status", refs, todos)

    interacoes = [Interacao(autor_normalizado(n["nota_autor"], mapa), d) for n in notas
                  if e_interacao_de_consultor(n.get("nota_autor"), n.get("nota_texto"), nome_da_api) and (d := _data_da_nota(n))]
    tarefas_r = [Tarefa(autor_normalizado(t.get("tarefa_responsavel"), mapa) or "", _dia(t.get("tarefa_due_iso")), t.get("tarefa_status") == "pendente")
                 for t in tarefas]
    b = autor_normalizado(consultor_b, mapa)
    decisao = historico_partilhado(b, interacoes, tarefas_r, agora)

    ativas = [r for r, o in ops.items() if o.get("oportunidade_estado") == "Ativa"]
    saida = {"ligado_por": elo, "oportunidades": len(ops), "ativas": len(ativas), "partilhado": decisao.partilhado,
             "protegido_por": list(decisao.protegido_por), "motivo": decisao.motivo}
    if not decisao.partilhado or elo not in _ELOS_FIRMES:
        if decisao.partilhado:
            saida["partilhado"], saida["motivo"] = False, "elo só por telefone ou só por email: sem pormenores"
        return saida
    ultimas: dict[str, datetime] = {}
    for i in interacoes:
        if i.autor and (i.autor not in ultimas or i.quando > ultimas[i.autor]):
            ultimas[i.autor] = i.quando
    ultima = max(ultimas.items(), key=lambda kv: kv[1], default=None)
    saida["detalhes"] = {
        "oportunidades": [{"ref": r, "estado": o.get("oportunidade_estado"), "imovel": o.get("imovel_ref"), "consultor": o.get("responsavel")}
                          for r, o in sorted(ops.items())],
        "ultima_interacao": {"consultor": nome_para_texto(ultima[0], mapa), "quando": ultima[1].date().isoformat()} if ultima else None,
        "notas": len(interacoes),
        "tarefas_pendentes": sum(1 for t in tarefas_r if t.pendente),
    }
    return saida


# ── Texto (F4): só escreve o que `resumo_do_cliente` deixou em `detalhes`; nunca texto de notas ──────────────────────────

MAX_OBS = 300
_ACOMPANHADO = "Cliente já acompanhado por outro consultor: contactar o responsável antes de avançar."
_POSSIVEL = "Possível cliente já conhecido (só o telefone ou só o email coincide): confirmar no eGO."


def _n(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _data(iso: str) -> str:
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}"


def _quando(d: dict | None) -> str:
    return f"última interação {_data(d['quando'])} com {d['consultor']}" if d and d.get("consultor") else "sem interação de consultor registada"


def texto_para_obs(resumo: dict | None) -> str:
    """Para o OBS da lead (visível a quem a abrir): curto e sem pormenores sensíveis. Vazio se não há nada a dizer."""
    if not resumo:
        return ""
    if not resumo["partilhado"]:
        return _ACOMPANHADO if resumo.get("protegido_por") else _POSSIVEL
    d = resumo["detalhes"]
    ops = resumo["oportunidades"]
    if not ops:
        return "Cliente já existe no eGO, sem oportunidades."
    texto = f"Cliente já conhecido: {_n(ops, 'oportunidade', 'oportunidades')} ({_n(resumo['ativas'], 'ativa', 'ativas')}), {_quando(d['ultima_interacao'])}."
    return texto if len(texto) <= MAX_OBS else texto[:MAX_OBS - 1].rstrip() + "…"


def linhas_para_email(resumo: dict | None) -> list[str]:
    """Para o email à consultora: o mesmo aviso e, se o histórico se partilha, as oportunidades e as contagens (não o texto das notas)."""
    if not resumo:
        return []
    if not resumo["partilhado"]:
        return [_ACOMPANHADO if resumo.get("protegido_por") else _POSSIVEL]
    d = resumo["detalhes"]
    linhas = ["Resumo do cliente:"]
    for o in d["oportunidades"]:
        linhas.append(f"- {o['ref']} ({o.get('estado') or '—'}), imóvel {o.get('imovel') or '—'}, consultor {o.get('consultor') or '—'}")
    linhas.append(f"Notas de consultores: {d['notas']}; tarefas pendentes: {d['tarefas_pendentes']}; {_quando(d['ultima_interacao'])}.")
    return linhas
