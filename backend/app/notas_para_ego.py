"""A conversa da Matilde na lead do eGO (pedido #17, fase 3; `docs/fases/lead-meta-a-entrada-plano.md`).

A lead Meta já nasce no eGO à entrada. O que a pessoa faz depois (responde, mostra interesse, recusa, não responde ao lembrete)
acrescenta-se às **observações** da mesma lead (`ego_api.escrever_na_lead`; as notas de uma lead por promover não se veem no ecrã do eGO,
28/11) ou, se já foi promovida, como nota na oportunidade. Nunca como 2.ª lead.
Corre no cron `leads-compra-para-ego` (10 em 10 min), sem tocar no motor da conversa. Uma nota por evento e por entrada; o que já
foi escrito fica em `agente_sync_log` (`tipo='ego_nota'`), sem coluna nova. A resposta só se escreve com a conversa assente
(`JANELA_ASSENTE`) e o que a pessoa disser depois vai em notas «Atualização» (10/12, C16: a nota saía 3 min depois da 1.ª resposta e a
casa que ela queria vender, dita a seguir, nunca chegou ao eGO); `ate` no registo = hora da última mensagem já escrita. `LEAD_NOTAS_EGO` é uma **data ISO**: só as entradas Meta desde essa data levam notas (a 28/11 havia 36 eventos de leads com até 8 dias, já
trabalhadas pelas consultoras). Vazio ou inválido = só conta, não escreve nem regista.
"""

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.agents.broker.guards import e_mensagem_pre_preenchida, vale_para_a_entrada
from app.config import settings
from app.db.supabase_client import get_supabase
from app.integrations import ego_api
from app import leads_para_ego as lpe

logger = logging.getLogger(__name__)

IDADE_MAX_DIAS = 14  # só entradas recentes (cada uma custa uma consulta à conversa por volta)
JANELA_LEMBRETE_HORAS = 2  # lembrete sem resposta há este tempo: a pessoa já não vai responder (como `JANELA_PARADA_HORAS`)
MARGEM_LEMBRETE = timedelta(minutes=10)  # o próprio lembrete atualiza a conversa: só conta atividade depois dele
LIMITE_POR_VOLTA = 20
_MAX_NOTA = 900
JANELA_ASSENTE = timedelta(minutes=30)  # conversa sem mensagens há este tempo: escreve-se o que a pessoa disse (se voltar, sai uma atualização)
_COLUNAS = ("id,nome,telefone,telemovel,email,meta_lead_id,imovel_ref,meta_created_at,respondeu_em,interesse_real_em,interesse_real_motivo,"
            "interesse_real_resumo,nao_contactar_em,follow_up_em,ego_lead_em,ego_lead_id")


def eventos_da_linha(linha: dict, atividade: datetime | None, agora: datetime) -> list[str]:
    """Eventos desta entrada que merecem nota, por ordem. `atividade` = última atividade da conversa (só interessa com lembrete).
    Quem recusou não leva a nota do lembrete: a de recusa já diz tudo."""
    eventos = []
    if vale_para_a_entrada(linha, "respondeu_em") and (atividade is None or atividade <= agora - JANELA_ASSENTE):
        eventos.append("respondeu")
    if vale_para_a_entrada(linha, "interesse_real_em"):
        eventos.append("interesse_real")
    recusou = vale_para_a_entrada(linha, "nao_contactar_em")
    if recusou:
        eventos.append("recusa")
    lembrete = lpe._dt(linha.get("follow_up_em")) if vale_para_a_entrada(linha, "follow_up_em") else None
    if (lembrete and not recusou and lembrete <= agora - timedelta(hours=JANELA_LEMBRETE_HORAS)
            and (atividade is None or atividade <= lembrete + MARGEM_LEMBRETE)):
        eventos.append("sem_resposta_lembrete")
    return eventos


_QUANDO = {"respondeu": "respondeu_em", "interesse_real": "interesse_real_em", "recusa": "nao_contactar_em", "sem_resposta_lembrete": "follow_up_em"}


def quando_do_evento(evento: str, linha: dict, agora: datetime) -> datetime:
    """Hora a que o evento aconteceu (não a da escrita: a nota pode sair minutos depois). O lembrete sem resposta conta 2 h depois do lembrete."""
    hora = lpe._dt(linha.get(_QUANDO[evento])) or agora
    return hora + timedelta(hours=JANELA_LEMBRETE_HORAS) if evento == "sem_resposta_lembrete" else hora


def texto_da_nota(evento: str, linha: dict, mensagens: list[dict], agora: datetime) -> str | None:
    """Texto da nota, só com o que a pessoa escreveu (cortado, sem IA) e o que ficou apurado. Sem dados pessoais além do que a lead já tem."""
    if evento == "respondeu":
        resposta = lpe.respostas_da_pessoa(mensagens)
        if not resposta:  # só a mensagem pré-preenchida da Meta (ou nada legível): não há o que dizer à consultora
            return None
        corpo = f"A pessoa respondeu à Matilde (WhatsApp). {resposta}"
    elif evento == "interesse_real":
        motivo = linha.get("interesse_real_motivo")
        corpo = f"Interesse real ({motivo})." if motivo else "Interesse real."
        resumo = " ".join((linha.get("interesse_real_resumo") or "").split())[:lpe._MAX_RESUMO_OBS]
        if resumo and not e_mensagem_pre_preenchida(resumo):  # o resumo que é só o texto do botão da Meta traz o nome e o email do formulário
            corpo += f" Resumo: {resumo}"
    elif evento == "recusa":
        corpo = ("A pessoa disse que não tem interesse ou pediu para não ser contactada pela Matilde. "
                 "A consultora decide se descarta a lead; nada foi apagado.")
    else:
        corpo = "A pessoa não respondeu ao lembrete da Matilde («Ainda está interessado?»). Contactar por telefone."
    return f"[Matilde {quando_do_evento(evento, linha, agora).astimezone(ZoneInfo('Europe/Lisbon')).strftime('%d/%m %H:%M')}] {corpo[:_MAX_NOTA]}"


def _ultima_hora(mensagens: list[dict]) -> datetime | None:
    return max((d for m in mensagens if isinstance(m.get("timestamp"), str) and (d := lpe._dt(m["timestamp"]))), default=None)


def texto_da_atualizacao(mensagens: list[dict], ate: datetime) -> str | None:
    """O que a pessoa escreveu depois de `ate` (a última mensagem já escrita no eGO), com a pergunta da Matilde que estava antes
    para dar contexto. `None` se não há nada novo além de cortesias."""
    i = next((k for k, m in enumerate(mensagens) if isinstance(m.get("timestamp"), str) and (d := lpe._dt(m["timestamp"])) and d > ate), None)
    if i is None or not any(m.get("role") == "user" for m in mensagens[i:]):
        return None
    trecho = mensagens[i - 1:] if i and mensagens[i - 1].get("role") == "assistant" else mensagens[i:]
    resposta = lpe.respostas_da_pessoa(trecho, continuacao=True)
    if not resposta:
        return None
    primeira = next(lpe._dt(m["timestamp"]) for m in mensagens[i:] if m.get("role") == "user")
    hora = primeira.astimezone(ZoneInfo("Europe/Lisbon")).strftime("%d/%m %H:%M")
    return f"[Matilde {hora}] Atualização: a pessoa voltou a escrever. {resposta}"[:_MAX_NOTA + 60]


def _desde() -> datetime | None:
    """A data de `LEAD_NOTAS_EGO`; vazio ou que não seja uma data = desligado (só conta)."""
    try:
        return lpe._dt(settings.lead_notas_ego.strip()) if settings.lead_notas_ego.strip() else None
    except ValueError:
        logger.warning("LEAD_NOTAS_EGO tem de ser uma data ISO (recebi %r): fica desligado", settings.lead_notas_ego)
        return None


def id_da_oportunidade(linha: dict) -> int | None:
    """Id (da API) da oportunidade ativa **deste imóvel** da pessoa: a ref (`VEN_…`) vem de `oportunidades` por telefone ou email, o id
    da lista da API pelo nome. Melhor esforço, nunca levanta: sem ela não há onde escrever."""
    try:
        ops = [o for o in lpe._oportunidades_ativas(lpe.telefone_da_linha(linha), linha.get("email")) if lpe._mesmo_imovel([o], linha.get("imovel_ref"))]
        refs = {o["oportunidade_ref"] for o in ops if o.get("oportunidade_ref")}
        if not refs:
            return None
        return next((int(o["id"]) for o in ego_api.oportunidades_ativas() if o.get("name") in refs and str(o.get("id", "")).isdigit()), None)
    except Exception:
        logger.exception("Falha a procurar a oportunidade ativa da lead %s", linha.get("id"))
        return None


def nota_de_reentrada(linha: dict, agora: datetime, *, recusou: bool = False) -> dict | None:
    """A pessoa voltou a pedir informação (novo formulário da Meta) e já tem oportunidade ativa deste imóvel: não se cria lead nova
    (pedido #17, 28/11), a oportunidade ganha uma nota. Só com `LEAD_NOTAS_EGO` e entradas desde a data de corte. Nunca levanta."""
    desde = _desde()
    entrada = lpe._dt(linha.get("meta_created_at"))
    if not desde or (entrada and entrada < desde):
        return None
    try:
        op = id_da_oportunidade(linha)
        if not op:
            return None
        hora = agora.astimezone(ZoneInfo("Europe/Lisbon")).strftime("%d/%m %H:%M")
        anuncio = linha.get("ad_name") or linha.get("imovel_ref") or "o imóvel"
        texto = (f"[Matilde {hora}] Voltou a pedir informação pelo anúncio {anuncio} (novo formulário da Meta)"
                 + (": recusou o WhatsApp, contactar por telefone." if recusou else ". A Matilde contacta-a por WhatsApp."))
        return ego_api.inserir_nota(op, texto, objeto=3)
    except Exception:
        logger.exception("Falha a escrever a nota de reentrada da lead %s", linha.get("id"))
        return None


def _candidatas(agora: datetime) -> list[dict]:
    desde = _desde()
    resp = (
        get_supabase().table("contactos").select(_COLUNAS)
        .not_.is_("meta_lead_id", "null").not_.is_("ego_lead_em", "null").contains("tipo_contacto", ["comprador"])
        .gte("meta_created_at", max(settings.lead_compra_ego_desde, desde.isoformat()) if desde else settings.lead_compra_ego_desde)
        .gte("meta_created_at", (agora - timedelta(days=IDADE_MAX_DIAS)).isoformat())
        .order("meta_created_at").limit(200).execute()
    )
    return [l for l in resp.data or [] if vale_para_a_entrada(l, "ego_lead_em")]


def _ja_escritas(ids: list[str]) -> tuple[set[tuple[str, str]], dict[str, datetime]]:
    """Eventos já escritos e, por entrada, até onde a conversa já foi escrita (`ate`; registos anteriores a 10/12 não o têm e
    essas entradas não levam atualizações: escrevê-las agora repetiria conversas que as consultoras já trabalharam)."""
    if not ids:
        return set(), {}
    r = (get_supabase().table("agente_sync_log").select("resumo").eq("tipo", "ego_nota")
         .in_("resumo->>meta_lead_id", ids).limit(1000).execute().data or [])
    ate: dict[str, datetime] = {}
    for x in r:
        d = lpe._dt(x["resumo"]["ate"]) if x["resumo"].get("ate") else None
        if d and (k := x["resumo"].get("meta_lead_id")) and (k not in ate or d > ate[k]):
            ate[k] = d
    return {(x["resumo"].get("meta_lead_id"), x["resumo"].get("evento")) for x in r}, ate


def _registar(linha: dict, alvo: int, evento: str, resultado: dict, agora: datetime, ate: datetime | None = None) -> None:
    """Sem este registo a nota repetia-se na volta seguinte. Se falhar, só se regista o aviso (a nota já está no eGO)."""
    try:
        get_supabase().table("agente_sync_log").insert({"tipo": "ego_nota", "origem": "cron", "resumo": {
            "meta_lead_id": linha["meta_lead_id"], "contacto_id": str(linha["id"]), "evento": evento,
            "lead_id": alvo, "onde": resultado["objeto"], "nota_id": resultado["nota_id"], "agora_utc": agora.isoformat(),
            **({"ate": ate.isoformat()} if ate else {})}}).execute()
    except Exception:
        logger.exception("Nota %s da lead %s escrita no eGO mas por registar: pode repetir-se", evento, linha.get("id"))


def notas_para_ego(agora: datetime | None = None) -> dict:
    """Uma volta. Falha do eGO deixa o evento por registar (a próxima volta repete). Nunca levanta."""
    agora = agora or datetime.now(timezone.utc)
    ligado = _desde() is not None
    contagem = {"ligado": ligado, "pendentes": 0, "escritas": 0, "erros": 0}
    if not settings.lead_compra_ego_desde:
        return contagem
    try:
        candidatas = _candidatas(agora)
        feitas, ate_de = _ja_escritas([l["meta_lead_id"] for l in candidatas])
        for linha in candidatas:
            tel = lpe.telefone_da_linha(linha)
            mensagens, atividade = [], None
            if tel and (linha.get("respondeu_em") or linha.get("follow_up_em")):
                conversa = lpe._linha_da_conversa(tel, lpe._dt(linha.get("meta_created_at")), linha.get("email"))  # 1 leitura, não 2
                atividade, mensagens = lpe._dt((conversa or {}).get("atualizado_em")), (conversa or {}).get("mensagens") or []
            eventos = [(e, t) for e in eventos_da_linha(linha, atividade, agora) if (linha["meta_lead_id"], e) not in feitas
                       and (t := texto_da_nota(e, linha, mensagens, agora))]
            ate = ate_de.get(linha["meta_lead_id"])
            if ate and (atividade is None or atividade <= agora - JANELA_ASSENTE) and (t := texto_da_atualizacao(mensagens, ate)):
                eventos.append(("atualizacao", t))
            if not eventos:
                continue
            alvo, objeto = linha.get("ego_lead_id"), None
            if not alvo:  # sem lead nossa (a pessoa já tinha oportunidade ativa deste imóvel): a conversa vai como nota nessa oportunidade
                alvo, objeto = id_da_oportunidade(linha), 3
                if not alvo:
                    continue
            for evento, texto in eventos:
                contagem["pendentes"] += 1
                if not ligado or contagem["escritas"] + contagem["erros"] >= LIMITE_POR_VOLTA:
                    continue
                try:
                    r = (ego_api.escrever_na_lead(int(alvo), texto) if objeto is None
                         else ego_api.inserir_nota(int(alvo), texto, objeto=objeto))
                except Exception:
                    logger.exception("Falha a escrever a nota %s da lead %s no eGO", evento, linha.get("id"))
                    contagem["erros"] += 1
                    break  # os eventos seguintes desta lead esperam: as notas seguem a ordem em que aconteceram
                _registar(linha, int(alvo), evento, r, agora, _ultima_hora(mensagens) if evento in ("respondeu", "atualizacao") else None)
                contagem["escritas"] += 1
    except Exception:
        logger.exception("Falha na volta das notas para o eGO")
        contagem["erros"] += 1
    return contagem
